"""tool_servers.share_key: other tenants' calls may use the owner's API key

Revision ID: 80e52382ec8c
Revises: 008d815b36c9
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "80e52382ec8c"
down_revision: Union[str, None] = "008d815b36c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tool_servers", sa.Column("share_key", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("tool_servers", "share_key")
