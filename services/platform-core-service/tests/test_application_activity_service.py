"""Unit tests for ApplicationActivityService's summary KPIs (the
Applications tab's institutions and active applications) and for how
ApplicationUsageService puts them next to budget and spend. The usage
repository and auth_db are mocked."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.repositories.pay_per_use.metering_usage import UsageAgg
from app.services.pay_per_use.application_activity_service import ApplicationActivityService
from app.services.pay_per_use.application_usage_service import ApplicationUsageService
from app.utils.usage_period import resolve_period

_NOW = datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc)
_PERIOD = resolve_period("last_7_days", None, None, now=_NOW, include_today=True)
_OLD = datetime(2026, 1, 1, tzinfo=timezone.utc)     # created long before any period here

APPS = [(1, 10), (2, 10), (3, 20), (4, 20)]


def _rows(*rows):
    return SimpleNamespace(all=lambda: [SimpleNamespace(**r) for r in rows])


def _apps_result(apps=APPS):
    """auth_db result for _inventory: apps (id, tenant[, created_at])."""
    return _rows(*({"id": a[0], "tenant_id": a[1], "created_at": a[2] if len(a) > 2 else _OLD} for a in apps))


def _auth_db(*results) -> MagicMock:
    auth_db = MagicMock()
    auth_db.execute = AsyncMock(side_effect=list(results))
    return auth_db


def _usage(by_app: dict) -> MagicMock:
    """by_app: {application id: requests in the period}."""
    usage = MagicMock()
    usage.aggregate = AsyncMock(return_value={(app,): UsageAgg(requests=n) for app, n in by_app.items()})
    return usage


async def _summary(usage, tenant_id=None, apps=APPS, tenants=3):
    auth_db = _auth_db(_apps_result(apps), SimpleNamespace(scalar_one=lambda: tenants))
    return await ApplicationActivityService(usage).summary(tenant_id, _PERIOD, auth_db), auth_db


@pytest.mark.asyncio
async def test_summary_institutions_and_active_applications():
    usage = _usage({1: 7, 2: 1, 3: 0})
    result, _ = await _summary(usage)
    assert result.institution_count == 3
    assert result.active_applications.model_dump() == {"count": 2, "outOf": 4, "percentage": 50.0}
    call = usage.aggregate.await_args
    assert call.args == (_PERIOD.start, _PERIOD.end, ("application_id",)) and call.kwargs["tenant_id"] is None


@pytest.mark.asyncio
async def test_summary_ignores_deleted_apps():
    result, _ = await _summary(_usage({1: 1, 9: 4}))
    assert result.active_applications.count == 1         # app 9 no longer exists


@pytest.mark.asyncio
async def test_summary_institution_without_applications_is_zero_and_skips_usage():
    usage = _usage({})
    result, _ = await _summary(usage, tenant_id="30", apps=[], tenants=1)
    assert result.active_applications.model_dump() == {"count": 0, "outOf": 0, "percentage": 0.0}
    usage.aggregate.assert_not_awaited()


@pytest.mark.asyncio
async def test_summary_active_pct_leaves_out_applications_created_after_the_period():
    period = resolve_period("yesterday", None, None, now=_NOW)
    apps = [(1, 10), (2, 10, _NOW)]                       # app 2 created today
    auth_db = _auth_db(_apps_result(apps), SimpleNamespace(scalar_one=lambda: 1))
    result = await ApplicationActivityService(_usage({1: 1})).summary(None, period, auth_db)
    assert (result.active_applications.count, result.active_applications.outOf) == (1, 1)


@pytest.mark.asyncio
async def test_summary_for_one_institution_counts_that_tenant():
    usage = _usage({})
    _, auth_db = await _summary(usage, tenant_id="10")
    apps_call, tenants_call = auth_db.execute.await_args_list
    assert "WHERE a.tenant_id = :tenant_id" in str(apps_call.args[0]) and apps_call.args[1] == {"tenant_id": 10}
    assert "WHERE id = :tenant_id" in str(tenants_call.args[0]) and tenants_call.args[1] == {"tenant_id": 10}
    assert usage.aggregate.await_args.kwargs["tenant_id"] == 10


@pytest.mark.asyncio
async def test_summary_with_no_auth_db_is_zero():
    result = await ApplicationActivityService(_usage({})).summary("10", _PERIOD, None)
    assert result.institution_count == 0 and result.active_applications.count == 0


# ── Merged into ApplicationUsageService ───────────────────────────────────────


def _mapping_rows(*rows):
    return SimpleNamespace(all=lambda: [SimpleNamespace(_mapping=r) for r in rows])


def _budget_repo() -> MagicMock:
    repo = MagicMock()
    repo.get_spend_by_api_key_ids = AsyncMock(return_value={})
    repo.get_period_spend_by_api_key_ids = AsyncMock(return_value={})
    repo.get_usage_data_from = AsyncMock(return_value=datetime(2020, 1, 1, tzinfo=timezone.utc))
    return repo


_APP_DETAILS = [
    {"id": a, "name": f"App {a}", "domain": None, "allocated_percentage": None, "allocated_budget": Decimal("100"),
     "status": "ACTIVE", "tenant_id": t, "organisation": f"Org {t}"}
    for a, t in APPS
]


@pytest.mark.asyncio
async def test_all_institutions_summary_carries_request_kpis_next_to_budget():
    auth_db = _auth_db(
        SimpleNamespace(first=lambda: (Decimal("1000"),)),      # every institution's budget
        _mapping_rows(*_APP_DETAILS),                           # applications
        _mapping_rows(),                                        # their API keys (budget)
        _apps_result(),                                         # request KPIs: applications
        SimpleNamespace(scalar_one=lambda: 3),                  # institutions
    )
    svc = ApplicationUsageService(_budget_repo(), ApplicationActivityService(_usage({1: 5, 3: 2})))
    result = await svc.get_summary(None, _PERIOD, auth_db)

    assert result.totalApplications == 4
    assert (result.allocatedBudget.amount, result.allocatedBudget.percentage) == (400.0, 40.0)
    assert result.institutionCount == 3
    assert result.activeApplications.model_dump() == {"count": 2, "outOf": 4, "percentage": 50.0}
    sqls = [str(c.args[0]) for c in auth_db.execute.await_args_list]
    assert "SUM(allocated_budget) FROM tenants" in sqls[0]
    assert "LEFT JOIN tenants" in sqls[1] and "WHERE" not in sqls[1]


@pytest.mark.asyncio
async def test_summary_without_activity_service_keeps_defaults():
    auth_db = _auth_db(SimpleNamespace(first=lambda: (Decimal("1000"),)), _mapping_rows(), _mapping_rows())
    result = await ApplicationUsageService(_budget_repo()).get_summary("10", _PERIOD, auth_db)
    assert result.institutionCount == 0 and result.activeApplications.count == 0
