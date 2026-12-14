"""Tests for BoundedWorkflowRunner guardrails and WorkflowRepository tenant isolation."""

from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.llm import MockLLMProvider
from apps.api.core.exceptions import NotFoundError
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.api.schemas.workflows import ClaimsList
from apps.worker.workflows.runner import (
    BoundedWorkflowRunner,
    StepOutcome,
    WorkflowHaltedError,
    call_llm_json_with_repair,
)


async def _seed_tenant_and_user(
    db_session: AsyncSession,
    *,
    slug_prefix: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    tenant = Tenant(
        id=tenant_id,
        name=f"Tenant {slug_prefix}",
        slug=f"{slug_prefix}-{tenant_id.hex[:8]}",
    )
    user = User(
        id=user_id,
        email=f"{slug_prefix}-{user_id.hex[:8]}@example.com",
        password_hash="not-used",
        full_name="Workflow Test User",
        is_active=True,
    )
    membership = Membership(tenant_id=tenant_id, user_id=user_id, role="admin")
    db_session.add_all([tenant, user])
    await db_session.flush()
    db_session.add(membership)
    await db_session.flush()
    return tenant_id, user_id


async def test_runner_max_steps_exceeded_halts_failed(db_session: AsyncSession) -> None:
    tenant_id, user_id = await _seed_tenant_and_user(db_session, slug_prefix="maxsteps")
    repo = WorkflowRepository(db_session)
    run = await repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"run-{uuid.uuid4()}",
        input_payload={"subject": "Test", "submission_text": "Check policy"},
        max_steps=2,
    )

    runner = BoundedWorkflowRunner(
        db_session,
        tenant_id=tenant_id,
        run_id=run.id,
        max_steps=2,
    )
    await runner.start()

    async def _ok_step() -> StepOutcome:
        return StepOutcome(
            output_data={"ok": True},
            tokens_used=10,
            estimated_cost_usd=Decimal("0"),
        )

    await runner.run_step("step_1", _ok_step)
    await runner.run_step("step_2", _ok_step)

    with pytest.raises(WorkflowHaltedError) as exc_info:
        await runner.run_step("step_3", _ok_step)

    assert exc_info.value.error_code == "MAX_STEPS_EXCEEDED"
    persisted = await repo.get_run(tenant_id, run.id)
    assert persisted is not None
    assert persisted.status == "FAILED"
    assert persisted.error_code == "MAX_STEPS_EXCEEDED"
    assert persisted.current_step == 2
    steps = await repo.list_steps(tenant_id, run.id)
    assert len(steps) == 2


async def test_runner_step_timeout_halts_failed(db_session: AsyncSession) -> None:
    tenant_id, user_id = await _seed_tenant_and_user(db_session, slug_prefix="timeout")
    repo = WorkflowRepository(db_session)
    run = await repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"run-{uuid.uuid4()}",
        input_payload={"subject": "Test", "submission_text": "Timeout check"},
    )

    runner = BoundedWorkflowRunner(
        db_session,
        tenant_id=tenant_id,
        run_id=run.id,
        step_timeout_seconds=0.05,
    )
    await runner.start()

    async def _slow_step() -> StepOutcome:
        await asyncio.sleep(0.3)
        return StepOutcome(output_data={"ok": True})

    with pytest.raises(WorkflowHaltedError) as exc_info:
        await runner.run_step("slow_step", _slow_step)

    assert exc_info.value.error_code == "STEP_TIMEOUT"
    persisted = await repo.get_run(tenant_id, run.id)
    assert persisted is not None
    assert persisted.status == "FAILED"
    assert persisted.error_code == "STEP_TIMEOUT"
    steps = await repo.list_steps(tenant_id, run.id)
    assert len(steps) == 1
    assert steps[0].status == "FAILED"


async def test_runner_token_budget_exceeded_halts_failed(db_session: AsyncSession) -> None:
    tenant_id, user_id = await _seed_tenant_and_user(db_session, slug_prefix="budget")
    repo = WorkflowRepository(db_session)
    run = await repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"run-{uuid.uuid4()}",
        input_payload={"subject": "Test", "submission_text": "Budget check"},
    )

    runner = BoundedWorkflowRunner(
        db_session,
        tenant_id=tenant_id,
        run_id=run.id,
        token_budget=100,
    )
    await runner.start()

    async def _step_60() -> StepOutcome:
        return StepOutcome(
            output_data={"ok": True},
            tokens_used=60,
            estimated_cost_usd=Decimal("0.000100"),
        )

    await runner.run_step("step_1", _step_60)
    with pytest.raises(WorkflowHaltedError) as exc_info:
        await runner.run_step("step_2", _step_60)

    assert exc_info.value.error_code == "BUDGET_EXCEEDED"
    persisted = await repo.get_run(tenant_id, run.id)
    assert persisted is not None
    assert persisted.status == "FAILED"
    assert persisted.error_code == "BUDGET_EXCEEDED"
    assert persisted.total_tokens == 120


async def test_runner_schema_validation_with_max_one_repair_retry(
    db_session: AsyncSession,
) -> None:
    tenant_id, user_id = await _seed_tenant_and_user(db_session, slug_prefix="repair")
    repo = WorkflowRepository(db_session)

    # Case 1: Invalid JSON on attempt 1, valid ClaimsList on attempt 2 (1 repair retry succeeds).
    run_ok = await repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"run-ok-{uuid.uuid4()}",
        input_payload={"subject": "Repair", "submission_text": "Valid after retry"},
    )
    runner_ok = BoundedWorkflowRunner(db_session, tenant_id=tenant_id, run_id=run_ok.id)
    await runner_ok.start()

    llm_recovering = MockLLMProvider(
        responses=[
            "not-valid-json",
            json.dumps({"claims": ["Store logs for 90 days"]}),
        ]
    )

    async def _repaired_step() -> StepOutcome:
        res = await call_llm_json_with_repair(
            llm_recovering,
            prompt="Extract claims",
            response_schema=ClaimsList,
        )
        assert res.repair_attempts == 1
        return StepOutcome(
            output_data=res.model.model_dump(mode="json"),
            tokens_used=res.tokens_used,
            estimated_cost_usd=res.estimated_cost_usd,
        )

    outcome = await runner_ok.run_step("extract_claims", _repaired_step, output_schema=ClaimsList)
    assert outcome.output_data == {"claims": ["Store logs for 90 days"]}

    # Case 2: Invalid on attempt 1 and attempt 2; valid 3rd response must NOT be reached.
    run_fail = await repo.create_run(
        tenant_id,
        triggered_by=user_id,
        workflow_type="policy_triage",
        idempotency_key=f"run-fail-{uuid.uuid4()}",
        input_payload={"subject": "Repair Fail", "submission_text": "Exceeds 1 retry"},
    )
    runner_fail = BoundedWorkflowRunner(db_session, tenant_id=tenant_id, run_id=run_fail.id)
    await runner_fail.start()

    llm_exhausted = MockLLMProvider(
        responses=[
            "{bad json",
            json.dumps({"claims": []}),  # fails min_length=1 on repair retry
            json.dumps({"claims": ["Should never be reached"]}),
        ]
    )

    async def _failing_step() -> StepOutcome:
        res = await call_llm_json_with_repair(
            llm_exhausted,
            prompt="Extract claims",
            response_schema=ClaimsList,
        )
        return StepOutcome(output_data=res.model.model_dump(mode="json"))

    with pytest.raises(WorkflowHaltedError) as exc_info:
        await runner_fail.run_step("extract_claims", _failing_step)

    assert exc_info.value.error_code == "SCHEMA_VALIDATION_FAILED"
    persisted_fail = await repo.get_run(tenant_id, run_fail.id)
    assert persisted_fail is not None
    assert persisted_fail.status == "FAILED"
    assert persisted_fail.error_code == "SCHEMA_VALIDATION_FAILED"


async def test_workflow_repository_tenant_isolation(db_session: AsyncSession) -> None:
    tenant_a, user_a = await _seed_tenant_and_user(db_session, slug_prefix="tenant-a")
    tenant_b, _ = await _seed_tenant_and_user(db_session, slug_prefix="tenant-b")
    repo = WorkflowRepository(db_session)

    idem_key = f"idem-{uuid.uuid4()}"
    run_a = await repo.create_run(
        tenant_a,
        triggered_by=user_a,
        workflow_type="policy_triage",
        idempotency_key=idem_key,
        input_payload={"subject": "A", "submission_text": "Tenant A secret"},
    )
    step_a = await repo.create_step(
        tenant_a,
        run_a.id,
        step_index=0,
        step_name="extract_claims",
        status="PROCESSING",
    )

    # Tenant B cannot read or mutate Tenant A's run or step.
    assert await repo.get_run(tenant_b, run_a.id) is None
    assert await repo.get_run_by_idempotency_key(tenant_b, idem_key) is None
    runs_b, total_b = await repo.list_runs(tenant_b)
    assert runs_b == []
    assert total_b == 0
    assert await repo.mark_run_processing(tenant_b, run_a.id) is None
    assert (
        await repo.increment_run_telemetry(tenant_b, run_a.id, tokens_used=500, latency_ms=10)
        is None
    )
    assert await repo.list_steps(tenant_b, run_a.id) == []
    assert await repo.get_step(tenant_b, step_a.id) is None
    assert await repo.complete_step(tenant_b, step_a.id, tokens_used=100) is None
    assert await repo.fail_step(tenant_b, step_a.id, error_message="hijack") is None

    with pytest.raises(NotFoundError):
        await repo.create_step(
            tenant_b,
            run_a.id,
            step_index=1,
            step_name="cross_tenant_step",
        )

    # Tenant A's run and step remain untouched.
    refreshed_run = await repo.get_run(tenant_a, run_a.id)
    assert refreshed_run is not None
    assert refreshed_run.status == "PENDING"
    assert refreshed_run.total_tokens == 0
    refreshed_step = await repo.get_step(tenant_a, step_a.id)
    assert refreshed_step is not None
    assert refreshed_step.status == "PROCESSING"
