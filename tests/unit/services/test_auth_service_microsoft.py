"""
Unit tests for auth_service.microsoft_login: account creation, retrieval and linking.
Microsoft verification is mocked (see test_microsoft_oauth_service.py), as is the database.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError
from src.app.core.exceptions import StudaFlyException, UnauthorizedError
from src.app.models.enums import AccountType, UserStatus
from src.app.models.user import User
from src.app.schemas.user import MicrosoftAuthRequest
from src.app.services import auth_service
from src.app.services.microsoft_oauth_service import MicrosoftIdentity

TENANT_ID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OBJECT_ID = "00000000-0000-0000-66f3-3332eca7ea81"
MICROSOFT_ID = f"{TENANT_ID}:{OBJECT_ID}"

IDENTITY = MicrosoftIdentity(
    oid=OBJECT_ID,
    tid=TENANT_ID,
    email="Lucas@Contoso.com",
    email_verified=True,
    name="Lucas Martin",
)
UNVERIFIED_IDENTITY = MicrosoftIdentity(
    oid=OBJECT_ID,
    tid=TENANT_ID,
    email="Lucas@Contoso.com",
    email_verified=False,
    name="Lucas Martin",
)
REQUEST = MicrosoftAuthRequest(id_token="tok")


def _user(**overrides) -> User:
    fields = {
        "id": uuid.uuid4(),
        "email": "lucas@contoso.com",
        "password_hash": "bcrypt-hash",
        "name": "Lucas M.",
        "account_type": AccountType.STUDENT,
        "status": UserStatus.ACTIVE,
        "email_verified": False,
        "oauth_provider": None,
        "microsoft_id": None,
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
        # Column defaults are applied by the database on INSERT.
        user.id = user.id or uuid.uuid4()
        user.account_type = user.account_type or AccountType.STUDENT
        user.status = user.status or UserStatus.ACTIVE
        user.enable_notifications = user.enable_notifications is not False
        user.created_at = user.created_at or datetime(2026, 12, 10)

    db.refresh.side_effect = fake_refresh
    return db


async def _fake_issue_tokens(db, user, is_new_user=False, **_):
    return SimpleNamespace(
        user=user, is_new_user=is_new_user, access_token="access", refresh_token="refresh"
    )


@pytest.fixture(autouse=True)
def microsoft():
    with (
        patch.object(
            auth_service.microsoft_oauth_service,
            "verify_id_token",
            new_callable=AsyncMock,
            return_value=IDENTITY,
        ) as verify,
        patch.object(auth_service, "issue_tokens", side_effect=_fake_issue_tokens),
    ):
        yield {"verify": verify}


@pytest.mark.asyncio
async def test_id_token_is_verified(microsoft):
    db = _db(None, None)

    await auth_service.microsoft_login(db, MicrosoftAuthRequest(id_token="native-token"))

    microsoft["verify"].assert_awaited_once_with("native-token")


@pytest.mark.asyncio
async def test_first_sign_in_creates_account():
    db = _db(None, None)

    auth = await auth_service.microsoft_login(db, REQUEST)

    created = db.add.call_args.args[0]
    assert created.email == "Lucas@Contoso.com"
    assert created.name == "Lucas Martin"
    assert created.password_hash is None
    assert created.microsoft_id == MICROSOFT_ID
    assert created.oauth_provider == "microsoft"
    assert created.email_verified is True
    assert created.account_type == AccountType.STUDENT
    assert created.last_login_at is not None
    assert auth.is_new_user is True
    assert auth.access_token and auth.refresh_token


@pytest.mark.asyncio
async def test_name_falls_back_to_email_prefix(microsoft):
    microsoft["verify"].return_value = MicrosoftIdentity(
        oid="o", tid="t", email="anna@uni.fr", email_verified=True, name=None
    )
    db = _db(None, None)

    await auth_service.microsoft_login(db, REQUEST)

    assert db.add.call_args.args[0].name == "anna"


@pytest.mark.asyncio
async def test_known_microsoft_account_signs_in():
    existing = _user(microsoft_id=MICROSOFT_ID, oauth_provider="microsoft", email_verified=True)
    db = _db(existing)

    auth = await auth_service.microsoft_login(db, REQUEST)

    assert auth.user.id == existing.id
    assert auth.is_new_user is False
    assert existing.last_login_at is not None
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_known_microsoft_account_signs_in_even_if_email_unverified(microsoft):
    microsoft["verify"].return_value = UNVERIFIED_IDENTITY
    existing = _user(microsoft_id=MICROSOFT_ID, oauth_provider="microsoft")
    db = _db(existing)

    auth = await auth_service.microsoft_login(db, REQUEST)

    assert auth.user.id == existing.id
    assert auth.is_new_user is False
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_existing_email_account_is_linked():
    existing = _user()
    db = _db(None, existing)

    auth = await auth_service.microsoft_login(db, REQUEST)

    assert existing.microsoft_id == MICROSOFT_ID
    assert existing.email_verified is True
    assert existing.oauth_provider == "microsoft"
    assert existing.password_hash == "bcrypt-hash"
    db.add.assert_not_called()
    assert auth.user.id == existing.id
    assert auth.is_new_user is False


@pytest.mark.asyncio
async def test_linking_keeps_the_original_provider():
    existing = _user(oauth_provider="google")
    db = _db(None, existing)

    await auth_service.microsoft_login(db, REQUEST)

    assert existing.oauth_provider == "google"
    assert existing.microsoft_id == MICROSOFT_ID


@pytest.mark.asyncio
async def test_unverified_email_is_not_linked_to_an_existing_account(microsoft):
    microsoft["verify"].return_value = UNVERIFIED_IDENTITY
    existing = _user()
    db = _db(None, existing)

    with pytest.raises(UnauthorizedError) as error:
        await auth_service.microsoft_login(db, REQUEST)

    assert error.value.code == "OAUTH_EMAIL_NOT_VERIFIED"
    assert error.value.status_code == 401
    assert existing.microsoft_id is None
    # Only the microsoft_id lookup ran: the email is never even looked up.
    assert db.scalar.await_count == 1
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_unverified_email_does_not_create_an_account(microsoft):
    microsoft["verify"].return_value = UNVERIFIED_IDENTITY
    db = _db(None, None)

    with pytest.raises(UnauthorizedError) as error:
        await auth_service.microsoft_login(db, REQUEST)

    assert error.value.code == "OAUTH_EMAIL_NOT_VERIFIED"
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_first_sign_in_retries_lookup():
    created_meanwhile = _user(microsoft_id=MICROSOFT_ID, oauth_provider="microsoft")
    db = _db(None, None, created_meanwhile)
    db.commit.side_effect = [IntegrityError("INSERT", {}, Exception("duplicate")), None]

    auth = await auth_service.microsoft_login(db, REQUEST)

    db.rollback.assert_awaited_once()
    assert auth.user.id == created_meanwhile.id
    assert auth.is_new_user is False


@pytest.mark.asyncio
async def test_suspended_microsoft_account_is_refused():
    existing = _user(microsoft_id=MICROSOFT_ID, status=UserStatus.SUSPENDED)
    db = _db(existing)

    with pytest.raises(StudaFlyException) as error:
        await auth_service.microsoft_login(db, REQUEST)

    assert error.value.code == "ACCOUNT_SUSPENDED"
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_account_pending_deletion_is_not_linked():
    existing = _user(status=UserStatus.PENDING_DELETION)
    db = _db(None, existing)

    with pytest.raises(StudaFlyException) as error:
        await auth_service.microsoft_login(db, REQUEST)

    assert error.value.code == "ACCOUNT_PENDING_DELETION"
    assert existing.microsoft_id is None
    db.commit.assert_not_awaited()
