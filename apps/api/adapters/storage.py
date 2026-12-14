"""Tenant-scoped object storage adapter for LocalFS and AWS S3 / MinIO."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import StorageError, StorageKeyError, StorageNotFoundError
from apps.api.core.logging import get_logger

logger = get_logger(__name__)

_NOT_FOUND_S3_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


def build_storage_key(tenant_id: UUID, document_id: UUID, filename: str) -> str:
    """Build and validate a canonical tenant-scoped document storage key."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise StorageKeyError("Filename contains invalid path characters.")
    if filename in {".", ".."}:
        raise StorageKeyError("Filename cannot be a relative path segment.")
    key = f"tenants/{tenant_id}/documents/{document_id}/{filename}"
    return validate_storage_key(tenant_id, key)


def validate_storage_key(tenant_id: UUID, key: str) -> str:
    """Validate that a storage key is safe and strictly scoped to the given tenant_id.

    Required format: ``tenants/{tenant_id}/documents/{document_id}/{filename}``.
    """
    if not isinstance(key, str) or not key:
        raise StorageKeyError("Storage key must be a non-empty string.")
    if "\x00" in key or "\\" in key:
        raise StorageKeyError("Storage key contains illegal characters.")
    if key.startswith("/") or key.endswith("/"):
        raise StorageKeyError("Storage key must not start or end with '/'.")

    parts = key.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise StorageKeyError("Storage key contains invalid or traversal path segments.")

    if len(parts) != 5 or parts[0] != "tenants" or parts[2] != "documents":
        raise StorageKeyError(
            "Storage key must follow 'tenants/{tenant_id}/documents/{document_id}/{filename}'."
        )

    if parts[1] != str(tenant_id):
        raise StorageKeyError("Storage key does not match the authorized tenant.")

    return key


@runtime_checkable
class StorageAdapter(Protocol):
    """Protocol for tenant-scoped object storage backends."""

    async def put_bytes(
        self,
        tenant_id: UUID,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Store raw bytes at the tenant-validated key and return the canonical key."""
        ...

    async def get_bytes(self, tenant_id: UUID, key: str) -> bytes:
        """Retrieve raw bytes from the tenant-validated key."""
        ...

    async def delete_object(self, tenant_id: UUID, key: str) -> None:
        """Idempotently delete the object at the tenant-validated key."""
        ...

    async def exists(self, tenant_id: UUID, key: str) -> bool:
        """Return True if the object exists at the tenant-validated key."""
        ...


class LocalFilesystemStorageAdapter:
    """Local filesystem storage adapter for $0 development and testing."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()

    @property
    def root_dir(self) -> Path:
        """Return the resolved root directory."""
        return self._root

    def _resolve_path(self, tenant_id: UUID, key: str) -> Path:
        validated_key = validate_storage_key(tenant_id, key)
        target = (self._root / validated_key).resolve()
        if target == self._root or not target.is_relative_to(self._root):
            raise StorageKeyError("Resolved storage path escapes the configured root directory.")
        return target

    async def put_bytes(
        self,
        tenant_id: UUID,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Write bytes under the configured root directory for the validated tenant key."""
        _ = content_type
        validated_key = validate_storage_key(tenant_id, key)
        target = self._resolve_path(tenant_id, validated_key)

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        try:
            await asyncio.to_thread(_write)
        except OSError as exc:
            logger.error(
                "local_storage_put_failed",
                extra={"event": "local_storage_put_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to write object to local storage.") from exc
        return validated_key

    async def get_bytes(self, tenant_id: UUID, key: str) -> bytes:
        """Read bytes from local storage for the validated tenant key."""
        target = self._resolve_path(tenant_id, key)

        def _read() -> bytes:
            if not target.is_file():
                raise StorageNotFoundError("Stored object was not found.")
            return target.read_bytes()

        try:
            return await asyncio.to_thread(_read)
        except StorageError:
            raise
        except OSError as exc:
            logger.error(
                "local_storage_get_failed",
                extra={"event": "local_storage_get_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to read object from local storage.") from exc

    async def delete_object(self, tenant_id: UUID, key: str) -> None:
        """Idempotently delete an object from local storage."""
        target = self._resolve_path(tenant_id, key)

        def _delete() -> None:
            target.unlink(missing_ok=True)

        try:
            await asyncio.to_thread(_delete)
        except OSError as exc:
            logger.error(
                "local_storage_delete_failed",
                extra={"event": "local_storage_delete_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to delete object from local storage.") from exc

    async def exists(self, tenant_id: UUID, key: str) -> bool:
        """Check whether an object exists in local storage."""
        target = self._resolve_path(tenant_id, key)
        return await asyncio.to_thread(target.is_file)


class S3ClientProtocol(Protocol):
    """Minimal boto3 S3 client protocol for type-safe operations and mocking."""

    def put_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def get_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def delete_object(self, **kwargs: Any) -> dict[str, Any]: ...

    def head_object(self, **kwargs: Any) -> dict[str, Any]: ...


def _extract_s3_error_code(exc: ClientError) -> str:
    error = exc.response.get("Error", {})
    code = error.get("Code", "")
    return str(code)


class S3StorageAdapter:
    """AWS S3 / MinIO object storage adapter backed by boto3."""

    def __init__(
        self,
        *,
        bucket: str,
        prefix: str = "",
        region: str = "ap-south-1",
        endpoint_url: str = "",
        aws_access_key_id: str = "",
        aws_secret_access_key: str = "",
        client: S3ClientProtocol | None = None,
    ) -> None:
        clean_bucket = bucket.strip()
        if not clean_bucket:
            raise StorageError("S3 bucket name must be configured.")

        clean_prefix = prefix.strip().strip("/")
        if "\x00" in clean_prefix or "\\" in clean_prefix or ".." in clean_prefix.split("/"):
            raise StorageKeyError("S3 key prefix contains invalid characters.")

        clean_region = region.strip() or "ap-south-1"
        self._bucket = clean_bucket
        self._prefix = clean_prefix

        if client is not None:
            self._client: S3ClientProtocol = client
        else:
            client_kwargs: dict[str, Any] = {"region_name": clean_region}
            if endpoint_url.strip():
                client_kwargs["endpoint_url"] = endpoint_url.strip()
            if aws_access_key_id.strip() and aws_secret_access_key.strip():
                client_kwargs["aws_access_key_id"] = aws_access_key_id.strip()
                client_kwargs["aws_secret_access_key"] = aws_secret_access_key.strip()
            self._client = boto3.client("s3", **client_kwargs)

    @classmethod
    def from_settings(cls, settings: Settings) -> S3StorageAdapter:
        """Construct an S3StorageAdapter from application Settings."""
        return cls(
            bucket=settings.S3_BUCKET_NAME,
            prefix=settings.S3_KEY_PREFIX,
            region=settings.effective_s3_region,
            endpoint_url=settings.S3_ENDPOINT_URL,
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID.get_secret_value(),
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY.get_secret_value(),
        )

    def _object_key(self, tenant_id: UUID, key: str) -> str:
        validated = validate_storage_key(tenant_id, key)
        if self._prefix:
            return f"{self._prefix}/{validated}"
        return validated

    async def put_bytes(
        self,
        tenant_id: UUID,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Upload raw bytes to S3 under the tenant-validated key."""
        validated = validate_storage_key(tenant_id, key)
        object_key = self._object_key(tenant_id, validated)

        def _put() -> None:
            self._client.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=data,
                ContentType=content_type,
            )

        try:
            await asyncio.to_thread(_put)
        except (BotoCoreError, ClientError) as exc:
            logger.error(
                "s3_storage_put_failed",
                extra={"event": "s3_storage_put_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to upload object to S3 storage.") from exc
        return validated

    async def get_bytes(self, tenant_id: UUID, key: str) -> bytes:
        """Download raw bytes from S3 for the tenant-validated key."""
        object_key = self._object_key(tenant_id, key)

        def _get() -> bytes:
            response = self._client.get_object(Bucket=self._bucket, Key=object_key)
            body = response["Body"]
            raw = body.read()
            if not isinstance(raw, bytes):
                raise StorageError("Unexpected S3 object body type.")
            return raw

        try:
            return await asyncio.to_thread(_get)
        except ClientError as exc:
            if _extract_s3_error_code(exc) in _NOT_FOUND_S3_CODES:
                raise StorageNotFoundError("Stored object was not found.") from exc
            logger.error(
                "s3_storage_get_failed",
                extra={"event": "s3_storage_get_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to read object from S3 storage.") from exc
        except BotoCoreError as exc:
            logger.error(
                "s3_storage_get_failed",
                extra={"event": "s3_storage_get_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to read object from S3 storage.") from exc

    async def delete_object(self, tenant_id: UUID, key: str) -> None:
        """Idempotently delete an object from S3."""
        object_key = self._object_key(tenant_id, key)

        def _delete() -> None:
            self._client.delete_object(Bucket=self._bucket, Key=object_key)

        try:
            await asyncio.to_thread(_delete)
        except (BotoCoreError, ClientError) as exc:
            logger.error(
                "s3_storage_delete_failed",
                extra={"event": "s3_storage_delete_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to delete object from S3 storage.") from exc

    async def exists(self, tenant_id: UUID, key: str) -> bool:
        """Check whether an object exists in S3 via head_object."""
        object_key = self._object_key(tenant_id, key)

        def _head() -> bool:
            self._client.head_object(Bucket=self._bucket, Key=object_key)
            return True

        try:
            return await asyncio.to_thread(_head)
        except ClientError as exc:
            if _extract_s3_error_code(exc) in _NOT_FOUND_S3_CODES:
                return False
            logger.error(
                "s3_storage_head_failed",
                extra={"event": "s3_storage_head_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to check object existence in S3 storage.") from exc
        except BotoCoreError as exc:
            logger.error(
                "s3_storage_head_failed",
                extra={"event": "s3_storage_head_failed", "tenant_id": str(tenant_id)},
            )
            raise StorageError("Failed to check object existence in S3 storage.") from exc


def get_storage_adapter(settings: Settings | None = None) -> StorageAdapter:
    """Instantiate the configured StorageAdapter from application Settings."""
    active_settings = settings or get_settings()
    if active_settings.STORAGE_BACKEND == "s3":
        return S3StorageAdapter.from_settings(active_settings)
    return LocalFilesystemStorageAdapter(active_settings.LOCAL_STORAGE_PATH)
