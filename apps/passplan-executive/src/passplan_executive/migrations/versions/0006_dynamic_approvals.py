"""Increment 6, #32: approvals of hazardous dynamic activities, per contact (design.md
§4.5, BD-101).

A contact execution keeps its dynamic approvals as JSON (approval ID, activity, procedure
and state), and whether its requests went out (once per contact).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "contact_execution",
        sa.Column(
            "dynamic_approvals_requested",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "contact_execution",
        sa.Column(
            "dynamic_approvals",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("contact_execution", "dynamic_approvals")
    op.drop_column("contact_execution", "dynamic_approvals_requested")
