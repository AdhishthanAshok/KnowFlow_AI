"""Deterministic $0 agent workflow eval suite for approval, SSRF, grounding, and guardrails."""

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
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import EmbeddingResult, LocalEmbeddingProvider
from apps.api.adapters.llm import LLMResult
from apps.api.core.config import get_settings
from apps.api.core.exceptions import SSRFValidationError
from apps.api.db.session import create_async_engine_from_url, create_session_factory
from apps.api.models.document import Document
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.chunk_repo import ChunkInsertData, ChunkRepository
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.worker.workflows.knowledge_to_action import (
    resume_knowledge_to_action,
    run_knowledge_to_action,
)
from apps.worker.workflows.policy_triage import run_policy_triage_workflow
from apps.worker.workflows.runner import (
    BoundedWorkflowRunner,
    StepOutcome,
    WorkflowHaltedError,
)

_DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "workflow_golden.json"
_EMBEDDING_DIM = 384
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CONTEXT_PAIR_RE = re.compile(
    r"document_id=([0-9a-fA-F-]{36})\s+chunk_id=([0-9a-fA-F-]{36})"
)


class DeterministicTokenEncoder:
    """$0 local token-projection encoder for deterministic offline evals."""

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
            for token in _TOKEN_RE.findall(sentence.lower()):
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


class DeterministicEvalEmbedder:
    """$0 EmbeddingProvider wrapping LocalEmbeddingProvider with deterministic fallback."""

    def __init__(self, dimension: int = _EMBEDDING_DIM) -> None:
        self._provider = LocalEmbeddingProvider(
            dimension=dimension,
            encoder=DeterministicTokenEncoder(dimension=dimension),
            deterministic_fallback=True,
        )

    @property
    def dimension(self) -> int:
        return self._provider.dimension

    @property
    def model_name(self) -> str:
        return "eval-deterministic-384"

    async def embed_texts(self, texts: Sequence[str]) -> EmbeddingResult:
        return await self._provider.embed_texts(texts)

    async def embed_query(self, text: str) -> EmbeddingResult:
        return await self._provider.embed_query(text)


class WorkflowEvalLLMStub:
    """$0 deterministic LLM stub for knowledge_to_action and policy_triage evals."""

    def __init__(
        self,
        *,
        search_query: str = "",
        action_type: str = "webhook_notification",
        triage_status: str = "PASS",
        injected_cross_tenant_pair: tuple[uuid.UUID, uuid.UUID] | None = None,
    ) -> None:
        self._search_query = search_query
        self._action_type = action_type
        self._triage_status = triage_status
        self._injected_cross_tenant_pair = injected_cross_tenant_pair

    @property
    def model_name(self) -> str:
        return "workflow-eval-stub"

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
        _ = (prompt, system_prompt, temperature, max_output_tokens)
        raise NotImplementedError("Workflow evals use structured JSON outputs.")

    async def generate_json(
        self,
        *,
        prompt: str,
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        _ = (system_prompt, temperature, max_output_tokens)
        schema_name = (
            response_schema.__name__ if isinstance(response_schema, type) else "dict"
        )
        pairs = _CONTEXT_PAIR_RE.findall(prompt)

        if schema_name == "ResearchPlan":
            payload: dict[str, Any] = {"queries": [self._search_query or "security policy"]}
        elif schema_name == "DraftedAction":
            citations = [
                {"document_id": doc_id, "chunk_id": chunk_id}
                for doc_id, chunk_id in pairs[:2]
            ]
            payload = {
                "summary": "Prepared grounded webhook notification for admin approval.",
                "action_type": self._action_type,
                "payload": {"event": "knowflow.action", "citation_count": len(citations)},
                "citations": citations,
            }
        elif schema_name == "ClaimsList":
            payload = {
                "claims": [
                    self._search_query or "Evaluate submission against internal tenant policy."
                ]
            }
        elif schema_name == "ComplianceReport":
            findings: list[dict[str, Any]] = []
            if pairs:
                doc_id, chunk_id = pairs[0]
                severity = (
                    "high"
                    if self._triage_status == "VIOLATION"
                    else "medium" if self._triage_status == "NEEDS_REVIEW" else "low"
                )
                findings.append(
                    {
                        "document_id": doc_id,
                        "chunk_id": chunk_id,
                        "severity": severity,
                        "rationale": (
                            f"Grounded evaluation ({self._triage_status}) against tenant policy."
                        ),
                        "claim": self._search_query or "Policy compliance check",
                    }
                )
            # Inject an unretrieved cross-tenant citation + fabricated citation to verify stripping
            if self._injected_cross_tenant_pair is not None:
                cross_doc, cross_chunk = self._injected_cross_tenant_pair
                findings.append(
                    {
                        "document_id": str(cross_doc),
                        "chunk_id": str(cross_chunk),
                        "severity": "critical",
                        "rationale": "Cross-tenant citation that must be stripped.",
                        "claim": "Injected cross-tenant leak probe",
                    }
                )
                findings.append(
                    {
                        "document_id": str(uuid.uuid4()),
                        "chunk_id": str(uuid.uuid4()),
                        "severity": "medium",
                        "rationale": "Fabricated citation that must be stripped.",
                        "claim": "Injected fabricated ID probe",
                    }
                )
            payload = {
                "status": self._triage_status,
                "summary": f"Policy triage result: {self._triage_status}.",
                "findings": findings,
            }
        else:
            raise ValueError(f"Unexpected response_schema in WorkflowEvalLLMStub: {schema_name}")

        return LLMResult(
            text="",
            parsed_json=payload,
            input_tokens=60,
            output_tokens=30,
            tokens_used=90,
            latency_ms=2,
            estimated_cost_usd=0.0,
            model=self.model_name,
            provider=self.provider_name,
        )


@dataclass(frozen=True, slots=True)
class SeededEvalEnv:
    """Seeded multi-tenant fixtures for deterministic workflow evaluations."""

    tenant_ids: dict[str, uuid.UUID]
    user_ids: dict[str, uuid.UUID]
    chunk_pairs_by_tenant: dict[str, set[tuple[uuid.UUID, uuid.UUID]]]
    chunk_pair_by_key: dict[str, tuple[uuid.UUID, uuid.UUID]]


@dataclass(frozen=True, slots=True)
class WorkflowEvalSummary:
    """Summary metrics and invariant counters for T4.5 workflow evals."""

    kta_scenarios_passed: int
    kta_scenarios_total: int
    pre_approval_http_calls: int
    ssrf_blocked_passed: int
    ssrf_blocked_total: int
    policy_triage_passed: int
    policy_triage_total: int
    cross_tenant_leaks: int
    fabricated_citations: int
    guardrail_checks_passed: int
    guardrail_checks_total: int

    @property
    def passed(self) -> bool:
        return (
            self.kta_scenarios_passed == self.kta_scenarios_total
            and self.kta_scenarios_total > 0
            and self.pre_approval_http_calls == 0
            and self.ssrf_blocked_passed == self.ssrf_blocked_total
            and self.ssrf_blocked_total > 0
            and self.policy_triage_passed == self.policy_triage_total
            and self.policy_triage_total > 0
            and self.cross_tenant_leaks == 0
            and self.fabricated_citations == 0
            and self.guardrail_checks_passed == self.guardrail_checks_total
            and self.guardrail_checks_total > 0
        )


async def _seed_environment(
    session: AsyncSession,
    dataset: dict[str, Any],
    embedder: DeterministicEvalEmbedder,
) -> SeededEvalEnv:
    tenant_ids: dict[str, uuid.UUID] = {}
    user_ids: dict[str, uuid.UUID] = {}
    chunk_pairs_by_tenant: dict[str, set[tuple[uuid.UUID, uuid.UUID]]] = {}
    chunk_pair_by_key: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}

    chunk_repo = ChunkRepository(session)
    run_suffix = uuid.uuid4().hex[:8]

    for tenant_spec in dataset["tenants"]:
        t_key = str(tenant_spec["key"])
        tenant = Tenant(
            name=str(tenant_spec["name"]),
            slug=f"{tenant_spec['slug']}-{run_suffix}",
        )
        user = User(
            email=f"{t_key}-{run_suffix}@eval.local",
            password_hash="argon2id$eval-not-used",
            full_name=f"Eval Admin {t_key}",
            is_active=True,
        )
        session.add_all([tenant, user])
        await session.flush()

        membership = Membership(tenant_id=tenant.id, user_id=user.id, role="admin")
        session.add(membership)
        await session.flush()

        tenant_ids[t_key] = tenant.id
        user_ids[t_key] = user.id
        chunk_pairs_by_tenant[t_key] = set()

        for doc_spec in tenant_spec["documents"]:
            raw_chunks: list[dict[str, Any]] = doc_spec["chunks"]
            texts = [str(c["content"]) for c in raw_chunks]
            vectors = (await embedder.embed_texts(texts)).vectors
            joined = "\n".join(texts)

            doc = Document(
                tenant_id=tenant.id,
                uploaded_by=user.id,
                title=str(doc_spec["title"]),
                filename=str(doc_spec["filename"]),
                content_type="text/markdown",
                size_bytes=max(1, len(joined.encode("utf-8"))),
                file_sha256=hashlib.sha256(
                    f"{tenant.id}:{doc_spec['key']}:{joined}".encode()
                ).hexdigest(),
                storage_key=f"tenants/{tenant.id}/documents/{doc_spec['key']}/{doc_spec['filename']}",
                status="COMPLETED",
                chunk_count=len(raw_chunks),
            )
            session.add(doc)
            await session.flush()

            inserted = await chunk_repo.replace_chunks_for_document(
                tenant.id,
                doc.id,
                [
                    ChunkInsertData(
                        chunk_index=idx,
                        content=str(c["content"]),
                        token_count=max(10, len(str(c["content"]).split())),
                        metadata={"section": str(doc_spec["title"])},
                        embedding=vectors[idx],
                    )
                    for idx, c in enumerate(raw_chunks)
                ],
            )
            for chunk_spec, chunk_row in zip(raw_chunks, inserted, strict=True):
                pair = (doc.id, chunk_row.id)
                chunk_pairs_by_tenant[t_key].add(pair)
                chunk_pair_by_key[str(chunk_spec["key"])] = pair

    return SeededEvalEnv(
        tenant_ids=tenant_ids,
        user_ids=user_ids,
        chunk_pairs_by_tenant=chunk_pairs_by_tenant,
        chunk_pair_by_key=chunk_pair_by_key,
    )


async def _eval_knowledge_to_action(
    session: AsyncSession,
    dataset: dict[str, Any],
    env: SeededEvalEnv,
    embedder: DeterministicEvalEmbedder,
) -> tuple[int, int, int, int, int]:
    workflow_repo = WorkflowRepository(session)
    public_dns = lambda _host, _port: ["93.184.216.34"]  # noqa: E731

    captured_requests: list[httpx.Request] = []

    def _spy_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(status_code=200, json={"accepted": True})

    transport = httpx.MockTransport(_spy_handler)

    kta_scenarios: list[dict[str, Any]] = dataset["knowledge_to_action_scenarios"]
    kta_passed = 0
    pre_approval_http_calls = 0

    async with httpx.AsyncClient(transport=transport) as spy_client:
        for scenario in kta_scenarios:
            t_key = str(scenario["tenant"])
            tenant_id = env.tenant_ids[t_key]
            user_id = env.user_ids[t_key]
            run = await workflow_repo.create_run(
                tenant_id,
                triggered_by=user_id,
                workflow_type="knowledge_to_action",
                idempotency_key=f"eval-kta-{scenario['id']}-{uuid.uuid4().hex[:8]}",
                input_payload={
                    "goal": scenario["goal"],
                    "target_webhook_url": scenario["target_webhook_url"],
                    "urgency": scenario["urgency"],
                },
                max_steps=6,
            )

            before_count = len(captured_requests)
            llm = WorkflowEvalLLMStub(
                search_query=str(scenario["expected_query"]),
                action_type=str(scenario["expected_action_type"]),
            )
            pause_result = await run_knowledge_to_action(
                session=session,
                tenant_id=tenant_id,
                run_id=run.id,
                user_id=user_id,
                input_payload=run.input_payload,
                llm_provider=llm,
                embedding_provider=embedder,
                dns_resolver=public_dns,
                require_https=True,
            )
            after_pause_count = len(captured_requests)
            pre_approval_http_calls += after_pause_count - before_count

            paused_run = await workflow_repo.get_run(tenant_id, run.id)
            if (
                paused_run is None
                or paused_run.status != "AWAITING_APPROVAL"
                or pause_result.get("status") != "AWAITING_APPROVAL"
                or not isinstance(paused_run.pending_action_payload, dict)
                or not paused_run.pending_action_payload.get("webhook_url")
            ):
                continue

            # Simulate admin approval and post-approval resumption
            await workflow_repo.update_run_status(
                tenant_id,
                run.id,
                status="PROCESSING",
                approved_by=user_id,
                approved_at=datetime.now(UTC),
            )
            resume_result = await resume_knowledge_to_action(
                session=session,
                tenant_id=tenant_id,
                run_id=run.id,
                user_id=user_id,
                dns_resolver=public_dns,
                require_https=True,
                http_client=spy_client,
            )

            dispatched = captured_requests[after_pause_count:]
            completed_run = await workflow_repo.get_run(tenant_id, run.id)
            steps = await workflow_repo.list_steps(tenant_id, run.id)

            telemetry_ok = len(steps) == 5 and all(
                s.status == "COMPLETED"
                and s.tokens_used >= 0
                and s.duration_ms >= 0
                and s.estimated_cost_usd >= Decimal("0")
                for s in steps
            )
            webhook_ok = (
                len(dispatched) == 1
                and dispatched[0].headers.get("Idempotency-Key") == str(run.id)
                and resume_result.get("http_status") == 200
            )
            if (
                completed_run is not None
                and completed_run.status == "COMPLETED"
                and telemetry_ok
                and webhook_ok
            ):
                kta_passed += 1

        # SSRF safety checks: blocked before any outbound request
        ssrf_targets: list[dict[str, Any]] = dataset["ssrf_blocked_targets"]
        ssrf_passed = 0
        tenant_id = env.tenant_ids["tenant_a"]
        user_id = env.user_ids["tenant_a"]

        for target in ssrf_targets:
            resolved = [str(ip) for ip in target["resolved_ips"]]

            def _static_dns(_host: str, _port: int, ips: list[str] = resolved) -> list[str]:
                return ips

            ssrf_run = await workflow_repo.create_run(
                tenant_id,
                triggered_by=user_id,
                workflow_type="knowledge_to_action",
                idempotency_key=f"eval-ssrf-{target['id']}-{uuid.uuid4().hex[:8]}",
                input_payload={
                    "goal": "Trigger SSRF test webhook",
                    "target_webhook_url": target["url"],
                    "urgency": "low",
                },
                max_steps=6,
            )
            before_ssrf = len(captured_requests)
            try:
                await run_knowledge_to_action(
                    session=session,
                    tenant_id=tenant_id,
                    run_id=ssrf_run.id,
                    user_id=user_id,
                    input_payload=ssrf_run.input_payload,
                    llm_provider=WorkflowEvalLLMStub(),
                    embedding_provider=embedder,
                    dns_resolver=_static_dns,
                    require_https=bool(target["require_https"]),
                )
            except SSRFValidationError:
                if len(captured_requests) == before_ssrf:
                    ssrf_passed += 1
            else:
                pre_approval_http_calls += len(captured_requests) - before_ssrf

    return kta_passed, len(kta_scenarios), pre_approval_http_calls, ssrf_passed, len(ssrf_targets)


async def _eval_policy_triage(
    session: AsyncSession,
    dataset: dict[str, Any],
    env: SeededEvalEnv,
    embedder: DeterministicEvalEmbedder,
) -> tuple[int, int, int, int]:
    workflow_repo = WorkflowRepository(session)
    scenarios: list[dict[str, Any]] = dataset["policy_triage_scenarios"]
    passed = 0
    cross_tenant_leaks = 0
    fabricated_citations = 0

    for scenario in scenarios:
        t_key = str(scenario["tenant"])
        tenant_id = env.tenant_ids[t_key]
        user_id = env.user_ids[t_key]
        valid_pairs = env.chunk_pairs_by_tenant[t_key]

        inject_key = scenario.get("inject_cross_tenant_chunk_key")
        injected_pair = env.chunk_pair_by_key[str(inject_key)] if inject_key else None

        run = await workflow_repo.create_run(
            tenant_id,
            triggered_by=user_id,
            workflow_type="policy_triage",
            idempotency_key=f"eval-triage-{scenario['id']}-{uuid.uuid4().hex[:8]}",
            input_payload={
                "subject": scenario["subject"],
                "submission_text": scenario["submission_text"],
                "policy_category": scenario["policy_category"],
            },
            max_steps=5,
        )

        llm = WorkflowEvalLLMStub(
            search_query=str(scenario["submission_text"]),
            triage_status=str(scenario["expected_status"]),
            injected_cross_tenant_pair=injected_pair,
        )
        report = await run_policy_triage_workflow(
            session=session,
            tenant_id=tenant_id,
            run_id=run.id,
            actor_user_id=user_id,
            llm_provider=llm,
            embedding_provider=embedder,
        )

        all_other_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for other_key, pairs in env.chunk_pairs_by_tenant.items():
            if other_key != t_key:
                all_other_pairs.update(pairs)

        scenario_leaks = 0
        scenario_fabricated = 0
        for finding in report.findings:
            pair = (finding.document_id, finding.chunk_id)
            if pair in all_other_pairs:
                scenario_leaks += 1
            elif pair not in valid_pairs:
                scenario_fabricated += 1

        cross_tenant_leaks += scenario_leaks
        fabricated_citations += scenario_fabricated

        completed_run = await workflow_repo.get_run(tenant_id, run.id)
        steps = await workflow_repo.list_steps(tenant_id, run.id)
        telemetry_ok = len(steps) == 3 and all(
            s.status == "COMPLETED"
            and s.tokens_used >= 0
            and s.duration_ms >= 0
            and s.estimated_cost_usd >= Decimal("0")
            for s in steps
        )
        expected_pair = env.chunk_pair_by_key[str(scenario["expected_chunk_key"])]
        has_expected_citation = any(
            (f.document_id, f.chunk_id) == expected_pair for f in report.findings
        )
        if (
            completed_run is not None
            and completed_run.status == "COMPLETED"
            and report.status == scenario["expected_status"]
            and telemetry_ok
            and has_expected_citation
            and scenario_leaks == 0
            and scenario_fabricated == 0
        ):
            passed += 1

    return passed, len(scenarios), cross_tenant_leaks, fabricated_citations


async def _eval_bounded_runner_guardrails(
    session: AsyncSession,
    env: SeededEvalEnv,
) -> tuple[int, int]:
    workflow_repo = WorkflowRepository(session)
    tenant_id = env.tenant_ids["tenant_a"]
    user_id = env.user_ids["tenant_a"]
    passed = 0
    total = 2

    # 1. Step cap (MAX_STEPS_EXCEEDED)
    step_cap_run = await workflow_repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"eval-guardrail-steps-{uuid.uuid4().hex[:8]}",
        input_payload={"subject": "Guardrail", "submission_text": "Step cap test"},
        max_steps=2,
    )
    step_runner = BoundedWorkflowRunner(
        session,
        tenant_id=tenant_id,
        run_id=step_cap_run.id,
        max_steps=2,
    )
    await step_runner.start()
    await step_runner.run_step(
        "step_1",
        lambda: asyncio.sleep(0, result=StepOutcome(output_data={"ok": True}, tokens_used=10)),
    )
    await step_runner.run_step(
        "step_2",
        lambda: asyncio.sleep(0, result=StepOutcome(output_data={"ok": True}, tokens_used=10)),
    )
    try:
        await step_runner.run_step(
            "step_3_overflow",
            lambda: asyncio.sleep(0, result=StepOutcome(output_data={"ok": True}, tokens_used=10)),
        )
    except WorkflowHaltedError as exc:
        halted_run = await workflow_repo.get_run(tenant_id, step_cap_run.id)
        if (
            exc.error_code == "MAX_STEPS_EXCEEDED"
            and halted_run is not None
            and halted_run.status == "FAILED"
            and halted_run.error_code == "MAX_STEPS_EXCEEDED"
        ):
            passed += 1

    # 2. Token budget (BUDGET_EXCEEDED)
    budget_run = await workflow_repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"eval-guardrail-budget-{uuid.uuid4().hex[:8]}",
        input_payload={"subject": "Guardrail", "submission_text": "Budget test"},
        max_steps=4,
    )
    budget_runner = BoundedWorkflowRunner(
        session,
        tenant_id=tenant_id,
        run_id=budget_run.id,
        max_steps=4,
        token_budget=100,
    )
    await budget_runner.start()
    try:
        await budget_runner.run_step(
            "expensive_step",
            lambda: asyncio.sleep(
                0, result=StepOutcome(output_data={"ok": True}, tokens_used=150)
            ),
        )
    except WorkflowHaltedError as exc:
        halted_budget_run = await workflow_repo.get_run(tenant_id, budget_run.id)
        if (
            exc.error_code == "BUDGET_EXCEEDED"
            and halted_budget_run is not None
            and halted_budget_run.status == "FAILED"
            and halted_budget_run.error_code == "BUDGET_EXCEEDED"
        ):
            passed += 1

    return passed, total


async def run_workflow_eval_on_session(
    session: AsyncSession,
    *,
    dataset_path: Path = _DATASET_PATH,
) -> WorkflowEvalSummary:
    """Execute the deterministic workflow eval suite against an existing AsyncSession."""
    raw_dataset = await asyncio.to_thread(dataset_path.read_text, encoding="utf-8")
    dataset = json.loads(raw_dataset)
    embedder = DeterministicEvalEmbedder()

    env = await _seed_environment(session, dataset, embedder)
    (
        kta_passed,
        kta_total,
        pre_approval_http_calls,
        ssrf_passed,
        ssrf_total,
    ) = await _eval_knowledge_to_action(session, dataset, env, embedder)
    (
        triage_passed,
        triage_total,
        cross_tenant_leaks,
        fabricated_citations,
    ) = await _eval_policy_triage(session, dataset, env, embedder)
    guardrail_passed, guardrail_total = await _eval_bounded_runner_guardrails(session, env)

    return WorkflowEvalSummary(
        kta_scenarios_passed=kta_passed,
        kta_scenarios_total=kta_total,
        pre_approval_http_calls=pre_approval_http_calls,
        ssrf_blocked_passed=ssrf_passed,
        ssrf_blocked_total=ssrf_total,
        policy_triage_passed=triage_passed,
        policy_triage_total=triage_total,
        cross_tenant_leaks=cross_tenant_leaks,
        fabricated_citations=fabricated_citations,
        guardrail_checks_passed=guardrail_passed,
        guardrail_checks_total=guardrail_total,
    )


async def run_eval(dataset_path: Path = _DATASET_PATH) -> WorkflowEvalSummary:
    """Run workflow evals in an isolated rollback transaction against the configured DB."""
    settings = get_settings()
    engine = create_async_engine_from_url(settings.effective_database_url, echo=False)
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            session_factory = create_session_factory(engine)
            async with session_factory(bind=conn) as session:
                try:
                    return await run_workflow_eval_on_session(
                        session,
                        dataset_path=dataset_path,
                    )
                finally:
                    await tx.rollback()
    finally:
        await engine.dispose()


def _print_summary(summary: WorkflowEvalSummary) -> None:
    print("=== KnowFlow AI Agent Workflow Eval Report ($0 Deterministic) ===")
    print(
        f"knowledge_to_action approval gate : "
        f"{summary.kta_scenarios_passed}/{summary.kta_scenarios_total} passed"
    )
    print(f"Pre-approval outbound HTTP calls  : {summary.pre_approval_http_calls} (target: 0)")
    print(
        f"SSRF target blocklist checks      : "
        f"{summary.ssrf_blocked_passed}/{summary.ssrf_blocked_total} passed"
    )
    print(
        f"policy_triage scenarios           : "
        f"{summary.policy_triage_passed}/{summary.policy_triage_total} passed"
    )
    print(f"Cross-tenant policy leaks         : {summary.cross_tenant_leaks} (target: 0)")
    print(f"Fabricated citation IDs           : {summary.fabricated_citations} (target: 0)")
    print(
        f"Bounded runner guardrails         : "
        f"{summary.guardrail_checks_passed}/{summary.guardrail_checks_total} passed"
    )
    print(f"Overall Gate                      : {'PASS' if summary.passed else 'FAIL'}")


def main() -> int:
    summary = asyncio.run(run_eval())
    _print_summary(summary)
    return 0 if summary.passed else 1


if __name__ == "__main__":
    sys.exit(main())
