"""
Unit tests for microsoft_oauth_service: ID tokens are signed with a local RSA key and
Microsoft's keys endpoint is served by an httpx MockTransport.
"""

import time

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt
from src.app.core.exceptions import ServiceUnavailableError, UnauthorizedError
from src.app.services import microsoft_oauth_service

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
KID = "test-key-1"
ORG_TENANT_ID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OTHER_TENANT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PERSONAL_TENANT_ID = microsoft_oauth_service.PERSONAL_ACCOUNTS_TENANT_ID


def _private_pem() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


PRIVATE_PEM = _private_pem()
OTHER_PRIVATE_PEM = _private_pem()


def _public_jwk(private_pem: bytes, kid: str) -> dict:
    # Microsoft's keys carry no "alg": the algorithm comes from the token header.
    public = jwk.construct(private_pem, "RS256").public_key().to_dict()
    public.pop("alg", None)
    return {**public, "kid": kid, "use": "sig"}


def _issuer(tid: str) -> str:
    return f"https://login.microsoftonline.com/{tid}/v2.0"


def _claims(**overrides) -> dict:
    now = int(time.time())
    tid = overrides.get("tid", ORG_TENANT_ID)
    claims = {
        "iss": _issuer(tid),
        "aud": CLIENT_ID,
        "tid": tid,
        "oid": "00000000-0000-0000-66f3-3332eca7ea81",
        "sub": "pairwise-subject",
        "email": "lucas@contoso.com",
        "preferred_username": "lucas.upn@contoso.com",
        "xms_edov": True,
        "name": "Lucas Martin",
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _token(claims: dict | None = None, *, kid: str = KID, private_pem: bytes = PRIVATE_PEM) -> str:
    return jwt.encode(claims or _claims(), private_pem, algorithm="RS256", headers={"kid": kid})


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(microsoft_oauth_service.settings, "MICROSOFT_CLIENT_ID", CLIENT_ID)
    monkeypatch.setitem(microsoft_oauth_service._keys_cache, "keys", [])
    monkeypatch.setitem(microsoft_oauth_service._keys_cache, "expires_at", 0.0)


@pytest.fixture
def microsoft(monkeypatch):
    """Fake Microsoft keys endpoint. Tests tweak `state` to change the answers."""
    state = {
        "keys": [_public_jwk(PRIVATE_PEM, KID)],
        "keys_calls": 0,
        "status": 200,
        "network_error": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if state["network_error"]:
            raise httpx.ConnectError("boom", request=request)
        if request.url == microsoft_oauth_service.MICROSOFT_KEYS_URL:
            state["keys_calls"] += 1
            return httpx.Response(
                state["status"],
                json={"keys": state["keys"]},
                headers={"cache-control": "max-age=600"},
            )
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        microsoft_oauth_service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    return state


# ── valid tokens ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_valid_token_returns_identity(microsoft):
    identity = await microsoft_oauth_service.verify_id_token(_token())

    assert identity.oid == "00000000-0000-0000-66f3-3332eca7ea81"
    assert identity.tid == ORG_TENANT_ID
    assert identity.microsoft_id == f"{ORG_TENANT_ID}:00000000-0000-0000-66f3-3332eca7ea81"
    assert identity.email == "lucas@contoso.com"
    assert identity.email_verified is True
    assert identity.name == "Lucas Martin"


@pytest.mark.asyncio
async def test_email_falls_back_to_preferred_username(microsoft):
    identity = await microsoft_oauth_service.verify_id_token(_token(_claims(email=None)))
    assert identity.email == "lucas.upn@contoso.com"


@pytest.mark.asyncio
async def test_token_with_at_hash_is_accepted(microsoft):
    identity = await microsoft_oauth_service.verify_id_token(_token(_claims(at_hash="abc")))
    assert identity.tid == ORG_TENANT_ID


@pytest.mark.asyncio
async def test_keys_are_cached(microsoft):
    await microsoft_oauth_service.verify_id_token(_token())
    await microsoft_oauth_service.verify_id_token(_token())
    assert microsoft["keys_calls"] == 1


@pytest.mark.asyncio
async def test_expired_cache_is_refreshed(microsoft, monkeypatch):
    await microsoft_oauth_service.verify_id_token(_token())
    monkeypatch.setitem(microsoft_oauth_service._keys_cache, "expires_at", 0.0)

    await microsoft_oauth_service.verify_id_token(_token())
    assert microsoft["keys_calls"] == 2


@pytest.mark.asyncio
async def test_unknown_kid_refreshes_rotated_keys(microsoft):
    await microsoft_oauth_service.verify_id_token(_token())
    microsoft["keys"] = [_public_jwk(OTHER_PRIVATE_PEM, "rotated-key")]

    identity = await microsoft_oauth_service.verify_id_token(
        _token(kid="rotated-key", private_pem=OTHER_PRIVATE_PEM)
    )
    assert identity.tid == ORG_TENANT_ID
    assert microsoft["keys_calls"] == 2


# ── email_verified rules ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "overrides,expected",
    [
        pytest.param({"tid": PERSONAL_TENANT_ID, "xms_edov": None}, True, id="personal-account"),
        pytest.param({"xms_edov": True}, True, id="org-domain-owner-verified"),
        pytest.param({"xms_edov": None}, False, id="org-without-xms_edov"),
        pytest.param({"xms_edov": False}, False, id="org-xms_edov-false"),
        pytest.param({"xms_edov": "true"}, False, id="org-xms_edov-not-a-boolean"),
    ],
)
@pytest.mark.asyncio
async def test_email_verified_rules(microsoft, overrides, expected):
    identity = await microsoft_oauth_service.verify_id_token(_token(_claims(**overrides)))
    assert identity.email_verified is expected


# ── invalid tokens ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "token_factory",
    [
        pytest.param(lambda: _token(private_pem=OTHER_PRIVATE_PEM), id="bad-signature"),
        pytest.param(lambda: _token(_claims(aud="another-app")), id="wrong-audience"),
        pytest.param(lambda: _token(_claims(iss="https://evil.example/v2.0")), id="wrong-issuer"),
        pytest.param(
            lambda: _token(_claims(iss=_issuer(OTHER_TENANT_ID))), id="issuer-tid-mismatch"
        ),
        pytest.param(
            lambda: _token(_claims(iss="https://login.microsoftonline.com/{tenantid}/v2.0")),
            id="issuer-template-not-filled",
        ),
        pytest.param(
            lambda: _token(_claims(iss=f"https://sts.windows.net/{ORG_TENANT_ID}/")),
            id="v1-issuer",
        ),
        pytest.param(lambda: _token(_claims(exp=int(time.time()) - 60)), id="expired"),
        pytest.param(lambda: _token(_claims(nbf=int(time.time()) + 600)), id="not-yet-valid"),
        pytest.param(lambda: _token(_claims(tid=None, iss=_issuer(ORG_TENANT_ID))), id="no-tid"),
        pytest.param(lambda: _token(_claims(oid=None)), id="no-oid"),
        pytest.param(lambda: _token(_claims(email=None, preferred_username=None)), id="no-email"),
        pytest.param(lambda: _token(kid="unknown-kid"), id="unknown-kid"),
        pytest.param(lambda: "not-a-jwt", id="garbage"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_tokens_are_rejected(microsoft, token_factory):
    with pytest.raises(UnauthorizedError) as exc:
        await microsoft_oauth_service.verify_id_token(token_factory())
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_unknown_kid_refreshes_once_then_rejects(microsoft):
    with pytest.raises(UnauthorizedError):
        await microsoft_oauth_service.verify_id_token(_token(kid="unknown-kid"))
    assert microsoft["keys_calls"] == 2


# ── configuration / availability ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_not_configured_returns_503(microsoft, monkeypatch):
    monkeypatch.setattr(microsoft_oauth_service.settings, "MICROSOFT_CLIENT_ID", "")
    with pytest.raises(ServiceUnavailableError) as exc:
        await microsoft_oauth_service.verify_id_token(_token())
    assert exc.value.code == "OAUTH_NOT_CONFIGURED"
    assert exc.value.status_code == 503
    assert microsoft["keys_calls"] == 0


@pytest.mark.asyncio
async def test_microsoft_unreachable_returns_503(microsoft):
    microsoft["network_error"] = True
    with pytest.raises(ServiceUnavailableError) as exc:
        await microsoft_oauth_service.verify_id_token(_token())
    assert exc.value.code == "OAUTH_PROVIDER_UNAVAILABLE"
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_microsoft_error_status_returns_503(microsoft):
    microsoft["status"] = 500
    with pytest.raises(ServiceUnavailableError) as exc:
        await microsoft_oauth_service.verify_id_token(_token())
    assert exc.value.code == "OAUTH_PROVIDER_UNAVAILABLE"
