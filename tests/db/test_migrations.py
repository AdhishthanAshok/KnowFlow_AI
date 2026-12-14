"""Integration tests for Alembic migrations, pgvector/tsvector indexes, and DB invariants."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.models import (
    AuditLog,
    Document,
    DocumentChunk,
    IngestionJob,
    Membership,
    Tenant,
    User,
    WorkflowRun,
    WorkflowStep,
)
from tests.conftest import make_alembic_config

ALL_TABLES = {
    "tenants",
    "users",
    "memberships",
    "documents",
    "ingestion_jobs",
    "document_chunks",
    "workflow_runs",
    "workflow_steps",
    "audit_logs",
    "chat_threads",
    "chat_messages",
}

TENANT_OWNED_TABLES = (
    "memberships",
    "documents",
    "ingestion_jobs",
    "document_chunks",
    "workflow_runs",
    "workflow_steps",
    "audit_logs",
    "chat_threads",
    "chat_messages",
)


def test_alembic_upgrade_and_downgrade_roundtrip(migrated_test_db: str) -> None:
    """Alembic downgrade base -> upgrade head executes cleanly on Postgres 16 + pgvector."""
    cfg = make_alembic_config(migrated_test_db)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


async def test_schema_extensions_tables_indexes_and_tenant_invariants(
    db_session: AsyncSession,
) -> None:
    """Verify extensions, all 9 tables, tenant_id FKs/indexes, HNSW, and GIN indexes."""
    ext_rows = await db_session.execute(
        text("SELECT extname FROM pg_extension WHERE extname IN ('pgcrypto', 'vector')")
    )
    extensions = {row[0] for row in ext_rows.fetchall()}
    assert extensions == {"pgcrypto", "vector"}

    table_rows = await db_session.execute(
        text(
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
        )
    )
    tables = {row[0] for row in table_rows.fetchall()}
    assert tables == ALL_TABLES

    for table_name in TENANT_OWNED_TABLES:
        col_res = await db_session.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'public' "
                "AND table_name = :table_name AND column_name = 'tenant_id'"
            ),
            {"table_name": table_name},
        )
        is_nullable = col_res.scalar_one()
        assert is_nullable == "NO", f"{table_name}.tenant_id must be NOT NULL"

        fk_res = await db_session.execute(
            text(
                "SELECT c.confdeltype "
                "FROM pg_constraint c "
                "JOIN pg_class t ON c.conrelid = t.oid "
                "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey) "
                "WHERE t.relname = :table_name AND c.contype = 'f' AND a.attname = 'tenant_id'"
            ),
            {"table_name": table_name},
        )
        del_type = fk_res.scalar_one()
        assert del_type in ("c", b"c"), f"{table_name}.tenant_id FK must use ON DELETE CASCADE"

        idx_res = await db_session.execute(
            text(
                "SELECT i.relname "
                "FROM pg_index ix "
                "JOIN pg_class t ON ix.indrelid = t.oid "
                "JOIN pg_class i ON ix.indexrelid = i.oid "
                "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ix.indkey[0] "
                "WHERE t.relname = :table_name AND a.attname = 'tenant_id'"
            ),
            {"table_name": table_name},
        )
        leading_indexes = [row[0] for row in idx_res.fetchall()]
        assert leading_indexes, f"{table_name} must have an index leading with tenant_id"

    chunk_idx_res = await db_session.execute(
        text(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'document_chunks'"
        )
    )
    chunk_indexes = {row[0]: row[1] for row in chunk_idx_res.fetchall()}
    assert "USING gin (tsv)" in chunk_indexes["ix_chunks_tsv_gin"]
    assert "USING hnsw (embedding vector_cosine_ops)" in chunk_indexes["ix_chunks_embedding_hnsw"]

    for chat_table in ("chat_threads", "chat_messages"):
        uid_nullable = (
            await db_session.execute(
                text(
                    "SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_schema = 'public' "
                    "AND table_name = :table_name AND column_name = 'user_id'"
                ),
                {"table_name": chat_table},
            )
        ).scalar_one()
        assert uid_nullable == "NO", f"{chat_table}.user_id must be NOT NULL"


async def test_orm_crud_constraints_and_cascade_isolation(db_session: AsyncSession) -> None:
    """Verify all 9 ORM models persist, enforce CHECK/UNIQUE constraints, and cascade safely."""
    tenant_a = Tenant(name="Acme Corp", slug=f"acme-{uuid.uuid4().hex[:8]}")
    tenant_b = Tenant(name="Beta Inc", slug=f"beta-{uuid.uuid4().hex[:8]}")
    user_a = User(
        email=f"alice-{uuid.uuid4().hex[:8]}@acme.test",
        password_hash="argon2-hash",
        full_name="Alice",
    )
    user_b = User(
        email=f"bob-{uuid.uuid4().hex[:8]}@beta.test",
        password_hash="argon2-hash",
        full_name="Bob",
    )
    db_session.add_all([tenant_a, tenant_b, user_a, user_b])
    await db_session.flush()

    db_session.add_all(
        [
            Membership(tenant_id=tenant_a.id, user_id=user_a.id, role="admin"),
            Membership(tenant_id=tenant_b.id, user_id=user_b.id, role="admin"),
        ]
    )

    shared_sha = "a" * 64
    doc_a = Document(
        tenant_id=tenant_a.id,
        uploaded_by=user_a.id,
        title="Policy A",
        filename="policy_a.pdf",
        content_type="application/pdf",
        size_bytes=1024,
        file_sha256=shared_sha,
        storage_key=f"tenants/{tenant_a.id}/documents/doc-a/policy_a.pdf",
        status="COMPLETED",
        chunk_count=1,
    )
    doc_b = Document(
        tenant_id=tenant_b.id,
        uploaded_by=user_b.id,
        title="Policy B",
        filename="policy_b.pdf",
        content_type="application/pdf",
        size_bytes=2048,
        file_sha256=shared_sha,
        storage_key=f"tenants/{tenant_b.id}/documents/doc-b/policy_b.pdf",
        status="PENDING",
    )
    db_session.add_all([doc_a, doc_b])
    await db_session.flush()

    job_a = IngestionJob(
        tenant_id=tenant_a.id,
        document_id=doc_a.id,
        idempotency_key="idem-job-1",
        status="COMPLETED",
        attempt_count=1,
        tokens_used=120,
        latency_ms=450,
        estimated_cost_usd=Decimal("0.000120"),
    )
    chunk_a = DocumentChunk(
        tenant_id=tenant_a.id,
        document_id=doc_a.id,
        chunk_index=0,
        content="Customer security logs are retained for 90 days.",
        token_count=9,
        chunk_metadata={"page": 1},
        embedding=[0.01] * 384,
    )
    run_a = WorkflowRun(
        tenant_id=tenant_a.id,
        triggered_by=user_a.id,
        workflow_type="knowledge_to_action",
        idempotency_key="idem-run-1",
        status="AWAITING_APPROVAL",
        max_steps=6,
        current_step=3,
        input_payload={"topic": "retention"},
        pending_action_payload={"url": "https://example.com/hook"},
    )
    db_session.add_all([job_a, chunk_a, run_a])
    await db_session.flush()

    step_a = WorkflowStep(
        tenant_id=tenant_a.id,
        run_id=run_a.id,
        step_index=0,
        step_name="plan_research",
        status="COMPLETED",
        input_data={"topic": "retention"},
        output_data={"queries": ["retention period"]},
        tokens_used=50,
        duration_ms=110,
    )
    audit_a = AuditLog(
        tenant_id=tenant_a.id,
        actor_user_id=user_a.id,
        action="workflow.created",
        resource_type="workflow_run",
        resource_id=run_a.id,
        event_metadata={"workflow_type": "knowledge_to_action"},
    )
    db_session.add_all([step_a, audit_a])
    await db_session.commit()

    # Verify generated tsvector is populated and searchable.
    tsv_match = await db_session.execute(
        text(
            "SELECT id FROM document_chunks "
            "WHERE tenant_id = :tid AND tsv @@ plainto_tsquery('english', 'retained')"
        ),
        {"tid": tenant_a.id},
    )
    assert tsv_match.scalar_one() == chunk_a.id

    # Duplicate (tenant_id, file_sha256) in the same tenant must fail.
    async with db_session.begin_nested():
        with pytest.raises(IntegrityError):
            db_session.add(
                Document(
                    tenant_id=tenant_a.id,
                    uploaded_by=user_a.id,
                    title="Dup",
                    filename="dup.pdf",
                    content_type="application/pdf",
                    size_bytes=512,
                    file_sha256=shared_sha,
                    storage_key=f"tenants/{tenant_a.id}/documents/dup/dup.pdf",
                    status="PENDING",
                )
            )
            await db_session.flush()

    # Invalid role CHECK constraint must fail.
    async with db_session.begin_nested():
        with pytest.raises(IntegrityError):
            db_session.add(Membership(tenant_id=tenant_a.id, user_id=user_b.id, role="superadmin"))
            await db_session.flush()

    # Deleting tenant_a cascades to tenant_a rows without touching tenant_b.
    await db_session.delete(tenant_a)
    await db_session.flush()

    remaining_docs = await db_session.scalar(select(func.count()).select_from(Document))
    assert remaining_docs == 1


async def test_transactional_rollback_isolation_is_clean(db_session: AsyncSession) -> None:
    """Previous test's committed savepoint was rolled back by the outer transaction."""
    tenant_count = await db_session.scalar(select(func.count()).select_from(Tenant))
    assert tenant_count == 0
