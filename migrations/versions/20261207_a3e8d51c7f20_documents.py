"""documents

Revision ID: a3e8d51c7f20
Revises: 6f1c2a9d4b10
Create Date: 2026-12-07 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "a3e8d51c7f20"
down_revision: str | None = "6f1c2a9d4b10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("persona_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("filename", sqlmodel.AutoString(length=255), nullable=False),
        sa.Column("ext", sqlmodel.AutoString(length=8), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sqlmodel.AutoString(length=64), nullable=False),
        sa.Column("status", sqlmodel.AutoString(length=16), nullable=False),
        sa.Column("error", sqlmodel.AutoString(length=1000), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed')", name="ck_documents_status"
        ),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("persona_id", "sha256", name="uq_documents_persona_sha256"),
    )
    op.create_index("ix_documents_persona_id", "documents", ["persona_id"], unique=False)


def downgrade() -> None:
    op.drop_table("documents")
