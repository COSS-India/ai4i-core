"""tool_source_type: custom_python, a tool server whose tools are a Python script

A custom_python server keeps its script in tool_servers.config (python_code)
and has no endpoint_url; harness-service runs its tools in an isolated child
process. config is JSONB, so only the enum changes.

ADD VALUE runs outside the migration's transaction (autocommit_block, which
needs env.py's transaction_per_migration=True). Postgres cannot drop an enum
value, so the downgrade leaves custom_python in the type. It refuses to run
while custom_python servers exist: the older service could not read them.
Delete those servers first.

Revision ID: df03c7c7c3e9
Revises: b82434c5a8f1
Create Date: 2026-12-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "df03c7c7c3e9"
down_revision: Union[str, None] = "b82434c5a8f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENUM = "tool_source_type"
VALUE = "custom_python"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TYPE {ENUM} ADD VALUE IF NOT EXISTS '{VALUE}'")


def downgrade() -> None:
    count = op.get_bind().execute(
        sa.text(f"SELECT count(*) FROM tool_servers WHERE source_type = '{VALUE}'")
    ).scalar()
    if count:
        raise RuntimeError(
            f"{count} custom_python tool server(s) exist; delete them before downgrading past this revision."
        )
