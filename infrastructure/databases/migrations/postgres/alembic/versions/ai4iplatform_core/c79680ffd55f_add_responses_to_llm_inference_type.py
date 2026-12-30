"""add /api/v1/responses to the llm inference type

The OpenAI Responses API (/api/v1/responses) serves llm services and is
metered as llm, like /api/v1/chat/completions. Appended as an alias to the llm
row's endpoint_patterns so auth-service's /validate (catalogue get_by_path)
maps the path to llm and returns the per-type 429 once a key's llm quota is
exhausted. Billing does not depend on this (it reads the service's
task_type); the canonical endpoint_patterns[0] is unchanged.

Revision ID: c79680ffd55f
Revises: 3e9b7c1d5a24
Create Date: 2026-12-28

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c79680ffd55f"
down_revision: Union[str, None] = "3e9b7c1d5a24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PATH = "/api/v1/responses"


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE inference_types
            SET endpoint_patterns = array_append(endpoint_patterns, :path)
            WHERE name = 'llm' AND NOT (:path = ANY(endpoint_patterns))
            """
        ).bindparams(path=_PATH)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE inference_types
            SET endpoint_patterns = array_remove(endpoint_patterns, :path)
            WHERE name = 'llm'
            """
        ).bindparams(path=_PATH)
    )
