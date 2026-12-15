"""Live-DB tests for the Usage Dashboard's usage_events metering backend
(UsageEventsMeteringService over MeteringUsageRepository).

Run against a real Postgres migrated to head, inside a transaction that is
always rolled back — same approach and connection settings as
test_period_usage_repository.py; skipped when no database is reachable.

Seeds request rows (status, no units — one per request) and usage rows
(units, no status) the way the billing consumer writes them, plus a
daily_usage day, and checks every figure counts each request once.
"""
import os
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository, UsageAgg
from app.services.metering_service_usage_events import UsageEventsMeteringService
from app.utils.metering_promql_builder import AbsoluteRange
from app.utils.usage_period import IST, resolve_period

try:
    from dotenv import dotenv_values
except ImportError:
    dotenv_values = None

_ALEMBIC_ENV = (
    Path(__file__).resolve().parents[3]
    / "infrastructure" / "databases" / "migrations" / "postgres" / "alembic" / ".env"
)
_TENANT = 990201
_SERVICE = "test-mue/llm-svc"
_MODEL = "test-mue-llm-model"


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
        if await conn.scalar(text("SELECT to_regclass('ix_usage_events_request_rows')")) is None:
            pytest.skip("usage_events request-row index missing; migrate the DB to head first")
        yield AsyncSession(bind=conn)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


def _mid(day: date) -> datetime:
    """IST midnight of ``day``, in UTC."""
    return datetime.combine(day, time(), tzinfo=IST).astimezone(timezone.utc)


_TODAY = datetime.now(IST).date()
_D3, _D4, _D5, _D6 = (_TODAY - timedelta(days=n) for n in (3, 4, 5, 6))


async def _llm_id(session) -> int:
    return await session.scalar(text("SELECT id FROM inference_types WHERE name = 'llm'"))


async def _add_service(session) -> None:
    await session.execute(text(
        "INSERT INTO mm_models (id, model_id, version, version_status, name, task, languages, domain,"
        " inference_endpoint, submitter, is_lang_detection_enabled, is_multilingual, training_dataset)"
        " VALUES (gen_random_uuid(), :m, 'v1', 'ACTIVE', :m, '{\"type\": \"llm\"}', '[]', '[]', '{}', '{}',"
        " false, false, '{}')"
    ), {"m": _MODEL})
    await session.execute(text(
        "INSERT INTO mm_services (id, service_id, name, model_id, model_version, endpoint,"
        " is_multilingual_enabled, task_type, cost_per_unit)"
        " VALUES (gen_random_uuid(), :s, :s, :m, 'v1', 'http://x/v1/chat/completions', false, 'llm', 1)"
    ), {"s": _SERVICE, "m": _MODEL})


async def _request(session, corr: str, at: datetime, status: int, type_id, service=_SERVICE) -> None:
    await session.execute(text(
        "INSERT INTO usage_events (correlation_id, occurred_at, tenant_id, service_id, inference_type_id,"
        " task_type, status_code, total_units) VALUES (:c, :at, :t, :s, :ty, 'llm', :st, 0)"
    ), {"c": corr, "at": at, "t": _TENANT, "s": service, "ty": type_id, "st": status})


async def _usage(session, corr: str, at: datetime, type_id, units, cached=0, output=0) -> None:
    await session.execute(text(
        "INSERT INTO usage_events (correlation_id, occurred_at, tenant_id, service_id, inference_type_id,"
        " task_type, status_code, total_units, cached_input_units, output_units, input_units_cost)"
        " VALUES (:c, :at, :t, :s, :ty, 'llm', NULL, :u, :cu, :ou, 0.5)"
    ), {"c": corr, "at": at, "t": _TENANT, "s": _SERVICE, "ty": type_id, "u": units, "cu": cached, "ou": output})


async def _daily(
    session, day: date, type_id, requests: int, failed: int, units, server_errors: int = 0, timed: int = 0,
) -> None:
    await session.execute(text(
        "INSERT INTO daily_usage (usage_date, billing_month, tenant_id, service_id, inference_type_id, task_type,"
        " request_count, success_count, failed_count, server_error_count, response_time_count, total_units,"
        " input_units_cost)"
        " VALUES (:d, :m, :t, :s, :ty, 'llm', :r, :ok, :f, :se, :rt, :u, 1)"
    ), {"d": day, "m": day.strftime("%Y-%m"), "t": _TENANT, "s": _SERVICE, "ty": type_id,
        "r": requests, "ok": requests - failed, "f": failed, "se": server_errors, "rt": timed, "u": units})


async def _seed(session) -> int:
    """D3: three requests (two 200, one 502), the successes with usage rows
    (the LLM one with a token split); D4: two requests, not rolled up; D5:
    only in daily_usage (four requests, one failed); D6: one request, so
    request rows cover D4 onwards from its start."""
    llm = await _llm_id(session)
    await _add_service(session)
    d3 = _mid(_D3)
    await _request(session, "mue-1", d3 + timedelta(hours=1, minutes=10), 200, llm)
    await _usage(session, "mue-1", d3 + timedelta(hours=1, minutes=9), llm, 300, cached=50, output=100)
    await _request(session, "mue-2", d3 + timedelta(hours=1, minutes=20), 502, llm)
    await _request(session, "mue-3", d3 + timedelta(hours=5), 200, llm)
    await _usage(session, "mue-3", d3 + timedelta(hours=4, minutes=59), llm, 100, output=40)
    d4 = _mid(_D4)
    await _request(session, "mue-4", d4 + timedelta(hours=2), 200, llm)
    await _request(session, "mue-5", d4 + timedelta(hours=3), 429, llm)
    await _daily(session, _D5, llm, requests=4, failed=1, units=Decimal("90"))
    await _request(session, "mue-6", _mid(_D6) + timedelta(hours=9), 200, llm)
    return llm


def _svc(session) -> UsageEventsMeteringService:
    return UsageEventsMeteringService(session)


def _day_range(day: date) -> AbsoluteRange:
    return AbsoluteRange(start=_mid(day), end=_mid(day + timedelta(days=1)))


@pytest.mark.asyncio
class TestRequestCounts:
    async def test_each_request_counted_once_from_its_request_row(self, session):
        await _seed(session)
        rt = await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT),
        )
        assert (rt["total_requests"]["count"], rt["successful_requests"]["count"],
                rt["failed_requests"]["count"]) == (3, 2, 1)
        assert rt["success_rate"]["rate_pct"] == 66.67
        assert rt["avg_rps"]["value"] == round(3 / 86_400, 4)

    async def test_previous_window_figures(self, session):
        """D3 vs D4 (the day before), covered by request rows from D6 on, so
        the previous figures are set."""
        await _seed(session)
        rt = await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT),
        )
        assert (rt["total_requests"]["previous_count"], rt["failed_requests"]["previous_count"]) == (2, 1)
        assert rt["total_requests"]["vs_previous_pct"] == 50.0

    async def test_task_filter(self, session):
        await _seed(session)
        svc = _svc(session)
        llm = await svc.request_total(True, None, None, _day_range(_D3), ["llm"], tenant_id=str(_TENANT))
        nmt = await svc.request_total(True, None, None, _day_range(_D3), ["nmt"], tenant_id=str(_TENANT))
        assert (llm["total_requests"]["count"], nmt["total_requests"]["count"]) == (3, 0)


async def _mark_fallback(session, corr: str) -> None:
    await session.execute(
        text("UPDATE usage_events SET sent_to_fallback = true WHERE correlation_id = :c"), {"c": corr},
    )


@pytest.mark.asyncio
class TestFallbackRequests:
    """The Institution tab's fallback-served count: part of the total, scoped
    and filtered like it, 0 when there were none."""

    async def test_counted_and_still_part_of_the_total(self, session):
        await _seed(session)
        await _mark_fallback(session, "mue-3")
        rt = await _svc(session).request_total(True, None, None, _day_range(_D3), tenant_id=str(_TENANT))
        assert rt["fallback_requests"]["count"] == 1
        assert rt["total_requests"]["count"] == 3   # unchanged

    async def test_split_into_successful_and_failed_by_status(self, session):
        await _seed(session)
        await _mark_fallback(session, "mue-2")   # 502: the fallback failed too
        await _mark_fallback(session, "mue-3")   # 200
        fb = (await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT),
        ))["fallback_requests"]
        assert (fb["count"], fb["successful"]["count"], fb["failed"]["count"]) == (2, 1, 1)

    async def test_zero_when_none_in_the_period(self, session):
        await _seed(session)
        await _mark_fallback(session, "mue-3")   # D3, outside the range below
        rt = await _svc(session).request_total(True, None, None, _day_range(_D4), tenant_id=str(_TENANT))
        assert (rt["fallback_requests"]["count"], rt["fallback_requests"]["formatted"]) == (0, "0")
        assert (rt["fallback_requests"]["successful"]["count"], rt["fallback_requests"]["failed"]["count"]) == (0, 0)

    async def test_only_the_scoped_institution(self, session):
        await _seed(session)
        await _mark_fallback(session, "mue-3")
        other = await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT + 1),
        )
        assert other["fallback_requests"]["count"] == 0

    async def test_previous_is_none_before_fallbacks_were_recorded(self, session):
        """D3 vs D4: no request row before D4 has a response time, so D4's 0
        is not a real figure."""
        await _seed(session)
        await _mark_fallback(session, "mue-3")
        fb = (await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT),
        ))["fallback_requests"]
        assert (fb["previous_count"], fb["previous_formatted"], fb["vs_previous_pct"]) == (None, None, None)
        assert (fb["successful"]["previous_count"], fb["failed"]["previous_count"]) == (None, None)

    async def test_previous_is_set_once_fallbacks_were_recorded(self, session):
        await _seed(session)
        await _mark_fallback(session, "mue-3")
        await session.execute(
            text("UPDATE usage_events SET response_time_ms = 120 WHERE correlation_id = 'mue-6'"),
        )
        fb = (await _svc(session).request_total(
            True, None, None, _day_range(_D3), tenant_id=str(_TENANT),
        ))["fallback_requests"]
        assert (fb["previous_count"], fb["previous_formatted"]) == (0, "0")
        assert (fb["successful"]["previous_count"], fb["failed"]["previous_count"]) == (0, 0)

    async def test_rolled_up_days_add_fallback_count(self, session):
        """D5 is only in daily_usage, D3 only in usage_events: both count."""
        await _seed(session)
        await _mark_fallback(session, "mue-3")
        await session.execute(
            text(
                "UPDATE daily_usage SET fallback_count = '{\"count\": 2, \"success\": 1, \"failure\": 1}'::jsonb"
                " WHERE usage_date = :d AND tenant_id = :t"
            ),
            {"d": _D5, "t": _TENANT},
        )
        week = AbsoluteRange(start=_mid(_TODAY - timedelta(days=7)), end=_mid(_TODAY))
        fb = (await _svc(session).request_total(True, None, None, week, tenant_id=str(_TENANT)))["fallback_requests"]
        assert (fb["count"], fb["successful"]["count"], fb["failed"]["count"]) == (3, 2, 1)


async def _timed(session, corr: str, ms) -> None:
    await session.execute(
        text("UPDATE usage_events SET response_time_ms = :ms WHERE correlation_id = :c"), {"c": corr, "ms": ms},
    )


@pytest.mark.asyncio
class TestPlatformHealthReads:
    """The Adoption report's Platform Health reads (MeteringUsageRepository)."""

    @staticmethod
    async def _seeded_server_errors(
        session, day: date, rolled_up: bool = False, dropped: bool = False,
    ) -> tuple[int, int]:
        """What _seed adds to server_errors() for ``day``:
        the read is platform-wide, so other rows in the DB are subtracted.
        rolled_up adds ``day`` to daily_usage (3 requests, 1 server error);
        dropped then deletes its usage_events rows, as retention does."""
        repo = MeteringUsageRepository(session)
        rng = (_mid(day), _mid(day + timedelta(days=1)))
        before = await repo.server_errors(*rng)
        llm = await _seed(session)
        if rolled_up:
            await _daily(session, day, llm, requests=3, failed=1, units=Decimal("400"), server_errors=1)
        if dropped:
            await _drop(session, day)
        after = await repo.server_errors(*rng)
        return after[0] - before[0], after[1] - before[1]

    async def test_server_errors_are_the_5xx_requests_only(self, session):
        # D3: 200, 502, 200 (with usage rows, which aren't requests)
        assert await self._seeded_server_errors(session, _D3) == (3, 1)

    async def test_a_4xx_is_not_a_server_error(self, session):
        # D4: 200, 429 (the client's error)
        assert await self._seeded_server_errors(session, _D4) == (2, 0)

    async def test_a_rolled_up_day_reads_daily_usage(self, session):
        """A whole day the rollup has: server_error_count, as aggregate() reads."""
        assert await self._seeded_server_errors(session, _D3, rolled_up=True, dropped=True) == (3, 1)

    async def test_a_report_longer_than_a_day_counts_a_dropped_day(self, session):
        repo = MeteringUsageRepository(session)
        rng = (_mid(_D4), _mid(_D3 + timedelta(days=1)))
        before = await repo.server_errors(*rng)
        llm = await _seed(session)
        await _daily(session, _D3, llm, requests=3, failed=1, units=Decimal("400"), server_errors=1)
        await _drop(session, _D3)
        after = await repo.server_errors(*rng)
        # D3 from daily_usage (3, 1), D4 from usage_events (200, 429 -> 2, 0)
        assert (after[0] - before[0], after[1] - before[1]) == (5, 1)

    async def test_when_response_times_begin(self, session):
        await _seed(session)
        repo = MeteringUsageRepository(session)
        day = (_mid(_D3), _mid(_D3 + timedelta(days=1)))
        for corr, ms in (("mue-1", 100), ("mue-2", 4000), ("mue-3", 200)):
            await _timed(session, corr, ms)
        # The first timed request row (other tests' rows may be older), never
        # one after the end it is asked about.
        first = await repo.response_times_from(day[1])
        assert first is not None and first <= day[0] + timedelta(hours=1, minutes=10)   # mue-1
        assert await repo.response_times_from(datetime(2000, 1, 1, tzinfo=timezone.utc)) is None

    @staticmethod
    async def _response_times(session, rng) -> tuple[int, int]:
        agg = (await MeteringUsageRepository(session).aggregate(*rng)).get((), UsageAgg())
        return agg.response_time_ms, agg.response_time_count

    async def test_average_latency_sums_timed_request_rows(self, session):
        """usage_events: every request row with a response time, failed ones
        included; rows without one are not in the divisor."""
        day = (_mid(_D3), _mid(_D3 + timedelta(days=1)))
        before = await self._response_times(session, day)
        await _seed(session)
        for corr, ms in (("mue-1", 100), ("mue-2", 4000)):   # mue-2 is the 502
            await _timed(session, corr, ms)
        after = await self._response_times(session, day)
        assert (after[0] - before[0], after[1] - before[1]) == (4100, 2)   # mue-3 has none

    async def test_average_latency_reads_a_dropped_day_from_the_rollup(self, session):
        """A whole day only in daily_usage: total_response_time_ms /
        response_time_count, so a month's average outlives usage_events."""
        day = (_mid(_D3), _mid(_D3 + timedelta(days=1)))
        before = await self._response_times(session, day)
        llm = await _seed(session)
        await _daily(session, _D3, llm, requests=3, failed=1, units=Decimal("400"), timed=2)
        await session.execute(text(
            "UPDATE daily_usage SET total_response_time_ms = 240 WHERE usage_date = :d AND tenant_id = :t"
        ), {"d": _D3, "t": _TENANT})
        await _drop(session, _D3)
        after = await self._response_times(session, day)
        assert (after[0] - before[0], after[1] - before[1]) == (240, 2)

    async def test_response_times_begin_on_an_earlier_rolled_up_day(self, session):
        """Retention dropped the day's rows: its rollup rows (with response
        times) begin it, so the report's fallback rate isn't cut to the
        days usage_events keeps."""
        llm = await _seed(session)
        repo = MeteringUsageRepository(session)
        end = _mid(_D3 + timedelta(days=1))
        for corr in ("mue-1", "mue-2", "mue-3"):
            await _timed(session, corr, 100)
        await _daily(session, _D6, llm, requests=1, failed=0, units=Decimal("1"), timed=1)
        await _drop(session, _D6)
        first = await repo.response_times_from(end)
        assert first is not None and first <= _mid(_D6)


@pytest.mark.asyncio
class TestChart:
    async def test_hourly_buckets_from_usage_events(self, session):
        await _seed(session)
        graph = await _svc(session).request_volume_chart(_day_range(_D3), None, tenant_id=str(_TENANT))

        assert graph.step == "1h"
        succ, fail = (s.points for s in graph.series)
        assert len(succ) == 24 and succ[0].ts == int(_mid(_D3).timestamp())
        assert (succ[1].value, fail[1].value, succ[5].value) == (1, 1, 1)
        assert sum(p.value for p in succ) == 2 and sum(p.value for p in fail) == 1

    async def test_daily_buckets_mix_rollup_and_usage_events(self, session):
        """D5 is only in daily_usage, D4 and D3 only in usage_events (not
        rolled up): every day shows, none as zero."""
        await _seed(session)
        week = AbsoluteRange(start=_mid(_TODAY - timedelta(days=7)), end=_mid(_TODAY))
        graph = await _svc(session).request_volume_chart(week, None, tenant_id=str(_TENANT))

        assert graph.step == "1d"
        succ, fail = ({p.ts: p.value for p in s.points} for s in graph.series)
        assert len(succ) == 7
        at = lambda d: int(_mid(d).timestamp())   # noqa: E731
        assert (succ[at(_D5)], fail[at(_D5)]) == (3, 1)
        assert (succ[at(_D4)], fail[at(_D4)]) == (1, 1)
        assert (succ[at(_D3)], fail[at(_D3)]) == (2, 1)


@pytest.mark.asyncio
class TestModelBreakdown:
    async def test_requests_success_and_llm_tokens_per_service(self, session):
        await _seed(session)
        breakdown = await _svc(session).model_breakdown(
            None, _day_range(_D3), tenant_id=str(_TENANT),
        )
        (row,) = [s for s in breakdown["services"] if s["service_id"] == _SERVICE]
        assert (row["requests"], row["success_pct"], row["task_type"]) == (3, 66.67, "llm")
        assert row["native_units"] == 400
        assert {e["key"]: e["units"] for e in row["native_breakdown"]} == {
            "input": 210, "cached_input": 50, "output": 140,
        }


@pytest.mark.asyncio
class TestTenantsAndCoverage:
    async def test_concentration_and_active_tenants(self, session):
        await _seed(session)
        svc = _svc(session)
        conc = await svc.usage_concentration(50, _day_range(_D3))
        mine = [t for t in conc["top_tenants"] if t["tenant"] == str(_TENANT)]
        assert mine and mine[0]["requests"] == 3

    async def test_data_since(self, session):
        await _seed(session)
        svc = _svc(session)
        # Request rows from before D3 cover it from its start.
        d3 = resolve_period("custom", _D3.isoformat(), _D3.isoformat())
        assert await svc.data_since(d3) == d3.start
        # Long before any request row: no data.
        old = resolve_period("custom", "2001-01-01", "2001-01-02")
        assert await svc.data_since(old) is None


@pytest.mark.asyncio
class TestPreviousWindowCoverage:
    async def test_no_previous_figures_before_request_rows_begin(self, session):
        """The day before the first request row: not covered, so None —
        rather than a comparison against a day with no request rows."""
        llm = await _llm_id(session)
        await _add_service(session)
        if await session.scalar(text(
            "SELECT 1 FROM usage_events WHERE status_code IS NOT NULL AND total_units = 0"
            " AND occurred_at < :d LIMIT 1"
        ), {"d": _mid(_D3)}):
            pytest.skip("the database already holds request rows from before D3")
        await _request(session, "mue-x", _mid(_D3) + timedelta(hours=1), 200, llm)
        rt = await _svc(session).request_total(True, None, None, _day_range(_D3), tenant_id=str(_TENANT))
        assert rt["total_requests"]["count"] == 1
        assert rt["total_requests"]["previous_count"] is None


@pytest.mark.asyncio
class TestRequestRowCounting:
    """Request rows are counted one per row, not by distinct correlation id:
    a client can reuse one X-Correlation-ID across calls, and each call is
    still a request (as Prometheus counted). Rows from before the cut-over
    stand in for their request and are still counted by correlation id."""

    async def test_reused_correlation_id_counts_every_request(self, session):
        llm = await _llm_id(session)
        await _add_service(session)
        base = _mid(_D3) + timedelta(hours=1)
        await _request(session, "mue-reused", base, 200, llm)
        await _request(session, "mue-reused", base + timedelta(seconds=30), 502, llm)
        rt = await _svc(session).request_total(True, None, None, _day_range(_D3), tenant_id=str(_TENANT))
        assert (rt["total_requests"]["count"], rt["failed_requests"]["count"]) == (2, 1)

        graph = await _svc(session).request_volume_chart(_day_range(_D3), None, tenant_id=str(_TENANT))
        succ, fail = (s.points for s in graph.series)
        assert (succ[1].value, fail[1].value) == (1, 1)

    async def test_pre_cutover_rows_count_once_per_request(self, session):
        """Old-style rows (a status and units): a chunked request's two rows
        are one request."""
        llm = await _llm_id(session)
        await _add_service(session)
        base = _mid(_D3) + timedelta(hours=2)
        for i, units in enumerate((40, 60)):
            await session.execute(text(
                "INSERT INTO usage_events (correlation_id, occurred_at, tenant_id, service_id, inference_type_id,"
                " task_type, status_code, total_units) VALUES ('mue-old', :at, :t, :s, :ty, 'llm', 200, :u)"
            ), {"at": base + timedelta(seconds=i), "t": _TENANT, "s": _SERVICE, "ty": llm, "u": units})
        rt = await _svc(session).request_total(True, None, None, _day_range(_D3), tenant_id=str(_TENANT))
        assert rt["total_requests"]["count"] == 1


async def _drop(session, *days: date) -> None:
    """Drop ``days``' usage_events rows, as pyjob's retention does once they
    are rolled up (rolled back with the test's transaction)."""
    for day in days:
        await session.execute(
            text("DELETE FROM usage_events WHERE occurred_at >= :s AND occurred_at < :e"),
            {"s": _mid(day), "e": _mid(day + timedelta(days=1))},
        )


@pytest.mark.asyncio
class TestDroppedDays:
    """Days past usage_events' retention: dropped by pyjob, only in daily_usage."""

    async def test_a_range_starting_mid_day_counts_the_dropped_day_whole(self, session):
        """D5 can't be cut at 12:00 any more: the range runs to its end, so the
        whole day counts; the range ending at 12:00 leaves it out, so
        back-to-back ranges count it once."""
        await _seed(session)
        await _drop(session, _D5)
        noon = _mid(_D5) + timedelta(hours=12)
        svc = _svc(session)
        after = await svc.request_total(
            True, None, None, AbsoluteRange(start=noon, end=_mid(_D4)), tenant_id=str(_TENANT),
        )
        before = await svc.request_total(
            True, None, None, AbsoluteRange(start=_mid(_D6), end=noon), tenant_id=str(_TENANT),
        )
        assert after["total_requests"]["count"] == 4
        assert before["total_requests"]["count"] == 1    # D6's request only

    async def test_dropped_whole_days_read_daily_usage_only(self, session):
        """A dropped day's late rows, still waiting in usage_events for the
        next run to add them, don't count twice."""
        llm = await _seed(session)
        await _drop(session, _D5)
        await _request(session, "mue-late", _mid(_D5) + timedelta(hours=3), 200, llm)
        rt = await _svc(session).request_total(True, None, None, _day_range(_D5), tenant_id=str(_TENANT))
        assert rt["total_requests"]["count"] == 4

    async def test_no_hourly_chart_for_a_dropped_day(self, session):
        await _seed(session)
        await _drop(session, _D5)
        assert await _svc(session).request_volume_chart(_day_range(_D5), None, tenant_id=str(_TENANT)) is None

    async def test_data_since_from_dropped_days(self, session):
        """Once a day's request rows are dropped, its rollup tells when data
        begins: a dropped day before the range covers it, else the first
        dropped day inside it begins at its midnight."""
        llm = await _llm_id(session)
        await _add_service(session)
        if await session.scalar(text(
            "SELECT 1 FROM usage_events WHERE status_code IS NOT NULL AND total_units = 0"
            " AND occurred_at < :d LIMIT 1"
        ), {"d": _mid(_TODAY)}):
            pytest.skip("the database already holds request rows from before today")
        await _daily(session, _D6, llm, requests=2, failed=0, units=0)
        await _daily(session, _D5, llm, requests=3, failed=0, units=0)
        await _drop(session, _D6, _D5)
        await _request(session, "mue-kept", _mid(_D4) + timedelta(hours=1), 200, llm)
        svc = _svc(session)

        d5 = resolve_period("custom", _D5.isoformat(), _D5.isoformat())
        assert await svc.data_since(d5) == d5.start          # D6 before it
        d6_d4 = resolve_period("custom", _D6.isoformat(), _D4.isoformat())
        assert await svc.data_since(d6_d4) == d6_d4.start    # begins on D6, a dropped day
        rt = await svc.request_total(True, None, None, _day_range(_D5), tenant_id=str(_TENANT))
        assert rt["total_requests"]["previous_count"] == 2   # D6 vs D5: covered

    async def test_previous_span_ending_mid_dropped_day_compares_whole_days(self, session):
        """Like last 7 days at 20:00: D4 00:00 -> D3 20:00 against the 2 days
        before, which ends at D5 20:00 — and D5 is dropped (only in
        daily_usage), so its first 20 hours can't be counted. The vs-previous
        figures compare whole days instead: D4 against D6. The counts shown
        still cover the whole range."""
        llm = await _seed(session)
        # Request rows cover the previous span from its start (D6).
        await _daily(session, _D6 - timedelta(days=1), llm, requests=1, failed=0, units=0)
        rng = AbsoluteRange(
            start=_mid(_D4), end=_mid(_D3) + timedelta(hours=20), previous_shift_seconds=2 * 86_400,
        )
        rt = await _svc(session).request_total(True, None, None, rng, tenant_id=str(_TENANT))
        total = rt["total_requests"]
        # Shown: D4 (200, 429) + D3 until 20:00 (200, 502, 200).
        assert (total["count"], rt["failed_requests"]["count"]) == (5, 2)
        # Compared: D4's 2 requests against D6's 1 (not D6 + nothing of D5: +400%).
        assert (total["previous_count"], total["vs_previous_pct"]) == (1, 100.0)
        assert (rt["failed_requests"]["previous_count"], rt["failed_requests"]["vs_previous_pct"]) == (0, None)
        # A span ending at a dropped day's midnight is whole: nothing to cut.
        repo = MeteringUsageRepository(session)
        assert await repo.ends_mid_dropped_day(_mid(_D5)) is False
        assert await repo.ends_mid_dropped_day(_mid(_D5) + timedelta(hours=20)) is True

    async def test_model_usage_growth_compares_whole_days(self, session):
        """Last 30 whole days vs the 30 before, both from midnight: not
        windows ending now, whose edge days (dropped) would make the current
        one longer. Today's request isn't counted."""
        if await session.scalar(text(
            "SELECT 1 FROM daily_usage WHERE usage_date >= :d UNION ALL"
            " SELECT 1 FROM usage_events WHERE occurred_at >= :at LIMIT 1"
        ), {"d": _TODAY - timedelta(days=61), "at": _mid(_TODAY - timedelta(days=61))}):
            pytest.skip("the database already holds usage from the last 61 days")
        llm = await _llm_id(session)
        await _add_service(session)
        day = lambda n: _TODAY - timedelta(days=n)  # noqa: E731
        await _daily(session, day(61), llm, requests=1, failed=0, units=0)    # covers the 60 days
        await _daily(session, day(60), llm, requests=1, failed=0, units=0)    # previous
        await _daily(session, day(31), llm, requests=1, failed=0, units=0)    # previous
        await _daily(session, day(30), llm, requests=2, failed=0, units=0)    # current
        await _daily(session, day(1), llm, requests=2, failed=0, units=0)     # current
        now = datetime.now(timezone.utc)
        await _request(session, "mue-today", max(_mid(_TODAY), now - timedelta(minutes=1)), 200, llm)
        # 4 against 2. Windows ending now would count today's request too, and
        # day 30 (dropped, cut mid-day) in the current window only: 5 vs 2, +150%.
        assert await _svc(session).model_usage_growth_pct() == 100.0

    async def test_fallbacks_recorded_by_from_dropped_days(self, session):
        llm = await _llm_id(session)
        await _add_service(session)
        if await session.scalar(text(
            "SELECT 1 FROM usage_events WHERE status_code IS NOT NULL AND total_units = 0"
            " AND occurred_at < :d LIMIT 1"
        ), {"d": _mid(_D4)}):
            pytest.skip("the database already holds request rows from before D4")
        if await session.scalar(text(
            "SELECT 1 FROM daily_usage WHERE source = 'rollup' AND response_time_count > 0"
            " AND usage_date < :d LIMIT 1"
        ), {"d": _D4}):
            pytest.skip("the database already holds rolled-up response times from before D4")
        await _daily(session, _D6, llm, requests=2, failed=0, units=0)
        await _drop(session, _D6)
        repo = _svc(session)._usage
        assert await repo.fallbacks_recorded_by(_mid(_D4)) is False
        await session.execute(text(
            "UPDATE daily_usage SET response_time_count = 2, total_response_time_ms = 240"
            " WHERE usage_date = :d AND tenant_id = :t"
        ), {"d": _D6, "t": _TENANT})
        assert await repo.fallbacks_recorded_by(_mid(_D4)) is True

    async def test_first_request_from_the_rollup_once_usage_events_dropped_it(self, session):
        llm = await _seed(session)
        await _daily(session, _TODAY - timedelta(days=40), llm, requests=1, failed=0, units=0)
        first = await _svc(session).first_request_at(None, tenant_id=str(_TENANT))
        assert first == _mid(_TODAY - timedelta(days=40))

    async def test_first_request_keeps_its_exact_time_while_usage_events_has_the_day(self, session):
        await _seed(session)     # D5 in daily_usage; D6's request at 09:00 in usage_events
        await _daily(session, _D6, await _llm_id(session), requests=1, failed=0, units=0)
        first = await _svc(session).first_request_at(None, tenant_id=str(_TENANT))
        assert first == _mid(_D6) + timedelta(hours=9)


_APP_A, _APP_B, _APP_C = 990301, 990302, 990303
_KEY_A1, _KEY_A2, _KEY_B1 = 990401, 990402, 990403


async def _app_request(session, corr: str, at: datetime, app, key, status=200, units=0) -> None:
    """A request row (units 0, a status), or with units and no status a usage row."""
    await session.execute(text(
        "INSERT INTO usage_events (correlation_id, occurred_at, tenant_id, application_id, api_key_id,"
        " task_type, status_code, total_units) VALUES (:c, :at, :t, :a, :k, 'llm', :st, :u)"
    ), {"c": corr, "at": at, "t": _TENANT, "a": app, "k": key, "st": status, "u": units})


@pytest.mark.asyncio
class TestApplicationReads:
    """The Applications tab's reads: requests by application and API key."""

    async def test_activity_buckets_list_applications_and_keys_with_request_rows(self, session):
        start = _mid(_D3)
        hour = lambda h, m=0: start + timedelta(hours=h, minutes=m)   # noqa: E731
        await _app_request(session, "ab-1", hour(1), _APP_A, _KEY_A1)
        await _app_request(session, "ab-2", hour(1, 30), _APP_A, _KEY_A2, status=502)  # failed, still a request
        await _app_request(session, "ab-3", hour(1, 45), _APP_B, _KEY_B1)
        await _app_request(session, "ab-4", hour(2), _APP_C, None, status=None, units=10)  # usage row only
        await _app_request(session, "ab-5", hour(5), _APP_B, _KEY_B1)

        buckets = await MeteringUsageRepository(session).activity_buckets(
            start, start + timedelta(days=1), 3600, tenant_id=_TENANT,
        )
        assert buckets == {
            1: {(_APP_A, _KEY_A1), (_APP_A, _KEY_A2), (_APP_B, _KEY_B1)},
            5: {(_APP_B, _KEY_B1)},
        }
        one_app = await MeteringUsageRepository(session).activity_buckets(
            start, start + timedelta(days=1), 3600, tenant_id=_TENANT, application_id=_APP_B,
        )
        assert one_app == {1: {(_APP_B, _KEY_B1)}, 5: {(_APP_B, _KEY_B1)}}

    async def test_aggregate_by_application_and_key_mixes_rollup_and_usage_events(self, session):
        await session.execute(text(
            "INSERT INTO daily_usage (usage_date, billing_month, tenant_id, application_id, api_key_id,"
            " task_type, request_count, success_count, failed_count)"
            " VALUES (:d, :m, :t, :a, :k, 'llm', 4, 3, 1)"
        ), {"d": _D5, "m": _D5.strftime("%Y-%m"), "t": _TENANT, "a": _APP_A, "k": _KEY_A1})
        await _app_request(session, "ag-1", _mid(_D3) + timedelta(hours=2), _APP_A, _KEY_A1)
        await _app_request(session, "ag-2", _mid(_D3) + timedelta(hours=3), _APP_B, _KEY_B1, status=500)

        rows = await MeteringUsageRepository(session).aggregate(
            _mid(_D5), _mid(_D3 + timedelta(days=1)), ("application_id", "api_key_id"), tenant_id=_TENANT,
        )
        assert (rows[(_APP_A, _KEY_A1)].requests, rows[(_APP_A, _KEY_A1)].failed) == (5, 1)
        assert (rows[(_APP_B, _KEY_B1)].requests, rows[(_APP_B, _KEY_B1)].failed) == (1, 1)

    async def test_application_filter_keeps_one_applications_rows(self, session):
        await session.execute(text(
            "INSERT INTO daily_usage (usage_date, billing_month, tenant_id, application_id, api_key_id,"
            " task_type, request_count, success_count, failed_count)"
            " VALUES (:d, :m, :t, :a, :k, 'llm', 4, 3, 1), (:d, :m, :t, :b, :kb, 'llm', 7, 7, 0)"
        ), {"d": _D5, "m": _D5.strftime("%Y-%m"), "t": _TENANT, "a": _APP_A, "k": _KEY_A1, "b": _APP_B, "kb": _KEY_B1})
        start = _mid(_D3)
        await _app_request(session, "af-1", start + timedelta(hours=2), _APP_A, _KEY_A2, status=500)
        await _app_request(session, "af-2", start + timedelta(hours=2), _APP_B, _KEY_B1)
        repo = MeteringUsageRepository(session)

        rows = await repo.aggregate(
            _mid(_D5), _mid(_D3 + timedelta(days=1)), ("api_key_id",), tenant_id=_TENANT, application_id=_APP_A,
        )
        assert {key: (agg.requests, agg.failed) for (key,), agg in rows.items()} == {_KEY_A1: (4, 1), _KEY_A2: (1, 1)}
        buckets = await repo.request_buckets(
            start, start + timedelta(days=1), 3600, tenant_id=_TENANT, application_id=_APP_A,
        )
        assert buckets == {2: (1, 1)}
