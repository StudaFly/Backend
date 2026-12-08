import uuid
from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.app.db.base import Base
from src.app.models.enums import DocumentCategory, pg_enum

if TYPE_CHECKING:
    from src.app.models.mobility import Mobility


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    mobility_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("mobilities.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    links: Mapped[list[dict] | None] = mapped_column(JSONB, nullable=True)
    content_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # Set when the task is done by adding a document (e.g. "Scanner son passeport"): the apps
    # offer to add it with this category. The school only sees whether the task is done.
    document_category: Mapped[DocumentCategory | None] = mapped_column(
        pg_enum(DocumentCategory, "document_category"), nullable=True
    )

    mobility: Mapped["Mobility"] = relationship("Mobility", back_populates="tasks")
