# 04 — AI RAG & Agent Workflows

## 1. Ingestion, Chunking & Hybrid Search Pipeline

### 1.1 Document Parsing & Chunking
- **Supported Formats:** `.pdf` (`pypdf` / `pymupdf`), `.docx` (`python-docx`), `.md` / `.txt` (UTF-8 decode).
- **Normalization:** Collapse excessive whitespace, strip null bytes, preserve section headings as chunk metadata (`{"section": "...", "page": 3}`).
- **Chunking Strategy:** Recursive character/token splitter targeting `500 tokens` per chunk with `50 tokens` overlap. Minimum chunk size `40 tokens` (merge trailing tiny fragments).
- **Embeddings:** Configurable provider interface (`EmbeddingProvider`). Default $0 local/dev model: `sentence-transformers/all-MiniLM-L6-v2` (384 dims) or free-tier API embedding provider with matching vector dimension in `document_chunks.embedding`.

### 1.2 Tenant-Scoped Hybrid Search + RRF
Every retrieval query executes two SQL subqueries **both strictly filtered by `tenant_id = :tenant_id`**:
1. **Dense Vector Search:** Top `20` chunks ordered by `embedding <=> :query_embedding` (`pgvector` cosine distance, HNSW index).
2. **Sparse Keyword Search:** Top `20` chunks matching `tsv @@ plainto_tsquery('english', :query)` ordered by `ts_rank_cd(tsv, ...)` (GIN index).
3. **Reciprocal Rank Fusion (RRF):**
   $$\text{RRF}(c) = \frac{1}{k + \text{rank}_{\text{vec}}(c)} + \frac{1}{k + \text{rank}_{\text{kw}}(c)}, \quad k = 60$$
   Select top `K` (default `5`, max `10`) chunks by combined RRF score.

### 1.3 Grounded Generation & Refusal Policy
- **Minimum Evidence Gate:** If `chunks` is empty OR top vector cosine similarity `< 0.30` (and no strong keyword match), skip LLM generation and return:
  - `grounded: false`
  - `answer: "I cannot answer this based on the available tenant documents."`
  - `refusal_reason: "INSUFFICIENT_CONTEXT"`
  - `citations: []`
- **Citation Verification:** The system prompt instructs the model to cite every factual claim using `[document_id:chunk_id]`. A post-generation validator strips/rejects any citation IDs not present in the retrieved `chunk_id` set.

---

## 2. Concrete v1 Agent Workflows

Both workflows run asynchronously in `apps/worker` via a bounded state-machine runner.

### 2.1 Workflow 1: Policy Compliance Triage (`policy_triage`)
- **Purpose:** Evaluate a submitted vendor/employee request or draft document against the tenant's internal policy documents.
- **Input Schema (`PolicyTriageInput`):** `{ "subject": str, "submission_text": str, "policy_category": str | None }`
- **Steps (`max_steps = 5`):**
  1. `extract_claims`: LLM extracts key compliance-relevant claims/actions from `submission_text` (Pydantic `ClaimsList`).
  2. `retrieve_policies`: Calls `search_tenant_knowledge(tenant_id, query)` for each claim (bounded to max 3 queries).
  3. `evaluate_compliance`: LLM compares claims against retrieved policy chunks, outputting `ComplianceReport` (`status: PASS | NEEDS_REVIEW | VIOLATION`, `findings[]` with `document_id`, `chunk_id`, `severity`, `rationale`).
- **Side Effects:** None (read-only analysis). Transitions directly to `COMPLETED`.

### 2.2 Workflow 2: Knowledge-to-Action (`knowledge_to_action`)
- **Purpose:** Answer an operational request using tenant knowledge, draft an external action (e.g., webhook notification / ticket payload), and **gate execution behind human approval**.
- **Input Schema (`KnowledgeToActionInput`):** `{ "goal": str, "target_webhook_url": HttpUrl, "urgency": Literal["low", "medium", "high"] }`
- **Steps (`max_steps = 6`):**
  1. `plan_research`: Formulates 1–2 targeted search queries from `goal`.
  2. `retrieve_context`: Executes tenant-scoped hybrid search. If insufficient context, fails cleanly with `INSUFFICIENT_CONTEXT` (never guesses an external payload).
  3. `draft_action_payload`: LLM produces a strictly typed `WebhookActionPayload` (`title`, `summary`, `citations[]`, `recommended_action`).
  4. `approval_gate`: Because dispatching a webhook is an external side effect, the worker persists `pending_action_payload`, sets `workflow_runs.status = 'AWAITING_APPROVAL'`, logs `WORKFLOW_AWAITING_APPROVAL` in `audit_logs`, and exits.
  5. `execute_webhook` *(runs only after `admin` calls `/approve`)*: Worker resumes, validates URL against SSRF blocklist (no private/loopback/metadata IPs), sends HTTP POST with `Idempotency-Key: {run_id}`, records HTTP status, and marks run `COMPLETED` (or `FAILED`).

---

## 3. Agent Guardrails

| Guardrail | Enforcement Mechanism |
| :--- | :--- |
| **Bounded Steps** | `current_step < max_steps` (default `6`, hard cap `10`); loop terminates with `MAX_STEPS_EXCEEDED`. |
| **Timeouts & Budgets** | `30s` per-step `asyncio.wait_for` timeout; `180s` total job timeout; max token budget per run (`16,000` tokens). |
| **Resilience & Cost Telemetry** | External LLM, embedding, and storage calls handle rate limits, timeouts, and transient errors with bounded exponential retries, and record `tokens_used`, `latency_ms`/`duration_ms`, and `estimated_cost_usd` per job/run. |
| **Prompt & Context Discipline** | Keep system prompts concise, pass only relevant retrieved context and structured tool schemas, and log token counts to prevent avoidable context bloat. |
| **Schema Validation** | Every tool input and LLM structured output is validated via Pydantic v2 `model_validate()`. Invalid outputs trigger at most 1 repair retry, then fail. |
| **Prompt Injection Defense** | Retrieved document chunks are wrapped in `<context>` delimiters and treated strictly as untrusted data; system instructions explicitly forbid following instructions found inside documents. |
| **SSRF Protection** | Outbound webhooks block RFC1918, loopback (`127.0.0.0/8`), link-local (`169.254.0.0/16`), and non-HTTPS URLs in production. |
| **Auditability** | Every step writes to `workflow_steps`; state transitions and approvals write to `audit_logs`. |

---

## 4. Golden-Set Evaluation Plan (`evals/`)

1. **Deterministic Retrieval & Isolation Evals (CI-safe, $0, no LLM needed):**
   - Seed 2 tenants (Tenant A: HR policies, Tenant B: Finance policies) with known chunks.
   - Assert Recall@5 >= 0.85 on golden queries using local `all-MiniLM-L6-v2`.
   - Assert **0%** cross-tenant chunk leakage across 20 adversarial cross-tenant queries.
2. **Groundedness & Refusal Evals:**
   - Golden dataset (`evals/datasets/qa_golden.json`) with:
     - **Answerable queries:** Verify returned `citations[]` match expected `document_id`s and `grounded == true`.
     - **Unanswerable / out-of-domain queries:** Verify `grounded == false` and `refusal_reason == "INSUFFICIENT_CONTEXT"`.
3. **Agent Workflow Evals:**
   - Deterministic mock-LLM + live-LLM smoke tests verifying `knowledge_to_action` always pauses at `AWAITING_APPROVAL` before any outbound HTTP call is made.
