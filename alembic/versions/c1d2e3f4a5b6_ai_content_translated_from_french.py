"""ai_content_translated_from_french

Every AI content is generated once in French, then translated: the English and Spanish rows
point to their French source (source_id) and are deleted with it. Content written directly in
another language (source_id null) is no longer served. Checklist translations move from
ai_content_translations into ai_content, so that table is dropped (it only held a cache).

Revision ID: c1d2e3f4a5b6
Revises: c0d1e2f3a4b5
Create Date: 2026-12-07 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c1d2e3f4a5b6"
down_revision: str | None = "c0d1e2f3a4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_content", sa.Column("source_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_ai_content_source_id",
        "ai_content",
        "ai_content",
        ["source_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_ai_content_source_id", "ai_content", ["source_id"])
    op.drop_table("ai_content_translations")


def downgrade() -> None:
    op.create_table(
        "ai_content_translations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("locale", sa.String(length=10), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["source_id"], ["ai_content.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "locale", name="uq_ai_content_translation_key"),
    )
    op.drop_index("ix_ai_content_source_id", table_name="ai_content")
    op.drop_constraint("fk_ai_content_source_id", "ai_content", type_="foreignkey")
    op.drop_column("ai_content", "source_id")
