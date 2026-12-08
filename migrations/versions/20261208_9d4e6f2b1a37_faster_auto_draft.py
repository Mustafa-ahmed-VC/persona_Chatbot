"""auto-draft progress, warnings and per-part note cache

Revision ID: 9d4e6f2b1a37
Revises: 7b3c9e41d2a8
Create Date: 2026-12-08 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "9d4e6f2b1a37"
down_revision: str | None = "7b3c9e41d2a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN (no batch): a batch rebuild of personas would drop the lower(name) index.
    op.add_column(
        "personas",
        sa.Column(
            "draft_progress", sqlmodel.AutoString(length=200), nullable=False, server_default=""
        ),
    )
    op.add_column(
        "personas",
        sa.Column("draft_warnings", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "document_notes",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("document_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("map_version", sqlmodel.AutoString(length=32), nullable=False),
        sa.Column("notes_json", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("document_id", "part"),
    )


def downgrade() -> None:
    op.drop_table("document_notes")
    # SQLite >= 3.35 drops columns natively, so no table rebuild and the name index survives.
    for column in ("draft_warnings", "draft_progress"):
        op.execute(f"ALTER TABLE personas DROP COLUMN {column}")
