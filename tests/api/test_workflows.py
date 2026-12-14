"""API integration tests for /api/v1/workflows/runs, RBAC, approval flow, and tenant isolation."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.core.security import create_access_token
from apps.api.db.session import get_db_session
from apps.api.main import create_app
from apps.api.models.audit_log import AuditLog
from apps.api.models.membership import Membership
from apps.api.models.tenant import Tenant
from apps.api.models.user import User
from apps.api.repositories.workflow_repo import WorkflowRepository
from apps.api.routers.workflows import get_workflow_queue_adapter
from apps.api.schemas.documents import IngestDocumentPayload
from apps.api.schemas.workflows import RunWorkflowPayload


class _FakeQueueAdapter:
    def __init__(self) -> None:
        self.run_jobs: list[RunWorkflowPayload] = []
        self.resume_jobs: list[RunWorkflowPayload] = []

    async def enqueue_ingest_document(self, payload: IngestDocumentPayload) -> str | None:
        _ = payload
        return "ingest-job"

    async def enqueue_run_workflow(self, payload: RunWorkflowPayload) -> str | None:
        self.run_jobs.append(payload)
        return f"workflow:{payload.run_id}"

    async def enqueue_resume_workflow(self, payload: RunWorkflowPayload) -> str | None:
        self.resume_jobs.append(payload)
        return f"workflow-resume:{payload.run_id}"


async def _seed_tenant_users(
    db_session: AsyncSession,
    slug_prefix: str,
) -> dict[str, Any]:
    tenant = Tenant(name=f"Tenant {slug_prefix}", slug=f"{slug_prefix}-{uuid.uuid4().hex[:6]}")
    admin_user = User(
        email=f"admin-{slug_prefix}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        full_name="Admin User",
    )
    member_user = User(
        email=f"member-{slug_prefix}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        full_name="Member User",
    )
    viewer_user = User(
        email=f"viewer-{slug_prefix}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        full_name="Viewer User",
    )
    db_session.add_all([tenant, admin_user, member_user, viewer_user])
    await db_session.flush()

    db_session.add_all(
        [
            Membership(tenant_id=tenant.id, user_id=admin_user.id, role="admin"),
            Membership(tenant_id=tenant.id, user_id=member_user.id, role="member"),
            Membership(tenant_id=tenant.id, user_id=viewer_user.id, role="viewer"),
        ]
    )
    await db_session.flush()

    return {
        "tenant": tenant,
        "admin": admin_user,
        "member": member_user,
        "viewer": viewer_user,
        "admin_token": create_access_token(
            user_id=admin_user.id,
            tenant_id=tenant.id,
            role="admin",
        ),
        "member_token": create_access_token(
            user_id=member_user.id,
            tenant_id=tenant.id,
            role="member",
        ),
        "viewer_token": create_access_token(
            user_id=viewer_user.id,
            tenant_id=tenant.id,
            role="viewer",
        ),
    }


def _make_test_app(db_session: AsyncSession, queue: _FakeQueueAdapter) -> Any:
    app = create_app()

    async def _override_db() -> Any:
        yield db_session

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_workflow_queue_adapter] = lambda: queue
    return app


@pytest.mark.asyncio
async def test_trigger_list_get_and_audit_workflows(db_session: AsyncSession) -> None:
    seed = await _seed_tenant_users(db_session, "wf-a")
    queue = _FakeQueueAdapter()
    app = _make_test_app(db_session, queue)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Viewer cannot trigger a workflow
        viewer_resp = await client.post(
            "/api/v1/workflows/runs",
            headers={"Authorization": f"Bearer {seed['viewer_token']}"},
            json={
                "workflow_type": "policy_triage",
                "idempotency_key": "key-viewer",
                "input_payload": {"subject": "Test", "submission_text": "Check policy"},
            },
        )
        assert viewer_resp.status_code == 403

        # Member triggers policy_triage
        pt_resp = await client.post(
            "/api/v1/workflows/runs",
            headers={"Authorization": f"Bearer {seed['member_token']}"},
            json={
                "workflow_type": "policy_triage",
                "idempotency_key": "key-pt-1",
                "input_payload": {"subject": "Vendor", "submission_text": "We store data in EU."},
            },
        )
        assert pt_resp.status_code == 202, pt_resp.text
        pt_data = pt_resp.json()
        assert pt_data["status"] == "PENDING"

        # Member triggers knowledge_to_action
        kta_resp = await client.post(
            "/api/v1/workflows/runs",
            headers={"Authorization": f"Bearer {seed['member_token']}"},
            json={
                "workflow_type": "knowledge_to_action",
                "idempotency_key": "key-kta-1",
                "input_payload": {
                    "goal": "Notify security channel",
                    "target_webhook_url": "https://hooks.example.com/sec",
                    "urgency": "high",
                },
            },
        )
        assert kta_resp.status_code == 202
        assert len(queue.run_jobs) == 2

        # Viewer can list and inspect runs
        list_resp = await client.get(
            "/api/v1/workflows/runs",
            headers={"Authorization": f"Bearer {seed['viewer_token']}"},
        )
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 2

        detail_resp = await client.get(
            f"/api/v1/workflows/runs/{pt_data['run_id']}",
            headers={"Authorization": f"Bearer {seed['viewer_token']}"},
        )
        assert detail_resp.status_code == 200
        assert detail_resp.json()["id"] == pt_data["run_id"]
        assert detail_resp.json()["steps"] == []

    # Verify audit_logs created
    audit_stmt = select(AuditLog).where(AuditLog.tenant_id == seed["tenant"].id)
    audits = (await db_session.execute(audit_stmt)).scalars().all()
    assert len(audits) == 2
    assert all(a.action == "WORKFLOW_TRIGGERED" for a in audits)


@pytest.mark.asyncio
async def test_approve_reject_rbac_conflicts_and_cross_tenant_isolation(
    db_session: AsyncSession,
) -> None:
    tenant_a = await _seed_tenant_users(db_session, "wf-iso-a")
    tenant_b = await _seed_tenant_users(db_session, "wf-iso-b")
    queue = _FakeQueueAdapter()
    app = _make_test_app(db_session, queue)

    repo = WorkflowRepository(db_session)
    run_awaiting_1 = await repo.create_run(
        tenant_id=tenant_a["tenant"].id,
        triggered_by=tenant_a["member"].id,
        workflow_type="knowledge_to_action",
        idempotency_key="kta-await-1",
        input_payload={
            "goal": "Send alert",
            "target_webhook_url": "https://hooks.example.com/alert",
            "urgency": "medium",
        },
        max_steps=6,
    )
    await repo.mark_run_awaiting_approval(
        tenant_id=tenant_a["tenant"].id,
        run_id=run_awaiting_1.id,
        pending_action_payload={"webhook_url": "https://hooks.example.com/alert", "payload": {}},
    )

    run_awaiting_2 = await repo.create_run(
        tenant_id=tenant_a["tenant"].id,
        triggered_by=tenant_a["member"].id,
        workflow_type="knowledge_to_action",
        idempotency_key="kta-await-2",
        input_payload={
            "goal": "Send alert 2",
            "target_webhook_url": "https://hooks.example.com/alert2",
            "urgency": "low",
        },
        max_steps=6,
    )
    await repo.mark_run_awaiting_approval(
        tenant_id=tenant_a["tenant"].id,
        run_id=run_awaiting_2.id,
        pending_action_payload={"webhook_url": "https://hooks.example.com/alert2", "payload": {}},
    )

    run_pending = await repo.create_run(
        tenant_id=tenant_a["tenant"].id,
        triggered_by=tenant_a["member"].id,
        workflow_type="policy_triage",
        idempotency_key="pt-pending-1",
        input_payload={"subject": "S", "submission_text": "T"},
        max_steps=6,
    )
    await db_session.flush()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Member and Viewer get 403 on approve/reject
        for token in (tenant_a["member_token"], tenant_a["viewer_token"]):
            r1 = await client.post(
                f"/api/v1/workflows/runs/{run_awaiting_1.id}/approve",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r1.status_code == 403
            r2 = await client.post(
                f"/api/v1/workflows/runs/{run_awaiting_1.id}/reject",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r2.status_code == 403

        # Cross-tenant admin gets 404 on get, approve, and reject
        for method, path in (
            ("GET", f"/api/v1/workflows/runs/{run_awaiting_1.id}"),
            ("POST", f"/api/v1/workflows/runs/{run_awaiting_1.id}/approve"),
            ("POST", f"/api/v1/workflows/runs/{run_awaiting_1.id}/reject"),
        ):
            iso_resp = await client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {tenant_b['admin_token']}"},
            )
            assert iso_resp.status_code == 404

        # State conflict: approving or rejecting a PENDING run returns 409
        conflict_app = await client.post(
            f"/api/v1/workflows/runs/{run_pending.id}/approve",
            headers={"Authorization": f"Bearer {tenant_a['admin_token']}"},
        )
        assert conflict_app.status_code == 409

        conflict_rej = await client.post(
            f"/api/v1/workflows/runs/{run_pending.id}/reject",
            headers={"Authorization": f"Bearer {tenant_a['admin_token']}"},
        )
        assert conflict_rej.status_code == 409

        # Admin approves run_awaiting_1 -> PROCESSING + resume_workflow_job enqueued
        app_resp = await client.post(
            f"/api/v1/workflows/runs/{run_awaiting_1.id}/approve",
            headers={"Authorization": f"Bearer {tenant_a['admin_token']}"},
            json={"note": "Looks safe"},
        )
        assert app_resp.status_code == 200
        assert app_resp.json()["status"] == "PROCESSING"
        assert len(queue.resume_jobs) == 1
        assert queue.resume_jobs[0].run_id == run_awaiting_1.id
        assert queue.resume_jobs[0].resume_from_approval is True

        # Admin rejects run_awaiting_2 -> REJECTED
        rej_resp = await client.post(
            f"/api/v1/workflows/runs/{run_awaiting_2.id}/reject",
            headers={"Authorization": f"Bearer {tenant_a['admin_token']}"},
            json={"reason": "Not authorized"},
        )
        assert rej_resp.status_code == 200
        assert rej_resp.json()["status"] == "REJECTED"

        # Status filter returns only matching tenant A runs; tenant B list is isolated
        filtered_resp = await client.get(
            "/api/v1/workflows/runs?status=REJECTED",
            headers={"Authorization": f"Bearer {tenant_a['admin_token']}"},
        )
        assert filtered_resp.status_code == 200
        assert filtered_resp.json()["total"] == 1
        assert filtered_resp.json()["items"][0]["id"] == str(run_awaiting_2.id)

        tenant_b_list = await client.get(
            "/api/v1/workflows/runs",
            headers={"Authorization": f"Bearer {tenant_b['admin_token']}"},
        )
        assert tenant_b_list.status_code == 200
        assert tenant_b_list.json()["total"] == 0

        # Structured error payload contract on 409/404
        conflict_body = conflict_app.json()
        assert "error_code" in conflict_body
        assert "message" in conflict_body
        assert "request_id" in conflict_body
