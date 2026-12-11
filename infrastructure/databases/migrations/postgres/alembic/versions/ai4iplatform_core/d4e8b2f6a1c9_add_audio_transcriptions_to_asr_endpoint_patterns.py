"""add audio_transcriptions to asr endpoint_patterns

The OpenAI-compatible ``/api/v1/audio/transcriptions`` route bills ASR usage
but wasn't in the ``asr`` inference type's ``endpoint_patterns``, so
auth-service's path-based lookup (validation.py's ``_resolve_service``)
couldn't match it to the ASR quota — a tenant who'd exhausted their ASR
quota was never rejected on this route.

Appends the new path rather than replacing the array: ``endpoint_patterns[0]``
is read elsewhere as the canonical path (see
app/models/pay_per_use/inference_type.py), so ``/api/v1/asr/inference`` must
stay first.

Revision ID: d4e8b2f6a1c9
Revises: 13907a354b43
Create Date: 2026-12-11

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4e8b2f6a1c9'
down_revision: Union[str, None] = '13907a354b43'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_PATTERN = '/api/v1/audio/transcriptions'


def upgrade() -> None:
    op.execute(
        "UPDATE inference_types "
        "SET endpoint_patterns = array_append(endpoint_patterns, '{pattern}') "
        "WHERE name = 'asr' "
        "AND NOT ('{pattern}' = ANY(endpoint_patterns));".format(pattern=_NEW_PATTERN)
    )


def downgrade() -> None:
    op.execute(
        "UPDATE inference_types "
        "SET endpoint_patterns = array_remove(endpoint_patterns, '{pattern}') "
        "WHERE name = 'asr';".format(pattern=_NEW_PATTERN)
    )
