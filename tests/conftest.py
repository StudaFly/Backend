import pytest
from fastapi.testclient import TestClient
from src.app.core import document_crypto
from src.app.core.config import settings
from src.app.services import storage_service
from src.main import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def documents_storage(monkeypatch) -> storage_service.InMemoryStorageBackend:
    """Every test gets a master key and an in-memory bucket: no test ever reaches a real
    object storage (see tests/integration/test_s3_storage.py for the opt-in one)."""
    monkeypatch.setattr(settings, "DOCUMENTS_MASTER_KEY", document_crypto.generate_master_key())
    backend = storage_service.InMemoryStorageBackend()
    storage_service.set_storage(backend)
    yield backend
    storage_service.set_storage(None)
