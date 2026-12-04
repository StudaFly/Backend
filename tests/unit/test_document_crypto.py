"""Envelope encryption of the documents (no database needed)."""

import base64
import uuid

import pytest
from src.app.core import document_crypto
from src.app.core.config import settings
from src.app.core.document_crypto import DocumentIntegrityError, DocumentsKeyMissingError

OWNER = uuid.uuid4()
DOCUMENT = uuid.uuid4()
CLEAR = b"%PDF-1.7 passport of Lucas"


def test_a_file_round_trips_and_the_ciphertext_differs_from_the_clear_content():
    key = document_crypto.generate_data_key()

    nonce, ciphertext = document_crypto.encrypt_file(key, CLEAR, OWNER, DOCUMENT)

    assert len(nonce) == 12
    assert CLEAR not in ciphertext
    assert document_crypto.decrypt_file(key, nonce, ciphertext, OWNER, DOCUMENT) == CLEAR


def test_each_encryption_uses_a_fresh_nonce():
    key = document_crypto.generate_data_key()

    first = document_crypto.encrypt_file(key, CLEAR, OWNER, DOCUMENT)
    second = document_crypto.encrypt_file(key, CLEAR, OWNER, DOCUMENT)

    assert first[0] != second[0]
    assert first[1] != second[1]


@pytest.mark.parametrize("target", ["ciphertext", "nonce"])
def test_an_altered_ciphertext_or_nonce_fails(target):
    key = document_crypto.generate_data_key()
    nonce, ciphertext = document_crypto.encrypt_file(key, CLEAR, OWNER, DOCUMENT)
    if target == "ciphertext":
        ciphertext = bytes([ciphertext[0] ^ 1]) + ciphertext[1:]
    else:
        nonce = bytes([nonce[0] ^ 1]) + nonce[1:]

    with pytest.raises(DocumentIntegrityError):
        document_crypto.decrypt_file(key, nonce, ciphertext, OWNER, DOCUMENT)


def test_a_ciphertext_is_bound_to_its_owner_and_document():
    key = document_crypto.generate_data_key()
    nonce, ciphertext = document_crypto.encrypt_file(key, CLEAR, OWNER, DOCUMENT)

    with pytest.raises(DocumentIntegrityError):
        document_crypto.decrypt_file(key, nonce, ciphertext, OWNER, uuid.uuid4())
    with pytest.raises(DocumentIntegrityError):
        document_crypto.decrypt_file(key, nonce, ciphertext, uuid.uuid4(), DOCUMENT)


def test_the_user_key_is_wrapped_by_the_master_key_and_bound_to_its_user():
    key = document_crypto.generate_data_key()

    wrapped = document_crypto.wrap_key(key, OWNER)

    assert key not in wrapped
    assert document_crypto.unwrap_key(wrapped, OWNER, document_crypto.KEY_VERSION) == key
    with pytest.raises(DocumentIntegrityError):
        document_crypto.unwrap_key(wrapped, uuid.uuid4(), document_crypto.KEY_VERSION)


def test_another_master_key_cannot_unwrap(monkeypatch):
    wrapped = document_crypto.wrap_key(document_crypto.generate_data_key(), OWNER)
    monkeypatch.setattr(settings, "DOCUMENTS_MASTER_KEY", document_crypto.generate_master_key())

    with pytest.raises(DocumentIntegrityError):
        document_crypto.unwrap_key(wrapped, OWNER, document_crypto.KEY_VERSION)


@pytest.mark.parametrize(
    "value",
    ["", "not base64!", base64.b64encode(b"too short").decode()],
)
def test_a_missing_or_invalid_master_key_is_refused(monkeypatch, value):
    monkeypatch.setattr(settings, "DOCUMENTS_MASTER_KEY", value)

    with pytest.raises(DocumentsKeyMissingError) as exc:
        document_crypto.ensure_configured()
    assert exc.value.status_code == 503
    assert exc.value.code == "DOCUMENTS_KEY_MISSING"


def test_the_generated_master_key_is_256_bits():
    assert len(base64.b64decode(document_crypto.generate_master_key())) == 32


def test_the_cli_prints_a_new_master_key(capsys):
    from src.app import cli

    cli.main(["generate-documents-key"])

    key = capsys.readouterr().out.strip()
    assert len(base64.b64decode(key)) == 32
