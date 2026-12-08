"""personas and persona_versions

Revision ID: 6f1c2a9d4b10
Revises:
Create Date: 2026-12-07 00:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "6f1c2a9d4b10"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "personas",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("name", sqlmodel.AutoString(length=80), nullable=False),
        sa.Column("description", sqlmodel.AutoString(length=2000), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_personas_name_lower", "personas", [sa.text("lower(name)")], unique=True)

    op.create_table(
        "persona_versions",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("persona_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=True),
        sa.Column("status", sqlmodel.AutoString(length=16), nullable=False),
        sa.Column("soul_md", sqlmodel.AutoString(), nullable=False),
        sa.Column("style_md", sqlmodel.AutoString(), nullable=False),
        sa.Column("traits", sa.JSON(), nullable=False),
        sa.Column("good_examples_md", sqlmodel.AutoString(), nullable=False),
        sa.Column("bad_examples_md", sqlmodel.AutoString(), nullable=False),
        sa.Column("note", sqlmodel.AutoString(length=500), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name="ck_persona_versions_status"
        ),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("persona_id", "version_no", name="uq_persona_versions_number"),
    )
    op.create_index(
        "ix_persona_versions_persona_id", "persona_versions", ["persona_id"], unique=False
    )
    op.create_index(
        "uq_persona_versions_one_draft",
        "persona_versions",
        ["persona_id"],
        unique=True,
        sqlite_where=sa.text("status = 'draft'"),
        postgresql_where=sa.text("status = 'draft'"),
    )
    op.create_index(
        "uq_persona_versions_one_published",
        "persona_versions",
        ["persona_id"],
        unique=True,
        sqlite_where=sa.text("status = 'published'"),
        postgresql_where=sa.text("status = 'published'"),
    )


def downgrade() -> None:
    op.drop_table("persona_versions")
    op.drop_table("personas")
