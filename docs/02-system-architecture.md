# 02 — System Architecture

## 1. End-to-End Architecture Diagram

```mermaid
                        +-----------------------------+
                        |   Next.js Thin Client (UI)  |
                        |  Auth | Docs | Q&A | Inbox  |
                        +--------------+--------------+
                                       | HTTPS (REST / JSON)
                                       v
                        +-----------------------------+
                        |   Caddy Reverse Proxy       |
                        |  (TLS / Rate Limit / Gzip)  |
                        +--------------+--------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
|                         FastAPI Application (apps/api)                      |
|  +-----------------+   +-------------------+   +-------------------------+  |
|  | Auth & RBAC Dep |   | Routers (v1 REST) |   | RAG Query Service       |  |
|  | JWT -> tenant_id|   | /auth /tenants    | Hybrid Search + Ground  |  |
|  +-----------------+   | /docs /qa /health |   +-------------------------+  |
|                        | /workflows        |               |                |
|                        +---------+---------+               |                |
|                                  |                         |                |
|                        +---------v---------+               |                |
|                        | Tenant-Scoped     |<--------------+                |
|                        | Repositories      |                                |
|                        +---------+---------+                                |
+----------------------------------|------------------------------------------+
                                   |
          +------------------------+------------------------+
          |                        |                        |
          v                        v                        v
+-------------------+   +---------------------+   +-----------------------+
| PostgreSQL 16     |   | Redis 7             |   | Object Storage Adapter|
| + pgvector (HNSW) |   | (ARQ Queue & Cache) |   | S3 / Local FS         |
| + tsvector (GIN)  |   +----------+----------+   | (MinIO/GCS compat)    |
+---------+---------+              |              +-----------+-----------+
          ^                        |                          ^
          |                        v                          |
+---------|---------------------------------------------------|---------------+
|         |             ARQ Async Workers (apps/worker)       |               |
|  +------+---------------+         +-------------------------+------------+  |
|  | Ingestion Worker     |         | Agent Workflow Worker                |  |
|  | Parse -> Chunk ->    |         | Bounded Steps -> Tool Validation ->  |  |
|  | Embed -> Upsert      |         | Approval Gate (AWAITING_APPROVAL)    |  |
|  +----------------------+         +--------------------------------------+  |
+-----------------------------------------------------------------------------+
                                       |
                                       v
                        +-----------------------------+
                        | External LLM / Webhook APIs |
                        | (Timeouts + Circuit/Retry)  |
                        +-----------------------------+
```

---

## 2. Sync vs. Async Boundaries

| Operation | Execution Path | Target Latency | Reason |
| :--- | :--- | :--- | :--- |
| Auth (Login / Refresh / Me) | Sync (FastAPI) | `< 150ms` | Immediate session issuance. |
| Tenant & Team Members (`/tenants/*`) | Sync (FastAPI -> PostgreSQL) | `< 150ms` | Indexed tenant-scoped directory, Argon2id provisioning, and audit logging. |
| Document Upload | Sync upload to S3 + DB insert (`PENDING`) + ARQ enqueue -> `202 Accepted` | `< 300ms` | Parsing/embedding are CPU/IO heavy. |
| Document Status / List | Sync (FastAPI -> PostgreSQL) | `< 100ms` | Indexed tenant-scoped read. |
| RAG Q&A Query | Sync (FastAPI -> Hybrid Search -> LLM) | `1s - 4s` | Interactive user query; bounded `top_k` & max tokens. |
| Agent Workflow Trigger | Sync DB insert (`PENDING`) + ARQ enqueue -> `202 Accepted` | `< 200ms` | Multi-step LLM/tool execution is long-running. |
| Agent Approval / Reject | Sync DB state update + ARQ resume enqueue -> `200 OK` | `< 200ms` | Side-effect execution runs asynchronously in worker. |

---

## 3. Core Request & Worker Data Flows

### 3.1 Document Ingestion Flow
1. **Upload:** Client sends `POST /api/v1/documents` with multipart file.
2. **Validate & Store:** FastAPI validates MIME/extension/size (`<= 25 MB`), computes SHA-256, writes raw bytes to `tenants/{tenant_id}/documents/{document_id}/{filename}`.
3. **Persist & Enqueue:** Within a DB transaction, FastAPI inserts `documents` (`status=PENDING`) and `ingestion_jobs` (`status=PENDING`, `idempotency_key=sha256:{tenant_id}:{file_sha256}`). After commit, FastAPI enqueues `ingest_document_job(job_id, tenant_id)` to Redis/ARQ and returns `202 Accepted`.
4. **Worker Execution:**
   - Transitions `ingestion_jobs` to `PROCESSING` (`started_at = now()`).
   - Downloads raw file from S3 using tenant-scoped key.
   - Extracts text (PDF/DOCX/MD/TXT), splits into overlapping chunks (`~500 tokens`, `50 overlap`).
   - Generates embeddings in batches with bounded retry/backoff.
   - Replaces chunks for `(tenant_id, document_id)` idempotently in `document_chunks`.
   - Marks `ingestion_jobs` and `documents` as `COMPLETED` (or `FAILED` with `error_code` and `error_message`).

### 3.2 Grounded RAG Q&A Flow
1. Client sends `POST /api/v1/qa/query` with `{ "question": "...", "top_k": 5 }`.
2. FastAPI embeds the question, runs **Hybrid Search** in PostgreSQL (`pgvector` cosine distance + `tsvector` rank, both filtered by `WHERE tenant_id = :tenant_id`), and fuses results via Reciprocal Rank Fusion (RRF).
3. If top fused score < relevance threshold (or 0 chunks), FastAPI returns a structured **insufficient context refusal** without calling generation or fabricating citations.
4. Otherwise, FastAPI sends the prompt + numbered chunks to the LLM with strict citation instructions, validates citations against the retrieved `chunk_id`s, logs query metadata to `audit_logs`, and returns the answer + `citations[]`.

### 3.3 Agent Workflow & Approval Gate Flow
1. Client sends `POST /api/v1/workflows/runs` (`workflow_type`, `input_payload`).
2. FastAPI validates `input_payload` with Pydantic, inserts `workflow_runs` (`status=PENDING`), enqueues `run_workflow_job(run_id, tenant_id)`, and returns `202 Accepted`.
3. Worker transitions run to `PROCESSING` and executes bounded steps (`step_index < max_steps`), recording each step in `workflow_steps`.
4. If a step requires an external side effect (e.g., webhook POST) and is not pre-approved, the worker writes `pending_action_payload`, transitions `workflow_runs.status` to `AWAITING_APPROVAL`, logs an `audit_logs` entry, and stops cleanly.
5. An `admin` calls `POST /api/v1/workflows/runs/{run_id}/approve`. FastAPI verifies `admin` role + tenant ownership, transitions state to `PROCESSING`, records approval in `audit_logs`, and enqueues `resume_workflow_job(run_id, tenant_id)`.
6. Worker executes the approved side effect (with timeout + idempotency key) and marks the run `COMPLETED` (or `FAILED`).

---

## 4. Multi-Tenant Isolation Strategy

Isolation is enforced at **five independent layers** (defense in depth):

1. **Identity Layer (JWT + Dependency):** `get_current_context()` extracts `user_id`, `tenant_id`, and `role` from the signed JWT and verifies active membership in PostgreSQL. Client-supplied `tenant_id` in request bodies/query params is never trusted.
2. **Repository Layer:** Every repository method signature requires `tenant_id: UUID` as its first argument. Every `SELECT`, `UPDATE`, and `DELETE` includes `.where(Model.tenant_id == tenant_id)`.
3. **Database & Index Layer:** All tenant-owned tables have `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE` and composite indexes leading with `tenant_id` (e.g., `(tenant_id, status)`, `(tenant_id, document_id)`).
4. **Vector & Keyword Search Layer:** Both `pgvector` similarity queries and `tsvector` queries filter on `tenant_id = :tenant_id` **before** ranking/limiting, preventing cross-tenant leakage in top-k results.
5. **Object Storage & Queue Layer:**
   - S3/local keys always start with `tenants/{tenant_id}/...`.
   - ARQ job payloads always carry `tenant_id` and re-verify DB ownership before processing.
