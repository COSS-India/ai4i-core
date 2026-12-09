"""Unit tests for ApplicationActivityService: the summary KPIs (the
Applications tab's institutions and active applications), the Applications
table's request figures, how ApplicationUsageService puts them next to budget
and spend (with the table's search, Show filter and sorting), the
Applications with Requests chart, and the application drill-down's Request
Performance and per-key figures. The usage repository and auth_db are
mocked."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.repositories.pay_per_use.metering_usage import UsageAgg
from app.services.pay_per_use.application_activity_service import ApplicationActivityService
from app.services.pay_per_use.application_usage_service import (
    ApplicationListQuery,
    ApplicationUsageService,
)
from app.services.pay_per_use.budget_status import BudgetStatus
from app.utils.usage_period import IST, resolve_period

_NOW = datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)
_PERIOD = resolve_period("last_7_days", None, None, now=_NOW, include_today=True)
_OLD = datetime(2026, 1, 1, tzinfo=timezone.utc)     # created long before any period here

APPS = [(1, 10), (2, 10), (3, 20), (4, 20)]
KEYS = [(100, 1), (101, 1), (200, 2)]          # apps 3 and 4 have no current key


def _rows(*rows):
    return SimpleNamespace(all=lambda: [SimpleNamespace(**r) for r in rows])


def _apps_result(apps=APPS):
    """auth_db result for _inventory: apps (id, tenant[, created_at])."""
    return _rows(*({"id": a[0], "tenant_id": a[1], "created_at": a[2] if len(a) > 2 else _OLD} for a in apps))


def _keys_result(keys=KEYS):
    """auth_db result for _inventory: current keys (id, app)."""
    return _rows(*({"id": k, "application_id": a} for k, a in keys))


def _inventory_results(apps=APPS, keys=KEYS):
    return [_apps_result(apps), _keys_result(keys)]


def _auth_db(*results) -> MagicMock:
    auth_db = MagicMock()
    auth_db.execute = AsyncMock(side_effect=list(results))
    return auth_db


def _usage(by_app: dict) -> MagicMock:
    """by_app: {application id: requests in the period}."""
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={(app,): UsageAgg(requests=n) for app, n in by_app.items()})
    return usage


async def _summary(usage, tenant_id=None, apps=APPS):
    auth_db = _auth_db(*_inventory_results(apps))
    return await ApplicationActivityService(usage).summary(tenant_id, _PERIOD, auth_db), auth_db


@pytest.mark.asyncio
async def test_summary_active_applications():
    usage = _usage({1: 7, 2: 1, 3: 0})
    result, _ = await _summary(usage)
    assert result.active_applications.model_dump() == {"count": 2, "outOf": 4, "percentage": 50.0}
    call = usage.aggregate.await_args
    assert call.args == (_PERIOD.start, _PERIOD.end, ("application_id",))
    assert call.kwargs["tenant_id"] is None


@pytest.mark.asyncio
async def test_summary_ignores_deleted_apps():
    result, _ = await _summary(_usage({1: 1, 9: 4}))
    assert result.active_applications.count == 1         # app 9 no longer exists


@pytest.mark.asyncio
async def test_summary_institution_without_applications_is_zero_and_skips_usage():
    usage = _usage({})
    result, _ = await _summary(usage, tenant_id="30", apps=[])
    assert result.active_applications.model_dump() == {"count": 0, "outOf": 0, "percentage": 0.0}
    usage.aggregate.assert_not_awaited()


@pytest.mark.asyncio
async def test_summary_active_pct_leaves_out_applications_created_after_the_period():
    period = resolve_period("yesterday", None, None, now=_NOW)
    apps = [(1, 10), (2, 10, _NOW)]                       # app 2 created today
    auth_db = _auth_db(*_inventory_results(apps, []))
    result = await ApplicationActivityService(_usage({1: 1})).summary(None, period, auth_db)
    assert (result.active_applications.count, result.active_applications.outOf) == (1, 1)


@pytest.mark.asyncio
async def test_summary_counts_an_application_without_created_at_as_existing():
    apps = [(1, 10), (2, 10, None)]                       # legacy row: created_at NULL
    auth_db = _auth_db(*_inventory_results(apps, []))
    result = await ApplicationActivityService(_usage({1: 1})).summary(None, _PERIOD, auth_db)
    assert (result.active_applications.count, result.active_applications.outOf) == (1, 2)


@pytest.mark.asyncio
async def test_summary_for_one_institution_counts_that_tenant():
    usage = _usage({})
    _, auth_db = await _summary(usage, tenant_id="10")
    apps_call, keys_call = auth_db.execute.await_args_list
    assert "WHERE a.tenant_id = :tenant_id AND k.is_active" in str(keys_call.args[0])
    assert "WHERE a.tenant_id = :tenant_id" in str(apps_call.args[0])
    assert apps_call.args[1] == {"tenant_id": 10}
    assert usage.aggregate.await_args.kwargs["tenant_id"] == 10


@pytest.mark.asyncio
async def test_summary_with_no_auth_db_is_zero():
    result = await ApplicationActivityService(_usage({})).summary("10", _PERIOD, None)
    assert result.active_applications.count == 0


# ── All institutions (/usage-tenants) ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_institution_figures_per_institution_and_over_all():
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={
        (10, 1): _agg(8, failed=2, fallback=1),
        (10, 9): _agg(2),                          # deleted app 9: counts in tenant 10's requests
        (20, 3): _agg(10, failed=5),
        (30, None): _agg(5),                       # an institution with no current application
    })
    auth_db = _auth_db(
        *_inventory_results(),
        SimpleNamespace(scalar_one=lambda: 3),                     # institutions
        _rows(                                                     # every application's name
            {"id": 1, "name": "Alpha", "tenant_id": 10, "organisation": "Org Ten"},
            {"id": 2, "name": "beta", "tenant_id": 10, "organisation": "Org Ten"},
            {"id": 3, "name": "Gamma", "tenant_id": 20, "organisation": None},
            {"id": 4, "name": "Delta", "tenant_id": 20, "organisation": None},
        ),
    )
    figures = await ApplicationActivityService(usage).institution_figures(_PERIOD, auth_db, type_ids=[4])

    ten = figures.by_tenant[10]
    assert ten.totalApplications == 2
    assert ten.activeApplications.model_dump() == {"count": 1, "outOf": 2, "percentage": 50.0}
    assert ten.requests.model_dump() == {"count": 10, "percentage": 40.0}     # of all 25
    assert (ten.successful.percentage, ten.failed.percentage, ten.fallback.rate) == (80.0, 20.0, 10.0)
    assert figures.by_tenant[20].failed.model_dump() == {"count": 5, "percentage": 50.0}
    assert figures.by_tenant[30].totalApplications == 0
    assert figures.by_tenant[30].requests.count == 5

    overall = figures.overall
    assert overall.totalApplications == 4
    assert overall.activeApplications.model_dump() == {"count": 2, "outOf": 4, "percentage": 50.0}
    assert overall.requests.model_dump() == {"count": 25, "percentage": 100.0}
    assert (overall.failed.count, overall.fallback.count) == (7, 1)
    assert (overall.institutionCount, overall.institutionsWithApplications) == (3, 2)
    call = usage.aggregate.await_args
    assert call.args[2] == ("tenant_id", "application_id")
    assert call.kwargs == {"type_ids": [4]}

    # current applications with requests, most first; deleted app 9 isn't listed
    top = [(t.applicationId, t.name, t.tenantId, t.tenantName, t.requests.count, t.requests.percentage)
           for t in figures.top_applications]
    assert top == [(3, "Gamma", "20", "20", 10, 40.0), (1, "Alpha", "10", "Org Ten", 8, 32.0)]
    names_call = auth_db.execute.await_args_list[-1]
    assert "LEFT JOIN tenants" in str(names_call.args[0])

    # the applications table: every current application, with or without requests
    rows = {r.applicationId: r for r in figures.applications}
    assert sorted(rows) == [1, 2, 3, 4]                         # deleted app 9 isn't listed
    assert (rows[1].tenantId, rows[1].tenantName) == ("10", "Org Ten")
    assert rows[1].requests.model_dump() == {"count": 8, "percentage": 32.0}
    assert (rows[1].successful.percentage, rows[1].fallback.rate) == (75.0, 12.5)
    assert rows[2].requests.count == 0
    assert figures.all_requests == 25


@pytest.mark.asyncio
async def test_institution_figures_without_auth_db_still_count_requests():
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={(10, 1): _agg(4)})
    figures = await ApplicationActivityService(usage).institution_figures(_PERIOD, None)
    assert figures.by_tenant[10].requests.count == 4
    assert figures.by_tenant[10].totalApplications == 0
    assert (figures.overall.institutionCount, figures.overall.totalApplications) == (0, 0)
    assert figures.top_applications == []


@pytest.mark.asyncio
async def test_top_applications_are_at_most_ten_with_ties_by_name():
    apps = [(a, 10) for a in range(1, 13)]
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={(10, a): _agg(5 if a in (11, 12) else a) for a in range(1, 13)})
    names = _rows(*({"id": a, "name": f"App {a:02d}", "tenant_id": 10, "organisation": "Org"} for a in range(1, 13)))
    auth_db = _auth_db(*_inventory_results(apps, []), SimpleNamespace(scalar_one=lambda: 1), names)
    figures = await ApplicationActivityService(usage).institution_figures(_PERIOD, auth_db)
    ids = [t.applicationId for t in figures.top_applications]
    assert ids == [10, 9, 8, 7, 6, 5, 11, 12, 4, 3]     # 5, 11 and 12 tie at 5 requests: by name


def _all_row(app_id, name, tenant, requests=0, failed=0, fallback=0):
    from app.schemas.pay_per_use.application_usage import AllInstitutionsApplicationRow
    from app.schemas.pay_per_use.application_usage import CountPercent as CP
    from app.schemas.pay_per_use.application_usage import FallbackCount as FC
    ok = requests - failed
    pct = lambda part: part / requests * 100 if requests else 0.0     # noqa: E731
    return AllInstitutionsApplicationRow(
        applicationId=app_id, name=name, tenantId=str(tenant), tenantName=f"Org {tenant}",
        requests=CP(count=requests, percentage=0.0), successful=CP(count=ok, percentage=pct(ok)),
        failed=CP(count=failed, percentage=pct(failed)), fallback=FC(count=fallback, rate=pct(fallback)),
    )


_ALL_ROWS = [
    _all_row(1, "Alpha", "Ten", 8, failed=1, fallback=2),
    _all_row(2, "beta", "Ten", 2, failed=2),
    _all_row(3, "Gamma", "Twenty"),
    _all_row(4, "Delta", "Twenty", 5),
]


@pytest.mark.parametrize(("search", "show", "sort_by", "sort_order", "ids"), [
    (None, "all", "requests", "desc", [1, 4, 2, 3]),
    ("twenty", "all", "requests", "desc", [4, 3]),           # institution name
    ("ALP", "all", "requests", "desc", [1]),                 # application name, ignoring case
    (None, "with_requests", "name", "asc", [1, 2, 4]),
    (None, "without_requests", "requests", "desc", [3]),
    (None, "only_failed", "requests", "desc", [2]),
    (None, "all", "institution", "asc", [1, 2, 4, 3]),       # Org Ten before Org Twenty, then by name
    (None, "all", "successRate", "desc", [4, 1, 2, 3]),      # no requests: no rate, last
])
def test_all_institutions_table_search_show_sort(search, show, sort_by, sort_order, ids):
    from app.services.pay_per_use.application_activity_service import search_show_sort
    rows = search_show_sort(_ALL_ROWS, search, show, sort_by, sort_order)
    assert [r.applicationId for r in rows] == ids


@pytest.mark.asyncio
async def test_all_institutions_rows_flag_applications_created_after_the_period():
    period = resolve_period("yesterday", None, None, now=_NOW)
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={})
    auth_db = _auth_db(
        *_inventory_results([(1, 10), (2, 10, _NOW)], []),       # app 2 created today
        SimpleNamespace(scalar_one=lambda: 1),
        _rows({"id": 1, "name": "A", "tenant_id": 10, "organisation": "Org"},
              {"id": 2, "name": "B", "tenant_id": 10, "organisation": "Org"}),
    )
    figures = await ApplicationActivityService(usage).institution_figures(period, auth_db)
    flags = {r.applicationId: r.createdAfterPeriod for r in figures.applications}
    assert flags == {1: False, 2: True}


# ── Table rows ────────────────────────────────────────────────────────────────


def _agg(requests=0, failed=0, fallback=0) -> UsageAgg:
    return UsageAgg(requests=requests, failed=failed, fallback=fallback)


def _rows_usage(by_app: dict) -> MagicMock:
    """by_app: {application id: UsageAgg in the period}. Grouped by nothing,
    the institution's total: every application's, deleted ones' included."""
    usage = MagicMock()

    async def aggregate(start, end, group_by, tenant_id=None, **_):
        if group_by == ():
            return {(): UsageAgg(requests=sum(agg.requests for agg in by_app.values()))}
        return {(app,): agg for app, agg in by_app.items()}

    usage.aggregate = AsyncMock(side_effect=aggregate)
    return usage


@pytest.mark.asyncio
async def test_application_rows_add_up_percentages():
    usage = _rows_usage({1: _agg(8, failed=2, fallback=2), 2: _agg(2, failed=2), 9: _agg(50)})
    rows = await ApplicationActivityService(usage).application_rows(None, _PERIOD, _auth_db(*_inventory_results()))

    assert 9 not in rows.by_app                           # deleted app 9 isn't listed
    assert rows.total_requests == 60                      # but its requests count in the total
    app1 = rows.by_app[1]
    assert (app1.requests.count, app1.requests.percentage) == (8, pytest.approx(13.333, rel=1e-3))
    assert (app1.successful.count, app1.successful.percentage) == (6, 75.0)
    assert (app1.fallback.count, app1.fallback.rate) == (2, 25.0)
    assert (rows.by_app[2].successful.count, rows.by_app[2].failed.percentage) == (0, 100.0)
    assert rows.by_app[3].requests.count == 0
    assert not rows.by_app[3].createdAfterPeriod
    group_bys = [c.args[2] for c in usage.aggregate.await_args_list]
    assert group_bys == [("application_id",), ()]


@pytest.mark.asyncio
async def test_application_rows_flag_applications_created_after_the_period():
    period = resolve_period("yesterday", None, None, now=_NOW)
    apps = [(1, 10), (2, 10, _NOW)]                       # app 2 created today
    rows = await ApplicationActivityService(_rows_usage({})).application_rows(
        None, period, _auth_db(*_inventory_results(apps, [])),
    )
    assert (rows.by_app[1].createdAfterPeriod, rows.by_app[2].createdAfterPeriod) == (False, True)


# ── Applications with Requests chart ──────────────────────────────────────────


def _span_usage(by_span: dict) -> MagicMock:
    """by_span: {span start: {(day, application, key): requests}}."""
    usage = MagicMock()

    async def aggregate(start, end, group_by, tenant_id=None, type_ids=None, application_id=None):
        return {k: UsageAgg(requests=v) for k, v in by_span.get(start, {}).items()}

    usage.aggregate = AsyncMock(side_effect=aggregate)
    return usage


@pytest.mark.asyncio
async def test_chart_today_is_hourly_with_applications_and_keys_per_bar():
    period = resolve_period("today", None, None, now=_NOW)     # 00:00–14:20 IST
    usage = MagicMock()
    usage.activity_buckets = AsyncMock(return_value={
        0: {(1, 100), (1, 101), (9, 900)},     # app 9 deleted
        14: {(2, 999)},                        # key 999 revoked
    })
    graph = await ApplicationActivityService(usage).activity_chart(None, period, _auth_db(*_inventory_results()))

    apps, keys = graph.series
    assert graph.step == "1h"
    assert (apps.key, keys.key) == ("applications", "api_keys")
    assert len(apps.points) == 15
    assert apps.points[0].ts == int(period.start.timestamp())
    assert apps.points[1].ts - apps.points[0].ts == 3600
    assert [p.value for p in apps.points][:2] == [1.0, 0.0]
    assert apps.points[14].value == 1.0
    assert keys.points[0].value == 2.0
    assert keys.points[14].value == 0.0


@pytest.mark.asyncio
async def test_chart_weekly_counts_an_application_once_a_week():
    period = resolve_period("custom", "2026-08-01", "2026-09-29", now=_NOW)
    day = lambda n: (period.start + timedelta(days=n)).astimezone(IST).date()   # noqa: E731
    usage = _span_usage({period.start: {(day(0), 1, 100): 1, (day(1), 1, 100): 3, (day(8), 2, 200): 1}})
    graph = await ApplicationActivityService(usage).activity_chart(None, period, _auth_db(*_inventory_results()))
    apps = graph.series[0]
    assert graph.step == "1w"
    assert [p.value for p in apps.points[:2]] == [1.0, 1.0]


@pytest.mark.asyncio
async def test_chart_thirty_days_is_daily_as_request_volume():
    period = resolve_period("custom", "2026-08-01", "2026-08-30", now=_NOW)
    day = lambda n: (period.start + timedelta(days=n)).astimezone(IST).date()   # noqa: E731
    usage = _span_usage({period.start: {
        (day(0), 1, 100): 1, (day(0), 2, 200): 1,      # 1 Aug
        (day(7), 1, 100): 2,                           # 8 Aug
        (day(29), 2, 200): 1,                          # 30 Aug
    }})
    graph = await ApplicationActivityService(usage).activity_chart(None, period, _auth_db(*_inventory_results()))
    apps = graph.series[0]
    assert graph.step == "1d"
    assert len(apps.points) == 30
    assert [apps.points[i].value for i in (0, 1, 7, 29)] == [2.0, 0.0, 1.0, 1.0]
    assert apps.points[1].ts - apps.points[0].ts == 86_400
    assert apps.points[0].ts == int(period.start.timestamp())


@pytest.mark.asyncio
async def test_chart_thirty_two_days_is_weekly_with_a_partial_last_bar():
    period = resolve_period("custom", "2026-08-01", "2026-09-01", now=_NOW)
    graph = await ApplicationActivityService(_span_usage({})).activity_chart(
        None, period, _auth_db(*_inventory_results()),
    )
    assert graph.step == "1w"
    assert len(graph.series[0].points) == 5          # 4 full weeks and 4 days


@pytest.mark.asyncio
async def test_chart_seven_days_is_daily():
    period = resolve_period("custom", "2026-08-01", "2026-08-07", now=_NOW)
    service = ApplicationActivityService(_span_usage({}))
    graph = await service.activity_chart(None, period, _auth_db(*_inventory_results()))
    assert graph.step == "1d"
    assert len(graph.series[0].points) == 7


@pytest.mark.asyncio
async def test_chart_passes_the_task_type_and_application_filters_on():
    daily = resolve_period("custom", "2026-08-01", "2026-08-07", now=_NOW)
    usage = _span_usage({})
    usage.activity_buckets = AsyncMock(return_value={})
    service = ApplicationActivityService(usage)
    await service.activity_chart(None, daily, _auth_db(*_inventory_results()), type_ids=[3], application_id=1)
    hourly = resolve_period("today", None, None, now=_NOW)
    await service.activity_chart(None, hourly, _auth_db(*_inventory_results()), type_ids=[3], application_id=1)

    for call in (usage.aggregate.await_args, usage.activity_buckets.await_args):
        assert (call.kwargs["type_ids"], call.kwargs["application_id"]) == ([3], 1)


# ── Merged into ApplicationUsageService ───────────────────────────────────────


def _mapping_rows(*rows):
    return SimpleNamespace(all=lambda: [SimpleNamespace(_mapping=r) for r in rows])


def _budget_repo() -> MagicMock:
    repo = MagicMock()
    repo.get_spend_by_api_key_ids = AsyncMock(return_value={})
    repo.get_period_spend_by_api_key_ids = AsyncMock(return_value={})
    repo.get_usage_data_from = AsyncMock(return_value=datetime(2020, 1, 1, tzinfo=timezone.utc))
    repo.get_nearing_exhaustion_pct = AsyncMock(return_value=80)
    return repo


_APP_DETAILS = [
    {"id": a, "name": f"App {a}", "domain": None, "allocated_percentage": None, "allocated_budget": Decimal("100"),
     "status": "ACTIVE"}
    for a, _ in APPS
]


@pytest.mark.asyncio
async def test_summary_carries_active_applications_next_to_budget():
    auth_db = _auth_db(
        SimpleNamespace(first=lambda: (Decimal("1000"),)),      # the institution's budget
        _mapping_rows(*_APP_DETAILS),                           # applications
        _mapping_rows(),                                        # their API keys (budget)
        *_inventory_results(),                                  # request KPIs: applications, keys
    )
    svc = ApplicationUsageService(_budget_repo(), ApplicationActivityService(_usage({1: 5, 3: 2})))
    result = await svc.get_summary("10", _PERIOD, auth_db)

    assert result.totalApplications == 4
    assert (result.allocatedBudget.amount, result.allocatedBudget.percentage) == (400.0, 40.0)
    assert result.activeApplications.model_dump() == {"count": 2, "outOf": 4, "percentage": 50.0}
    sqls = [str(c.args[0]) for c in auth_db.execute.await_args_list]
    assert "FROM tenants WHERE id = :tenant_id" in sqls[0]
    assert "FROM applications WHERE tenant_id = :tenant_id" in sqls[1]


@pytest.mark.asyncio
async def test_summary_without_activity_service_keeps_defaults():
    auth_db = _auth_db(SimpleNamespace(first=lambda: (Decimal("1000"),)), _mapping_rows(), _mapping_rows())
    result = await ApplicationUsageService(_budget_repo()).get_summary("10", _PERIOD, auth_db)
    assert result.activeApplications.count == 0


# ── Applications table, merged into ApplicationUsageService ───────────────────


_LIST_APPS = [
    {"id": 1, "name": "Alpha", "domain": "Health", "allocated_percentage": None, "allocated_budget": Decimal("100"),
     "status": "ACTIVE"},
    {"id": 2, "name": "beta", "domain": "health", "allocated_percentage": None, "allocated_budget": Decimal("50"),
     "status": "ACTIVE"},
    {"id": 3, "name": "Gamma", "domain": "Edu", "allocated_percentage": None, "allocated_budget": None,
     "status": "ACTIVE"},
    {"id": 4, "name": "Delta", "domain": None, "allocated_percentage": None, "allocated_budget": None,
     "status": "ACTIVE"},
]


async def _list(query: ApplicationListQuery, tenant_id="10"):
    auth_db = _auth_db(
        SimpleNamespace(first=lambda: (Decimal("1000"),)),      # the institution's budget
        _mapping_rows(*_LIST_APPS),                             # applications
        _mapping_rows(),                                        # their API keys (budget)
        *_inventory_results(),                                  # request figures
    )
    usage = _rows_usage({1: _agg(8, failed=1, fallback=2), 2: _agg(2, failed=2)})
    svc = ApplicationUsageService(_budget_repo(), ApplicationActivityService(usage))
    return await svc.get_application_list(tenant_id, _PERIOD, auth_db, query), auth_db


@pytest.mark.asyncio
async def test_list_items_carry_requests_next_to_spend():
    result, auth_db = await _list(ApplicationListQuery(sort_by="requests"))
    assert [i.applicationId for i in result.data] == [1, 2, 4, 3]     # ties in name order
    alpha = result.data[0]
    assert alpha.name == "Alpha"
    assert (alpha.requests.count, alpha.successful.count, alpha.fallback.count) == (8, 7, 2)
    assert alpha.allocatedBudget.amount == 100.0
    assert (result.total, result.totalRequests) == (4, 10)
    assert "FROM tenants WHERE id = :tenant_id" in str(auth_db.execute.await_args_list[0].args[0])


# Default order: spend in the period (all 0 here), then application id, descending.
@pytest.mark.parametrize(("query", "ids"), [
    (ApplicationListQuery(show="with_requests"), [2, 1]),
    (ApplicationListQuery(show="without_requests"), [4, 3]),
    (ApplicationListQuery(show="only_failed"), [2]),
    (ApplicationListQuery(search="twenty"), []),                     # not the institution's name
    (ApplicationListQuery(search="ALP"), [1]),                       # application name, ignoring case
    (ApplicationListQuery(sort_by="successRate", sort_order="asc"), [2, 1, 4, 3]),
    (ApplicationListQuery(sort_by="name", sort_order="asc", limit=2, offset=1), [2, 4]),
])
@pytest.mark.asyncio
async def test_list_filters_sorts_and_pages(query, ids):
    result, _ = await _list(query)
    assert [i.applicationId for i in result.data] == ids


@pytest.mark.asyncio
async def test_list_default_sort_is_still_spend_in_the_period():
    result, _ = await _list(ApplicationListQuery())
    assert [i.applicationId for i in result.data] == [4, 3, 2, 1]    # all 0 spend: id desc, as before


# ── Application drill-down ────────────────────────────────────────────────────


def _drill_usage(by_group: dict) -> MagicMock:
    """by_group: {(group_by, application_id): {group key: UsageAgg}}."""
    usage = MagicMock()

    async def aggregate(start, end, group_by, tenant_id=None, application_id=None):
        return by_group.get((group_by, application_id), {})

    usage.aggregate = AsyncMock(side_effect=aggregate)
    return usage


@pytest.mark.asyncio
async def test_application_performance_kpis_and_keys():
    usage = _drill_usage({
        (("api_key_id",), 1): {(100,): _agg(8, failed=2, fallback=1), (101,): _agg(2), (999,): _agg(3)},
        ((), None): {(): _agg(40)},
    })
    performance, keys = await ApplicationActivityService(usage).application_performance(
        "10", 1, {100, 101}, _PERIOD,
    )

    assert performance.institutionRequests == 40
    assert performance.totalRequests.model_dump() == {"count": 13, "percentage": 32.5}
    assert performance.successful.model_dump() == {"count": 11, "percentage": 11 / 13 * 100}
    assert performance.failed.model_dump() == {"count": 2, "percentage": 2 / 13 * 100}
    # key 999 isn't current: its requests count, but it isn't an active key
    assert performance.activeApiKeys.model_dump() == {"count": 2, "outOf": 2, "percentage": 100.0}
    assert performance.fallback.model_dump() == {"count": 1, "rate": 1 / 13 * 100}
    assert (keys[100].requests.count, keys[100].successful.percentage, keys[100].failed.count) == (8, 75.0, 2)
    for call in usage.aggregate.await_args_list:
        assert call.kwargs["tenant_id"] == 10


@pytest.mark.asyncio
async def test_detail_adds_request_performance_and_key_budget_status():
    future = datetime(2030, 1, 1, tzinfo=timezone.utc)
    auth_db = _auth_db(
        SimpleNamespace(first=lambda: (Decimal("1000"),)),
        _mapping_rows(_APP_DETAILS[0]),
        _mapping_rows(
            {"id": 100, "application_id": 1, "key_name": "prod", "api_key": "xxxxa1b2", "allocated_percentage": None,
             "allocated_budget": Decimal("100"), "is_active": True, "expires_at": future},
            {"id": 101, "application_id": 1, "key_name": "old", "api_key": "yyyyc3d4", "allocated_percentage": None,
             "allocated_budget": None, "is_active": False, "expires_at": None},
        ),
    )
    repo = _budget_repo()
    repo.get_spend_by_api_key_ids = AsyncMock(return_value={100: Decimal("85")})
    usage = _drill_usage({
        (("api_key_id",), 1): {(100,): _agg(8, failed=2), (101,): _agg(2)},
        ((), None): {(): _agg(20)},
    })
    result = await ApplicationUsageService(repo, ApplicationActivityService(usage)).get_application_detail(
        1, "10", _PERIOD, auth_db,
    )

    assert result.requestPerformance.totalRequests.percentage == 50.0
    assert result.requestPerformance.activeApiKeys.outOf == 1          # the revoked key isn't current
    prod, old = result.apiKeys
    assert (prod.isCurrent, prod.budgetStatus) == (True, BudgetStatus.NEARING_EXHAUSTION)
    assert (prod.requests.count, prod.requests.percentage, prod.failed.count) == (8, 80.0, 2)
    assert (old.isCurrent, old.budgetStatus) == (False, BudgetStatus.NO_BUDGET)
