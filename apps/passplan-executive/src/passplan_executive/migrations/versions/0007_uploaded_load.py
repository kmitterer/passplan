"""Increment 8, #36: an SPC load is uploaded when its task passes and active when the
spacecraft reports it (design.md §4.5, §4.6, BD-107).

A spacecraft keeps its latest uploaded load as JSON: schedule_version, load_date,
activity_id, uploaded_at and not_active_alerted. NULL before the first upload.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("spacecraft", sa.Column("uploaded_load", postgresql.JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("spacecraft", "uploaded_load")
