"""ARQ background job handlers for executing and resuming bounded agent workflows."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.embeddings import get_embedding_provider
from apps.api.adapters.llm import get_llm_provider
from apps.api.core.config import get_settings
from apps.api.core.exceptions import AppError
from apps.api.core.logging import clear_log_context, get_logger, redact_string, set_log_context
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.api.schemas.workflows import RunWorkflowPayload
from apps.worker.workflows.knowledge_to_action import (
    resume_knowledge_to_action,
    run_knowledge_to_action,
)
from apps.worker.workflows.policy_triage import run_policy_triage_workflow
from apps.worker.workflows.runner import WorkflowHaltedError

logger = get_logger(__name__)


async def _persist_workflow_failure(
    session: AsyncSession,
    repo: WorkflowRepository,
    *,
    tenant_id: UUID,
    run_id: UUID,
    error_code: str,
    error_message: str,
) -> dict[str, Any]:
    """Commit FAILED status on workflow_runs while preserving flushed workflow_steps telemetry."""
    safe_message = redact_string(error_message or error_code)
    try:
        current_run = await repo.get_run(tenant_id=tenant_id, run_id=run_id)
        if current_run is not None and current_run.status != "FAILED":
            await repo.mark_run_failed(
                tenant_id,
                run_id,
                error_code=error_code,
                error_message=safe_message,
            )
        await session.commit()
    except Exception:
        await session.rollback()
        await repo.mark_run_failed(
            tenant_id,
            run_id,
            error_code=error_code,
            error_message=safe_message,
        )
        await session.commit()

    return {
        "status": "FAILED",
        "run_id": str(run_id),
        "error_code": error_code,
    }


async def run_workflow_job(ctx: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Execute a newly triggered workflow_run (policy_triage or knowledge_to_action)."""
    parsed = RunWorkflowPayload.model_validate(payload)
    settings = ctx.get("settings") or get_settings()
    session_factory = ctx["session_factory"]
    llm_provider = ctx.get("llm_provider") or get_llm_provider(settings)
    embedding_provider = ctx.get("embedding_provider") or get_embedding_provider(settings)

    set_log_context(tenant_id=str(parsed.tenant_id), job_id=str(parsed.run_id))

    try:
        async with session_factory() as session:
            repo = WorkflowRepository(session)
            run = await repo.get_run(tenant_id=parsed.tenant_id, run_id=parsed.run_id)
            if run is None:
                logger.warning(
                    "workflow_job_run_not_found",
                    extra={"event": "workflow_job_run_not_found"},
                )
                return {"status": "NOT_FOUND"}

            try:
                if parsed.workflow_type == "policy_triage":
                    report = await run_policy_triage_workflow(
                        session,
                        tenant_id=parsed.tenant_id,
                        run_id=parsed.run_id,
                        actor_user_id=run.triggered_by,
                        llm_provider=llm_provider,
                        embedding_provider=embedding_provider,
                        max_steps=run.max_steps,
                    )
                    result: dict[str, Any] = report.model_dump(mode="json")
                else:
                    result = await run_knowledge_to_action(
                        session=session,
                        tenant_id=parsed.tenant_id,
                        run_id=parsed.run_id,
                        user_id=run.triggered_by,
                        input_payload=run.input_payload,
                        llm_provider=llm_provider,
                        embedding_provider=embedding_provider,
                        max_steps=run.max_steps,
                    )

                await session.commit()
                return result
            except WorkflowHaltedError as exc:
                logger.warning(
                    "workflow_job_halted",
                    extra={
                        "event": "workflow_job_halted",
                        "workflow_type": parsed.workflow_type,
                        "error_code": exc.error_code,
                    },
                )
                return await _persist_workflow_failure(
                    session,
                    repo,
                    tenant_id=parsed.tenant_id,
                    run_id=parsed.run_id,
                    error_code=exc.error_code,
                    error_message=exc.message,
                )
            except Exception as exc:
                error_code = (
                    exc.error_code if isinstance(exc, AppError) else "WORKFLOW_EXECUTION_ERROR"
                )
                error_message = (
                    exc.message
                    if isinstance(exc, AppError)
                    else (str(exc) or exc.__class__.__name__)
                )
                logger.error(
                    "workflow_job_failed",
                    extra={
                        "event": "workflow_job_failed",
                        "workflow_type": parsed.workflow_type,
                        "error_code": error_code,
                    },
                )
                return await _persist_workflow_failure(
                    session,
                    repo,
                    tenant_id=parsed.tenant_id,
                    run_id=parsed.run_id,
                    error_code=error_code,
                    error_message=error_message,
                )
    finally:
        clear_log_context()


async def resume_workflow_job(ctx: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Resume an admin-approved knowledge_to_action workflow run."""
    parsed = RunWorkflowPayload.model_validate(payload)
    session_factory = ctx["session_factory"]
    set_log_context(tenant_id=str(parsed.tenant_id), job_id=str(parsed.run_id))

    try:
        async with session_factory() as session:
            repo = WorkflowRepository(session)
            run = await repo.get_run(tenant_id=parsed.tenant_id, run_id=parsed.run_id)
            if run is None:
                logger.warning(
                    "workflow_resume_run_not_found",
                    extra={"event": "workflow_resume_run_not_found"},
                )
                return {"status": "NOT_FOUND"}

            user_id: UUID | None = run.approved_by or run.triggered_by
            try:
                result = await resume_knowledge_to_action(
                    session=session,
                    tenant_id=parsed.tenant_id,
                    run_id=parsed.run_id,
                    user_id=user_id,
                )
                await session.commit()
                return result
            except WorkflowHaltedError as exc:
                logger.warning(
                    "workflow_resume_halted",
                    extra={
                        "event": "workflow_resume_halted",
                        "workflow_type": parsed.workflow_type,
                        "error_code": exc.error_code,
                    },
                )
                return await _persist_workflow_failure(
                    session,
                    repo,
                    tenant_id=parsed.tenant_id,
                    run_id=parsed.run_id,
                    error_code=exc.error_code,
                    error_message=exc.message,
                )
            except Exception as exc:
                error_code = (
                    exc.error_code if isinstance(exc, AppError) else "WORKFLOW_EXECUTION_ERROR"
                )
                error_message = (
                    exc.message
                    if isinstance(exc, AppError)
                    else (str(exc) or exc.__class__.__name__)
                )
                logger.error(
                    "workflow_resume_failed",
                    extra={
                        "event": "workflow_resume_failed",
                        "workflow_type": parsed.workflow_type,
                        "error_code": error_code,
                    },
                )
                return await _persist_workflow_failure(
                    session,
                    repo,
                    tenant_id=parsed.tenant_id,
                    run_id=parsed.run_id,
                    error_code=error_code,
                    error_message=error_message,
                )
    finally:
        clear_log_context()
