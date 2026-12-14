"""Integration tests for policy_triage workflow and cross-tenant policy isolation."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingResult
from apps.api.adapters.llm import MockLLMProvider
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.audit_repo import AuditRepository
from apps.api.repositories.chunk_repo import ChunkInsertData, ChunkRepository
from apps.api.repositories.document_repo import DocumentRepository
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.api.schemas.workflows import ComplianceReport
from apps.worker.workflows.policy_triage import run_policy_triage_workflow


class DeterministicTestEmbeddingProvider:
    """Fast $0 deterministic 384-d embedding provider for offline worker tests."""

    def __init__(self, dimension: int = 384) -> None:
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return "deterministic-test-embed"

    def _encode_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dimension
        for token in text.lower().split():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dimension
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        vectors = [self._encode_one(t) for t in texts]
        tokens = sum(max(1, len(t) // 4) for t in texts)
        return EmbeddingResult(
            vectors=vectors,
            dimension=self._dimension,
            tokens_used=tokens,
            latency_ms=1,
            estimated_cost_usd=0.0,
            model=self.model_name,
            provider="test",
        )

    async def embed_query(self, text: str) -> EmbeddingResult:
        return await self.embed_texts([text])


async def _seed_tenant_with_policy_chunk(
    db_session: AsyncSession,
    embedder: DeterministicTestEmbeddingProvider,
    *,
    slug_prefix: str,
    title: str,
    content: str,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    document_id = uuid.uuid4()

    tenant = Tenant(
        id=tenant_id,
        name=f"Tenant {slug_prefix}",
        slug=f"{slug_prefix}-{tenant_id.hex[:8]}",
    )
    user = User(
        id=user_id,
        email=f"{slug_prefix}-{user_id.hex[:8]}@example.com",
        password_hash="not-used",
        full_name="Policy Test User",
        is_active=True,
    )
    membership = Membership(tenant_id=tenant_id, user_id=user_id, role="admin")
    db_session.add_all([tenant, user])
    await db_session.flush()
    db_session.add(membership)
    await db_session.flush()

    doc_repo = DocumentRepository(db_session)
    await doc_repo.create_document(
        document_id=document_id,
        tenant_id=tenant_id,
        uploaded_by=user_id,
        title=title,
        filename=f"{slug_prefix}.md",
        content_type="text/markdown",
        size_bytes=len(content.encode("utf-8")),
        file_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        storage_key=f"tenants/{tenant_id}/documents/{document_id}/{slug_prefix}.md",
        status="COMPLETED",
    )

    emb = await embedder.embed_texts([content])
    chunk_repo = ChunkRepository(db_session)
    chunks = await chunk_repo.replace_chunks_for_document(
        tenant_id,
        document_id,
        [
            ChunkInsertData(
                chunk_index=0,
                content=content,
                token_count=max(1, len(content.split())),
                metadata={"section": "Policy"},
                embedding=emb.vectors[0],
            )
        ],
    )
    await db_session.flush()
    return tenant_id, user_id, document_id, chunks[0].id


async def test_policy_triage_end_to_end_completed_with_telemetry(
    db_session: AsyncSession,
) -> None:
    embedder = DeterministicTestEmbeddingProvider()
    tenant_id, user_id, doc_id, chunk_id = await _seed_tenant_with_policy_chunk(
        db_session,
        embedder,
        slug_prefix="acme",
        title="Data Retention Policy",
        content=(
            "All customer audit logs must be retained for at least 90 days in encrypted storage. "
            "Deleting customer audit logs before 90 days is strictly prohibited."
        ),
    )

    workflow_repo = WorkflowRepository(db_session)
    run = await workflow_repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"triage-{uuid.uuid4()}",
        input_payload={
            "subject": "Log Purging Change",
            "submission_text": "We propose deleting customer audit logs after 14 days.",
            "policy_category": "Security",
        },
        max_steps=5,
    )

    mock_llm = MockLLMProvider(
        responses=[
            json.dumps({"claims": ["Delete customer audit logs after 14 days"]}),
            json.dumps(
                {
                    "status": "VIOLATION",
                    "summary": "Proposed 14-day retention violates the 90-day policy.",
                    "findings": [
                        {
                            "document_id": str(doc_id),
                            "chunk_id": str(chunk_id),
                            "severity": "high",
                            "rationale": "Customer audit logs must be retained for 90 days.",
                            "claim": "Delete customer audit logs after 14 days",
                        }
                    ],
                }
            ),
        ]
    )

    report = await run_policy_triage_workflow(
        db_session,
        tenant_id=tenant_id,
        run_id=run.id,
        actor_user_id=user_id,
        llm_provider=mock_llm,
        embedding_provider=embedder,
    )

    assert isinstance(report, ComplianceReport)
    assert report.status == "VIOLATION"
    assert len(report.findings) == 1
    assert report.findings[0].document_id == doc_id
    assert report.findings[0].chunk_id == chunk_id
    assert report.findings[0].severity == "high"

    persisted_run = await workflow_repo.get_run(tenant_id, run.id)
    assert persisted_run is not None
    assert persisted_run.status == "COMPLETED"
    assert persisted_run.current_step == 3
    assert persisted_run.total_tokens > 0
    assert persisted_run.output_payload is not None
    assert persisted_run.output_payload["status"] == "VIOLATION"

    steps = await workflow_repo.list_steps(tenant_id, run.id)
    assert [s.step_name for s in steps] == [
        "extract_claims",
        "retrieve_policies",
        "evaluate_compliance",
    ]
    assert all(s.status == "COMPLETED" for s in steps)
    assert all(s.tokens_used > 0 for s in steps)

    audit_logs = await AuditRepository(db_session).list_logs(
        tenant_id,
        action="WORKFLOW_COMPLETED",
        resource_type="workflow_run",
    )
    assert len(audit_logs) == 1
    assert audit_logs[0].resource_id == run.id


async def test_policy_triage_cross_tenant_isolation_and_citation_grounding(
    db_session: AsyncSession,
) -> None:
    embedder = DeterministicTestEmbeddingProvider()
    _, _, doc_a, chunk_a = await _seed_tenant_with_policy_chunk(
        db_session,
        embedder,
        slug_prefix="tenant-a-policy",
        title="Tenant A Secret Policy",
        content="Tenant A requires vendor SOC2 Type II certification before onboarding.",
    )
    tenant_b, user_b, _, _ = await _seed_tenant_with_policy_chunk(
        db_session,
        embedder,
        slug_prefix="tenant-b-policy",
        title="Tenant B Travel Policy",
        content="Tenant B reimburses economy airfare for domestic business travel.",
    )

    workflow_repo = WorkflowRepository(db_session)
    run_b = await workflow_repo.create_run(
        tenant_b,
        triggered_by=user_b,
        workflow_type="policy_triage",
        idempotency_key=f"triage-b-{uuid.uuid4()}",
        input_payload={
            "subject": "Vendor Onboarding",
            "submission_text": "Onboard vendor without SOC2 Type II certification.",
        },
        max_steps=5,
    )

    # Simulate an LLM attempting to cite Tenant A's (doc_a, chunk_a) in Tenant B's run.
    mock_llm = MockLLMProvider(
        responses=[
            json.dumps({"claims": ["Onboard vendor without SOC2 Type II certification"]}),
            json.dumps(
                {
                    "status": "VIOLATION",
                    "summary": "Attempted cross-tenant citation.",
                    "findings": [
                        {
                            "document_id": str(doc_a),
                            "chunk_id": str(chunk_a),
                            "severity": "critical",
                            "rationale": "Cross-tenant citation that must be stripped.",
                        }
                    ],
                }
            ),
        ]
    )

    report = await run_policy_triage_workflow(
        db_session,
        tenant_id=tenant_b,
        run_id=run_b.id,
        actor_user_id=user_b,
        llm_provider=mock_llm,
        embedding_provider=embedder,
    )

    # Verify Tenant A's chunk was never retrieved and ungrounded citation was stripped.
    steps = await workflow_repo.list_steps(tenant_b, run_b.id)
    retrieve_step = next(s for s in steps if s.step_name == "retrieve_policies")
    assert retrieve_step.output_data is not None
    retrieved_doc_ids = {c["document_id"] for c in retrieve_step.output_data["chunks"]}
    assert str(doc_a) not in retrieved_doc_ids

    assert report.findings == []
    assert report.status == "NEEDS_REVIEW"
