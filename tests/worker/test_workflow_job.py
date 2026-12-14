"""Worker job tests for run_workflow_job and resume_workflow_job failure persistence."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from apps.api.adapters.embeddings import LocalEmbeddingProvider
from apps.api.adapters.llm import MockLLMProvider
from apps.api.core.config import Settings
from apps.api.core.security import hash_password
from apps.api.models.audit_log import AuditLog
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.models.workflow_run import WorkflowRun
from apps.api.models.workflow_step import WorkflowStep
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.worker.jobs.workflow import resume_workflow_job, run_workflow_job


async def test_run_workflow_job_commits_failed_status_on_workflow_halted_error(
    migrated_test_db: str,
) -> None:
    """WorkflowHaltedError must commit FAILED status, error_code, and step telemetry."""
    engine = create_async_engine(migrated_test_db, poolclass=NullPool)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    run_id = uuid.uuid4()

    try:
        async with session_factory() as setup_session:
            tenant = Tenant(
                id=tenant_id,
                name="Workflow Job Test Tenant",
                slug=f"wf-job-{tenant_id.hex[:8]}",
            )
            user = User(
                id=user_id,
                email=f"wf-job-{user_id.hex[:8]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="WF Tester",
            )
            setup_session.add_all([tenant, user])
            await setup_session.flush()

            repo = WorkflowRepository(setup_session)
            await repo.create_run(
                tenant_id,
                run_id=run_id,
                triggered_by=user_id,
                workflow_type="policy_triage",
                idempotency_key=f"wf-job-{run_id.hex[:8]}",
                input_payload={
                    "subject": "Expense claim",
                    "submission_text": "Submitted $500 dinner receipt.",
                    "policy_category": "expenses",
                },
                max_steps=1,
                status="PENDING",
            )
            await setup_session.commit()

        # max_steps=1 causes step 2 (retrieve_policies) to halt with MAX_STEPS_EXCEEDED
        ctx: dict[str, Any] = {
            "session_factory": session_factory,
            "settings": Settings(APP_ENV="test", EMBEDDING_PROVIDER="local", LLM_PROVIDER="mock"),
            "llm_provider": MockLLMProvider(canned_json={"claims": ["Dinner receipt $500"]}),
            "embedding_provider": LocalEmbeddingProvider(
                dimension=384, deterministic_fallback=True
            ),
        }
        job_result = await run_workflow_job(
            ctx,
            {
                "tenant_id": str(tenant_id),
                "run_id": str(run_id),
                "workflow_type": "policy_triage",
                "resume_from_approval": False,
            },
        )
        assert job_result["status"] == "FAILED"
        assert job_result["error_code"] == "MAX_STEPS_EXCEEDED"

        # Verify in a fresh session that FAILED + error_code + step 1 telemetry were committed
        async with session_factory() as verify_session:
            verify_repo = WorkflowRepository(verify_session)
            persisted_run = await verify_repo.get_run(tenant_id, run_id)
            assert persisted_run is not None
            assert persisted_run.status == "FAILED"
            assert persisted_run.error_code == "MAX_STEPS_EXCEEDED"
            assert persisted_run.error_message is not None

            steps = (
                (
                    await verify_session.execute(
                        select(WorkflowStep)
                        .where(
                            WorkflowStep.tenant_id == tenant_id,
                            WorkflowStep.run_id == run_id,
                        )
                        .order_by(WorkflowStep.step_index.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert len(steps) == 1
            assert steps[0].step_name == "extract_claims"
            assert steps[0].status == "COMPLETED"
    finally:
        async with session_factory() as cleanup_session:
            await cleanup_session.execute(
                delete(AuditLog).where(AuditLog.tenant_id == tenant_id)
            )
            await cleanup_session.execute(
                delete(WorkflowRun).where(WorkflowRun.tenant_id == tenant_id)
            )
            await cleanup_session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await cleanup_session.execute(delete(User).where(User.id == user_id))
            await cleanup_session.commit()
        await engine.dispose()


async def test_resume_workflow_job_commits_failed_status_on_halted_error(
    migrated_test_db: str,
) -> None:
    """resume_workflow_job must commit FAILED status when resume_knowledge_to_action halts."""
    engine = create_async_engine(migrated_test_db, poolclass=NullPool)
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    run_id = uuid.uuid4()

    try:
        async with session_factory() as setup_session:
            tenant = Tenant(
                id=tenant_id,
                name="Resume Job Test Tenant",
                slug=f"wf-resume-{tenant_id.hex[:8]}",
            )
            user = User(
                id=user_id,
                email=f"wf-resume-{user_id.hex[:8]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Resume Tester",
            )
            setup_session.add_all([tenant, user])
            await setup_session.flush()

            repo = WorkflowRepository(setup_session)
            # Approved run missing pending_action_payload -> MISSING_PENDING_ACTION
            await repo.create_run(
                tenant_id,
                run_id=run_id,
                triggered_by=user_id,
                workflow_type="knowledge_to_action",
                idempotency_key=f"wf-resume-{run_id.hex[:8]}",
                input_payload={"goal": "Notify", "target_webhook_url": "https://example.com/hook"},
                max_steps=6,
                status="PROCESSING",
            )
            await setup_session.commit()

        ctx: dict[str, Any] = {"session_factory": session_factory}
        job_result = await resume_workflow_job(
            ctx,
            {
                "tenant_id": str(tenant_id),
                "run_id": str(run_id),
                "workflow_type": "knowledge_to_action",
                "resume_from_approval": True,
            },
        )
        assert job_result["status"] == "FAILED"
        assert job_result["error_code"] == "MISSING_PENDING_ACTION"

        async with session_factory() as verify_session:
            verify_repo = WorkflowRepository(verify_session)
            persisted_run = await verify_repo.get_run(tenant_id, run_id)
            assert persisted_run is not None
            assert persisted_run.status == "FAILED"
            assert persisted_run.error_code == "MISSING_PENDING_ACTION"
    finally:
        async with session_factory() as cleanup_session:
            await cleanup_session.execute(
                delete(AuditLog).where(AuditLog.tenant_id == tenant_id)
            )
            await cleanup_session.execute(
                delete(WorkflowRun).where(WorkflowRun.tenant_id == tenant_id)
            )
            await cleanup_session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await cleanup_session.execute(delete(User).where(User.id == user_id))
            await cleanup_session.commit()
        await engine.dispose()
