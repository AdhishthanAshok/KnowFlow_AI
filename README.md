# KnowFlow AI

**Multi-Tenant Enterprise AI Knowledge & Workflow Platform**

![KnowFlow AI Workflow Logo](logo.png)

KnowFlow AI is a backend-heavy, production-grade platform built with **Python 3.12**, **FastAPI**, **PostgreSQL 16 + `pgvector`**, **Redis + ARQ**, **Pydantic v2**, and a thin **Next.js 14** client (`apps/web`). It delivers strict 5-layer multi-tenant isolation, asynchronous document ingestion, tenant-scoped hybrid search, grounded RAG Q&A with an Evidence Gate and citation verification, bounded agent workflows with human-in-the-loop approval gates, and a credit-safe `$0` local dev / AWS Free Tier deployment setup.

![KnowFlow AI Workflow Demo](Flow_Gif.gif)

---

## Architecture Summary

- **5-Layer Multi-Tenant Isolation:**
  1. **Identity & RBAC:** `get_current_context()` validates JWT claims against live PostgreSQL `users.is_active` and `memberships` (`admin`, `member`, `viewer`); client-supplied `tenant_id` is never trusted.
  2. **Repository Scoping:** Every repository method requires `tenant_id: UUID` and filters every query by `tenant_id`.
  3. **Schema & Indexes:** Tenant-owned tables enforce `tenant_id NOT NULL` foreign keys and `tenant_id`-leading composite indexes.
  4. **Pre-Filtered Search:** Both `pgvector` HNSW cosine and `tsvector` GIN full-text subqueries filter `WHERE tenant_id = :tenant_id` before ranking and `LIMIT`, fused via Reciprocal Rank Fusion (RRF, $k=60$).
  5. **Storage & Queue Scoping:** Object keys follow `tenants/{tenant_id}/documents/{document_id}/{filename}`, and ARQ payloads carry `tenant_id` for verification inside workers.
- **Strict Sync vs. Async Boundaries:** Fast HTTP routes (`< 300ms`) offload `.pdf`/`.docx`/`.md`/`.txt` parsing, token-aware chunking (`500` tokens, `50` overlap), embedding generation, and multi-step agent runs to Redis/ARQ workers (`PENDING -> PROCESSING -> COMPLETED | FAILED`).
- **Grounded RAG & Evidence Gate (`POST /api/v1/qa/query`):** Enforces a pre-generation Evidence Gate (`top_score < 0.30` or empty results returns `grounded: false, refusal_reason: "INSUFFICIENT_CONTEXT"` without calling an LLM), escapes `<context>` delimiters, strips ungrounded `[document_id:chunk_id]` citations, and records telemetry in `audit_logs`.
- **Bounded Agent Workflows & Approval Gates (`/api/v1/workflows/runs`):**
  - `policy_triage`: `extract_claims -> retrieve_policies -> evaluate_compliance` outputting a grounded `ComplianceReport`.
  - `knowledge_to_action`: `plan_research -> retrieve_context -> draft_action_payload` pausing at `AWAITING_APPROVAL` until an `admin` approves (`POST /api/v1/workflows/runs/{run_id}/approve`) or rejects (`/reject`), with SSRF validation (`apps/api/core/ssrf.py`) and `Idempotency-Key: {run_id}` webhook dispatch.
  - Guardrails: `max_steps` (default `6`, hard cap `10`), `30s` per-step timeout, `16,000` token run budget, and Pydantic v2 `model_validate()` with at most 1 repair retry.
- **Thin Next.js 14 UI (`apps/web`):** Server/client pages solely for Auth (`/login`, `/register`), Document Upload & Status Polling (`/documents`), Grounded Q&A Chat & Citation Drawer (`/qa`), and Admin Workflow Approval Inbox (`/approvals`). Zero vector math or direct DB/S3 access in the browser.

---

## Project Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Foundation (`S1.1`–`S2.2`)** | `AGENTS.md`, `.gitignore`, `docs/01-*`–`05-*`, `docs/architecture.md`, `docs/database-design.md`, `project_decision.md` | Complete |
| **Phase 1 (`T1.1`–`T1.5`)** | Scaffolding, JSON logging & `/healthz`/`/readyz`, SQLAlchemy 2.x + Alembic, Argon2id + PyJWT auth, RBAC isolation | Complete |
| **Phase 2 (`T2.1`–`T2.5`)** | LocalFS/S3 storage adapter, `/api/v1/documents`, PDF/DOCX/MD/TXT parser & chunker, `EmbeddingProvider`, ARQ ingest worker | Complete |
| **Phase 3 (`T3.1`–`T3.4`)** | Hybrid search (`pgvector` + `tsvector` + RRF), `LLMProvider`, `POST /api/v1/qa/query`, `evals/run_retrieval_eval.py` | Complete |
| **Phase 4 (`T4.1`–`T4.5`)** | Bounded runner, `policy_triage`, `knowledge_to_action`, SSRF validator, `/api/v1/workflows/runs`, `evals/run_workflow_eval.py` | Complete |
| **Phase 5 (`T5.1`–`T5.4`)** | Thin Next.js UI (`apps/web`), non-root Dockerfiles, Caddy, `docker-compose.prod.yml`, CI/CD & AWS Free Tier scripts | Complete |

See [tasks.md](tasks.md) and [PROJECT_STATUS.md](PROJECT_STATUS.md) for the full task breakdown.

---

## Repository Structure

```text
KnowFlow_AI/
├── AGENTS.md                  # Non-negotiable engineering guardrails & tenant-isolation rules
├── PROJECT_STATUS.md          # Milestone tracker (all v1 phases T1.1–T5.4 complete)
├── project_decision.md        # Architecture Decision Records (ADR-01 through ADR-14)
├── tasks.md                   # Ordered implementation roadmap & checklist
├── pyproject.toml             # Python 3.12 dependencies, ruff, mypy & pytest config
├── alembic.ini                # Alembic migration configuration
├── docker-compose.yml         # Local backing services (PostgreSQL 16 pgvector + Redis 7)
├── docker-compose.prod.yml    # Production stack (postgres, redis, api, worker, web, caddy)
├── .env.example               # Environment variable template (never commit real .env secrets)
├── .github/workflows/         # GitHub Actions CI (ci.yml) & EC2 deploy (deploy.yml)
├── apps/
│   ├── api/                   # FastAPI app (adapters, core, db, dependencies, models, repositories, routers, schemas, services)
│   ├── worker/                # ARQ async worker, ingestion parser/chunker & bounded workflows
│   └── web/                   # Thin Next.js 14 App Router client
├── docs/                      # Product, architecture, DB/API contracts, RAG & deployment runbook
├── evals/                     # Deterministic $0 retrieval & workflow safety eval suites
├── infra/
│   ├── docker/                # Multi-stage non-root Dockerfiles (api, worker, web) & Caddyfile
│   └── scripts/               # EC2 bootstrap, deploy & AWS teardown verification scripts
└── tests/                     # Unit, DB, worker & API integration tests (pytest)
```

---

## How to Run Locally (Step-by-Step)

### 1. Prerequisites

Ensure the following tools are installed on Linux or WSL2:

- **Python `3.12`** (virtual environment at `.venv`)
- **Node.js `20+`** and **`npm`**
- **Docker** and **Docker Compose v2** (`docker compose version`)

### 2. Environment Setup (`.env`)

Create your local `.env` from `.env.example`:

```bash
cp .env.example .env
```

> **Security:** Never commit `.env`, real `JWT_SECRET_KEY` values, API keys, or cloud credentials. `.env` is excluded by `.gitignore`.

Next, set a local `JWT_SECRET_KEY` in `.env` and choose your AI provider mode:

- **Option A — `$0` Local / Offline Mode (Recommended for local dev & CI):**
  Keep `EMBEDDING_PROVIDER=local` and `LLM_PROVIDER=mock`, and **clear `GEMINI_API_KEY`** so it is empty:
  ```dotenv
  EMBEDDING_PROVIDER=local
  LLM_PROVIDER=mock
  GEMINI_API_KEY=
  ```
  > **Important:** In `apps/api/adapters/embeddings.py` and `apps/api/adapters/llm.py`, any non-empty `GEMINI_API_KEY` (including the placeholder `your-gemini-api-key-here` in `.env.example`) causes `get_embedding_provider()` and `get_llm_provider()` to route requests to Gemini. Leave `GEMINI_API_KEY=` blank for offline `$0` execution.

- **Option B — Live Gemini API Mode:**
  Set a real `GEMINI_API_KEY` in `.env`:
  ```dotenv
  EMBEDDING_PROVIDER=gemini
  LLM_PROVIDER=gemini
  GEMINI_API_KEY=<your-real-gemini-api-key>
  GEMINI_MODEL=gemini-2.5-flash
  GEMINI_EMBEDDING_MODEL=text-embedding-004
  EMBEDDING_DIMENSION=384
  ```
  *(Note: Keep `EMBEDDING_DIMENSION=384` unless you also migrate and re-index `document_chunks.embedding`.)*

### 3. Start Backing Services (`postgres` & `redis`)

Start PostgreSQL 16 (`pgvector/pgvector:pg16`) and Redis 7 (`redis:7-alpine`):

```bash
docker compose up -d postgres redis
```

Verify both containers are healthy:

```bash
docker compose ps
docker compose exec postgres pg_isready -U postgres -d knowflow
docker compose exec redis redis-cli ping
```

### 4. Create `.venv` (if needed) & Apply Database Migrations

If `.venv` does not already exist in the repository root, create it and install Python dependencies:

```bash
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"
```

Apply all Alembic database migrations (enables `pgcrypto` and `vector` extensions and creates all tables and indexes):

```bash
.venv/bin/alembic upgrade head
```

### 5. Run the FastAPI Backend Server

Start the API server in Terminal 1:

```bash
.venv/bin/uvicorn apps.api.main:app --reload --host 0.0.0.0 --port 8000
```

Verify the server is live and ready:

```bash
curl -s http://localhost:8000/healthz
curl -s http://localhost:8000/readyz
```

Interactive OpenAPI documentation is available at `http://localhost:8000/docs`.

### 6. Run the ARQ Background Worker

In Terminal 2 (from the repository root), start the ARQ worker for async document ingestion and agent workflows:

```bash
.venv/bin/arq apps.worker.main.WorkerSettings
```

### 7. Run the Next.js Frontend (`apps/web`)

In Terminal 3, install Node dependencies and start the Next.js UI (configured via `NEXT_PUBLIC_API_BASE_URL`, which defaults to `http://localhost:8000`; see `apps/web/.env.example`):

**Development server:**

```bash
cd apps/web
npm install
npm run dev
```

**Production build & start (optional local check):**

```bash
cd apps/web
npm install
npm run build
npm run start
```

Open `http://localhost:3000` in your browser to access `/register`, `/login`, `/documents`, `/qa`, `/approvals`, and `/team`.

#### Workspace Onboarding & Team Provisioning Walkthrough
1. **Create a Workspace:** Register an initial organization admin at `/register` (`POST /api/v1/auth/register`).
2. **Add Team Members (`/team`):** As an `admin`, open **Team** in the sidebar, click **Add Team Member**, enter the employee's `Full Name`, `Email`, `Temporary Password` (min 8 chars), and `Role` (`member`, `viewer`, or `admin`), and copy the one-time **Share Login Credentials** summary (workspace slug, email, password, role).
3. **Employee Sign-In (`/login`):** Team members sign in at `/login` using their email and temporary password (`POST /api/v1/auth/login`), and can switch between workspaces in the sidebar if they belong to multiple tenants.

---

## Quality, Test & Evaluation Checks

Ensure `postgres` and `redis` are running (`docker compose up -d postgres redis`) and migrations are up to date, then run:

### Backend Lint, Typecheck, Tests & `$0` Evals (Repo Root)

```bash
.venv/bin/ruff check .
.venv/bin/mypy --explicit-package-bases apps evals
.venv/bin/pytest -q
.venv/bin/python -m evals.run_retrieval_eval
.venv/bin/python -m evals.run_workflow_eval
```

### Frontend Lint & Production Build (`apps/web`)

```bash
cd apps/web
npm run lint
npm run build
```

---

## Production Docker Compose & AWS Free Tier Safety

For containerized production deployments (`docker-compose.prod.yml`), KnowFlow AI runs `postgres`, `redis`, `api`, `worker`, `web`, and `caddy` on an isolated internal bridge network (`knowflow_internal`):

- **Non-Root Multi-Stage Containers:** `infra/docker/api.Dockerfile`, `infra/docker/worker.Dockerfile`, and `infra/docker/web.Dockerfile` build lean runtime images running as unprivileged users (`appuser` / `nextjs`).
- **Reverse Proxy & TLS:** `caddy` (`infra/docker/Caddyfile`) is the only container publishing ports `80`/`443` and proxies `/api/*`, `/healthz`, `/readyz`, `/docs*`, and `/openapi.json` to `api:8000` and all other routes to `web:3000` with automatic HTTPS when `DOMAIN_NAME` is set.
- **Required Production Env Vars:** Populate strong values in `.env` (`APP_ENV=production`, `JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, `POSTGRES_USER`, `DOMAIN_NAME`, `CORS_ORIGINS`, and optional S3/Gemini settings) before running:
  ```bash
  docker compose -f docker-compose.prod.yml build
  docker compose -f docker-compose.prod.yml up -d --wait postgres redis
  docker compose -f docker-compose.prod.yml run --rm --no-deps api alembic upgrade head
  docker compose -f docker-compose.prod.yml up -d --remove-orphans
  ```
- **EC2 Bootstrap, Deploy & Teardown Verification Scripts (`infra/scripts/`):**
  - `infra/scripts/ec2_bootstrap.sh`: Idempotent Ubuntu 24.04 setup (Docker + Compose v2, UFW `22`/`80`/`443`, 2 GB swap).
  - `infra/scripts/deploy.sh`: Pulls latest code, builds images, runs `alembic upgrade head`, restarts services, prunes dangling images, and verifies `/healthz` + `/readyz`.
  - `infra/scripts/teardown_verify.sh`: Stops `docker-compose.prod.yml` containers and verifies via AWS CLI that **0** running EC2 instances, **0** unassociated Elastic IPs, **0** RDS instances, and **0** NAT Gateways remain in the region.
- **AWS Free Tier Credit-Protection Discipline:** Avoid NAT Gateways, ALBs, RDS, or ElastiCache; keep EBS `<= 30 GB`; configure a `$1.00` AWS Budget alert; and stop or tear down cloud resources when not actively testing or demoing. See [docs/05-deployment-and-runbook.md](docs/05-deployment-and-runbook.md) for full operational procedures.

---

## Documentation Index

- [AGENTS.md](AGENTS.md) — Engineering standards & tenant-isolation guardrails
- [docs/01-product-and-requirements.md](docs/01-product-and-requirements.md) — v1 requirements & RBAC matrix
- [docs/02-system-architecture.md](docs/02-system-architecture.md) — System architecture & 5-layer isolation
- [docs/03-database-and-api-contracts.md](docs/03-database-and-api-contracts.md) — PostgreSQL schema, state machines & REST contracts
- [docs/04-ai-rag-and-agent-workflows.md](docs/04-ai-rag-and-agent-workflows.md) — RAG pipeline, guardrails & eval plan
- [docs/05-deployment-and-runbook.md](docs/05-deployment-and-runbook.md) — Local Docker, CI & AWS Free Tier runbook
- [project_decision.md](project_decision.md) — Architectural Decision Records (`ADR-01`–`ADR-14`)
