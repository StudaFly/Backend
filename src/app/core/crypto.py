"""Symmetric encryption of secrets stored in the database (MFA seeds, provider refresh tokens)."""

import base64
import hashlib

from cryptography.fernet import Fernet

from src.app.core.config import settings


def _fernet() -> Fernet:
    key = settings.MFA_ENCRYPTION_KEY
    if not key:
        if settings.APP_ENV == "production":
            raise RuntimeError("MFA_ENCRYPTION_KEY must be set in production")
        digest = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
        key = base64.urlsafe_b64encode(digest).decode()
    return Fernet(key)


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(encrypted: str) -> str:
    return _fernet().decrypt(encrypted.encode()).decode()
