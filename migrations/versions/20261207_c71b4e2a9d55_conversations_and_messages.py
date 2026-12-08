"""conversations and messages

Revision ID: c71b4e2a9d55
Revises: a3e8d51c7f20
Create Date: 2026-12-07 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "c71b4e2a9d55"
down_revision: str | None = "a3e8d51c7f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("persona_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("title", sqlmodel.AutoString(length=120), nullable=False),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_conversations_persona_updated", "conversations", ["persona_id", "updated_at"]
    )

    op.create_table(
        "messages",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sqlmodel.AutoString(length=36), nullable=False),
        sa.Column("conversation_id", sqlmodel.AutoString(), nullable=False),
        sa.Column("role", sqlmodel.AutoString(length=16), nullable=False),
        sa.Column("content", sqlmodel.AutoString(), nullable=False),
        sa.Column("sources_json", sa.JSON(), nullable=False),
        sa.Column("provider", sqlmodel.AutoString(length=32), nullable=True),
        sa.Column("model", sqlmodel.AutoString(length=128), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_messages_conversation_created", "messages", ["conversation_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("messages")
    op.drop_table("conversations")
