"""Expiry reminders of the documents (US-23): once per threshold, nothing sensitive in the push."""

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from src.app.models.document import DocumentReminder
from src.app.models.enums import AccountType, DocumentCategory, PushPlatform, UserStatus
from src.app.models.notification import Notification
from src.app.models.push_token import PushToken
from src.app.services import document_reminder_service

from tests.db.factories import (
    auth_headers,
    make_destination,
    make_document,
    make_mobility,
    make_user,
)

TODAY = date(2027, 3, 1)


@pytest.fixture
async def student(db):
    user = await make_user(db, name="Lucas")
    mobility = await make_mobility(db, user, await make_destination(db))
    db.add(PushToken(user_id=user.id, token="ExponentPushToken[lucas]", platform=PushPlatform.IOS))
    await db.commit()
    return user, mobility


async def _document(db, mobility, days_left: int, **fields):
    return await make_document(
        db,
        mobility,
        display_name=fields.pop("display_name", "Passeport Lucas Martin"),
        expires_at=TODAY + timedelta(days=days_left),
        **fields,
    )


async def _thresholds(db, document_id) -> set[str]:
    return set(
        await db.scalars(
            select(DocumentReminder.threshold).where(DocumentReminder.document_id == document_id)
        )
    )


async def _run(db, today=TODAY) -> int:
    return await document_reminder_service.send_expiry_reminders(db, today)


async def test_a_reminder_is_sent_once_per_threshold(db, student, expo):
    user, mobility = student
    document = await _document(db, mobility, 30, category=DocumentCategory.VISA_ADMIN)

    assert await _run(db) == 1
    assert await _run(db) == 0  # same day: idempotent
    assert await _run(db, TODAY + timedelta(days=5)) == 0  # still in the J-30 window
    assert await _run(db, TODAY + timedelta(days=23)) == 1  # J-7
    assert await _run(db, TODAY + timedelta(days=31)) == 1  # expired
    assert await _run(db, TODAY + timedelta(days=32)) == 0

    notifications = list(await db.scalars(select(Notification).order_by(Notification.created_at)))
    assert [n.type for n in notifications] == [
        "document_expiring",
        "document_expiring",
        "document_expired",
    ]
    assert (
        notifications[0].body
        == "Un de tes documents (catégorie Visa & Admin) expire dans 30 jours."
    )
    assert notifications[0].data == {
        "documentId": str(document.id),
        "mobilityId": str(mobility.id),
    }
    # J-90 was already past when the document was added: recorded, never notified.
    assert await _thresholds(db, document.id) == {"J-90", "J-30", "J-7", "expired"}

    # The push goes through Apple / Google: no document name.
    assert len(expo) == 3
    for push in expo:
        assert "Lucas" not in str(push) and "Passeport" not in str(push)
        assert push["to"] == "ExponentPushToken[lucas]"


async def test_changing_the_expiry_date_resets_the_reminders(api, db, student, expo):
    user, mobility = student
    document = await _document(db, mobility, 5)
    document_id, headers = document.id, auth_headers(user)
    assert await _run(db) == 1

    renewed = TODAY + timedelta(days=60)
    response = await api.patch(
        f"/documents/{document_id}",
        json={"expiresAt": renewed.isoformat()},
        headers=headers,
    )
    assert response.status_code == 200
    db.expire_all()  # the PATCH went through another session
    assert await _thresholds(db, document_id) == set()

    assert await _run(db) == 1  # 60 days left: J-90 applies again
    assert await _run(db, renewed - timedelta(days=31)) == 0
    assert await _run(db, renewed - timedelta(days=30)) == 1
    assert await _run(db, renewed - timedelta(days=7)) == 1


async def test_documents_without_expiry_or_far_away_are_ignored(db, student, expo):
    _, mobility = student
    await make_document(db, mobility)
    await _document(db, mobility, 200)

    assert await _run(db) == 0
    assert await db.scalar(select(func.count()).select_from(DocumentReminder)) == 0


async def test_long_expired_documents_are_not_notified(db, student, expo):
    _, mobility = student
    await _document(db, mobility, -31)

    assert await _run(db) == 0


async def test_only_active_students_are_reminded(db, student, expo):
    user, mobility = student
    await _document(db, mobility, 7)
    user.status = UserStatus.PENDING_DELETION
    await db.commit()

    assert await _run(db) == 0


async def test_push_respects_the_notification_setting(db, student, expo):
    user, mobility = student
    user.enable_notifications = False
    await db.commit()
    await _document(db, mobility, 7)

    assert await _run(db) == 1  # in-app notification
    assert expo == []


async def test_thresholds_are_configurable(db, student, expo, monkeypatch):
    from src.app.core.config import settings

    _, mobility = student
    monkeypatch.setattr(settings, "DOCUMENTS_REMINDER_DAYS", [60, 14])
    document = await _document(db, mobility, 50)

    assert await _run(db) == 1
    assert await _thresholds(db, document.id) == {"J-60"}


async def test_staff_accounts_are_never_reminded(db, expo):
    staff = await make_user(db, AccountType.ORG_STAFF)
    mobility = await make_mobility(db, staff, await make_destination(db))
    await db.commit()
    await _document(db, mobility, 7)

    assert await _run(db) == 0
