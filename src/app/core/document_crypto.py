"""Envelope encryption of the documents (AES-256-GCM, `cryptography` library).

- The master key (KEK, `DOCUMENTS_MASTER_KEY`) only wraps the users' keys.
- Each user has a random data key (DEK), stored wrapped by the KEK in `user_document_keys`.
- Each file is encrypted with its owner's DEK and a random 96-bit nonce. The associated data
  binds the ciphertext to its owner and document: a ciphertext moved to another row fails.

Deleting a user's DEK makes every copy of their files unreadable (crypto-shredding).
"""

import base64
import binascii
import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.app.core.config import settings
from src.app.core.exceptions import ServiceUnavailableError, StudaFlyException

KEY_VERSION = 1
KEY_SIZE = 32
NONCE_SIZE = 12

_DEK_AAD_PREFIX = b"studafly:dek:v1:"
_FILE_AAD_PREFIX = b"studafly:doc:v1:"


class DocumentsKeyMissingError(ServiceUnavailableError):
    def __init__(self) -> None:
        super().__init__(
            "Document storage is not configured (DOCUMENTS_MASTER_KEY)",
            code="DOCUMENTS_KEY_MISSING",
        )


class DocumentIntegrityError(StudaFlyException):
    """The ciphertext, its nonce or its key was altered: nothing is returned."""

    def __init__(self) -> None:
        super().__init__(
            "This document cannot be read", code="DOCUMENT_INTEGRITY_ERROR", status_code=500
        )


def generate_master_key() -> str:
    return base64.b64encode(os.urandom(KEY_SIZE)).decode()


def _master_key(version: int) -> bytes:
    # Only one version for now; a rotation adds the next one here (see docs/documents-storage.md).
    if version != KEY_VERSION or not settings.DOCUMENTS_MASTER_KEY:
        raise DocumentsKeyMissingError()
    try:
        key = base64.b64decode(settings.DOCUMENTS_MASTER_KEY, validate=True)
    except (binascii.Error, ValueError):
        raise DocumentsKeyMissingError() from None
    if len(key) != KEY_SIZE:
        raise DocumentsKeyMissingError()
    return key


def ensure_configured() -> None:
    _master_key(KEY_VERSION)


def generate_data_key() -> bytes:
    return AESGCM.generate_key(bit_length=KEY_SIZE * 8)


def _dek_aad(user_id: uuid.UUID) -> bytes:
    return _DEK_AAD_PREFIX + str(user_id).encode()


def _file_aad(owner_id: uuid.UUID, document_id: uuid.UUID) -> bytes:
    return _FILE_AAD_PREFIX + f"{owner_id}:{document_id}".encode()


def wrap_key(data_key: bytes, user_id: uuid.UUID, version: int = KEY_VERSION) -> bytes:
    """nonce || ciphertext || tag of the user's data key under the master key."""
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(_master_key(version)).encrypt(nonce, data_key, _dek_aad(user_id))


def unwrap_key(wrapped: bytes, user_id: uuid.UUID, version: int) -> bytes:
    nonce, ciphertext = wrapped[:NONCE_SIZE], wrapped[NONCE_SIZE:]
    try:
        return AESGCM(_master_key(version)).decrypt(nonce, ciphertext, _dek_aad(user_id))
    except InvalidTag:
        raise DocumentIntegrityError() from None


def encrypt_file(
    data_key: bytes, plaintext: bytes, owner_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[bytes, bytes]:
    """(nonce, ciphertext || tag)."""
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = AESGCM(data_key).encrypt(nonce, plaintext, _file_aad(owner_id, document_id))
    return nonce, ciphertext


def decrypt_file(
    data_key: bytes,
    nonce: bytes,
    ciphertext: bytes,
    owner_id: uuid.UUID,
    document_id: uuid.UUID,
) -> bytes:
    try:
        return AESGCM(data_key).decrypt(nonce, ciphertext, _file_aad(owner_id, document_id))
    except InvalidTag:
        raise DocumentIntegrityError() from None
