# KnowFlow AI — Implementation Roadmap & Task Tracker

## Current Status & Next Task

- **Current Phase:** Phase 6 — User Logins, Persistent Chat Memory & End-to-End AWS Deployment Flow (`T6.2`, `T6.3`, `T6.4` & `T6.5` Complete; `T6.1` awaiting final verification)
- **Next Task to Execute:** `T6.1` final `/login` & `/register` UI verification (Phase 6 / Draft 2 remaining item)
- **Workflow Rule:** Implement, test (`ruff check`, `pytest`), review, and commit **one task at a time** in strict dependency order.

---

## Completed Foundation (Step 1 & Step 2)

- [x] **S1.1 Engineering Guardrails (`AGENTS.md`)** — Multi-tenant invariants, sync/async boundaries, state machines, AI guardrails, and repo structure.
- [x] **S1.2 Repository Ignore Rules (`.gitignore`)** — Python, Next.js, `.env*`, Docker, and local storage ignores.
- [x] **S1.3 Product & Requirements (`docs/01-product-and-requirements.md`)** — v1 personas, RBAC matrix, FR/NFRs, and strict v1 scope exclusions.
- [x] **S1.4 System & Contract Specs (`docs/02-*` to `docs/05-*`)** — Architecture, PostgreSQL + `pgvector` contracts, RAG/agent workflows, and `$0` AWS Free Tier runbook.
- [x] **S2.1 Detailed Architecture & DB Design (`docs/architecture.md`, `docs/database-design.md`)** — Mermaid system, ingestion, RAG, ER, and state machine diagrams.
- [x] **S2.2 Architectural Decisions (`project_decision.md`)** — ADRs with trade-offs and interview talking points.

---

## Phase 1: Core Infrastructure, Database Schema & Auth/RBAC Skeleton

- [x] **T1.1 — Project Scaffolding, Tooling & Local Docker Compose**
  - **Objective:** Create Python 3.12 project configuration (`ruff`, `mypy`, `pytest`), `.env.example`, `docker-compose.yml` (`postgres` pgvector:pg16, `redis` 7-alpine), and minimal `apps/api`, `apps/worker`, `tests/` package skeletons.
  - **Files / Modules Affected:** `pyproject.toml`, `.env.example`, `docker-compose.yml`, `apps/api/__init__.py`, `apps/worker/__init__.py`, `tests/conftest.py`.
  - **Dependencies:** None.
  - **Acceptance Criteria:** `docker compose up -d postgres redis` starts cleanly; `ruff check .` and `pytest` run with 0 errors.
  - **Required Tests:** Smoke test in `tests/test_smoke.py` verifying test runner and Python 3.12 environment.

- [x] **T1.2 — Settings (`BaseSettings`), Structured JSON Logging & Health Probes**
  - **Objective:** Implement Pydantic v2 `BaseSettings` config, single-line JSON logger (`request_id`, `tenant_id`, `user_id`, `job_id`, `event`), FastAPI app factory with domain exception handler (`error_code`, `message`, `request_id`), `/healthz`, and `/readyz`.
  - **Files / Modules Affected:** `apps/api/core/config.py`, `apps/api/core/logging.py`, `apps/api/core/exceptions.py`, `apps/api/routers/health.py`, `apps/api/main.py`.
  - **Dependencies:** `T1.1`.
  - **Acceptance Criteria:** `/healthz` returns `200`; `/readyz` checks Postgres `SELECT 1` and Redis `PING` (`200` when up, `503` when down); secrets are never logged.
  - **Required Tests:** `tests/api/test_health.py` (unit/integration tests for `/healthz`, `/readyz` up and mocked down, and JSON log fields).

- [x] **T1.3 — SQLAlchemy 2.x Async Models & Alembic Initial Migration**
  - **Objective:** Implement async engine/session factory (`asyncpg`), all 9 SQLAlchemy ORM models (`tenants`, `users`, `memberships`, `documents`, `ingestion_jobs`, `document_chunks`, `workflow_runs`, `workflow_steps`, `audit_logs`), and Alembic initial migration enabling `pgcrypto` + `vector` and creating all composite, `HNSW`, and `GIN` indexes.
  - **Files / Modules Affected:** `apps/api/db/session.py`, `apps/api/db/base.py`, `apps/api/models/*.py`, `alembic.ini`, `apps/api/migrations/env.py`, `apps/api/migrations/versions/0001_initial.py`.
  - **Dependencies:** `T1.2`.
  - **Acceptance Criteria:** `alembic upgrade head` and `alembic downgrade base` succeed cleanly against Postgres 16 + `pgvector`; every tenant-owned table has `tenant_id NOT NULL` and `tenant_id`-leading indexes.
  - **Required Tests:** `tests/db/test_migrations.py` + transactional rollback test fixture in `tests/conftest.py` using an isolated test DB.

- [x] **T1.4 — Auth & Membership Service (`/api/v1/auth/*`)**
  - **Objective:** Implement password hashing (Argon2/bcrypt), JWT access (`15m`) & refresh (`7d`) tokens, atomic tenant+admin registration, login, refresh, and `/me` endpoints via `AuthService` and `AuthRepository`.
  - **Files / Modules Affected:** `apps/api/core/security.py`, `apps/api/schemas/auth.py`, `apps/api/repositories/auth_repo.py`, `apps/api/services/auth_service.py`, `apps/api/routers/auth.py`.
  - **Dependencies:** `T1.3`.
  - **Acceptance Criteria:** `/register` atomically creates `tenants`, `users`, and `memberships` (`admin`); `/login` validates `tenant_slug` membership; `/refresh` issues new access token; auth endpoints `< 150ms`.
  - **Required Tests:** `tests/api/test_auth.py` (register, login, invalid password, inactive user, wrong `tenant_slug`, token refresh).

- [x] **T1.5 — RBAC Dependencies & Multi-Tenant Isolation Harness**
  - **Objective:** Implement `get_current_context()` (JWT + live DB membership check) and `require_role(*roles)` dependencies, plus admin member-invite/role-update endpoints.
  - **Files / Modules Affected:** `apps/api/dependencies/auth.py`, `apps/api/routers/tenants.py`, `apps/api/services/tenant_service.py`.
  - **Dependencies:** `T1.4`.
  - **Acceptance Criteria:** `viewer`/`member` receive `403` on `admin` routes; client-supplied `tenant_id` is ignored; invalid/forged tokens return `401`.
  - **Required Tests:** `tests/api/test_rbac_isolation.py` (negative cross-tenant and cross-role matrix tests).

---

## Phase 2: Object Storage & Async Document Ingestion Pipeline

- [x] **T2.1 — Object Storage Adapter (`LocalFS` & `S3`)**
  - **Objective:** Define `StorageAdapter` protocol and implement `LocalFilesystemStorageAdapter` (dev/test) and `S3StorageAdapter` (prod/MinIO) enforcing `tenants/{tenant_id}/documents/{document_id}/{filename}` keys.
  - **Files / Modules Affected:** `apps/api/adapters/storage.py`.
  - **Dependencies:** `T1.2`.
  - **Acceptance Criteria:** Rejects path traversal or keys not prefixed with `tenants/{tenant_id}/`; supports `put_bytes`, `get_bytes`, and `delete_object`.
  - **Required Tests:** `tests/unit/test_storage_adapter.py` (round-trip put/get/delete + cross-tenant key rejection).

- [x] **T2.2 — Document Upload, List, Detail & Delete API (`/api/v1/documents`)**
  - **Objective:** Implement `DocumentRepository`, `DocumentService`, and `/api/v1/documents` routes: validate extension/MIME and `<= 25 MB`, compute SHA-256, store raw file, insert `documents` + `ingestion_jobs` (`PENDING`), enqueue ARQ job, and return `202 Accepted`.
  - **Files / Modules Affected:** `apps/api/schemas/documents.py`, `apps/api/repositories/document_repo.py`, `apps/api/services/document_service.py`, `apps/api/routers/documents.py`.
  - **Dependencies:** `T1.5`, `T2.1`.
  - **Acceptance Criteria:** Upload returns `202` in `< 300ms`; duplicate `(tenant_id, file_sha256)` handled idempotently; `viewer` cannot upload/delete (`403`); Tenant A cannot view/delete Tenant B docs (`404`).
  - **Required Tests:** `tests/api/test_documents.py` (upload, list pagination, cross-tenant 404 negative test, oversized/bad-MIME 400/413, RBAC).

- [x] **T2.3 — Document Parsing, Normalization & Token-Aware Chunking**
  - **Objective:** Build parser for `.pdf` (`pypdf`), `.docx` (`python-docx`), `.md`, and `.txt`, whitespace normalizer, and recursive token-aware chunker (`500` tokens, `50` overlap, merge `< 40` tokens) preserving page/section metadata.
  - **Files / Modules Affected:** `apps/worker/ingestion/parser.py`, `apps/worker/ingestion/chunker.py`.
  - **Dependencies:** `T1.1`.
  - **Acceptance Criteria:** Corrupt files raise structured `ParseError`; chunks respect token bounds and preserve metadata.
  - **Required Tests:** `tests/unit/test_parser_chunker.py` (PDF/DOCX/MD/TXT fixtures, tiny-chunk merge, corrupt file error).

- [x] **T2.4 — Configurable `EmbeddingProvider` (Local + Gemini API)**
  - **Objective:** Implement `EmbeddingProvider` interface with `$0` local `sentence-transformers/all-MiniLM-L6-v2` (384 dims) and Gemini API adapter with bounded exponential retries, timeout, and token/cost telemetry.
  - **Files / Modules Affected:** `apps/api/adapters/embeddings.py`.
  - **Dependencies:** `T1.2`.
  - **Acceptance Criteria:** Returns normalized float vectors matching configured dimension plus `tokens_used` and `estimated_cost_usd`.
  - **Required Tests:** `tests/unit/test_embeddings.py` (mocked Gemini retry on 429/timeout + local embedding dimension check).

- [x] **T2.5 — ARQ `ingest_document_job` Worker**
  - **Objective:** Configure `WorkerSettings` (`max_tries=3`, backoff `10s/30s/90s`, timeout `120s`) and implement `ingest_document_job` (`PENDING -> PROCESSING -> COMPLETED | FAILED`), atomically replacing `document_chunks` for `(tenant_id, document_id)` and recording telemetry.
  - **Files / Modules Affected:** `apps/worker/main.py`, `apps/worker/jobs/ingest.py`, `apps/api/repositories/chunk_repo.py`.
  - **Dependencies:** `T2.2`, `T2.3`, `T2.4`.
  - **Acceptance Criteria:** Re-running the same `job_id` produces zero duplicate chunks; failures record `error_code`, `error_message`, and `FAILED` status on both `ingestion_jobs` and `documents`.
  - **Required Tests:** `tests/worker/test_ingest_job.py` (happy path, idempotent re-run, parse failure -> `FAILED`).

---

## Phase 3: Grounded Hybrid-Search RAG & Retrieval Evals

- [x] **T3.1 — Tenant-Scoped Hybrid Search Repository (`pgvector` + `tsvector` + RRF)**
  - **Objective:** Implement `ChunkRepository.hybrid_search(tenant_id, query_text, query_embedding, top_k)` executing pre-filtered `pgvector` cosine top-20 and `tsvector` GIN top-20 subqueries fused via RRF ($k=60$).
  - **Files / Modules Affected:** `apps/api/repositories/chunk_repo.py`.
  - **Dependencies:** `T2.5`.
  - **Acceptance Criteria:** `WHERE tenant_id = :tenant_id` is applied inside both subqueries before `ORDER BY`/`LIMIT`; returns ranked chunks with cosine, keyword, and RRF scores.
  - **Required Tests:** `tests/db/test_hybrid_search.py` (2-tenant seeded DB verifying exact keyword + semantic recall and 0% cross-tenant leakage).

- [x] **T3.2 — Configurable `LLMProvider` (Gemini API + Mock)**
  - **Objective:** Implement `LLMProvider` interface with Gemini API adapter (structured JSON + text generation, bounded retries/timeout) and deterministic mock provider for `$0` tests, returning `tokens_used`, `latency_ms`, and `estimated_cost_usd`.
  - **Files / Modules Affected:** `apps/api/adapters/llm.py`.
  - **Dependencies:** `T1.2`.
  - **Acceptance Criteria:** Handles 429/5xx/timeouts with bounded exponential backoff; never logs raw prompts or API keys.
  - **Required Tests:** `tests/unit/test_llm_provider.py` (retry/backoff behavior, timeout error, token/cost calculation).

- [x] **T3.3 — Grounded Q&A Service & Endpoint (`POST /api/v1/qa/query`)**
  - **Objective:** Implement `QAService` and `/api/v1/qa/query`: embed question, run hybrid search, enforce Evidence Gate (`top_score < 0.30` or empty -> `INSUFFICIENT_CONTEXT` refusal without LLM call), wrap context in `<context>` delimiters, validate `[doc_id:chunk_id]` citations, and log to `audit_logs`.
  - **Files / Modules Affected:** `apps/api/schemas/qa.py`, `apps/api/services/qa_service.py`, `apps/api/routers/qa.py`, `apps/api/repositories/audit_repo.py`.
  - **Dependencies:** `T3.1`, `T3.2`.
  - **Acceptance Criteria:** Hallucinated citation IDs are stripped/rejected; unanswerable queries return `grounded: false, refusal_reason: "INSUFFICIENT_CONTEXT"`; `audit_logs` records tokens/latency.
  - **Required Tests:** `tests/api/test_qa.py` (grounded answer, refusal gate, fabricated citation stripping, cross-tenant isolation).

- [x] **T3.4 — Deterministic Retrieval & Groundedness Eval Suite (`evals/`)**
  - **Objective:** Build `evals/datasets/qa_golden.json` and `evals/run_retrieval_eval.py` (2-tenant HR/Finance seed, Recall@5 >= 0.85, 0% cross-tenant leakage across 20 adversarial queries, plus refusal/citation checks).
  - **Files / Modules Affected:** `evals/datasets/qa_golden.json`, `evals/run_retrieval_eval.py`.
  - **Dependencies:** `T3.3`.
  - **Acceptance Criteria:** Runs at `$0` without paid LLM calls and exits non-zero if Recall@5 < 0.85 or any cross-tenant chunk leaks.
  - **Required Tests:** `python -m evals.run_retrieval_eval` passes in CI.

---

## Phase 4: Bounded Agent Workflows & Human-in-the-Loop Approval Gates

- [x] **T4.1 — Workflow Repositories & Bounded Runner Guardrails**
  - **Objective:** Implement `WorkflowRepository` (`workflow_runs`, `workflow_steps`) and bounded execution engine enforcing `max_steps` (default 6, cap 10), `30s` per-step `asyncio.wait_for`, `16,000` token budget, and Pydantic v2 `model_validate()` with max 1 repair retry.
  - **Files / Modules Affected:** `apps/api/repositories/workflow_repo.py`, `apps/worker/workflows/runner.py`, `apps/api/schemas/workflows.py`.
  - **Dependencies:** `T1.3`, `T3.2`.
  - **Acceptance Criteria:** Exceeding `max_steps` or token budget halts run cleanly as `FAILED` with `MAX_STEPS_EXCEEDED` / `BUDGET_EXCEEDED`.
  - **Required Tests:** `tests/worker/test_workflow_runner.py` (step cap, step timeout, token budget, schema repair retry).

- [x] **T4.2 — `policy_triage` Workflow**
  - **Objective:** Implement `policy_triage` (`extract_claims` -> `retrieve_policies` -> `evaluate_compliance`) outputting `ComplianceReport` (`PASS | NEEDS_REVIEW | VIOLATION`, `findings[]` with `document_id`, `chunk_id`, `severity`, `rationale`) and transitioning directly to `COMPLETED`.
  - **Files / Modules Affected:** `apps/worker/workflows/policy_triage.py`.
  - **Dependencies:** `T3.1`, `T4.1`.
  - **Acceptance Criteria:** Retrieval strictly scoped by `tenant_id`; every step logged to `workflow_steps` with tokens/duration/cost.
  - **Required Tests:** `tests/worker/test_policy_triage.py` (mocked LLM end-to-end run + cross-tenant policy isolation).

- [x] **T4.3 — `knowledge_to_action` Workflow, SSRF Validator & `AWAITING_APPROVAL` Gate**
  - **Objective:** Implement `knowledge_to_action` (`plan_research` -> `retrieve_context` -> `draft_action_payload` -> `approval_gate` -> `execute_webhook`) plus SSRF validator blocking RFC1918, loopback, link-local (`169.254.0.0/16`), and non-HTTPS URLs in prod.
  - **Files / Modules Affected:** `apps/worker/workflows/knowledge_to_action.py`, `apps/api/core/ssrf.py`.
  - **Dependencies:** `T4.1`.
  - **Acceptance Criteria:** Always pauses at `AWAITING_APPROVAL` with `pending_action_payload` before any HTTP call; `execute_webhook` sends `Idempotency-Key: {run_id}` only after approval.
  - **Required Tests:** `tests/worker/test_knowledge_to_action.py` + `tests/unit/test_ssrf.py` (private IP/metadata/HTTP rejection + approval gate pause verification).

- [x] **T4.4 — Workflow REST Endpoints & Admin Approval Flow (`/api/v1/workflows/runs`)**
  - **Objective:** Implement `POST /runs` (`202`), `GET /runs`, `GET /runs/{run_id}`, `POST /runs/{run_id}/approve` (`admin` only -> `PROCESSING` + `resume_workflow_job`), and `POST /runs/{run_id}/reject` (`admin` only -> `REJECTED`), all writing `audit_logs`.
  - **Files / Modules Affected:** `apps/api/services/workflow_service.py`, `apps/api/routers/workflows.py`, `apps/worker/jobs/workflow.py`.
  - **Dependencies:** `T4.2`, `T4.3`.
  - **Acceptance Criteria:** `member`/`viewer` receive `403` on `/approve` and `/reject`; approving non-`AWAITING_APPROVAL` run returns `409 Conflict`; cross-tenant access returns `404`.
  - **Required Tests:** `tests/api/test_workflows.py` (trigger, poll, admin approve/reject, non-admin 403, invalid state 409, cross-tenant 404).

- [x] **T4.5 — Agent Workflow Evals**
  - **Objective:** Add deterministic mock-LLM workflow eval verifying `knowledge_to_action` never dispatches outbound HTTP prior to `admin` approval and `policy_triage` cites valid tenant chunks.
  - **Files / Modules Affected:** `evals/run_workflow_eval.py`.
  - **Dependencies:** `T4.4`.
  - **Acceptance Criteria:** Runs cleanly in CI at `$0` with zero external network calls.
  - **Required Tests:** `python -m evals.run_workflow_eval` passes.

---

## Phase 5: Thin Next.js UI & Production Hardening

- [x] **T5.1 — Thin Next.js App Skeleton & Auth UI (`apps/web`)**
  - **Objective:** Scaffold Next.js (Node 20) app with Login/Register pages and FastAPI REST client helper (no business logic or direct DB/S3 access).
  - **Files / Modules Affected:** `apps/web/package.json`, `apps/web/src/lib/api.ts`, `apps/web/src/app/login/page.tsx`, `apps/web/src/app/register/page.tsx`.
  - **Dependencies:** `T1.4`.
  - **Acceptance Criteria:** User can register/login and persist session token to call `/api/v1/auth/me`.
  - **Required Tests:** `npm run build` and `npm run lint` succeed.

- [x] **T5.2 — Document Upload & Status Polling UI (`apps/web`)**
  - **Objective:** Build Documents page with multipart file upload and auto-polling status table (`PENDING` -> `PROCESSING` -> `COMPLETED` | `FAILED`).
  - **Files / Modules Affected:** `apps/web/src/app/documents/page.tsx`.
  - **Dependencies:** `T2.2`, `T5.1`.
  - **Acceptance Criteria:** Displays upload errors, job status badges, and delete action (hidden/disabled for `viewer`).
  - **Required Tests:** `npm run build` and `npm run lint` succeed.

- [x] **T5.3 — Grounded Q&A Chat & Admin Approval Inbox (`apps/web`)**
  - **Objective:** Build Q&A Chat view with Citation Drawer (showing `document_title`, `snippet`, `score`, and refusal banner) and Admin Workflow Approval Inbox (`AWAITING_APPROVAL` inspect + Approve/Reject buttons).
  - **Files / Modules Affected:** `apps/web/src/app/qa/page.tsx`, `apps/web/src/app/approvals/page.tsx`.
  - **Dependencies:** `T3.3`, `T4.4`, `T5.1`.
  - **Acceptance Criteria:** Citations link clearly to source snippets; non-admin users cannot trigger approve/reject actions.
  - **Required Tests:** `npm run build` and `npm run lint` succeed.

- [x] **T5.4 — Production Dockerfiles, Caddy, CI/CD & AWS Free Tier Scripts**
  - **Objective:** Add multi-stage non-root (`appuser`) Dockerfiles for `api`, `worker`, and `web`, `docker-compose.prod.yml`, `Caddyfile`, GitHub Actions `ci.yml` + `deploy.yml`, and EC2 bootstrap/teardown scripts.
  - **Files / Modules Affected:** `infra/docker/api.Dockerfile`, `infra/docker/worker.Dockerfile`, `infra/docker/web.Dockerfile`, `infra/docker/Caddyfile`, `docker-compose.prod.yml`, `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`, `infra/scripts/*.sh`.
  - **Dependencies:** `T3.4`, `T4.5`, `T5.3`.
  - **Acceptance Criteria:** `docker compose build` passes with non-root containers; `ci.yml` runs `ruff`, `mypy`, `pytest`, and `evals/` against isolated service containers; teardown script verifies 0 paid AWS resources.
  - **Required Tests:** `docker compose build` + full `pytest` + `evals` green.

--- 

  #### Phase 6: User Logins, Persistent Chat Memory & End-to-End AWS Deployment Flow (Draft 2)
- [ ] **T6.1 — Multi-Login, User Sign-Up & Workspace Switcher (Backend + `apps/web` Frontend)**
  - **Objective:** Enable individual user login (without forcing an organization slug up front), user/workspace sign-up, and active workspace/membership switching on both the API and `apps/web` UI while preserving strict `tenant_id` scoping and RBAC (`admin`, `member`, `viewer`).
  - **Files / Modules Affected:** `apps/api/schemas/auth.py`, `apps/api/repositories/auth_repo.py`, `apps/api/services/auth_service.py`, `apps/api/routers/auth.py`, `apps/web/src/lib/api.ts`, `apps/web/src/lib/auth-context.tsx`, `apps/web/src/components/app-shell.tsx`, `apps/web/src/app/login/page.tsx`, `apps/web/src/app/register/page.tsx`, `tests/api/test_auth.py`.
  - **Dependencies:** T1.4, T1.5, T5.1.
  - **Acceptance Criteria:** Users can log in with email and password, register/sign up cleanly, and switch active organization/workspace context when permitted; cross-tenant access remains blocked (`401`/`403`/`404`); `apps/web` stays thin with no direct DB/S3 calls and matches the warm-cream design system (`#F5F2EA` / `#FBFAF6` / `#EAE6DC` / `#78856A` / `6px–10px` radii).
  - **Required Tests:** `tests/api/test_auth.py` + `npm run lint` and `npm run build` in `apps/web` + manual `/login` & `/register` UI verification.

- [x] **T6.2 — Persistent Chat Threads & Message Memory (Backend Schema/API + `apps/web` `/qa` History UI)**
  - **Objective:** Persist Q&A chat threads and messages per `tenant_id` and `user_id` in PostgreSQL via an Alembic migration and `/api/v1/qa/threads` endpoints, and wire thread creation, thread switching, and reload-safe conversation history into `/qa` (`apps/web/src/app/qa/page.tsx`).
  - **Files / Modules Affected:** `apps/api/models/*.py`, `apps/api/migrations/versions/*_chat_memory.py`, `apps/api/schemas/qa.py`, `apps/api/repositories/chat_repo.py`, `apps/api/services/qa_service.py`, `apps/api/routers/qa.py`, `apps/web/src/lib/api.ts`, `apps/web/src/app/qa/page.tsx`, `tests/db/test_migrations.py`, `tests/api/test_qa.py`.
  - **Dependencies:** T1.3, T3.3, T5.3, T6.1.
  - **Acceptance Criteria:** Chat threads and messages enforce `tenant_id` + `user_id` isolation, keep bounded turn context with `0.30` evidence gate and `[doc_id:chunk_id]` citation validation, and reload cleanly in `/qa` after page refresh or re-login with citation drawer support.
  - **Required Tests:** `tests/db/test_migrations.py`, `tests/api/test_qa.py`, and `npm run lint` + `npm run build` in `apps/web`.

- [x] **T6.3 — Admin Team / Members Management & Role-Aware Workspace Controls (Backend + `apps/web` Frontend)**
  - **Objective:** Expose tenant member directory (`GET /api/v1/tenants/members` for `admin`/`member`/`viewer`), admin member provisioning (`POST /api/v1/tenants/members` with Argon2id hashing and existing-user multi-tenant attachment), role updates (`PATCH`), and removal (`DELETE`) with last-active-admin protection and `audit_logs`, plus a thin `/team` panel (`apps/web/src/app/team/page.tsx`) with one-time credential hand-off and role-aware controls.
  - **Files / Modules Affected:** `apps/api/routers/tenants.py`, `apps/api/services/tenant_service.py`, `apps/api/repositories/tenant_repo.py`, `apps/web/src/lib/api.ts`, `apps/web/src/components/app-shell.tsx`, `apps/web/src/app/team/page.tsx`, `tests/api/test_rbac_isolation.py`.
  - **Dependencies:** T1.5, T5.2, T5.3, T6.1.
  - **Acceptance Criteria:** Admins can provision users with valid roles (`admin`, `member`, `viewer`) within their `tenant_id` and hand off login credentials; `member` and `viewer` can view the tenant-scoped directory (`200`) but receive `403` on mutations (hidden/disabled in UI); cross-tenant access returns `404`; last active admin cannot be demoted or removed (`409`).
  - **Required Tests:** `tests/api/test_rbac_isolation.py` + `npm run lint` and `npm run build` in `apps/web`.

- [x] **T6.4 — Live AWS S3 Storage Integration & End-to-End Pipeline Verification (Backend + `apps/web` Frontend)**
  - **Objective:** Configure and verify live AWS S3 (`STORAGE_BACKEND=s3`, `AWS_REGION=ap-south-1`, `knowflow-ai-docs-205286070979`, Block Public Access enabled, SSE-S3 active) across upload (`POST /api/v1/documents`), ARQ ingestion (`ingest_document_job`), `/qa` chat with persistent memory, and `/approvals` workflows, confirming clean status and error states in `apps/web`.
  - **Files / Modules Affected:** `.env.example`, `apps/api/adapters/storage.py`, `apps/api/core/config.py`, `apps/web/src/app/documents/page.tsx`, `apps/web/src/app/qa/page.tsx`, `apps/web/src/app/approvals/page.tsx`, `tests/unit/test_storage_adapter.py`, `tests/api/test_workflows.py`.
  - **Dependencies:** T2.1, T2.5, T4.4, T6.2, T6.3.
  - **Acceptance Criteria:** Files upload to S3 under `tenants/{tenant_id}/documents/{document_id}/{filename}`, ingest via ARQ worker, and surface cleanly in `/documents`, `/qa`, and `/approvals`; all Python lint/type/test/eval gates and `apps/web` lint/build pass with zero leaked secrets.
  - **Required Tests:** `.venv/bin/ruff check .`, `.venv/bin/mypy --explicit-package-bases apps evals`, `.venv/bin/pytest -q`, `python -m evals.run_retrieval_eval`, `python -m evals.run_workflow_eval`, and `npm run lint && npm run build` in `apps/web`.

- [x] **T6.5 — Complete AWS EC2 + DuckDNS + Caddy + GitHub CI/CD Flow & Credit-Safe Teardown (Infra + `apps/web` Frontend)**
  - **Objective:** Finalize and verify the full deployment flow across GitHub Actions CI/CD, a single Free Tier EC2 instance (`t3.micro`/`t2.micro` in `ap-south-1`, ports `22`, `80`, `443` only), DuckDNS dynamic domain with Caddy automatic HTTPS, and `apps/web` build/runtime env configuration, plus verified credit-safe stop/teardown checks.
  - **Files / Modules Affected:** `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`, `docker-compose.prod.yml`, `infra/docker/Caddyfile`, `infra/docker/web.Dockerfile`, `infra/scripts/ec2_bootstrap.sh`, `infra/scripts/deploy.sh`, `infra/scripts/teardown_verify.sh`, `apps/web/next.config.*`.
  - **Dependencies:** T5.4, T6.1, T6.2, T6.3, T6.4.
  - **Acceptance Criteria:** CI passes end-to-end; `docker compose -f docker-compose.prod.yml config` is valid; deployed stack serves `web` and `api` (`/healthz` & `/readyz`) over HTTPS on DuckDNS with internal-only DB/Redis; teardown script verifies zero unintended ongoing AWS spend.
  - **Required Tests:** `docker compose -f docker-compose.prod.yml config`, live `/healthz` & `/readyz` checks, `infra/scripts/teardown_verify.sh`, and `npm run lint && npm run build` in `apps/web`.