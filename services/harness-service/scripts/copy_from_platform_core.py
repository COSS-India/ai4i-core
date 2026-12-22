"""Copy the agent registry and agent runtime from ai4iplatform_core into ai4iplatform_harness.

One-time cutover step (specs/agentic-framework/harness-decoupling.md §8, step 3).
Reads the source in one repeatable-read snapshot and writes the target in one
transaction that commits only when every check passes:

- every table has the same rows in both databases (count and a hash of each row's
  columns, tool_credentials.secret_enc excepted);
- every tool credential decrypts with the harness key to the secret it held in the source;
- every published or deprecated agent version holds its model's capability snapshot.

After the commit it marks schema agent_runtime in the source as moved, which lets the
ai4iplatform_core revision that drops the old tables run.

Tool credentials are re-encrypted from SERVICE_CREDENTIALS_ENCRYPTION_KEY (platform-core)
to HARNESS_CREDENTIALS_ENCRYPTION_KEY. The capability snapshot uses the same rule as
GET /internal/model-services/{id}/capability: the service's model version flags.

Environment:
  SOURCE_DATABASE_URL   libpq URL of ai4iplatform_core (read)
  TARGET_DATABASE_URL   libpq URL of ai4iplatform_harness, migrated to head (write, table owner)
  SERVICE_CREDENTIALS_ENCRYPTION_KEY, HARNESS_CREDENTIALS_ENCRYPTION_KEY

Usage (from services/harness-service):
  python scripts/copy_from_platform_core.py            copy, verify, commit
  python scripts/copy_from_platform_core.py --verify   compare an already copied target, change nothing
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path
from typing import Iterable

import psycopg
from psycopg import sql
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import crypto  # noqa: E402

HARNESS_HEAD = "a7838b12edf8"
RUNTIME = "agent_runtime"

# Parents before children.
TABLES: tuple[str, ...] = (
    "public.tool_credentials",
    "public.tool_servers",
    "public.tools",
    "public.tool_versions",
    "public.agents",
    "public.agent_versions",
    "public.agent_tool_bindings",
    "public.skills",
    "public.skill_versions",
    "public.agent_skill_bindings",
    "public.registry_audit",
    f"{RUNTIME}.threads",
    f"{RUNTIME}.runs",
    f"{RUNTIME}.run_steps",
    f"{RUNTIME}.run_events",
    f"{RUNTIME}.checkpoints",
    f"{RUNTIME}.checkpoint_blobs",
    f"{RUNTIME}.checkpoint_writes",
)
# Tables whose immutability triggers would refuse rows of published versions.
TRIGGER_TABLES = (
    "public.tool_versions",
    "public.agent_versions",
    "public.skill_versions",
    "public.agent_tool_bindings",
    "public.agent_skill_bindings",
)
# Checked by the ai4iplatform_core revision that drops the old tables.
MOVED_MARKER = "moved to ai4iplatform_harness"
_TOOL_CREDENTIAL_CONTEXT = b"tool_credential"
_PREFIX = "enc:v1:"
# Columns rewritten by the copy, left out of the row comparison and checked on their own.
TRANSFORMED = {"public.tool_credentials": {"secret_enc"}}
# Identical text output on both connections, so equal rows hash equally.
SESSION_OPTIONS = "-c TimeZone=UTC -c DateStyle=ISO -c IntervalStyle=postgres -c extra_float_digits=3 -c bytea_output=hex"


class CopyRefused(Exception):
    pass


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise CopyRefused(f"{name} is not set")
    return value


def _decrypt_platform_core(token: str, key_b64: str) -> str:
    """platform-core's format (core/service_credentials_crypto.py), tool_credential context."""
    if not token.startswith(_PREFIX):
        raise CopyRefused("a tool credential is not encrypted (no enc:v1: prefix)")
    raw = base64.urlsafe_b64decode(token[len(_PREFIX):].encode("ascii"))
    try:
        return AESGCM(base64.b64decode(key_b64, validate=True)).decrypt(
            raw[:12], raw[12:], _TOOL_CREDENTIAL_CONTEXT
        ).decode("utf-8")
    except (InvalidTag, ValueError) as exc:
        raise CopyRefused("a tool credential does not decrypt with SERVICE_CREDENTIALS_ENCRYPTION_KEY") from exc


def _columns(conn: psycopg.Connection, table: str) -> list[str]:
    schema, name = table.split(".")
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
        "ORDER BY ordinal_position",
        (schema, name),
    ).fetchall()
    return [r[0] for r in rows]


def _quoted(columns: Iterable[str]) -> str:
    return ", ".join(f'"{c}"' for c in columns)


def _fingerprint(conn: psycopg.Connection, table: str, columns: list[str]) -> tuple[int, int, int]:
    """Row count and two 64-bit sums of a SHA-256 per row: independent of row order,
    constant memory at any table size."""
    row = sql.SQL("ROW({})::text").format(sql.SQL(", ").join(sql.Identifier(c) for c in columns))
    digest = sql.SQL("sha256(convert_to({}, 'UTF8'))").format(row)
    schema, name = table.split(".")
    query = sql.SQL(
        "SELECT count(*), "
        "coalesce(sum(('x' || encode(substr(h, 1, 8), 'hex'))::bit(64)::bigint::numeric), 0), "
        "coalesce(sum(('x' || encode(substr(h, 9, 8), 'hex'))::bit(64)::bigint::numeric), 0) "
        "FROM (SELECT {} AS h FROM {}) rows"
    ).format(digest, sql.Identifier(schema, name))
    count, high, low = conn.execute(query).fetchone()
    return count, int(high), int(low)


def _preflight(src: psycopg.Connection, tgt: psycopg.Connection) -> None:
    """Source drained, target at the harness head; its tables that exist are empty
    (the checkpoint tables are created by _ensure_checkpoint_tables)."""
    active = src.execute(f"SELECT count(*) FROM {RUNTIME}.runs WHERE status IN ('queued', 'running')").fetchone()[0]
    if active:
        raise CopyRefused(f"{active} run(s) are queued or running in the source; drain them first")
    version = tgt.execute("SELECT version_num FROM alembic_version").fetchone()
    if version is None or version[0] != HARNESS_HEAD:
        raise CopyRefused(f"target is at {version[0] if version else 'no revision'}, expected {HARNESS_HEAD}")
    for table in TABLES:
        exists = tgt.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0]
        if exists and tgt.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0]:
            raise CopyRefused(f"target table {table} is not empty")


def _ensure_checkpoint_tables(target_url: str) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver

    with psycopg.connect(target_url, autocommit=True, options=f"-c search_path={RUNTIME}") as conn:
        PostgresSaver(conn).setup()


def _copy_table(src: psycopg.Connection, tgt: psycopg.Connection, table: str) -> None:
    columns = _quoted(_columns(src, table))
    with src.cursor().copy(f"COPY {table} ({columns}) TO STDOUT (FORMAT BINARY)") as out:
        with tgt.cursor().copy(f"COPY {table} ({columns}) FROM STDIN (FORMAT BINARY)") as inp:
            for block in out:
                inp.write(block)


def _reencrypt_credentials(tgt: psycopg.Connection, old_key: str) -> int:
    rows = tgt.execute("SELECT id, secret_enc FROM public.tool_credentials").fetchall()
    with tgt.cursor() as cur:
        cur.executemany(
            "UPDATE public.tool_credentials SET secret_enc = %s WHERE id = %s",
            [
                (crypto.encrypt(_decrypt_platform_core(secret_enc, old_key), crypto.TOOL_CREDENTIAL_CONTEXT), cid)
                for cid, secret_enc in rows
            ],
        )
    return len(rows)


_SNAPSHOT_QUERY = (
    "SELECT v.id, coalesce(m.supports_tools, false), coalesce(m.supports_parallel_tool_calls, false) "
    "FROM public.agent_versions v "
    "LEFT JOIN public.mm_services s ON s.service_id = v.model_service_id AND s.deleted_at IS NULL "
    "LEFT JOIN public.mm_models m ON m.model_id = s.model_id AND m.version = s.model_version "
    "WHERE v.status IN ('published', 'deprecated')"
)


def _fill_capability_snapshot(src: psycopg.Connection, tgt: psycopg.Connection) -> int:
    rows = src.execute(_SNAPSHOT_QUERY).fetchall()
    with tgt.cursor() as cur:
        cur.executemany(
            "UPDATE public.agent_versions SET supports_tools = %s, supports_parallel_tool_calls = %s WHERE id = %s",
            [(supports_tools, supports_parallel, vid) for vid, supports_tools, supports_parallel in rows],
        )
    return len(rows)


def _verify(src: psycopg.Connection, tgt: psycopg.Connection, old_key: str) -> list[str]:
    problems = []
    for table in TABLES:
        target_columns = set(_columns(tgt, table))
        columns = [c for c in _columns(src, table) if c in target_columns and c not in TRANSFORMED.get(table, ())]
        source, target = _fingerprint(src, table, columns), _fingerprint(tgt, table, columns)
        print(f"  {table:<36} source {source[0]:>8}  target {target[0]:>8}  {'ok' if source == target else 'MISMATCH'}")
        if source != target:
            problems.append(f"{table}: rows differ")

    source_secrets = dict(src.execute("SELECT id, secret_enc FROM public.tool_credentials").fetchall())
    wrong = 0
    for cid, secret_enc in tgt.execute("SELECT id, secret_enc FROM public.tool_credentials").fetchall():
        harness = crypto.decrypt(secret_enc, crypto.TOOL_CREDENTIAL_CONTEXT)
        original = source_secrets.get(cid)
        if harness is None or original is None or harness != _decrypt_platform_core(original, old_key):
            wrong += 1
    if wrong:
        problems.append(f"{wrong} tool credential(s) don't decrypt with the harness key to the source secret")
    print(f"  tool credentials holding the source secret under the harness key: {'all' if not wrong else 'NOT all'}")

    expected = {vid: (tools, parallel) for vid, tools, parallel in src.execute(_SNAPSHOT_QUERY).fetchall()}
    stored = {
        vid: (tools, parallel)
        for vid, tools, parallel in tgt.execute(
            "SELECT id, supports_tools, supports_parallel_tool_calls FROM public.agent_versions "
            "WHERE status IN ('published', 'deprecated')"
        ).fetchall()
    }
    if stored != expected:
        problems.append(
            f"{sum(1 for vid in expected if stored.get(vid) != expected[vid])} runnable agent version(s) don't hold their model's capability snapshot"
        )
    print(f"  runnable agent versions with their capability snapshot: {len(expected) if stored == expected else 'NOT all'}")
    return problems


def _mark_source_moved(source_url: str) -> None:
    from datetime import datetime, timezone

    comment = f"{MOVED_MARKER} {datetime.now(timezone.utc).isoformat(timespec='seconds')}"
    try:
        with psycopg.connect(source_url, autocommit=True) as conn:
            # COMMENT ON takes no bind parameters: the literal is quoted by psycopg.
            conn.execute(sql.SQL("COMMENT ON SCHEMA {} IS {}").format(sql.Identifier(RUNTIME), sql.Literal(comment)))
        print(f"Marked schema {RUNTIME} in the source: {comment!r}.")
    except psycopg.errors.InsufficientPrivilege:
        print(
            f"Could not mark the source; have its owner run: COMMENT ON SCHEMA {RUNTIME} IS '{comment}';",
            file=sys.stderr,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--verify", action="store_true", help="compare an already copied target; change nothing")
    args = parser.parse_args()
    try:
        source_url, target_url = _env("SOURCE_DATABASE_URL"), _env("TARGET_DATABASE_URL")
        old_key = _env("SERVICE_CREDENTIALS_ENCRYPTION_KEY")
        crypto.configure_key(_env("HARNESS_CREDENTIALS_ENCRYPTION_KEY"))
        crypto.validate_key()
        with psycopg.connect(source_url, options=SESSION_OPTIONS) as src, psycopg.connect(
            target_url, options=SESSION_OPTIONS
        ) as tgt:
            src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if args.verify:
                problems = _verify(src, tgt, old_key)
            else:
                _preflight(src, tgt)
                tgt.rollback()
                _ensure_checkpoint_tables(target_url)
                for table in TRIGGER_TABLES:
                    tgt.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
                for table in TABLES:
                    _copy_table(src, tgt, table)
                credentials = _reencrypt_credentials(tgt, old_key)
                snapshots = _fill_capability_snapshot(src, tgt)
                for table in TRIGGER_TABLES:
                    tgt.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")
                print(f"Copied; re-encrypted {credentials} credential(s); capability snapshot on {snapshots} version(s).")
                problems = _verify(src, tgt, old_key)
                if problems:
                    tgt.rollback()
                else:
                    tgt.commit()
                    _mark_source_moved(source_url)
    except CopyRefused as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    if problems:
        print("Verification failed, nothing was committed:" if not args.verify else "Verification failed:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("Verified." if args.verify else "Committed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
