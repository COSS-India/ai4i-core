"""create agent_runtime schema with threads, runs, run_steps and run_events

Revision ID: b8f2d1e3c4a5
Revises: a9e1c0d2b3f4
Create Date: 2026-12-12

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b8f2d1e3c4a5"
down_revision: Union[str, None] = "a9e1c0d2b3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "agent_runtime"


def upgrade() -> None:
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"')

    op.create_table(
        "threads",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("application_id", sa.Integer(), nullable=True),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    op.create_index("ix_threads_tenant_id", "threads", ["tenant_id"], schema=SCHEMA)

    op.create_table(
        "runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=True),
        sa.Column("api_key_id", sa.Integer(), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tier_id", sa.String(length=64), nullable=True),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_version", sa.Integer(), nullable=False),
        sa.Column("thread_id", postgresql.UUID(as_uuid=True), sa.ForeignKey(f"{SCHEMA}.threads.id"), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("limits", postgresql.JSONB(), nullable=False),
        sa.Column("input", postgresql.JSONB(), nullable=True),
        sa.Column("output", postgresql.JSONB(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("tool_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("steps", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("trace_id", sa.String(length=32), nullable=True),
        sa.Column("root_span_id", sa.String(length=16), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("error", postgresql.JSONB(), nullable=True),
        sa.Column("last_step_seq", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_event_seq", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled','expired')",
            name="ck_runs_status",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_runs_tenant_idempotency_key",
        "runs",
        ["tenant_id", "idempotency_key"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "uq_runs_thread_active",
        "runs",
        ["thread_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("status IN ('queued','running')"),
    )
    op.create_index("ix_runs_status_heartbeat_at", "runs", ["status", "heartbeat_at"], schema=SCHEMA)

    op.create_table(
        "run_steps",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=8), nullable=False),
        sa.Column("exposed_name", sa.String(length=64), nullable=True),
        sa.Column("tool_call_id", sa.String(length=128), nullable=True),
        sa.Column("args_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("span_id", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("run_id", "seq", name="pk_run_steps"),
        sa.CheckConstraint("type IN ('llm','tool')", name="ck_run_steps_type"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_run_steps_run_id_tool_call_id", "run_steps", ["run_id", "tool_call_id"], schema=SCHEMA
    )

    op.create_table(
        "run_events",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("run_id", "seq", name="pk_run_events"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("run_events", schema=SCHEMA)
    op.drop_table("run_steps", schema=SCHEMA)
    op.drop_index("ix_runs_status_heartbeat_at", table_name="runs", schema=SCHEMA)
    op.drop_index("uq_runs_thread_active", table_name="runs", schema=SCHEMA)
    op.drop_index("uq_runs_tenant_idempotency_key", table_name="runs", schema=SCHEMA)
    op.drop_table("runs", schema=SCHEMA)
    op.drop_index("ix_threads_tenant_id", table_name="threads", schema=SCHEMA)
    op.drop_table("threads", schema=SCHEMA)
    # The schema also holds the LangGraph checkpointer tables (AsyncPostgresSaver.setup()).
    op.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
