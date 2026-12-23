"""tools carry their definition again; tool_versions is dropped

Revision ID: b82434c5a8f1
Revises: 8d61e2530c8c
Create Date: 2026-12-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b82434c5a8f1"
down_revision: Union[str, None] = "8d61e2530c8c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DEFINITION = (
    "upstream_name", "description", "input_schema", "output_schema", "http_binding", "side_effect",
    "definition_hash", "timeout_ms", "max_output_bytes",
)
_REVIEW = ("review_comment", "reviewed_by", "reviewed_at", "published_at", "published_by")


def upgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    op.execute("CREATE TYPE tool_status AS ENUM ('draft', 'review_failed', 'published', 'disabled')")
    for column in (
        sa.Column("upstream_name", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("input_schema", jsonb, nullable=True),
        sa.Column("output_schema", jsonb, nullable=True),
        sa.Column("http_binding", jsonb, nullable=True),
        sa.Column(
            "side_effect", postgresql.ENUM(name="tool_side_effect", create_type=False),
            server_default="write", nullable=False,
        ),
        sa.Column("definition_hash", sa.String(length=64), nullable=True),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("30000"), nullable=False),
        sa.Column("max_output_bytes", sa.Integer(), server_default=sa.text("32768"), nullable=False),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.String(length=255), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
        sa.Column(
            "status", postgresql.ENUM(name="tool_status", create_type=False), server_default="draft", nullable=True
        ),
    ):
        op.add_column("tools", column)
    # A tool takes the version that runs (newest published or deprecated), else
    # its newest; deprecated runs as published, retired becomes disabled.
    op.execute(
        f"""
        UPDATE tools t SET {", ".join(f"{c} = v.{c}" for c in _DEFINITION + _REVIEW)},
            status = CASE v.status::text WHEN 'deprecated' THEN 'published' WHEN 'retired' THEN 'disabled'
                                         ELSE v.status::text END::tool_status
        FROM (
            SELECT DISTINCT ON (tool_id) * FROM tool_versions
            ORDER BY tool_id, (status IN ('published', 'deprecated')) DESC, version DESC
        ) v
        WHERE v.tool_id = t.id
        """
    )
    for column in ("upstream_name", "description", "input_schema", "definition_hash", "status"):
        op.alter_column("tools", column, nullable=False)
    op.create_check_constraint("ck_tools_timeout_ms", "tools", "timeout_ms BETWEEN 1 AND 120000")
    op.create_check_constraint("ck_tools_max_output_bytes", "tools", "max_output_bytes BETWEEN 1 AND 262144")

    # ── agent_tools: bound to the tool ──
    op.add_column("agent_tools", sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute("ALTER TABLE agent_tools DISABLE TRIGGER trg_agent_tools_immutable")
    op.execute("UPDATE agent_tools b SET tool_id = v.tool_id FROM tool_versions v WHERE v.id = b.tool_version_id")
    op.execute("ALTER TABLE agent_tools ENABLE TRIGGER trg_agent_tools_immutable")
    op.alter_column("agent_tools", "tool_id", nullable=False)
    op.drop_index("ix_agent_tools_tool_version_id", table_name="agent_tools")
    op.drop_constraint("fk_agent_tools_tool_version_id", "agent_tools", type_="foreignkey")
    op.drop_column("agent_tools", "tool_version_id")
    op.drop_column("agent_tools", "pin_latest")
    op.create_foreign_key("fk_agent_tools_tool_id", "agent_tools", "tools", ["tool_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_agent_tools_tool_id", "agent_tools", ["tool_id"])

    # ── tool_tests: per tool ──
    op.add_column("tool_tests", sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute("UPDATE tool_tests x SET tool_id = v.tool_id FROM tool_versions v WHERE v.id = x.tool_version_id")
    op.alter_column("tool_tests", "tool_id", nullable=False)
    op.drop_index("ix_tool_tests_tool_version_id_tested_at", table_name="tool_tests")
    op.drop_constraint("fk_tool_tests_tool_version_id", "tool_tests", type_="foreignkey")
    op.drop_column("tool_tests", "tool_version_id")
    op.create_foreign_key("fk_tool_tests_tool_id", "tool_tests", "tools", ["tool_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_tool_tests_tool_id_tested_at", "tool_tests", ["tool_id", "tested_at"])

    # Agent test results no longer name a tool version.
    op.execute(
        """
        UPDATE agent_version_tests t SET results = (
            SELECT coalesce(jsonb_agg(e - 'version' ORDER BY n), '[]'::jsonb)
            FROM jsonb_array_elements(t.results) WITH ORDINALITY AS x(e, n))
        WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(t.results) e WHERE e ? 'version')
        """
    )

    op.drop_table("tool_versions")


def downgrade() -> None:
    jsonb = postgresql.JSONB(astext_type=sa.Text())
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
            "side_effect", postgresql.ENUM(name="tool_side_effect", create_type=False),
            server_default="write", nullable=False,
        ),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), server_default=sa.text("30000"), nullable=False),
        sa.Column("max_output_bytes", sa.Integer(), server_default=sa.text("32768"), nullable=False),
        sa.Column(
            "status", postgresql.ENUM(name="registry_version_status", create_type=False),
            server_default="draft", nullable=False,
        ),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.String(length=255), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
        sa.CheckConstraint("timeout_ms BETWEEN 1 AND 120000", name="ck_tool_versions_timeout_ms"),
        sa.CheckConstraint("max_output_bytes BETWEEN 1 AND 262144", name="ck_tool_versions_max_output_bytes"),
        sa.ForeignKeyConstraint(["tool_id"], ["tools.id"], name="fk_tool_versions_tool_id", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tool_id", "version", name="uq_tool_versions_tool_version"),
    )
    op.create_index("ix_tool_versions_tool_id_status", "tool_versions", ["tool_id", "status"])
    op.create_index(
        "uq_tool_versions_one_open", "tool_versions", ["tool_id"], unique=True,
        postgresql_where=sa.text("status IN ('draft', 'review_failed')"),
    )
    # Each tool's definition becomes its version 1; a disabled tool's is retired.
    op.execute(
        f"""
        INSERT INTO tool_versions (id, tool_id, version, {", ".join(_DEFINITION + _REVIEW)}, status,
                                   created_at, created_by, updated_at, updated_by)
        SELECT gen_random_uuid(), t.id, 1, {", ".join("t." + c for c in _DEFINITION + _REVIEW)},
               CASE t.status WHEN 'disabled' THEN 'retired' ELSE t.status::text END::registry_version_status,
               t.created_at, t.created_by, t.updated_at, t.updated_by
        FROM tools t
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tool_versions_published_immutable BEFORE UPDATE OR DELETE ON tool_versions "
        "FOR EACH ROW EXECUTE FUNCTION registry_published_immutable()"
    )
    op.execute(
        """
        UPDATE agent_version_tests t SET results = (
            SELECT coalesce(jsonb_agg(CASE WHEN e ? 'version' THEN e ELSE e || '{"version": 1}'::jsonb END
                                      ORDER BY n), '[]'::jsonb)
            FROM jsonb_array_elements(t.results) WITH ORDINALITY AS x(e, n))
        WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(t.results) e WHERE NOT e ? 'version')
        """
    )

    op.add_column("tool_tests", sa.Column("tool_version_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute("UPDATE tool_tests x SET tool_version_id = v.id FROM tool_versions v WHERE v.tool_id = x.tool_id")
    op.alter_column("tool_tests", "tool_version_id", nullable=False)
    op.drop_index("ix_tool_tests_tool_id_tested_at", table_name="tool_tests")
    op.drop_constraint("fk_tool_tests_tool_id", "tool_tests", type_="foreignkey")
    op.drop_column("tool_tests", "tool_id")
    op.create_foreign_key(
        "fk_tool_tests_tool_version_id", "tool_tests", "tool_versions", ["tool_version_id"], ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_tool_tests_tool_version_id_tested_at", "tool_tests", ["tool_version_id", "tested_at"])

    op.add_column("agent_tools", sa.Column("tool_version_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("agent_tools", sa.Column("pin_latest", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.execute("ALTER TABLE agent_tools DISABLE TRIGGER trg_agent_tools_immutable")
    op.execute(
        """
        UPDATE agent_tools b SET tool_version_id = v.id,
            pin_latest = av.status IN ('draft', 'review_failed')
        FROM tool_versions v, agent_versions av
        WHERE v.tool_id = b.tool_id AND av.id = b.agent_version_id
        """
    )
    op.execute("ALTER TABLE agent_tools ENABLE TRIGGER trg_agent_tools_immutable")
    op.alter_column("agent_tools", "tool_version_id", nullable=False)
    op.drop_index("ix_agent_tools_tool_id", table_name="agent_tools")
    op.drop_constraint("fk_agent_tools_tool_id", "agent_tools", type_="foreignkey")
    op.drop_column("agent_tools", "tool_id")
    op.create_foreign_key(
        "fk_agent_tools_tool_version_id", "agent_tools", "tool_versions", ["tool_version_id"], ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_agent_tools_tool_version_id", "agent_tools", ["tool_version_id"])

    op.drop_constraint("ck_tools_timeout_ms", "tools", type_="check")
    op.drop_constraint("ck_tools_max_output_bytes", "tools", type_="check")
    for column in _DEFINITION + _REVIEW + ("status",):
        op.drop_column("tools", column)
    op.execute("DROP TYPE tool_status")
