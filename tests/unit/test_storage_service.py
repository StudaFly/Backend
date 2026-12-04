"""Storage backends (no network: the S3 client is stubbed with botocore's Stubber)."""

import io

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from src.app.core.config import settings
from src.app.services import storage_service
from src.app.services.storage_service import (
    InMemoryStorageBackend,
    S3StorageBackend,
    StorageUnavailableError,
)


def _s3() -> S3StorageBackend:
    return S3StorageBackend(
        bucket="bucket",
        endpoint_url="http://minio.local:9000",
        access_key_id="key",
        secret_access_key="secret",
        region="auto",
    )


async def test_in_memory_backend():
    backend = InMemoryStorageBackend()

    await backend.put("documents/a/b", b"data")

    assert await backend.exists("documents/a/b")
    assert await backend.get("documents/a/b") == b"data"
    await backend.delete("documents/a/b")
    await backend.delete("documents/a/b")  # idempotent
    assert not await backend.exists("documents/a/b")
    with pytest.raises(StorageUnavailableError):
        await backend.get("documents/a/b")


def test_the_object_key_is_opaque():
    assert storage_service.object_key("owner", "doc") == "documents/owner/doc"


def test_the_s3_backend_requires_its_configuration():
    with pytest.raises(StorageUnavailableError):
        S3StorageBackend(
            bucket="b", endpoint_url=None, access_key_id="", secret_access_key="", region="auto"
        )


def test_the_endpoint_and_checksum_mode_come_from_the_configuration():
    backend = _s3()

    assert backend._client.meta.endpoint_url == "http://minio.local:9000"
    assert backend._client.meta.config.request_checksum_calculation == "when_required"
    assert backend._client.meta.config.response_checksum_validation == "when_required"


async def test_s3_put_get_delete():
    backend = _s3()
    with Stubber(backend._client) as stub:
        stub.add_response(
            "put_object",
            {},
            {
                "Bucket": "bucket",
                "Key": "documents/o/d",
                "Body": b"cipher",
                "ContentType": "application/octet-stream",
            },
        )
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(b"cipher"), 6)},
            {"Bucket": "bucket", "Key": "documents/o/d"},
        )
        stub.add_response("delete_object", {}, {"Bucket": "bucket", "Key": "documents/o/d"})

        await backend.put("documents/o/d", b"cipher")
        assert await backend.get("documents/o/d") == b"cipher"
        await backend.delete("documents/o/d")
        stub.assert_no_pending_responses()


async def test_s3_errors_become_a_503():
    backend = _s3()
    with Stubber(backend._client) as stub:
        stub.add_client_error(
            "get_object", service_error_code="InternalError", http_status_code=500
        )

        with pytest.raises(StorageUnavailableError) as exc:
            await backend.get("documents/o/d")
    assert exc.value.status_code == 503


async def test_s3_exists():
    backend = _s3()
    with Stubber(backend._client) as stub:
        stub.add_response("head_object", {}, {"Bucket": "bucket", "Key": "here"})
        stub.add_client_error("head_object", service_error_code="404", http_status_code=404)

        assert await backend.exists("here")
        assert not await backend.exists("missing")


def test_get_storage_builds_the_configured_backend(monkeypatch):
    storage_service.set_storage(None)
    monkeypatch.setattr(settings, "STORAGE_ENDPOINT_URL", "http://localhost:9000")
    monkeypatch.setattr(settings, "STORAGE_ACCESS_KEY_ID", "k")
    monkeypatch.setattr(settings, "STORAGE_SECRET_ACCESS_KEY", "s")

    backend = storage_service.get_storage()

    assert isinstance(backend, S3StorageBackend)
    assert storage_service.get_storage() is backend


async def test_ensure_bucket_creates_it_only_when_missing():
    backend = _s3()
    with Stubber(backend._client) as stub:
        stub.add_response("head_bucket", {}, {"Bucket": "bucket"})
        stub.add_client_error("head_bucket", service_error_code="404", http_status_code=404)
        stub.add_response("create_bucket", {}, {"Bucket": "bucket"})

        assert await backend.ensure_bucket() is False
        assert await backend.ensure_bucket() is True
