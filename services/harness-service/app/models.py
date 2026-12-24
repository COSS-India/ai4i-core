"""SQLAlchemy tables for schema agent_runtime (created by migration b8f2d1e3c4a5;
ix_runs_tenant_agent_created by 54d7fcf3a374)."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

SCHEMA = "agent_runtime"

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("completed", "failed", "cancelled", "expired")
# Widths of run_steps text columns; values are cut to fit.
EXPOSED_NAME_MAX_CHARS = 64
ERROR_CODE_MAX_CHARS = 64

metadata = MetaData(schema=SCHEMA)

threads = Table(
    "threads",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("tenant_id", Integer, nullable=False),
    Column("user_id", UUID(as_uuid=True), nullable=True),
    Column("application_id", Integer, nullable=True),
    Column("agent_id", UUID(as_uuid=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_threads_tenant_id", "tenant_id"),
)

runs = Table(
    "runs",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("tenant_id", Integer, nullable=False),
    Column("application_id", Integer, nullable=True),
    Column("api_key_id", Integer, nullable=True),
    Column("user_id", UUID(as_uuid=True), nullable=True),
    Column("tier_id", String(64), nullable=True),
    Column("agent_id", UUID(as_uuid=True), nullable=False),
    Column("agent_version_id", UUID(as_uuid=True), nullable=False),
    Column("agent_version", Integer, nullable=False),
    Column("thread_id", UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.threads.id"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("limits", JSONB, nullable=False),
    Column("input", JSONB, nullable=True),
    Column("output", JSONB, nullable=True),
    Column("input_tokens", Integer, nullable=False, server_default=text("0")),
    Column("output_tokens", Integer, nullable=False, server_default=text("0")),
    Column("tool_calls", Integer, nullable=False, server_default=text("0")),
    Column("steps", Integer, nullable=False, server_default=text("0")),
    Column("trace_id", String(32), nullable=True),
    Column("root_span_id", String(16), nullable=True),
    Column("idempotency_key", String(255), nullable=True),
    Column("error", JSONB, nullable=True),
    Column("last_step_seq", Integer, nullable=False, server_default=text("0")),
    Column("last_event_seq", Integer, nullable=False, server_default=text("0")),
    Column("heartbeat_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "status IN ('queued','running','completed','failed','cancelled','expired')",
        name="ck_runs_status",
    ),
    Index(
        "uq_runs_tenant_idempotency_key",
        "tenant_id",
        "idempotency_key",
        unique=True,
        postgresql_where=text("idempotency_key IS NOT NULL"),
    ),
    Index(
        "uq_runs_thread_active",
        "thread_id",
        unique=True,
        postgresql_where=text("status IN ('queued','running')"),
    ),
    Index("ix_runs_status_heartbeat_at", "status", "heartbeat_at"),
    Index("ix_runs_tenant_agent_created", "tenant_id", "agent_id", "created_at", "id"),
)

run_steps = Table(
    "run_steps",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.runs.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("type", String(8), nullable=False),
    Column("exposed_name", String(EXPOSED_NAME_MAX_CHARS), nullable=True),
    Column("tool_call_id", String(128), nullable=True),
    Column("args_hash", String(64), nullable=True),
    Column("status", String(16), nullable=False),
    Column("error_code", String(ERROR_CODE_MAX_CHARS), nullable=True),
    Column("latency_ms", Integer, nullable=True),
    Column("input_tokens", Integer, nullable=True),
    Column("output_tokens", Integer, nullable=True),
    Column("span_id", String(16), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("run_id", "seq", name="pk_run_steps"),
    CheckConstraint("type IN ('llm','tool')", name="ck_run_steps_type"),
    Index("ix_run_steps_run_id_tool_call_id", "run_id", "tool_call_id"),
)

run_events = Table(
    "run_events",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.runs.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("type", String(32), nullable=False),
    Column("data", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("run_id", "seq", name="pk_run_events"),
)
