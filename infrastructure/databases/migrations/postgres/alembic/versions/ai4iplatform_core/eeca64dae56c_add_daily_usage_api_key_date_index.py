"""add daily_usage api_key_id, usage_date index

Revision ID: eeca64dae56c
Revises: 13907a354b43
Create Date: 2026-12-08

"""
from typing import Sequence, Union

from alembic import op

revision: str = "eeca64dae56c"
down_revision: Union[str, None] = "13907a354b43"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_daily_usage_api_key_date", "daily_usage", ["api_key_id", "usage_date"], if_not_exists=True
    )


def downgrade() -> None:
    op.drop_index("ix_daily_usage_api_key_date", table_name="daily_usage", if_exists=True)
