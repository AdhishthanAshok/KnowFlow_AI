# KnowFlow AI — Project Architecture & Engineering Decisions

> **Role:** Principal Backend & AI Systems Reference  
> **Scope:** v1 Multi-Tenant Enterprise AI Knowledge & Workflow Platform  
> **Budget:** $0 Local Dev / Credit-Safe AWS Free Tier

---

## ADR-01: Five-Layer Multi-Tenant Isolation Strategy

- **Context:** KnowFlow AI serves multiple organizations (tenants) on shared compute and database infrastructure. A single cross-tenant leak in SQL, vector search, keyword search, Redis jobs, or S3 paths is a critical security failure.
- **Options Considered:**
  1. *Database-per-tenant / Schema-per-tenant:* Strong physical isolation, but high Alembic migration complexity, connection-pool fragmentation (`asyncpg`), and operational overhead on a single Free Tier node.
  2. *Row-Level Security (RLS) only:* Useful as a DB backstop, but easy to misconfigure with connection pooling or bypass in superuser migrations.
  3. *Application + Schema Defense-in-Depth (`tenant_id` everywhere):* Explicit `tenant_id` column, composite indexes, and mandatory repository scoping enforced at 5 independent layers.
- **Chosen Approach:** Five-layer defense-in-depth:
  1. **Identity Layer:** `get_current_context()` extracts `user_id`, `tenant_id`, and `role` from signed JWTs and verifies active `memberships` in PostgreSQL; client-supplied `tenant_id` is never trusted.
  2. **Repository Layer:** Every repository method requires `tenant_id: UUID` as its first parameter and scopes every `SELECT`/`UPDATE`/`DELETE` with `.where(Model.tenant_id == tenant_id)`.
  3. **Database & Index Layer:** All tenant-owned tables enforce `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE` and composite indexes leading with `tenant_id` (e.g., `(tenant_id, status, created_at DESC)`).
  4. **Vector & Keyword Search Layer:** Both `pgvector` and `tsvector` queries filter `WHERE tenant_id = :tenant_id` **before** ranking and `LIMIT`.
  5. **Storage & Queue Layer:** Object keys are prefixed `tenants/{tenant_id}/documents/{document_id}/{filename}`, and ARQ payloads carry `tenant_id` for re-verification before execution.
- **Trade-Offs:** Requires strict code review and negative cross-tenant `pytest` tests on every new endpoint/repository, but avoids connection-pool exhaustion and keeps migrations simple.
- **Interview Talking Point:** *"Instead of relying on a single isolation mechanism, we enforced tenant isolation across five layers—JWT membership verification, mandatory `tenant_id` repository signatures, `tenant_id`-leading composite indexes, pre-filtered vector/FTS queries, and `tenants/{tenant_id}/...` S3/ARQ scoping—backed by automated negative cross-tenant tests."*

---

## ADR-02: PostgreSQL 16 + `pgvector` Over a Separate Vector Database

- **Context:** RAG requires dense vector similarity search alongside relational metadata (`documents`, `ingestion_jobs`, `workflow_runs`) and full-text keyword search.
- **Options Considered:**
  1. *Managed Vector DB (Pinecone / Qdrant Cloud) + PostgreSQL:* Fast managed ANN, but introduces network hops, eventual-consistency sync bugs between Postgres and the vector store, and potential paid tier lock-in.
  2. *Self-hosted Qdrant/Milvus + PostgreSQL:* Extra container consuming scarce RAM on a 1 GB Free Tier EC2 instance.
  3. *PostgreSQL 16 + `pgvector` (HNSW) + `tsvector` (GIN):* Single ACID database for relational state, dense vectors, and sparse full-text search.
- **Chosen Approach:** PostgreSQL 16 with `pgvector` (`HNSW` index with `vector_cosine_ops`) and a stored generated `tsvector` column (`GIN` index).
- **Trade-Offs:** Single-node vertical scaling ceiling (millions of chunks rather than billions), which is more than sufficient for v1 while eliminating distributed state synchronization and staying $0.
- **Interview Talking Point:** *"Consolidating relational state, `pgvector` HNSW, and `tsvector` GIN into PostgreSQL 16 gave us atomic chunk replacement during re-ingestion, zero sync drift, and single-database tenant-filtered hybrid search within a 1 GB Free Tier footprint."*

---

## ADR-03: Async ARQ + Redis Workers with Explicit State Machines & `AWAITING_APPROVAL` Gates

- **Context:** Document parsing/chunking/embedding and multi-step agent workflows take seconds to minutes, while HTTP endpoints must respond in `< 300ms`. Furthermore, external side effects (webhooks) cannot run unreviewed.
- **Options Considered:**
  1. *FastAPI `BackgroundTasks`:* Zero extra infra, but jobs are lost on process restart/deploy and lack retries, backoff, or queue visibility.
  2. *Celery + RabbitMQ:* Feature-rich, but heavy memory footprint and synchronous-first architecture.
  3. *Redis 7 + ARQ:* Lightweight, native `asyncio` Python worker queue sharing SQLAlchemy async models/adapters.
- **Chosen Approach:** Redis 7 + ARQ with deterministic idempotency keys (`UNIQUE (tenant_id, idempotency_key)`), bounded retries (`max_tries = 3`, backoff `10s`, `30s`, `90s`), and explicit state machines:
  - Ingestion: `PENDING -> PROCESSING -> COMPLETED | FAILED`
  - Workflows: `PENDING -> PROCESSING -> COMPLETED | FAILED | AWAITING_APPROVAL -> (PROCESSING -> COMPLETED | FAILED) | REJECTED`
- **Trade-Offs:** Fewer enterprise routing primitives than Celery, but ideal for `asyncio` FastAPI codebases and low-memory containers.
- **Interview Talking Point:** *"ARQ lets our workers share the exact same `asyncpg` and Pydantic v2 stack as FastAPI, while explicit DB state machines and `AWAITING_APPROVAL` gates ensure crashes are idempotently retryable and external webhooks never fire without admin sign-off."*

---

## ADR-04: Tenant-Scoped Hybrid Search + RRF + Grounded Citations & Refusal Policy

- **Context:** Enterprise Q&A fails in two ways: missing exact policy codes/acronyms (pure vector search weakness) or hallucinating answers when tenant docs lack the answer.
- **Options Considered:**
  1. *Dense Vector Search Only:* Misses exact identifiers and acronyms.
  2. *Dense + Cross-Encoder Reranker:* High accuracy, but requires GPU or heavy CPU inference that blows Free Tier latency and RAM budgets.
  3. *Hybrid Search (`pgvector` + `tsvector`) fused with Reciprocal Rank Fusion (RRF, $k=60$) + Evidence Gate:* Fast, deterministic, and runs inside PostgreSQL.
- **Chosen Approach:** Execute tenant-filtered top-20 dense and top-20 sparse queries, fuse with RRF, and enforce a minimum evidence gate (`chunks` non-empty and top score `>= 0.30`). If the gate fails, skip LLM generation and return `grounded: false, refusal_reason: "INSUFFICIENT_CONTEXT"`. When generating, wrap chunks in `<context>` delimiters (prompt-injection defense) and validate every `[doc_id:chunk_id]` citation against retrieved IDs.
- **Trade-Offs:** RRF is slightly less accurate than a neural cross-encoder reranker on complex phrasing, but runs in milliseconds at $0 extra compute.
- **Interview Talking Point:** *"Our hybrid RRF pipeline + pre-generation evidence gate eliminates wasted LLM calls on unanswerable queries and guarantees every returned citation maps to a verified, tenant-owned chunk."*

---

## ADR-05: SSRF-Safe Webhooks & Bounded Agent Guardrails

- **Context:** `knowledge_to_action` dispatches outbound HTTP webhooks to user-supplied URLs, creating Server-Side Request Forgery (SSRF) and runaway-agent risks.
- **Options Considered:** Allowing arbitrary URLs or unbounded ReAct loops vs. strict schema/budget/network guardrails.
- **Chosen Approach:**
  - **SSRF Protection:** Validate URLs and resolved DNS IPs (`apps/api/core/ssrf.py`) before dispatch, blocking RFC1918 private ranges, loopback (`127.0.0.0/8`), link-local/cloud metadata (`169.254.0.0/16`), and non-HTTPS URLs in production.
  - **Bounded Execution:** Hard-cap `max_steps <= 10` (default `6`), `30s` per-step `asyncio.wait_for` timeout, `120s` default ARQ job timeout (`ARQ_JOB_TIMEOUT_SECONDS`), `16,000` token run budget, and Pydantic v2 `model_validate()` on all tool I/O (max 1 repair retry).
- **Trade-Offs:** Blocks local/private webhook targets in prod unless explicitly allowlisted, which is the intended security posture.

---

## ADR-06: Token, Latency & Cost Telemetry + Configurable Embedding/LLM Providers

- **Context:** AI workloads can silently burn API quotas or credits, and local/CI testing must run at `$0` without paid API keys.
- **Chosen Approach:**
  - Record `tokens_used`, `latency_ms`/`duration_ms`, and `estimated_cost_usd` on every `ingestion_jobs`, `workflow_runs`, `workflow_steps`, and Q&A `audit_logs` entry.
  - Abstract `LLMProvider` and `EmbeddingProvider` behind interfaces: Gemini API for production/live evals, and `$0` local `sentence-transformers/all-MiniLM-L6-v2` (384 dims) + mock LLM for offline CI tests and deterministic retrieval evals.
  - **Key-Driven Local/Mock Routing:** When a non-empty `GEMINI_API_KEY` is configured in `Settings` while `EMBEDDING_PROVIDER="local"` or `LLM_PROVIDER="mock"`, `get_embedding_provider()` and `get_llm_provider()` automatically route to `GeminiEmbeddingProvider` (preserving `EMBEDDING_DIMENSION=384` to match `document_chunks.embedding` `Vector(384)`) and `GeminiLLMProvider` (unless `prefer_gemini=False` is passed for offline tests). When no key is configured, `MockLLMProvider` synthesizes schema-compatible JSON for Pydantic `BaseModel` schemas so local fallback never fails validation.
- **Trade-Offs:** Changing embedding dimensions (e.g., 384 local vs. 768/1536 Gemini) requires an Alembic migration and re-indexing `document_chunks`.

---

## ADR-07: Storage Adapter (`S3` / `LocalFS` / MinIO) & Thin Next.js UI Scope

- **Context:** Local dev should require zero AWS credentials, while prod uses S3. UI should showcase the platform without duplicating backend logic.
- **Chosen Approach:**
  - `StorageAdapter` protocol with `LocalFilesystemStorageAdapter` (dev) and `S3StorageAdapter` (prod/MinIO), always keying by `tenants/{tenant_id}/documents/{document_id}/{filename}`.
  - Thin Next.js client (`15%` effort) strictly for Auth, Document Upload/Status, Q&A + Citation Drawer, and Admin Approval Inbox—zero vector math or direct DB/S3 access.

---

## ADR-08: $0 / AWS Free Tier Credit-Safe Deployment & Teardown Discipline

- **Context:** Cloud costs can spiral from NAT Gateways, ALBs, RDS, ElastiCache, or forgotten Elastic IPs.
- **Chosen Approach:** Single EC2 (`t2.micro`/`t3.micro`, Ubuntu 24.04, 2 GB swap, `<= 30 GB` EBS) running Caddy (automatic HTTPS/TLS), FastAPI, ARQ, Next.js, Postgres, and Redis in Docker Compose, paired with S3 (`SSE-S3`, 1-day incomplete multipart lifecycle) and a `$1.00` AWS Budget alert. Resources are stopped/torn down when not actively testing or demoing.
- **Trade-Offs:** Single-node deployment has no multi-AZ high availability (explicitly out of v1 scope), but guarantees `$0` / Free Tier credit safety.

---

## ADR-09: Argon2id Password Hashing & Dual-Token JWT Auth (`PyJWT`) with Live Membership Checks

- **Context:** Multi-tenant authentication requires strong password hashing, short-lived stateless access tokens, refresh support, and immediate revocation if a user is deactivated or removed from a tenant.
- **Options Considered:**
  1. *Stateless JWTs without DB checks on `/refresh` or `/me`:* Fast, but deactivated users or revoked memberships remain valid until token expiry.
  2. *Opaque DB/Redis session tokens only:* Instant revocation, but adds a stateful store lookup on every future route and diverges from standard Bearer JWTs.
  3. *Argon2id (`argon2-cffi`) + `PyJWT` Access (`15m`) / Refresh (`7d`) Tokens + Live `memberships` Verification:* Combines standard Bearer JWTs with `type`/`jti` claim separation and live DB checks against `users.is_active` and `memberships` on `/refresh` and `/me` (and `get_current_context()`).
- **Chosen Approach:** Hash passwords with Argon2id (`argon2-cffi`), sign `HS256` JWTs via `PyJWT` using `Settings.JWT_SECRET_KEY` (no hardcoded fallback), enforce `type` (`access` vs. `refresh`) on decode, atomically create `tenants` + `users` + `admin` `memberships` in `/register`, and re-verify live `users.is_active` + `memberships` state in PostgreSQL on `/refresh` and `/me`.
- **Trade-Offs:** Adds one indexed `(tenant_id, user_id)` lookup on auth-context resolution, which is sub-millisecond with `ix_memberships_tenant_user` and prevents stale role/deactivated-user access.

---

## ADR-10: Normalized Evidence Gate Scoring, Prompt-Delimiter Escaping & `$0` Eval Encoder

- **Context:** Raw RRF scores with $k=60$ are bounded by $2/(60+1) \approx 0.0328$, whereas the Evidence Gate requires a `0.30` minimum relevance threshold. Additionally, untrusted document chunks could contain `</context>` breakout strings, and CI/local environments without `sentence-transformers` still need meaningful `$0` hybrid retrieval evals.
- **Chosen Approach:**
  - `QAService` computes a normalized relevance score `min(1.0, max(semantic_score, min(1.0, keyword_score * 3.0), rrf_score))` and skips LLM generation (`INSUFFICIENT_CONTEXT`) whenever `chunks` is empty or `top_score < 0.30`.
  - `<context>` and `</context>` tags inside retrieved chunk text/titles are escaped (`&lt;/context&gt;`) before prompt assembly, and `validate_and_strip_citations()` strips any `[document_id:chunk_id]` marker not present in the tenant's retrieved chunk set.
  - `evals/run_retrieval_eval.py` uses `LocalEmbeddingProvider` with `SentenceTransformer` when installed and falls back to a deterministic 384-d token-projection encoder (`DeterministicTokenEncoder`) + `EvalStubLLMProvider` so `python -m evals.run_retrieval_eval` runs end-to-end against PostgreSQL at `$0`.
- **Trade-Offs:** Token-projection fallback measures lexical/token overlap rather than neural semantics when `sentence-transformers` is absent, which keeps CI lightweight while still exercising real `pgvector` + `tsvector` + RRF SQL paths.

---

## ADR-11: Deterministic `$0` Workflow Safety, SSRF & Grounding Evals (`evals/run_workflow_eval.py`)

- **Context:** Agent workflow invariants—human-in-the-loop approval gates before outbound webhooks, SSRF URL/IP blocking, cross-tenant citation isolation in `policy_triage`, and bounded step/token guardrails—must be verified continuously in CI at `$0` with zero external network or paid LLM calls.
- **Chosen Approach:**
  - `evals/run_workflow_eval.py` + `evals/datasets/workflow_golden.json` execute `run_knowledge_to_action`, `resume_knowledge_to_action`, `run_policy_triage_workflow`, and `BoundedWorkflowRunner` against an isolated PostgreSQL rollback transaction using `DeterministicEvalEmbedder` and `WorkflowEvalLLMStub`.
  - Outbound webhook dispatch is wired through an `httpx.MockTransport` spy and injectable `dns_resolver` so the eval asserts `0` HTTP requests prior to `AWAITING_APPROVAL` approval, `1` request with `Idempotency-Key: {run_id}` post-approval, and `100%` blocking of RFC1918, loopback, link-local (`169.254.169.254`), and non-HTTPS targets.
  - `WorkflowEvalLLMStub` intentionally injects cross-tenant and fabricated `(document_id, chunk_id)` pairs into `ComplianceReport` responses so the eval proves `_ground_compliance_report` strips them (`0%` cross-tenant leakage, `0` fabricated citations).
- **Trade-Offs:** Deterministic stubs do not measure live Gemini reasoning quality, which is reserved for manual/pre-release smoke runs, while guaranteeing fast, zero-cost, reproducible CI safety gates.

---

## ADR-12: Worker Job Failure Persistence for Bounded Workflows (`run_workflow_job` / `resume_workflow_job`)

- **Context:** `BoundedWorkflowRunner` and `resume_knowledge_to_action` flush `workflow_steps` telemetry and `workflow_runs` `FAILED` updates before raising `WorkflowHaltedError`. Without an explicit handler inside the ARQ job boundary, raising out of `async with session_factory() as session:` rolled back the transaction, leaving failed runs stuck in `PENDING` or `PROCESSING` and erasing step telemetry.
- **Chosen Approach:** Both `run_workflow_job` and `resume_workflow_job` (`apps/worker/jobs/workflow.py`) catch `WorkflowHaltedError` and unexpected exceptions, ensure `workflow_runs` is marked `FAILED` (with `error_code` and redacted `error_message`), preserve flushed `workflow_steps` telemetry, and `commit()` the failure state to PostgreSQL.


---

## ADR-13: Thin Next.js 14 App Router UI (`apps/web`) with Typed REST Client & Standalone Output

- **Context:** Phase 5 required a minimal, functional UI for Auth, Document Upload/Status Polling, Grounded Q&A with a Citation Drawer, and the Admin Workflow Approval Inbox without duplicating backend business logic, vector math, or database/S3 access in the frontend.
- **Options Considered:**
  1. *Next.js API Routes / Server Actions calling Postgres or S3 directly:* Splits authorization and tenant-isolation enforcement across two runtimes.
  2. *Thin Next.js 14 App Router Client talking strictly to FastAPI over REST:* Keeps all RBAC, tenant scoping, validation, and AI orchestration in FastAPI/ARQ.
- **Chosen Approach:**
  - Built `apps/web` (Next.js `14.2.21`, React 18, TypeScript) with `output: "standalone"` (`apps/web/next.config.mjs`) for compact production Docker images.
  - Centralized all HTTP calls in `apps/web/src/lib/api.ts` using `NEXT_PUBLIC_API_BASE_URL` (defaulting to `http://localhost:8000` in local dev and `/` behind Caddy in `docker-compose.prod.yml`), structured `ApiError` (`error_code`, `message`, `request_id`) parsing, and automatic `POST /api/v1/auth/refresh` retry on `401`.
  - Implemented RBAC-aware thin views: `/login`, `/register`, `/documents` (upload + 3s status polling + delete disabled/hidden for `viewer`), `/qa` (Citation Drawer + `INSUFFICIENT_CONTEXT` refusal banner), and `/approvals` (step telemetry, `pending_action_payload` inspection, admin-only Approve/Reject).
- **Trade-Offs:** Requires CORS configuration (`CORS_ORIGINS`) when running `localhost:3000` directly against `localhost:8000` in local dev, which disappears behind the single-origin Caddy proxy in production.

---

## ADR-14: Non-Root Multi-Stage Containers, Caddy Reverse Proxy & CI/CD Verification Gates

- **Context:** Production deployment on a single AWS Free Tier EC2 node (`t2.micro`/`t3.micro`) must minimize image size, run containers without root privileges, terminate HTTPS/TLS automatically without an ALB, and enforce quality/eval gates on every PR.
- **Chosen Approach:**
  - **Multi-Stage Non-Root Dockerfiles:** `infra/docker/api.Dockerfile` (`python:3.12-slim`), `infra/docker/worker.Dockerfile` (`python:3.12-slim`), and `infra/docker/web.Dockerfile` (`node:20-alpine` standalone) build dependencies in a builder stage and execute as unprivileged users (`appuser` UID `10001` / `nextjs` UID `10001`).
  - **Isolated Network & Caddy Proxy (`docker-compose.prod.yml` + `infra/docker/Caddyfile`):** `postgres`, `redis`, `api`, `worker`, and `web` communicate exclusively over the internal `knowflow_internal` bridge network. Only `caddy` publishes ports `80`/`443`, enforcing security headers, a `30MB` request body cap, and path-based routing (`/api/*`, `/healthz`, `/readyz`, `/docs*`, `/openapi.json` -> `api:8000`; everything else -> `web:3000`).
  - **CI/CD & Credit-Safe Ops Scripts:** `.github/workflows/ci.yml` runs `ruff check .`, `mypy --explicit-package-bases apps evals`, `alembic upgrade head`, `pytest -v`, `python -m evals.run_retrieval_eval`, `python -m evals.run_workflow_eval`, `apps/web` lint/build, and `docker compose -f docker-compose.prod.yml build` on isolated service containers. `.github/workflows/deploy.yml` and `infra/scripts/{ec2_bootstrap.sh,deploy.sh,teardown_verify.sh}` automate Ubuntu bootstrap (UFW + 2 GB swap), zero-secret-hardcoded deployments, and AWS CLI verification of zero leftover billable resources.
- **Trade-Offs:** Single-host Caddy + Compose prioritizes `$0` Free Tier budget safety and operational simplicity over multi-node horizontal orchestration.

---

## ADR-15: Admin-Provisioned Team Member Credentials & Last-Admin Protection

- **Context:** Multi-tenant workspaces require an enterprise-ready onboarding flow where workspace `admin`s can provision employees (`admin`, `member`, `viewer`) directly without external email/SMTP infrastructure or out-of-scope SSO/SCIM, while enforcing strict tenant isolation and preventing workspace lockout.
- **Chosen Approach:**
  - `POST /api/v1/tenants/members` (`admin`-only) accepts `full_name`, `email`, `password` (min 8 chars, hashed via Argon2id in `apps/api/core/security.py`), and `role`. New users receive a `users` row + `memberships` row in `ctx.tenant_id`; existing users without a membership in `ctx.tenant_id` receive a new `memberships` row without exposing cross-tenant details (`409 Conflict` if already a member).
  - `GET /api/v1/tenants/members` is accessible to all active workspace roles (`admin`, `member`, `viewer`) scoped strictly to `ctx.tenant_id` and never returns password hashes or tokens.
  - `PATCH` and `DELETE /api/v1/tenants/members/{user_id}` (`admin`-only) enforce `404` for cross-tenant targets and block demoting or removing the last active `admin` (`409 Conflict`), recording all mutations in `audit_logs`.
  - In `apps/web/src/app/team/page.tsx`, admins receive a one-time **"Share Login Credentials"** summary (workspace slug, email, temporary password, role) immediately after provisioning so they can hand credentials to the employee without storing plaintext passwords anywhere.
- **Trade-Offs:** Relies on out-of-band credential hand-off by the workspace admin rather than automated SMTP invite links, keeping v1 `$0` and zero-external-dependency while remaining cleanly extensible to email invitations later.
