"""A trace ID per task, so that every event about a task carries the task's W3C trace
context, also after a restart (design.md §2.1, §6.3).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("trace_id", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("task", "trace_id")
