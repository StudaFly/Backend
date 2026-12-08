"""task_document_category

A checklist task can be done by adding a document of a given category (e.g. "Scanner son
passeport"): the apps then offer to add it with this category pre-filled.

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
    op.add_column(
        "tasks",
        sa.Column(
            "document_category",
            postgresql.ENUM(name="document_category", create_type=False),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("tasks", "document_category")
