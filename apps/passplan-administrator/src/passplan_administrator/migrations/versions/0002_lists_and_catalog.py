"""Dynamic lists and the published catalog (design.md §5.3, §5.4).

- ``dynamic_list``: one row per spacecraft with a list; locked for every change.
- ``dynamic_activity``: every activity ever added, with its state and, while listed, its
  position. An ID is added once (BD-53).
- ``list_edit``: the history of changes, one row per ``list_version``.
- ``catalog_item``: the revision of each procedure and template last published.
- ``idempotency_key``: the answer to each operator edit that carried an ``Idempotency-Key``,
  kept 24 h of simulated time (design.md §5.5).
- ``outbox.payload`` may be null: a tombstone.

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


def upgrade() -> None:
    op.create_table(
        "dynamic_list",
        sa.Column("scid", sa.Text, primary_key=True),
        sa.Column("list_version", sa.BigInteger, nullable=False, server_default="0"),
    )
    op.create_table(
        "dynamic_activity",
        sa.Column("activity_id", sa.Text, primary_key=True),
        sa.Column("scid", sa.Text, sa.ForeignKey("dynamic_list.scid"), nullable=False),
        sa.Column("procedure_id", sa.Text, nullable=False),
        sa.Column("arguments", postgresql.JSONB, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("added_by", sa.Text, nullable=False),
        sa.Column("position", sa.Integer, nullable=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by", sa.Text, nullable=True),
        sa.Column("reason", sa.Text, nullable=True),
        sa.CheckConstraint("state IN ('listed', 'completed', 'removed')", name="ck_state"),
        sa.CheckConstraint("source IN ('mission-planning', 'operator')", name="ck_source"),
        sa.CheckConstraint("(state = 'listed') = (position IS NOT NULL)", name="ck_position"),
    )
    op.create_index(
        "ix_dynamic_activity_listed",
        "dynamic_activity",
        ["scid", "position"],
        postgresql_where=sa.text("state = 'listed'"),
    )
    op.create_table(
        "list_edit",
        sa.Column("edit_id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("scid", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("sim_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("list_version", sa.BigInteger, nullable=False),
        sa.UniqueConstraint("scid", "list_version", name="uq_list_edit_version"),
    )
    op.create_table(
        "catalog_item",
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("revision", sa.Text, nullable=False),
        sa.Column("retired", sa.Boolean, nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("kind", "key"),
        sa.CheckConstraint("kind IN ('procedure', 'template')", name="ck_kind"),
    )
    op.create_table(
        "idempotency_key",
        sa.Column("key", sa.Text, primary_key=True),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("status", sa.Integer, nullable=False),
        sa.Column("body", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_idempotency_key_created_at", "idempotency_key", ["created_at"])
    op.alter_column("outbox", "payload", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM outbox WHERE payload IS NULL")
    op.alter_column("outbox", "payload", nullable=False)
    op.drop_table("idempotency_key")
    op.drop_table("catalog_item")
    op.drop_table("list_edit")
    op.drop_index("ix_dynamic_activity_listed", table_name="dynamic_activity")
    op.drop_table("dynamic_activity")
    op.drop_table("dynamic_list")
