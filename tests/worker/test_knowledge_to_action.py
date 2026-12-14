"""Worker tests for knowledge_to_action workflow, AWAITING_APPROVAL gate, and webhook resume."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingResult
from apps.api.adapters.llm import LLMResult
from apps.api.models.document import Document
from apps.api.models.document_chunk import DocumentChunk
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.worker.workflows.knowledge_to_action import (
    resume_knowledge_to_action,
    run_knowledge_to_action,
)


class _FakeEmbeddingProvider:
    async def embed_texts(self, texts: list[str]) -> EmbeddingResult:
        vec = [0.0] * 384
        vec[0] = 1.0
        return EmbeddingResult(
            vectors=[vec for _ in texts],
            dimension=384,
            model="mock-embed",
            provider="mock",
            tokens_used=len(texts) * 5,
            latency_ms=3,
            estimated_cost_usd=0.0,
        )


class _ScriptedLLMProvider:
    def __init__(self, doc_id: uuid.UUID, chunk_id: uuid.UUID) -> None:
        self._doc_id = doc_id
        self._chunk_id = chunk_id

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel],
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        _ = (prompt, system_prompt, temperature, max_output_tokens)
        if response_schema.__name__ == "ResearchPlan":
            payload: dict[str, Any] = {"queries": ["incident escalation policy"]}
        else:
            payload = {
                "summary": "Notify on-call channel about incident escalation.",
                "action_type": "webhook_notification",
                "payload": {"severity": "high", "message": "Escalate incident"},
                "citations": [
                    {
                        "document_id": str(self._doc_id),
                        "chunk_id": str(self._chunk_id),
                    }
                ],
            }
        return LLMResult(
            text="",
            parsed_json=payload,
            tokens_used=42,
            latency_ms=10,
            estimated_cost_usd=Decimal("0.0001"),
            model="mock-model",
            provider="mock",
        )


@pytest.mark.asyncio
async def test_knowledge_to_action_pauses_at_approval_and_resumes_with_idempotency_key(
    db_session: AsyncSession,
) -> None:
    tenant_a = Tenant(name="Tenant A", slug=f"tenant-a-{uuid.uuid4().hex[:6]}")
    tenant_b = Tenant(name="Tenant B", slug=f"tenant-b-{uuid.uuid4().hex[:6]}")
    user_a = User(
        email=f"a-{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        full_name="User A",
    )
    db_session.add_all([tenant_a, tenant_b, user_a])
    await db_session.flush()

    doc_a = Document(
        tenant_id=tenant_a.id,
        uploaded_by=user_a.id,
        title="Incident Policy",
        filename="incident.md",
        content_type="text/markdown",
        size_bytes=100,
        file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        storage_key=f"tenants/{tenant_a.id}/documents/doc/incident.md",
        status="COMPLETED",
    )
    doc_b = Document(
        tenant_id=tenant_b.id,
        uploaded_by=user_a.id,
        title="Tenant B Secret",
        filename="secret.md",
        content_type="text/markdown",
        size_bytes=100,
        file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        storage_key=f"tenants/{tenant_b.id}/documents/doc/secret.md",
        status="COMPLETED",
    )
    db_session.add_all([doc_a, doc_b])
    await db_session.flush()

    vec = [0.0] * 384
    vec[0] = 1.0
    chunk_a = DocumentChunk(
        tenant_id=tenant_a.id,
        document_id=doc_a.id,
        chunk_index=0,
        content="Incident escalation policy requires notifying on-call within 15 minutes.",
        token_count=12,
        embedding=vec,
        chunk_metadata={},
    )
    chunk_b = DocumentChunk(
        tenant_id=tenant_b.id,
        document_id=doc_b.id,
        chunk_index=0,
        content="Tenant B confidential incident escalation secret.",
        token_count=8,
        embedding=vec,
        chunk_metadata={},
    )
    db_session.add_all([chunk_a, chunk_b])
    await db_session.flush()

    repo = WorkflowRepository(db_session)
    run = await repo.create_run(
        tenant_id=tenant_a.id,
        triggered_by=user_a.id,
        workflow_type="knowledge_to_action",
        idempotency_key=f"kta-{uuid.uuid4().hex[:8]}",
        input_payload={
            "goal": "Escalate incident to on-call webhook",
            "target_webhook_url": "https://hooks.example.com/incident",
            "urgency": "high",
        },
        max_steps=6,
    )

    result = await run_knowledge_to_action(
        session=db_session,
        tenant_id=tenant_a.id,
        run_id=run.id,
        user_id=user_a.id,
        input_payload=run.input_payload,
        llm_provider=_ScriptedLLMProvider(doc_a.id, chunk_a.id),  # type: ignore[arg-type]
        embedding_provider=_FakeEmbeddingProvider(),  # type: ignore[arg-type]
        dns_resolver=lambda _h, _p: ["93.184.216.34"],
        require_https=True,
    )

    assert result["status"] == "AWAITING_APPROVAL"
    refreshed = await repo.get_run(tenant_id=tenant_a.id, run_id=run.id)
    assert refreshed is not None
    assert refreshed.status == "AWAITING_APPROVAL"
    assert refreshed.pending_action_payload is not None
    assert refreshed.pending_action_payload["webhook_url"] == "https://hooks.example.com/incident"
    assert len(refreshed.pending_action_payload["citations"]) == 1

    # Now simulate admin approval -> resume_knowledge_to_action
    captured_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as mock_client:
        resumed = await resume_knowledge_to_action(
            session=db_session,
            tenant_id=tenant_a.id,
            run_id=run.id,
            user_id=user_a.id,
            dns_resolver=lambda _h, _p: ["93.184.216.34"],
            require_https=True,
            http_client=mock_client,
        )

    assert resumed["http_status"] == 200
    assert captured_headers.get("idempotency-key") == str(run.id)

    completed = await repo.get_run(tenant_id=tenant_a.id, run_id=run.id)
    assert completed is not None
    assert completed.status == "COMPLETED"
    steps = await repo.list_steps(tenant_id=tenant_a.id, run_id=run.id)
    assert [s.step_name for s in steps] == [
        "plan_research",
        "retrieve_context",
        "draft_action_payload",
        "approval_gate",
        "execute_webhook",
    ]
