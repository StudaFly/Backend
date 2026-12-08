"""Optional: the S3 backend against a real S3-compatible server (`make services`).

Skipped unless STORAGE_TEST_ENDPOINT_URL is set, e.g.:
    STORAGE_TEST_ENDPOINT_URL=http://localhost:9000 pytest tests/integration/test_s3_storage.py
"""

import os
import uuid

import pytest
from src.app.core import document_crypto
from src.app.services.storage_service import S3StorageBackend

ENDPOINT = os.environ.get("STORAGE_TEST_ENDPOINT_URL")

pytestmark = pytest.mark.skipif(not ENDPOINT, reason="STORAGE_TEST_ENDPOINT_URL not set")


async def test_encrypted_round_trip_on_a_real_bucket():
    backend = S3StorageBackend(
        bucket=os.environ.get("STORAGE_BUCKET", "studafly-documents"),
        endpoint_url=ENDPOINT,
        access_key_id=os.environ.get("STORAGE_ACCESS_KEY_ID", "studafly"),
        secret_access_key=os.environ.get("STORAGE_SECRET_ACCESS_KEY", "studafly-dev-secret"),
        region="auto",
    )
    owner, document = uuid.uuid4(), uuid.uuid4()
    key = f"documents/{owner}/{document}"
    data_key = document_crypto.generate_data_key()
    nonce, ciphertext = document_crypto.encrypt_file(data_key, b"%PDF-1.7 test", owner, document)

    await backend.put(key, ciphertext)
    try:
        assert await backend.exists(key)
        stored = await backend.get(key)
        assert b"%PDF" not in stored
        assert document_crypto.decrypt_file(data_key, nonce, stored, owner, document) == (
            b"%PDF-1.7 test"
        )
    finally:
        await backend.delete(key)
    assert not await backend.exists(key)
