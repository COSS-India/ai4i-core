"""Unit tests for ApplicationActivityService.get_summary — the Applications
tab KPIs. The usage repository and auth_db are mocked."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.repositories.pay_per_use.metering_usage import UsageAgg
from app.services.pay_per_use.application_activity_service import (
    ApplicationActivityService,
    ApplicationListQuery,
)
from app.utils.usage_period import IST, ist_midnight, resolve_period

_NOW = datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)
_PERIOD = resolve_period("last_7_days", None, None, now=_NOW, include_today=True)
_SHIFT = timedelta(days=7)


def _rows(*rows):
    return SimpleNamespace(all=lambda: [SimpleNamespace(**r) for r in rows])


def _auth_db(apps: list[tuple[int, int]], keys: list[tuple[int, int]]) -> MagicMock:
    """apps: (application id, tenant id); keys: (key id, application id)."""
    auth_db = MagicMock()
    auth_db.execute = AsyncMock(side_effect=[
        _rows(*({"id": a, "tenant_id": t} for a, t in apps)),
        _rows(*({"id": k, "application_id": a} for k, a in keys)),
    ])
    return auth_db


def _usage(by_span: dict, *, covered: bool = True, dropped_mid: bool = False) -> MagicMock:
    """by_span: {span start: {(application id, key id): requests}}."""
    usage = MagicMock()

    async def aggregate(start, end, group_by, tenant_id=None):
        assert group_by == ("application_id", "api_key_id")
        return {k: UsageAgg(requests=n) for k, n in by_span.get(start, {}).items()}

    usage.aggregate = AsyncMock(side_effect=aggregate)
    usage.ends_mid_dropped_day = AsyncMock(return_value=dropped_mid)
    usage.request_rows_from = AsyncMock(
        side_effect=lambda start, end: start if covered or start == _PERIOD.start else None,
    )
    return usage


APPS = [(1, 10), (2, 10), (3, 20), (4, 20)]
KEYS = [(100, 1), (101, 1), (200, 2)]          # apps 3 and 4 have no current key


async def _summary(usage, tenant_id=None, auth_db=None):
    auth_db = auth_db if auth_db is not None else _auth_db(APPS, KEYS)
    return await ApplicationActivityService(usage).get_summary(tenant_id, _PERIOD, auth_db)


@pytest.mark.asyncio
async def test_totals_and_active_counts_with_trend():
    usage = _usage({
        _PERIOD.start: {(1, 100): 5, (1, 101): 2, (2, 200): 1},
        _PERIOD.start - _SHIFT: {(1, 100): 3},
    })
    result = await _summary(usage)

    assert result.totalApplications == 4
    assert result.institutionCount == 2
    assert result.applicationsWithoutApiKeys.count == 2
    assert result.applicationsWithoutApiKeys.percentage == 50.0
    assert result.applicationsWithoutApiKeys.institutionCount == 1
    assert result.totalApiKeys.count == 3
    assert result.totalApiKeys.applicationsWithApiKeys == 2

    assert result.activeApplications.count == 2
    assert result.activeApplications.percentage == 50.0
    assert result.activeApplications.previousCount == 1
    assert result.activeApplications.vsPreviousPct == 100.0
    assert result.activeApiKeys.count == 3
    assert result.activeApiKeys.percentage == 100.0
    assert result.activeApiKeys.previousCount == 1
    assert result.activeApiKeys.vsPreviousPct == 200.0
    assert result.period.partial is False


@pytest.mark.asyncio
async def test_usage_of_deleted_apps_and_revoked_keys_is_not_counted():
    """Only current applications and keys count, so % stays within 100."""
    usage = _usage({_PERIOD.start: {(1, 100): 1, (9, 900): 4, (2, 999): 2}})
    result = await _summary(usage)

    assert result.activeApplications.count == 2         # app 9 no longer exists
    assert result.activeApiKeys.count == 1              # key 999 is revoked / expired


@pytest.mark.asyncio
async def test_group_without_requests_is_not_active():
    usage = _usage({_PERIOD.start: {(1, 100): 0}})
    result = await _summary(usage)
    assert result.activeApplications.count == 0
    assert result.activeApiKeys.count == 0


@pytest.mark.asyncio
async def test_previous_is_none_when_request_rows_do_not_cover_it():
    usage = _usage({_PERIOD.start: {(1, 100): 1}}, covered=False)
    result = await _summary(usage)

    assert result.activeApplications.count == 1
    assert result.activeApplications.previousCount is None
    assert result.activeApplications.vsPreviousPct is None
    assert result.activeApiKeys.previousCount is None


@pytest.mark.asyncio
async def test_previous_zero_has_no_growth_pct():
    usage = _usage({_PERIOD.start: {(1, 100): 1}})
    result = await _summary(usage)
    assert result.activeApplications.previousCount == 0
    assert result.activeApplications.vsPreviousPct is None


@pytest.mark.asyncio
async def test_previous_ending_mid_dropped_day_compares_whole_days():
    """The previous span is cut at that day's midnight, and the current one is
    compared over the same length, as the Overview's request total does."""
    prev_start = _PERIOD.start - _SHIFT
    prev_end = ist_midnight((_PERIOD.end - _SHIFT).astimezone(IST).date())
    usage = _usage({
        _PERIOD.start: {(1, 100): 1, (2, 200): 1},
        prev_start: {(1, 100): 1},
    }, dropped_mid=True)

    calls = []
    original = usage.aggregate.side_effect

    async def recording(start, end, group_by, tenant_id=None):
        calls.append((start, end))
        if (start, end) == (_PERIOD.start, prev_end + _SHIFT):
            return {(1, 100): UsageAgg(requests=1)}    # app 2's request came later
        return await original(start, end, group_by, tenant_id)

    usage.aggregate.side_effect = recording
    result = await _summary(usage)

    assert (prev_start, prev_end) in calls
    assert result.activeApplications.count == 2           # shown over the whole period
    assert result.activeApplications.previousCount == 1
    assert result.activeApplications.vsPreviousPct == 0.0  # 1 vs 1 over whole days


@pytest.mark.asyncio
async def test_one_institution_scopes_auth_and_usage_queries():
    usage = _usage({_PERIOD.start: {(1, 100): 1}})
    auth_db = _auth_db([(1, 10), (2, 10)], [(100, 1)])
    result = await _summary(usage, "10", auth_db)

    for call in auth_db.execute.call_args_list:
        assert "a.tenant_id = :tenant_id" in str(call.args[0])
        assert call.args[1] == {"tenant_id": 10}
    assert all(c.kwargs["tenant_id"] == 10 for c in usage.aggregate.call_args_list)
    assert result.totalApplications == 2
    assert result.applicationsWithoutApiKeys.count == 1


@pytest.mark.asyncio
async def test_all_institutions_has_no_tenant_filter():
    usage = _usage({})
    auth_db = _auth_db(APPS, KEYS)
    await _summary(usage, None, auth_db)

    for call in auth_db.execute.call_args_list:
        assert ":tenant_id" not in str(call.args[0])
    assert "k.is_active" in str(auth_db.execute.call_args_list[1].args[0])
    assert "k.expires_at" in str(auth_db.execute.call_args_list[1].args[0])
    assert all(c.kwargs["tenant_id"] is None for c in usage.aggregate.call_args_list)


@pytest.mark.asyncio
async def test_no_auth_db_or_bad_tenant_id_reads_as_empty_without_usage_queries():
    for tenant_id, auth_db in ((None, None), ("abc", _auth_db(APPS, KEYS))):
        usage = _usage({_PERIOD.start: {(1, 100): 3}})
        result = await ApplicationActivityService(usage).get_summary(tenant_id, _PERIOD, auth_db)
        usage.aggregate.assert_not_called()
        assert result.totalApplications == 0
        assert result.activeApplications.count == 0
        assert result.activeApplications.percentage == 0.0
        assert result.applicationsWithoutApiKeys.percentage == 0.0


# ── Applications with Requests chart ─────────────────────────────────────────

def _chart_usage(*, hourly: dict | None = None, daily: dict | None = None) -> MagicMock:
    """hourly: {bucket: app ids}; daily: {(IST day, app id): requests}."""
    usage = MagicMock()
    usage.application_buckets = AsyncMock(return_value=hourly or {})
    usage.aggregate = AsyncMock(return_value={k: UsageAgg(requests=n) for k, n in (daily or {}).items()})
    usage.request_rows_from = AsyncMock(side_effect=lambda start, end: start)
    return usage


async def _chart(usage, period, tenant_id=None, auth_db=None):
    auth_db = auth_db if auth_db is not None else _auth_db(APPS, KEYS)
    return await ApplicationActivityService(usage).get_chart(tenant_id, period, auth_db)


@pytest.mark.asyncio
async def test_today_is_hourly_with_a_partial_last_bar():
    period = resolve_period("today", None, None, now=_NOW, include_today=True)   # 00:00 → 14:20 IST
    usage = _chart_usage(hourly={0: {1, 2}, 3: {1, 9}, 14: {4}})
    result = await _chart(usage, period)

    assert result.step == "1h"
    assert len(result.points) == 15                      # 14 whole hours + the current one
    assert result.points[0].ts == int(period.start.timestamp())
    assert result.points[1].ts - result.points[0].ts == 3600
    assert [p.value for p in result.points][:4] == [2, 0, 0, 1]   # app 9 no longer exists
    assert result.points[14].value == 1
    assert [p.partial for p in result.points] == [False] * 14 + [True]
    usage.aggregate.assert_not_called()


@pytest.mark.asyncio
async def test_yesterday_is_24_whole_hours():
    period = resolve_period("yesterday", None, None, now=_NOW, include_today=True)
    result = await _chart(_chart_usage(), period)

    assert result.step == "1h"
    assert len(result.points) == 24
    assert not any(p.partial for p in result.points)
    assert all(p.value == 0 for p in result.points)      # empty bars are 0


@pytest.mark.asyncio
async def test_last_7_days_is_daily_from_ist_days():
    usage = _chart_usage(daily={
        (_PERIOD.from_date, 1): 3,
        (_PERIOD.from_date, 2): 1,
        (_PERIOD.from_date + timedelta(days=2), 1): 0,    # no requests: not counted
        (_PERIOD.to_date, 3): 2,
    })
    result = await _chart(usage, _PERIOD)

    assert result.step == "1d"
    assert usage.aggregate.call_args.args[2] == ("day", "application_id")
    assert [p.value for p in result.points] == [2, 0, 0, 0, 0, 0, 1]
    assert result.points[-1].partial is True             # today, up to now
    usage.application_buckets.assert_not_called()


@pytest.mark.asyncio
async def test_long_range_is_weekly_and_counts_an_application_once_a_week():
    period = resolve_period("custom", "2026-08-01", "2026-09-29", now=_NOW, include_today=True)  # 60 days
    first = period.from_date
    usage = _chart_usage(daily={
        (first, 1): 1,
        (first + timedelta(days=3), 1): 5,               # same week: still one application
        (first + timedelta(days=3), 2): 1,
        (first + timedelta(days=58), 4): 1,               # in the 4-day tail
    })
    result = await _chart(usage, period)

    assert result.step == "1w"
    assert len(result.points) == 9                       # 8 whole weeks + 4 days
    assert result.points[0].value == 2
    assert result.points[8].value == 1
    assert [p.partial for p in result.points] == [False] * 8 + [True]


@pytest.mark.asyncio
async def test_chart_scopes_to_one_institution():
    usage = _chart_usage(hourly={0: {1}})
    period = resolve_period("today", None, None, now=_NOW, include_today=True)
    await _chart(usage, period, "10", _auth_db([(1, 10)], []))
    assert usage.application_buckets.call_args.kwargs["tenant_id"] == 10


@pytest.mark.asyncio
async def test_chart_without_applications_skips_usage_queries():
    usage = _chart_usage(hourly={0: {1}})
    period = resolve_period("today", None, None, now=_NOW, include_today=True)
    result = await _chart(usage, period, "abc")

    usage.application_buckets.assert_not_called()
    assert all(p.value == 0 for p in result.points)


# --- Applications table (get_list) ---

DETAILS = [
    {"id": 1, "name": "Portal", "domain": "Health", "organisation": "Alpha Uni"},
    {"id": 2, "name": "chatbot", "domain": "education", "organisation": "Alpha Uni"},
    {"id": 3, "name": "Analytics", "domain": None, "organisation": "Beta Institute"},
    {"id": 4, "name": "Kiosk", "domain": "Health", "organisation": "Beta Institute"},
]


def _list_auth_db(apps=APPS, keys=KEYS, details=DETAILS) -> MagicMock:
    auth_db = MagicMock()
    auth_db.execute = AsyncMock(side_effect=[
        _rows(*({"id": a, "tenant_id": t} for a, t in apps)),
        _rows(*({"id": k, "application_id": a} for k, a in keys)),
        _rows(*details),
    ])
    return auth_db


def _list_usage(groups: dict) -> MagicMock:
    """groups: {(application id, key id): (requests, failed, fallback)}."""
    usage = MagicMock()

    async def aggregate(start, end, group_by, tenant_id=None):
        assert group_by == ("application_id", "api_key_id")
        return {k: UsageAgg(requests=r, failed=f, fallback=fb) for k, (r, f, fb) in groups.items()}

    usage.aggregate = AsyncMock(side_effect=aggregate)
    usage.request_rows_from = AsyncMock(side_effect=lambda start, end: start)
    return usage


USAGE_GROUPS = {
    (1, 100): (60, 6, 3),
    (1, 999): (20, 2, 1),     # a revoked key: its requests still count for app 1
    (2, 200): (20, 0, 0),
    (9, 900): (50, 0, 0),     # a deleted application: not listed, not in the total
}


async def _list(usage=None, tenant_id=None, auth_db=None, **kwargs):
    usage = usage or _list_usage(USAGE_GROUPS)
    auth_db = auth_db if auth_db is not None else _list_auth_db()
    return await ApplicationActivityService(usage).get_list(tenant_id, _PERIOD, auth_db, ApplicationListQuery(**kwargs))


@pytest.mark.asyncio
async def test_list_rows_and_percentages():
    result = await _list()

    assert result.total == 4
    assert result.totalRequests == 100
    assert result.domains == ["education", "Health"]
    portal = result.items[0]
    assert (portal.applicationId, portal.applicationName, portal.domain) == (1, "Portal", "Health")
    assert (portal.tenantId, portal.institutionName) == (10, "Alpha Uni")
    assert portal.totalApiKeys == 2
    assert (portal.activeApiKeys.count, portal.activeApiKeys.percentage) == (1, 50.0)
    assert (portal.requests.count, portal.requests.percentage) == (80, 80.0)
    assert (portal.successful.count, portal.successful.percentage) == (72, 90.0)
    assert (portal.failed.count, portal.failed.percentage) == (8, 10.0)
    assert (portal.fallback.count, portal.fallback.rate) == (4, 5.0)

    idle = next(item for item in result.items if item.applicationId == 3)
    assert idle.requests.count == 0 and idle.requests.percentage == 0.0
    assert idle.totalApiKeys == 0 and idle.activeApiKeys.percentage == 0.0
    assert idle.fallback.rate == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("show, ids", [
    ("all", {1, 2, 3, 4}),
    ("active", {1, 2}),
    ("no_requests", {3, 4}),
    ("without_api_keys", {3, 4}),
    ("with_failures", {1}),
])
async def test_list_show_filter(show, ids):
    result = await _list(show=show)
    assert {item.applicationId for item in result.items} == ids
    assert result.total == len(ids)
    assert result.totalRequests == 100       # always every application in scope


@pytest.mark.asyncio
async def test_list_search_matches_application_or_institution_name():
    assert [i.applicationId for i in (await _list(search="CHAT")).items] == [2]
    assert {i.applicationId for i in (await _list(search="beta")).items} == {3, 4}


@pytest.mark.asyncio
async def test_list_domain_filter_ignores_case():
    result = await _list(domain="health")
    assert {item.applicationId for item in result.items} == {1, 4}


@pytest.mark.asyncio
async def test_list_sorting_and_paging():
    by_name = await _list(sort_by="name", sort_order="asc")
    assert [i.applicationName for i in by_name.items] == ["Analytics", "chatbot", "Kiosk", "Portal"]

    # Ties on requests (apps 3 and 4: none) fall back to name order.
    top = await _list(sort_by="requests", sort_order="desc", limit=3)
    assert [i.applicationId for i in top.items] == [1, 2, 3]
    assert top.total == 4

    page = await _list(sort_by="name", sort_order="asc", limit=2, offset=2)
    assert [i.applicationName for i in page.items] == ["Kiosk", "Portal"]


@pytest.mark.asyncio
async def test_list_scopes_to_one_institution():
    auth_db = _list_auth_db(apps=[(1, 10), (2, 10)], keys=[(100, 1), (200, 2)], details=DETAILS[:2])
    usage = _list_usage(USAGE_GROUPS)
    await _list(usage, tenant_id="10", auth_db=auth_db)

    for call in auth_db.execute.await_args_list:
        assert call.args[1] == {"tenant_id": 10}
    assert usage.aggregate.await_args.kwargs["tenant_id"] == 10


@pytest.mark.asyncio
async def test_list_without_applications_skips_usage_and_detail_queries():
    auth_db = _list_auth_db(apps=[], keys=[], details=[])
    usage = _list_usage(USAGE_GROUPS)
    result = await _list(usage, auth_db=auth_db)

    assert result.items == [] and result.total == 0 and result.totalRequests == 0
    usage.aggregate.assert_not_awaited()
    assert auth_db.execute.await_count == 2


@pytest.mark.asyncio
async def test_list_domain_options_ignore_case():
    """The filter ignores case, so "Health" and "health" are one option,
    spelt as the first application (by id) has it."""
    details = [dict(row) for row in DETAILS]
    details[3]["domain"] = "health"
    result = await _list(auth_db=_list_auth_db(details=details))

    assert result.domains == ["education", "Health"]
    assert {item.domain for item in result.items if item.applicationId in (1, 4)} == {"Health", "health"}
