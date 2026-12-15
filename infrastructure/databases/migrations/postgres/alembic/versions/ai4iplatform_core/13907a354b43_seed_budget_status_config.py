"""seed budget-status config

Revision ID: 13907a354b43
Revises: c7ddfad3eb71
Create Date: 2026-12-06

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "13907a354b43"
down_revision: Union[str, None] = "c7ddfad3eb71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO configs (type, data, is_default)
            SELECT 'budget-status', '{"nearing_exhaustion_pct": 80}'::jsonb, TRUE
            WHERE NOT EXISTS (SELECT 1 FROM configs WHERE type = 'budget-status')
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM configs WHERE type = 'budget-status' AND is_default"))
