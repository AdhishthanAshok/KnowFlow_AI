# KnowFlow AI — Project Status

**Status:** All Phases Complete (`T1.1`–`T5.4` / Phases 1–5 Done)  
**Remaining v1 Implementation Phases:** None — all v1 implementation phases are complete  
**Last Updated:** 2026-12-14

---

## Completed Milestones Summary

| Milestone | Tasks | Summary | Status |
| :--- | :--- | :--- | :--- |
| **Foundation** | `S1.1`–`S2.2` | Engineering guardrails (`AGENTS.md`), `.gitignore`, `docs/01-*`–`05-*`, architecture/DB diagrams, and ADRs (`project_decision.md`) | Complete |
| **Phase 1** | `T1.1`–`T1.5` | Project scaffolding, `BaseSettings`, structured JSON logging, `/healthz`/`/readyz`, 9 SQLAlchemy 2.x async models + Alembic `0001_initial`, Argon2id + `PyJWT` auth, RBAC & multi-tenant isolation | Complete |
| **Phase 2** | `T2.1`–`T2.5` | `LocalFS`/`S3` storage adapter, `/api/v1/documents` upload/list/detail/delete (`202` + SHA-256 idempotency), PDF/DOCX/MD/TXT parser & token-aware chunker, `EmbeddingProvider`, ARQ `ingest_document_job` | Complete |
| **Phase 3** | `T3.1`–`T3.4` | Tenant-scoped hybrid search (`pgvector` + `tsvector` + RRF), `LLMProvider`, `/api/v1/qa/query` with Evidence Gate & citation verification, `$0` retrieval & isolation eval suite | Complete |
| **Phase 4** | `T4.1`–`T4.5` | `BoundedWorkflowRunner` (`max_steps`, timeout, token budget, repair retry), `policy_triage`, `knowledge_to_action` with `AWAITING_APPROVAL` gate & SSRF validator, `/api/v1/workflows/runs` + admin `/approve`/`/reject`, `$0` workflow safety eval | Complete |
| **Phase 5** | `T5.1`–`T5.4` | Thin Next.js 14 UI (`apps/web`: auth, documents, Q&A + Citation Drawer, admin approval inbox), multi-stage non-root Dockerfiles, Caddy reverse proxy, `docker-compose.prod.yml`, GitHub Actions CI/CD, and AWS Free Tier bootstrap/deploy/teardown scripts | Complete |

---

## Completed Tasks

### Step 1: Foundation, Guardrails & Architecture Docs
- [x] **S1.1 — Engineering Guardrails & Rules (`AGENTS.md`)** — Defined multi-tenant invariants, sync/async boundaries, idempotent job state machines, grounded AI & bounded agent rules, security/secrets hygiene, repo structure, coding conventions, and AI agent verification gates.
- [x] **S1.2 — Repository Ignore Rules (`.gitignore`)** — Configured production-grade ignores for `.env*` secrets, Python/FastAPI/ARQ, pytest/ruff/mypy/eval caches, Next.js/Node, local uploads/DB/MinIO volumes, Docker logs, and IDE/OS artifacts.
- [x] **S1.3 — Product & Requirements (`docs/01-product-and-requirements.md`)** — Documented v1 functional/non-functional requirements, RBAC permission matrix (`admin`, `member`, `viewer`), reliability/telemetry expectations, and strict v1 scope boundaries.
- [x] **S1.4 — System Architecture, Contracts & Runbook (`docs/02-*`–`docs/05-*`)** — Specified end-to-end architecture, 5-layer isolation, PostgreSQL 16 + `pgvector` schema & `/api/v1` REST contracts, RAG/agent workflows, and `$0` local/AWS Free Tier deployment runbook.

### Step 2: Detailed Architecture & Decisions
- [x] **S2.1 — Detailed Architecture & DB Design (`docs/architecture.md`, `docs/database-design.md`)** — Added Mermaid system, ingestion, RAG, ER, and state-machine diagrams.
- [x] **S2.2 — Architectural Decisions (`project_decision.md`)** — Recorded ADRs covering multi-tenant isolation, `pgvector` + `tsvector`, ARQ/Redis state machines, hybrid RRF + evidence gate, SSRF/agent guardrails, telemetry/providers, storage/UI scope, AWS Free Tier teardown, auth, evals, and production hardening.

### Phase 1: Core Infrastructure, Database Schema & Auth/RBAC Skeleton (`T1.1`–`T1.5`)
- [x] **T1.1 — Project Scaffolding, Tooling & Local Docker Compose** — Configured Python 3.12 (`pyproject.toml` with `ruff`, `mypy`, `pytest`), `.env.example`, `docker-compose.yml` (`pgvector/pgvector:pg16` + `redis:7-alpine`), `apps/api` & `apps/worker` skeletons, `tests/conftest.py`, and `tests/test_smoke.py`.
- [x] **T1.2 — Settings (`BaseSettings`), Structured JSON Logging & Health Probes** — Implemented `apps/api/core/config.py`, `apps/api/core/logging.py` (single-line JSON + secret redaction), `apps/api/core/exceptions.py`, `apps/api/routers/health.py` (`/healthz`, `/readyz`), `apps/api/main.py`, and `tests/api/test_health.py`.
- [x] **T1.3 — SQLAlchemy 2.x Async Models & Alembic Initial Migration** — Implemented `apps/api/db/session.py`, `apps/api/db/base.py`, all 9 ORM models in `apps/api/models/`, Alembic initial migration `0001_initial.py` (`pgcrypto`, `vector`, composite/`HNSW`/`GIN` indexes), isolated rollback fixture in `tests/conftest.py`, and `tests/db/test_migrations.py`.
- [x] **T1.4 — Auth & Membership Service (`/api/v1/auth/*`)** — Implemented Argon2id password hashing & `PyJWT` access (`15m`)/refresh (`7d`) tokens (`apps/api/core/security.py`), Pydantic v2 auth schemas (`apps/api/schemas/auth.py`), tenant-scoped `AuthRepository` (`apps/api/repositories/auth_repo.py`), `AuthService` & `/api/v1/auth/{register,login,refresh,me}` (`apps/api/services/auth_service.py`, `apps/api/routers/auth.py`), and `tests/api/test_auth.py`.
- [x] **T1.5 — RBAC Dependencies & Multi-Tenant Isolation Harness** — Implemented `get_current_context()`, `require_role(*roles)`, tenant member management endpoints (`apps/api/dependencies/auth.py`, `apps/api/routers/tenants.py`, `apps/api/services/tenant_service.py`, `apps/api/repositories/tenant_repo.py`), and `tests/api/test_rbac_isolation.py`.

### Phase 2: Object Storage & Async Document Ingestion Pipeline (`T2.1`–`T2.5`)
- [x] **T2.1 — Object Storage Adapter (`LocalFS` & `S3`)** — Implemented `StorageAdapter`, `LocalFilesystemStorageAdapter`, and `S3StorageAdapter` (`apps/api/adapters/storage.py`) enforcing `tenants/{tenant_id}/documents/{document_id}/...` keys.
- [x] **T2.2 — Document Upload, List, Detail & Delete API (`/api/v1/documents`)** — Implemented `DocumentRepository`, `DocumentService`, and `/api/v1/documents` endpoints with SHA-256 idempotency, RBAC, and `202 Accepted` ARQ enqueueing.
- [x] **T2.3 — Document Parsing, Normalization & Token-Aware Chunking** — Implemented `.pdf`/`.docx`/`.md`/`.txt` parser and 500-token/50-overlap chunker (`apps/worker/ingestion/parser.py`, `apps/worker/ingestion/chunker.py`).
- [x] **T2.4 — Configurable `EmbeddingProvider` (Local + Gemini API)** — Implemented `LocalEmbeddingProvider` and `GeminiEmbeddingProvider` (`apps/api/adapters/embeddings.py`) with bounded retries and token/cost telemetry.
- [x] **T2.5 — ARQ `ingest_document_job` Worker** — Implemented `WorkerSettings` and idempotent `ingest_document_job` (`apps/worker/main.py`, `apps/worker/jobs/ingest.py`, `apps/api/repositories/chunk_repo.py`).

### Phase 3: Grounded Hybrid-Search RAG & Retrieval Evals (`T3.1`–`T3.4`)
- [x] **T3.1 — Tenant-Scoped Hybrid Search Repository (`pgvector` + `tsvector` + RRF)** — Implemented `ChunkRepository.hybrid_search()` (`apps/api/repositories/chunk_repo.py`) with pre-filtered `tenant_id` dense + sparse subqueries fused via RRF ($k=60$).
- [x] **T3.2 — Configurable `LLMProvider` (Gemini API + Mock)** — Implemented `GeminiLLMProvider` and `MockLLMProvider` (`apps/api/adapters/llm.py`) with structured JSON support, bounded retries, and telemetry.
- [x] **T3.3 — Grounded Q&A Service & Endpoint (`POST /api/v1/qa/query`)** — Implemented `AuditRepository` (`apps/api/repositories/audit_repo.py`), `apps/api/schemas/qa.py`, `QAService` (`apps/api/services/qa_service.py`), `apps/api/routers/qa.py`, and `tests/api/test_qa.py` with `< 0.30` Evidence Gate (`INSUFFICIENT_CONTEXT`), `<context>` delimiter escaping, hallucinated `[doc_id:chunk_id]` stripping, and `audit_logs` telemetry.
- [x] **T3.4 — Deterministic Retrieval & Groundedness Eval Suite (`evals/`)** — Created 2-tenant HR/Finance golden dataset (`evals/datasets/qa_golden.json`) and `$0` eval runner (`evals/run_retrieval_eval.py`) verifying Recall@5 (`>= 0.85`), 0% cross-tenant leakage across 20 adversarial queries, refusal accuracy, and citation grounding.

### Phase 4: Bounded Agent Workflows & Human-in-the-Loop Approval Gates (`T4.1`–`T4.5`)
- [x] **T4.1 — Workflow Repositories & Bounded Runner Guardrails** — Implemented `WorkflowRepository` (`apps/api/repositories/workflow_repo.py`), `apps/api/schemas/workflows.py`, and `BoundedWorkflowRunner` (`apps/worker/workflows/runner.py`) enforcing `max_steps` (default 6, hard cap 10), `30s` per-step timeout, `16,000` token budget, and Pydantic v2 `model_validate()` with max 1 repair retry.
- [x] **T4.2 — `policy_triage` Workflow** — Implemented `run_policy_triage_workflow` (`apps/worker/workflows/policy_triage.py`) with tenant-scoped policy retrieval, `<context>` delimiter escaping, grounded `ComplianceReport` citation filtering, and per-step telemetry in `workflow_steps`.
- [x] **T4.3 — `knowledge_to_action` Workflow, SSRF Validator & `AWAITING_APPROVAL` Gate** — Implemented `validate_webhook_url` (`apps/api/core/ssrf.py`) and `run_knowledge_to_action` / `resume_knowledge_to_action` (`apps/worker/workflows/knowledge_to_action.py`) pausing at `AWAITING_APPROVAL` before any HTTP call and sending `Idempotency-Key: {run_id}` post-approval.
- [x] **T4.4 — Workflow REST Endpoints & Admin Approval Flow (`/api/v1/workflows/runs`)** — Implemented `WorkflowService`, `/api/v1/workflows/runs` endpoints (`apps/api/routers/workflows.py`), and ARQ `execute_workflow_job` / `resume_workflow_job` (`apps/worker/jobs/workflow.py`) with admin-only `/approve` & `/reject` RBAC and `audit_logs`.
- [x] **T4.5 — Agent Workflow Evals** — Created `evals/datasets/workflow_golden.json`, `evals/run_workflow_eval.py`, and `tests/worker/test_workflow_eval.py` verifying `$0` deterministic approval-gate safety (`0` pre-approval HTTP calls), SSRF blocking, `policy_triage` cross-tenant/fabricated citation stripping, and `MAX_STEPS_EXCEEDED` / `BUDGET_EXCEEDED` guardrails.
- [x] **Post-Phase 4 Runtime Hardening (`GEMINI_API_KEY` Routing & Worker Failure Persistence)** — Updated `get_embedding_provider` and `get_llm_provider` (`apps/api/adapters/embeddings.py`, `apps/api/adapters/llm.py`) to route `local`/`mock` modes to Gemini (matching `Vector(384)`) when `GEMINI_API_KEY` is configured while preserving offline `$0` fallback and schema-compatible `MockLLMProvider` JSON synthesis; fixed `run_workflow_job` and `resume_workflow_job` (`apps/worker/jobs/workflow.py`) to commit `FAILED` status, `error_code`, and `workflow_steps` telemetry on `WorkflowHaltedError` instead of rolling back.

### Phase 5: Thin Next.js UI & Production Hardening (`T5.1`–`T5.4`)
- [x] **T5.1 — Thin Next.js App Skeleton & Auth UI (`apps/web`)** — Scaffolded Next.js 14 (TypeScript, App Router, Node 20) in `apps/web` with typed REST client (`apps/web/src/lib/api.ts`) supporting structured error parsing and `POST /api/v1/auth/refresh` auto-retry on `401`, `AuthProvider` (`apps/web/src/lib/auth-context.tsx`), collapsible `AppShell` (`apps/web/src/components/app-shell.tsx`), `/login`, `/register`, and protected workspace routes (`/documents`, `/qa`, `/approvals`) verified against `GET /api/v1/auth/me`.
- [x] **T5.2 — Document Upload & Status Polling UI (`apps/web`)** — Implemented `documentsApi` in `apps/web/src/lib/api.ts` and `/documents` workspace (`apps/web/src/app/documents/page.tsx`) with multipart upload (`.pdf`, `.docx`, `.md`, `.txt`, `<= 25 MB`, `202 Accepted` + duplicate handling), RBAC-aware controls (`viewer` read-only), search/status filtering, automatic polling for `PENDING`/`PROCESSING` jobs, `Inspect` detail modal with `latest_job` telemetry, and `DELETE /api/v1/documents/{document_id}` confirmation.
- [x] **T5.3 — Grounded Q&A Chat & Admin Approval Inbox (`apps/web`)** — Implemented `qaApi` and `workflowsApi` in `apps/web/src/lib/api.ts`, `/qa` Grounded Q&A Chat & Citation Drawer (`apps/web/src/app/qa/page.tsx`) with `INSUFFICIENT_CONTEXT` refusal banners and structured error handling, and `/approvals` Workflow Runs & Admin Approval Inbox (`apps/web/src/app/approvals/page.tsx`) with status filtering, step telemetry, `pending_action_payload` inspection, and admin-only Approve/Reject controls.
- [x] **T5.4 — Production Dockerfiles, Caddy, CI/CD & AWS Free Tier Scripts** — Added `.dockerignore`, multi-stage non-root Dockerfiles (`infra/docker/api.Dockerfile`, `infra/docker/worker.Dockerfile`, `infra/docker/web.Dockerfile`), `infra/docker/Caddyfile`, `docker-compose.prod.yml` (internal bridge network, zero hardcoded secrets), GitHub Actions workflows (`.github/workflows/ci.yml`, `.github/workflows/deploy.yml`), and executable `$0` AWS Free Tier scripts (`infra/scripts/ec2_bootstrap.sh`, `infra/scripts/deploy.sh`, `infra/scripts/teardown_verify.sh`).

---

## Remaining / Upcoming Phases

- **None** — all v1 implementation phases (`T1.1`–`T5.4` / Phases 1–5) are complete.
