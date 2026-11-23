"""
Unit tests for auth_service.apple_login / revoke_apple_authorization: account creation,
retrieval, linking and token storage. Apple is mocked (see test_apple_oauth_service.py),
as is the database.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError
from src.app.core.crypto import decrypt_secret, encrypt_secret
from src.app.core.exceptions import ServiceUnavailableError, StudaFlyException, UnauthorizedError
from src.app.models.enums import AccountType, UserStatus
from src.app.models.user import User
from src.app.schemas.user import AppleAuthRequest
from src.app.services import auth_service
from src.app.services.apple_oauth_service import AppleIdentity

IDENTITY = AppleIdentity(
    sub="apple-sub-123",
    email="lucas@icloud.com",
    email_verified=True,
    client_id="com.studafly.mobile",
)
NONCE = "raw-nonce-0123456789"


def _payload(**overrides) -> AppleAuthRequest:
    fields = {"id_token": "tok", "authorization_code": "code", "nonce": NONCE}
    fields.update(overrides)
    return AppleAuthRequest(**fields)


def _user(**overrides) -> User:
    fields = {
        "id": uuid.uuid4(),
        "email": "lucas@icloud.com",
        "password_hash": "bcrypt-hash",
        "name": "Lucas M.",
        "account_type": AccountType.STUDENT,
        "status": UserStatus.ACTIVE,
        "email_verified": False,
        "oauth_provider": None,
        "apple_id": None,
        "enable_notifications": True,
        "created_at": datetime(2026, 1, 1),
    }
    fields.update(overrides)
    return User(**fields)


def _db(*scalar_results):
    db = AsyncMock()
    db.scalar.side_effect = list(scalar_results)
    db.add = MagicMock()

    async def fake_refresh(user):
        user.id = user.id or uuid.uuid4()
        user.account_type = user.account_type or AccountType.STUDENT
        user.status = user.status or UserStatus.ACTIVE
        user.created_at = user.created_at or datetime(2026, 11, 23)

    db.refresh.side_effect = fake_refresh
    return db


async def _fake_issue_tokens(db, user, is_new_user=False, **_):
    return SimpleNamespace(
        user=user, is_new_user=is_new_user, access_token="access", refresh_token="refresh"
    )


@pytest.fixture(autouse=True)
def apple():
    service = auth_service.apple_oauth_service
    with (
        patch.object(
            service, "verify_id_token", new_callable=AsyncMock, return_value=IDENTITY
        ) as verify,
        patch.object(
            service, "exchange_code", new_callable=AsyncMock, return_value="apple-refresh"
        ) as exchange,
        patch.object(service, "revoke_token", new_callable=AsyncMock) as revoke,
        patch.object(auth_service, "issue_tokens", side_effect=_fake_issue_tokens),
    ):
        yield {"verify": verify, "exchange": exchange, "revoke": revoke}


async def test_first_sign_in_creates_account_with_the_shared_name(apple):
    db = _db(None, None)

    auth = await auth_service.apple_login(db, _payload(first_name="Lucas ", last_name="Martin"))

    created = db.add.call_args.args[0]
    apple["verify"].assert_awaited_once_with("tok", NONCE)
    apple["exchange"].assert_awaited_once_with("code", "com.studafly.mobile")
    assert created.email == "lucas@icloud.com"
    assert created.name == "Lucas Martin"
    assert created.password_hash is None
    assert created.apple_id == "apple-sub-123"
    assert created.oauth_provider == "apple"
    assert created.email_verified is True
    assert decrypt_secret(created.apple_refresh_token) == "apple-refresh"
    assert created.apple_token_client_id == "com.studafly.mobile"
    assert auth.is_new_user is True


async def test_name_falls_back_to_email_prefix():
    db = _db(None, None)

    await auth_service.apple_login(db, _payload())

    assert db.add.call_args.args[0].name == "lucas"


async def test_known_apple_account_signs_in_and_stores_the_new_token(apple):
    apple["verify"].return_value = AppleIdentity(
        sub="apple-sub-123", email=None, email_verified=False, client_id="com.studafly.web"
    )
    existing = _user(apple_id="apple-sub-123", oauth_provider="apple")
    db = _db(existing)

    auth = await auth_service.apple_login(db, _payload())

    assert auth.user.id == existing.id
    assert auth.is_new_user is False
    assert existing.apple_token_client_id == "com.studafly.web"
    assert decrypt_secret(existing.apple_refresh_token) == "apple-refresh"
    db.add.assert_not_called()


async def test_existing_email_account_is_linked():
    existing = _user(oauth_provider="google")
    db = _db(None, existing)

    auth = await auth_service.apple_login(db, _payload())

    assert existing.apple_id == "apple-sub-123"
    assert existing.email_verified is True
    assert existing.oauth_provider == "google"
    assert existing.password_hash == "bcrypt-hash"
    assert auth.user.id == existing.id
    db.add.assert_not_called()


async def test_an_unverified_email_creates_a_separate_account(apple):
    apple["verify"].return_value = AppleIdentity(
        sub="s", email="lucas@icloud.com", email_verified=False, client_id="com.studafly.mobile"
    )
    db = _db(None)

    auth = await auth_service.apple_login(db, _payload())

    assert db.scalar.await_count == 1
    assert auth.is_new_user is True
    assert db.add.call_args.args[0].email_verified is False


async def test_a_new_account_needs_an_email(apple):
    apple["verify"].return_value = AppleIdentity(
        sub="s", email=None, email_verified=False, client_id="com.studafly.mobile"
    )

    with pytest.raises(UnauthorizedError):
        await auth_service.apple_login(_db(None), _payload())


async def test_a_suspended_account_cannot_sign_in():
    db = _db(_user(apple_id="apple-sub-123", status=UserStatus.SUSPENDED))

    with pytest.raises(StudaFlyException) as exc:
        await auth_service.apple_login(db, _payload())
    assert exc.value.code == "ACCOUNT_SUSPENDED"


async def test_a_rejected_code_stops_the_sign_in(apple):
    apple["exchange"].side_effect = UnauthorizedError("Invalid or expired Apple authorization code")
    db = _db()

    with pytest.raises(UnauthorizedError):
        await auth_service.apple_login(db, _payload())
    db.scalar.assert_not_awaited()


async def test_concurrent_first_sign_in_retries_lookup():
    created_meanwhile = _user(apple_id="apple-sub-123", oauth_provider="apple")
    db = _db(None, None, created_meanwhile)
    db.commit.side_effect = [IntegrityError("INSERT", {}, Exception("duplicate")), None]

    auth = await auth_service.apple_login(db, _payload())

    db.rollback.assert_awaited_once()
    assert auth.user.id == created_meanwhile.id
    assert auth.is_new_user is False


def test_the_nonce_is_required():
    with pytest.raises(ValueError):
        AppleAuthRequest(id_token="tok", authorization_code="code", nonce="")


# ── revoke_apple_authorization ─────────────────────────────────────────────


async def test_revocation_clears_the_stored_token(apple):
    user = _user(
        apple_refresh_token=encrypt_secret("apple-refresh"),
        apple_token_client_id="com.studafly.web",
    )

    await auth_service.revoke_apple_authorization(user)

    apple["revoke"].assert_awaited_once_with("apple-refresh", "com.studafly.web")
    assert user.apple_refresh_token is None
    assert user.apple_token_client_id is None


async def test_revocation_is_skipped_without_token(apple):
    await auth_service.revoke_apple_authorization(_user())

    apple["revoke"].assert_not_awaited()


async def test_a_failed_revocation_does_not_raise(apple):
    apple["revoke"].side_effect = ServiceUnavailableError("Apple is unreachable")
    user = _user(
        apple_refresh_token=encrypt_secret("apple-refresh"),
        apple_token_client_id="com.studafly.mobile",
    )

    await auth_service.revoke_apple_authorization(user)

    assert user.apple_refresh_token is not None
