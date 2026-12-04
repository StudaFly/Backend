import uuid
from datetime import date, datetime, timedelta

from pydantic import Field, computed_field, field_validator

from src.app.core.config import settings
from src.app.models.enums import DocumentCategory, DocumentStatus
from src.app.schemas.common import StrictInput, StudaFlyBaseModel


def document_status(expires_at: date | None, today: date | None = None) -> DocumentStatus:
    if expires_at is None:
        return DocumentStatus.NO_EXPIRY
    today = today or date.today()
    if expires_at < today:
        return DocumentStatus.EXPIRED
    if expires_at <= today + timedelta(days=settings.DOCUMENTS_EXPIRING_SOON_DAYS):
        return DocumentStatus.EXPIRING_SOON
    return DocumentStatus.VALID


class DocumentRead(StudaFlyBaseModel):
    """Metadata only: the content is served by GET /documents/{id}/content."""

    id: uuid.UUID
    mobility_id: uuid.UUID
    checklist_task_id: uuid.UUID | None
    display_name: str
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    category: DocumentCategory
    expires_at: date | None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def status(self) -> DocumentStatus:
        return document_status(self.expires_at)

    @computed_field(alias="daysUntilExpiry")
    @property
    def days_until_expiry(self) -> int | None:
        return (self.expires_at - date.today()).days if self.expires_at else None


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


class DocumentUpdate(StrictInput):
    display_name: str | None = Field(default=None, max_length=255)
    category: DocumentCategory | None = None
    expires_at: date | None = None
    checklist_task_id: uuid.UUID | None = None
    # Moves the document to another of the student's mobilities.
    mobility_id: uuid.UUID | None = None

    _strip_name = field_validator("display_name")(_clean_name)


class DocumentUsage(StudaFlyBaseModel):
    used_bytes: int
    quota_bytes: int
    max_file_bytes: int
    count: int
