"""Increment 6: each hazardous template activity's approval, and whether a contact's
``contact-held-up`` alert was raised (design.md §4.5, §4.6).

Approvals live on their activity's row (one approval per activity); prompts already live on
their task's row (migration 0004). The spacecraft's ``paused`` column (migration 0002) now
follows its PassplanMode.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("activity", sa.Column("approval_id", sa.Text))
    op.add_column("activity", sa.Column("approval", sa.Text))
    op.create_index("ix_activity_approval_id", "activity", ["approval_id"])
    op.add_column(
        "contact_execution",
        sa.Column("held_up_alerted", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("contact_execution", "held_up_alerted")
    op.drop_index("ix_activity_approval_id", table_name="activity")
    op.drop_column("activity", "approval")
    op.drop_column("activity", "approval_id")
