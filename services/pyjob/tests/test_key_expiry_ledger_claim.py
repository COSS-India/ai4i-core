"""jobs/key_expiry_alerts.py's ledger subjects against the real ledger claim:
which reminders are sent again after a grace period is extended.

The once-per-level rule lives in the ledger's Q-L5 claim (ON CONFLICT on the
subject), so it is checked here on the real table: each item goes through
the same steps as emit_state_bulk (validate_subject against the alert's
spec, then claim_state_bulk).

Live-DB: ai4iplatform_core migrated to head, inside a transaction that is
always rolled back. Connection settings are pyjob's own: PLATFORM_CORE_DB_*
(then POSTGRES_*); skipped when no database is reachable.
"""
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai4i_core.kafka import NotificationName, Severity, ThresholdUnit  # noqa: E402
from ai4i_core.kafka.keys import state_hash, validate_subject  # noqa: E402
from ai4i_core.kafka.ledger import StateClaim, claim_state_bulk  # noqa: E402
from ai4i_core.kafka.models import Band  # noqa: E402
from ai4i_core.kafka.specs import get_spec  # noqa: E402

from jobs import key_expiry_alerts as step  # noqa: E402

GRACE = NotificationName.GRACE_PERIOD_EXPIRING
EXPIRING = NotificationName.API_KEY_EXPIRING
LEVELS = (10, 5, 1)
ROTATED_AT = datetime(2026, 11, 8, 12, 16, 46, tzinfo=timezone.utc)
GRACE_END = datetime(2026, 11, 30, 12, 16, 46, tzinfo=timezone.utc)
_, SEVERITY = step.day_levels(tuple(Band(l, ThresholdUnit.DAYS, Severity.INFO) for l in LEVELS))


@pytest.fixture(autouse=True)
def tz(monkeypatch):
    monkeypatch.setattr(step.get_settings(), "NOTIFICATION_TIMEZONE", "Asia/Kolkata")


def _url() -> str:
    def setting(name):
        return os.environ.get(f"PLATFORM_CORE_DB_{name}") or os.environ.get(f"POSTGRES_{name}")

    parts = {n: setting(n) for n in ("USER", "PASSWORD", "HOST", "PORT")}
    if not all(parts.values()):
        pytest.skip("no ai4iplatform_core DB settings (PLATFORM_CORE_DB_* / POSTGRES_*)")
    database = os.environ.get("PLATFORM_CORE_DB_NAME") or "ai4iplatform_core"
    return f"postgresql+asyncpg://{parts['USER']}:{parts['PASSWORD']}@{parts['HOST']}:{parts['PORT']}/{database}"


@pytest_asyncio.fixture()
async def conn():
    engine = create_async_engine(_url(), connect_args={"timeout": 5})
    try:
        connection = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"could not connect to ai4iplatform_core: {exc}")
    trans = await connection.begin()
    try:
        if await connection.scalar(text("SELECT to_regclass('ledger_notification_alert')")) is None:
            pytest.skip("ledger_notification_alert doesn't exist; migrate the DB to head first")
        yield connection
    finally:
        await trans.rollback()
        await connection.close()
        await engine.dispose()


async def _notification_id(conn, name: NotificationName) -> int:
    notification_id = await conn.scalar(
        text("SELECT id FROM configs_notification_alert WHERE name::text = :n"), {"n": name.value}
    )
    if notification_id is None:
        pytest.skip(f"{name.value} isn't seeded in configs_notification_alert")
    return notification_id


def _row(key_id: int, expires_at: datetime, rotated_at, days_before: int) -> dict:
    return {
        "api_key_id": key_id,
        "key_name": f"key-{key_id}",
        "expiring_key": "ab12" + "0" * 24 + "gh78",
        "new_key": None,
        "expires_at": expires_at,
        "rotated_at": rotated_at,
        "application_name": "Ledger Test App",
        "tenant_id": "ledger-test",
        "tenant_name": "Ledger Test",
        "days_left": days_before,
        "days_before": days_before,
    }


async def _send(conn, name, key_id, expires_at, rotated_at=None, levels=LEVELS) -> list:
    """The levels whose claim is won, i.e. the reminders that would be sent."""
    notification_id = await _notification_id(conn, name)
    spec = get_spec(name)
    claims = []
    for level in levels:
        item = step._state_item(_row(key_id, expires_at, rotated_at, level), SEVERITY)
        subject = validate_subject(spec, item.subject)
        claims.append(StateClaim(item.tenant_id, subject, state_hash(item.new_state), uuid.uuid4()))
    won = await claim_state_bulk(conn, notification_id, claims)
    return [int(c.subject["days_before"]) for c in won]


@pytest.fixture()
def key_id() -> int:
    return int(uuid.uuid4().int % 10**9) + 10**9


@pytest.mark.asyncio
async def test_extending_the_grace_period_sends_every_level_again(conn, key_id):
    # AI4IDS-3806: rotation -> 10, 5 and 1-day reminders -> grace extended by 2 days.
    assert await _send(conn, GRACE, key_id, GRACE_END, ROTATED_AT) == [10, 5, 1]
    assert await _send(conn, GRACE, key_id, GRACE_END, ROTATED_AT) == []
    extended = GRACE_END + timedelta(days=2)
    assert await _send(conn, GRACE, key_id, extended, ROTATED_AT) == [10, 5, 1]
    assert await _send(conn, GRACE, key_id, extended, ROTATED_AT) == []


@pytest.mark.asyncio
async def test_extending_twice_sends_again_each_time(conn, key_id):
    for days in (0, 2, 5):
        assert await _send(conn, GRACE, key_id, GRACE_END + timedelta(days=days), ROTATED_AT, [1]) == [1]


@pytest.mark.asyncio
async def test_a_new_rotation_sends_again(conn, key_id):
    assert await _send(conn, GRACE, key_id, GRACE_END, ROTATED_AT, [1]) == [1]
    rotated_again = ROTATED_AT + timedelta(days=1)
    assert await _send(conn, GRACE, key_id, GRACE_END, rotated_again, [1]) == [1]


@pytest.mark.asyncio
async def test_keys_do_not_share_ledger_rows(conn, key_id):
    assert await _send(conn, GRACE, key_id, GRACE_END, ROTATED_AT, [1]) == [1]
    assert await _send(conn, GRACE, key_id + 1, GRACE_END, ROTATED_AT, [1]) == [1]


@pytest.mark.asyncio
async def test_key_expiry_reminders_are_unchanged(conn, key_id):
    expires_at = GRACE_END
    assert await _send(conn, EXPIRING, key_id, expires_at) == [10, 5, 1]
    assert await _send(conn, EXPIRING, key_id, expires_at) == []
    assert await _send(conn, EXPIRING, key_id, expires_at + timedelta(days=2)) == [10, 5, 1]
