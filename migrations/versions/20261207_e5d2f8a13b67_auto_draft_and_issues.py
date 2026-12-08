"""auto-draft state on personas, persona_issues

Revision ID: e5d2f8a13b67
Revises: c71b4e2a9d55
Create Date: 2026-12-07 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e5d2f8a13b67"
down_revision: str | None = "c71b4e2a9d55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN (no batch): a batch rebuild of personas would drop the lower(name)
    # expression index, which SQLite reflection can't carry over.
    op.add_column(
        "personas",
        sa.Column(
            "draft_status",
            sqlmodel.AutoString(length=16),
            nullable=False,
            server_default="idle",
        ),
    )
    op.add_column(
        "personas",
        sa.Column(
            "draft_error", sqlmodel.AutoString(length=1000), nullable=False, server_default=""
        ),
    )
    op.add_column("personas", sa.Column("drafted_at", sa.DateTime(), nullable=True))

    op.create_table(
        "persona_issues",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("persona_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("version_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("type", sqlmodel.AutoString(length=16), nullable=False),
        sa.Column("section", sqlmodel.AutoString(length=64), nullable=False),
        sa.Column("description", sqlmodel.AutoString(length=2000), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("status", sqlmodel.AutoString(length=16), nullable=False),
        sa.CheckConstraint("type IN ('gap', 'vague', 'conflict')", name="ck_persona_issues_type"),
        sa.CheckConstraint(
            "status IN ('open', 'resolved', 'skipped')", name="ck_persona_issues_status"
        ),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["persona_versions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_persona_issues_persona_status", "persona_issues", ["persona_id", "status"])


def downgrade() -> None:
    op.drop_table("persona_issues")
    # SQLite >= 3.35 drops columns natively, so no table rebuild and the name index survives.
    for column in ("drafted_at", "draft_error", "draft_status"):
        op.execute(f"ALTER TABLE personas DROP COLUMN {column}")
