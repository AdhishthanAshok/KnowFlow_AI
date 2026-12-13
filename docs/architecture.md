# KnowFlow AI — System Architecture

> **Status:** Design Specification (Step 2)
> **Scope:** v1 Multi-Tenant Enterprise AI Knowledge & Workflow Platform
> **Budget & Deployment Target:** $0 Local Dev (Docker Compose) / Credit-Safe AWS Free Tier (Single EC2 + Caddy + S3)

---

## 1. High-Level System Architecture

KnowFlow AI is designed as a **backend-heavy, modular monolith with asynchronous worker decoupling**. It separates fast, stateless HTTP request handling (`apps/api`) from CPU/IO-intensive document processing and long-running LLM agent execution (`apps/worker`), coordinated via PostgreSQL 16 (`pgvector`) and Redis 7 (ARQ).

### 1.1 System & Deployment Topology

```mermaid
flowchart TB
    Client["Next.js Thin Client (apps/web)"]
    Proxy["Caddy Reverse Proxy (TLS / Rate Limit / Gzip)"]

    subgraph Compute["Single-Node Compute (Docker Compose / AWS EC2 Free Tier)"]
        API["FastAPI API Server (apps/api)"]
        Worker["ARQ Async Worker (apps/worker)"]
        PG["PostgreSQL 16 + pgvector (HNSW & GIN)"]
        Redis["Redis 7 (ARQ Queue & Ephemeral Cache)"]
    end

    Storage["Object Storage Adapter (AWS S3 / Local FS / MinIO)"]
    LLM["External LLM & Embedding APIs (Gemini API / Local Fallback)"]
    Webhook["External Webhook Targets (SSRF-Guarded)"]

    Client -->|"HTTPS REST/JSON"| Proxy
    Proxy -->|"HTTP :8000"| API

    API -->|"asyncpg (Tenant-Scoped SQL)"| PG
    API -->|"Enqueue Jobs / Readiness"| Redis
    API -->|"PutObject / DeleteObject"| Storage
    API -->|"Grounded Q&A Generation"| LLM

    Redis -->|"Dequeue Jobs"| Worker
    Worker -->|"asyncpg (State + Chunks + Audit)"| PG
    Worker -->|"GetObject"| Storage
    Worker -->|"Batch Embed / Agent Steps"| LLM
    Worker -->|"Approved Side Effects"| Webhook
```

### 1.2 $0 / AWS Free Tier Credit-Safe Deployment Topology

To stay strictly within a **$0 budget** and protect AWS Free Tier credits, the production topology intentionally avoids expensive managed services:

- **Single EC2 Instance (`t2.micro` or `t3.micro`, Ubuntu 24.04 LTS):** Hosts `Caddy`, `apps/api`, `apps/worker`, `apps/web`, `PostgreSQL 16 + pgvector`, and `Redis 7` via Docker Compose, with a 2 GB swap file configured to absorb Python/embedding memory spikes.
- **Caddy Reverse Proxy:** Runs on ports `80`/`443` with automatic Let's Encrypt TLS certificates, eliminating the cost of an AWS Application Load Balancer (ALB).
- **Containerized PostgreSQL & Redis:** Running Postgres and Redis on the EC2 host with EBS volume backups avoids AWS RDS and ElastiCache charges outside Free Tier limits.
- **AWS S3 (`knowflow-prod-docs-<account>`):** Stores raw uploaded documents with Block Public Access, `SSE-S3` encryption, and a 1-day lifecycle rule to purge incomplete multipart uploads.
- **Zero-Spend Guardrails:** No NAT Gateways, no unattached Elastic IPs, total EBS <= 30 GB, AWS Budgets `$1.00` alert configured, and full teardown discipline when not actively demoing or testing.

### 1.3 Key Technology Choices & Trade-Offs

| Decision | Choice | Engineering Reasoning & Trade-Offs |
| :--- | :--- | :--- |
| **Web Framework** | **FastAPI + Pydantic v2** | Native `async`/`await` for high-concurrency I/O, automatic OpenAPI docs, and strict runtime schema validation at API boundaries and LLM tool I/O. Trade-off: Requires discipline to avoid blocking calls on the event loop. |
| **Database & Vector Store** | **PostgreSQL 16 + `pgvector`** | Consolidates relational metadata, `pgvector` HNSW dense vectors, and `tsvector` GIN full-text search in one ACID database. Enables single-query tenant-filtered hybrid search without syncing a separate vector DB (like Pinecone or Qdrant). Trade-off: Vertical scaling ceiling on a single node, acceptable for v1. |
| **Task Queue** | **Redis 7 + ARQ** | Lightweight, native `asyncio` Python worker queue using Redis. Much simpler and lower memory footprint than Celery/RabbitMQ on a 1 GB RAM Free Tier EC2 instance. Trade-off: Fewer built-in enterprise routing features than Celery, which v1 does not need. |
| **LLM & Embeddings** | **Gemini API + Configurable Provider** | Provider abstraction (`LLMProvider`, `EmbeddingProvider`) allows Gemini API in production/evals and $0 local `sentence-transformers/all-MiniLM-L6-v2` (384 dims) for offline/CI tests. Trade-off: Switching embedding dimensions requires an Alembic migration and re-indexing. |
| **Reverse Proxy** | **Caddy** | Automatic HTTPS/TLS with zero manual certbot cron jobs and minimal config compared to Nginx. |

---

## 2. Component-Level Architecture

### 2.1 `apps/api` Layering (Strict Separation of Concerns)

`apps/api` enforces a strict four-layer architecture. Raw SQL or ORM queries are never placed inside routers.

```mermaid#center
flowchart LR
    R["Routers (HTTP / Validation)"] --> D["Dependencies (Auth / RBAC / TenantContext)"]
    R --> S["Services (Business Logic / Transactions)"]
    S --> Repo["Repositories (Tenant-Scoped SQLAlchemy 2.x)"]
    S --> Ext["Adapters (Storage / LLM / ARQ Enqueue)"]
    Repo --> DB["PostgreSQL 16 + pgvector"]
```

- **Routers (`routers/`):** Parse HTTP requests via Pydantic v2 schemas, invoke `Depends(get_current_context)` and `Depends(require_role(...))`, call service methods, and return typed responses or `202 Accepted` for async jobs.
- **Dependencies (`dependencies/`):**
  - `get_current_context()`: Extracts and verifies the JWT (`user_id`, `tenant_id`, `role`), then verifies active membership in `memberships` via PostgreSQL.
  - `require_role(*allowed_roles)`: Enforces RBAC (`admin`, `member`, `viewer`) on every protected endpoint.
- **Services (`services/`):** Own transaction boundaries (`AsyncSession`), orchestrate multi-step domain logic (e.g., upload -> S3 write -> DB insert -> post-commit ARQ enqueue), and raise domain exceptions mapped to structured JSON error responses (`error_code`, `message`, `request_id`).
- **Repositories (`repositories/`):** Every method requires `tenant_id: UUID` as an explicit first parameter. Every `SELECT`, `UPDATE`, and `DELETE` appends `.where(Model.tenant_id == tenant_id)`.

### 2.2 `apps/worker` Jobs & Lifecycle

`apps/worker` runs as an independent ARQ process (`python -m arq apps.worker.main.WorkerSettings`) sharing the domain models, repositories, and adapters:

- **`ingest_document_job`:** Parses uploaded files, chunks text, generates embeddings in batches, idempotently replaces `document_chunks`, and updates `ingestion_jobs` and `documents` status.
- **`run_workflow_job`:** Executes bounded agent workflows (`policy_triage`, `knowledge_to_action`) step-by-step, persisting `workflow_steps` and pausing at `AWAITING_APPROVAL` before external side effects.
- **`resume_workflow_job`:** Triggered only after an `admin` approves a paused run; executes the gated external action (e.g., SSRF-validated webhook POST) with an idempotency key.

### 2.3 Object Storage Adapter

A unified `StorageAdapter` protocol abstracts file operations:
- **Key Format:** Always `tenants/{tenant_id}/documents/{document_id}/{filename}`.
- **Implementations:** `S3StorageAdapter` (boto3/aioboto3 for AWS S3 or MinIO) and `LocalFilesystemStorageAdapter` (for $0 local dev without MinIO).
- **Trade-off:** Using an adapter interface keeps `apps/api` and `apps/worker` storage-agnostic and enables fast unit testing with an in-memory or temp-directory adapter.

### 2.4 Auth & RBAC

- **Authentication:** Email + password hashed with Argon2/bcrypt. Issues short-lived JWT access tokens (`15 min`) and refresh tokens (`7 days`) containing `user_id`, `tenant_id`, and `role`.
- **RBAC Matrix:**
  - `admin`: Full tenant management, member invites, document CRUD, Q&A, workflow triggers, and **approve/reject** `AWAITING_APPROVAL` runs.
  - `member`: Document upload/delete, Q&A, workflow triggers, view runs.
  - `viewer`: Read-only access to documents, Q&A, and workflow/audit logs.

### 2.5 Observability & Telemetry

- **Structured JSON Logging:** Every log line emitted by `api` and `worker` is single-line JSON to `stdout` containing `timestamp`, `level`, `service`, `request_id`, `tenant_id`, `user_id`, `job_id`, and `event`. Sensitive payloads, secrets, and `Authorization` headers are never logged.
- **Health Probes:**
  - `GET /healthz`: Fast process liveness check (`200 OK`).
  - `GET /readyz`: Verifies PostgreSQL (`SELECT 1`) and Redis (`PING`) connectivity before traffic routing.
- **AI Cost & Latency Telemetry:** Every ingestion job, Q&A query, and workflow step records `tokens_used`, `latency_ms`/`duration_ms`, and `estimated_cost_usd` in PostgreSQL.

---

## 3. Document Ingestion Flow

Document ingestion is strictly asynchronous so `POST /api/v1/documents` returns in `< 300ms` regardless of file size or embedding latency.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant API as FastAPI (apps/api)
    participant S3 as Object Storage
    participant DB as PostgreSQL 16
    participant Redis as Redis / ARQ
    participant Worker as ARQ Worker (apps/worker)
    participant Embed as Embedding Provider

    User->>API: POST /api/v1/documents (multipart file)
    API->>API: Validate MIME, ext (.pdf/.docx/.md/.txt), size <= 25MB, compute SHA-256
    API->>S3: PutObject tenants/{tenant_id}/documents/{doc_id}/{filename}
    API->>DB: TX: Insert documents (PENDING) + ingestion_jobs (PENDING, idempotency_key)
    API->>Redis: Enqueue ingest_document_job(job_id, tenant_id)
    API-->>User: 202 Accepted {document_id, job_id, status: PENDING}

    Redis->>Worker: Deliver ingest_document_job
    Worker->>DB: Update ingestion_jobs -> PROCESSING (started_at)
    Worker->>S3: GetObject tenants/{tenant_id}/documents/{doc_id}/{filename}
    Worker->>Worker: Extract text, normalize whitespace, chunk (~500 tokens, 50 overlap)
    Worker->>Embed: Batch generate embeddings (bounded retry/backoff)
    Embed-->>Worker: Vectors + token usage
    Worker->>DB: TX: Delete old chunks for (tenant_id, doc_id), insert new document_chunks (embedding + tsv)
    Worker->>DB: Update documents & ingestion_jobs -> COMPLETED (tokens, latency, cost)
```

### Engineering Details
- **Idempotency:** `documents` enforces `UNIQUE (tenant_id, file_sha256)` and `ingestion_jobs` enforces `UNIQUE (tenant_id, idempotency_key)`. Re-uploading an identical file or retrying a crashed job never creates duplicate chunks.
- **Chunking Strategy:** Recursive token-aware splitter targeting `500 tokens` with `50 tokens` overlap, preserving section/page metadata (`{"section": "...", "page": 3}`) and merging trailing fragments `< 40 tokens`.
- **Failure Handling:** If S3 write succeeds but DB commit fails, the API attempts best-effort S3 cleanup. If the worker fails after `max_tries = 3`, both `ingestion_jobs` and `documents` transition to `FAILED` with structured `error_code` and `error_message`.

---

## 4. RAG Architecture (Hybrid Retrieval & Grounding)

KnowFlow AI uses **tenant-scoped hybrid retrieval** combining dense semantic search (`pgvector`) and sparse keyword search (`tsvector`), fused via **Reciprocal Rank Fusion (RRF)**, followed by a strict **Evidence Gate** and **Citation Validator**.

```mermaid
flowchart TD
    Q["User Question: POST /api/v1/qa/query"] --> EmbedQ["Embed Query (EmbeddingProvider)"]
    EmbedQ --> Dense["Dense Search: pgvector Cosine Top 20 (WHERE tenant_id = :tid)"]
    Q --> Sparse["Sparse Search: tsvector GIN Top 20 (WHERE tenant_id = :tid)"]

    Dense --> RRF["Reciprocal Rank Fusion (k = 60) -> Select Top K (default 5)"]
    Sparse --> RRF

    RRF --> Gate{"Evidence Gate: chunks > 0 AND top_score >= 0.30?"}
    Gate -- "No" --> Refuse["Return Refusal: grounded=false, INSUFFICIENT_CONTEXT"]
    Gate -- "Yes" --> Prompt["Build Prompt with <context> Delimiters + Citation Rules"]
    Prompt --> LLM["Call LLM Provider (Bounded Timeout + Retry)"]
    LLM --> Validate["Citation Validator: Verify all [doc_id:chunk_id] in Retrieved Set"]
    Validate --> Audit["Log Query + Tokens + Latency to audit_logs"]
    Audit --> Resp["Return 200 OK {answer, grounded: true, citations[]}"]
```

### Engineering Reasoning & Trade-Offs
- **Why Hybrid Search + RRF?** Pure vector search often misses exact acronyms, policy codes, or error IDs; pure keyword search misses semantic synonyms. Running both in PostgreSQL and fusing with $\text{RRF}(c) = \frac{1}{60 + \text{rank}_{\text{vec}}(c)} + \frac{1}{60 + \text{rank}_{\text{kw}}(c)}$ gives robust recall without needing a cross-encoder reranker model (saving RAM and latency on Free Tier hardware).
- **Pre-Filter Tenant Isolation:** Both `pgvector` and `tsvector` subqueries filter `WHERE tenant_id = :tenant_id` **before** `ORDER BY` and `LIMIT`, guaranteeing zero cross-tenant leakage in top-k candidates.
- **Prompt Injection Defense:** Retrieved chunks are wrapped in `<context>` delimiters and treated strictly as untrusted data; system instructions explicitly forbid following commands inside retrieved documents.
- **Refusal Policy:** When the Evidence Gate fails, the API skips LLM generation entirely—saving tokens/cost and eliminating hallucinated answers.

---

## 5. Synchronous vs. Asynchronous Operations Breakdown

| Operation | Path | Target Latency | Idempotency Key | Retry / Gate Policy |
| :--- | :--- | :--- | :--- | :--- |
| **Auth (`/login`, `/refresh`, `/me`)** | Sync (FastAPI) | `< 150ms` p95 | N/A | Stateless JWT / DB lookup |
| **Document Upload (`POST /documents`)** | Sync S3 + DB -> Async ARQ | `< 300ms` p95 (`202`) | `sha256:{tenant_id}:{file_sha256}` | ARQ `max_tries=3`, backoff `10s, 30s, 90s`, timeout `120s` |
| **Document List / Detail** | Sync (FastAPI -> PG) | `< 100ms` p95 | N/A | Indexed tenant-scoped read |
| **RAG Q&A (`POST /qa/query`)** | Sync (FastAPI -> PG -> LLM) | `1s - 4s` | N/A | Bounded `top_k <= 10`, LLM timeout + 1–2 transient retries |
| **Trigger Workflow (`POST /workflows/runs`)** | Sync DB -> Async ARQ | `< 200ms` p95 (`202`) | Client-supplied `idempotency_key` | ARQ `max_tries=3`, `max_steps <= 10`, `30s`/step, `180s` total |
| **Approve/Reject Workflow** | Sync DB -> Async ARQ resume | `< 200ms` p95 (`200`) | `Idempotency-Key: {run_id}` on webhook | `admin`-only; pauses at `AWAITING_APPROVAL` until approved |

### Human-in-the-Loop (`AWAITING_APPROVAL`) Gate
For `knowledge_to_action` (and any future workflow with external side effects):
1. The worker researches tenant knowledge and drafts a Pydantic-validated `WebhookActionPayload`.
2. Instead of executing the HTTP POST, the worker saves `pending_action_payload`, sets `workflow_runs.status = 'AWAITING_APPROVAL'`, writes an `audit_logs` record, and exits cleanly.
3. An `admin` inspects the payload in the Approval Inbox and calls `/approve` or `/reject`.
4. Only on `/approve` does FastAPI transition the run to `PROCESSING` and enqueue `resume_workflow_job` to execute the side effect.

---

## 6. Security Boundaries & Failure Scenarios

### 6.1 Five-Layer Tenant Isolation
1. **Identity Layer:** JWT claims (`user_id`, `tenant_id`, `role`) are verified against `memberships` in PostgreSQL on every request. Client-supplied `tenant_id` values are never trusted.
2. **Repository Layer:** Every repository method requires `tenant_id: UUID` and filters every query with `.where(Model.tenant_id == tenant_id)`.
3. **Database Layer:** Every tenant-owned table has `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE` and composite indexes leading with `tenant_id`.
4. **Search Layer:** Both `pgvector` and `tsvector` queries filter by `tenant_id` prior to ranking/limiting.
5. **Storage & Queue Layer:** S3 keys are prefixed with `tenants/{tenant_id}/...`; ARQ job payloads carry `tenant_id` and re-verify DB ownership before execution.

### 6.2 Failure Scenarios & Mitigations

| Failure Scenario | Mitigation Strategy |
| :--- | :--- |
| **LLM Rate Limits (429) / Timeouts** | Bounded exponential backoff with jitter (max 3 attempts) + per-step `asyncio.wait_for(..., timeout=30s)` and total run token budget (`16,000` tokens). |
| **Worker Crash Mid-Ingestion** | ARQ retries the job up to 3 times. `document_chunks` are replaced atomically inside a DB transaction keyed by `(tenant_id, document_id)`—no partial or duplicate chunks. |
| **Worker Crash Mid-Workflow** | Completed steps are persisted in `workflow_steps` with `UNIQUE (tenant_id, run_id, step_index)`. Resuming or retrying checks existing step records and enforces `max_steps` hard cap (`10`). |
| **SSRF via `knowledge_to_action` Webhook** | Outbound URLs are validated before dispatch (and DNS-resolved IP checked) to block RFC1918 private ranges, loopback (`127.0.0.0/8`), link-local/cloud metadata (`169.254.0.0/16`), and non-HTTPS URLs in production. |
| **Corrupt / Oversized Upload** | FastAPI rejects files `> 25 MB` or unsupported MIME/extensions synchronously (`400`/`413`). Corrupt PDF/DOCX files fail cleanly in the worker with `FAILED` status and `PARSE_ERROR` code. |
| **Secrets & Credential Leakage** | All secrets loaded via Pydantic `BaseSettings` from `.env` / environment variables; never hardcoded or logged. Containers run as non-root `appuser`. |
