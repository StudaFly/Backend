"""
Microsoft sign-in: turn the ID token a client got from Microsoft into a verified identity.

The app registration accepts any Entra ID tenant plus personal Microsoft accounts
(tenant "common"), so the issuer is not fixed: it must be the one of the tenant named
in the token itself. The ID token is verified locally against Microsoft's public keys.

https://learn.microsoft.com/entra/identity-platform/id-tokens
"""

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

MICROSOFT_KEYS_URL = "https://login.microsoftonline.com/common/discovery/v2.0/keys"
MICROSOFT_ISSUER_TEMPLATE = "https://login.microsoftonline.com/{tid}/v2.0"
# Tenant of personal Microsoft accounts (outlook.com, hotmail.com…): Microsoft owns
# those addresses or verified them at sign-up.
PERSONAL_ACCOUNTS_TENANT_ID = "9188040d-6c67-4c5b-b112-36a304b66dad"

_HTTP_TIMEOUT = 10.0
_DEFAULT_KEYS_TTL = 3600
_MAX_AGE_RE = re.compile(r"max-age=(\d+)")

_keys_cache: dict[str, Any] = {"keys": [], "expires_at": 0.0}


@dataclass(frozen=True)
class MicrosoftIdentity:
    oid: str
    tid: str
    email: str
    email_verified: bool
    name: str | None

    @property
    def microsoft_id(self) -> str:
        # The object ID is only unique within its tenant.
        return f"{self.tid}:{self.oid}"


def _require_configured() -> None:
    if not settings.MICROSOFT_CLIENT_ID:
        raise ServiceUnavailableError(
            "Microsoft sign-in is not configured on the server", code="OAUTH_NOT_CONFIGURED"
        )


def _provider_unavailable(exc: Exception) -> ServiceUnavailableError:
    logger.error("Microsoft OAuth unreachable (%s): %s", type(exc).__name__, exc)
    return ServiceUnavailableError(
        "Microsoft is unreachable, please try again later", code="OAUTH_PROVIDER_UNAVAILABLE"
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
            response = await client.get(MICROSOFT_KEYS_URL)
            response.raise_for_status()
    except httpx.HTTPError as e:
        raise _provider_unavailable(e) from e

    keys = response.json().get("keys", [])
    _keys_cache["keys"] = keys
    _keys_cache["expires_at"] = now + _cache_ttl(response.headers.get("cache-control"))
    return keys


def _find_key(keys: list[dict], kid: str | None) -> dict | None:
    return next((key for key in keys if key.get("kid") == kid), None)


def _is_email_verified(claims: dict) -> bool:
    # Work/school tenants let admins set any address: it is only trusted when the
    # tenant is the personal accounts one, or when Entra states the domain owner
    # verified it (optional claim xms_edov, to enable on the app registration).
    return claims["tid"] == PERSONAL_ACCOUNTS_TENANT_ID or claims.get("xms_edov") is True


async def verify_id_token(id_token: str) -> MicrosoftIdentity:
    _require_configured()

    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
    except JWTError as e:
        raise UnauthorizedError("Invalid Microsoft token") from e

    key = _find_key(await _get_signing_keys(), kid)
    if key is None:
        # Microsoft rotates its keys: an unknown kid may just mean a stale cache.
        key = _find_key(await _get_signing_keys(force_refresh=True), kid)
    if key is None:
        raise UnauthorizedError("Invalid Microsoft token")

    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=settings.MICROSOFT_CLIENT_ID,
            # at_hash binds the ID token to an access token we never receive.
            options={"verify_at_hash": False},
        )
    except JWTError as e:
        raise UnauthorizedError("Invalid or expired Microsoft token") from e

    tid, oid = claims.get("tid"), claims.get("oid")
    email = claims.get("email") or claims.get("preferred_username")
    if not isinstance(tid, str) or not tid or not isinstance(oid, str) or not oid or not email:
        raise UnauthorizedError("Invalid Microsoft token")
    # Multi-tenant: the issuer must be the tenant the token claims to come from.
    if claims.get("iss") != MICROSOFT_ISSUER_TEMPLATE.format(tid=tid):
        raise UnauthorizedError("Invalid Microsoft token")

    return MicrosoftIdentity(
        oid=oid,
        tid=tid,
        email=email,
        email_verified=_is_email_verified(claims),
        name=claims.get("name"),
    )
