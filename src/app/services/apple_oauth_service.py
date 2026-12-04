"""
Sign in with Apple: turn what a client got from Apple into a verified identity.

- iOS (native sheet) sends an identity token issued for the app bundle ID.
- Web (Sign in with Apple JS popup) sends an identity token issued for the Services ID.

Both also send the authorization code: it is exchanged here for an Apple refresh token,
kept (encrypted) only to be revoked when the account is deleted, as the App Store requires.
The identity token is verified locally against Apple's public keys, and its nonce must be
the SHA-256 of the raw nonce the client sends (replay protection).

https://developer.apple.com/documentation/sign_in_with_apple/sign_in_with_apple_rest_api
"""

import hashlib
import hmac
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx
from jose import JWTError, jwt

from src.app.core.config import settings
from src.app.core.exceptions import ServiceUnavailableError, UnauthorizedError

logger = logging.getLogger(__name__)

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_KEYS_URL = "https://appleid.apple.com/auth/keys"
APPLE_TOKEN_URL = "https://appleid.apple.com/auth/token"
APPLE_REVOKE_URL = "https://appleid.apple.com/auth/revoke"

_HTTP_TIMEOUT = 10.0
_DEFAULT_KEYS_TTL = 3600
_CLIENT_SECRET_TTL = 300
_MAX_AGE_RE = re.compile(r"max-age=(\d+)")

_keys_cache: dict[str, Any] = {"keys": [], "expires_at": 0.0}


@dataclass(frozen=True)
class AppleIdentity:
    sub: str
    email: str | None
    email_verified: bool
    # Client ID the token was issued for (bundle ID or Services ID).
    client_id: str


def _allowed_client_ids() -> set[str]:
    return {cid for cid in (settings.APPLE_CLIENT_ID, settings.APPLE_WEB_CLIENT_ID) if cid}


def _not_configured() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "Apple sign-in is not configured on the server", code="OAUTH_NOT_CONFIGURED"
    )


def _provider_unavailable(exc: Exception) -> ServiceUnavailableError:
    logger.error("Apple OAuth unreachable (%s): %s", type(exc).__name__, exc)
    return ServiceUnavailableError(
        "Apple is unreachable, please try again later", code="OAUTH_PROVIDER_UNAVAILABLE"
    )


def _cache_ttl(cache_control: str | None) -> int:
    match = _MAX_AGE_RE.search(cache_control or "")
    return int(match.group(1)) if match else _DEFAULT_KEYS_TTL


async def _get_signing_keys(*, force_refresh: bool = False) -> list[dict]:
    now = time.monotonic()
    if not force_refresh and _keys_cache["keys"] and now < _keys_cache["expires_at"]:
        return _keys_cache["keys"]

    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            response = await client.get(APPLE_KEYS_URL)
            response.raise_for_status()
    except httpx.HTTPError as e:
        raise _provider_unavailable(e) from e

    keys = response.json().get("keys", [])
    _keys_cache["keys"] = keys
    _keys_cache["expires_at"] = now + _cache_ttl(response.headers.get("cache-control"))
    return keys


def _find_key(keys: list[dict], kid: str | None) -> dict | None:
    return next((key for key in keys if key.get("kid") == kid), None)


def _is_true(value: Any) -> bool:
    # Apple sends booleans as JSON booleans or as the strings "true" / "false".
    return value is True or value == "true"


def hash_nonce(raw_nonce: str) -> str:
    return hashlib.sha256(raw_nonce.encode()).hexdigest()


async def verify_id_token(id_token: str, raw_nonce: str) -> AppleIdentity:
    allowed = _allowed_client_ids()
    if not allowed:
        raise _not_configured()

    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
        audience = jwt.get_unverified_claims(id_token).get("aud")
    except JWTError as e:
        raise UnauthorizedError("Invalid Apple token") from e
    if audience not in allowed:
        raise UnauthorizedError("Invalid Apple token")

    key = _find_key(await _get_signing_keys(), kid)
    if key is None:
        # Apple rotates its keys: an unknown kid may just mean a stale cache.
        key = _find_key(await _get_signing_keys(force_refresh=True), kid)
    if key is None:
        raise UnauthorizedError("Invalid Apple token")

    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=audience,
            issuer=APPLE_ISSUER,
            options={"verify_at_hash": False},
        )
    except JWTError as e:
        raise UnauthorizedError("Invalid or expired Apple token") from e

    nonce = claims.get("nonce")
    if not claims.get("sub") or not nonce or not hmac.compare_digest(nonce, hash_nonce(raw_nonce)):
        raise UnauthorizedError("Invalid Apple token")

    return AppleIdentity(
        sub=claims["sub"],
        email=claims.get("email"),
        email_verified=_is_true(claims.get("email_verified")),
        client_id=audience,
    )


def _private_key() -> str:
    """The .p8 content: full PEM (with "\\n" escapes) or only its base64 body."""
    key = settings.APPLE_PRIVATE_KEY.replace("\\n", "\n").strip()
    if "-----BEGIN" in key:
        return key
    body = "".join(key.split())
    lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    return f"-----BEGIN PRIVATE KEY-----\n{lines}\n-----END PRIVATE KEY-----"


def _client_secret(client_id: str) -> str:
    """Short-lived ES256 JWT signed with the "Sign in with Apple" key (.p8)."""
    if not (settings.APPLE_TEAM_ID and settings.APPLE_KEY_ID and settings.APPLE_PRIVATE_KEY):
        raise _not_configured()
    now = int(time.time())
    claims = {
        "iss": settings.APPLE_TEAM_ID,
        "iat": now,
        "exp": now + _CLIENT_SECRET_TTL,
        "aud": APPLE_ISSUER,
        "sub": client_id,
    }
    return jwt.encode(
        claims, _private_key(), algorithm="ES256", headers={"kid": settings.APPLE_KEY_ID}
    )


async def exchange_code(code: str, client_id: str) -> str:
    """Exchange an authorization code for an Apple refresh token (to revoke it later)."""
    data = {
        "client_id": client_id,
        "client_secret": _client_secret(client_id),
        "code": code,
        "grant_type": "authorization_code",
    }
    # Web codes are bound to the redirect URI of the Services ID; native ones have none.
    if client_id == settings.APPLE_WEB_CLIENT_ID and settings.APPLE_WEB_REDIRECT_URI:
        data["redirect_uri"] = settings.APPLE_WEB_REDIRECT_URI

    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            response = await client.post(APPLE_TOKEN_URL, data=data)
    except httpx.HTTPError as e:
        raise _provider_unavailable(e) from e

    if response.status_code >= 500:
        raise _provider_unavailable(RuntimeError(f"HTTP {response.status_code}"))
    if response.status_code != 200:
        # invalid_grant (expired / already used code), invalid_client (bad key / team ID)…
        logger.warning("Apple code exchange rejected: %s", response.text)
        raise UnauthorizedError("Invalid or expired Apple authorization code")

    refresh_token = response.json().get("refresh_token")
    if not refresh_token:
        raise UnauthorizedError("Apple did not return a refresh token")
    return refresh_token


async def revoke_token(refresh_token: str, client_id: str) -> None:
    """Revoke the user's Apple token: the app disappears from their Apple ID settings."""
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            response = await client.post(
                APPLE_REVOKE_URL,
                data={
                    "client_id": client_id,
                    "client_secret": _client_secret(client_id),
                    "token": refresh_token,
                    "token_type_hint": "refresh_token",
                },
            )
    except httpx.HTTPError as e:
        raise _provider_unavailable(e) from e

    if response.status_code != 200:
        raise _provider_unavailable(RuntimeError(f"HTTP {response.status_code}: {response.text}"))
