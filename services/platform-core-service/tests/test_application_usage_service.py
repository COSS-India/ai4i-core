"""Unit tests for ApplicationUsageService — percentage math and edge cases.

Mirrors test_usage_service.py's style: the repository/auth_db boundary is
mocked, no real DB or FastAPI TestClient involved.
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from datetime import datetime, timezone

from app.core.exceptions import EntityNotFoundError
from app.services.pay_per_use.application_usage_service import ApplicationListQuery, ApplicationUsageService
from app.utils.usage_period import resolve_period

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
    repo.get_application_spend_buckets = AsyncMock(return_value=[])
    repo.get_api_key_spend_buckets = AsyncMock(return_value=[])
    repo.get_nearing_exhaustion_pct = AsyncMock(return_value=80)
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
        svc = ApplicationUsageService(repo)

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
        svc = ApplicationUsageService(repo)

        with pytest.raises(RuntimeError, match="connection to auth_db lost"):
            await svc.get_application_list("1", _PERIOD, auth_db)

    @pytest.mark.asyncio
    async def test_get_application_detail_does_not_report_404_for_a_query_failure(self):
        auth_db = MagicMock()
        # Applications query itself fails — pre-fix, this was swallowed to [],
        # the requested application_id was "not found" in that empty list, and
        # the caller raised EntityNotFoundError: an application that genuinely
        # exists would incorrectly 404 during a transient auth_db hiccup.
        auth_db.execute = AsyncMock(
            side_effect=[
                _budget_result(Decimal("1000000.00")),
                RuntimeError("connection to auth_db lost"),
            ]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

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
        svc = ApplicationUsageService(repo)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.totalApplications == 2
        assert result.noBudgetApplications == 0
        assert result.allocatedBudget.amount == 600000.0
        assert result.allocatedBudget.percentage == 60.0
        assert result.spendBudget.amount == 100000.0
        assert result.spendBudget.percentage == 10.0
        assert result.remainingBudget.amount == 500000.0
        assert result.remainingBudget.percentage == 50.0

    @pytest.mark.asyncio
    async def test_no_budget_applications_counted_separately(self):
        """An application with allocated_budget NULL is still counted in
        totalApplications (treated as 0 for the money figures) but called
        out separately via noBudgetApplications."""
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result(
                    [
                        _Row(id=1, name="Citizen Services", domain="cs.gov", allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("400000.00"), status="ACTIVE"),
                        _Row(id=2, name="Unbudgeted App", domain=None, allocated_percentage=None, allocated_budget=None, status="ACTIVE"),
                    ]
                ),
                _rows_result([]),  # no api keys
            ]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.totalApplications == 2
        assert result.noBudgetApplications == 1

    @pytest.mark.asyncio
    async def test_summary_billing_period_is_always_lifetime(self):
        """Regression: these figures are lifetime-cumulative (budget_usage has
        no billing_month column, and there's no billing_period param on these
        endpoints at all) — billingPeriod must say so explicitly rather than
        being absent/ambiguous, so a dashboard period selector can't mistake
        this for a period-scoped total comparable to the Overview tab's."""
        auth_db = _make_auth_db([_budget_result(Decimal("1000000.00")), _rows_result([])])
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.billingPeriod == "lifetime"

    @pytest.mark.asyncio
    async def test_tenant_with_zero_applications(self):
        auth_db = _make_auth_db(
            [_budget_result(Decimal("1000000.00")), _rows_result([])]
        )
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

        result = await svc.get_summary("1", _PERIOD, auth_db)

        assert result.totalApplications == 0
        assert result.allocatedBudget.amount == 0.0
        assert result.allocatedBudget.percentage == 0.0

    @pytest.mark.asyncio
    async def test_auth_db_none_returns_zeroed_summary_without_error(self):
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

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
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_list("1", _PERIOD, auth_db, ApplicationListQuery(sort_order="desc"))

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
        svc = ApplicationUsageService(repo)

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
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_list("1", _PERIOD, auth_db, ApplicationListQuery(limit=1, offset=1))

        assert result.total == 3
        assert len(result.data) == 1

    @pytest.mark.asyncio
    async def test_spend_activity_scoped_to_the_tenant(self):
        auth_db = _make_auth_db(
            [_budget_result(Decimal("1000000.00")), _rows_result([]), _rows_result([])]
        )
        repo = _make_repo({})
        current = [SimpleNamespace(start=datetime(2026, 10, 2, tzinfo=timezone.utc),
                                    end=datetime(2026, 10, 3, tzinfo=timezone.utc),
                                    spend=Decimal("9"), entities_spending=3)]
        previous = [SimpleNamespace(start=datetime(2026, 9, 25, tzinfo=timezone.utc),
                                     end=datetime(2026, 9, 26, tzinfo=timezone.utc),
                                     spend=Decimal("6"), entities_spending=1)]
        repo.get_application_spend_buckets = AsyncMock(side_effect=[current, previous])
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_list("1", _PERIOD, auth_db)

        assert (result.spendActivity.total, result.spendActivity.previousTotal) == (9.0, 6.0)
        assert result.spendActivity.granularity == _PERIOD.granularity
        calls = repo.get_application_spend_buckets.await_args_list
        assert [c.args for c in calls] == [
            (_PERIOD, _PERIOD.granularity, 1), (_PERIOD.previous_period(), _PERIOD.granularity, 1),
        ]


class TestGetApplicationDetail:
    @pytest.mark.asyncio
    async def test_application_not_found_raises(self):
        # get_application_detail loads the tenant budget before the applications
        # list, so the mock must supply that result first even for the not-found path.
        auth_db = _make_auth_db([_budget_result(Decimal("1000000.00")), _rows_result([])])
        repo = _make_repo({})
        svc = ApplicationUsageService(repo)

        with pytest.raises(EntityNotFoundError):
            await svc.get_application_detail(999, "1", _PERIOD, auth_db)

    @pytest.mark.asyncio
    async def test_detail_includes_masked_keys_and_totals(self):
        # Institution budget = 1,000,000; Citizen Services holds 40% of it (400,000).
        #
        # Key allocated_percentage is a share of the PARENT APPLICATION's budget
        # (api_key_service.py:547: allocated_budget = application.allocated_budget *
        # allocated_percentage / 100, capped at 100% per application by
        # sum_api_key_allocated_percentage). So a key holding 240,000 of Citizen
        # Services' 400,000 is stored as 60.00 (240000/400000) — the response's
        # allocatedBudget.percentage for a key is on this same application scale.
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result(
                    [
                        _Row(id=1, name="Citizen Services", domain="cs.gov", allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("400000.00"), status="ACTIVE"),
                    ]
                ),
                _rows_result(
                    [
                        _Row(id=10, application_id=1, key_name="Web Frontend", api_key="0" * 28 + "a91d", allocated_percentage=Decimal("60.00"), allocated_budget=Decimal("240000.00"), is_active=True),
                        _Row(id=11, application_id=1, key_name="Batch Processing", api_key="0" * 28 + "44f2", allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("160000.00"), is_active=True),
                    ]
                ),
            ]
        )
        repo = _make_repo({10: Decimal("70000.00"), 11: Decimal("30000.00")})
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_detail(1, "1", _PERIOD, auth_db)

        assert result.applicationName == "Citizen Services"
        assert result.spendBudget.amount == 100000.0
        assert result.totals.allocatedBudget == 400000.0
        assert result.totals.spendBudget == 100000.0
        assert result.totals.remainingBudget == 300000.0
        assert result.totalApiKeys == 2
        assert result.noBudgetApiKeys == 0
        keys_by_id = {k.keyId: k for k in result.apiKeys}
        assert keys_by_id[10].maskedKey == "a91d"
        assert keys_by_id[10].spendBudget.percentage == pytest.approx(29.1666, rel=1e-3)
        # allocatedBudget.percentage is % of the key's PARENT APPLICATION's budget,
        # not the institution's (240000/400000=60, 160000/400000=40) — this matches
        # the raw stored api_key.allocated_percentage (60/40) since both are on the
        # application scale.
        assert keys_by_id[10].allocatedBudget.percentage == 60.0
        assert keys_by_id[11].allocatedBudget.percentage == 40.0

    @pytest.mark.asyncio
    async def test_spend_activity_scoped_to_the_tenant_and_application(self):
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result([_Row(id=1, name="Citizen Services", domain=None,
                                    allocated_percentage=Decimal("40.00"),
                                    allocated_budget=Decimal("400000.00"), status="ACTIVE")]),
                _rows_result([]),
            ]
        )
        repo = _make_repo({})
        current = [SimpleNamespace(start=datetime(2026, 10, 9, tzinfo=timezone.utc),
                                    end=datetime(2026, 10, 10, tzinfo=timezone.utc),
                                    spend=Decimal("2"), entities_spending=1)]
        repo.get_api_key_spend_buckets = AsyncMock(side_effect=[current, []])
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_detail(1, "1", _PERIOD, auth_db)

        assert (result.spendActivity.total, result.spendActivity.previousTotal) == (2.0, 0.0)
        calls = repo.get_api_key_spend_buckets.await_args_list
        assert [c.args for c in calls] == [
            (_PERIOD, _PERIOD.granularity, 1, 1), (_PERIOD.previous_period(), _PERIOD.granularity, 1, 1),
        ]

    @pytest.mark.asyncio
    async def test_no_budget_api_keys_counted_separately(self):
        """A key with allocated_budget NULL is still counted in totalApiKeys
        (treated as 0 for the money figures) but called out separately via
        noBudgetApiKeys."""
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("1000000.00")),
                _rows_result(
                    [
                        _Row(id=1, name="Citizen Services", domain="cs.gov", allocated_percentage=Decimal("40.00"), allocated_budget=Decimal("400000.00"), status="ACTIVE"),
                    ]
                ),
                _rows_result(
                    [
                        _Row(id=10, application_id=1, key_name="Web Frontend", api_key="0" * 28 + "a91d", allocated_percentage=Decimal("60.00"), allocated_budget=Decimal("240000.00"), is_active=True),
                        _Row(id=11, application_id=1, key_name="Unbudgeted Key", api_key="0" * 28 + "44f2", allocated_percentage=None, allocated_budget=None, is_active=True),
                    ]
                ),
            ]
        )
        repo = _make_repo({10: Decimal("70000.00")})
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_detail(1, "1", _PERIOD, auth_db)

        assert result.totalApiKeys == 2
        assert result.noBudgetApiKeys == 1

    @pytest.mark.asyncio
    async def test_reported_bug_scenario_key_984_reads_10_not_1_percent(self):
        """Regression for the exact reported scenario: API key 984 has an
        allocated amount of 2000, its application's budget is 20000, and the
        institution's total budget is 200000. The bug returned 1.0%
        (2000/200000, institution-scale); the fix must return 10.0%
        (2000/20000, application-scale) — this is the concrete number from
        the ticket, not a rescaled/simplified stand-in for it."""
        auth_db = _make_auth_db(
            [
                _budget_result(Decimal("200000.00")),  # institution's total budget
                _rows_result(
                    [
                        _Row(id=42, name="Reporting App", domain=None, allocated_percentage=Decimal("10.00"), allocated_budget=Decimal("20000.00"), status="ACTIVE"),
                    ]
                ),
                _rows_result(
                    [
                        _Row(id=984, application_id=42, key_name="Prod Key", api_key="0" * 28 + "d984", allocated_percentage=Decimal("10.00"), allocated_budget=Decimal("2000.00"), is_active=True),
                    ]
                ),
            ]
        )
        repo = _make_repo({984: Decimal("0.00")})
        svc = ApplicationUsageService(repo)

        result = await svc.get_application_detail(42, "1", _PERIOD, auth_db)

        key_984 = result.apiKeys[0]
        assert key_984.keyId == 984
        assert key_984.allocatedBudget.amount == 2000.0
        assert key_984.allocatedBudget.percentage == 10.0  # not 1.0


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
        result = await ApplicationUsageService(repo).get_summary("1", _PERIOD, _one_app_auth_db())

        assert result.period.key == "last_7_days"
        assert result.periodSpend.amount == 120.5
        assert result.periodSpend.percentage == 0.1205
        # All-time figures are unchanged.
        assert result.spendBudget.amount == 1800.0
        assert result.billingPeriod == "lifetime"
        repo.get_period_spend_by_api_key_ids.assert_awaited_once_with(_PERIOD, [31, 32])

    @pytest.mark.asyncio
    async def test_detail_period_spend_per_key_and_total(self):
        repo = _make_repo({31: Decimal("1500"), 32: Decimal("300")}, {31: Decimal("6.40")})
        result = await ApplicationUsageService(repo).get_application_detail(7, "1", _PERIOD, _one_app_auth_db())

        assert result.periodSpend.amount == 6.4
        assert result.periodSpend.percentage == 0.032   # % of the application's 20000
        prod, test = result.apiKeys
        assert (prod.periodSpend.amount, test.periodSpend.amount) == (6.4, 0.0)
        assert round(prod.periodSpend.percentage, 4) == 0.0427   # % of the key's own 15000
        assert result.totals.periodSpend == 6.4

    @pytest.mark.asyncio
    async def test_no_usage_in_the_period_is_zero(self):
        repo = _make_repo({31: Decimal("1500")})
        result = await ApplicationUsageService(repo).get_application_list("1", _PERIOD, _one_app_auth_db())
        assert result.data[0].periodSpend.model_dump() == {"amount": 0.0, "percentage": 0.0}
        assert result.period.key == "last_7_days"
