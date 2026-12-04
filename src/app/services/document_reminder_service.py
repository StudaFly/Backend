"""Expiry reminders of the documents (US-23), run by the daily maintenance.

One notification per threshold (J-90, J-30, J-7 by default, then "expired"), never twice:
the thresholds already handled are stored in `document_reminders`, reset when the expiry date
changes. When the job catches up (document added 20 days before its expiry, missed days), only
the most urgent threshold is notified; the earlier ones are recorded without notification.

The push goes through Apple and Google: it never contains the document name, only its category.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.config import settings
from src.app.models.document import Document, DocumentReminder
from src.app.models.enums import AccountType, DocumentCategory, NotificationType, UserStatus
from src.app.models.notification import Notification
from src.app.models.user import User
from src.app.services import notification_service

logger = logging.getLogger(__name__)

EXPIRED = "expired"
# A document that expired longer ago than this gets no "expired" push (e.g. an old passport
# kept for the record).
EXPIRED_LOOKBACK_DAYS = 30

CATEGORY_LABELS = {
    DocumentCategory.IDENTITY: "Identité",
    DocumentCategory.VISA_ADMIN: "Visa & Admin",
    DocumentCategory.INSURANCE: "Assurance",
    DocumentCategory.UNIVERSITY: "Université",
    DocumentCategory.OTHER: "Autre",
}


def threshold_name(days: int) -> str:
    return f"J-{days}"


def reminder_days() -> list[int]:
    return sorted({d for d in settings.DOCUMENTS_REMINDER_DAYS if d >= 0}, reverse=True)


@dataclass(frozen=True)
class DueReminder:
    threshold: str
    # Earlier thresholds passed without notification: recorded silently.
    skipped: tuple[str, ...]


def due_reminder(days_left: int, days: list[int]) -> DueReminder | None:
    """The threshold to notify today for a document expiring in `days_left` days."""
    if days_left < 0:
        return DueReminder(EXPIRED, tuple(threshold_name(d) for d in days))
    reached = [d for d in days if days_left <= d]
    if not reached:
        return None
    current = min(reached)
    return DueReminder(
        threshold_name(current), tuple(threshold_name(d) for d in days if d > current)
    )


def message(category: DocumentCategory, days_left: int) -> tuple[NotificationType, str, str]:
    label = CATEGORY_LABELS.get(category, "Autre")
    if days_left < 0:
        return (
            NotificationType.DOCUMENT_EXPIRED,
            "Document expiré",
            f"Un de tes documents (catégorie {label}) a expiré. Pense à le renouveler.",
        )
    if days_left == 0:
        when = "expire aujourd'hui"
    elif days_left == 1:
        when = "expire demain"
    else:
        when = f"expire dans {days_left} jours"
    return (
        NotificationType.DOCUMENT_EXPIRING,
        "Document bientôt expiré",
        f"Un de tes documents (catégorie {label}) {when}.",
    )


async def _record(db: AsyncSession, document_id: uuid.UUID, threshold: str) -> bool:
    """True if the threshold was not recorded yet (and now is)."""
    statement = (
        insert(DocumentReminder)
        .values(document_id=document_id, threshold=threshold)
        .on_conflict_do_nothing(index_elements=["document_id", "threshold"])
        .returning(DocumentReminder.document_id)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None


async def send_expiry_reminders(db: AsyncSession, today: date | None = None) -> int:
    """Creates (then pushes) the due reminders. Idempotent: safe to run several times a day."""
    today = today or date.today()
    days = reminder_days()
    horizon = today + timedelta(days=days[0] if days else 0)
    rows = await db.scalars(
        select(Document)
        .join(User, User.id == Document.owner_id)
        .where(
            Document.expires_at.is_not(None),
            Document.expires_at <= horizon,
            Document.expires_at >= today - timedelta(days=EXPIRED_LOOKBACK_DAYS),
            User.status == UserStatus.ACTIVE,
            User.account_type == AccountType.STUDENT,
        )
    )

    created: list[Notification] = []
    for document in rows:
        days_left = (document.expires_at - today).days
        due = due_reminder(days_left, days)
        if due is None:
            continue
        for skipped in due.skipped:
            await _record(db, document.id, skipped)
        if not await _record(db, document.id, due.threshold):
            continue
        type_, title, body = message(document.category, days_left)
        notification = await notification_service.notify(
            db,
            document.owner_id,
            type_,
            title,
            body,
            {"documentId": str(document.id), "mobilityId": str(document.mobility_id)},
            dedupe_key=f"document:{document.id}:{document.expires_at.isoformat()}:{due.threshold}",
        )
        if notification is not None:
            created.append(notification)
    await db.commit()
    await notification_service.deliver(db, created)
    if created:
        logger.info("Sent %d document expiry reminder(s)", len(created))
    return len(created)
