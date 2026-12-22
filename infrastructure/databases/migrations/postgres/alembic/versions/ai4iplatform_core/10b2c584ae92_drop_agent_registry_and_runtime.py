"""drop the agent registry and agent runtime, moved to ai4iplatform_harness

Revision ID: 10b2c584ae92
Revises: f3b8a1c6d2e7
Create Date: 2026-12-22

"""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "10b2c584ae92"
down_revision: Union[str, None] = "f3b8a1c6d2e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RUNTIME = "agent_runtime"
# Set on schema agent_runtime by services/harness-service/scripts/copy_from_platform_core.py
# after a verified copy.
MOVED_MARKER = "moved to ai4iplatform_harness"
_TABLES = (
    "agent_skill_bindings",
    "skill_versions",
    "skills",
    "registry_audit",
    "agent_tool_bindings",
    "agent_versions",
    "agents",
    "tool_versions",
    "tools",
    "tool_servers",
    "tool_credentials",
)
_ENUMS = (
    "registry_visibility",
    "skill_status",
    "registry_audit_action",
    "approval_mode",
    "agent_status",
    "tool_side_effect",
    "registry_version_status",
    "tool_status",
    "tool_credential_kind",
    "tool_server_status",
    "tool_source_type",
)
_HARNESS_VERSIONS = Path(__file__).resolve().parents[1] / "ai4iplatform_harness"


def _holds_data(bind) -> bool:
    for table in (*_TABLES, f"{RUNTIME}.runs", f"{RUNTIME}.threads"):
        if bind.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar() and bind.execute(
            text(f"SELECT EXISTS (SELECT 1 FROM {table})")
        ).scalar():
            return True
    return False


def upgrade() -> None:
    bind = op.get_bind()
    marker = bind.execute(
        text(
            "SELECT obj_description(oid, 'pg_namespace') FROM pg_namespace WHERE nspname = :schema"
        ),
        {"schema": RUNTIME},
    ).scalar()
    if _holds_data(bind) and not (marker or "").startswith(MOVED_MARKER):
        raise RuntimeError(
            "ai4iplatform_core still holds agent registry or runtime data that has not been copied to "
            "ai4iplatform_harness. Run the harness cutover first (specs/agentic-framework/harness-cutover-runbook.md)."
        )
    op.execute(f'DROP SCHEMA IF EXISTS "{RUNTIME}" CASCADE')
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS registry_bindings_immutable()")
    op.execute("DROP FUNCTION IF EXISTS registry_published_immutable()")
    for name in _ENUMS:
        postgresql.ENUM(name=name).drop(bind, checkfirst=True)


def _run_harness_revision(filename: str) -> None:
    spec = importlib.util.spec_from_file_location(f"harness_{filename[:12]}", _HARNESS_VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.upgrade()


def downgrade() -> None:
    # The structure, empty: the harness revisions create exactly what this revision dropped.
    _run_harness_revision("66c0340749b5_create_harness_tables.py")
    _run_harness_revision("e6d1223973d8_add_registry_visibility.py")
