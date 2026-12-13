# KnowFlow AI — Database & State Machine Design

> **Status:** Design Specification (Step 2)
> **Engine:** PostgreSQL 16 + `pgvector` (`asyncpg` + SQLAlchemy 2.x Async + Alembic)
> **Invariant:** Every tenant-owned table enforces `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE` and composite indexes leading with `tenant_id`.

---

## 1. Entity-Relationship (ER) Diagram

```mermaid
erDiagram
    tenants ||--o{ memberships : "has"
    users ||--o{ memberships : "belongs_to"
    tenants ||--o{ documents : "owns"
    users ||--o{ documents : "uploads"
    documents ||--o{ ingestion_jobs : "processed_by"
    tenants ||--o{ ingestion_jobs : "scopes"
    documents ||--o{ document_chunks : "split_into"
    tenants ||--o{ document_chunks : "scopes"
    tenants ||--o{ workflow_runs : "scopes"
    users ||--o{ workflow_runs : "triggers_or_approves"
    workflow_runs ||--o{ workflow_steps : "contains"
    tenants ||--o{ workflow_steps : "scopes"
    tenants ||--o{ audit_logs : "scopes"
    users ||--o{ audit_logs : "acts_in"

    tenants {
        uuid id PK
        varchar name
        varchar slug UK
        timestamptz created_at
    }

    users {
        uuid id PK
        varchar email UK
        varchar password_hash
        varchar full_name
        boolean is_active
        timestamptz created_at
    }

    memberships {
        uuid id PK
        uuid tenant_id FK
        uuid user_id FK
        varchar role
        timestamptz created_at
    }

    documents {
        uuid id PK
        uuid tenant_id FK
        uuid uploaded_by FK
        varchar title
        varchar filename
        varchar content_type
        bigint size_bytes
        char file_sha256
        varchar storage_key
        varchar status
        int chunk_count
        timestamptz created_at
        timestamptz updated_at
    }

    ingestion_jobs {
        uuid id PK
        uuid tenant_id FK
        uuid document_id FK
        varchar idempotency_key
        varchar status
        int attempt_count
        varchar error_code
        text error_message
        int tokens_used
        int latency_ms
        numeric estimated_cost_usd
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
    }

    document_chunks {
        uuid id PK
        uuid tenant_id FK
        uuid document_id FK
        int chunk_index
        text content
        int token_count
        jsonb metadata
        vector embedding
        tsvector tsv
        timestamptz created_at
    }

    workflow_runs {
        uuid id PK
        uuid tenant_id FK
        uuid triggered_by FK
        varchar workflow_type
        varchar idempotency_key
        varchar status
        int max_steps
        int current_step
        jsonb input_payload
        jsonb output_payload
        jsonb pending_action_payload
        uuid approved_by FK
        timestamptz approved_at
        varchar error_code
        text error_message
        int total_tokens
        int total_latency_ms
        numeric estimated_cost_usd
        timestamptz created_at
        timestamptz updated_at
    }

    workflow_steps {
        uuid id PK
        uuid tenant_id FK
        uuid run_id FK
        int step_index
        varchar step_name
        varchar status
        jsonb input_data
        jsonb output_data
        int tokens_used
        int duration_ms
        numeric estimated_cost_usd
        text error_message
        timestamptz created_at
    }

    audit_logs {
        uuid id PK
        uuid tenant_id FK
        uuid actor_user_id FK
        varchar action
        varchar resource_type
        uuid resource_id
        jsonb metadata
        timestamptz created_at
    }
```

---

## 2. Schema Definition & Index Design

Required PostgreSQL extensions (installed via initial Alembic migration):
```sql
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";
```

### 2.1 Identity & Multi-Tenancy (`tenants`, `users`, `memberships`)

- **`tenants`:** Root isolation boundary (`id`, `name`, `slug` unique).
- **`users`:** Global user identity (`email` unique, Argon2/bcrypt `password_hash`, `is_active`).
- **`memberships`:** Joins `users` to `tenants` with `role IN ('admin', 'member', 'viewer')` and `UNIQUE (tenant_id, user_id)`.
- **Indexes:**
  - `ix_memberships_tenant_user ON memberships (tenant_id, user_id)` — fast RBAC & membership verification on every request.
  - `ix_memberships_user ON memberships (user_id)` — fast lookup of a user's tenants during login.

### 2.2 Knowledge & Ingestion (`documents`, `ingestion_jobs`, `document_chunks`)

- **`documents`:**
  - Stores file metadata, `size_bytes > 0`, `file_sha256` (`CHAR(64)`), `storage_key` (`tenants/{tenant_id}/documents/{document_id}/{filename}`), `status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')`, and `chunk_count`.
  - **Constraint:** `UNIQUE (tenant_id, file_sha256)` prevents duplicate document storage within the same tenant while allowing different tenants to upload identical files independently.
  - **Index:** `ix_documents_tenant_status ON documents (tenant_id, status, created_at DESC)` — powers paginated document list/status queries in `< 100ms`.

- **`ingestion_jobs`:**
  - Tracks async ARQ execution with `idempotency_key`, `attempt_count`, `error_code`, `error_message`, `tokens_used`, `latency_ms`, `estimated_cost_usd`, `started_at`, and `completed_at`.
  - **Constraint:** `UNIQUE (tenant_id, idempotency_key)` guarantees idempotent job creation.
  - **Index:** `ix_ingestion_jobs_tenant_doc ON ingestion_jobs (tenant_id, document_id, created_at DESC)`.

- **`document_chunks`:**
  - Stores `chunk_index`, `content`, `token_count`, `metadata` (`JSONB` for page/section), `embedding VECTOR(384)` (configurable via migration to match `EmbeddingProvider`, e.g., `384` for `all-MiniLM-L6-v2` or `768`/`1536` for Gemini/API embeddings), and a generated `tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED`.
  - **Constraint:** `UNIQUE (tenant_id, document_id, chunk_index)` prevents duplicate chunk insertion on retries.
  - **Indexes:**
    - `ix_chunks_tenant_doc ON document_chunks (tenant_id, document_id)` — fast tenant-scoped chunk cleanup on re-ingestion or document deletion.
    - `ix_chunks_tsv_gin ON document_chunks USING GIN (tsv)` — fast sparse keyword search.
    - `ix_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops)` — fast approximate nearest-neighbor cosine similarity search.

### 2.3 Agent Workflows & Audit (`workflow_runs`, `workflow_steps`, `audit_logs`)

- **`workflow_runs`:**
  - Tracks `workflow_type IN ('policy_triage', 'knowledge_to_action')`, `idempotency_key`, `status IN ('PENDING', 'PROCESSING', 'AWAITING_APPROVAL', 'COMPLETED', 'FAILED', 'REJECTED')`, `max_steps CHECK (max_steps BETWEEN 1 AND 10)`, `current_step`, `input_payload`, `output_payload`, `pending_action_payload`, `approved_by`, `approved_at`, `total_tokens`, `total_latency_ms`, and `estimated_cost_usd`.
  - **Constraint:** `UNIQUE (tenant_id, idempotency_key)`.
  - **Index:** `ix_workflow_runs_tenant_status ON workflow_runs (tenant_id, status, created_at DESC)` — powers the Admin Approval Inbox (`WHERE tenant_id = :tid AND status = 'AWAITING_APPROVAL'`).

- **`workflow_steps`:**
  - Immutable per-step execution log (`step_index`, `step_name`, `status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED', 'SKIPPED')`, `input_data`, `output_data`, `tokens_used`, `duration_ms`, `estimated_cost_usd`, `error_message`).
  - **Constraint:** `UNIQUE (tenant_id, run_id, step_index)`.
  - **Index:** `ix_workflow_steps_tenant_run ON workflow_steps (tenant_id, run_id, step_index)`.

- **`audit_logs`:**
  - Append-only security and compliance trail (`actor_user_id`, `action`, `resource_type`, `resource_id`, `metadata`, `created_at`).
  - **Index:** `ix_audit_logs_tenant_created ON audit_logs (tenant_id, created_at DESC)`.

---

## 3. Job & Workflow State Machines

### 3.1 Ingestion Job State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING: API creates job & enqueues ARQ
    PENDING --> PROCESSING: Worker dequeues job
    PROCESSING --> COMPLETED: Chunks + vectors saved atomically
    PROCESSING --> FAILED: Retries exhausted or fatal parse error
    COMPLETED --> [*]
    FAILED --> [*]
```

### 3.2 Agent Workflow State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING: API creates run & enqueues ARQ
    PENDING --> PROCESSING: Worker starts bounded loop
    PROCESSING --> COMPLETED: Read-only workflow finishes (e.g. policy_triage)
    PROCESSING --> AWAITING_APPROVAL: External side effect requires admin approval
    PROCESSING --> FAILED: max_steps exceeded, timeout, or unrecoverable error

    AWAITING_APPROVAL --> PROCESSING: Admin calls /approve (enqueues resume job)
    AWAITING_APPROVAL --> REJECTED: Admin calls /reject

    COMPLETED --> [*]
    FAILED --> [*]
    REJECTED --> [*]
```

---

## 4. Engineering Reasoning & Trade-Offs

1. **Composite Indexes Leading with `tenant_id`:**
   Every multi-tenant query filters by `tenant_id` first. Leading composite B-tree indexes with `tenant_id` ensures PostgreSQL narrows the scan to a single tenant's slice before sorting by `status` or `created_at DESC`, keeping list/status endpoints under `100ms`.
2. **HNSW vs. IVFFlat for `pgvector`:**
   We chose `HNSW` (`vector_cosine_ops`) over `IVFFlat` because HNSW delivers superior recall-vs-latency without requiring a separate training/clustering step on populated data—making empty-table migrations and incremental document uploads seamless. Trade-off: HNSW uses more memory during index builds, which is mitigated by keeping v1 chunk volumes bounded and configuring 2 GB swap on the Free Tier EC2 host.
3. **Stored Generated `tsvector` Column:**
   `tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED` keeps the full-text index automatically synchronized with `content` inside PostgreSQL, eliminating application-level sync bugs.
4. **Embedding Dimension Coupling:**
   `VECTOR(384)` matches the $0 local default (`all-MiniLM-L6-v2`). If switching to Gemini embeddings (e.g., 768 or 1536/3072 dims), an explicit Alembic migration and chunk re-indexing are required. This avoids the overhead of polymorphic/unindexed vector columns.
5. **Alembic Migrations & Test Isolation:**
   All schema changes go strictly through Alembic (`alembic upgrade head`); `Base.metadata.create_all()` is never used in production. Integration tests run against an isolated test database or per-test transactional rollback—never against dev or prod data.
