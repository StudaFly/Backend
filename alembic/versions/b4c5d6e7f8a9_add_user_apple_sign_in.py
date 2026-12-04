"""add_user_apple_sign_in

Sign in with Apple: the Apple account identifier ("sub" claim) and the encrypted Apple
refresh token, revoked when the account is deleted (App Store requirement).

Revision ID: b4c5d6e7f8a9
Revises: a3b4c5d6e7f8
Create Date: 2026-11-23 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4c5d6e7f8a9"
down_revision: str | None = "a3b4c5d6e7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("apple_id", sa.String(length=255), nullable=True))
    op.create_index(op.f("ix_users_apple_id"), "users", ["apple_id"], unique=True)
    op.add_column("users", sa.Column("apple_refresh_token", sa.Text(), nullable=True))
    op.add_column(
        "users", sa.Column("apple_token_client_id", sa.String(length=255), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("users", "apple_token_client_id")
    op.drop_column("users", "apple_refresh_token")
    op.drop_index(op.f("ix_users_apple_id"), table_name="users")
    op.drop_column("users", "apple_id")
