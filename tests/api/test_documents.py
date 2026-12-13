"""Integration tests for tenant-scoped document upload, list, detail, and delete API."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.adapters.storage import LocalFilesystemStorageAdapter
from apps.api.core.config import Settings
from apps.api.db.session import get_db_session
from apps.api.main import create_app
from apps.api.models.audit_log import AuditLog
from apps.api.models.document import Document
from apps.api.models.ingestion_job import IngestionJob
from apps.api.routers.documents import get_queue_dep, get_storage_dep
from apps.api.schemas.documents import IngestDocumentPayload

_TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-bytes-long"


class FakeQueueAdapter:
    """In-memory QueueAdapter recording enqueued IngestDocumentPayload jobs."""

    def __init__(self) -> None:
        self.enqueued: list[IngestDocumentPayload] = []

    async def enqueue_ingest_document(self, payload: IngestDocumentPayload) -> str | None:
        self.enqueued.append(payload)
        return str(payload.job_id)


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        APP_ENV="test",
        LOG_LEVEL="INFO",
        JWT_SECRET_KEY=SecretStr(_TEST_JWT_SECRET),
        JWT_ALGORITHM="HS256",
        JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15,
        JWT_REFRESH_TOKEN_EXPIRE_DAYS=7,
        STORAGE_BACKEND="local",
        LOCAL_STORAGE_PATH=str(tmp_path),
    )


def _make_test_app(
    db_session: AsyncSession,
    *,
    storage: LocalFilesystemStorageAdapter,
    queue: FakeQueueAdapter,
    settings: Settings,
) -> FastAPI:
    app = create_app(settings)

    async def _override_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_storage_dep] = lambda: storage
    app.dependency_overrides[get_queue_dep] = lambda: queue
    return app


async def _register_tenant(
    client: AsyncClient,
    *,
    email: str,
    tenant_name: str,
    full_name: str = "Tenant Admin",
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "full_name": full_name,
            "tenant_name": tenant_name,
        },
    )
    assert resp.status_code == 201
    data: dict[str, str] = resp.json()
    return data


async def _invite_and_login(
    client: AsyncClient,
    *,
    admin_token: str,
    email: str,
    role: str,
    tenant_slug: str,
) -> dict[str, str]:
    invite = await client.post(
        "/api/v1/tenants/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "email": email,
            "full_name": f"User {role}",
            "password": "StrongPassword123!",
            "role": role,
        },
    )
    assert invite.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "tenant_slug": tenant_slug,
        },
    )
    assert login.status_code == 200
    data: dict[str, str] = login.json()
    return data


async def test_upload_document_persists_stores_and_enqueues_job(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Upload returns 202, persists Document + PENDING IngestionJob, stores bytes, and enqueues."""
    settings = _test_settings(tmp_path)
    storage = LocalFilesystemStorageAdapter(tmp_path)
    queue = FakeQueueAdapter()
    app = _make_test_app(db_session, storage=storage, queue=queue, settings=settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reg = await _register_tenant(
            client,
            email=f"admin-{uuid.uuid4().hex[:8]}@alpha.io",
            tenant_name=f"Alpha-{uuid.uuid4().hex[:6]}",
        )
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        content = b"%PDF-1.4 sample policy document content"
        expected_sha = hashlib.sha256(content).hexdigest()

        resp = await client.post(
            "/api/v1/documents",
            headers=headers,
            files={"file": ("policy.pdf", content, "application/pdf")},
            data={"title": "Security Policy"},
        )
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "PENDING"
        assert body["duplicate"] is False
        doc_id = uuid.UUID(body["document_id"])
        job_id = uuid.UUID(body["job_id"])
        tenant_id = uuid.UUID(reg["tenant_id"])

        # Verify DB rows
        doc = (
            await db_session.execute(select(Document).where(Document.id == doc_id))
        ).scalar_one()
        assert doc.tenant_id == tenant_id
        assert doc.title == "Security Policy"
        assert doc.filename == "policy.pdf"
        assert doc.content_type == "application/pdf"
        assert doc.size_bytes == len(content)
        assert doc.file_sha256 == expected_sha
        assert doc.storage_key == f"tenants/{tenant_id}/documents/{doc_id}/policy.pdf"
        assert doc.status == "PENDING"

        job = (
            await db_session.execute(select(IngestionJob).where(IngestionJob.id == job_id))
        ).scalar_one()
        assert job.tenant_id == tenant_id
        assert job.document_id == doc_id
        assert job.status == "PENDING"
        assert job.idempotency_key == f"sha256:{tenant_id}:{expected_sha}"

        # Verify stored object bytes
        stored = await storage.get_bytes(tenant_id, doc.storage_key)
        assert stored == content

        # Verify ARQ enqueue payload
        assert len(queue.enqueued) == 1
        enqueued = queue.enqueued[0]
        assert enqueued.tenant_id == tenant_id
        assert enqueued.document_id == doc_id
        assert enqueued.job_id == job_id
        assert enqueued.storage_key == doc.storage_key
        assert enqueued.idempotency_key == job.idempotency_key


async def test_duplicate_sha256_is_idempotent_within_tenant_and_isolated_across_tenants(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Re-uploading identical bytes in same tenant returns existing job; other tenant works."""
    settings = _test_settings(tmp_path)
    storage = LocalFilesystemStorageAdapter(tmp_path)
    queue = FakeQueueAdapter()
    app = _make_test_app(db_session, storage=storage, queue=queue, settings=settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        tenant_a = await _register_tenant(
            client,
            email=f"a-{uuid.uuid4().hex[:8]}@alpha.io",
            tenant_name=f"Alpha-{uuid.uuid4().hex[:6]}",
        )
        tenant_b = await _register_tenant(
            client,
            email=f"b-{uuid.uuid4().hex[:8]}@beta.io",
            tenant_name=f"Beta-{uuid.uuid4().hex[:6]}",
        )
        content = b"# Knowledge Base\n\nData retention is 90 days.\n"

        first = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {tenant_a['access_token']}"},
            files={"file": ("retention.md", content, "text/markdown; charset=utf-8")},
        )
        assert first.status_code == 202
        first_body = first.json()
        assert first_body["duplicate"] is False

        # Duplicate upload in Tenant A
        dup = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {tenant_a['access_token']}"},
            files={"file": ("retention-copy.md", content, "text/markdown")},
        )
        assert dup.status_code == 202
        dup_body = dup.json()
        assert dup_body["duplicate"] is True
        assert dup_body["document_id"] == first_body["document_id"]
        assert dup_body["job_id"] == first_body["job_id"]
        assert len(queue.enqueued) == 1

        # Same bytes uploaded by Tenant B should create a separate document & job
        other = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {tenant_b['access_token']}"},
            files={"file": ("retention.md", content, "text/plain")},
        )
        assert other.status_code == 202
        other_body = other.json()
        assert other_body["duplicate"] is False
        assert other_body["document_id"] != first_body["document_id"]
        assert len(queue.enqueued) == 2


async def test_upload_rejects_oversized_empty_and_disallowed_types(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Reject >25MB (413), empty file (400), bad extension (400), and bad MIME (400)."""
    settings = _test_settings(tmp_path)
    storage = LocalFilesystemStorageAdapter(tmp_path)
    queue = FakeQueueAdapter()
    app = _make_test_app(db_session, storage=storage, queue=queue, settings=settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reg = await _register_tenant(
            client,
            email=f"val-{uuid.uuid4().hex[:8]}@alpha.io",
            tenant_name=f"Val-{uuid.uuid4().hex[:6]}",
        )
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Disallowed extension
        bad_ext = await client.post(
            "/api/v1/documents",
            headers=headers,
            files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
        )
        assert bad_ext.status_code == 400

        # Allowed extension with disallowed MIME
        bad_mime = await client.post(
            "/api/v1/documents",
            headers=headers,
            files={"file": ("fake.pdf", b"not-a-pdf", "image/png")},
        )
        assert bad_mime.status_code == 400

        # Empty file
        empty_resp = await client.post(
            "/api/v1/documents",
            headers=headers,
            files={"file": ("empty.txt", b"", "text/plain")},
        )
        assert empty_resp.status_code == 400

        # Oversized (> 25 MB)
        oversized = b"a" * (25 * 1024 * 1024 + 1)
        too_large = await client.post(
            "/api/v1/documents",
            headers=headers,
            files={"file": ("huge.txt", oversized, "text/plain")},
        )
        assert too_large.status_code == 413
        assert len(queue.enqueued) == 0


async def test_list_pagination_status_filter_detail_and_delete_cleanup(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """List supports pagination/status filter; detail returns latest_job; delete cleans up."""
    settings = _test_settings(tmp_path)
    storage = LocalFilesystemStorageAdapter(tmp_path)
    queue = FakeQueueAdapter()
    app = _make_test_app(db_session, storage=storage, queue=queue, settings=settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reg = await _register_tenant(
            client,
            email=f"ops-{uuid.uuid4().hex[:8]}@alpha.io",
            tenant_name=f"Ops-{uuid.uuid4().hex[:6]}",
        )
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        tenant_id = uuid.UUID(reg["tenant_id"])

        doc_ids: list[str] = []
        for idx in range(3):
            resp = await client.post(
                "/api/v1/documents",
                headers=headers,
                files={"file": (f"doc-{idx}.txt", f"Body {idx}".encode(), "text/plain")},
            )
            assert resp.status_code == 202
            doc_ids.append(resp.json()["document_id"])

        # Pagination
        page1 = await client.get("/api/v1/documents?limit=2&offset=0", headers=headers)
        assert page1.status_code == 200
        p1_data = page1.json()
        assert p1_data["total"] == 3
        assert len(p1_data["items"]) == 2

        page2 = await client.get("/api/v1/documents?limit=2&offset=2", headers=headers)
        assert page2.status_code == 200
        assert len(page2.json()["items"]) == 1

        # Status filter
        completed_list = await client.get(
            "/api/v1/documents?status=COMPLETED",
            headers=headers,
        )
        assert completed_list.status_code == 200
        assert completed_list.json()["total"] == 0

        pending_list = await client.get("/api/v1/documents?status=PENDING", headers=headers)
        assert pending_list.status_code == 200
        assert pending_list.json()["total"] == 3

        # Detail
        target_id = doc_ids[0]
        detail = await client.get(f"/api/v1/documents/{target_id}", headers=headers)
        assert detail.status_code == 200
        detail_body = detail.json()
        assert detail_body["id"] == target_id
        assert detail_body["latest_job"] is not None
        assert detail_body["latest_job"]["status"] == "PENDING"
        storage_key = detail_body["storage_key"]
        assert await storage.exists(tenant_id, storage_key)

        # Delete
        deleted = await client.delete(f"/api/v1/documents/{target_id}", headers=headers)
        assert deleted.status_code == 204
        assert not await storage.exists(tenant_id, storage_key)

        # Verify 404 after delete and audit log recorded
        after_delete = await client.get(f"/api/v1/documents/{target_id}", headers=headers)
        assert after_delete.status_code == 404

        audit_row = (
            await db_session.execute(
                select(AuditLog).where(
                    AuditLog.tenant_id == tenant_id,
                    AuditLog.action == "document_deleted",
                    AuditLog.resource_id == uuid.UUID(target_id),
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None


async def test_rbac_and_cross_tenant_isolation_negative_matrix(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Viewers cannot upload/delete (403); Tenant B cannot view/list/delete Tenant A docs (404)."""
    settings = _test_settings(tmp_path)
    storage = LocalFilesystemStorageAdapter(tmp_path)
    queue = FakeQueueAdapter()
    app = _make_test_app(db_session, storage=storage, queue=queue, settings=settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        slug_a = f"tenant-a-{uuid.uuid4().hex[:6]}"
        admin_a = await _register_tenant(
            client,
            email=f"admin-a-{uuid.uuid4().hex[:8]}@a.io",
            tenant_name=slug_a,
        )
        member_a = await _invite_and_login(
            client,
            admin_token=admin_a["access_token"],
            email=f"member-a-{uuid.uuid4().hex[:8]}@a.io",
            role="member",
            tenant_slug=slug_a,
        )
        viewer_a = await _invite_and_login(
            client,
            admin_token=admin_a["access_token"],
            email=f"viewer-a-{uuid.uuid4().hex[:8]}@a.io",
            role="viewer",
            tenant_slug=slug_a,
        )
        admin_b = await _register_tenant(
            client,
            email=f"admin-b-{uuid.uuid4().hex[:8]}@b.io",
            tenant_name=f"Tenant-B-{uuid.uuid4().hex[:6]}",
        )

        # Member can upload
        upload_resp = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {member_a['access_token']}"},
            files={"file": ("handbook.txt", b"Welcome to Tenant A", "text/plain")},
        )
        assert upload_resp.status_code == 202
        doc_a_id = upload_resp.json()["document_id"]

        # Viewer cannot upload (403) or delete (403)
        viewer_upload = await client.post(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {viewer_a['access_token']}"},
            files={"file": ("forbidden.txt", b"No access", "text/plain")},
        )
        assert viewer_upload.status_code == 403

        viewer_delete = await client.delete(
            f"/api/v1/documents/{doc_a_id}",
            headers={"Authorization": f"Bearer {viewer_a['access_token']}"},
        )
        assert viewer_delete.status_code == 403

        # Viewer CAN list and read detail (200)
        viewer_list = await client.get(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {viewer_a['access_token']}"},
        )
        assert viewer_list.status_code == 200
        assert viewer_list.json()["total"] == 1

        viewer_detail = await client.get(
            f"/api/v1/documents/{doc_a_id}",
            headers={"Authorization": f"Bearer {viewer_a['access_token']}"},
        )
        assert viewer_detail.status_code == 200

        # Cross-tenant negative tests: Tenant B cannot see, get, or delete Tenant A's document
        b_list = await client.get(
            "/api/v1/documents",
            headers={"Authorization": f"Bearer {admin_b['access_token']}"},
        )
        assert b_list.status_code == 200
        assert b_list.json()["total"] == 0

        b_detail = await client.get(
            f"/api/v1/documents/{doc_a_id}",
            headers={"Authorization": f"Bearer {admin_b['access_token']}"},
        )
        assert b_detail.status_code == 404

        b_delete = await client.delete(
            f"/api/v1/documents/{doc_a_id}",
            headers={"Authorization": f"Bearer {admin_b['access_token']}"},
        )
        assert b_delete.status_code == 404
