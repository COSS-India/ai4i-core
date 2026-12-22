"""tools.removed_at: when the tool's server stopped listing it

Revision ID: 8d61e2530c8c
Revises: cd32564e1034
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "8d61e2530c8c"
down_revision: Union[str, None] = "cd32564e1034"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tools", sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("tools", "removed_at")
