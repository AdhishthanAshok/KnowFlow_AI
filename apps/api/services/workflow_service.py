"""Workflow orchestration service: tenant isolation, state transitions, and audit logging."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.queue import QueueAdapter
from apps.api.core.exceptions import ConflictError, NotFoundError, UnprocessableEntityError
from apps.api.dependencies.auth import AuthContext
from apps.api.repositories.audit_repo import AuditRepository
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.api.schemas.workflows import (
    CreateWorkflowRunRequest,
    CreateWorkflowRunResponse,
    KnowledgeToActionInput,
    PolicyTriageInput,
    RunWorkflowPayload,
    WorkflowActionResponse,
    WorkflowRunListResponse,
    WorkflowRunResponse,
    WorkflowStepResponse,
)


class WorkflowService:
    """Business logic for triggering, inspecting, approving, and rejecting workflow runs."""

    def __init__(self, session: AsyncSession, queue: QueueAdapter) -> None:
        self._session = session
        self._queue = queue
        self._workflow_repo = WorkflowRepository(session)
        self._audit_repo = AuditRepository(session)

    async def create_run(
        self,
        ctx: AuthContext,
        request: CreateWorkflowRunRequest,
    ) -> CreateWorkflowRunResponse:
        """Validate input, create PENDING run idempotently, enqueue ARQ job, and audit."""
        try:
            if request.workflow_type == "policy_triage":
                validated_input = PolicyTriageInput.model_validate(
                    request.input_payload
                ).model_dump(mode="json")
            else:
                validated_input = KnowledgeToActionInput.model_validate(
                    request.input_payload
                ).model_dump(mode="json")
        except ValidationError as exc:
            raise UnprocessableEntityError(
                f"Invalid input_payload for {request.workflow_type}."
            ) from exc

        existing = await self._workflow_repo.get_run_by_idempotency_key(
            tenant_id=ctx.tenant_id,
            idempotency_key=request.idempotency_key,
        )
        if existing is not None:
            return CreateWorkflowRunResponse(run_id=existing.id, status=existing.status)

        run = await self._workflow_repo.create_run(
            tenant_id=ctx.tenant_id,
            triggered_by=ctx.user_id,
            workflow_type=request.workflow_type,
            idempotency_key=request.idempotency_key,
            input_payload=validated_input,
            max_steps=request.max_steps,
        )

        await self._audit_repo.create_log(
            tenant_id=ctx.tenant_id,
            action="WORKFLOW_TRIGGERED",
            actor_user_id=ctx.user_id,
            resource_type="workflow_run",
            resource_id=run.id,
            metadata={"workflow_type": request.workflow_type},
        )
        await self._session.commit()

        await self._queue.enqueue_run_workflow(
            RunWorkflowPayload(
                tenant_id=ctx.tenant_id,
                run_id=run.id,
                workflow_type=request.workflow_type,
                resume_from_approval=False,
            )
        )
        return CreateWorkflowRunResponse(run_id=run.id, status=run.status)

    async def list_runs(
        self,
        ctx: AuthContext,
        *,
        status: str | None = None,
        workflow_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> WorkflowRunListResponse:
        """List tenant-scoped workflow runs with optional status/type filtering."""
        runs, total = await self._workflow_repo.list_runs(
            tenant_id=ctx.tenant_id,
            status=status,
            workflow_type=workflow_type,
            limit=limit,
            offset=offset,
        )
        items = [WorkflowRunResponse.model_validate(run) for run in runs]
        return WorkflowRunListResponse(items=items, total=total, limit=limit, offset=offset)

    async def get_run(self, ctx: AuthContext, run_id: UUID) -> WorkflowRunResponse:
        """Return a tenant-scoped workflow run with ordered workflow_steps."""
        run = await self._workflow_repo.get_run(tenant_id=ctx.tenant_id, run_id=run_id)
        if run is None:
            raise NotFoundError("Workflow run not found.")

        steps = await self._workflow_repo.list_steps(tenant_id=ctx.tenant_id, run_id=run_id)
        run_data = WorkflowRunResponse.model_validate(run)
        return run_data.model_copy(
            update={"steps": [WorkflowStepResponse.model_validate(step) for step in steps]}
        )

    async def approve_run(
        self,
        ctx: AuthContext,
        run_id: UUID,
        *,
        note: str | None = None,
    ) -> WorkflowActionResponse:
        """Approve an AWAITING_APPROVAL run, transition to PROCESSING, and enqueue resume job."""
        run = await self._workflow_repo.get_run(tenant_id=ctx.tenant_id, run_id=run_id)
        if run is None:
            raise NotFoundError("Workflow run not found.")
        if run.status != "AWAITING_APPROVAL":
            raise ConflictError("Workflow run is not in AWAITING_APPROVAL state.")

        updated = await self._workflow_repo.update_run_status(
            tenant_id=ctx.tenant_id,
            run_id=run_id,
            status="PROCESSING",
            approved_by=ctx.user_id,
            approved_at=datetime.now(UTC),
        )
        await self._audit_repo.create_log(
            tenant_id=ctx.tenant_id,
            action="WORKFLOW_APPROVED",
            actor_user_id=ctx.user_id,
            resource_type="workflow_run",
            resource_id=run_id,
            metadata=(
                {"workflow_type": run.workflow_type, "note": note}
                if note
                else {"workflow_type": run.workflow_type}
            ),
        )
        await self._session.commit()

        await self._queue.enqueue_resume_workflow(
            RunWorkflowPayload(
                tenant_id=ctx.tenant_id,
                run_id=run_id,
                workflow_type=run.workflow_type,
                resume_from_approval=True,
            )
        )
        return WorkflowActionResponse(
            run_id=run_id,
            status=(updated.status if updated is not None else "PROCESSING"),
        )

    async def reject_run(
        self,
        ctx: AuthContext,
        run_id: UUID,
        *,
        reason: str | None = None,
    ) -> WorkflowActionResponse:
        """Reject an AWAITING_APPROVAL run without executing any outbound webhook."""
        run = await self._workflow_repo.get_run(tenant_id=ctx.tenant_id, run_id=run_id)
        if run is None:
            raise NotFoundError("Workflow run not found.")
        if run.status != "AWAITING_APPROVAL":
            raise ConflictError("Workflow run is not in AWAITING_APPROVAL state.")

        updated = await self._workflow_repo.update_run_status(
            tenant_id=ctx.tenant_id,
            run_id=run_id,
            status="REJECTED",
            approved_by=ctx.user_id,
            approved_at=datetime.now(UTC),
            error_message=reason,
        )
        await self._audit_repo.create_log(
            tenant_id=ctx.tenant_id,
            action="WORKFLOW_REJECTED",
            actor_user_id=ctx.user_id,
            resource_type="workflow_run",
            resource_id=run_id,
            metadata=(
                {"workflow_type": run.workflow_type, "reason": reason}
                if reason
                else {"workflow_type": run.workflow_type}
            ),
        )
        await self._session.commit()
        return WorkflowActionResponse(
            run_id=run_id,
            status=(updated.status if updated is not None else "REJECTED"),
        )
