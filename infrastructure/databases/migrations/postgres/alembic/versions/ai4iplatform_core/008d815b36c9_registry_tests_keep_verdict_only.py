"""registry test records keep the arguments and verdict, not the tool output

Revision ID: 008d815b36c9
Revises: daa7fb3057c7
Create Date: 2026-12-22

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "008d815b36c9"
down_revision: Union[str, None] = "daa7fb3057c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why a stored test call failed, from its stored result.
_ERROR_CODE = """
CASE WHEN {r}->>'status' IS DISTINCT FROM 'ok' THEN {r}->>'error_code'
     WHEN jsonb_array_length(coalesce({r}->'output_errors', '[]'::jsonb)) > 0 THEN 'OUTPUT_SCHEMA_MISMATCH'
END
"""


def upgrade() -> None:
    op.add_column("tool_tests", sa.Column("error_code", sa.String(length=64), nullable=True))
    op.execute(f"UPDATE tool_tests SET error_code = {_ERROR_CODE.format(r='result')}")
    op.drop_column("tool_tests", "result")
    op.execute(
        f"""
        UPDATE agent_version_tests t SET results = (
            SELECT coalesce(jsonb_agg(
                       CASE WHEN e ? 'result' THEN
                           (e - 'result') || jsonb_build_object(
                               'error_code', coalesce(e->>'error_code', {_ERROR_CODE.format(r="(e->'result')")}))
                       ELSE e END
                       ORDER BY n), '[]'::jsonb)
            FROM jsonb_array_elements(t.results) WITH ORDINALITY AS x(e, n))
        WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(t.results) e WHERE e ? 'result')
        """
    )


def downgrade() -> None:
    # The outputs are gone; each record gets an empty one with its verdict.
    op.add_column("tool_tests", sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.execute(
        """
        UPDATE tool_tests SET result = jsonb_build_object(
            'status', CASE WHEN passed OR error_code = 'OUTPUT_SCHEMA_MISMATCH' THEN 'ok' ELSE 'error' END,
            'content', '', 'truncated', false, 'error_code', error_code, 'latency_ms', 0,
            'output_errors', CASE WHEN error_code = 'OUTPUT_SCHEMA_MISMATCH'
                                  THEN '["output not kept"]'::jsonb ELSE '[]'::jsonb END)
        """
    )
    op.alter_column("tool_tests", "result", nullable=False)
    op.drop_column("tool_tests", "error_code")
