"""index agent_runtime.runs for the per-agent run list

Revision ID: 54d7fcf3a374
Revises: 0ae54619e7b5
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op

revision: str = "54d7fcf3a374"
down_revision: Union[str, None] = "0ae54619e7b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "agent_runtime"


def upgrade() -> None:
    op.create_index(
        "ix_runs_tenant_agent_created",
        "runs",
        ["tenant_id", "agent_id", "created_at", "id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_runs_tenant_agent_created", table_name="runs", schema=SCHEMA)
