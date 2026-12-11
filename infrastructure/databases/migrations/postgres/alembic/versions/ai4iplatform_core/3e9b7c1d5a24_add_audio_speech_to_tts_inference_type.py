"""add /api/v1/audio/speech to the tts inference type

OpenAI-compatible text-to-speech (/api/v1/audio/speech) is metered as tts,
like /api/v1/tts/inference. Appended as an alias to the tts row's
endpoint_patterns so auth-service's /validate (catalogue get_by_path) maps
the path to tts and returns the per-type 429 once a key's tts quota is
exhausted. Billing does not depend on this (it reads the service's
task_type); the canonical endpoint_patterns[0] is unchanged.

Revision ID: 3e9b7c1d5a24
Revises: 13907a354b43
Create Date: 2026-12-11

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "3e9b7c1d5a24"
down_revision: Union[str, None] = "13907a354b43"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PATH = "/api/v1/audio/speech"


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE inference_types
            SET endpoint_patterns = array_append(endpoint_patterns, :path)
            WHERE name = 'tts' AND NOT (:path = ANY(endpoint_patterns))
            """
        ).bindparams(path=_PATH)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE inference_types
            SET endpoint_patterns = array_remove(endpoint_patterns, :path)
            WHERE name = 'tts'
            """
        ).bindparams(path=_PATH)
    )
