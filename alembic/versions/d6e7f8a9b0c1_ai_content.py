"""ai_content

AI-generated content (checklist, guide, tips, departure plan) per destination, mobility type,
locale and prompt version.

Revision ID: d6e7f8a9b0c1
Revises: c5d6e7f8a9b0
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d6e7f8a9b0c1"
down_revision: str | None = "c5d6e7f8a9b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_content",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("mobility_type", sa.String(length=50), server_default="", nullable=False),
        sa.Column("locale", sa.String(length=10), nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["destination_id"], ["destinations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "kind",
            "destination_id",
            "mobility_type",
            "locale",
            "prompt_version",
            name="uq_ai_content_key",
        ),
    )
    op.create_index(op.f("ix_ai_content_destination_id"), "ai_content", ["destination_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_ai_content_destination_id"), table_name="ai_content")
    op.drop_table("ai_content")
