"""Live-DB tests for period_usage.spend_buckets — the Spend Activity chart's
data, shared by UsageRepository.get_spend_buckets and
ApplicationUsageRepository.get_application_spend_buckets/get_api_key_spend_buckets.

Run against a real Postgres migrated to head (usage_events / daily_usage
exist), inside a transaction that is always rolled back — same approach as
test_period_usage_repository.py. Connection settings come from the
environment, falling back to the alembic .env (CORE_SERVICE_DB_*, then
POSTGRES_*); the tests skip when no database is reachable.
"""
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.repositories.pay_per_use.period_usage import spend_buckets
from app.utils.usage_period import IST, ist_midnight, resolve_period

try:
    from dotenv import dotenv_values
except ImportError:
    dotenv_values = None

_ALEMBIC_ENV = (
    Path(__file__).resolve().parents[3]
    / "infrastructure" / "databases" / "migrations" / "postgres" / "alembic" / ".env"
)
_TENANT, _OTHER_TENANT = 990201, 990202
_APP, _OTHER_APP = 990301, 990302
_KEY, _OTHER_KEY = 990401, 990402


def _setting(env: dict, name: str):
    for key in (f"CORE_SERVICE_DB_{name}", f"POSTGRES_{name}"):
        value = os.environ.get(key) or env.get(key)
        if value:
            return value
    return None


def _url() -> str:
    env = dotenv_values(_ALEMBIC_ENV) if dotenv_values is not None and _ALEMBIC_ENV.exists() else {}
    parts = {n: _setting(env, n) for n in ("USER", "PASSWORD", "HOST", "PORT")}
    if not all(parts.values()):
        pytest.skip("no ai4iplatform_core DB settings (CORE_SERVICE_DB_* / POSTGRES_*)")
    database = os.environ.get("CORE_SERVICE_DB_NAME") or env.get("CORE_SERVICE_DB_NAME") or "ai4iplatform_core"
    return (
        f"postgresql+asyncpg://{parts['USER']}:{parts['PASSWORD']}"
        f"@{parts['HOST']}:{parts['PORT']}/{database}"
    )


@pytest_asyncio.fixture()
async def session():
    engine = create_async_engine(_url(), connect_args={"timeout": 5})
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"could not connect to ai4iplatform_core: {exc}")
    trans = await conn.begin()
    try:
        if await conn.scalar(text("SELECT to_regclass('usage_events')")) is None:
            pytest.skip("usage_events doesn't exist; migrate the DB to head first")
        yield AsyncSession(bind=conn)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def _event(
    session, *, span: str, occurred_at, tenant=_TENANT, application=_APP, key=_KEY,
    costs=(0, 0, 0),
) -> None:
    await session.execute(text(
        "INSERT INTO usage_events (correlation_id, occurred_at, tenant_id, application_id, api_key_id,"
        " task_type, total_units, input_units_cost, cached_input_units_cost, output_units_cost)"
        " VALUES (:correlation_id, :at, :tenant, :app, :key, 'llm', 1,"
        " :c1, :c2, :c3)"
    ), {"correlation_id": f"test-bucket-{span}", "at": occurred_at, "tenant": tenant, "app": application,
        "key": key, "c1": costs[0], "c2": costs[1], "c3": costs[2]})


async def _daily(session, *, usage_date, tenant=_TENANT, application=_APP, key=_KEY, cost=0) -> None:
    await session.execute(text(
        "INSERT INTO daily_usage (usage_date, billing_month, tenant_id, application_id, api_key_id,"
        " task_type, total_units, input_units_cost)"
        " VALUES (:d, :m, :tenant, :app, :key, 'nmt', 1, :cost)"
    ), {"d": usage_date, "m": usage_date.strftime("%Y-%m"), "tenant": tenant, "app": application,
        "key": key, "cost": cost})


def _by_start(buckets):
    return {b.start: b for b in buckets}


@pytest.mark.asyncio
class TestHourGranularity:
    async def test_today_buckets_by_hour_and_zero_fills_gaps(self, session):
        today = resolve_period("today", None, None, now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc))
        # 2026-10-09 is a Friday; today.start is 2026-10-08 18:30 UTC = 00:00 IST.
        hour_2 = today.start + timedelta(hours=2, minutes=5)
        hour_5 = today.start + timedelta(hours=5, minutes=30)
        await _event(session, span="a", occurred_at=hour_2, costs=(Decimal("10"), 0, 0))
        await _event(session, span="b", occurred_at=hour_5, costs=(Decimal("3"), 0, 0))
        await _event(session, span="c", occurred_at=hour_5 + timedelta(minutes=10), tenant=_OTHER_TENANT,
                     costs=(Decimal("4"), 0, 0))

        buckets = await spend_buckets(session, today, "hour", "tenant_id")

        by_start = _by_start(buckets)
        assert by_start[today.start.astimezone(IST)].spend == Decimal("0")
        hour_2_start = (today.start + timedelta(hours=2)).astimezone(IST)
        assert by_start[hour_2_start].spend == Decimal("10")
        assert by_start[hour_2_start].entities_spending == 1
        hour_5_start = (today.start + timedelta(hours=5)).astimezone(IST)
        assert by_start[hour_5_start].spend == Decimal("7")
        assert by_start[hour_5_start].entities_spending == 2
        assert all((b.end - b.start) == timedelta(hours=1) for b in buckets)

    async def test_yesterday_reads_usage_events_not_daily_usage(self, session):
        """hour granularity bypasses period_sources' usual "yesterday reads
        daily_usage" choice — daily_usage has no hour grain, so a daily_usage
        row for yesterday must NOT show up, and an hour-stamped usage_events
        row must."""
        yesterday = resolve_period("yesterday", None, None, now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc))
        await _daily(session, usage_date=yesterday.from_date, cost=Decimal("999"))
        inside = yesterday.start + timedelta(hours=3, minutes=15)
        await _event(session, span="y", occurred_at=inside, costs=(Decimal("2"), 0, 0))

        buckets = await spend_buckets(session, yesterday, "hour", "tenant_id")

        assert sum(b.spend for b in buckets) == Decimal("2")
        bucket_3 = _by_start(buckets)[(yesterday.start + timedelta(hours=3)).astimezone(IST)]
        assert bucket_3.spend == Decimal("2")
        assert bucket_3.entities_spending == 1


@pytest.mark.asyncio
class TestDayGranularity:
    async def test_merges_rolled_up_days_with_todays_partial_tail(self, session):
        last_7 = resolve_period("last_7_days", None, None,
                                 now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc), include_today=True)
        today_start = resolve_period("today", None, None, now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)).start
        await _daily(session, usage_date=last_7.from_date, cost=Decimal("5"))
        await _event(session, span="today", occurred_at=today_start + timedelta(minutes=5),
                     costs=(Decimal("1"), 0, 0))
        # Before the period: must not count.
        await _daily(session, usage_date=last_7.from_date - timedelta(days=1), cost=Decimal("100"))

        buckets = await spend_buckets(session, last_7, "day", "tenant_id")

        assert len(buckets) == last_7.days
        by_start = _by_start(buckets)
        assert by_start[last_7.start.astimezone(IST)].spend == Decimal("5")
        assert by_start[today_start.astimezone(IST)].spend == Decimal("1")
        # Days with no data in between are zero-filled, not missing.
        middle = last_7.from_date + timedelta(days=2)
        assert by_start[ist_midnight(middle).astimezone(IST)].spend == Decimal("0")

    async def test_filters_scope_by_tenant_and_application(self, session):
        today = resolve_period("today", None, None, now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc))
        inside = today.start + timedelta(minutes=5)
        await _event(session, span="in", occurred_at=inside, tenant=_TENANT, application=_APP,
                     costs=(Decimal("9"), 0, 0))
        await _event(session, span="other-app", occurred_at=inside, tenant=_TENANT, application=_OTHER_APP,
                     costs=(Decimal("50"), 0, 0))
        await _event(session, span="other-tenant", occurred_at=inside, tenant=_OTHER_TENANT, application=_APP,
                     costs=(Decimal("50"), 0, 0))

        buckets = await spend_buckets(
            session, today, "day", "application_id", filters={"tenant_id": _TENANT, "application_id": _APP},
        )
        assert sum(b.spend for b in buckets) == Decimal("9")


@pytest.mark.asyncio
class TestWeekGranularity:
    async def test_entities_are_unioned_not_summed_across_sources(self, session):
        """The last (in-progress) week of a >31-day period spans both
        already-rolled-up days (daily_usage) and today (usage_events). The
        same tenant spending on both must count once, not twice — a plain
        per-source COUNT(DISTINCT) added together would double-count it."""
        now = datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)
        period = resolve_period("custom", "2026-08-01", "2026-10-09", now=now, include_today=True)
        today_start = resolve_period("today", None, None, now=now).start
        # A day earlier in today's week, already rolled up, same tenant.
        earlier_in_week = today_start - timedelta(days=2)
        await _daily(session, usage_date=earlier_in_week.date(), tenant=_TENANT, cost=Decimal("3"))
        await _event(session, span="today", occurred_at=today_start + timedelta(minutes=5), tenant=_TENANT,
                     costs=(Decimal("4"), 0, 0))
        await _event(session, span="other", occurred_at=today_start + timedelta(minutes=6), tenant=_OTHER_TENANT,
                     costs=(Decimal("1"), 0, 0))

        buckets = await spend_buckets(session, period, "week", "tenant_id")

        last_bucket = max(buckets, key=lambda b: b.start)
        assert last_bucket.spend == Decimal("8")
        assert last_bucket.entities_spending == 2

    async def test_total_spend_matches_sum_of_all_sources(self, session):
        now = datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)
        period = resolve_period("custom", "2026-08-01", "2026-10-09", now=now, include_today=True)
        today_start = resolve_period("today", None, None, now=now).start
        await _daily(session, usage_date=period.from_date, cost=Decimal("11"))
        await _daily(session, usage_date=period.from_date + timedelta(days=10), cost=Decimal("22"))
        await _event(session, span="today", occurred_at=today_start + timedelta(minutes=1),
                     costs=(Decimal("5"), 0, 0))

        buckets = await spend_buckets(session, period, "week", "tenant_id")
        assert sum(b.spend for b in buckets) == Decimal("38")
        assert all((b.end - b.start) == timedelta(weeks=1) for b in buckets)
