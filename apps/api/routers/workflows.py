"""Workflow API endpoints for triggering, inspecting, approving, and rejecting runs."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.queue import QueueAdapter, get_queue_adapter
from apps.api.core.config import Settings, get_settings
from apps.api.db.session import get_db_session
from apps.api.dependencies.auth import AuthContext, get_current_context, require_role
from apps.api.schemas.workflows import (
    ApproveWorkflowRunRequest,
    CreateWorkflowRunRequest,
    CreateWorkflowRunResponse,
    RejectWorkflowRunRequest,
    WorkflowActionResponse,
    WorkflowRunListResponse,
    WorkflowRunResponse,
    WorkflowRunStatus,
    WorkflowType,
)
from apps.api.services.workflow_service import WorkflowService

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])


def get_workflow_queue_adapter(
    settings: Annotated[Settings, Depends(get_settings)],
) -> QueueAdapter:
    """Provide a request-scoped QueueAdapter from application settings."""
    return get_queue_adapter(settings)


def get_workflow_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    queue: Annotated[QueueAdapter, Depends(get_workflow_queue_adapter)],
) -> WorkflowService:
    """Provide a request-scoped WorkflowService."""
    return WorkflowService(session=session, queue=queue)


@router.post(
    "/runs",
    response_model=CreateWorkflowRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_workflow_run(
    payload: CreateWorkflowRunRequest,
    ctx: Annotated[AuthContext, Depends(require_role("admin", "member"))],
    service: Annotated[WorkflowService, Depends(get_workflow_service)],
) -> CreateWorkflowRunResponse:
    """Trigger a tenant-scoped workflow run asynchronously."""
    return await service.create_run(ctx, payload)


@router.get("/runs", response_model=WorkflowRunListResponse)
async def list_workflow_runs(
    ctx: Annotated[AuthContext, Depends(get_current_context)],
    service: Annotated[WorkflowService, Depends(get_workflow_service)],
    status_filter: Annotated[WorkflowRunStatus | None, Query(alias="status")] = None,
    workflow_type: Annotated[WorkflowType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WorkflowRunListResponse:
    """List tenant-scoped workflow runs with pagination and optional filters."""
    return await service.list_runs(
        ctx,
        status=status_filter,
        workflow_type=workflow_type,
        limit=limit,
        offset=offset,
    )


@router.get("/runs/{run_id}", response_model=WorkflowRunResponse)
async def get_workflow_run(
    run_id: UUID,
    ctx: Annotated[AuthContext, Depends(get_current_context)],
    service: Annotated[WorkflowService, Depends(get_workflow_service)],
) -> WorkflowRunResponse:
    """Fetch a single tenant-scoped workflow run and its ordered steps."""
    return await service.get_run(ctx, run_id)


@router.post("/runs/{run_id}/approve", response_model=WorkflowActionResponse)
async def approve_workflow_run(
    run_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    service: Annotated[WorkflowService, Depends(get_workflow_service)],
    body: Annotated[ApproveWorkflowRunRequest | None, Body()] = None,
) -> WorkflowActionResponse:
    """Approve an AWAITING_APPROVAL workflow run (admin only)."""
    return await service.approve_run(ctx, run_id, note=body.note if body else None)


@router.post("/runs/{run_id}/reject", response_model=WorkflowActionResponse)
async def reject_workflow_run(
    run_id: UUID,
    ctx: Annotated[AuthContext, Depends(require_role("admin"))],
    service: Annotated[WorkflowService, Depends(get_workflow_service)],
    body: Annotated[RejectWorkflowRunRequest | None, Body()] = None,
) -> WorkflowActionResponse:
    """Reject an AWAITING_APPROVAL workflow run without executing webhooks (admin only)."""
    return await service.reject_run(ctx, run_id, reason=body.reason if body else None)
