"""Isolated PostgreSQL tests for tenant-scoped hybrid search (pgvector + tsvector + RRF)."""

from __future__ import annotations

import math
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models.document import Document
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.chunk_repo import ChunkInsertData, ChunkRepository


def _unit_vec(dim: int, weights: dict[int, float]) -> list[float]:
    """Build a 384-d unit-normalized vector with specified basis weights."""
    vec = [0.0] * dim
    for idx, val in weights.items():
        vec[idx] = val
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [v / norm for v in vec]


async def _seed_tenant_doc(
    session: AsyncSession,
    *,
    slug: str,
    email: str,
    title: str,
    chunks: list[ChunkInsertData],
) -> tuple[Tenant, Document]:
    tenant = Tenant(name=f"Tenant {slug}", slug=slug)
    user = User(
        email=email,
        password_hash="argon2id$test-hash",
        full_name=f"User {slug}",
        is_active=True,
    )
    session.add_all([tenant, user])
    await session.flush()

    doc = Document(
        tenant_id=tenant.id,
        uploaded_by=user.id,
        title=title,
        filename=f"{slug}.pdf",
        content_type="application/pdf",
        size_bytes=1024,
        file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        storage_key=f"tenants/{tenant.id}/documents/{uuid.uuid4()}/{slug}.pdf",
        status="COMPLETED",
        chunk_count=len(chunks),
    )
    session.add(doc)
    await session.flush()

    repo = ChunkRepository(session)
    await repo.replace_chunks_for_document(tenant.id, doc.id, chunks)
    return tenant, doc


@pytest.mark.asyncio
async def test_hybrid_search_recalls_keyword_and_semantic_with_rrf_ranking(
    db_session: AsyncSession,
) -> None:
    """Verify RRF fuses vector + keyword ranks deterministically within a tenant."""
    dim = 384
    query_vec = _unit_vec(dim, {0: 1.0})

    # Chunk 0: Both strong semantic match AND exact keyword match -> highest RRF
    # Chunk 1: Strong semantic match only (no keyword match)
    # Chunk 2: Exact keyword match only (orthogonal vector -> low semantic score)
    chunks_a = [
        ChunkInsertData(
            chunk_index=0,
            content=(
                "Data retention policy POL-90-DAY requires deleting customer logs after 90 days."
            ),
            token_count=14,
            metadata={"page": 1, "section": "Retention"},
            embedding=_unit_vec(dim, {0: 0.95, 1: 0.05}),
        ),
        ChunkInsertData(
            chunk_index=1,
            content="System telemetry and operational metrics are archived in cold storage.",
            token_count=11,
            metadata={"page": 2, "section": "Telemetry"},
            embedding=_unit_vec(dim, {0: 0.90, 1: 0.10}),
        ),
        ChunkInsertData(
            chunk_index=2,
            content="Legacy POL-90-DAY compliance addendum for regional offices.",
            token_count=9,
            metadata={"page": 5, "section": "Addendum"},
            embedding=_unit_vec(dim, {2: 1.0}),
        ),
    ]

    tenant_a, doc_a = await _seed_tenant_doc(
        db_session,
        slug="alpha-corp",
        email="alpha@example.com",
        title="Security Policy v2",
        chunks=chunks_a,
    )

    repo = ChunkRepository(db_session)
    results = await repo.hybrid_search(
        tenant_id=tenant_a.id,
        query_text="POL-90-DAY customer logs",
        query_embedding=query_vec,
        top_k=3,
    )

    assert len(results) == 3
    # Chunk 0 appears in both vector (rank 1) and keyword (rank 1) -> RRF = 2/61
    top = results[0]
    assert top.document_id == doc_a.id
    assert top.document_title == "Security Policy v2"
    assert top.chunk_index == 0
    assert top.metadata == {"page": 1, "section": "Retention"}
    assert top.vector_rank == 1
    assert top.keyword_rank == 1
    assert top.semantic_score is not None and top.semantic_score > 0.9
    assert top.keyword_score is not None and top.keyword_score > 0.0
    assert math.isclose(top.rrf_score, (1.0 / 61.0) + (1.0 / 61.0), rel_tol=1e-9)

    # Chunk 2 (keyword-only match) must still be recalled alongside Chunk 1
    recalled_indices = {item.chunk_index for item in results}
    assert recalled_indices == {0, 1, 2}


@pytest.mark.asyncio
async def test_hybrid_search_strict_tenant_isolation_zero_leakage(
    db_session: AsyncSession,
) -> None:
    """Ensure Tenant A never sees Tenant B chunks even with identical vectors/keywords."""
    dim = 384
    query_vec = _unit_vec(dim, {0: 1.0})

    tenant_a, doc_a = await _seed_tenant_doc(
        db_session,
        slug="tenant-a",
        email="a@example.com",
        title="Tenant A HR Handbook",
        chunks=[
            ChunkInsertData(
                chunk_index=0,
                content="Tenant A annual PTO policy grants 20 days of paid leave.",
                token_count=12,
                metadata={"tenant": "A"},
                embedding=_unit_vec(dim, {0: 0.7, 1: 0.3}),
            )
        ],
    )

    # Tenant B has a *stronger* vector match and exact keyword match for Tenant A's query
    tenant_b, doc_b = await _seed_tenant_doc(
        db_session,
        slug="tenant-b",
        email="b@example.com",
        title="Tenant B Secret Finance",
        chunks=[
            ChunkInsertData(
                chunk_index=0,
                content="Tenant B confidential PTO policy and executive bonus schedule.",
                token_count=11,
                metadata={"tenant": "B"},
                embedding=_unit_vec(dim, {0: 1.0}),
            )
        ],
    )

    repo = ChunkRepository(db_session)

    results_a = await repo.hybrid_search(
        tenant_id=tenant_a.id,
        query_text="confidential PTO policy bonus",
        query_embedding=query_vec,
        top_k=5,
    )
    assert len(results_a) == 1
    assert results_a[0].document_id == doc_a.id
    assert results_a[0].metadata == {"tenant": "A"}
    assert all(r.document_id != doc_b.id for r in results_a)

    results_b = await repo.hybrid_search(
        tenant_id=tenant_b.id,
        query_text="annual PTO paid leave",
        query_embedding=query_vec,
        top_k=5,
    )
    assert len(results_b) == 1
    assert results_b[0].document_id == doc_b.id
    assert results_b[0].metadata == {"tenant": "B"}
    assert all(r.document_id != doc_a.id for r in results_b)
