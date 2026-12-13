# AGENTS.md — KnowFlow AI Engineering Standards & Guardrails

## 1. Project Identity & Scope

- **Project:** KnowFlow AI — Multi-tenant Enterprise AI Knowledge & Workflow Platform.
- **Priority:** Backend-heavy, production-grade architecture (85% FastAPI + Async Workers + PostgreSQL/pgvector + Redis + Docker + AWS; 15% thin, functional Next.js UI).
- **Budget Constraint:** $0. Use open-source libraries, local Docker for daily dev, and AWS Free Tier credits carefully in production (avoid NAT Gateways or unmonitored always-on spend; stop/tear down non-essential cloud resources when not actively testing or demoing).
- **Core Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.x (async) + Alembic, PostgreSQL 16 + `pgvector`, Redis + ARQ worker, object storage adapter supporting S3 / local filesystem (with optional GCS/MinIO compatibility), Docker & Docker Compose, GitHub Actions, and AWS EC2 + Caddy.
---

## 2. Non-Negotiable Engineering Invariants

1. **Tenant Isolation First:**
   - Every tenant-owned table MUST include a non-null `tenant_id` foreign key and composite indexes leading with `tenant_id`.
   - Every repository query, vector similarity search, keyword search, and file storage path (`tenants/{tenant_id}/documents/{document_id}/...`) MUST be scoped by `tenant_id`.
   - Never trust client-supplied `tenant_id`, `user_id`, or resource IDs without verifying JWT claims, membership, and tenant ownership on the server.
2. **Strict Sync vs. Async Boundaries:**
   - HTTP endpoints must return quickly (<300ms for non-streaming calls).
   - File parsing, chunking, embedding generation, and multi-step agent runs MUST execute asynchronously via Redis/ARQ background workers.
3. **Idempotent Jobs & Explicit State Machines:**
   - Background jobs must use deterministic idempotency keys and transition explicitly through `PENDING -> PROCESSING -> COMPLETED | FAILED` (plus `AWAITING_APPROVAL` for gated workflow actions).
   - Retries must use bounded exponential backoff and record structured failure reasons (`error_code`, `error_message`).
   - External LLM/embedding/storage calls must handle rate limits, timeouts, and transient errors with bounded retries, and record token usage, latency, and estimated cost per job/run.
4. **Grounded AI & Bounded Agents:**
   - RAG answers must cite retrieved `document_id` + `chunk_id` sources and explicitly decline when retrieved context does not support an answer.
   - Agent workflows must enforce `max_steps`, token/time budgets, per-step timeouts, Pydantic schema validation on all tool inputs/outputs, and audit logging in `workflow_runs` / `audit_logs`.
   - Any workflow step with external side effects (webhooks, notifications, record mutations) must pause at `AWAITING_APPROVAL` unless explicitly pre-approved by policy.
5. **Security & Secrets Hygiene:**
   - Never hardcode API keys, JWT secrets, or AWS credentials. Load all config via Pydantic `BaseSettings` from environment variables.
   - Never log raw secrets, authorization headers, or full sensitive document payloads.
   - Enforce RBAC (`admin`, `member`, `viewer`) via FastAPI dependencies on every protected route.

---

## 3. Repository Structure

```text
knowflow-ai/
├── AGENTS.md
├── .gitignore
├── .env.example
├── docker-compose.yml
├── docs/
│   ├── 01-product-and-requirements.md
│   ├── 02-system-architecture.md
│   ├── 03-database-and-api-contracts.md
│   ├── 04-ai-rag-and-agent-workflows.md
│   └── 05-deployment-and-runbook.md
├── apps/
│   ├── api/            # FastAPI app (routers, dependencies, schemas, services, repositories)
│   ├── worker/         # ARQ/Redis async background workers (ingestion & agent workflows)
│   └── web/            # Minimal Next.js client (auth, docs, Q&A, workflow approvals)
├── infra/
│   ├── docker/         # Multi-stage Dockerfiles & Caddy/Nginx configs
│   └── scripts/        # DB backup, seed, and AWS EC2 bootstrap/teardown scripts
├── tests/              # Unit & integration tests (pytest + httpx)
└── evals/              # Golden dataset & RAG/agent quality evaluation scripts
```

---

## 4. Coding Conventions & Architecture Rules

### Python & FastAPI (`apps/api`, `apps/worker`)
- **Layering:** `routers` (HTTP/validation) -> `services` (business logic/transactions) -> `repositories` (SQLAlchemy queries, always requiring `tenant_id`). Never put raw SQL or ORM queries inside routers.
- **Typing & Validation:** Strict type hints everywhere (`from __future__ import annotations` or Python 3.12 native syntax). Use Pydantic v2 `BaseModel` for all API schemas, worker job payloads, and LLM tool inputs/outputs.
- **Database Access:** Use `asyncpg` + SQLAlchemy 2.0 `AsyncSession`. All schema changes MUST go through Alembic migrations; never use `Base.metadata.create_all()` in production code.
- **Logging & Observability:** Emit structured JSON logs (`structlog` or standard `logging` with JSON formatter) containing `timestamp`, `level`, `request_id`, `tenant_id`, `job_id`, and `event`. Expose `/healthz` (liveness) and `/readyz` (DB + Redis readiness).
- **Error Handling:** Raise domain exceptions in services and map them to consistent RFC-7807-style or structured JSON error responses in FastAPI exception handlers (`error_code`, `message`, `request_id`).
- **Test Database Isolation:** Integration tests must run against an isolated test database or transactional rollback setup—never against development/production data.
- **Prompt & Context Discipline:** Keep system prompts concise, pass only relevant retrieved context and structured tool schemas, and log token counts to prevent avoidable context bloat.

### Frontend (`apps/web`)
- Keep Next.js thin: server/client components only for Auth, Document Upload/Status, Grounded Q&A with Citation Drawer, and Workflow Approval Inbox.
- No business logic, vector math, or direct database/S3 access in the frontend. Communicate strictly with FastAPI over REST/SSE.

### Infrastructure & Containers
- Multi-stage Dockerfiles running as a non-root user (`appuser`).
- Pin base image major/minor versions (e.g., `python:3.12-slim`, `node:20-alpine`, `pgvector/pgvector:pg16`).

---

## 5. AI Coding Agent Workflow Instructions

1. **Read Before Writing:** Before implementing any feature or migration, consult `docs/01-*` through `docs/05-*` to verify exact table names, state transitions, and API contracts.
2. **Scope Discipline:** Do not add out-of-scope v2 features (SSO/SAML, billing, multi-region, custom workflow drag-and-drop builders) unless explicitly instructed.
3. **Tenant-Safety Check:** On every new repository method or endpoint, verify that `tenant_id` is passed as an explicit parameter and included in the `WHERE` clause (and `INSERT` values).
4. **Testing & Verification Gate:**
   - Every new service/repository/endpoint must include `pytest` unit or integration tests (including cross-tenant isolation negative tests: Tenant A cannot read/mutate Tenant B resources).
   - Run `ruff check`, `pytest`, and any relevant `evals/` scripts after changes and report exact results.
5. **Documentation Sync:** If an implementation change alters a DB column, API route, or state machine, update the corresponding `docs/` contract in the same task.

