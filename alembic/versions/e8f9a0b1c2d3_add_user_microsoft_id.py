"""add_user_microsoft_id

Microsoft sign-in: store the Microsoft account identifier ("{tid}:{oid}") to find the
user again even if the email of the Microsoft account changes.

Revision ID: e8f9a0b1c2d3
Revises: c2d3e4f5a6b7
Create Date: 2026-12-10 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: str | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("microsoft_id", sa.String(length=255), nullable=True))
    op.create_index(op.f("ix_users_microsoft_id"), "users", ["microsoft_id"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_users_microsoft_id"), table_name="users")
    op.drop_column("users", "microsoft_id")
