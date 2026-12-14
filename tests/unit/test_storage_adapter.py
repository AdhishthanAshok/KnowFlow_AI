"""Unit tests for tenant-scoped LocalFS and S3 object storage adapters."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from apps.api.adapters.storage import (
    LocalFilesystemStorageAdapter,
    S3StorageAdapter,
    StorageAdapter,
    build_storage_key,
    get_storage_adapter,
    validate_storage_key,
)
from apps.api.core.config import Settings
from apps.api.core.exceptions import StorageError, StorageKeyError, StorageNotFoundError


class FakeS3Client:
    """In-memory mock S3 client implementing S3ClientProtocol."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        self.objects[(bucket, key)] = {
            "Body": kwargs["Body"],
            "ContentType": kwargs.get("ContentType", "application/octet-stream"),
        }
        return {"ETag": '"mock-etag"'}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        item = self.objects.get((bucket, key))
        if item is None:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "The specified key does not exist."}},
                "GetObject",
            )
        return {"Body": io.BytesIO(item["Body"]), "ContentType": item["ContentType"]}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        self.objects.pop((bucket, key), None)
        return {}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        if (bucket, key) not in self.objects:
            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}},
                "HeadObject",
            )
        return {"ContentLength": len(self.objects[(bucket, key)]["Body"])}


def test_build_and_validate_storage_key() -> None:
    tenant_id = uuid4()
    doc_id = uuid4()
    key = build_storage_key(tenant_id, doc_id, "policy.pdf")
    assert key == f"tenants/{tenant_id}/documents/{doc_id}/policy.pdf"
    assert validate_storage_key(tenant_id, key) == key


@pytest.mark.parametrize(
    "bad_filename",
    [
        "",
        ".",
        "..",
        "../secret.txt",
        "nested/file.txt",
        "bad\\file.txt",
        "null\x00byte.txt",
    ],
)
def test_build_storage_key_rejects_unsafe_filenames(bad_filename: str) -> None:
    with pytest.raises(StorageKeyError):
        build_storage_key(uuid4(), uuid4(), bad_filename)


@pytest.mark.parametrize(
    "bad_key_template",
    [
        "",
        "/tenants/{tid}/documents/{did}/file.txt",
        "tenants/{tid}/documents/{did}/file.txt/",
        "tenants/{tid}/documents/{did}/../secret.txt",
        "tenants/{tid}/documents/../../etc/passwd",
        "tenants/{tid}/documents/{did}/./file.txt",
        "tenants/{tid}/documents/{did}//file.txt",
        "tenants/{tid}/documents/{did}/file\x00.txt",
        "tenants\\{tid}\\documents\\{did}\\file.txt",
        "other/{tid}/documents/{did}/file.txt",
        "tenants/{tid}/other/{did}/file.txt",
        "tenants/{tid}/documents/{did}",
        "tenants/{tid}/documents/{did}/sub/file.txt",
    ],
)
def test_validate_storage_key_rejects_traversal_and_malformed_keys(bad_key_template: str) -> None:
    tenant_id = uuid4()
    doc_id = uuid4()
    bad_key = bad_key_template.format(tid=tenant_id, did=doc_id)
    with pytest.raises(StorageKeyError):
        validate_storage_key(tenant_id, bad_key)


async def test_local_fs_round_trip_and_missing_key(tmp_path: Path) -> None:
    adapter = LocalFilesystemStorageAdapter(tmp_path)
    assert isinstance(adapter, StorageAdapter)

    tenant_id = uuid4()
    doc_id = uuid4()
    key = build_storage_key(tenant_id, doc_id, "handbook.md")
    payload = b"# KnowFlow Handbook\nConfidential policy."

    assert await adapter.exists(tenant_id, key) is False
    stored_key = await adapter.put_bytes(tenant_id, key, payload, content_type="text/markdown")
    assert stored_key == key
    assert await adapter.exists(tenant_id, key) is True
    assert await adapter.get_bytes(tenant_id, key) == payload

    expected_path = tmp_path / key
    assert expected_path.is_file()

    await adapter.delete_object(tenant_id, key)
    assert await adapter.exists(tenant_id, key) is False
    # Idempotent delete on already-missing key
    await adapter.delete_object(tenant_id, key)

    with pytest.raises(StorageNotFoundError):
        await adapter.get_bytes(tenant_id, key)


async def test_local_fs_rejects_cross_tenant_and_traversal(tmp_path: Path) -> None:
    adapter = LocalFilesystemStorageAdapter(tmp_path)
    tenant_a = uuid4()
    tenant_b = uuid4()
    doc_id = uuid4()

    tenant_b_key = build_storage_key(tenant_b, doc_id, "secret.pdf")
    await adapter.put_bytes(tenant_b, tenant_b_key, b"tenant-b-secret")

    # Tenant A cannot read, write, check, or delete Tenant B's key
    with pytest.raises(StorageKeyError):
        await adapter.get_bytes(tenant_a, tenant_b_key)
    with pytest.raises(StorageKeyError):
        await adapter.put_bytes(tenant_a, tenant_b_key, b"overwrite")
    with pytest.raises(StorageKeyError):
        await adapter.exists(tenant_a, tenant_b_key)
    with pytest.raises(StorageKeyError):
        await adapter.delete_object(tenant_a, tenant_b_key)

    # Original Tenant B object remains intact
    assert await adapter.get_bytes(tenant_b, tenant_b_key) == b"tenant-b-secret"

    # Traversal attempts are rejected before touching disk
    traversal_key = f"tenants/{tenant_a}/documents/{doc_id}/../../escape.txt"
    with pytest.raises(StorageKeyError):
        await adapter.put_bytes(tenant_a, traversal_key, b"escape")
    assert not (tmp_path / "escape.txt").exists()


async def test_local_fs_blocks_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    outside = tmp_path / "outside.txt"
    outside.write_text("do-not-read", encoding="utf-8")

    tenant_id = uuid4()
    doc_id = uuid4()
    key = build_storage_key(tenant_id, doc_id, "link.txt")
    target_parent = root / f"tenants/{tenant_id}/documents/{doc_id}"
    target_parent.mkdir(parents=True, exist_ok=True)
    (target_parent / "link.txt").symlink_to(outside)

    adapter = LocalFilesystemStorageAdapter(root)
    with pytest.raises(StorageKeyError):
        await adapter.get_bytes(tenant_id, key)


async def test_s3_adapter_round_trip_and_prefix() -> None:
    fake_client = FakeS3Client()
    adapter = S3StorageAdapter(
        bucket="knowflow-test-bucket",
        prefix="env/dev",
        region="us-east-1",
        client=fake_client,
    )
    assert isinstance(adapter, StorageAdapter)

    tenant_id = uuid4()
    doc_id = uuid4()
    key = build_storage_key(tenant_id, doc_id, "report.pdf")
    payload = b"%PDF-1.4 mock content"

    assert await adapter.exists(tenant_id, key) is False
    stored_key = await adapter.put_bytes(tenant_id, key, payload, content_type="application/pdf")
    assert stored_key == key
    assert ("knowflow-test-bucket", f"env/dev/{key}") in fake_client.objects
    assert await adapter.exists(tenant_id, key) is True
    assert await adapter.get_bytes(tenant_id, key) == payload

    await adapter.delete_object(tenant_id, key)
    assert await adapter.exists(tenant_id, key) is False

    with pytest.raises(StorageNotFoundError):
        await adapter.get_bytes(tenant_id, key)


async def test_s3_adapter_rejects_cross_tenant_and_traversal() -> None:
    fake_client = FakeS3Client()
    adapter = S3StorageAdapter(bucket="knowflow-test-bucket", client=fake_client)

    tenant_a = uuid4()
    tenant_b = uuid4()
    doc_id = uuid4()
    tenant_b_key = build_storage_key(tenant_b, doc_id, "finance.csv")

    await adapter.put_bytes(tenant_b, tenant_b_key, b"revenue,100")

    with pytest.raises(StorageKeyError):
        await adapter.get_bytes(tenant_a, tenant_b_key)
    with pytest.raises(StorageKeyError):
        await adapter.put_bytes(tenant_a, tenant_b_key, b"tamper")
    with pytest.raises(StorageKeyError):
        await adapter.delete_object(tenant_a, tenant_b_key)
    with pytest.raises(StorageKeyError):
        await adapter.exists(tenant_a, tenant_b_key)

    with pytest.raises(StorageKeyError):
        await adapter.put_bytes(
            tenant_a,
            f"tenants/{tenant_a}/documents/{doc_id}/../escape.txt",
            b"bad",
        )


async def test_s3_adapter_wraps_botocore_errors() -> None:
    class FailingS3Client(FakeS3Client):
        def put_object(self, **kwargs: Any) -> dict[str, Any]:
            raise BotoCoreError()

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            raise BotoCoreError()

        def delete_object(self, **kwargs: Any) -> dict[str, Any]:
            raise BotoCoreError()

        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            raise BotoCoreError()

    adapter = S3StorageAdapter(bucket="knowflow-test-bucket", client=FailingS3Client())
    tenant_id = uuid4()
    key = build_storage_key(tenant_id, uuid4(), "doc.txt")

    with pytest.raises(StorageError):
        await adapter.put_bytes(tenant_id, key, b"data")
    with pytest.raises(StorageError):
        await adapter.get_bytes(tenant_id, key)
    with pytest.raises(StorageError):
        await adapter.delete_object(tenant_id, key)
    with pytest.raises(StorageError):
        await adapter.exists(tenant_id, key)


def test_get_storage_adapter_factory_from_settings(tmp_path: Path) -> None:
    local_settings = Settings(
        STORAGE_BACKEND="local",
        LOCAL_STORAGE_PATH=str(tmp_path),
    )
    local_adapter = get_storage_adapter(local_settings)
    assert isinstance(local_adapter, LocalFilesystemStorageAdapter)
    assert local_adapter.root_dir == tmp_path.resolve()

    s3_settings = Settings(
        STORAGE_BACKEND="s3",
        S3_BUCKET_NAME="knowflow-prod-docs",
        S3_KEY_PREFIX="prod",
        S3_REGION="us-west-2",
        S3_ENDPOINT_URL="http://localhost:9000",
        AWS_ACCESS_KEY_ID="minioadmin",
        AWS_SECRET_ACCESS_KEY="minioadmin",
    )
    with patch("apps.api.adapters.storage.boto3.client") as mock_boto_client:
        mock_boto_client.return_value = FakeS3Client()
        s3_adapter = get_storage_adapter(s3_settings)
        assert isinstance(s3_adapter, S3StorageAdapter)
        mock_boto_client.assert_called_once_with(
            "s3",
            region_name="us-west-2",
            endpoint_url="http://localhost:9000",
            aws_access_key_id="minioadmin",
            aws_secret_access_key="minioadmin",
        )


def test_get_storage_adapter_aws_s3_iam_or_profile_resolution() -> None:
    """When AWS keys and endpoint are empty, boto3 resolves ~/.aws/credentials or IAM role."""
    aws_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND="s3",
        S3_BUCKET_NAME="knowflow-ai-docs-205286070979",
        AWS_REGION="ap-south-1",
        S3_ENDPOINT_URL="",
        AWS_ACCESS_KEY_ID="",
        AWS_SECRET_ACCESS_KEY="",
    )
    assert aws_settings.effective_s3_region == "ap-south-1"

    with patch("apps.api.adapters.storage.boto3.client") as mock_boto_client:
        mock_boto_client.return_value = FakeS3Client()
        adapter = get_storage_adapter(aws_settings)
        assert isinstance(adapter, S3StorageAdapter)
        mock_boto_client.assert_called_once_with("s3", region_name="ap-south-1")

    default_region_settings = Settings(
        _env_file=None,
        STORAGE_BACKEND="s3",
        S3_BUCKET_NAME="knowflow-ai-docs-205286070979",
        AWS_DEFAULT_REGION="ap-south-1",
    )
    assert default_region_settings.effective_s3_region == "ap-south-1"


async def test_s3_adapter_handles_client_errors_and_empty_bucket() -> None:
    with pytest.raises(StorageError):
        S3StorageAdapter(bucket="   ", client=FakeS3Client())

    class AccessDeniedS3Client(FakeS3Client):
        def put_object(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "PutObject")

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "GetObject")

        def delete_object(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "DeleteObject"
            )

        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject")

    adapter = S3StorageAdapter(
        bucket="knowflow-ai-docs-205286070979",
        client=AccessDeniedS3Client(),
    )
    tenant_id = uuid4()
    key = build_storage_key(tenant_id, uuid4(), "policy.pdf")

    with pytest.raises(StorageError):
        await adapter.put_bytes(tenant_id, key, b"data")
    with pytest.raises(StorageError):
        await adapter.get_bytes(tenant_id, key)
    with pytest.raises(StorageError):
        await adapter.delete_object(tenant_id, key)
    with pytest.raises(StorageError):
        await adapter.exists(tenant_id, key)
