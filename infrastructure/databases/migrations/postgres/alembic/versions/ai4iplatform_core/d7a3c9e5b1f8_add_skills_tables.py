"""add skills, skill_versions and agent_skill_bindings

Revision ID: d7a3c9e5b1f8
Revises: 54d7fcf3a374
Create Date: 2026-12-16

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d7a3c9e5b1f8"
down_revision: Union[str, None] = "54d7fcf3a374"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# registry_version_status (draft, published, deprecated, retired) and the
# registry_published_immutable() / registry_bindings_immutable() functions
# come from a9e1c0d2b3f4 and are reused as they are: both work on any table
# with the columns they read (status, updated_at, updated_by / agent_version_id).


def _audit_columns() -> list:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    postgresql.ENUM("active", "retired", name="skill_status").create(bind)
    skill_status = postgresql.ENUM(name="skill_status", create_type=False)
    version_status = postgresql.ENUM(name="registry_version_status", create_type=False)

    op.create_table(
        "skills",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("status", skill_status, server_default="active", nullable=False),
        *_audit_columns(),
        sa.CheckConstraint("name ~ '^[a-z0-9-]{1,64}$'", name="ck_skills_name"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_skills_tenant_id", "skills", ["tenant_id"])
    # Unique among active skills only, so retiring a skill frees its name.
    op.create_index(
        "uq_skills_tenant_name_active",
        "skills",
        ["tenant_id", "name"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        postgresql_nulls_not_distinct=True,
    )

    op.create_table(
        "skill_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("skill_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(length=1024), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("status", version_status, server_default="draft", nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=255), nullable=True),
        *_audit_columns(),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], name="fk_skill_versions_skill_id", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("skill_id", "version", name="uq_skill_versions_skill_version"),
    )
    op.create_index("ix_skill_versions_skill_id_status", "skill_versions", ["skill_id", "status"])

    op.create_table(
        "agent_skill_bindings",
        sa.Column("agent_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("skill_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        # skills.name, copied so the database itself keeps names unique within
        # one agent version. A skill's name never changes.
        sa.Column("skill_name", sa.String(length=64), nullable=False),
        # True when the draft named no version: publish re-points the binding
        # at the skill's latest published version.
        sa.Column("pin_latest", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_versions.id"],
            name="fk_agent_skill_bindings_agent_version_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["skill_version_id"],
            ["skill_versions.id"],
            name="fk_agent_skill_bindings_skill_version_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("agent_version_id", "skill_version_id"),
        sa.UniqueConstraint("agent_version_id", "skill_name", name="uq_agent_skill_bindings_name"),
    )
    op.create_index("ix_agent_skill_bindings_skill_version_id", "agent_skill_bindings", ["skill_version_id"])

    op.execute(
        "CREATE TRIGGER trg_skill_versions_published_immutable BEFORE UPDATE OR DELETE ON skill_versions "
        "FOR EACH ROW EXECUTE FUNCTION registry_published_immutable()"
    )
    op.execute(
        "CREATE TRIGGER trg_agent_skill_bindings_immutable BEFORE INSERT OR UPDATE OR DELETE "
        "ON agent_skill_bindings FOR EACH ROW EXECUTE FUNCTION registry_bindings_immutable()"
    )


def downgrade() -> None:
    op.drop_table("agent_skill_bindings")
    op.drop_table("skill_versions")
    op.drop_table("skills")
    postgresql.ENUM(name="skill_status").drop(op.get_bind())
