"""Tenant-scoped SQLAlchemy repository for workflow_runs and workflow_steps."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.exceptions import NotFoundError
from apps.api.models.workflow_run import WorkflowRun
from apps.api.models.workflow_step import WorkflowStep

_HARD_MAX_STEPS = 10


def _sanitize_step_data(data: dict[str, Any] | None) -> dict[str, Any]:
    """Strip sensitive keys before persisting step input/output JSONB payloads."""
    if not data:
        return {}
    sensitive = {
        "api_key",
        "authorization",
        "password",
        "password_hash",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "raw_prompt",
    }
    return {k: v for k, v in data.items() if k.lower() not in sensitive}


class WorkflowRepository:
    """Data-access layer for tenant-scoped workflow_runs and workflow_steps."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_run(
        self,
        tenant_id: UUID,
        *,
        triggered_by: UUID,
        workflow_type: str,
        idempotency_key: str,
        input_payload: dict[str, Any],
        max_steps: int = 6,
        status: str = "PENDING",
        run_id: UUID | None = None,
    ) -> WorkflowRun:
        """Insert a new tenant-scoped WorkflowRun record."""
        if max_steps < 1 or max_steps > _HARD_MAX_STEPS:
            raise ValueError(f"max_steps must be between 1 and {_HARD_MAX_STEPS}.")

        run = WorkflowRun(
            tenant_id=tenant_id,
            triggered_by=triggered_by,
            workflow_type=workflow_type,
            idempotency_key=idempotency_key,
            status=status,
            max_steps=max_steps,
            current_step=0,
            input_payload=input_payload,
        )
        if run_id is not None:
            run.id = run_id
        self._session.add(run)
        await self._session.flush()
        return run

    async def get_run(self, tenant_id: UUID, run_id: UUID) -> WorkflowRun | None:
        """Fetch a single WorkflowRun strictly scoped by tenant_id."""
        stmt = select(WorkflowRun).where(
            WorkflowRun.tenant_id == tenant_id,
            WorkflowRun.id == run_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_run_by_idempotency_key(
        self,
        tenant_id: UUID,
        idempotency_key: str,
    ) -> WorkflowRun | None:
        """Fetch a WorkflowRun by (tenant_id, idempotency_key)."""
        stmt = select(WorkflowRun).where(
            WorkflowRun.tenant_id == tenant_id,
            WorkflowRun.idempotency_key == idempotency_key,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_runs(
        self,
        tenant_id: UUID,
        *,
        status: str | None = None,
        workflow_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[WorkflowRun], int]:
        """List WorkflowRuns strictly scoped by tenant_id with pagination."""
        base_stmt = select(WorkflowRun).where(WorkflowRun.tenant_id == tenant_id)
        count_stmt = (
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.tenant_id == tenant_id)
        )
        if status is not None:
            base_stmt = base_stmt.where(WorkflowRun.status == status)
            count_stmt = count_stmt.where(WorkflowRun.status == status)
        if workflow_type is not None:
            base_stmt = base_stmt.where(WorkflowRun.workflow_type == workflow_type)
            count_stmt = count_stmt.where(WorkflowRun.workflow_type == workflow_type)

        rows = (
            (
                await self._session.execute(
                    base_stmt.order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())
        return list(rows), total

    async def update_run_status(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        status: str,
        current_step: int | None = None,
        output_payload: dict[str, Any] | None = None,
        pending_action_payload: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_error: bool = False,
        approved_by: UUID | None = None,
        approved_at: datetime | None = None,
    ) -> WorkflowRun | None:
        """Update status and lifecycle fields for a tenant-scoped WorkflowRun."""
        values: dict[str, Any] = {"status": status}
        if current_step is not None:
            values["current_step"] = current_step
        if output_payload is not None:
            values["output_payload"] = output_payload
        if pending_action_payload is not None:
            values["pending_action_payload"] = pending_action_payload
        if clear_error:
            values["error_code"] = None
            values["error_message"] = None
        else:
            if error_code is not None:
                values["error_code"] = error_code[:64]
            if error_message is not None:
                values["error_message"] = error_message[:2000]
        if approved_by is not None:
            values["approved_by"] = approved_by
        if approved_at is not None:
            values["approved_at"] = approved_at

        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.tenant_id == tenant_id,
                WorkflowRun.id == run_id,
            )
            .values(**values)
            .returning(WorkflowRun)
        )
        updated = (await self._session.execute(stmt)).scalar_one_or_none()
        await self._session.flush()
        return updated

    async def mark_run_processing(
        self,
        tenant_id: UUID,
        run_id: UUID,
    ) -> WorkflowRun | None:
        """Transition a tenant-scoped WorkflowRun to PROCESSING and clear prior errors."""
        return await self.update_run_status(
            tenant_id,
            run_id,
            status="PROCESSING",
            clear_error=True,
        )

    async def mark_run_completed(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        output_payload: dict[str, Any] | None = None,
        current_step: int | None = None,
    ) -> WorkflowRun | None:
        """Transition a tenant-scoped WorkflowRun to COMPLETED."""
        return await self.update_run_status(
            tenant_id,
            run_id,
            status="COMPLETED",
            output_payload=output_payload,
            current_step=current_step,
            clear_error=True,
        )

    async def mark_run_failed(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        error_code: str,
        error_message: str,
        current_step: int | None = None,
    ) -> WorkflowRun | None:
        """Transition a tenant-scoped WorkflowRun to FAILED with structured error details."""
        return await self.update_run_status(
            tenant_id,
            run_id,
            status="FAILED",
            error_code=error_code,
            error_message=error_message,
            current_step=current_step,
        )

    async def mark_run_awaiting_approval(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        pending_action_payload: dict[str, Any],
        current_step: int | None = None,
    ) -> WorkflowRun | None:
        """Transition a tenant-scoped WorkflowRun to AWAITING_APPROVAL."""
        return await self.update_run_status(
            tenant_id,
            run_id,
            status="AWAITING_APPROVAL",
            pending_action_payload=pending_action_payload,
            current_step=current_step,
            clear_error=True,
        )

    async def increment_run_telemetry(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        tokens_used: int = 0,
        latency_ms: int = 0,
        estimated_cost_usd: Decimal | float = Decimal("0"),
        current_step: int | None = None,
    ) -> WorkflowRun | None:
        """Atomically accumulate token, latency, and cost totals on a tenant-scoped WorkflowRun."""
        cost_decimal = Decimal(str(estimated_cost_usd))
        values: dict[str, Any] = {
            "total_tokens": WorkflowRun.total_tokens + max(0, tokens_used),
            "total_latency_ms": WorkflowRun.total_latency_ms + max(0, latency_ms),
            "estimated_cost_usd": WorkflowRun.estimated_cost_usd + cost_decimal,
        }
        if current_step is not None:
            values["current_step"] = current_step

        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.tenant_id == tenant_id,
                WorkflowRun.id == run_id,
            )
            .values(**values)
            .returning(WorkflowRun)
        )
        updated = (await self._session.execute(stmt)).scalar_one_or_none()
        await self._session.flush()
        return updated

    async def create_step(
        self,
        tenant_id: UUID,
        run_id: UUID,
        *,
        step_index: int,
        step_name: str,
        status: str = "PROCESSING",
        input_data: dict[str, Any] | None = None,
    ) -> WorkflowStep:
        """Create a WorkflowStep after verifying the parent run belongs to tenant_id."""
        run = await self.get_run(tenant_id, run_id)
        if run is None:
            raise NotFoundError("Workflow run was not found for this tenant.")

        step = WorkflowStep(
            tenant_id=tenant_id,
            run_id=run_id,
            step_index=step_index,
            step_name=step_name[:64],
            status=status,
            input_data=_sanitize_step_data(input_data),
        )
        self._session.add(step)
        await self._session.flush()
        return step

    async def get_step(self, tenant_id: UUID, step_id: UUID) -> WorkflowStep | None:
        """Fetch a single WorkflowStep strictly scoped by tenant_id."""
        stmt = select(WorkflowStep).where(
            WorkflowStep.tenant_id == tenant_id,
            WorkflowStep.id == step_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_steps(self, tenant_id: UUID, run_id: UUID) -> list[WorkflowStep]:
        """List all WorkflowStep records for a tenant-scoped run ordered by step_index."""
        stmt = (
            select(WorkflowStep)
            .where(
                WorkflowStep.tenant_id == tenant_id,
                WorkflowStep.run_id == run_id,
            )
            .order_by(WorkflowStep.step_index.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows)

    async def complete_step(
        self,
        tenant_id: UUID,
        step_id: UUID,
        *,
        output_data: dict[str, Any] | None = None,
        tokens_used: int = 0,
        duration_ms: int = 0,
        estimated_cost_usd: Decimal | float = Decimal("0"),
    ) -> WorkflowStep | None:
        """Mark a tenant-scoped WorkflowStep COMPLETED and persist telemetry."""
        cost_decimal = Decimal(str(estimated_cost_usd))
        values: dict[str, Any] = {
            "status": "COMPLETED",
            "tokens_used": max(0, tokens_used),
            "duration_ms": max(0, duration_ms),
            "estimated_cost_usd": cost_decimal,
            "error_message": None,
        }
        if output_data is not None:
            values["output_data"] = _sanitize_step_data(output_data)

        stmt = (
            update(WorkflowStep)
            .where(
                WorkflowStep.tenant_id == tenant_id,
                WorkflowStep.id == step_id,
            )
            .values(**values)
            .returning(WorkflowStep)
        )
        updated = (await self._session.execute(stmt)).scalar_one_or_none()
        await self._session.flush()
        return updated

    async def fail_step(
        self,
        tenant_id: UUID,
        step_id: UUID,
        *,
        error_message: str,
        tokens_used: int = 0,
        duration_ms: int = 0,
        estimated_cost_usd: Decimal | float = Decimal("0"),
    ) -> WorkflowStep | None:
        """Mark a tenant-scoped WorkflowStep FAILED and persist error/telemetry."""
        cost_decimal = Decimal(str(estimated_cost_usd))
        stmt = (
            update(WorkflowStep)
            .where(
                WorkflowStep.tenant_id == tenant_id,
                WorkflowStep.id == step_id,
            )
            .values(
                status="FAILED",
                error_message=error_message[:2000],
                tokens_used=max(0, tokens_used),
                duration_ms=max(0, duration_ms),
                estimated_cost_usd=cost_decimal,
            )
            .returning(WorkflowStep)
        )
        updated = (await self._session.execute(stmt)).scalar_one_or_none()
        await self._session.flush()
        return updated
