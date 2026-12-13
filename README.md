# KnowFlow AI

**Multi-Tenant Enterprise AI Knowledge & Workflow Platform**

KnowFlow AI is a backend-first, production-grade platform built with **FastAPI**, **PostgreSQL 16 + `pgvector`**, **Redis + ARQ**, and **Pydantic v2**. It provides strict 5-layer multi-tenant isolation, asynchronous document ingestion, tenant-scoped hybrid search (`pgvector` cosine + `tsvector` GIN fused with Reciprocal Rank Fusion), grounded RAG Q&A with an Evidence Gate and citation verification, and bounded agent workflows with human-in-the-loop approval gates—designed to run locally and in CI at **$0**.

---

## Key Capabilities & Invariants

- **5-Layer Tenant Isolation:** JWT + live PostgreSQL membership checks (`get_current_context`), mandatory `tenant_id` repository signatures, `tenant_id`-leading composite indexes, pre-filtered `pgvector`/`tsvector` subqueries, and `tenants/{tenant_id}/documents/{document_id}/...` storage keys.
- **Strict Sync vs. Async Boundaries:** Fast HTTP endpoints (`< 300ms`) offload parsing, chunking, and embedding generation to Redis/ARQ background workers (`PENDING -> PROCESSING -> COMPLETED | FAILED`).
- **Grounded RAG & Evidence Gate:** Pre-generation Evidence Gate (`top_score < 0.30` or empty results -> `INSUFFICIENT_CONTEXT` without calling an LLM), `<context>` prompt-injection delimiter escaping, `[document_id:chunk_id]` hallucination stripping, and `audit_logs` telemetry (`tokens_used`, `latency_ms`, `estimated_cost_usd`).
- **$0 Local Dev & CI:** Deterministic local embeddings/token-projection fallback and mock/stub LLM providers require zero paid API keys.

---

## Project Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Foundation** | `AGENTS.md`, `docs/01-*`–`05-*`, `docs/architecture.md`, `project_decision.md` | Complete |
| **Phase 1 (`T1.1`–`T1.5`)** | Scaffolding, JSON logging/health probes, SQLAlchemy 2.x + Alembic, Argon2id + PyJWT auth, RBAC isolation | Complete |
| **Phase 2 (`T2.1`–`T2.5`)** | LocalFS/S3 storage adapter, `/api/v1/documents`, PDF/DOCX/MD/TXT parser & chunker, `EmbeddingProvider`, ARQ worker | Complete |
| **Phase 3 (`T3.1`–`T3.4`)** | Hybrid search (`pgvector` + `tsvector` + RRF), `LLMProvider`, `POST /api/v1/qa/query`, `evals/` golden suite | Complete |
| **Phase 4 (`T4.1`–`T4.5`)** | Bounded agent workflows (`policy_triage`, `knowledge_to_action`), `AWAITING_APPROVAL` gate, SSRF validator | Upcoming |
| **Phase 5 (`T5.1`–`T5.4`)** | Thin Next.js UI (`apps/web`), non-root Dockerfiles, Caddy, GitHub Actions CI, AWS Free Tier scripts | Upcoming |

See [tasks.md](tasks.md) and [PROJECT_STATUS.md](PROJECT_STATUS.md) for detailed progress.

---

## Repository Structure

```text
KnowFlow_AI/
├── AGENTS.md                  # Engineering guardrails & tenant-isolation invariants
├── PROJECT_STATUS.md          # Phase-by-phase progress tracker
├── project_decision.md        # Architecture Decision Records (ADR-01 to ADR-10)
├── tasks.md                   # Ordered implementation roadmap
├── pyproject.toml             # Python 3.12 project & ruff/mypy/pytest config
├── alembic.ini                # Alembic migration configuration
├── docker-compose.yml         # Local PostgreSQL 16 (pgvector) & Redis 7
├── .env.example               # Environment variable template
├── docs/                      # Product, architecture, DB/API contracts, RAG & runbook
├── apps/
│   ├── api/                   # FastAPI app (adapters, core, db, dependencies, models, repositories, routers, schemas, services)
│   └── worker/                # ARQ async worker & document parser/chunker
├── evals/                     # Deterministic $0 retrieval, refusal & isolation eval suite
└── tests/                     # Unit, DB, worker & API integration tests (pytest)
```

---

## Dependencies

### Infrastructure Containers (`docker-compose.yml`)

| Service | Image | Purpose |
| :--- | :--- | :--- |
| `postgres` | `pgvector/pgvector:pg16` | Primary relational DB, `pgvector` HNSW dense vectors, `tsvector` GIN full-text search |
| `redis` | `redis:7-alpine` | ARQ background job queue (`appendonly yes`) |

### Installed Python Environment (`.venv` — Python `3.12.16`)

#### Core Runtime Packages
| Package | Installed Version | Role |
| :--- | :--- | :--- |
| `fastapi` | `0.168.0` | Async REST API framework & OpenAPI schema generation |
| `uvicorn` | `0.56.0` | ASGI server (`httptools 0.9.0`, `uvloop 0.24.0`, `watchfiles 1.3.0`, `websockets 17.4`) |
| `pydantic` | `2.14.4` | v2 request/response, worker payload, and tool I/O validation |
| `pydantic-settings` | `2.16.4` | Typed environment configuration (`BaseSettings`) |
| `sqlalchemy` | `2.1.10` | Async ORM & SQL query builder (`AsyncSession`) |
| `asyncpg` | `0.32.0` | High-performance async PostgreSQL driver |
| `alembic` | `1.20.1` | Schema & index migrations |
| `pgvector` | `0.5.1` | SQLAlchemy `VECTOR` column & cosine distance operators |
| `redis` | `5.3.1` | Async Redis client (`hiredis 3.5.0`) |
| `arq` | `0.28.0` | Asyncio Redis job queue worker |
| `argon2-cffi` | `25.1.0` | Argon2id password hashing |
| `pyjwt` | `2.15.1` | HS256 access (`15m`) & refresh (`7d`) JWTs |
| `boto3` | `1.44.23` | S3 / MinIO object storage adapter (`botocore 1.44.23`) |
| `httpx` | `0.29.0` | Async HTTP client for Gemini REST APIs, webhooks & FastAPI testing |
| `pypdf` | `7.3.1` | PDF text & page metadata extraction |
| `python-docx` | `1.2.0` | DOCX paragraph & heading extraction (`lxml 6.2.1`) |
| `python-multipart` | `0.0.34` | Multipart file uploads |

#### Development, Linting, Typing & Testing Packages
| Package | Installed Version | Role |
| :--- | :--- | :--- |
| `pytest` | `9.2.0` | Unit, DB, worker & API test runner |
| `pytest-asyncio` | `1.5.0` | Async test & transactional rollback fixture support |
| `ruff` | `0.17.7` | Linter & import/async/style checker |
| `mypy` | `2.4.1` | Strict static type checking (`pydantic.mypy` plugin) |

> **Optional Local Neural Embeddings:** `sentence-transformers` is intentionally not bundled in the lean `.venv` to keep CI/dev fast and lightweight; `LocalEmbeddingProvider` automatically uses a deterministic fallback in non-production environments, and `evals/run_retrieval_eval.py` includes a deterministic token-projection encoder when `sentence-transformers` is not installed.

---

### Phase-Wise Dependency Breakdown

- **Phase 1 — Core Infrastructure, Schema & Auth/RBAC (`T1.1`–`T1.5`):**
  - `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `pgvector`, `redis`, `argon2-cffi`, `PyJWT`
  - Infra: `pgvector/pgvector:pg16`, `redis:7-alpine`
  - Dev: `pytest`, `pytest-asyncio`, `ruff`, `mypy`, `httpx`
- **Phase 2 — Object Storage & Async Ingestion (`T2.1`–`T2.5`):**
  - `boto3` (S3/MinIO adapter), `python-multipart` (uploads), `arq` (worker), `pypdf` & `python-docx` (parsing), `httpx` (Gemini embeddings REST API)
- **Phase 3 — Hybrid RAG, Grounded Q&A & Evals (`T3.1`–`T3.4`):**
  - Reuses `pgvector` + SQLAlchemy `tsvector` (PostgreSQL built-in FTS), `httpx` (Gemini LLM REST API), `pydantic` (structured JSON & Q&A schemas) — zero extra paid dependencies
- **Phase 4 — Bounded Agent Workflows & Approval Gates (`T4.1`–`T4.5`, Upcoming):**
  - Reuses `arq`, `sqlalchemy`, `pydantic`, `httpx` (SSRF-validated webhook dispatch), and Python stdlib `ipaddress`/`socket`
- **Phase 5 — Thin Next.js UI & Production Hardening (`T5.1`–`T5.4`, Upcoming):**
  - `Node.js 20+` & `Next.js` (`apps/web`), multi-stage non-root Dockerfiles (`python:3.12-slim`, `node:20-alpine`), `Caddy` (HTTPS/TLS)

---

## Quick Start (Local `$0` Development)

### 1. Prerequisites
- Python **3.12+**
- [`uv`](https://docs.astral.sh/uv/) (or `pip`)
- Docker & Docker Compose

### 2. Configure Environment & Start Backing Services
```bash
cp .env.example .env
docker compose up -d postgres redis
```

### 3. Install Dependencies & Run Migrations
```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/alembic upgrade head
```

### 4. Run API & ARQ Worker
```bash
# Terminal 1: FastAPI server
.venv/bin/uvicorn apps.api.main:app --reload --host 0.0.0.0 --port 8000

# Terminal 2: ARQ ingestion worker
.venv/bin/arq apps.worker.main.WorkerSettings
```

Health & readiness probes:
- `GET http://localhost:8000/healthz`
- `GET http://localhost:8000/readyz`

---

## Verification, Tests & Evals

All checks run locally at **$0** against isolated transactional rollbacks:

```bash
# Lint
.venv/bin/ruff check .

# Strict type check
.venv/bin/mypy

# Unit, DB, worker & API test suite (100 tests)
.venv/bin/pytest -q

# Deterministic 2-tenant retrieval, refusal & cross-tenant isolation eval
.venv/bin/python -m evals.run_retrieval_eval
```

---

## Documentation

- [AGENTS.md](AGENTS.md) — Engineering standards & tenant-isolation guardrails
- [docs/01-product-and-requirements.md](docs/01-product-and-requirements.md) — v1 requirements & RBAC matrix
- [docs/02-system-architecture.md](docs/02-system-architecture.md) — System architecture & 5-layer isolation
- [docs/03-database-and-api-contracts.md](docs/03-database-and-api-contracts.md) — PostgreSQL schema, state machines & REST contracts
- [docs/04-ai-rag-and-agent-workflows.md](docs/04-ai-rag-and-agent-workflows.md) — RAG pipeline, guardrails & eval plan
- [docs/05-deployment-and-runbook.md](docs/05-deployment-and-runbook.md) — Local Docker, CI & AWS Free Tier runbook
- [project_decision.md](project_decision.md) — Architectural Decision Records
