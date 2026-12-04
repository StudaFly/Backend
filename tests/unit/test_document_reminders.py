"""Which expiry reminder is due, and its wording (no database needed)."""

import pytest
from src.app.models.enums import DocumentCategory, NotificationType
from src.app.services.document_reminder_service import DueReminder, due_reminder, message

DAYS = [90, 30, 7]


@pytest.mark.parametrize(
    "days_left,expected",
    [
        (120, None),
        (91, None),
        (90, DueReminder("J-90", ())),
        (45, DueReminder("J-90", ())),
        (30, DueReminder("J-30", ("J-90",))),
        # Added 20 days before the expiry: only J-30 is notified, J-90 is skipped.
        (20, DueReminder("J-30", ("J-90",))),
        (7, DueReminder("J-7", ("J-90", "J-30"))),
        (0, DueReminder("J-7", ("J-90", "J-30"))),
        (-1, DueReminder("expired", ("J-90", "J-30", "J-7"))),
    ],
)
def test_due_reminder(days_left, expected):
    assert due_reminder(days_left, DAYS) == expected


def test_without_thresholds_only_the_expiry_is_notified():
    assert due_reminder(3, []) is None
    assert due_reminder(-1, []) == DueReminder("expired", ())


@pytest.mark.parametrize(
    "days_left,type_,body",
    [
        (30, NotificationType.DOCUMENT_EXPIRING, "expire dans 30 jours."),
        (1, NotificationType.DOCUMENT_EXPIRING, "expire demain."),
        (0, NotificationType.DOCUMENT_EXPIRING, "expire aujourd'hui."),
        (-2, NotificationType.DOCUMENT_EXPIRED, "a expiré. Pense à le renouveler."),
    ],
)
def test_the_message_names_the_category_only(days_left, type_, body):
    notification_type, title, text = message(DocumentCategory.VISA_ADMIN, days_left)

    assert notification_type == type_
    assert title
    assert text == f"Un de tes documents (catégorie Visa & Admin) {body}"
