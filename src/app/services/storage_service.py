"""Object storage of the encrypted documents.

`S3StorageBackend` talks to any S3-compatible service (Cloudflare R2 in production, MinIO in
development): switching provider only changes the STORAGE_* variables. The bucket is private
and only ever receives ciphertext under opaque keys (`documents/<owner>/<document>`).
"""

import logging
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from src.app.core.config import settings
from src.app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)


class StorageUnavailableError(ServiceUnavailableError):
    def __init__(self, message: str = "Document storage is unavailable") -> None:
        super().__init__(message, code="STORAGE_UNAVAILABLE")


class StorageBackend(Protocol):
    async def put(self, key: str, data: bytes) -> None:
        ...

    async def get(self, key: str) -> bytes:
        ...

    async def delete(self, key: str) -> None:
        ...

    async def exists(self, key: str) -> bool:
        ...


class InMemoryStorageBackend:
    """For the tests."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    async def get(self, key: str) -> bytes:
        if key not in self.objects:
            raise StorageUnavailableError("Stored object not found")
        return self.objects[key]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def exists(self, key: str) -> bool:
        return key in self.objects


class S3StorageBackend:
    """boto3 is synchronous: every call runs in the thread pool, not on the event loop."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        access_key_id: str,
        secret_access_key: str,
        region: str,
    ) -> None:
        if not (bucket and access_key_id and secret_access_key):
            raise StorageUnavailableError("Document storage is not configured (STORAGE_*)")
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                # Recent boto3 adds checksums by default, not supported everywhere (R2, MinIO).
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    async def _call(self, method: str, **kwargs: Any) -> Any:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return await run_in_threadpool(getattr(self._client, method), **kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "unknown")
            logger.error("Storage %s failed: %s", method, code)
            raise StorageUnavailableError() from exc
        except BotoCoreError as exc:
            logger.error("Storage %s failed: %s", method, type(exc).__name__)
            raise StorageUnavailableError() from exc

    async def put(self, key: str, data: bytes) -> None:
        await self._call(
            "put_object",
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType="application/octet-stream",
        )

    async def get(self, key: str) -> bytes:
        response = await self._call("get_object", Bucket=self.bucket, Key=key)
        return await run_in_threadpool(response["Body"].read)

    async def delete(self, key: str) -> None:
        # Idempotent: deleting a missing key succeeds.
        await self._call("delete_object", Bucket=self.bucket, Key=key)

    async def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            await run_in_threadpool(self._client.head_object, Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise StorageUnavailableError() from exc
        return True

    async def ensure_bucket(self) -> bool:
        """Development only: creates the (private) bucket if missing. True if created."""
        from botocore.exceptions import ClientError

        try:
            await run_in_threadpool(self._client.head_bucket, Bucket=self.bucket)
            return False
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in {"404", "NoSuchBucket", "NotFound"}:
                raise StorageUnavailableError() from exc
        await self._call("create_bucket", Bucket=self.bucket)
        return True


_backend: StorageBackend | None = None


def get_storage() -> StorageBackend:
    global _backend
    if _backend is None:
        _backend = S3StorageBackend(
            bucket=settings.STORAGE_BUCKET,
            endpoint_url=settings.STORAGE_ENDPOINT_URL,
            access_key_id=settings.STORAGE_ACCESS_KEY_ID,
            secret_access_key=settings.STORAGE_SECRET_ACCESS_KEY,
            region=settings.STORAGE_REGION,
        )
    return _backend


def set_storage(backend: StorageBackend | None) -> None:
    """Replace the backend (tests); None goes back to the configured one."""
    global _backend
    _backend = backend


def object_key(owner_id: object, document_id: object) -> str:
    """Opaque key: no file name nor personal data."""
    return f"documents/{owner_id}/{document_id}"
