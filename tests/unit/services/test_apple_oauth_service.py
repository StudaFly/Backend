"""
Unit tests for apple_oauth_service: identity tokens are signed with a local RSA key, the
client secret with a local P-256 key (.p8), and Apple's endpoints (keys, token, revoke)
are served by an httpx MockTransport.
"""

import time
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jose import jwk, jwt
from src.app.core.exceptions import ServiceUnavailableError, UnauthorizedError
from src.app.services import apple_oauth_service

BUNDLE_ID = "com.studafly.mobile"
SERVICES_ID = "com.studafly.web"
REDIRECT_URI = "https://app.studafly.com/auth/apple"
KID = "apple-key-1"
RAW_NONCE = "raw-nonce-0123456789abcdef"


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


RSA_PEM = _pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))
P8_KEY = ec.generate_private_key(ec.SECP256R1())
P8_PEM = _pem(P8_KEY)
P8_PUBLIC_PEM = (
    P8_KEY.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)


def _public_jwk(kid: str = KID) -> dict:
    public = jwk.construct(RSA_PEM, "RS256").public_key().to_dict()
    return {**public, "kid": kid, "use": "sig", "alg": "RS256"}


def _claims(**overrides) -> dict:
    now = int(time.time())
    claims = {
        "iss": "https://appleid.apple.com",
        "aud": BUNDLE_ID,
        "sub": "001234.apple-sub.0987",
        "email": "abc123@privaterelay.appleid.com",
        "email_verified": "true",
        "is_private_email": "true",
        "nonce": apple_oauth_service.hash_nonce(RAW_NONCE),
        "iat": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    return claims


def _token(claims: dict | None = None, *, kid: str = KID) -> str:
    return jwt.encode(claims or _claims(), RSA_PEM, algorithm="RS256", headers={"kid": kid})


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    settings = apple_oauth_service.settings
    monkeypatch.setattr(settings, "APPLE_CLIENT_ID", BUNDLE_ID)
    monkeypatch.setattr(settings, "APPLE_WEB_CLIENT_ID", SERVICES_ID)
    monkeypatch.setattr(settings, "APPLE_WEB_REDIRECT_URI", REDIRECT_URI)
    monkeypatch.setattr(settings, "APPLE_TEAM_ID", "TEAM123456")
    monkeypatch.setattr(settings, "APPLE_KEY_ID", "KEY1234567")
    # As it usually lands in a .env file: one line with escaped newlines.
    monkeypatch.setattr(settings, "APPLE_PRIVATE_KEY", P8_PEM.replace("\n", "\\n"))
    monkeypatch.setitem(apple_oauth_service._keys_cache, "keys", [])
    monkeypatch.setitem(apple_oauth_service._keys_cache, "expires_at", 0.0)


@pytest.fixture
def apple(monkeypatch):
    """Fake Apple endpoints. Tests tweak `state` to change the answers."""
    state = {
        "keys": [_public_jwk()],
        "keys_calls": 0,
        "token_status": 200,
        "token_body": {"refresh_token": "apple-refresh-token", "id_token": "x"},
        "revoke_status": 200,
        "requests": [],
        "network_error": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if state["network_error"]:
            raise httpx.ConnectError("boom", request=request)
        if request.url == apple_oauth_service.APPLE_KEYS_URL:
            state["keys_calls"] += 1
            return httpx.Response(200, json={"keys": state["keys"]})
        state["requests"].append(request)
        if request.url == apple_oauth_service.APPLE_TOKEN_URL:
            return httpx.Response(state["token_status"], json=state["token_body"])
        if request.url == apple_oauth_service.APPLE_REVOKE_URL:
            return httpx.Response(state["revoke_status"])
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        apple_oauth_service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    return state


def _form(request: httpx.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


# ── verify_id_token ────────────────────────────────────────────────────────


async def test_a_native_token_returns_the_identity(apple):
    identity = await apple_oauth_service.verify_id_token(_token(), RAW_NONCE)

    assert identity.sub == "001234.apple-sub.0987"
    assert identity.email == "abc123@privaterelay.appleid.com"
    assert identity.email_verified is True
    assert identity.client_id == BUNDLE_ID


async def test_a_web_token_is_accepted_for_the_services_id(apple):
    identity = await apple_oauth_service.verify_id_token(
        _token(_claims(aud=SERVICES_ID, email_verified=True)), RAW_NONCE
    )

    assert identity.client_id == SERVICES_ID
    assert identity.email_verified is True


async def test_the_email_may_be_missing(apple):
    claims = _claims()
    del claims["email"], claims["email_verified"]

    identity = await apple_oauth_service.verify_id_token(_token(claims), RAW_NONCE)

    assert identity.email is None
    assert identity.email_verified is False


@pytest.mark.parametrize(
    "claims",
    [
        _claims(aud="com.someone.else"),
        _claims(iss="https://accounts.google.com"),
        _claims(exp=int(time.time()) - 10),
        _claims(nonce=apple_oauth_service.hash_nonce("another-nonce-0123456")),
        _claims(nonce=None),
        _claims(sub=""),
    ],
    ids=["audience", "issuer", "expired", "nonce", "no-nonce", "no-sub"],
)
async def test_an_invalid_token_is_rejected(apple, claims):
    with pytest.raises(UnauthorizedError):
        await apple_oauth_service.verify_id_token(_token(claims), RAW_NONCE)


async def test_a_malformed_token_is_rejected(apple):
    with pytest.raises(UnauthorizedError):
        await apple_oauth_service.verify_id_token("not-a-jwt", RAW_NONCE)


async def test_keys_are_cached_then_refreshed_for_an_unknown_kid(apple):
    await apple_oauth_service.verify_id_token(_token(), RAW_NONCE)
    await apple_oauth_service.verify_id_token(_token(), RAW_NONCE)
    assert apple["keys_calls"] == 1

    apple["keys"] = [_public_jwk("rotated-key")]
    await apple_oauth_service.verify_id_token(_token(kid="rotated-key"), RAW_NONCE)
    assert apple["keys_calls"] == 2


async def test_an_unknown_kid_is_rejected_after_refresh(apple):
    with pytest.raises(UnauthorizedError):
        await apple_oauth_service.verify_id_token(_token(kid="unknown"), RAW_NONCE)


async def test_apple_unreachable_is_a_service_error(apple):
    apple["network_error"] = True
    with pytest.raises(ServiceUnavailableError):
        await apple_oauth_service.verify_id_token(_token(), RAW_NONCE)


async def test_not_configured(monkeypatch, apple):
    monkeypatch.setattr(apple_oauth_service.settings, "APPLE_CLIENT_ID", "")
    monkeypatch.setattr(apple_oauth_service.settings, "APPLE_WEB_CLIENT_ID", "")
    with pytest.raises(ServiceUnavailableError) as exc:
        await apple_oauth_service.verify_id_token(_token(), RAW_NONCE)
    assert exc.value.code == "OAUTH_NOT_CONFIGURED"


# ── exchange_code / revoke_token ───────────────────────────────────────────


async def test_a_native_code_is_exchanged_with_a_signed_client_secret(apple):
    refresh_token = await apple_oauth_service.exchange_code("auth-code", BUNDLE_ID)

    form = _form(apple["requests"][0])
    assert refresh_token == "apple-refresh-token"
    assert form["client_id"] == BUNDLE_ID
    assert form["code"] == "auth-code"
    assert form["grant_type"] == "authorization_code"
    assert "redirect_uri" not in form
    secret = jwt.decode(
        form["client_secret"],
        P8_PUBLIC_PEM,
        algorithms=["ES256"],
        audience="https://appleid.apple.com",
    )
    assert secret["iss"] == "TEAM123456"
    assert secret["sub"] == BUNDLE_ID
    assert jwt.get_unverified_header(form["client_secret"])["kid"] == "KEY1234567"


async def test_the_key_may_be_only_the_base64_body_of_the_p8(monkeypatch, apple):
    body = "".join(line for line in P8_PEM.splitlines() if "-----" not in line)
    monkeypatch.setattr(apple_oauth_service.settings, "APPLE_PRIVATE_KEY", body)

    await apple_oauth_service.exchange_code("auth-code", BUNDLE_ID)

    secret = _form(apple["requests"][0])["client_secret"]
    jwt.decode(secret, P8_PUBLIC_PEM, algorithms=["ES256"], audience="https://appleid.apple.com")


async def test_a_web_code_is_exchanged_with_the_redirect_uri(apple):
    await apple_oauth_service.exchange_code("auth-code", SERVICES_ID)

    form = _form(apple["requests"][0])
    assert form["client_id"] == SERVICES_ID
    assert form["redirect_uri"] == REDIRECT_URI


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (400, {"error": "invalid_grant"}, UnauthorizedError),
        (200, {"id_token": "x"}, UnauthorizedError),
        (503, {}, ServiceUnavailableError),
    ],
    ids=["rejected", "no-refresh-token", "apple-down"],
)
async def test_a_failed_exchange(apple, status, body, error):
    apple["token_status"], apple["token_body"] = status, body
    with pytest.raises(error):
        await apple_oauth_service.exchange_code("auth-code", BUNDLE_ID)


async def test_exchange_needs_the_signing_key(monkeypatch, apple):
    monkeypatch.setattr(apple_oauth_service.settings, "APPLE_PRIVATE_KEY", "")
    with pytest.raises(ServiceUnavailableError) as exc:
        await apple_oauth_service.exchange_code("auth-code", BUNDLE_ID)
    assert exc.value.code == "OAUTH_NOT_CONFIGURED"
    assert apple["requests"] == []


async def test_revoke_sends_the_refresh_token(apple):
    await apple_oauth_service.revoke_token("apple-refresh-token", SERVICES_ID)

    form = _form(apple["requests"][0])
    assert apple["requests"][0].url == apple_oauth_service.APPLE_REVOKE_URL
    assert form["client_id"] == SERVICES_ID
    assert form["token"] == "apple-refresh-token"
    assert form["token_type_hint"] == "refresh_token"


async def test_a_failed_revoke_raises(apple):
    apple["revoke_status"] = 400
    with pytest.raises(ServiceUnavailableError):
        await apple_oauth_service.revoke_token("apple-refresh-token", BUNDLE_ID)
