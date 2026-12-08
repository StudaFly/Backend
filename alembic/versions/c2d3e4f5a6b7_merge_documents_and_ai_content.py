"""merge_documents_and_ai_content

Joins the encrypted document storage (develop) and the AI content work, both started from
b4c5d6e7f8a9. A database at either head upgrades with the missing branch only.

Revision ID: c2d3e4f5a6b7
Revises: c1d2e3f4a5b6, d6e7f8a9b0c1
Create Date: 2026-12-08 00:00:00.000000

"""
from collections.abc import Sequence

revision: str = "c2d3e4f5a6b7"
down_revision: str | Sequence[str] | None = ("c1d2e3f4a5b6", "d6e7f8a9b0c1")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
