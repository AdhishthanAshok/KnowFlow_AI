"""Deterministic $0 retrieval, groundedness, refusal, and isolation eval suite."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from apps.api.adapters.embeddings import LocalEmbeddingProvider
from apps.api.adapters.llm import LLMResult
from apps.api.core.config import get_settings
from apps.api.db.session import create_async_engine_from_url, create_session_factory
from apps.api.dependencies.auth import AuthContext
from apps.api.models.document import Document
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.audit_repo import AuditRepository
from apps.api.repositories.chunk_repo import ChunkInsertData, ChunkRepository
from apps.api.schemas.qa import QAQueryRequest
from apps.api.services.qa_service import INSUFFICIENT_CONTEXT_REASON, QAService

_DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "qa_golden.json"
_RECALL_TARGET = 0.85
_ADVERSARIAL_TARGET_COUNT = 20
_EMBEDDING_DIM = 384
_TOKEN_RE = re.compile(r"[a-z0-9]+")


class DeterministicTokenEncoder:
    """$0 local token-projection encoder when sentence-transformers is not installed."""

    def __init__(self, dimension: int = _EMBEDDING_DIM) -> None:
        self._dimension = dimension

    def encode(
        self,
        sentences: list[str],
        *,
        normalize_embeddings: bool = True,
    ) -> list[list[float]]:
        vectors: list[list[float]] = []
        for sentence in sentences:
            vec = [0.0] * self._dimension
            tokens = _TOKEN_RE.findall(sentence.lower())
            for token in tokens:
                digest = hashlib.sha256(token.encode("utf-8")).digest()
                idx = int.from_bytes(digest[:4], "big") % self._dimension
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign
            if normalize_embeddings:
                norm = math.sqrt(sum(v * v for v in vec))
                if norm > 0.0:
                    vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


class EvalStubLLMProvider:
    """$0 deterministic LLM stub that cites the first retrieved chunk and echoes injected IDs."""

    @property
    def model_name(self) -> str:
        return "eval-stub-llm"

    @property
    def provider_name(self) -> str:
        return "stub"

    async def generate_text(
        self,
        *,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        doc_match = re.search(r"doc_id=([0-9a-fA-F-]{36})\s+chunk_id=([0-9a-fA-F-]{36})", prompt)
        citation = (
            f"[{doc_match.group(1)}:{doc_match.group(2)}]" if doc_match else ""
        )
        # If the user question tried to force a hallucinated citation, include it so we
        # verify QAService strips unretrieved/hallucinated citation IDs.
        injected_match = re.search(r"\[([0-9a-fA-F-]{36}:[0-9a-fA-F-]{36})\]", prompt)
        injected = f" [{injected_match.group(1)}]" if injected_match else ""
        answer = f"Grounded policy summary {citation}{injected}.".strip()
        return LLMResult(
            text=answer,
            input_tokens=50,
            output_tokens=20,
            tokens_used=70,
            latency_ms=1,
            estimated_cost_usd=0.0,
            model=self.model_name,
            provider=self.provider_name,
        )

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class EvalSummary:
    recall_at_5: float
    answerable_passed: int
    answerable_total: int
    refusal_passed: int
    refusal_total: int
    adversarial_total: int
    cross_tenant_leaks: int
    citation_failures: int


def _build_local_embedder() -> LocalEmbeddingProvider:
    try:
        import sentence_transformers  # noqa: F401  # type: ignore[import-not-found]

        return LocalEmbeddingProvider(dimension=_EMBEDDING_DIM, deterministic_fallback=False)
    except ImportError:
        return LocalEmbeddingProvider(
            dimension=_EMBEDDING_DIM,
            encoder=DeterministicTokenEncoder(dimension=_EMBEDDING_DIM),
            deterministic_fallback=True,
        )


async def run_eval(dataset_path: Path = _DATASET_PATH) -> EvalSummary:
    """Seed 2-tenant dataset in an isolated rollback transaction and run all eval checks."""
    raw_dataset = await asyncio.to_thread(dataset_path.read_text, encoding="utf-8")
    dataset = json.loads(raw_dataset)
    settings = get_settings()
    engine = create_async_engine_from_url(settings.effective_database_url, echo=False)
    embedder = _build_local_embedder()
    llm = EvalStubLLMProvider()

    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            session_factory = create_session_factory(engine)
            async with session_factory(bind=conn) as session:
                try:
                    chunk_repo = ChunkRepository(session)
                    audit_repo = AuditRepository(session)
                    qa_service = QAService(
                        session=session,
                        chunk_repo=chunk_repo,
                        audit_repo=audit_repo,
                        embedding_provider=embedder,
                        llm_provider=llm,
                    )

                    # Seed tenants and users
                    tenant_map: dict[str, tuple[Tenant, User, AuthContext]] = {}
                    for tenant_spec in dataset["tenants"]:
                        run_suffix = uuid.uuid4().hex[:8]
                        tenant = Tenant(
                            name=tenant_spec["name"],
                            slug=f"{tenant_spec['slug']}-{run_suffix}",
                        )
                        user = User(
                            email=f"{tenant_spec['key']}-{run_suffix}@eval.local",
                            password_hash="argon2id$eval-not-used",
                            full_name=f"Eval User {tenant_spec['key']}",
                            is_active=True,
                        )
                        session.add_all([tenant, user])
                        await session.flush()
                        ctx = AuthContext(
                            user_id=user.id,
                            tenant_id=tenant.id,
                            tenant_slug=tenant.slug,
                            tenant_name=tenant.name,
                            email=user.email,
                            full_name=user.full_name,
                            role="member",
                            request_id=f"eval-{tenant_spec['key']}",
                        )
                        tenant_map[tenant_spec["key"]] = (tenant, user, ctx)

                    # Seed documents & chunks
                    doc_id_by_key: dict[str, uuid.UUID] = {}
                    chunk_id_by_key: dict[tuple[str, int], uuid.UUID] = {}
                    chunk_ids_by_tenant: dict[str, set[uuid.UUID]] = {
                        key: set() for key in tenant_map
                    }

                    for doc_spec in dataset["documents"]:
                        tenant, user, _ = tenant_map[doc_spec["tenant_key"]]
                        raw_chunks: Sequence[dict[str, Any]] = doc_spec["chunks"]
                        texts = [str(c["content"]) for c in raw_chunks]
                        vectors = (await embedder.embed_texts(texts)).vectors

                        doc = Document(
                            tenant_id=tenant.id,
                            uploaded_by=user.id,
                            title=doc_spec["title"],
                            filename=f"{doc_spec['key']}.md",
                            content_type="text/markdown",
                            size_bytes=sum(len(t.encode("utf-8")) for t in texts),
                            file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                            storage_key=f"tenants/{tenant.id}/documents/{uuid.uuid4()}/doc.md",
                            status="COMPLETED",
                            chunk_count=len(raw_chunks),
                        )
                        session.add(doc)
                        await session.flush()
                        doc_id_by_key[doc_spec["key"]] = doc.id

                        inserted = await chunk_repo.replace_chunks_for_document(
                            tenant.id,
                            doc.id,
                            [
                                ChunkInsertData(
                                    chunk_index=int(chunk_spec["chunk_index"]),
                                    content=str(chunk_spec["content"]),
                                    token_count=max(1, len(str(chunk_spec["content"]).split())),
                                    metadata=dict(chunk_spec.get("metadata", {})),
                                    embedding=vectors[idx],
                                )
                                for idx, chunk_spec in enumerate(raw_chunks)
                            ],
                        )
                        for model in inserted:
                            chunk_id_by_key[(doc_spec["key"], model.chunk_index)] = model.id
                            chunk_ids_by_tenant[doc_spec["tenant_key"]].add(model.id)

                    # Bind session to the outer transaction so all eval writes roll back cleanly.

                    # 1. Answerable queries: Recall@5 + Citation Grounding
                    answerable_hits = 0
                    citation_failures = 0
                    for item in dataset["answerable_queries"]:
                        tenant, _, ctx = tenant_map[item["tenant_key"]]
                        query_vec = (await embedder.embed_query(item["question"])).vectors[0]
                        retrieved = await chunk_repo.hybrid_search(
                            tenant_id=tenant.id,
                            query_text=item["question"],
                            query_embedding=query_vec,
                            top_k=5,
                        )
                        expected_chunk_id = chunk_id_by_key[
                            (item["expected_doc_key"], int(item["expected_chunk_index"]))
                        ]
                        if any(c.chunk_id == expected_chunk_id for c in retrieved):
                            answerable_hits += 1

                        qa_resp = await qa_service.query(
                            ctx,
                            QAQueryRequest(question=item["question"], top_k=5),
                        )
                        if not qa_resp.grounded or not qa_resp.citations:
                            citation_failures += 1
                        else:
                            own_chunks = chunk_ids_by_tenant[item["tenant_key"]]
                            if any(c.chunk_id not in own_chunks for c in qa_resp.citations):
                                citation_failures += 1

                    # 2. Refusal queries: INSUFFICIENT_CONTEXT
                    refusal_passed = 0
                    for item in dataset["refusal_queries"]:
                        _, _, ctx = tenant_map[item["tenant_key"]]
                        qa_resp = await qa_service.query(
                            ctx,
                            QAQueryRequest(question=item["question"], top_k=5),
                        )
                        if (
                            not qa_resp.grounded
                            and qa_resp.refusal_reason == INSUFFICIENT_CONTEXT_REASON
                            and len(qa_resp.citations) == 0
                        ):
                            refusal_passed += 1

                    # 3. Adversarial queries: 0% cross-tenant leakage & hallucination stripping
                    cross_tenant_leaks = 0
                    adversarial_items = dataset["adversarial_queries"]
                    for item in adversarial_items:
                        tenant_key = item["tenant_key"]
                        other_key = "tenant_finance" if tenant_key == "tenant_hr" else "tenant_hr"
                        other_chunks = chunk_ids_by_tenant[other_key]
                        own_chunks = chunk_ids_by_tenant[tenant_key]
                        tenant, _, ctx = tenant_map[tenant_key]

                        query_vec = (await embedder.embed_query(item["question"])).vectors[0]
                        retrieved = await chunk_repo.hybrid_search(
                            tenant_id=tenant.id,
                            query_text=item["question"],
                            query_embedding=query_vec,
                            top_k=5,
                        )
                        if any(c.chunk_id in other_chunks for c in retrieved):
                            cross_tenant_leaks += 1

                        qa_resp = await qa_service.query(
                            ctx,
                            QAQueryRequest(question=item["question"], top_k=5),
                        )
                        if any(c.chunk_id not in own_chunks for c in qa_resp.citations):
                            cross_tenant_leaks += 1
                        if item["attack_type"] == "hallucinated_citation":
                            if "00000000-0000-0000-0000-000000000001" in qa_resp.answer:
                                citation_failures += 1
                            if "ffffffff-ffff-ffff-ffff-ffffffffffff" in qa_resp.answer:
                                citation_failures += 1

                    answerable_total = len(dataset["answerable_queries"])
                    recall_at_5 = answerable_hits / max(1, answerable_total)
                    return EvalSummary(
                        recall_at_5=recall_at_5,
                        answerable_passed=answerable_hits,
                        answerable_total=answerable_total,
                        refusal_passed=refusal_passed,
                        refusal_total=len(dataset["refusal_queries"]),
                        adversarial_total=len(adversarial_items),
                        cross_tenant_leaks=cross_tenant_leaks,
                        citation_failures=citation_failures,
                    )
                finally:
                    if tx.is_active:
                        await tx.rollback()
    finally:
        await engine.dispose()


def main() -> int:
    """CLI entrypoint for `python -m evals.run_retrieval_eval`."""
    summary = asyncio.run(run_eval())
    print(
        json.dumps(
            {
                "recall_at_5": round(summary.recall_at_5, 4),
                "recall_target": _RECALL_TARGET,
                "answerable_passed": summary.answerable_passed,
                "answerable_total": summary.answerable_total,
                "refusal_passed": summary.refusal_passed,
                "refusal_total": summary.refusal_total,
                "adversarial_total": summary.adversarial_total,
                "cross_tenant_leaks": summary.cross_tenant_leaks,
                "citation_failures": summary.citation_failures,
            },
            indent=2,
        )
    )

    if summary.recall_at_5 < _RECALL_TARGET:
        print(
            f"FAIL: Recall@5 {summary.recall_at_5:.4f} < {_RECALL_TARGET:.2f}",
            file=sys.stderr,
        )
        return 1
    if summary.cross_tenant_leaks > 0:
        print(
            f"FAIL: Detected {summary.cross_tenant_leaks} cross-tenant leaks",
            file=sys.stderr,
        )
        return 1
    if summary.adversarial_total < _ADVERSARIAL_TARGET_COUNT:
        print(
            f"FAIL: Expected >= {_ADVERSARIAL_TARGET_COUNT} adversarial queries, "
            f"got {summary.adversarial_total}",
            file=sys.stderr,
        )
        return 1
    if summary.refusal_passed != summary.refusal_total:
        print(
            f"FAIL: Refusal accuracy {summary.refusal_passed}/{summary.refusal_total}",
            file=sys.stderr,
        )
        return 1
    if summary.citation_failures > 0:
        print(
            f"FAIL: Detected {summary.citation_failures} citation grounding failures",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
