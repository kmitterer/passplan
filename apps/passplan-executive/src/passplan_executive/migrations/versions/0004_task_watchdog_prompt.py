"""Increment 5: the watchdog's start time and the latest prompt of each task (design.md
§4.3, §4.8).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("watch_since", sa.DateTime(timezone=True)))
    op.add_column("task", sa.Column("prompt_id", sa.Text))
    op.add_column("task", sa.Column("prompt_text", sa.Text))
    op.add_column("task", sa.Column("prompt_failed_step", sa.Integer))


def downgrade() -> None:
    for column in ("prompt_failed_step", "prompt_text", "prompt_id", "watch_since"):
        op.drop_column("task", column)
