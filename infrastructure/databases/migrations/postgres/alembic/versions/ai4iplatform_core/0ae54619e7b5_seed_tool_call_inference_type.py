"""seed the tool_call inference type

Revision ID: 0ae54619e7b5
Revises: b8f2d1e3c4a5
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op

revision: str = "0ae54619e7b5"
down_revision: Union[str, None] = "b8f2d1e3c4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO inference_types (name, endpoint_patterns, unit, pricing)
        SELECT 'tool_call', '{/internal/v1/tool-calls}'::text[], 'call', 'per_call'
        WHERE NOT EXISTS (SELECT 1 FROM inference_types WHERE name = 'tool_call');
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM inference_types WHERE name = 'tool_call';")
