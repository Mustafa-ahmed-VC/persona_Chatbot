"""interview state on persona_issues

Revision ID: 7b3c9e41d2a8
Revises: e5d2f8a13b67
Create Date: 2026-12-08 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "7b3c9e41d2a8"
down_revision: str | None = "e5d2f8a13b67"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("question", "question_group", "exchanges_json")


def upgrade() -> None:
    op.add_column(
        "persona_issues",
        sa.Column("question", sqlmodel.AutoString(length=2000), nullable=False, server_default=""),
    )
    op.add_column(
        "persona_issues",
        sa.Column(
            "question_group", sqlmodel.AutoString(length=36), nullable=False, server_default=""
        ),
    )
    op.add_column(
        "persona_issues",
        sa.Column("exchanges_json", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    # SQLite >= 3.35 drops columns natively; no table rebuild needed.
    for column in reversed(COLUMNS):
        op.execute(f"ALTER TABLE persona_issues DROP COLUMN {column}")
