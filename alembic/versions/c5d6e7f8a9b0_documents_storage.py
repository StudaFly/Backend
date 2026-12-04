"""documents_storage

Encrypted document storage: the documents table is rebuilt (owner, metadata, encryption nonce,
opaque storage key, expiry, optional checklist task), with the users' wrapped data keys, the
expiry reminders already sent and the document access log.

The previous table only held placeholder rows (the upload endpoint was never implemented):
they are dropped.

Revision ID: c5d6e7f8a9b0
Revises: b4c5d6e7f8a9
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5d6e7f8a9b0"
down_revision: str | None = "b4c5d6e7f8a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = ("identity", "visa_admin", "insurance", "university", "other")


def upgrade() -> None:
    op.drop_table("documents")
    category = postgresql.ENUM(*CATEGORIES, name="document_category")
    category.create(op.get_bind())

    op.create_table(
        "documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("mobility_id", sa.UUID(), nullable=False),
        sa.Column("checklist_task_id", sa.UUID(), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=50), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "category",
            postgresql.ENUM(*CATEGORIES, name="document_category", create_type=False),
            nullable=False,
        ),
        sa.Column("expires_at", sa.Date(), nullable=True),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mobility_id"], ["mobilities.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["checklist_task_id"], ["tasks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index("ix_documents_owner_category", "documents", ["owner_id", "category"])
    op.create_index("ix_documents_mobility", "documents", ["mobility_id"])
    op.create_index(
        op.f("ix_documents_checklist_task_id"), "documents", ["checklist_task_id"]
    )
    op.create_index(
        "ix_documents_expires_at",
        "documents",
        ["expires_at"],
        postgresql_where=sa.text("expires_at IS NOT NULL"),
    )

    op.create_table(
        "user_document_keys",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )

    op.create_table(
        "document_reminders",
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("threshold", sa.String(length=16), nullable=False),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("document_id", "threshold"),
    )

    op.create_table(
        "document_access_logs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_document_access_logs_actor_id"), "document_access_logs", ["actor_id"]
    )
    op.create_index(
        op.f("ix_document_access_logs_created_at"), "document_access_logs", ["created_at"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_document_access_logs_created_at"), table_name="document_access_logs")
    op.drop_index(op.f("ix_document_access_logs_actor_id"), table_name="document_access_logs")
    op.drop_table("document_access_logs")
    op.drop_table("document_reminders")
    op.drop_table("user_document_keys")
    op.drop_table("documents")
    postgresql.ENUM(name="document_category").drop(op.get_bind())

    op.create_table(
        "documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("mobility_id", sa.UUID(), nullable=False),
        sa.Column("file_url", sa.String(length=1000), nullable=False),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["mobility_id"], ["mobilities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
