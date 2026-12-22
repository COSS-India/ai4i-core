"""add the model's tool capability, taken at publish, to agent versions

Revision ID: a7838b12edf8
Revises: e6d1223973d8
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7838b12edf8"
down_revision: Union[str, None] = "e6d1223973d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = ("supports_tools", "supports_parallel_tool_calls")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for column in _COLUMNS:
        op.add_column(
            "agent_versions", sa.Column(column, sa.Boolean(), server_default=sa.text("false"), nullable=False)
        )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for column in _COLUMNS:
        op.drop_column("agent_versions", column)
