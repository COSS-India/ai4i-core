"""tool_source_type: add custom_python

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
