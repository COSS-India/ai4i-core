"""add private/public visibility to tools, agents and skills

Revision ID: e6d1223973d8
Revises: 66c0340749b5
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6d1223973d8"
down_revision: Union[str, None] = "66c0340749b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("tools", "agents", "skills")
# Platform-wide rows (tenant_id NULL) are visible to every tenant already.
_TENANT_SCOPED_CHECK = ("tools", "skills")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    postgresql.ENUM("private", "public", name="registry_visibility").create(op.get_bind())
    visibility = postgresql.ENUM(name="registry_visibility", create_type=False)
    for table in _TABLES:
        op.add_column(table, sa.Column("visibility", visibility, nullable=False, server_default="private"))
        op.create_index(
            f"ix_{table}_public_name", table, ["name", "id"], postgresql_where=sa.text("visibility = 'public'")
        )
    for table in _TENANT_SCOPED_CHECK:
        op.create_check_constraint(
            f"ck_{table}_visibility_tenant", table, "tenant_id IS NOT NULL OR visibility = 'private'"
        )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in _TENANT_SCOPED_CHECK:
        op.drop_constraint(f"ck_{table}_visibility_tenant", table, type_="check")
    for table in _TABLES:
        op.drop_index(f"ix_{table}_public_name", table_name=table)
        op.drop_column(table, "visibility")
    postgresql.ENUM(name="registry_visibility").drop(op.get_bind())
