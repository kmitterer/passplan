"""passplan-executive's state (design.md §4.6): contact executions with their activities,
tasks and task executions, spacecraft and dynamic list copies. The catalog is read from its
compacted topics at each start and kept in memory.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "contact_execution",
        sa.Column("contact_execution_id", sa.Text, primary_key=True),
        sa.Column("scid", sa.Text, nullable=False),
        sa.Column("contact_id", sa.Text, nullable=False),
        sa.Column("schedule_version", sa.Integer, nullable=False),
        sa.Column("contact_type", sa.Text, nullable=False),
        sa.Column("antenna", sa.Text, nullable=False),
        sa.Column("aos", TS, nullable=False),
        sa.Column("los", TS, nullable=False),
        sa.Column("start_at", TS, nullable=False),
        sa.Column("stop_at", TS, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("result", sa.Text),
        sa.Column("reason", sa.Text),
        sa.Column("held", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("cancelled_at", TS),
        sa.Column("template_version", sa.Integer),
        sa.Column("window_start", TS),
        sa.Column("window_end", TS),
        sa.Column("refusals", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("dynamic_tried", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.UniqueConstraint("scid", "contact_id", name="uq_contact_execution_contact"),
    )
    op.create_index("ix_contact_execution_aos", "contact_execution", ["aos"])
    op.create_table(
        "activity",
        sa.Column(
            "contact_execution_id",
            sa.Text,
            sa.ForeignKey("contact_execution.contact_execution_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("activity_id", sa.Text, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False, server_default="template"),
        sa.Column("procedure_id", sa.Text, nullable=False),
        sa.Column("arguments", postgresql.JSONB, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("phase", sa.Text, nullable=False),
        sa.Column("earliest_start", TS, nullable=False),
        sa.Column("expected_duration_s", sa.Float, nullable=False),
        sa.Column("bound", TS, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("constraints", postgresql.JSONB, nullable=False),
        sa.Column("hazardous", sa.Boolean, nullable=False),
        sa.Column("invalid", sa.Boolean, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("result", sa.Text),
        sa.Column("reason", sa.Text),
        sa.Column("task_id", sa.Text),
    )
    op.create_table(
        "task",
        sa.Column("task_id", sa.Text, primary_key=True),
        sa.Column(
            "contact_execution_id",
            sa.Text,
            sa.ForeignKey("contact_execution.contact_execution_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("scid", sa.Text, nullable=False),
        sa.Column("procedure_id", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("bound", TS, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("current_execution_id", sa.Text, nullable=False),
        sa.Column("executions", postgresql.JSONB, nullable=False),
        sa.Column("result", sa.Text),
        sa.Column("failed_step", sa.Integer),
        sa.Column("reason", sa.Text),
        sa.Column("cancel_reason", sa.Text),
        sa.Column("started_at", TS),
        sa.Column("finished_at", TS),
    )
    op.create_index("ix_task_contact_execution", "task", ["contact_execution_id"])
    op.create_table(
        "task_execution",
        sa.Column("execution_id", sa.Text, primary_key=True),
        sa.Column(
            "task_id",
            sa.Text,
            sa.ForeignKey("task.task_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("contact_execution_id", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("step", sa.Integer, nullable=False),
        sa.Column("step_count", sa.Integer),
        sa.Column("result", sa.Text),
        sa.Column("message", sa.Text),
        sa.Column("failed_step", sa.Integer),
        sa.Column("requested_at", TS),
        sa.Column("last_progress_at", TS),
        sa.Column("finished_at", TS),
    )
    op.create_index("ix_task_execution_contact", "task_execution", ["contact_execution_id"])
    op.create_table(
        "spacecraft",
        sa.Column("scid", sa.Text, primary_key=True),
        sa.Column("passplan_mode", sa.Text, nullable=False),
        sa.Column("dynamic_list_mode", sa.Text, nullable=False),
        sa.Column("paused", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("commanding", sa.Text, nullable=False),
        sa.Column("commanding_execution_id", sa.Text),
        sa.Column("schedule_version", sa.Integer),
    )
    op.create_table(
        "dynamic_list",
        sa.Column("scid", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer),
        sa.Column("activities", postgresql.JSONB, nullable=False),
        sa.Column("removed", postgresql.JSONB, nullable=False),
    )


def downgrade() -> None:
    for table in (
        "dynamic_list",
        "spacecraft",
        "task_execution",
        "task",
        "activity",
    ):
        op.drop_table(table)
    op.drop_index("ix_contact_execution_aos", table_name="contact_execution")
    op.drop_table("contact_execution")
