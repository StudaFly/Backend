"""Sign in with Apple on the real schema: sessions, account linking and token revocation."""

from unittest.mock import AsyncMock

import pytest
from src.app.core.crypto import decrypt_secret
from src.app.models.enums import AccountType, UserStatus
from src.app.models.user import User
from src.app.services import apple_oauth_service
from src.app.services.apple_oauth_service import AppleIdentity

from tests.db.factories import make_user

APPLE_PAYLOAD = {
    "idToken": "apple-id-token",
    "authorizationCode": "apple-code",
    "nonce": "raw-nonce-0123456789",
    "firstName": "Lucas",
    "lastName": "Martin",
}


@pytest.fixture
def apple(monkeypatch):
    revoke = AsyncMock()
    monkeypatch.setattr(
        apple_oauth_service, "exchange_code", AsyncMock(return_value="apple-refresh")
    )
    monkeypatch.setattr(apple_oauth_service, "revoke_token", revoke)

    def use(email: str | None, sub: str = "apple-sub-1") -> AsyncMock:
        identity = AppleIdentity(
            sub=sub, email=email, email_verified=True, client_id="com.studafly.mobile"
        )
        monkeypatch.setattr(
            apple_oauth_service, "verify_id_token", AsyncMock(return_value=identity)
        )
        return revoke

    return use


async def _apple_login(api, **overrides):
    return await api.post("/auth/oauth/apple", json={**APPLE_PAYLOAD, **overrides})


async def test_a_new_apple_account_gets_a_working_student_session(api, db, apple):
    apple("abc@privaterelay.appleid.com")

    response = await _apple_login(api)
    data = response.json()["data"]
    me = await api.get("/users/me", headers={"Authorization": f"Bearer {data['accessToken']}"})

    assert response.status_code == 200
    assert data["isNewUser"] is True
    assert data["user"]["accountType"] == "student"
    assert data["user"]["oauthProvider"] == "apple"
    assert me.json()["data"]["name"] == "Lucas Martin"
    user = await db.get(User, data["user"]["id"])
    assert decrypt_secret(user.apple_refresh_token) == "apple-refresh"


async def test_the_next_sign_in_finds_the_account_without_email(api, apple):
    apple("abc@privaterelay.appleid.com")
    first = (await _apple_login(api)).json()["data"]
    apple(None)

    second = await _apple_login(api, firstName=None, lastName=None)

    assert second.status_code == 200
    assert second.json()["data"]["isNewUser"] is False
    assert second.json()["data"]["user"]["id"] == first["user"]["id"]


async def test_an_existing_account_is_linked_and_keeps_its_type(api, db, apple):
    staff = await make_user(db, AccountType.ORG_STAFF, email="staff@example.com")
    await db.commit()
    apple("Staff@Example.com")

    data = (await _apple_login(api)).json()["data"]

    assert data["isNewUser"] is False
    assert data["user"]["id"] == str(staff.id)
    assert data["user"]["accountType"] == "org_staff"


async def test_deleting_the_account_revokes_the_apple_token(api, db, apple):
    revoke = apple("abc@privaterelay.appleid.com")
    data = (await _apple_login(api)).json()["data"]

    deleted = await api.delete(
        "/users/me", headers={"Authorization": f"Bearer {data['accessToken']}"}
    )

    assert deleted.status_code == 204
    revoke.assert_awaited_once_with("apple-refresh", "com.studafly.mobile")
    user = await db.get(User, data["user"]["id"])
    await db.refresh(user)
    assert user.status == UserStatus.PENDING_DELETION
    assert user.apple_refresh_token is None
