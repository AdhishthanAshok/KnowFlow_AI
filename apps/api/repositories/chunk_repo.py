"""Tenant-scoped SQLAlchemy repository for document chunks and vector storage."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models.document import Document
from apps.api.models.document_chunk import DocumentChunk


class ChunkInsertData(BaseModel):
    """Typed payload for inserting a single document chunk with its embedding."""

    model_config = ConfigDict(frozen=True)

    chunk_index: int = Field(ge=0)
    content: str
    token_count: int = Field(ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    embedding: list[float]


class HybridSearchChunkResult(BaseModel):
    """Ranked chunk returned by tenant-scoped hybrid search with RRF scores."""

    model_config = ConfigDict(frozen=True)

    chunk_id: UUID
    document_id: UUID
    document_title: str
    chunk_index: int = Field(ge=0)
    content: str
    metadata: dict[str, Any]
    semantic_score: float | None = None
    keyword_score: float | None = None
    rrf_score: float = Field(ge=0.0)
    vector_rank: int | None = Field(default=None, ge=1)
    keyword_rank: int | None = Field(default=None, ge=1)


class ChunkRepository:
    """Data-access layer for tenant-scoped document_chunks operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_chunks_for_document(
        self,
        tenant_id: UUID,
        document_id: UUID,
        chunks: Sequence[ChunkInsertData],
    ) -> list[DocumentChunk]:
        """Atomically replace all chunks for a (tenant_id, document_id) pair."""
        delete_stmt = delete(DocumentChunk).where(
            DocumentChunk.tenant_id == tenant_id,
            DocumentChunk.document_id == document_id,
        )
        await self._session.execute(delete_stmt)

        models = [
            DocumentChunk(
                tenant_id=tenant_id,
                document_id=document_id,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                token_count=chunk.token_count,
                chunk_metadata=chunk.metadata,
                embedding=chunk.embedding,
            )
            for chunk in chunks
        ]
        if models:
            self._session.add_all(models)
        await self._session.flush()
        return models

    async def list_chunks_for_document(
        self,
        tenant_id: UUID,
        document_id: UUID,
    ) -> list[DocumentChunk]:
        """List all chunks for a document strictly scoped by tenant_id, ordered by chunk_index."""
        stmt = (
            select(DocumentChunk)
            .where(
                DocumentChunk.tenant_id == tenant_id,
                DocumentChunk.document_id == document_id,
            )
            .order_by(DocumentChunk.chunk_index.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows)

    async def count_chunks_for_document(
        self,
        tenant_id: UUID,
        document_id: UUID,
    ) -> int:
        """Count chunks belonging to a tenant-scoped document."""
        stmt = (
            select(func.count())
            .select_from(DocumentChunk)
            .where(
                DocumentChunk.tenant_id == tenant_id,
                DocumentChunk.document_id == document_id,
            )
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def delete_chunks_for_document(
        self,
        tenant_id: UUID,
        document_id: UUID,
    ) -> int:
        """Delete all chunks for a tenant-scoped document and return deleted row count."""
        stmt = delete(DocumentChunk).where(
            DocumentChunk.tenant_id == tenant_id,
            DocumentChunk.document_id == document_id,
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def hybrid_search(
        self,
        tenant_id: UUID,
        query_text: str,
        query_embedding: Sequence[float],
        top_k: int = 5,
        *,
        candidate_limit: int = 20,
        rrf_k: int = 60,
        document_ids: Sequence[UUID] | None = None,
    ) -> list[HybridSearchChunkResult]:
        """Execute tenant-scoped pgvector + tsvector subqueries fused via RRF (k=60)."""
        if top_k <= 0:
            raise ValueError("top_k must be a positive integer.")
        if candidate_limit <= 0:
            raise ValueError("candidate_limit must be a positive integer.")
        if rrf_k <= 0:
            raise ValueError("rrf_k must be a positive integer.")
        if len(query_embedding) == 0:
            raise ValueError("query_embedding cannot be empty.")
        if document_ids is not None and len(document_ids) == 0:
            return []

        effective_limit = max(candidate_limit, top_k)
        embedding_values = [float(val) for val in query_embedding]
        doc_filter = list(document_ids) if document_ids is not None else None

        vector_rows = await self._vector_candidates(
            tenant_id=tenant_id,
            query_embedding=embedding_values,
            limit=effective_limit,
            document_ids=doc_filter,
        )
        keyword_rows = (
            await self._keyword_candidates(
                tenant_id=tenant_id,
                query_text=query_text,
                limit=effective_limit,
                document_ids=doc_filter,
            )
            if query_text.strip()
            else []
        )

        fused = self._fuse_rrf(
            vector_rows=vector_rows,
            keyword_rows=keyword_rows,
            rrf_k=rrf_k,
        )
        return fused[:top_k]

    async def _vector_candidates(
        self,
        *,
        tenant_id: UUID,
        query_embedding: list[float],
        limit: int,
        document_ids: list[UUID] | None = None,
    ) -> list[dict[str, Any]]:
        """Run pre-filtered pgvector cosine similarity subquery scoped by tenant_id."""
        distance_expr = DocumentChunk.embedding.cosine_distance(query_embedding)
        similarity_expr = (1.0 - distance_expr).label("semantic_score")
        stmt = (
            select(
                DocumentChunk.id.label("chunk_id"),
                DocumentChunk.document_id,
                Document.title.label("document_title"),
                DocumentChunk.chunk_index,
                DocumentChunk.content,
                DocumentChunk.chunk_metadata,
                similarity_expr,
            )
            .join(
                Document,
                (Document.id == DocumentChunk.document_id)
                & (Document.tenant_id == tenant_id),
            )
            .where(DocumentChunk.tenant_id == tenant_id)
        )
        if document_ids is not None:
            stmt = stmt.where(DocumentChunk.document_id.in_(document_ids))
        stmt = stmt.order_by(distance_expr.asc(), DocumentChunk.id.asc()).limit(limit)
        rows = (await self._session.execute(stmt)).mappings().all()
        return [dict(row) for row in rows]

    async def _keyword_candidates(
        self,
        *,
        tenant_id: UUID,
        query_text: str,
        limit: int,
        document_ids: list[UUID] | None = None,
    ) -> list[dict[str, Any]]:
        """Run pre-filtered tsvector GIN full-text subquery scoped by tenant_id."""
        ts_query = func.plainto_tsquery("english", query_text)
        keyword_rank_expr = func.ts_rank_cd(DocumentChunk.tsv, ts_query).label("keyword_score")
        stmt = (
            select(
                DocumentChunk.id.label("chunk_id"),
                DocumentChunk.document_id,
                Document.title.label("document_title"),
                DocumentChunk.chunk_index,
                DocumentChunk.content,
                DocumentChunk.chunk_metadata,
                keyword_rank_expr,
            )
            .join(
                Document,
                (Document.id == DocumentChunk.document_id)
                & (Document.tenant_id == tenant_id),
            )
            .where(
                DocumentChunk.tenant_id == tenant_id,
                DocumentChunk.tsv.op("@@")(ts_query),
            )
        )
        if document_ids is not None:
            stmt = stmt.where(DocumentChunk.document_id.in_(document_ids))
        stmt = stmt.order_by(keyword_rank_expr.desc(), DocumentChunk.id.asc()).limit(limit)
        rows = (await self._session.execute(stmt)).mappings().all()
        return [dict(row) for row in rows]

    @staticmethod
    def _fuse_rrf(
        *,
        vector_rows: Sequence[dict[str, Any]],
        keyword_rows: Sequence[dict[str, Any]],
        rrf_k: int,
    ) -> list[HybridSearchChunkResult]:
        """Deterministically combine vector and keyword rankings via Reciprocal Rank Fusion."""
        candidates: dict[UUID, dict[str, Any]] = {}

        def _get_or_create_entry(row: dict[str, Any]) -> dict[str, Any]:
            chunk_id = UUID(str(row["chunk_id"]))
            return candidates.setdefault(
                chunk_id,
                {
                    "chunk_id": chunk_id,
                    "document_id": UUID(str(row["document_id"])),
                    "document_title": str(row["document_title"]),
                    "chunk_index": int(row["chunk_index"]),
                    "content": str(row["content"]),
                    "metadata": dict(row["chunk_metadata"] or {}),
                    "semantic_score": None,
                    "keyword_score": None,
                    "rrf_score": 0.0,
                    "vector_rank": None,
                    "keyword_rank": None,
                },
            )

        for rank, row in enumerate(vector_rows, start=1):
            entry = _get_or_create_entry(row)
            entry["semantic_score"] = float(row["semantic_score"])
            entry["vector_rank"] = rank
            entry["rrf_score"] += 1.0 / (rrf_k + rank)

        for rank, row in enumerate(keyword_rows, start=1):
            entry = _get_or_create_entry(row)
            entry["keyword_score"] = float(row["keyword_score"])
            entry["keyword_rank"] = rank
            entry["rrf_score"] += 1.0 / (rrf_k + rank)

        sorted_entries = sorted(
            candidates.values(),
            key=lambda item: (
                -float(item["rrf_score"]),
                -float(item["semantic_score"] if item["semantic_score"] is not None else -1.0),
                -float(item["keyword_score"] if item["keyword_score"] is not None else -1.0),
                str(item["chunk_id"]),
            ),
        )
        return [HybridSearchChunkResult(**entry) for entry in sorted_entries]
