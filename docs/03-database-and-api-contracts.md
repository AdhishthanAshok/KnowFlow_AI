# 03 — Database & API Contracts

## 1. PostgreSQL 16 + `pgvector` Schema

Extensions required:
```sql
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";
```

### 1.1 Identity & Multi-Tenancy Tables

```sql
CREATE TABLE tenants (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        VARCHAR(120) NOT NULL,
    slug        VARCHAR(80)  NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           VARCHAR(255) NOT NULL UNIQUE,
    password_hash   VARCHAR(255) NOT NULL,
    full_name       VARCHAR(120) NOT NULL,
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID        NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    user_id     UUID        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role        VARCHAR(20) NOT NULL CHECK (role IN ('admin', 'member', 'viewer')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, user_id)
);

CREATE INDEX ix_memberships_tenant_user ON memberships (tenant_id, user_id);
CREATE INDEX ix_memberships_user ON memberships (user_id);
```

### 1.2 Knowledge & Ingestion Tables

```sql
CREATE TABLE documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID         NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    uploaded_by     UUID         NOT NULL REFERENCES users(id),
    title           VARCHAR(255) NOT NULL,
    filename        VARCHAR(255) NOT NULL,
    content_type    VARCHAR(100) NOT NULL,
    size_bytes      BIGINT       NOT NULL CHECK (size_bytes > 0),
    file_sha256     CHAR(64)     NOT NULL,
    storage_key     VARCHAR(512) NOT NULL,
    status          VARCHAR(20)  NOT NULL CHECK (status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')),
    chunk_count     INTEGER      NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, file_sha256)
);

CREATE INDEX ix_documents_tenant_status ON documents (tenant_id, status, created_at DESC);

CREATE TABLE ingestion_jobs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID         NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    document_id     UUID         NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idempotency_key VARCHAR(128) NOT NULL,
    status          VARCHAR(20)  NOT NULL CHECK (status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')),
    attempt_count   INTEGER      NOT NULL DEFAULT 0,
    error_code      VARCHAR(64),
    error_message   TEXT,
    tokens_used     INTEGER      NOT NULL DEFAULT 0,
    latency_ms      INTEGER      NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(10, 6) NOT NULL DEFAULT 0,
    started_at      TIMESTAMPTZ,
    completed_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE INDEX ix_ingestion_jobs_tenant_doc ON ingestion_jobs (tenant_id, document_id, created_at DESC);

CREATE TABLE document_chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID    NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    document_id     UUID    NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL,
    content         TEXT    NOT NULL,
    token_count     INTEGER NOT NULL,
    metadata        JSONB   NOT NULL DEFAULT '{}'::jsonb,
    embedding       VECTOR(384) NOT NULL, -- matches local all-MiniLM-L6-v2 (or configurable 1536)
    tsv             TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, document_id, chunk_index)
);

CREATE INDEX ix_chunks_tenant_doc ON document_chunks (tenant_id, document_id);
CREATE INDEX ix_chunks_tsv_gin ON document_chunks USING GIN (tsv);
CREATE INDEX ix_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops);
```

### 1.3 Agent Workflows & Audit Tables

```sql
CREATE TABLE workflow_runs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id               UUID         NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    triggered_by            UUID         NOT NULL REFERENCES users(id),
    workflow_type           VARCHAR(64)  NOT NULL CHECK (workflow_type IN ('policy_triage', 'knowledge_to_action')),
    idempotency_key         VARCHAR(128) NOT NULL,
    status                  VARCHAR(24)  NOT NULL CHECK (
                                status IN ('PENDING', 'PROCESSING', 'AWAITING_APPROVAL', 'COMPLETED', 'FAILED', 'REJECTED')
                            ),
    max_steps               INTEGER      NOT NULL DEFAULT 6 CHECK (max_steps BETWEEN 1 AND 10),
    current_step            INTEGER      NOT NULL DEFAULT 0,
    input_payload           JSONB        NOT NULL,
    output_payload          JSONB,
    pending_action_payload  JSONB,
    approved_by             UUID         REFERENCES users(id),
    approved_at             TIMESTAMPTZ,
    error_code              VARCHAR(64),
    error_message           TEXT,
    total_tokens            INTEGER        NOT NULL DEFAULT 0,
    total_latency_ms        INTEGER        NOT NULL DEFAULT 0,
    estimated_cost_usd      NUMERIC(10, 6) NOT NULL DEFAULT 0,
    created_at              TIMESTAMPTZ    NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE INDEX ix_workflow_runs_tenant_status ON workflow_runs (tenant_id, status, created_at DESC);

CREATE TABLE workflow_steps (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID        NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    run_id          UUID        NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    step_index      INTEGER     NOT NULL,
    step_name       VARCHAR(64) NOT NULL,
    status          VARCHAR(20) NOT NULL CHECK (status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED', 'SKIPPED')),
    input_data      JSONB       NOT NULL DEFAULT '{}'::jsonb,
    output_data     JSONB,
    tokens_used     INTEGER     NOT NULL DEFAULT 0,
    duration_ms     INTEGER     NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(10, 6) NOT NULL DEFAULT 0,
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, run_id, step_index)
);

CREATE INDEX ix_workflow_steps_tenant_run ON workflow_steps (tenant_id, run_id, step_index);

CREATE TABLE audit_logs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID         NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    actor_user_id   UUID         REFERENCES users(id),
    action          VARCHAR(80)  NOT NULL,
    resource_type   VARCHAR(64)  NOT NULL,
    resource_id     UUID,
    metadata        JSONB        NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX ix_audit_logs_tenant_created ON audit_logs (tenant_id, created_at DESC);
```

---

## 2. Job & Workflow State Machines

### Ingestion Job State Machine
```text
PENDING ──(worker picks up)──> PROCESSING ──(chunks + vectors saved)──> COMPLETED
                                   │
                                   └──(retries exhausted / fatal parse error)──> FAILED
```

### Agent Workflow State Machine
```text
PENDING ──> PROCESSING ──(no gated action)──────────────────────────> COMPLETED
                │
                ├──(external side effect requires approval)──> AWAITING_APPROVAL
                │                                                 ├──(admin approve)──> PROCESSING ──> COMPLETED | FAILED
                │                                                 └──(admin reject)───> REJECTED
                └──(max_steps exceeded / timeout / error)────> FAILED
```

---

## 3. Core REST API Contracts (`/api/v1`)

All protected endpoints require `Authorization: Bearer <access_token>`.

### 3.1 Health & Readiness
- `GET /healthz` -> `200 OK` `{ "status": "ok" }` (process alive).
- `GET /readyz` -> `200 OK` `{ "status": "ready", "postgres": "ok", "redis": "ok" }` or `503 Service Unavailable`.

### 3.2 Auth & Tenant
- `POST /api/v1/auth/register` (Public): Creates user + tenant + `admin` membership.
  - Req: `{ "email": "...", "password": "...", "full_name": "...", "tenant_name": "..." }`
  - Res (`201`): `{ "access_token": "...", "refresh_token": "...", "token_type": "bearer", "tenant_id": "uuid", "role": "admin" }`
- `POST /api/v1/auth/login` (Public):
  - Req: `{ "email": "...", "password": "...", "tenant_slug": "..." }`
  - Res (`200`): `{ "access_token": "...", "refresh_token": "...", "token_type": "bearer", "tenant_id": "uuid", "role": "..." }`
- `POST /api/v1/auth/refresh` (Public): `{ "refresh_token": "..." }` -> `200 OK` new access token.
- `GET /api/v1/auth/me` (Any role): Returns `{ "user_id": "uuid", "email": "...", "tenant_id": "uuid", "role": "..." }`.

### 3.3 Documents & Ingestion
- `POST /api/v1/documents` (`admin`, `member`): Multipart upload (`file`, optional `title`).
  - Res (`202 Accepted`): `{ "document_id": "uuid", "job_id": "uuid", "status": "PENDING", "duplicate": false }`
- `GET /api/v1/documents` (`admin`, `member`, `viewer`): Paginated list (`limit`, `offset`, `status`).
  - Res (`200 OK`): `{ "items": [{ "id", "title", "filename", "content_type", "size_bytes", "status", "chunk_count", "created_at", "updated_at" }], "total": 12, "limit": 20, "offset": 0 }`
- `GET /api/v1/documents/{document_id}` (`admin`, `member`, `viewer`): Document metadata + `latest_job` (`ingestion_jobs` record or `null`).
- `DELETE /api/v1/documents/{document_id}` (`admin`, `member`): Deletes DB records + S3/local object + writes `audit_logs` (`204 No Content`).

### 3.4 Grounded RAG Q&A
- `POST /api/v1/qa/query` (`admin`, `member`, `viewer`):
  - Req: `{ "question": "What is our data retention period?", "top_k": 5 }`
  - Res (`200 OK`):
    ```json
    {
      "answer": "Customer logs are retained for 90 days [doc_id:chunk_id].",
      "grounded": true,
      "refusal_reason": null,
      "citations": [
        {
          "document_id": "uuid",
          "document_title": "Security Policy v2.pdf",
          "chunk_id": "uuid",
          "snippet": "...retained for 90 days...",
          "score": 0.84
        }
      ]
    }
    ```

### 3.5 Agent Workflows & Approvals
- `POST /api/v1/workflows/runs` (`admin`, `member`):
  - Req: `{ "workflow_type": "policy_triage", "idempotency_key": "client-uuid", "input_payload": { ... } }`
  - Res (`202 Accepted`): `{ "run_id": "uuid", "status": "PENDING" }`
- `GET /api/v1/workflows/runs` (`admin`, `member`, `viewer`): Filterable by `status` (e.g., `AWAITING_APPROVAL`).
- `GET /api/v1/workflows/runs/{run_id}` (`admin`, `member`, `viewer`): Full run details, `steps[]`, and `pending_action_payload`.
- `POST /api/v1/workflows/runs/{run_id}/approve` (`admin` only):
  - Req: `{ "comment": "Approved for webhook dispatch" }`
  - Res (`200 OK`): `{ "run_id": "uuid", "status": "PROCESSING" }`
- `POST /api/v1/workflows/runs/{run_id}/reject` (`admin` only):
  - Req: `{ "reason": "Incorrect target channel" }`
  - Res (`200 OK`): `{ "run_id": "uuid", "status": "REJECTED" }`

---

## 4. Worker Job Payload Contracts (ARQ / Redis)

```python
class IngestDocumentPayload(BaseModel):
    tenant_id: UUID
    document_id: UUID
    job_id: UUID
    storage_key: str
    idempotency_key: str

class RunWorkflowPayload(BaseModel):
    tenant_id: UUID
    run_id: UUID
    workflow_type: Literal["policy_triage", "knowledge_to_action"]
    resume_from_approval: bool = False
```

- **Retry Policy:** `max_tries = 3`, exponential backoff (`10s`, `30s`, `90s`), per-job timeout `120s` (ingestion) / `180s` (workflow).
