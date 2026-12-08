"""Unit tests for ApplicationUsageService — percentage math and edge cases.

Mirrors test_usage_service.py's style: the repository/auth_db boundary is
mocked, no real DB or FastAPI TestClient involved.
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from datetime import date, datetime, timedelta, timezone

from app.core.exceptions import EntityNotFoundError
from app.services.pay_per_use import application_usage_service as service_module
from app.services.pay_per_use.application_usage_service import ApplicationUsageService
from app.utils.usage_period import resolve_period

_CORE_DB = MagicMock()


@pytest.fixture(autouse=True)
def _nearing_pct(monkeypatch):
    """The budget-status threshold read (a configs row) at its default."""
    monkeypatch.setattr(service_module, "get_nearing_exhaustion_pct", AsyncMock(return_value=80))


_PERIOD = resolve_period("last_7_days", None, None, now=datetime(2026, 10, 9, 8, 50, tzinfo=timezone.utc))


class _Row:
    """Fake SQLAlchemy Row exposing ._mapping, like the real thing does."""

    def __init__(self, **kwargs):
        self._mapping = kwargs


def _make_auth_db(execute_results: list) -> MagicMock:
    auth_db = MagicMock()
    auth_db.execute = AsyncMock(side_effect=execute_results)
    return auth_db


def _budget_result(amount):
    return SimpleNamespace(first=lambda: (amount,) if amount is not None else None)


def _rows_result(rows: list):
    return SimpleNamespace(all=lambda: rows)


def _make_repo(spend_by_key: dict, period_spend_by_key: dict | None = None) -> MagicMock:
    """spend_by_key: all-time (budget_usage); period_spend_by_key: the
    selected period (usage_events / daily_usage)."""
    repo = MagicMock()
    repo.get_spend_by_api_key_ids = AsyncMock(return_value=spend_by_key)
    repo.get_period_spend_by_api_key_ids = AsyncMock(return_value=period_spend_by_key or {})
    # Before every period the tests use: the usage data covers them whole.
    repo.get_usage_data_from = AsyncMock(return_value=datetime(2020, 1, 1, tzinfo=timezone.utc))
    repo.get_spend_by_bucket = AsyncMock(return_value=({}, {}))
    return repo


class TestTenantIdIntegerCasting:
    """Regression test for a real bug caught by live-DB testing (mocks don't
    enforce parameter types, so this was invisible to every other test here).

    tenants.id / applications.tenant_id are Postgres Integer columns.
    tenant_id arrives as a str everywhere in this service (X-Tenant-Id header,
    FastAPI Query str param). asyncpg — unlike psycopg2 — refuses to bind a
    Python str against an Integer column, raising:
      asyncpg.exceptions.DataError: invalid input for query argument $1: '2'
      ('str' object cannot be interpreted as an integer)
    This fake execute() reproduces that exact refusal so the regression is
    caught without needing a live database.
    """

    @staticmethod
    def _capturing_execute(captured: dict) -> AsyncMock:
        """Records the actual bound params instead of just returning canned
        rows — asserting on THIS is what actually distinguishes fixed from
        buggy: the service's own `except Exception` swallows a real asyncpg
        DataError and returns a graceful zero either way, so asserting only
        on the method's return value passes even with the bug still present.
        """
        async def _execute(stmt, params=None):
            captured.update(params or {})
            return SimpleNamespace(all=lambda: [], first=lambda: None)

        return AsyncMock(side_effect=_execute)

    @pytest.mark.asyncio
    async def test_load_tenant_budget_binds_int_not_str(self):
        captured: dict = {}
        auth_db = MagicMock()
        auth_db.execute = self._capturing_execute(captured)

        # The exact failing scenario: tenant_id="2" arrives as a str (from
        # X-Tenant-Id/Query) and must be cast before binding — asyncpg
        # rejects a str for an Integer column outright.
        await ApplicationUsageService._load_tenant_budget("2", auth_db)

        assert captured["tenant_id"] == 2
        assert isinstance(captured["tenant_id"], int)

    @pytest.mark.asyncio
    async def test_load_tenant_applications_binds_int_not_str(self):
        captured: dict = {}
        auth_db = MagicMock()
        auth_db.execute = self._capturing_execute(captured)

        await ApplicationUsageService._load_tenant_applications("2", auth_db)

        assert captured["tenant_id"] == 2
        assert isinstance(captured["tenant_id"], int)

    @pytest.mark.asyncio
    async def test_non_digit_tenant_id_short_circuits_without_querying(self):
        """A malformed tenant_id (not a digit string) must never reach the
        database at all — not even as a query that could raise or, worse,
        silently match the wrong row under a permissive driver."""
        auth_db = MagicMock()
        auth_db.execute = AsyncMock()

        budget = await ApplicationUsageService._load_tenant_budget("not-a-number", auth_db)
        apps = await ApplicationUsageService._load_tenant_applications("not-a-number", auth_db)

        assert budget == Decimal("0")
        assert apps == []
        auth_db.execute.assert_not_called()


class TestAuthDbFailurePropagates:
    """Regression test: a real auth_db query failure (mid-request, not
    "auth_db is None") must surface as an actual error, not degrade into a
    misleading 200-with-zeros or a false 404. Unlike _resolve_tenant_names
    (safe to swallow — degrades a display name to an ID), these three loads
    feed money figures / existence checks, so a real failure here must not
    be indistinguishable from "institution has no applications" or
    "application doesn't exist".
    """

    @pytest.mark.asyncio
    async def test_get_summary_does_not_swallow_a_query_failure_as_zero(self):
        auth_db = MagicMock()
        # Tenant budget query succeeds; the very next query (applications)
        # fails mid-request — e.g. connection drop, or a cascading abort from
        # an unrelated statement on the same session.
        auth_db.execute = AsyncMock(
            side_effect=[
                _budget_result(Decimal("1000000.00")),
                RuntimeError("connection to auth_db lost"),
            ]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        # Pre-fix, this returned a normal ApplicationUsageSummaryResponse with
        # totalApplications=0 and every budget zeroed — indistinguishable from
        # a real empty institution. It must now raise instead.
        with pytest.raises(RuntimeError, match="connection to auth_db lost"):
            await svc.get_summary("1", _PERIOD, auth_db)

    @pytest.mark.asyncio
    async def test_get_application_list_does_not_swallow_a_query_failure_as_empty(self):
        auth_db = MagicMock()
        auth_db.execute = AsyncMock(
            side_effect=[
                _budget_result(Decimal("1000000.00")),
                RuntimeError("connection to auth_db lost"),
            ]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        with pytest.raises(RuntimeError, match="connection to auth_db lost"):
            await svc.get_application_list("1", _PERIOD, auth_db)

    @pytest.mark.asyncio
    async def test_get_application_detail_does_not_report_404_for_a_query_failure(self):
        auth_db = MagicMock()
        # Applications query itself fails — pre-fix, this was swallowed to [],
        # the requested application_id was "not found" in that empty list, and
        # the caller raised EntityNotFoundError: an application that genuinely
        # exists would incorrectly 404 during a transient auth_db hiccup.
        auth_db.execute = AsyncMock(side_effect=[RuntimeError("connection to auth_db lost")])
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        with pytest.raises(RuntimeError, match="connection to auth_db lost"):
            await svc.get_application_detail(1, "1", _PERIOD, auth_db)
        # Specifically must NOT be reported as "not found" — that would hide
        # a real infrastructure failure behind a client-facing 404.


class TestGetSummary:
    @pytest.mark.asyncio
    async def test_normal_case_computes_institution_level_percentages(self):
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),  # tenant budget
                _rows_result(
                    [
                        _Row(id=1, name="Citizen Services", domain="cs.gov", allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("400000.00"), status="ACTIVE"),
                        _Row(id=2, name="Grievance Redressal", domain=None, allocated_percentage=Decimal("20.00"), allocated_budget=Decimal("200000.00"), status="ACTIVE"),
                    ]
                ),  # applications
                _rows_result(
                    [
                        # allocated_percentage is % of the PARENT APPLICATION's budget
                        # (api_key_service.py:547), so 240000 of App 1's 400000 is
                        # 60.00, not 24.00; 160000 of App 2's 200000 is 80.00, not
                        # 16.00 — get_summary never reads this field (only the amount),
                        # so the mismatch didn't mask a bug here, but it's the same
                        # unrealistic-fixture class flagged for the detail endpoint.
                        _Row(id=10, application_id=1, key_name="Web", api_key="a" * 28 + "a91d", allocated_percentage=Decimal("60.00"), allocated_budget=Decimal("240000.00"), is_active=True),
                        _Row(id=11, application_id=2, key_name="Batch", api_key="b" * 28 + "44f2", allocated_percentage=Decimal("80.00"), allocated_budget=Decimal("160000.00"), is_active=True),
                    ]
                ),  # api keys
            ]
        )
        repo = _make_repo({10: Decimal("70000.00"), 11: Decimal("30000.00")})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.totalApplications == 2
        assert result.allocatedBudget.amount == 600000.0
        assert result.allocatedBudget.percentage == 60.0
        assert result.spendBudget.amount == 100000.0
        assert result.spendBudget.percentage == 10.0
        assert result.remainingBudget.amount == 500000.0
        assert result.remainingBudget.percentage == 50.0

    @pytest.mark.asyncio
    async def test_summary_billing_period_is_always_lifetime(self):
        """Regression: these figures are lifetime-cumulative (budget_usage has
        no billing_month column, and there's no billing_period param on these
        endpoints at all) — billingPeriod must say so explicitly rather than
        being absent/ambiguous, so a dashboard period selector can't mistake
        this for a period-scoped total comparable to the Overview tab's."""
        auth_db = _make_auth_db([_budget_result(Decimal("1000000.00")), _rows_result([])])
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.billingPeriod == "lifetime"

    @pytest.mark.asyncio
    async def test_tenant_with_zero_applications(self):
        auth_db = _make_auth_db(
            [_budget_result(Decimal("1000000.00")), _rows_result([])]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.totalApplications == 0
        assert result.allocatedBudget.amount == 0.0
        assert result.allocatedBudget.percentage == 0.0

    @pytest.mark.asyncio
    async def test_auth_db_none_returns_zeroed_summary_without_error(self):
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_summary("1", _PERIOD, None)

        assert result.totalApplications == 0
        assert result.allocatedBudget.amount == 0.0


class TestGetApplicationList:
    @pytest.mark.asyncio
    async def test_sorts_by_spend_and_computes_own_allocation_percentages(self):
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result(
                    [
                        _Row(id=1, name="App A", domain=None, allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("400000.00"), status="ACTIVE"),
                        _Row(id=2, name="App B", domain=None, allocated_percentage=Decimal("20.00"), allocated_budget=Decimal("200000.00"), status="ACTIVE"),
                    ]
                ),
                _rows_result(
                    [
                        _Row(id=10, application_id=1, key_name="k1", api_key="x1d", allocated_percentage=Decimal("100.00"), allocated_budget=Decimal("400000.00"), is_active=True),
                        _Row(id=11, application_id=2, key_name="k2", api_key="x2d", allocated_percentage=Decimal("100.00"), allocated_budget=Decimal("200000.00"), is_active=True),
                    ]
                ),
            ]
        )
        # App A spends 25% of its own 400000 allocation; App B spends 45% of its own 200000.
        # In the period, App B spent more (900 vs 500).
        repo = _make_repo(
            {10: Decimal("100000.00"), 11: Decimal("90000.00")},
            {10: Decimal("500.00"), 11: Decimal("900.00")},
        )
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_application_list("1", _PERIOD, auth_db, sort_order="desc")

        # Sorting is by spend in the PERIOD, so App B (900) sorts first even though
        # App A's all-time spend is higher.
        assert [item.applicationId for item in result.data] == [2, 1]
        app_b = result.data[0]
        assert app_b.periodSpend.amount == 900.0
        assert app_b.periodSpend.percentage == 0.45  # % of App B's own allocation
        assert app_b.allocatedBudget.percentage == 20.0  # % of institution budget
        assert app_b.spendBudget.percentage == 45.0  # % of App B's own allocation
        assert app_b.remainingBudget.percentage == 55.0

    @pytest.mark.asyncio
    async def test_zero_allocation_application_has_no_division_error(self):
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result(
                    [
                        _Row(id=3, name="Sandbox Analytics", domain=None, allocated_percentage=Decimal("0.00"), allocated_budget=Decimal("0.00"), status="ACTIVE"),
                    ]
                ),
                _rows_result([]),
            ]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_application_list("1", _PERIOD, auth_db)

        item = result.data[0]
        assert item.allocatedBudget.amount == 0.0
        assert item.spendBudget.percentage == 0.0
        assert item.remainingBudget.percentage == 0.0

    @pytest.mark.asyncio
    async def test_pagination_limit_and_offset(self):
        apps = [
            _Row(id=i, name=f"App {i}", domain=None, allocated_percentage=Decimal("10.00"), allocated_budget=Decimal("10000.00"), status="ACTIVE")
            for i in range(1, 4)
        ]
        auth_db = _make_auth_db(
            [_budget_result(Decimal("1000000.00")), _rows_result(apps), _rows_result([])]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo, _CORE_DB)

        result = await svc.get_application_list("1", _PERIOD, auth_db, limit=1, offset=1)

        assert result.total == 3
        assert len(result.data) == 1


def _detail_auth_db(app_budget, keys):
    """applications, then api_key rows for application 1."""
    return _make_auth_db([
        _rows_result([_Row(id=1, name="Citizen Helpdesk", domain="gov", allocated_percentage=None,
                           allocated_budget=app_budget, status="ACTIVE")]),
        _rows_result([
            _Row(id=key_id, application_id=1, key_name=f"key-{key_id}", api_key="0" * 28 + f"{key_id:04d}",
                 allocated_percentage=None, allocated_budget=budget, is_active=active)
            for key_id, budget, active in keys
        ]),
    ])


class TestGetApplicationDetail:
    @pytest.mark.asyncio
    async def test_application_not_found_raises(self):
        auth_db = _make_auth_db([_rows_result([])])
        with pytest.raises(EntityNotFoundError):
            await ApplicationUsageService(_make_repo({}), _CORE_DB).get_application_detail(999, "1", _PERIOD, auth_db)

    @pytest.mark.asyncio
    async def test_budget_key_allocation_and_key_figures(self):
        auth_db = _detail_auth_db(Decimal("50000"), [
            (7, Decimal("20000"), True),
            (8, Decimal("25000"), True),
            (9, Decimal("4000"), False),     # revoked: listed, not assigned
        ])
        repo = _make_repo(
            {7: Decimal("17100"), 8: Decimal("13000"), 9: Decimal("500")},
            {7: Decimal("2310.404")},
        )
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)

        assert result.budget.model_dump() == {
            "allocated": 50000.0, "spent": 30600.0, "remaining": 19400.0,
            "usedPct": 61.2, "remainingPct": 38.8, "status": "WITHIN_LIMIT",
        }
        assert result.keyAllocation.model_dump() == {"assigned": 45000.0, "unassigned": 5000.0}
        key = {k.keyId: k for k in result.apiKeys}
        assert key[7].maskedKey == "0000******0007"   # as auth-service masks keys
        assert key[7].budget.usedPct == 85.5 and key[7].budget.remainingPct == 14.5
        assert key[7].budget.status == "NEARING_EXHAUSTION"
        assert key[7].periodSpend == 2310.4
        assert key[9].isActive is False and key[9].periodSpend == 0.0

    @pytest.mark.asyncio
    async def test_percentages_add_up_to_100(self):
        auth_db = _detail_auth_db(Decimal("3"), [])
        repo = _make_repo({})
        repo.get_spend_by_api_key_ids = AsyncMock(return_value={})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)
        assert result.budget.usedPct + result.budget.remainingPct == 100.0

    @pytest.mark.asyncio
    async def test_status_from_exact_amounts_not_rounded_pct(self):
        # 99.96% used rounds to 100.0 but is not Exhausted.
        auth_db = _detail_auth_db(Decimal("10000"), [(7, Decimal("10000"), True)])
        repo = _make_repo({7: Decimal("9996")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)
        assert result.budget.usedPct == 100.0
        assert result.budget.status == "NEARING_EXHAUSTION"

    @pytest.mark.asyncio
    async def test_no_budget_leaves_figures_null(self):
        auth_db = _detail_auth_db(None, [(7, None, True)])
        repo = _make_repo({7: Decimal("12.5")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)
        assert result.budget.model_dump() == {
            "allocated": None, "spent": 12.5, "remaining": None,
            "usedPct": None, "remainingPct": None, "status": "NO_BUDGET",
        }
        assert result.keyAllocation is None
        assert result.apiKeys[0].budget.status == "NO_BUDGET"

    @pytest.mark.asyncio
    async def test_zeroed_key_with_spend_is_exhausted_without_percentages(self):
        auth_db = _detail_auth_db(Decimal("1000"), [(7, Decimal("0"), True)])
        repo = _make_repo({7: Decimal("5")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)
        assert result.apiKeys[0].budget.status == "EXHAUSTED"
        assert result.apiKeys[0].budget.usedPct is None

    @pytest.mark.asyncio
    async def test_spend_over_budget_goes_negative(self):
        auth_db = _detail_auth_db(Decimal("100"), [(7, Decimal("100"), True)])
        repo = _make_repo({7: Decimal("125")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_detail(1, "1", _PERIOD, auth_db)
        assert (result.budget.remaining, result.budget.usedPct, result.budget.remainingPct) == (-25.0, 125.0, -25.0)
        assert result.budget.status == "EXHAUSTED"


# ── Spend in the selected period ──────────────────────────────────────────────


def _one_app_auth_db(tenant_budget=Decimal("100000.00")):
    return _make_auth_db([
        _budget_result(tenant_budget),
        _rows_result([
            _Row(id=7, name="Citizen Helpdesk", domain="gov", allocated_percentage=Decimal("20.00"),
                 allocated_budget=Decimal("20000.00"), status="ACTIVE"),
        ]),
        _rows_result([
            _Row(id=31, application_id=7, key_name="prod-key", api_key="xxxxa1b2",
                 allocated_percentage=Decimal("75.00"), allocated_budget=Decimal("15000.00"), is_active=True),
            _Row(id=32, application_id=7, key_name="test-key", api_key="yyyyc3d4",
                 allocated_percentage=Decimal("25.00"), allocated_budget=Decimal("5000.00"), is_active=False),
        ]),
    ])


class TestPeriodSpend:
    @pytest.mark.asyncio
    async def test_summary_period_spend_is_a_share_of_the_institution_budget(self):
        repo = _make_repo({31: Decimal("1500"), 32: Decimal("300")}, {31: Decimal("100.50"), 32: Decimal("20")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_summary("1", _PERIOD, _one_app_auth_db())

        assert result.period.key == "last_7_days"
        assert result.periodSpend.amount == 120.5
        assert result.periodSpend.percentage == 0.1205
        # All-time figures are unchanged.
        assert result.spendBudget.amount == 1800.0
        assert result.billingPeriod == "lifetime"
        repo.get_period_spend_by_api_key_ids.assert_awaited_once_with(_PERIOD, [31, 32])

    @pytest.mark.asyncio
    async def test_no_usage_in_the_period_is_zero(self):
        repo = _make_repo({31: Decimal("1500")})
        result = await ApplicationUsageService(repo, _CORE_DB).get_application_list("1", _PERIOD, _one_app_auth_db())
        assert result.data[0].periodSpend.model_dump() == {"amount": 0.0, "percentage": 0.0}
        assert result.period.key == "last_7_days"


# ── Spending Activity ─────────────────────────────────────────────────────────

_NOW = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)   # 12:00 IST


def _period(key, from_=None, to=None):
    return resolve_period(key, from_, to, now=_NOW, include_today=True)


def _activity_auth_db():
    return _make_auth_db([
        _rows_result([_Row(id=1, name="A", domain=None, allocated_percentage=None,
                           allocated_budget=Decimal("1000"), status="ACTIVE")]),
        _rows_result([
            _Row(id=k, application_id=1, key_name=f"k{k}", api_key="x", allocated_percentage=None,
                 allocated_budget=None, is_active=True)
            for k in (31, 32, 33)
        ]),
    ])


async def _activity(period, buckets, days=None, previous=None, application_id=1):
    """buckets: {bucket index: (spend, API keys with spend)}; days: {day index: spend}."""
    repo = _make_repo({}, previous or {})
    repo.get_spend_by_bucket = AsyncMock(return_value=(buckets, days or {}))
    result = await ApplicationUsageService(repo, _CORE_DB).get_spend_activity(
        "1", application_id, period, _activity_auth_db()
    )
    return result, repo


class TestSpendActivity:
    @pytest.mark.asyncio
    async def test_today_is_hourly_up_to_now(self):
        result, repo = await _activity(_period("today"), {3: (Decimal("15"), 2)})
        assert result.granularity == "hour"
        assert len(result.buckets) == 12
        assert result.buckets[-1].end == "2026-12-08T12:00:00+05:30"
        assert (result.buckets[3].spend, result.buckets[3].apiKeysSpending) == (15.0, 2)
        assert result.highestDay.model_dump() == {"date": "2026-12-08", "amount": 15.0}
        assert repo.get_spend_by_bucket.await_args.args[2] == "hour"

    @pytest.mark.asyncio
    async def test_week_buckets_and_highest_day_from_day_sums(self):
        period = _period("custom", "2026-10-01", "2026-11-15")   # 46 days → week
        result, repo = await _activity(
            period, {0: (Decimal("7"), 2), 6: (Decimal("8"), 1)}, days={0: Decimal("3"), 2: Decimal("4"), 45: Decimal("8")},
        )
        assert result.granularity == "week"
        assert len(result.buckets) == 7
        assert (result.buckets[0].spend, result.buckets[0].apiKeysSpending) == (7.0, 2)
        assert result.buckets[-1].start == "2026-11-12T00:00:00+05:30"
        assert result.buckets[-1].end == "2026-11-16T00:00:00+05:30"
        assert result.highestDay.model_dump() == {"date": "2026-11-15", "amount": 8.0}
        assert repo.get_spend_by_bucket.await_args.args[2] == "week"

    @pytest.mark.asyncio
    async def test_highest_day_tie_is_the_earliest(self):
        result, _ = await _activity(_period("last_7_days"), {1: (Decimal("5"), 1), 4: (Decimal("5"), 1)})
        assert result.highestDay.date == "2026-12-03"

    @pytest.mark.asyncio
    async def test_kpis_and_buckets_sum_to_total(self):
        buckets = {i: (Decimal("0.005"), 1) for i in (0, 1, 2)}
        result, repo = await _activity(_period("last_7_days"), buckets, previous={31: Decimal("0.01")})
        assert result.granularity == "day" and len(result.buckets) == 7
        assert round(sum(b.spend for b in result.buckets), 2) == result.total == 0.02
        assert result.previousTotal == 0.01
        assert result.changePct == 50.0
        assert result.averagePerDay == 0.0
        assert result.apiKeysTotal == 3
        previous = repo.get_period_spend_by_api_key_ids.await_args.args[0]
        assert (previous.from_date, previous.to_date) == (date(2026, 11, 25), date(2026, 12, 1))
        assert previous.end == _period("last_7_days").start

    @pytest.mark.asyncio
    async def test_no_spend(self):
        result, _ = await _activity(_period("yesterday"), {})
        assert result.total == 0.0 and result.highestDay is None and result.changePct is None
        assert len(result.buckets) == 24 and all(b.spend == 0 for b in result.buckets)

    @pytest.mark.asyncio
    async def test_today_previous_is_yesterday_up_to_the_same_time(self):
        _, repo = await _activity(_period("today"), {})
        previous = repo.get_period_spend_by_api_key_ids.await_args.args[0]
        assert previous.key == "today"
        assert previous.end == _NOW.replace(minute=30) - timedelta(days=1)

    @pytest.mark.asyncio
    async def test_unknown_application_is_404(self):
        repo = _make_repo({})
        with pytest.raises(EntityNotFoundError):
            await ApplicationUsageService(repo, _CORE_DB).get_spend_activity("1", 99, _period("today"), _activity_auth_db())
