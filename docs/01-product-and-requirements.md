# 01 — Product & Requirements (v1)

## 1. Product Vision

**KnowFlow AI** is a multi-tenant Enterprise AI Knowledge & Workflow Platform. It enables organizations (tenants) to ingest internal documents (PDF, Markdown, TXT, DOCX), ask grounded questions with verifiable source citations, and run bounded, auditable AI agent workflows with human-in-the-loop approval gates for external side effects.

---

## 2. Target Personas & RBAC Matrix

Every authenticated user belongs to a tenant via `memberships` with one of three roles: `admin`, `member`, or `viewer`.

| Capability | `admin` | `member` | `viewer` |
| :--- | :---: | :---: | :---: |
| Manage tenant settings & provision/remove members | Yes | No | No |
| View workspace member directory (`/api/v1/tenants/members`) | Yes | Yes | Yes |
| Upload, re-index, and delete documents | Yes | Yes | No |
| View documents & ingestion job status | Yes | Yes | Yes |
| Query RAG Q&A (`/api/v1/qa/query`) | Yes | Yes | Yes |
| Trigger agent workflows (`/api/v1/workflows/runs`) | Yes | Yes | No |
| View workflow runs, step logs, and audit logs | Yes | Own / Tenant | Tenant (Read-only) |
| Approve or reject `AWAITING_APPROVAL` workflow steps | Yes | No | No |
| Configure pre-approved webhook/action policies | Yes | No | No |

> **Rule:** `admin`-only endpoints must enforce role checks in FastAPI dependencies (`require_role("admin")`). Cross-tenant access is unconditionally forbidden regardless of role.

---

## 3. Functional Requirements (v1)

### FR-1: Multi-Tenant Auth & Membership
- Email + password registration/login issuing short-lived JWT access tokens (`15 min`) and refresh tokens (`7 days`) with `user_id`, `tenant_id`, and `role` claims.
- Tenant creation bootstrap (creates tenant + initial `admin` membership atomically).
- **Admin Team Provisioning & Credential Hand-Off:** Workspace `admin` users can provision employees directly in `/team` (`POST /api/v1/tenants/members`) with `full_name`, `email`, `password` (min 8 chars, Argon2id-hashed), and `role` (`admin`, `member`, `viewer`), receive a one-time credential summary (workspace slug, email, initial password, role) to hand off to the employee, update member roles (`PATCH`), and remove members (`DELETE`) with last-active-admin protection. Existing users can be attached to additional workspaces without exposing cross-tenant details.
- All authenticated workspace roles (`admin`, `member`, `viewer`) can view the read-only member directory scoped to their active `tenant_id`.

### FR-2: Async Document Ingestion Pipeline
- Upload `.pdf`, `.md`, `.txt`, and `.docx` files up to `25 MB` via multipart upload.
- Server stores raw file in tenant-scoped object storage (`tenants/{tenant_id}/documents/{document_id}/{filename}`), creates a `documents` record and `ingestion_jobs` record (`PENDING`), enqueues an ARQ job, and returns `202 Accepted` with `job_id`.
- Worker parses text, normalizes whitespace, chunks with overlap, generates embeddings, stores `document_chunks` with `pgvector` embeddings + `tsvector` full-text index, and transitions job state to `COMPLETED` or `FAILED`.
- Idempotent re-ingestion: duplicate file SHA-256 within the same tenant or explicit retry reuses idempotency keys without duplicating chunks.

### FR-3: Grounded Hybrid-Search RAG Q&A
- Accepts a user question, retrieves top-k chunks strictly filtered by `tenant_id` using hybrid search (dense `pgvector` cosine similarity + sparse PostgreSQL `tsvector` BM25/rank via Reciprocal Rank Fusion).
- Generates an answer grounded **only** in retrieved chunks, returning inline citations (`[doc_id:chunk_id]`) and structured `citations[]` metadata (document title, chunk snippet, score).
- **Refusal Policy:** If no chunks meet the minimum relevance threshold or context is insufficient, the system must explicitly decline to answer rather than hallucinating.

### FR-4: Bounded Agent Workflows & Approval Gates
- Support two concrete v1 workflows:
  1. **Policy Compliance Triage (`policy_triage`):** Analyzes a submitted text/document against tenant policy docs, classifies risk/gaps with citations, and outputs a structured compliance report.
  2. **Knowledge-to-Action (`knowledge_to_action`):** Researches tenant knowledge to draft an action payload (e.g., webhook/ticket/notification summary), then pauses at `AWAITING_APPROVAL` before executing the external side effect.
- Every workflow run enforces `max_steps` (default `6`, hard cap `10`), per-step timeout (`30s`), total token budget, Pydantic-validated tool I/O, and immutable `audit_logs` entries.
- `admin` users can approve or reject paused runs via `/api/v1/workflows/runs/{run_id}/approve` or `/reject`.

### FR-5: Thin Next.js Client
- Minimal functional UI covering: Login/Register, Document Upload + Polling Status Table, Q&A Chat with Citation Inspector, and Admin Workflow Approval Inbox.

---

## 4. Non-Functional Requirements (v1)

| Category | Requirement |
| :--- | :--- |
| **Latency** | Non-streaming REST endpoints `< 300ms` p95 (excluding LLM generation). Ingestion upload returns `202` immediately. |
| **Isolation** | Zero cross-tenant leakage in SQL, `pgvector`, `tsvector`, Redis keys, or S3 object paths. |
| **Reliability** | ARQ jobs use bounded exponential backoff (max 3 retries), idempotency keys, and explicit `FAILED` error codes. External LLM/embedding/storage calls handle rate limits/timeouts with bounded retries and record token usage, latency, and estimated cost per job/run. |
| **Observability** | Structured JSON logs with `request_id`, `tenant_id`, `user_id`, `job_id`. `/healthz` and `/readyz` endpoints. |
| **Security** | Argon2/bcrypt password hashing, JWT signature verification, Pydantic `BaseSettings` for secrets, non-root containers. |
| **Cost** | `$0` local dev (Docker Compose + local MinIO/FS + local/free-tier embeddings/LLM); AWS Free Tier credit-safe prod. |

---

## 5. Strict v1 Scope Boundaries (Out of Scope)

The following are **explicitly excluded from v1** to protect delivery speed and backend quality:
- Enterprise SSO / SAML / OIDC / SCIM provisioning.
- Stripe billing, usage metering, or subscription tiers.
- Visual drag-and-drop workflow builder UI (v1 uses code-defined, schema-validated workflow graphs).
- Real-time collaborative document editing or connectors (Google Drive, Notion, Slack OAuth sync).
- Multi-region active-active deployment or Kubernetes/ECS orchestration (v1 targets single-node Docker Compose on EC2).
- Custom fine-tuned models or self-hosted GPU inference clusters.
