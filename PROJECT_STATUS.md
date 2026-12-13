# KnowFlow AI — Project Status

**Current Phase:** Phase 3 — Grounded Hybrid-Search RAG & Retrieval Evals (`T3.1`–`T3.4` Complete)  
**Next Up:** `T4.1` — Workflow Repositories & Bounded Runner Guardrails  
**Last Updated:** 2026-12-13

---

## Completed Tasks

### Step 1: Foundation, Guardrails & Architecture Docs
- [x] **Engineering Guardrails & Rules (`AGENTS.md`)** — Defined multi-tenant invariants, sync/async boundaries, idempotent job state machines, grounded AI & bounded agent rules, security/secrets hygiene, repo structure, coding conventions, and AI agent verification gates.
- [x] **Repository Ignore Rules (`.gitignore`)** — Configured production-grade ignores for `.env*` secrets, Python/FastAPI/ARQ, pytest/ruff/mypy/eval caches, Next.js/Node, local uploads/DB/MinIO volumes, Docker logs, and IDE/OS artifacts.
- [x] **Product & Requirements (`docs/01-product-and-requirements.md`)** — Documented v1 functional/non-functional requirements, RBAC permission matrix (`admin`, `member`, `viewer`), reliability/telemetry expectations, and strict v1 scope boundaries.
- [x] **System Architecture (`docs/02-system-architecture.md`)** — Created end-to-end ASCII architecture diagram, sync vs. async latency boundaries, ingestion/RAG/workflow data flows, and 5-layer multi-tenant isolation strategy.
- [x] **Database & API Contracts (`docs/03-database-and-api-contracts.md`)** — Specified PostgreSQL 16 + `pgvector` schema (composite `tenant_id` indexes, HNSW vector index, GIN `tsvector` index, token/latency/cost telemetry columns), job & workflow state machines, `/api/v1` REST contracts, and ARQ worker payload schemas.
- [x] **AI RAG & Agent Workflows (`docs/04-ai-rag-and-agent-workflows.md`)** — Specified parsing/chunking, tenant-scoped hybrid search + RRF, grounded citation & refusal policy, `policy_triage` and `knowledge_to_action` workflows (with `AWAITING_APPROVAL` gate), resilience/prompt-discipline guardrails, and golden-set evaluation plan.
- [x] **Deployment & Runbook (`docs/05-deployment-and-runbook.md`)** — Documented local Docker Compose workflow, GitHub Actions CI/CD (with isolated test DB requirement), `$0` AWS Free Tier deployment (EC2 + Caddy + S3 + credit-protection/teardown checklist), structured JSON observability, and incident runbook.
- [x] **Docs Alignment Audit** — Synced all `docs/01-*` through `docs/05-*` files with the updated `AGENTS.md` (cost/token/latency telemetry, object storage adapter, prompt discipline, test DB isolation, and AWS teardown discipline).

### Step 2: Detailed Architecture & Decisions
- [x] **Detailed Architecture & DB Design (`docs/architecture.md`, `docs/database-design.md`)** — Added Mermaid system, ingestion, RAG, ER, and state-machine diagrams.
- [x] **Architectural Decisions (`project_decision.md`)** — Recorded ADRs covering multi-tenant isolation, `pgvector` + `tsvector`, ARQ/Redis state machines, hybrid RRF + evidence gate, SSRF/agent guardrails, telemetry/providers, storage/UI scope, AWS Free Tier teardown, and Argon2id/JWT auth.

### Phase 1: Core Infrastructure, Database Schema & Auth/RBAC Skeleton (`T1.1`–`T1.4`)
- [x] **T1.1 — Project Scaffolding, Tooling & Local Docker Compose** — Configured Python 3.12 (`pyproject.toml` with `ruff`, `mypy`, `pytest`), `.env.example`, `docker-compose.yml` (`pgvector/pgvector:pg16` + `redis:7-alpine`), `apps/api` & `apps/worker` skeletons, `tests/conftest.py`, and `tests/test_smoke.py`.
- [x] **T1.2 — Settings (`BaseSettings`), Structured JSON Logging & Health Probes** — Implemented `apps/api/core/config.py`, `apps/api/core/logging.py` (single-line JSON + secret redaction), `apps/api/core/exceptions.py`, `apps/api/routers/health.py` (`/healthz`, `/readyz`), `apps/api/main.py`, and `tests/api/test_health.py`.
- [x] **T1.3 — SQLAlchemy 2.x Async Models & Alembic Initial Migration** — Implemented `apps/api/db/session.py`, `apps/api/db/base.py`, all 9 ORM models in `apps/api/models/`, Alembic initial migration `0001_initial.py` (`pgcrypto`, `vector`, composite/`HNSW`/`GIN` indexes), isolated rollback fixture in `tests/conftest.py`, and `tests/db/test_migrations.py`.
- [x] **T1.4 — Auth & Membership Service (`/api/v1/auth/*`)** — Implemented Argon2id password hashing & `PyJWT` access (`15m`)/refresh (`7d`) tokens (`apps/api/core/security.py`), Pydantic v2 auth schemas (`apps/api/schemas/auth.py`), tenant-scoped `AuthRepository` (`apps/api/repositories/auth_repo.py`), `AuthService` & `/api/v1/auth/{register,login,refresh,me}` (`apps/api/services/auth_service.py`, `apps/api/routers/auth.py`), and `tests/api/test_auth.py` (22/22 tests passing).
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

---

## Upcoming Tasks & Phases

- [ ] **Phase 4: Bounded Agent Workflows & Approval Gate (`T4.1`–`T4.5`)** — `WorkflowRepository`, bounded runner guardrails, `policy_triage`, `knowledge_to_action` with `AWAITING_APPROVAL` pause/resume, SSRF-safe webhook execution, workflow REST APIs, and workflow evals.
- [ ] **Phase 5: Thin Next.js UI & Production Hardening (`T5.1`–`T5.4`)** — `apps/web` (Auth, Docs, Q&A + Citation Drawer, Approval Inbox), multi-stage non-root Dockerfiles, Caddy config, GitHub Actions CI, and AWS EC2/S3 deployment scripts.
