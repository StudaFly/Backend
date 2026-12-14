"""Microsoft sign-in on the real schema: account lookup, linking and the unverified email rule."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from src.app.models.enums import AccountType
from src.app.models.user import User
from src.app.services import microsoft_oauth_service
from src.app.services.microsoft_oauth_service import MicrosoftIdentity

from tests.db.factories import make_user

TENANT_ID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OBJECT_ID = "00000000-0000-0000-66f3-3332eca7ea81"
MICROSOFT_ID = f"{TENANT_ID}:{OBJECT_ID}"


@pytest.fixture
def microsoft_identity(monkeypatch):
    def use(email: str, *, email_verified: bool = True) -> None:
        identity = MicrosoftIdentity(
            oid=OBJECT_ID,
            tid=TENANT_ID,
            email=email,
            email_verified=email_verified,
            name="Microsoft User",
        )
        monkeypatch.setattr(
            microsoft_oauth_service, "verify_id_token", AsyncMock(return_value=identity)
        )

    return use


async def _microsoft_login(api):
    return await api.post("/auth/oauth/microsoft", json={"idToken": "microsoft-id-token"})


async def test_a_new_microsoft_account_gets_a_working_student_session(api, db, microsoft_identity):
    microsoft_identity("new.student@example.com")

    response = await _microsoft_login(api)
    data = response.json()["data"]
    headers = {"Authorization": f"Bearer {data['accessToken']}"}
    me = await api.get("/users/me", headers=headers)
    refreshed = await api.post("/auth/refresh", json={"refreshToken": data["refreshToken"]})
    user = await db.scalar(select(User).where(User.email == "new.student@example.com"))

    assert response.status_code == 200
    assert data["isNewUser"] is True
    assert data["user"]["accountType"] == "student"
    assert me.status_code == 200
    assert refreshed.status_code == 200
    assert user.microsoft_id == MICROSOFT_ID
    assert user.oauth_provider == "microsoft"
    assert user.email_verified is True


async def test_a_known_microsoft_account_signs_in(api, db, microsoft_identity):
    user = await make_user(db, email="known@example.com", microsoft_id=MICROSOFT_ID)
    await db.commit()
    # The email of the Microsoft account changed meanwhile: the account is still found.
    microsoft_identity("renamed@example.com", email_verified=False)

    response = await _microsoft_login(api)
    data = response.json()["data"]

    assert response.status_code == 200
    assert data["isNewUser"] is False
    assert data["user"]["id"] == str(user.id)


async def test_an_existing_account_is_linked_and_keeps_its_type(api, db, microsoft_identity):
    staff = await make_user(db, AccountType.ORG_STAFF, email="staff@example.com")
    await db.commit()
    microsoft_identity("Staff@Example.com")

    response = await _microsoft_login(api)
    data = response.json()["data"]
    await db.refresh(staff)

    assert response.status_code == 200
    assert data["isNewUser"] is False
    assert data["user"]["id"] == str(staff.id)
    assert data["user"]["accountType"] == "org_staff"
    assert staff.microsoft_id == MICROSOFT_ID


async def test_an_unverified_email_is_not_linked_to_an_existing_account(
    api, db, microsoft_identity
):
    user = await make_user(db, email="victim@example.com")
    await db.commit()
    microsoft_identity("Victim@Example.com", email_verified=False)

    response = await _microsoft_login(api)
    await db.refresh(user)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "OAUTH_EMAIL_NOT_VERIFIED"
    assert user.microsoft_id is None


async def test_an_unverified_email_does_not_create_an_account(api, db, microsoft_identity):
    microsoft_identity("unverified@example.com", email_verified=False)

    response = await _microsoft_login(api)
    count = await db.scalar(
        select(func.count()).select_from(User).where(User.email == "unverified@example.com")
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "OAUTH_EMAIL_NOT_VERIFIED"
    assert count == 0
