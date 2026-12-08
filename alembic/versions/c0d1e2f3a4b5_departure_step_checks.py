"""departure_step_checks

Jour J steps ticked by the student, stored server-side so the web and the mobile app show the
same ticks. Deleted with the mobility.

Revision ID: c0d1e2f3a4b5
Revises: b9c0d1e2f3a4
Create Date: 2026-12-07 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c0d1e2f3a4b5"
down_revision: str | None = "b9c0d1e2f3a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "departure_step_checks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("mobility_id", sa.UUID(), nullable=False),
        sa.Column("step_id", sa.String(length=20), nullable=False),
        sa.Column(
            "checked_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["mobility_id"], ["mobilities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mobility_id", "step_id", name="uq_departure_step_check_key"),
    )


def downgrade() -> None:
    op.drop_table("departure_step_checks")
