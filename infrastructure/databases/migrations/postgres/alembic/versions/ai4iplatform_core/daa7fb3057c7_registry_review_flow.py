"""registry review flow: tools carry their definition, per-tenant tool keys, review and test records

Revision ID: daa7fb3057c7
Revises: f3b8a1c6d2e7
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "daa7fb3057c7"
down_revision: Union[str, None] = "f3b8a1c6d2e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# draft and review_failed versions are editable and deletable; a published
# version accepts only the steps published -> deprecated -> retired.
_PUBLISHED_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION registry_published_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status NOT IN ('draft', 'review_failed') THEN
            RAISE EXCEPTION '% % is %; only draft versions can be deleted',
                TG_TABLE_NAME, OLD.id, OLD.status USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status IN ('draft', 'review_failed') THEN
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

_PREVIOUS_PUBLISHED_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION registry_published_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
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

_RUNNABLE = "('published', 'deprecated')"


def _audit_columns():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
    ]


def _rename_constraint(table: str, old: str, new: str) -> None:
    op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {old} TO {new}")


def upgrade() -> None:
    # Committed on its own: the value is used by an UPDATE below, which
    # PostgreSQL refuses in the transaction that added it.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE registry_version_status ADD VALUE IF NOT EXISTS 'review_failed' AFTER 'draft'")
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_PUBLISHED_IMMUTABLE_FN)
    visibility = postgresql.ENUM(name="registry_visibility", create_type=False)

    # ── tool_servers: connection settings in config, own version and visibility ──
    op.add_column("tool_servers", sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False))
    op.add_column("tool_servers", sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("tool_servers", sa.Column("visibility", visibility, server_default="private", nullable=False))
    # Only the top-level keys drop out when null: the OpenAPI document is kept
    # as stored, nested nulls included, so its definitions hash as before.
    # The stored secret is unchanged; a bearer or basic credential keeps its
    # scheme in the config, and the gateway writes "Bearer <key>" or
    # "Basic base64(<user:password>)" as before.
    op.execute(
        """
        UPDATE tool_servers s SET config = CASE WHEN jsonb_typeof(s.openapi_doc) = 'object'
                                                THEN jsonb_build_object('openapi_doc', s.openapi_doc)
                                                ELSE '{}'::jsonb END
          || jsonb_strip_nulls(jsonb_build_object(
            'endpoint_url', s.endpoint_url,
            'protocol_version', s.protocol_version,
            'auth_header', (
                SELECT CASE c.kind WHEN 'api_key_header' THEN coalesce(c.header_name, 'X-Api-Key')
                                   ELSE 'Authorization' END
                FROM tool_credentials c WHERE c.id = s.credential_id),
            'auth_scheme', (
                SELECT CASE c.kind WHEN 'bearer' THEN 'Bearer' WHEN 'basic' THEN 'Basic' END
                FROM tool_credentials c WHERE c.id = s.credential_id)))
        """
    )
    # A server is shared only when every one of its tools was: nothing becomes
    # visible that wasn't.
    op.execute(
        """
        UPDATE tool_servers s SET visibility = 'public'
        WHERE s.tenant_id IS NOT NULL
          AND EXISTS (SELECT 1 FROM tools t WHERE t.tool_server_id = s.id AND t.visibility = 'public')
          AND NOT EXISTS (SELECT 1 FROM tools t WHERE t.tool_server_id = s.id AND t.visibility = 'private')
        """
    )
    op.alter_column("tool_servers", "config", nullable=False)
    op.alter_column("tool_servers", "visibility", server_default="public")
    op.create_check_constraint(
        "ck_tool_servers_visibility_tenant", "tool_servers", "tenant_id IS NOT NULL OR visibility = 'private'"
    )
    op.create_index(
        "ix_tool_servers_public_name",
        "tool_servers",
        ["name", "id"],
        postgresql_where=sa.text("visibility = 'public'"),
    )

    # ── tool_credentials: one key per server and tenant (NULL = the server's default key) ──
    op.add_column("tool_credentials", sa.Column("tool_server_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        """
        INSERT INTO tool_credentials (id, tenant_id, kind, header_name, secret_enc, rotated_at,
                                      created_at, created_by, updated_at, updated_by, tool_server_id)
        SELECT gen_random_uuid(), s.tenant_id, c.kind, c.header_name, c.secret_enc, c.rotated_at,
               c.created_at, c.created_by, c.updated_at, c.updated_by, s.id
        FROM tool_servers s JOIN tool_credentials c ON c.id = s.credential_id
        """
    )
    op.drop_column("tool_servers", "credential_id")
    op.execute("DELETE FROM tool_credentials WHERE tool_server_id IS NULL")
    op.alter_column("tool_credentials", "tool_server_id", nullable=False)
    op.create_foreign_key(
        "fk_tool_credentials_tool_server_id",
        "tool_credentials",
        "tool_servers",
        ["tool_server_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_tool_credentials_server_tenant",
        "tool_credentials",
        ["tool_server_id", "tenant_id"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index("ix_tool_credentials_tenant_id", table_name="tool_credentials")
    op.alter_column("tool_credentials", "secret_enc", new_column_name="api_key")
    op.drop_column("tool_credentials", "kind")
    op.drop_column("tool_credentials", "header_name")
    op.execute("DROP TYPE tool_credential_kind")
    for column in ("endpoint_url", "openapi_doc", "protocol_version"):
        op.drop_column("tool_servers", column)

    # ── tools: the definition moves in from tool_versions, plus the review ──
    op.execute("CREATE TYPE tool_status_new AS ENUM ('draft', 'review_failed', 'published', 'disabled')")
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    for column in (
        sa.Column("upstream_name", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("input_schema", jsonb, nullable=True),
        sa.Column("output_schema", jsonb, nullable=True),
        sa.Column("http_binding", jsonb, nullable=True),
        sa.Column(
            "side_effect",
            postgresql.ENUM(name="tool_side_effect", create_type=False),
            server_default="write",
            nullable=False,
        ),
        sa.Column("definition_hash", sa.String(length=64), nullable=True),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("30000"), nullable=False),
        sa.Column("max_output_bytes", sa.Integer(), server_default=sa.text("32768"), nullable=False),
        sa.Column("review_status", postgresql.ENUM(name="tool_status_new", create_type=False), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.String(length=255), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
    ):
        op.add_column("tools", column)
    # An active tool keeps the definition it runs with (its latest published or
    # deprecated version) and stays published; every other tool takes its
    # latest definition as a draft. A blocked tool's upstream changed, so it
    # needs a new review; a retired one is disabled.
    op.execute(
        f"""
        UPDATE tools t SET
            upstream_name = v.upstream_name, description = v.description,
            input_schema = v.input_schema, output_schema = v.output_schema,
            http_binding = v.http_binding, side_effect = v.side_effect,
            definition_hash = v.definition_hash, timeout_ms = v.timeout_ms,
            max_output_bytes = v.max_output_bytes,
            review_status = CASE
                WHEN t.status = 'active' AND v.status IN {_RUNNABLE} THEN 'published'
                WHEN t.status = 'retired' THEN 'disabled'
                ELSE 'draft' END::tool_status_new,
            published_at = CASE WHEN t.status = 'active' AND v.status IN {_RUNNABLE} THEN v.published_at END,
            published_by = CASE WHEN t.status = 'active' AND v.status IN {_RUNNABLE} THEN v.published_by END
        FROM (
            SELECT DISTINCT ON (tv.tool_id) tv.*
            FROM tool_versions tv JOIN tools tt ON tt.id = tv.tool_id
            ORDER BY tv.tool_id,
                     (tt.status = 'active' AND tv.status IN {_RUNNABLE}) DESC,
                     tv.version DESC
        ) v
        WHERE v.tool_id = t.id
        """
    )
    op.execute("DELETE FROM tools WHERE definition_hash IS NULL")
    for column in ("upstream_name", "description", "input_schema", "definition_hash", "review_status"):
        op.alter_column("tools", column, nullable=False)
    op.drop_constraint("ck_tools_visibility_tenant", "tools", type_="check")
    op.drop_index("ix_tools_public_name", table_name="tools")
    op.drop_column("tools", "visibility")
    op.drop_column("tools", "status")
    op.execute("DROP TYPE tool_status")
    op.execute("ALTER TYPE tool_status_new RENAME TO tool_status")
    op.alter_column("tools", "review_status", new_column_name="status", server_default="draft")
    op.create_check_constraint("ck_tools_timeout_ms", "tools", "timeout_ms BETWEEN 1 AND 120000")
    op.create_check_constraint("ck_tools_max_output_bytes", "tools", "max_output_bytes BETWEEN 1 AND 262144")

    # ── agent versions: review ──
    op.add_column("agent_versions", sa.Column("review_comment", sa.Text(), nullable=True))
    op.add_column("agent_versions", sa.Column("reviewed_by", sa.String(length=255), nullable=True))
    op.add_column("agent_versions", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))

    # Fixed tool arguments (arg_constraints) end here. A runnable version that
    # used them would run with arguments the model chooses, so it goes back to
    # review instead; a draft keeps a note for its owner.
    op.execute("ALTER TABLE agent_versions DISABLE TRIGGER trg_agent_versions_published_immutable")
    op.execute(
        """
        UPDATE agent_versions v SET
            status = CASE WHEN v.status IN ('published', 'deprecated') THEN 'review_failed'::registry_version_status
                          ELSE v.status END,
            review_comment = 'Fixed tool arguments are no longer supported. Check the version without them, '
                             'test it and review it again.',
            reviewed_by = 'system:migration',
            reviewed_at = now()
        WHERE v.status <> 'retired'
          AND EXISTS (SELECT 1 FROM agent_tool_bindings b
                      WHERE b.agent_version_id = v.id
                        AND jsonb_typeof(b.arg_constraints) = 'object' AND b.arg_constraints <> '{}'::jsonb)
        """
    )
    op.execute("ALTER TABLE agent_versions ENABLE TRIGGER trg_agent_versions_published_immutable")

    # ── agent_tool_bindings → agent_tools, bound to the tool ──
    op.execute("ALTER TABLE agent_tool_bindings DISABLE TRIGGER trg_agent_tool_bindings_immutable")
    op.add_column("agent_tool_bindings", sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        "UPDATE agent_tool_bindings b SET tool_id = v.tool_id FROM tool_versions v WHERE v.id = b.tool_version_id"
    )
    op.execute("ALTER TABLE agent_tool_bindings ENABLE TRIGGER trg_agent_tool_bindings_immutable")
    op.drop_index("ix_agent_tool_bindings_tool_version_id", table_name="agent_tool_bindings")
    for column in ("tool_version_id", "approval_mode", "arg_constraints"):
        op.drop_column("agent_tool_bindings", column)
    op.execute("DROP TYPE approval_mode")
    op.alter_column("agent_tool_bindings", "tool_id", nullable=False)
    op.rename_table("agent_tool_bindings", "agent_tools")
    _rename_constraint("agent_tools", "agent_tool_bindings_pkey", "agent_tools_pkey")
    _rename_constraint(
        "agent_tools", "fk_agent_tool_bindings_agent_version_id", "fk_agent_tools_agent_version_id"
    )
    op.execute("ALTER TRIGGER trg_agent_tool_bindings_immutable ON agent_tools RENAME TO trg_agent_tools_immutable")
    op.create_foreign_key("fk_agent_tools_tool_id", "agent_tools", "tools", ["tool_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_agent_tools_tool_id", "agent_tools", ["tool_id"])
    op.drop_table("tool_versions")

    # ── agent_skill_bindings → agent_skills ──
    op.rename_table("agent_skill_bindings", "agent_skills")
    _rename_constraint("agent_skills", "agent_skill_bindings_pkey", "agent_skills_pkey")
    _rename_constraint("agent_skills", "uq_agent_skill_bindings_name", "uq_agent_skills_name")
    _rename_constraint(
        "agent_skills", "fk_agent_skill_bindings_agent_version_id", "fk_agent_skills_agent_version_id"
    )
    _rename_constraint(
        "agent_skills", "fk_agent_skill_bindings_skill_version_id", "fk_agent_skills_skill_version_id"
    )
    op.execute("ALTER INDEX ix_agent_skill_bindings_skill_version_id RENAME TO ix_agent_skills_skill_version_id")
    op.execute(
        "ALTER TRIGGER trg_agent_skill_bindings_immutable ON agent_skills RENAME TO trg_agent_skills_immutable"
    )

    for table in ("agents", "skills"):
        op.alter_column(table, "visibility", server_default="public")

    # ── test records ──
    op.create_table(
        "tool_tests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("arguments", jsonb, nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("result", jsonb, nullable=False),
        sa.Column("tested_by", sa.String(length=255), nullable=True),
        sa.Column("tested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tool_id"], ["tools.id"], name="fk_tool_tests_tool_id", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tool_tests_tool_id_tested_at", "tool_tests", ["tool_id", "tested_at"])
    op.create_table(
        "agent_version_tests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("results", jsonb, nullable=False),
        sa.Column("tested_by", sa.String(length=255), nullable=True),
        sa.Column("tested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_versions.id"],
            name="fk_agent_version_tests_agent_version_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_agent_version_tests_agent_version_id_tested_at",
        "agent_version_tests",
        ["agent_version_id", "tested_at"],
    )

    op.drop_table("registry_audit")
    op.execute("DROP TYPE registry_audit_action")
    op.drop_column("mm_models", "tool_call_parser")


def downgrade() -> None:
    """Each tool becomes one version (v1, published when the tool was), keys of
    tenants other than the server's owner are dropped, and test records and
    review comments are lost."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.add_column("mm_models", sa.Column("tool_call_parser", sa.String(length=32), nullable=True))
    op.execute(
        "CREATE TYPE registry_audit_action AS ENUM ('create', 'update', 'publish', 'deprecate', 'retire', "
        "'suspend', 'activate', 'block', 'unblock')"
    )
    op.create_table(
        "registry_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column(
            "action", postgresql.ENUM(name="registry_audit_action", create_type=False), nullable=False
        ),
        sa.Column("actor", sa.String(length=255), nullable=True),
        sa.Column("before", jsonb, nullable=True),
        sa.Column("after", jsonb, nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_registry_audit_entity", "registry_audit", ["entity_type", "entity_id"])
    op.create_index("ix_registry_audit_tenant_id", "registry_audit", ["tenant_id"])

    op.drop_table("agent_version_tests")
    op.drop_table("tool_tests")
    for table in ("agents", "skills"):
        op.alter_column(table, "visibility", server_default="private")
    for column in ("reviewed_at", "reviewed_by", "review_comment"):
        op.drop_column("agent_versions", column)

    # review_failed versions go back to draft; then the enum loses the value.
    for table in ("agent_versions", "skill_versions"):
        op.execute(f"UPDATE {table} SET status = 'draft' WHERE status = 'review_failed'")
    op.execute(_PREVIOUS_PUBLISHED_IMMUTABLE_FN)
    op.execute("ALTER TYPE registry_version_status RENAME TO registry_version_status_old")
    op.execute("CREATE TYPE registry_version_status AS ENUM ('draft', 'published', 'deprecated', 'retired')")
    for table in ("agent_versions", "skill_versions"):
        op.execute(f"ALTER TABLE {table} ALTER COLUMN status DROP DEFAULT")
        op.execute(
            f"ALTER TABLE {table} ALTER COLUMN status TYPE registry_version_status "
            "USING status::text::registry_version_status"
        )
        op.execute(f"ALTER TABLE {table} ALTER COLUMN status SET DEFAULT 'draft'")
    op.execute("DROP TYPE registry_version_status_old")

    # ── agent_skills → agent_skill_bindings ──
    op.execute(
        "ALTER TRIGGER trg_agent_skills_immutable ON agent_skills RENAME TO trg_agent_skill_bindings_immutable"
    )
    op.execute("ALTER INDEX ix_agent_skills_skill_version_id RENAME TO ix_agent_skill_bindings_skill_version_id")
    _rename_constraint(
        "agent_skills", "fk_agent_skills_skill_version_id", "fk_agent_skill_bindings_skill_version_id"
    )
    _rename_constraint(
        "agent_skills", "fk_agent_skills_agent_version_id", "fk_agent_skill_bindings_agent_version_id"
    )
    _rename_constraint("agent_skills", "uq_agent_skills_name", "uq_agent_skill_bindings_name")
    _rename_constraint("agent_skills", "agent_skills_pkey", "agent_skill_bindings_pkey")
    op.rename_table("agent_skills", "agent_skill_bindings")

    # ── tools → tools + tool_versions ──
    version_status = postgresql.ENUM(name="registry_version_status", create_type=False)
    op.create_table(
        "tool_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("upstream_name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("input_schema", jsonb, nullable=False),
        sa.Column("output_schema", jsonb, nullable=True),
        sa.Column("http_binding", jsonb, nullable=True),
        sa.Column(
            "side_effect",
            postgresql.ENUM(name="tool_side_effect", create_type=False),
            server_default="write",
            nullable=False,
        ),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("30000"), nullable=False),
        sa.Column("max_output_bytes", sa.Integer(), server_default=sa.text("32768"), nullable=False),
        sa.Column("status", version_status, server_default="draft", nullable=False),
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
    op.execute(
        """
        INSERT INTO tool_versions (id, tool_id, version, upstream_name, description, input_schema,
            output_schema, http_binding, side_effect, definition_hash, timeout_ms, max_output_bytes,
            status, published_at, published_by, created_at, created_by, updated_at, updated_by)
        SELECT gen_random_uuid(), t.id, 1, t.upstream_name, t.description, t.input_schema,
            t.output_schema, t.http_binding, t.side_effect, t.definition_hash, t.timeout_ms,
            t.max_output_bytes,
            -- runnable again exactly when it was: a published tool, or a disabled
            -- one (retired below) that had been published
            CASE WHEN t.status = 'published' OR (t.status = 'disabled' AND t.published_at IS NOT NULL)
                 THEN 'published' ELSE 'draft' END::registry_version_status,
            t.published_at, t.published_by, t.created_at, t.created_by, t.updated_at, t.updated_by
        FROM tools t
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tool_versions_published_immutable BEFORE UPDATE OR DELETE ON tool_versions "
        "FOR EACH ROW EXECUTE FUNCTION registry_published_immutable()"
    )

    # ── agent_tools → agent_tool_bindings, bound to the tool's v1 ──
    op.drop_index("ix_agent_tools_tool_id", table_name="agent_tools")
    op.drop_constraint("fk_agent_tools_tool_id", "agent_tools", type_="foreignkey")
    op.execute("ALTER TRIGGER trg_agent_tools_immutable ON agent_tools RENAME TO trg_agent_tool_bindings_immutable")
    _rename_constraint(
        "agent_tools", "fk_agent_tools_agent_version_id", "fk_agent_tool_bindings_agent_version_id"
    )
    _rename_constraint("agent_tools", "agent_tools_pkey", "agent_tool_bindings_pkey")
    op.rename_table("agent_tools", "agent_tool_bindings")
    op.execute("CREATE TYPE approval_mode AS ENUM ('never')")
    op.add_column(
        "agent_tool_bindings", sa.Column("tool_version_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.add_column(
        "agent_tool_bindings",
        sa.Column("approval_mode", postgresql.ENUM(name="approval_mode", create_type=False), nullable=True),
    )
    op.add_column("agent_tool_bindings", sa.Column("arg_constraints", jsonb, nullable=True))
    op.execute("ALTER TABLE agent_tool_bindings DISABLE TRIGGER trg_agent_tool_bindings_immutable")
    op.execute(
        # The earlier gateway calls a write tool only when approval_mode = 'never'.
        "UPDATE agent_tool_bindings b SET tool_version_id = v.id, "
        "approval_mode = CASE WHEN v.side_effect = 'write' THEN 'never'::approval_mode END "
        "FROM tool_versions v WHERE v.tool_id = b.tool_id"
    )
    op.execute("ALTER TABLE agent_tool_bindings ENABLE TRIGGER trg_agent_tool_bindings_immutable")
    op.alter_column("agent_tool_bindings", "tool_version_id", nullable=False)
    op.drop_column("agent_tool_bindings", "tool_id")
    op.create_foreign_key(
        "fk_agent_tool_bindings_tool_version_id",
        "agent_tool_bindings",
        "tool_versions",
        ["tool_version_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_agent_tool_bindings_tool_version_id", "agent_tool_bindings", ["tool_version_id"])

    op.execute("CREATE TYPE tool_status_old AS ENUM ('active', 'blocked', 'retired')")
    op.add_column(
        "tools", sa.Column("old_status", postgresql.ENUM(name="tool_status_old", create_type=False), nullable=True)
    )
    op.add_column("tools", sa.Column("visibility", postgresql.ENUM(name="registry_visibility", create_type=False), nullable=True))
    op.execute(
        """
        UPDATE tools t SET
            old_status = CASE t.status WHEN 'disabled' THEN 'retired' ELSE 'active' END::tool_status_old,
            visibility = CASE WHEN t.tenant_id IS NULL THEN 'private' ELSE s.visibility END
        FROM tool_servers s WHERE s.id = t.tool_server_id
        """
    )
    op.drop_constraint("ck_tools_max_output_bytes", "tools", type_="check")
    op.drop_constraint("ck_tools_timeout_ms", "tools", type_="check")
    for column in (
        "status", "published_by", "published_at", "reviewed_at", "reviewed_by", "review_comment",
        "max_output_bytes", "timeout_ms", "definition_hash", "side_effect", "http_binding",
        "output_schema", "input_schema", "description", "upstream_name",
    ):
        op.drop_column("tools", column)
    op.execute("DROP TYPE tool_status")
    op.execute("ALTER TYPE tool_status_old RENAME TO tool_status")
    op.alter_column("tools", "old_status", new_column_name="status", nullable=False, server_default="active")
    op.alter_column("tools", "visibility", nullable=False, server_default="private")
    op.create_index(
        "ix_tools_public_name", "tools", ["name", "id"], postgresql_where=sa.text("visibility = 'public'")
    )
    op.create_check_constraint(
        "ck_tools_visibility_tenant", "tools", "tenant_id IS NOT NULL OR visibility = 'private'"
    )

    # ── tool_servers and tool_credentials: back to one credential per server ──
    op.add_column("tool_servers", sa.Column("endpoint_url", sa.String(length=500), nullable=True))
    op.add_column("tool_servers", sa.Column("openapi_doc", jsonb, nullable=True))
    op.add_column("tool_servers", sa.Column("protocol_version", sa.String(length=16), nullable=True))
    op.add_column("tool_servers", sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        """
        UPDATE tool_servers SET endpoint_url = config->>'endpoint_url', openapi_doc = config->'openapi_doc',
                                protocol_version = config->>'protocol_version'
        """
    )
    op.alter_column("tool_servers", "endpoint_url", nullable=False)
    op.execute("CREATE TYPE tool_credential_kind AS ENUM ('api_key_header', 'bearer', 'basic')")
    op.add_column(
        "tool_credentials",
        sa.Column("kind", postgresql.ENUM(name="tool_credential_kind", create_type=False), nullable=True),
    )
    op.add_column("tool_credentials", sa.Column("header_name", sa.String(length=100), nullable=True))
    op.execute(
        """
        DELETE FROM tool_credentials c USING tool_servers s
        WHERE s.id = c.tool_server_id AND c.tenant_id IS DISTINCT FROM s.tenant_id
        """
    )
    op.execute(
        """
        UPDATE tool_credentials c SET
            kind = CASE s.config->>'auth_scheme' WHEN 'Bearer' THEN 'bearer' WHEN 'Basic' THEN 'basic'
                   ELSE 'api_key_header' END::tool_credential_kind,
            header_name = CASE WHEN s.config ? 'auth_scheme' THEN NULL ELSE s.config->>'auth_header' END
        FROM tool_servers s WHERE s.id = c.tool_server_id
        """
    )
    op.execute(
        "UPDATE tool_servers s SET credential_id = c.id FROM tool_credentials c WHERE c.tool_server_id = s.id"
    )
    op.alter_column("tool_credentials", "kind", nullable=False)
    op.alter_column("tool_credentials", "api_key", new_column_name="secret_enc")
    op.drop_constraint("uq_tool_credentials_server_tenant", "tool_credentials", type_="unique")
    op.drop_constraint("fk_tool_credentials_tool_server_id", "tool_credentials", type_="foreignkey")
    op.drop_column("tool_credentials", "tool_server_id")
    op.create_index("ix_tool_credentials_tenant_id", "tool_credentials", ["tenant_id"])
    op.create_foreign_key(
        "fk_tool_servers_credential_id",
        "tool_servers",
        "tool_credentials",
        ["credential_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_index("ix_tool_servers_public_name", table_name="tool_servers")
    op.drop_constraint("ck_tool_servers_visibility_tenant", "tool_servers", type_="check")
    for column in ("visibility", "config", "version"):
        op.drop_column("tool_servers", column)
