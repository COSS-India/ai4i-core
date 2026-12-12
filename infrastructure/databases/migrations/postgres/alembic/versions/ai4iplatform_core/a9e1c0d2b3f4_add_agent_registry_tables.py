"""add tool and agent registry tables and mm_models tool-capability columns

Revision ID: a9e1c0d2b3f4
Revises: 13907a354b43
Create Date: 2026-12-12

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9e1c0d2b3f4"
down_revision: Union[str, None] = "13907a354b43"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ENUMS = {
    "tool_source_type": ("mcp_remote", "openapi"),
    "tool_server_status": ("active", "suspended", "retired"),
    "tool_credential_kind": ("api_key_header", "bearer", "basic"),
    "tool_status": ("active", "blocked", "retired"),
    "registry_version_status": ("draft", "published", "deprecated", "retired"),
    "tool_side_effect": ("read", "write"),
    "agent_status": ("active", "suspended", "retired"),
    "approval_mode": ("never", "always"),
    "registry_audit_action": (
        "create", "update", "publish", "deprecate", "retire", "suspend", "activate", "block", "unblock",
    ),
}

# A non-draft tool/agent version accepts only the status steps
# published → deprecated → retired, with every other column unchanged
# (updated_at/updated_by aside), and can't be deleted.
_IMMUTABLE_FN = """
CREATE FUNCTION registry_published_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION '% % is %; only draft versions can be deleted',
                TG_TABLE_NAME, OLD.id, OLD.status USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status = 'draft' THEN
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - 'status' - 'updated_at' - 'updated_by')
           IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'updated_at' - 'updated_by')
       OR NOT (
            (OLD.status = 'published' AND NEW.status IN ('published', 'deprecated'))
         OR (OLD.status = 'deprecated' AND NEW.status IN ('deprecated', 'retired'))
         OR (OLD.status = 'retired' AND NEW.status = 'retired')
       ) THEN
        RAISE EXCEPTION '% % is %; only the status steps published -> deprecated -> retired are allowed',
            TG_TABLE_NAME, OLD.id, OLD.status USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""

# Bindings change only while their agent version is a draft.
_BINDINGS_FN = """
CREATE FUNCTION registry_bindings_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_status registry_version_status;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT status INTO v_status FROM agent_versions WHERE id = OLD.agent_version_id;
        IF v_status <> 'draft' THEN
            RAISE EXCEPTION 'agent version % is %; its bindings cannot change',
                OLD.agent_version_id, v_status USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        SELECT status INTO v_status FROM agent_versions WHERE id = NEW.agent_version_id;
        IF v_status IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'agent version % is %; its bindings cannot change',
                NEW.agent_version_id, v_status USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    RETURN OLD;
END;
$$;
"""


def _enum(name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*_ENUMS[name], name=name, create_type=False)


def _audit_columns() -> list:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    for name, values in _ENUMS.items():
        postgresql.ENUM(*values, name=name).create(bind)

    op.add_column("mm_models", sa.Column("supports_tools", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.add_column(
        "mm_models",
        sa.Column("supports_parallel_tool_calls", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("mm_models", sa.Column("tool_call_parser", sa.String(length=32), nullable=True))

    op.create_table(
        "tool_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("kind", _enum("tool_credential_kind"), nullable=False),
        sa.Column("header_name", sa.String(length=100), nullable=True),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tool_credentials_tenant_id", "tool_credentials", ["tenant_id"])

    op.create_table(
        "tool_servers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("source_type", _enum("tool_source_type"), nullable=False),
        sa.Column("endpoint_url", sa.String(length=500), nullable=False),
        sa.Column("openapi_doc", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("protocol_version", sa.String(length=16), nullable=True),
        sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", _enum("tool_server_status"), server_default="active", nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(
            ["credential_id"], ["tool_credentials.id"], name="fk_tool_servers_credential_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "name", name="uq_tool_servers_tenant_name", postgresql_nulls_not_distinct=True
        ),
    )
    op.create_index("ix_tool_servers_tenant_id", "tool_servers", ["tenant_id"])

    op.create_table(
        "tools",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("tool_server_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("status", _enum("tool_status"), server_default="active", nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(
            ["tool_server_id"], ["tool_servers.id"], name="fk_tools_tool_server_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tool_server_id", "name", name="uq_tools_server_name"),
    )
    op.create_index("ix_tools_tenant_id", "tools", ["tenant_id"])
    op.create_index("ix_tools_tool_server_id", "tools", ["tool_server_id"])

    op.create_table(
        "tool_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("upstream_name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("input_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("output_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("http_binding", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("side_effect", _enum("tool_side_effect"), server_default="write", nullable=False),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("30000"), nullable=False),
        sa.Column("max_output_bytes", sa.Integer(), server_default=sa.text("32768"), nullable=False),
        sa.Column("status", _enum("registry_version_status"), server_default="draft", nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
        *_audit_columns(),
        sa.CheckConstraint("timeout_ms BETWEEN 1 AND 120000", name="ck_tool_versions_timeout_ms"),
        sa.CheckConstraint("max_output_bytes BETWEEN 1 AND 262144", name="ck_tool_versions_max_output_bytes"),
        sa.ForeignKeyConstraint(["tool_id"], ["tools.id"], name="fk_tool_versions_tool_id", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tool_id", "version", name="uq_tool_versions_tool_version"),
    )
    op.create_index("ix_tool_versions_tool_id_status", "tool_versions", ["tool_id", "status"])

    op.create_table(
        "agents",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("status", _enum("agent_status"), server_default="active", nullable=False),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_agents_tenant_name"),
    )
    op.create_index("ix_agents_tenant_id", "agents", ["tenant_id"])

    op.create_table(
        "agent_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_service_id", sa.String(length=255), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=True),
        sa.Column("status", _enum("registry_version_status"), server_default="draft", nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
        *_audit_columns(),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], name="fk_agent_versions_agent_id", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", "version", name="uq_agent_versions_agent_version"),
    )
    op.create_index("ix_agent_versions_agent_id_status", "agent_versions", ["agent_id", "status"])

    op.create_table(
        "agent_tool_bindings",
        sa.Column("agent_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exposed_name", sa.String(length=64), nullable=False),
        sa.Column("tool_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_mode", _enum("approval_mode"), nullable=True),
        sa.Column("arg_constraints", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        *_audit_columns(),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_versions.id"],
            name="fk_agent_tool_bindings_agent_version_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tool_version_id"],
            ["tool_versions.id"],
            name="fk_agent_tool_bindings_tool_version_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("agent_version_id", "exposed_name"),
    )
    op.create_index("ix_agent_tool_bindings_tool_version_id", "agent_tool_bindings", ["tool_version_id"])

    op.create_table(
        "registry_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("action", _enum("registry_audit_action"), nullable=False),
        sa.Column("actor", sa.String(length=255), nullable=True),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_registry_audit_entity", "registry_audit", ["entity_type", "entity_id"])
    op.create_index("ix_registry_audit_tenant_id", "registry_audit", ["tenant_id"])

    op.execute(_IMMUTABLE_FN)
    op.execute(_BINDINGS_FN)
    for table in ("tool_versions", "agent_versions"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_published_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION registry_published_immutable()"
        )
    op.execute(
        "CREATE TRIGGER trg_agent_tool_bindings_immutable BEFORE INSERT OR UPDATE OR DELETE "
        "ON agent_tool_bindings FOR EACH ROW EXECUTE FUNCTION registry_bindings_immutable()"
    )


def downgrade() -> None:
    op.drop_table("registry_audit")
    op.drop_table("agent_tool_bindings")
    op.drop_table("agent_versions")
    op.drop_table("agents")
    op.drop_table("tool_versions")
    op.drop_table("tools")
    op.drop_table("tool_servers")
    op.drop_table("tool_credentials")
    op.execute("DROP FUNCTION registry_bindings_immutable()")
    op.execute("DROP FUNCTION registry_published_immutable()")
    bind = op.get_bind()
    for name in reversed(list(_ENUMS)):
        postgresql.ENUM(name=name).drop(bind)

    op.drop_column("mm_models", "tool_call_parser")
    op.drop_column("mm_models", "supports_parallel_tool_calls")
    op.drop_column("mm_models", "supports_tools")
