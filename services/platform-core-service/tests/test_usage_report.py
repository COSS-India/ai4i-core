"""Usage Viewer report (AI4IDS-3278): period, metering queries, collector,
recipients, email/attachment, PDF and the send script."""
from __future__ import annotations

import email
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, create_autospec

import pytest
from ai4i_core.email import EmailDeliveryError, EmailSettings

from app.services.metering_service import MeteringService
from app.services.usage_report import formatting as fmt
from app.services.usage_report import mailer
from app.services.usage_report.collector import (
    BudgetSummary,
    InstitutionSpend,
    PeriodSpend,
    PlatformHealth,
    RankedInstitution,
    RankedModel,
    ReportData,
    UsageReportCollector,
)
from app.services.usage_report.pdf import render_report_html, render_report_pdf, report_context
from app.services.usage_report.period import ReportPeriod
from app.services.usage_report.recipients import usage_viewer_emails

UTC = timezone.utc
SEP = ReportPeriod.month(2026, 9)
AFTER_SEP = datetime(2026, 10, 13, 9, 0, tzinfo=UTC)
SEP_START = datetime(2026, 8, 31, 18, 30, tzinfo=UTC)  # 1 Sep 00:00 IST
SEP_END = datetime(2026, 9, 30, 18, 30, tzinfo=UTC)    # 1 Oct 00:00 IST


# ── period ───────────────────────────────────────────────────────────────────


class TestMonthlyPeriod:
    def test_parse(self):
        assert ReportPeriod.parse_month("2026-08") == ReportPeriod.month(2026, 8)

    @pytest.mark.parametrize("bad", ["2026-13", "2026-00", "2026-8", "Aug 2026", ""])
    def test_parse_rejects_bad_values(self, bad):
        with pytest.raises(ValueError):
            ReportPeriod.parse_month(bad)

    def test_resolves_to_the_dashboards_ist_day_period(self):
        p = SEP.usage_period(AFTER_SEP)
        assert (p.key, p.from_date, p.to_date) == ("custom", date(2026, 9, 1), date(2026, 9, 30))
        assert (p.start, p.end, p.days) == (SEP_START, SEP_END, 30)
        assert SEP.label == "September 2026" and SEP.key == "2026-09" and SEP.date_span == "1–30 Sep 2026"

    def test_unfinished_month_is_rejected(self):
        with pytest.raises(ValueError, match="October 2026"):
            ReportPeriod.month(2026, 10).usage_period(AFTER_SEP)

    def test_last_complete_wraps_year_in_ist(self):
        assert ReportPeriod.month(2026, 1).previous() == ReportPeriod.month(2025, 12)
        # 1 Jan 03:00 IST is still 31 Dec in UTC; the last complete IST month is December.
        assert ReportPeriod.latest_complete("monthly", datetime(2025, 12, 31, 21, 30, tzinfo=UTC)) == ReportPeriod.month(2025, 12)


# ── formatting ───────────────────────────────────────────────────────────────


class TestFormatting:
    @pytest.mark.parametrize("n,expected", [
        (None, "Not available"), (0, "0"), (42, "42"), (842, "842"), (999, "999"), (1_000, "1.00K"),
        (2_170, "2.17K"), (973_100, "973.10K"), (999_994, "999.99K"), (999_995, "1.00M"),
        (18_400_000, "18.40M"), (10_000_000, "10.00M"), (33.4, "33"),
    ])
    def test_count(self, n, expected):
        assert fmt.count(n) == expected

    @pytest.mark.parametrize("n,expected", [
        (None, "Not available"), (0, "₹0"), (Decimal("0.4"), "<₹1"), (950, "₹950"), (20_400, "₹20,400"),
        (99_999, "₹99,999"), (99_999.6, "₹1.00 L"), (2_870_000, "₹28.70 L"), (9_999_499, "₹99.99 L"),
        (9_999_500, "₹1.00 Cr"), (Decimal("712000000"), "₹71.20 Cr"), (-20_400, "-₹20,400"),
    ])
    def test_inr(self, n, expected):
        assert fmt.inr(n) == expected

    @pytest.mark.parametrize("v,expected", [
        (None, "—"), (0, "0%"), (0.3, "<1%"), (1, "1%"), (42.4, "42%"), (99.6, ">99%"), (100, "100%"), (130, "130%"),
    ])
    def test_share(self, v, expected):
        assert fmt.share(v) == expected

    def test_signed(self):
        assert fmt.signed_pct(18.0) == "+18%" and fmt.signed_pct(-4.25) == "-4.2%"
        assert fmt.signed_int(3) == "+3" and fmt.signed_int(-2) == "-2"


# ── MeteringService report queries ───────────────────────────────────────────


def _metering(query=None, scalar=0.0, auth_rows=None):
    client = MagicMock()
    client.query = AsyncMock(return_value=query or [])
    client.scalar = AsyncMock(return_value=scalar)
    auth_db = None
    if auth_rows is not None:
        auth_db = AsyncMock()
        auth_db.execute = AsyncMock(side_effect=auth_rows)
    return MeteringService(client=client, auth_db=auth_db), client


def _rows(*items):
    result = MagicMock()
    result.all.return_value = list(items)
    return result


def _prom(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


def _rng():
    from app.utils.metering_promql_builder import AbsoluteRange
    return AbsoluteRange(start=SEP_START, end=SEP_END)


class TestInferenceRequestTotal:
    @pytest.mark.asyncio
    async def test_matches_request_total_selector_and_raises_on_failure(self):
        svc, client = _metering(scalar=1234.4)
        assert await svc.inference_request_total(_rng()) == 1234
        promql = client.scalar.call_args.args[0]
        assert 'auth_type=~"api_key|"' in promql and "status_code" not in promql
        # request_total degrades a failed query to 0; this must raise instead.
        client.scalar.side_effect = RuntimeError("prometheus 502")
        with pytest.raises(RuntimeError):
            await svc.inference_request_total(_rng())


class TestActiveTenantIds:
    @pytest.mark.asyncio
    async def test_filters_to_active_tenants_and_drops_unlabelled_rows(self):
        rows = [_prom(5, tenant_id="1", tenant="A"), _prom(3, tenant_id="2", tenant="B"),
                _prom(9, tenant_id="", tenant="old")]
        svc, _ = _metering(query=rows, auth_rows=[_rows(("1",), ("3",))])
        assert await svc.active_tenant_ids(_rng()) == {"1"}

    @pytest.mark.asyncio
    async def test_an_extrapolated_fraction_of_a_request_is_not_active(self):
        rows = [_prom("0.4", tenant_id="1", tenant="A"), _prom(1, tenant_id="2", tenant="B")]
        svc, _ = _metering(query=rows)
        assert await svc.active_tenant_ids(_rng()) == {"2"}

    @pytest.mark.asyncio
    async def test_auth_db_down_keeps_all_labelled_ids(self):
        svc, _ = _metering(query=[_prom(5, tenant_id="1", tenant="A")])
        assert await svc.active_tenant_ids(_rng()) == {"1"}


class TestActiveApplicationCount:
    @pytest.mark.asyncio
    async def test_counts_application_rows(self):
        svc, client = _metering(query=[_prom(4, application_id="7"), _prom(1, application_id="9")])
        assert await svc.active_application_count(_rng()) == 2
        promql = client.query.call_args.args[0]
        assert 'application_id!=""' in promql and "sum by(application_id)" in promql

    @pytest.mark.asyncio
    async def test_an_extrapolated_fraction_of_a_request_is_not_active(self):
        svc, _ = _metering(query=[_prom("0.3", application_id="7"), _prom(2, application_id="9")])
        assert await svc.active_application_count(_rng()) == 1


class TestTenantTaskUsage:
    @pytest.mark.asyncio
    async def test_ranks_tenants_and_totals_tasks(self):
        from app.utils.metering_promql_builder import PROMETHEUS_API_PATH_LABEL as ep
        rows = [
            {"metric": {"tenant_id": "1", "tenant": "A", ep: "/api/v1/nmt/inference"}, "value": [0, "60"]},
            {"metric": {"tenant_id": "1", "tenant": "A", ep: "/api/v1/asr/inference"}, "value": [0, "20"]},
            {"metric": {"tenant_id": "2", "tenant": "B", ep: "/api/v1/chat/completions"}, "value": [0, "100"]},
        ]
        svc, _ = _metering(query=rows, auth_rows=[_rows(("1", "Ministry A"), ("2", "Ministry B"))])
        out = await svc.tenant_task_usage(_rng())
        assert [t["tenant"] for t in out["tenants"]] == ["Ministry B", "Ministry A"]
        assert out["tenants"][1]["tasks"] == {"nmt": 60, "asr": 20}
        assert out["task_totals"] == {"nmt": 60, "asr": 20, "llm": 100}
        assert out["grand_total"] == 180


class TestAvailabilityPct:
    @pytest.mark.asyncio
    async def test_share_of_the_period_a_ready_pod_of_every_deployment_served(self):
        svc, client = _metering()
        client.query = AsyncMock(side_effect=[[_prom(4)], [_prom("0.99951")]])
        assert await svc.availability_pct(_rng(), ["inference-service"], "dev") == pytest.approx(99.951)
        samples, avg = (c.args[0] for c in client.query.call_args_list)
        ready = ('kube_pod_status_ready{namespace="dev", condition="true", '
                 'pod=~"(inference\\\\-service)-[a-z0-9]+-[a-z0-9]+"}')
        dur = _rng().duration_seconds
        assert samples == f"count(count_over_time({ready}[{dur}s]))"
        per_dep = (f'max by (deployment) (label_replace({ready}, "deployment", "$1", "pod", '
                   '"(.+)-[a-z0-9]+-[a-z0-9]+"))')
        assert avg == (
            f"avg_over_time(((min({per_dep}) and on() (count({per_dep}) == 1))"
            f' or on() (0 * count(kube_pod_status_ready{{namespace="dev"}})))[{dur}s:60s])'
        )
        # Both evaluated at the period's end, so the window is the period itself.
        assert {c.kwargs["time"] for c in client.query.call_args_list} == {SEP_END.timestamp()}

    @pytest.mark.asyncio
    async def test_every_deployment_must_be_serving(self):
        svc, client = _metering()
        client.query = AsyncMock(side_effect=[[_prom(1)], [_prom(1)]])
        assert await svc.availability_pct(_rng(), ["inference-service", "api-gateway"], "dev") == 100.0
        promql = client.query.call_args.args[0]
        assert 'pod=~"(inference\\\\-service|api\\\\-gateway)-[a-z0-9]+-[a-z0-9]+"' in promql
        assert "== 2))" in promql

    @pytest.mark.asyncio
    async def test_namespace_is_escaped(self):
        svc, client = _metering()
        client.query = AsyncMock(side_effect=[[_prom(1)], [_prom(1)]])
        await svc.availability_pct(_rng(), ["inference-service"], 'dev"} or vector(1) or x{a="')
        assert 'namespace="dev\\"} or vector(1) or x{a=\\""' in client.query.call_args.args[0]

    @pytest.mark.asyncio
    async def test_no_readiness_samples_is_none_not_zero(self):
        svc, client = _metering(query=[])
        assert await svc.availability_pct(_rng(), ["inference-service"], "dev") is None
        assert client.query.await_count == 1   # no availability query without samples

    @pytest.mark.asyncio
    async def test_no_deployments_is_an_error(self):
        svc, client = _metering()
        with pytest.raises(ValueError, match="no deployments"):
            await svc.availability_pct(_rng(), [], "dev")
        client.query.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_prometheus_failure_raises(self):
        svc, client = _metering()
        client.query.side_effect = RuntimeError("prometheus 502")
        with pytest.raises(RuntimeError):
            await svc.availability_pct(_rng(), ["inference-service"], "dev")


@pytest.fixture(autouse=True)
def availability_namespace(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.usage_report_availability_namespace", "dev")


# ── collector ────────────────────────────────────────────────────────────────


def _scalar_result(v):
    r = MagicMock()
    r.scalar.return_value = v
    return r


class _FakeAuthDB:
    """Answers the collector's auth-DB queries by SQL text."""

    def __init__(self, tenants=None, budget_tenants=None, fail_on=None):
        self.tenants = tenants or []  # (id, created_at)
        self.budget_tenants = budget_tenants or []  # (id, organisation)
        self.fail_on = fail_on
        self.rollback = AsyncMock()

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("db down")
        params = params or {}
        if sql.startswith("SELECT COUNT(*) FROM tenants WHERE created_at >= :start"):
            return _scalar_result(sum(1 for _, c in self.tenants if params["start"] <= c < params["end"]))
        if sql.startswith("SELECT COUNT(*) FROM tenants"):
            return _scalar_result(sum(1 for _, c in self.tenants if c < params["end"]))
        if sql.startswith("SELECT COUNT(*) FROM applications"):
            return _scalar_result(10)
        if "status = 'ACTIVE' AND created_at < :before" in sql:
            return _rows(*[(tid,) for tid, c in self.tenants if c < params["before"]])
        if "allocated_budget IS NOT NULL" in sql:
            return _rows(*[SimpleNamespace(id=i, organisation=o) for i, o in self.budget_tenants])
        if sql.startswith("SELECT id, organisation FROM tenants WHERE id = ANY"):
            return _rows(*[SimpleNamespace(id=i, organisation=o) for i, o in self.budget_tenants
                           if int(i) in params["ids"]])
        raise AssertionError(f"unexpected SQL: {sql}")


def _fake_metering(**overrides):
    m = MagicMock(spec=MeteringService)
    m.refresh_retention = AsyncMock()
    m.inference_request_total = AsyncMock(side_effect=lambda rng: 1000 if rng.start == SEP_START else 800)
    m.availability_pct = AsyncMock(
        side_effect=lambda rng, deployments, namespace: 99.951 if rng.start == SEP_START else 99.9
    )
    m.registry_model_count = AsyncMock(return_value=10)
    m.registry_model_counts_by_task = AsyncMock(return_value={"nmt": 6, "asr": 3, "language_detection": 1})
    m.model_breakdown = AsyncMock(return_value={
        "services": [{"requests": 700, "success_pct": 99.0}],
        "model_totals": [
            {"model_id": "m1", "model_name": "IndicTrans2", "task_type": "nmt", "requests": 600},
            {"model_id": "m2", "model_name": "IndicConformer", "task_type": "asr", "requests": 100},
        ],
    })
    m.active_tenant_ids = AsyncMock(side_effect=lambda rng: {"1", "2"} if rng.start == SEP_START else {"2", "3"})
    m.active_application_count = AsyncMock(return_value=6)
    m.tenant_task_usage = AsyncMock(return_value={
        "tenants": [{"tenant_id": "1", "tenant": "Ministry A", "total": 750, "tasks": {"nmt": 600, "asr": 150}},
                    {"tenant_id": "2", "tenant": "Ministry B", "total": 250, "tasks": {"llm": 250}}],
        "task_totals": {"nmt": 600, "asr": 150, "llm": 250},
        "grand_total": 1000,
    })
    for k, v in overrides.items():
        setattr(m, k, v)
    return m


def _budget_ns(limit, spent):
    return SimpleNamespace(budget_limit=Decimal(str(limit)), spent=Decimal(str(spent)),
                           available_balance=Decimal(str(limit)) - Decimal(str(spent)))


@pytest.fixture
def retention_90d(monkeypatch):
    monkeypatch.setattr("app.utils.metering_promql_builder.retention_days", lambda: 90)


def _stub_repo(monkeypatch, name, side_effect):
    # autospec keeps the real signatures: a call that no longer matches the
    # repository (AI4IDS-3278 staging: 3 args to a 2-arg method) fails here too.
    from app.repositories.pay_per_use.usage_repository import UsageRepository

    monkeypatch.setattr(UsageRepository, name,
                        create_autospec(getattr(UsageRepository, name), side_effect=side_effect))


@pytest.fixture
def repo_state():
    """What the stubbed UsageRepository reads return; no patching."""
    state = SimpleNamespace(
        budgets={"1": _budget_ns(100, 40)},
        nearing_pct=80,                   # the budget-status config's threshold
        data_from=SEP_START - (SEP_END - SEP_START),  # recording began long before September
        period_rows=[SimpleNamespace(tenant_id=1, cost=Decimal("12.5")),
                     SimpleNamespace(tenant_id=1, cost=Decimal("17.5"))],
        # Platform health (MeteringUsageRepository): request rows and response
        # times recorded long before September; totals by aggregate() start.
        request_rows_from=SEP_START,
        response_times_from=SEP_START - (SEP_END - SEP_START),
        # start -> (requests, fallbacks, total response time ms, requests with one)
        totals={SEP_START: (1000, 21, 639_600, 1000)},
        server_errors=(1000, 4),          # (requests, server errors) in the period
        periods=[],                       # every UsagePeriod get_period_usage was asked for
    )
    state.period_usage = lambda p: state.periods.append(p) or state.period_rows
    return state


@pytest.fixture
def repo(monkeypatch, repo_state):
    """UsageRepository's budget / period-spend reads and the budget-status
    threshold read, stubbed."""
    from app.services.usage_report import collector as collector_module

    state = repo_state

    async def nearing_pct(session):
        return state.nearing_pct

    monkeypatch.setattr(collector_module, "get_nearing_exhaustion_pct", nearing_pct)
    _stub_repo(monkeypatch, "get_tenant_budgets", lambda self, tenant_ids, auth_db=None: state.budgets)
    _stub_repo(monkeypatch, "get_usage_data_from", lambda self, p: state.data_from)
    _stub_repo(monkeypatch, "get_period_usage", lambda self, p, *a, **k: state.period_usage(p))
    _stub_usage(monkeypatch, "request_rows_from", lambda self, start, end: state.request_rows_from)
    _stub_usage(monkeypatch, "response_times_from", lambda self, end: state.response_times_from)
    _stub_usage(monkeypatch, "aggregate", lambda self, start, end, group_by=(), **k: _agg(state.totals[start]))
    _stub_usage(monkeypatch, "server_errors", lambda self, start, end: state.server_errors)
    return state


def _stub_usage(monkeypatch, name, side_effect):
    from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository

    monkeypatch.setattr(MeteringUsageRepository, name,
                        create_autospec(getattr(MeteringUsageRepository, name), side_effect=side_effect))


def _agg(totals) -> dict:
    from app.repositories.pay_per_use.metering_usage import UsageAgg

    requests, fallback, response_time_ms, response_time_count = totals
    return {(): UsageAgg(requests=requests, fallback=fallback, response_time_ms=response_time_ms,
                         response_time_count=response_time_count)}


class TestCollector:
    TENANTS = [
        ("1", datetime(2026, 1, 1, tzinfo=UTC)),
        ("2", datetime(2026, 1, 1, tzinfo=UTC)),
        ("3", datetime(2026, 1, 1, tzinfo=UTC)),
        ("4", datetime(2026, 1, 1, tzinfo=UTC)),   # never active → dormant
        ("5", datetime(2026, 8, 10, tzinfo=UTC)),  # onboarded last month → not dormant yet
        ("6", datetime(2026, 9, 5, tzinfo=UTC)),   # new this month
    ]

    def _collector(self, metering=None, auth=None):
        auth = auth or _FakeAuthDB(tenants=self.TENANTS, budget_tenants=[("1", "Ministry A")])
        core = AsyncMock()
        return UsageReportCollector(metering or _fake_metering(), auth, core), auth, core

    @pytest.mark.asyncio
    async def test_collects_every_tracked_figure(self, retention_90d, repo):
        collector, _, _ = self._collector()
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert d.failed == []
        h = d.platform_health
        assert (h.requests, h.server_errors, h.tracked_from, h.fallbacks) == (1000, 4, SEP_START, 21)
        assert (h.error_rate_pct, h.fallback_rate_pct) == (pytest.approx(0.4), pytest.approx(2.1))
        assert h.avg_latency_ms == pytest.approx(639.6)
        assert (d.availability_pct, d.prev_availability_pct, d.availability_change) == (99.951, 99.9, 0.05)
        assert (d.total_requests, d.prev_total_requests) == (1000, 800)
        assert d.requests_change_pct == pytest.approx(25.0)
        assert (d.total_models, d.active_models, d.inactive_models) == (10, 2, 8)
        assert d.models_by_task == {"NMT": 6, "ASR": 3, "Language Detection": 1}
        assert [m.name for m in d.top_models] == ["IndicTrans2", "IndicConformer"]
        assert d.top_models[0].task == "NMT"
        assert (d.total_institutions, d.new_institutions) == (6, 1)
        assert (d.active_institutions, d.prev_active_institutions, d.active_institutions_change) == (2, 2, 0)
        assert d.dormant_institutions == 1  # only tenant 4
        assert (d.total_applications, d.active_applications) == (10, 6)
        assert d.requests_by_task[0] == ("NMT", 600)
        assert d.top_institutions[0] == RankedInstitution("Ministry A", 75.0, ["NMT", "ASR"])
        assert d.avg_daily_requests == pytest.approx(1000 / 30)
        assert d.budget.used_pct == pytest.approx(40.0)
        assert d.period_spend == PeriodSpend(Decimal("30.0"), None, {"1": Decimal("30.0")})
        assert d.top_by_spend == [InstitutionSpend("Ministry A", Decimal("30.0"), pytest.approx(100.0))]
        assert d.trailing_spend == PeriodSpend(Decimal("30.0"), None, {"1": Decimal("30.0")})

    @pytest.mark.asyncio
    async def test_refuses_a_month_that_has_not_ended(self, retention_90d, repo):
        collector, _, _ = self._collector()
        with pytest.raises(ValueError, match="yesterday or earlier"):
            await collector.collect(ReportPeriod.month(2026, 10), now=AFTER_SEP)

    @pytest.mark.asyncio
    async def test_refuses_a_month_older_than_prometheus_retention(self, monkeypatch, repo):
        monkeypatch.setattr("app.utils.metering_promql_builder.retention_days", lambda: 30)
        collector, _, _ = self._collector()
        # Sep starts 31 Aug 18:30 UTC; 30 days before 13 Oct is 13 Sep.
        with pytest.raises(ValueError, match="oldest retained"):
            await collector.collect(SEP, now=AFTER_SEP)

    @pytest.mark.asyncio
    async def test_previous_month_past_retention_leaves_comparisons_empty(self, monkeypatch, repo):
        # 60 days from 13 Oct reaches 14 Aug: September is retained, August is not.
        monkeypatch.setattr("app.utils.metering_promql_builder.retention_days", lambda: 60)
        metering = _fake_metering()
        collector, _, _ = self._collector(metering=metering)
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert d.prev_total_requests is None and d.requests_change_pct is None
        assert d.prev_active_institutions is None and d.dormant_institutions is None
        assert d.failed == []
        # Never asked Prometheus for a month it no longer holds (it would read as zero).
        assert all(c.args[0].start == SEP_START for c in metering.active_tenant_ids.call_args_list)

    @pytest.mark.asyncio
    async def test_one_failing_figure_is_marked_and_the_rest_still_load(self, retention_90d, repo):
        metering = _fake_metering(active_application_count=AsyncMock(side_effect=RuntimeError("prom 502")))
        auth = _FakeAuthDB(tenants=self.TENANTS, fail_on="FROM applications")
        collector, auth, core = self._collector(metering=metering, auth=auth)
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert set(d.failed) == {"active_applications", "total_applications"}
        assert d.active_applications is None and d.total_applications is None
        assert d.total_requests == 1000 and d.active_institutions == 2
        auth.rollback.assert_awaited()  # aborted transaction cleared before the next query
        core.rollback.assert_awaited()

    @pytest.mark.asyncio
    async def test_report_with_platform_health_is_sent_to_every_viewer(self, retention_90d, repo, portal):
        # The run completes with nothing in data.failed (DONE, detail None), and
        # both the email and the PDF lead with platform health.
        from app.services.usage_report.period import MONTHLY
        from app.services.usage_report.recipients import Recipient
        from app.services.usage_report.scheduler import DONE, run_scheduled

        collector, _, _ = self._collector(metering=_fake_metering())
        sent, attached = [], []

        async def send(mime, cfg):
            sent.append(mime)

        async def viewers():
            return [Recipient("u1", "a@x.gov.in"), Recipient("u2", "b@x.gov.in")]

        result = await run_scheduled(
            frequency=MONTHLY, collector=collector, viewers=viewers, email_cfg=_email_cfg(),
            anchor=date(2026, 1, 5), now=AFTER_SEP, send=send,
            render_pdf=lambda data: attached.append(render_report_html(data)) or b"%PDF-1.4",
        )
        assert (result.status, result.period, result.sent, result.detail) == (DONE, "2026-09", ["u1", "u2"], None)
        for mime in sent:
            for part in mime.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    body = part.get_content()
                    assert ("Platform health: availability 99.95% (+0.05 pp vs August), "
                            "average latency 640 ms, error rate 0.4%, fallback rate 2.1%.") in body
                    assert "P95" not in body
                    assert body.index("Platform health:") < body.index("Model portfolio:")
        assert "Platform Health" in attached[0] and "Error rate" in attached[0]
        assert "Availability" in attached[0] and "99.95%" in attached[0]

    @pytest.mark.asyncio
    async def test_registry_returning_none_is_a_failure_not_na(self, retention_90d, repo):
        # registry_model_count() swallows DB errors and returns None. Unflagged,
        # the script's partial guard would let "N/A models" reach the officials.
        collector, _, _ = self._collector(_fake_metering(registry_model_count=AsyncMock(return_value=None)))
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert "total_models" in d.failed and d.total_models is None

    @pytest.mark.asyncio
    async def test_empty_model_breakdown_with_traffic_is_a_failure(self, retention_90d, repo):
        # model_breakdown() returns empty instead of raising when Prometheus fails.
        empty = AsyncMock(return_value={"services": [], "model_totals": []})
        collector, _, _ = self._collector(_fake_metering(model_breakdown=empty))
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert "model_usage" in d.failed and d.active_models is None

    @pytest.mark.asyncio
    async def test_empty_model_breakdown_without_traffic_is_just_zero(self, retention_90d, repo):
        metering = _fake_metering(
            model_breakdown=AsyncMock(return_value={"services": [], "model_totals": []}),
            inference_request_total=AsyncMock(return_value=0),
        )
        collector, _, _ = self._collector(metering)
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert "model_usage" not in d.failed and d.active_models == 0

    @pytest.mark.asyncio
    async def test_no_usage_recorded_for_the_month_is_unavailable_not_failed(self, retention_90d, repo):
        repo.data_from = None
        collector, _, _ = self._collector()
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert d.period_spend is None and "period_spend" not in d.failed

    @pytest.mark.asyncio
    async def test_recording_that_began_mid_month_covers_only_those_days(self, retention_90d, repo):
        repo.data_from = datetime(2026, 9, 20, 18, 30, tzinfo=UTC)  # 21 Sep 00:00 IST
        collector, _, _ = self._collector()
        ps = (await collector.collect(SEP, now=AFTER_SEP)).period_spend
        assert ps.since == repo.data_from
        assert ps.amount == Decimal(30)

    @pytest.mark.asyncio
    async def test_burn_rate_of_a_whole_day_report_reads_its_last_day_from_daily_usage(
            self, retention_90d, repo):
        # AI4IDS-3683: the daily burn rate is trailing-24-hour spend, for every
        # period length (it used to be period spend / days, and "—" under a day).
        # A whole-day report's window is its last IST day: from daily_usage, since
        # usage_events is pruned a few days on and a re-run would find nothing.
        collector, _, _ = self._collector()
        d = await collector.collect(SEP, now=AFTER_SEP)
        trailing = repo.periods[-1]
        assert (trailing.start, trailing.end) == (SEP_END - timedelta(hours=24), SEP_END)
        assert (trailing.from_date, trailing.to_date) == (date(2026, 9, 30), date(2026, 9, 30))
        assert trailing.uses_daily_usage
        assert d.trailing_spend.amount == Decimal(30)

    @pytest.mark.asyncio
    async def test_burn_rate_of_a_sub_day_report_reads_usage_events(self, retention_90d, repo):
        block = ReportPeriod.containing("30m", datetime(2026, 10, 13, 6, 0, tzinfo=UTC))  # 11:30–12:00 IST
        collector, _, _ = self._collector()
        await collector.collect(block, now=AFTER_SEP)
        trailing = repo.periods[-1]
        assert (trailing.start, trailing.end) == (block.end - timedelta(hours=24), block.end)
        assert not trailing.uses_daily_usage  # the window doesn't start at IST midnight

    @pytest.mark.asyncio
    async def test_burn_rate_failing_leaves_the_period_spend(self, retention_90d, repo):
        def usage(p):
            if p.end - p.start == timedelta(hours=24):
                raise RuntimeError("usage_events down")
            return repo.period_rows
        repo.period_usage = usage
        collector, _, _ = self._collector()
        d = await collector.collect(SEP, now=AFTER_SEP)
        assert d.failed == ["burn_rate"]
        assert d.trailing_spend is None
        assert d.period_spend.amount == Decimal(30)


class TestRegistryCountsAreOneQuery:
    @pytest.mark.asyncio
    async def test_models_per_task_type_is_one_grouped_call_not_one_per_task(self, retention_90d, repo):
        # Before: registry_model_count was awaited once per task type (12) plus once
        # for the total — 13 sequential DB round-trips.
        metering = _fake_metering()
        collector, _, _ = TestCollector()._collector(metering)
        await collector.collect(SEP, now=AFTER_SEP)
        metering.registry_model_count.assert_awaited_once_with()
        metering.registry_model_counts_by_task.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_grouped_counts_map_registry_task_types_to_metering_keys(self):
        repo = MagicMock()
        repo.count_models_by_task_type = AsyncMock(return_value={"nmt": 6, "language-detection": 2, "unknown": 9})
        svc = MeteringService(client=MagicMock(), model_repo=repo)
        assert await svc.registry_model_counts_by_task() == {"nmt": 6, "language_detection": 2}

    @pytest.mark.asyncio
    async def test_grouped_counts_raise_without_a_registry(self):
        with pytest.raises(RuntimeError):
            await MeteringService(client=MagicMock()).registry_model_counts_by_task()


class TestBudgetSummary:
    @pytest.mark.asyncio
    async def test_exactly_100_percent_counts_as_exhausted(self, retention_90d, repo):
        # The dashboard's budgetExceededTenants uses `spent > limit` ("exceeded"), so a
        # tenant at exactly 100% is not counted there; the report asks "used 100%".
        repo.budgets = {
            "1": _budget_ns(100, 100),   # exactly 100% → exhausted
            "2": _budget_ns(100, 130),   # over → exhausted
            "3": _budget_ns(100, 80),    # 80% → nearing
            "4": _budget_ns(100, "79.9"),  # below threshold
            "5": _budget_ns(0, 0),       # zero budget, nothing spent → neither
            "6": _budget_ns(100, 0),     # no spend → not in top-by-spend
        }
        auth = _FakeAuthDB(tenants=TestCollector.TENANTS, budget_tenants=[(i, f"Inst {i}") for i in repo.budgets])
        collector = UsageReportCollector(_fake_metering(), auth, AsyncMock())
        b = (await collector.collect(SEP, now=AFTER_SEP)).budget
        assert (b.exhausted, b.nearing_limit) == (2, 1)
        assert b.allocated == Decimal(500) and b.spent == Decimal("389.9")
        assert b.remaining == b.allocated - b.spent

    @pytest.mark.asyncio
    async def test_top_by_spend_ranks_on_spend_in_the_period_with_its_share_of_period_spend(
            self, retention_90d, repo):
        # Inst 1 has spent most to date, but Inst 3 and 7 (no allocation) spent more this period.
        repo.budgets = {"1": _budget_ns(100, 90), "3": _budget_ns(100, 20)}
        repo.period_rows = [SimpleNamespace(tenant_id=1, cost=Decimal(5)), SimpleNamespace(tenant_id=3, cost=Decimal(15)),
                            SimpleNamespace(tenant_id=7, cost=Decimal(8)), SimpleNamespace(tenant_id=7, cost=Decimal(2)),
                            SimpleNamespace(tenant_id=4, cost=Decimal(0))]
        auth = _FakeAuthDB(tenants=TestCollector.TENANTS,
                           budget_tenants=[("1", "Inst 1"), ("3", "Inst 3"), ("7", "Inst 7")])
        d = await UsageReportCollector(_fake_metering(), auth, AsyncMock()).collect(SEP, now=AFTER_SEP)
        assert [(s.name, s.spent) for s in d.top_by_spend] == [
            ("Inst 3", Decimal(15)), ("Inst 7", Decimal(10)), ("Inst 1", Decimal(5))]
        # AI4IDS-3683: each one's share of all spend in the period (30), not of its allocation.
        assert [s.share_pct for s in d.top_by_spend] == [pytest.approx(50.0), pytest.approx(100 / 3),
                                                         pytest.approx(50 / 3)]

    def test_used_pct_none_without_allocation(self):
        assert BudgetSummary(Decimal(0), Decimal(5), Decimal(-5), 0, 0, 80).used_pct is None


class _BudgetAuthDB(_FakeAuthDB):
    """Also answers the real UsageRepository.get_tenant_budgets' auth-DB reads."""

    def __init__(self, allocated, apps, keys, **kw):
        super().__init__(**kw)
        self.allocated = allocated  # tenant id -> allocated_budget
        self.apps = apps            # application id -> tenant id
        self.keys = keys            # api_key id -> application id

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "allocated_budget" in sql and "FROM tenants WHERE id = ANY(:ids)" in sql:
            return _rows(*[SimpleNamespace(id=i, allocated_budget=self.allocated[i], tier_id=None,
                                           budget_effective_from=None, budget_effective_to=None)
                           for i in params["ids"] if i in self.allocated])
        if sql.startswith("SELECT id, tenant_id FROM applications"):
            return _rows(*[SimpleNamespace(id=a, tenant_id=t) for a, t in self.apps.items() if t in params["ids"]])
        if sql.startswith("SELECT id, application_id FROM api_key"):
            return _rows(*[SimpleNamespace(id=k, application_id=a) for k, a in self.keys.items()
                           if a in params["app_ids"]])
        return await super().execute(stmt, params)


class TestBudgetAgainstTheRealRepository:
    @pytest.mark.asyncio
    async def test_budget_figure_loads_through_the_real_get_tenant_budgets(self, retention_90d, repo_state,
                                                                           monkeypatch):
        # Staging (AI4IDS-3278): the collector passed a leftover billing_month
        # (None) that get_tenant_budgets no longer takes → TypeError → "figures
        # failed to load: budget" → status=not_ready and no email to anyone.
        from app.repositories.pay_per_use.usage_repository import UsageRepository

        # Only the period-spend reads are stubbed; get_tenant_budgets stays real.
        _stub_repo(monkeypatch, "get_usage_data_from", lambda self, p: repo_state.data_from)
        _stub_repo(monkeypatch, "get_period_usage", lambda self, p, *a, **k: repo_state.period_rows)
        assert not isinstance(UsageRepository.get_tenant_budgets, Mock)
        # conftest's autouse catalogue stub must still be active (a monkeypatch.undo() would drop it).
        from app.services.pay_per_use import inference_type_cache
        assert inference_type_cache.get_all.__module__.endswith("conftest")

        auth = _BudgetAuthDB(
            allocated={1: Decimal(100), 2: Decimal(50)},
            apps={10: 1, 20: 2},
            keys={100: 10, 101: 10, 200: 20},
            tenants=TestCollector.TENANTS, budget_tenants=[("1", "Ministry A"), ("2", "Ministry B")],
        )
        core = AsyncMock()
        core.execute = AsyncMock(return_value=_rows(
            SimpleNamespace(api_key_id=100, api_key_budget_used=Decimal(30)),
            SimpleNamespace(api_key_id=101, api_key_budget_used=Decimal(55)),  # tenant 1: 85 of 100
            SimpleNamespace(api_key_id=200, api_key_budget_used=Decimal(50)),  # tenant 2: 50 of 50
        ))
        d = await UsageReportCollector(_fake_metering(), auth, core).collect(SEP, now=AFTER_SEP)

        assert "budget" not in d.failed
        b = d.budget
        assert (b.allocated, b.spent, b.remaining) == (Decimal(150), Decimal(135), Decimal(15))
        assert (b.exhausted, b.nearing_limit) == (1, 1)


# ── recipients ───────────────────────────────────────────────────────────────


class TestUsageViewerEmails:
    @pytest.mark.asyncio
    async def test_dedupes_and_skips_undecryptable(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=_rows(
            ("u1", "enc:b@x.gov.in"), ("u2", "enc:A@x.gov.in"), ("u3", "enc:a@X.gov.in"),
            ("u4", "bad"), ("u5", None),
        ))

        def decrypt(token):
            if token == "bad":
                raise ValueError("wrong key")
            return token.split(":", 1)[1] if token else None

        assert await usage_viewer_emails(db, decrypt) == ["A@x.gov.in", "b@x.gov.in"]
        assert db.execute.call_args.args[1] == {"role": "USAGE VIEWER"}


# ── email / attachment ───────────────────────────────────────────────────────


def _full_data() -> ReportData:
    d = ReportData(period=SEP, generated_at=AFTER_SEP)
    d.platform_health = PlatformHealth(18_400_000, 73_600, SEP_START, 18_400_000, 386_400, 639.6)
    d.availability_pct, d.prev_availability_pct = 99.953, 99.98
    d.total_requests, d.prev_total_requests = 18_400_000, 15_600_000
    d.total_models, d.active_models = 42, 31
    d.models_by_task = {"NMT": 12, "ASR": 9}
    d.top_models = [RankedModel("IndicTrans2", "NMT", 22.0)]
    d.total_institutions, d.new_institutions, d.active_institutions = 36, 2, 26
    d.prev_active_institutions, d.dormant_institutions = 23, 6
    d.total_applications, d.active_applications = 84, 61
    d.requests_by_task = [("NMT", 6_100_000), ("ASR", 4_400_000)]
    d.top_institutions = [RankedInstitution("Ministry A", 24.0, ["ASR", "TTS"])]
    d.budget = BudgetSummary(Decimal(500), Decimal(215), Decimal(285), 2, 3, 80)
    d.period_spend = PeriodSpend(Decimal(63_000_000), None, {"1": Decimal(62)})
    d.trailing_spend = PeriodSpend(Decimal(2_100_000), None)
    d.top_by_spend = [InstitutionSpend("Ministry A", Decimal(62), 100.0)]
    return d


TICKET_BRANDING = {  # the values env.template ships with (the ticket's email format)
    "usage_report_subject_prefix": "AI Switch",
    "usage_report_title": "AI4I Orchestrate Adoption report",
    "usage_report_team_name": "AI4I Orchestrate Support Team",
    "usage_report_filename_prefix": "AI4I-Orchestrate_Programme-Report_India-AI-Mission",
}


def set_branding(monkeypatch, **values):
    for name, value in {**TICKET_BRANDING, **values}.items():
        monkeypatch.setattr(f"app.core.config.settings.{name}", value)


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.setattr("app.services.usage_report.mailer.settings.portal_url", "https://portal.gov.in/")
    monkeypatch.setattr("app.services.usage_report.mailer.settings.usage_report_sender_name", None)
    set_branding(monkeypatch)


class TestBrandingFromSettings:
    """No product name in code: subject, title, team and file name come from
    USAGE_REPORT_* settings, falling back to PLATFORM_NAME."""

    def test_configured_values_are_used_everywhere(self, portal, monkeypatch):
        from app.services.usage_report.pdf import report_context

        set_branding(monkeypatch, usage_report_subject_prefix="Programme X", usage_report_title="X Usage report",
                     usage_report_team_name="X Team", usage_report_filename_prefix="X_Report")
        msg = mailer.render_email(_full_data(), "v@x.gov.in")
        assert msg.subject == "Programme X – Monthly programme report – September 2026"
        assert "Please find attached the X Usage report for September 2026." in msg.text_body
        assert "X Team" in msg.text_body and "X_Report_2026-09.pdf" in msg.text_body
        assert mailer.attachment_name(_full_data()) == "X_Report_2026-09.pdf"
        assert report_context(_full_data())["report_title"] == "X Usage report"

    def test_blank_values_fall_back_to_platform_name(self, portal, monkeypatch):
        # The original mismatch: header said PLATFORM_NAME ("AI4Inclusion"), body a
        # baked-in "AI4I Orchestrate". Unset, everything now follows PLATFORM_NAME.
        monkeypatch.setattr("app.core.config.settings.platform_name", "AI4Inclusion")
        set_branding(monkeypatch, usage_report_subject_prefix=None, usage_report_title="  ",
                     usage_report_team_name=None, usage_report_filename_prefix=None)
        msg = mailer.render_email(_full_data(), "v@x.gov.in")
        assert msg.subject == "AI4Inclusion – Monthly programme report – September 2026"
        assert "the AI4Inclusion Adoption report for" in msg.text_body
        assert "AI4Inclusion Support Team" in msg.text_body
        assert mailer.attachment_name(_full_data()) == "AI4Inclusion_Programme-Report_2026-09.pdf"
        for body in (msg.text_body, msg.html_body):
            assert "AI4I Orchestrate" not in body and "AI Switch" not in body

    @pytest.mark.parametrize("prefix,expected", [
        ("Min. of Agri/Health: 2026 ", "Min.-of-AgriHealth-2026"),
        ("../../etc/passwd", "etcpasswd"),       # no path separators survive
        ("  ///  ", "Usage-Report"),             # nothing usable left
    ])
    def test_filename_prefix_is_made_safe(self, monkeypatch, prefix, expected):
        monkeypatch.setattr("app.core.config.settings.usage_report_filename_prefix", prefix)
        from app.core.config import settings
        assert settings.get_usage_report_filename_prefix() == expected

    @pytest.mark.parametrize("field", ["usage_report_subject_prefix", "usage_report_title",
                                       "usage_report_team_name", "usage_report_sender_name"])
    def test_line_breaks_are_rejected_at_startup(self, field):
        # A line break in the subject would inject email headers (and make every send fail).
        from pydantic import ValidationError

        from app.core.config import CoreSettings
        with pytest.raises(ValidationError, match="line breaks"):
            CoreSettings(**{field: "AI Switch\r\nBcc: attacker@example.com"})


class TestRenderEmail:
    def test_subject_and_summary_use_real_figures(self, portal):
        msg = mailer.render_email(_full_data(), "viewer@x.gov.in")
        assert msg.subject == "AI Switch – Monthly programme report – September 2026"
        lines = mailer.summary_lines(_full_data())
        assert lines == [
            "Platform health: availability 99.95% (-0.03 pp vs August), average latency 640 ms, "
            "error rate 0.4%, fallback rate 2.1%.",
            "Model portfolio: 42 Models; 31 were used in September.",
            "Adoption: 26 of 36 Institutions were live (+3 vs August). 18.40M requests were served (+17.9%).",
        ]
        for body in (msg.html_body, msg.text_body):
            assert "AI4I-Orchestrate_Programme-Report_India-AI-Mission_2026-09.pdf" in body
            assert "https://portal.gov.in/" in body
        assert 'href="https://portal.gov.in/"' in msg.html_body
        assert "Portal</a> for more details." in msg.html_body

    def test_no_untracked_or_dummy_figures_in_the_email(self, portal):
        # Providers, financial-year totals and the budget line are not tracked,
        # so they must not appear with made-up values (the sample report's
        # 99.6% availability among them: availability is the real 99.95%).
        msg = mailer.render_email(_full_data(), "viewer@x.gov.in")
        for body in (msg.html_body, msg.text_body):
            for dummy in ("providers", "financial year", "Budget:",
                          "99.6%", "62.4M", "43%", "₹21.5 Cr", "₹50 Cr"):
                assert dummy not in body, dummy
            assert "availability 99.95%" in body

    def test_failed_figures_show_na_and_drop_the_comparison(self, portal):
        lines = mailer.summary_lines(ReportData(period=SEP, generated_at=AFTER_SEP))
        assert lines[0] == (
            "Platform health: availability Not available, average latency Not available, "
            "error rate Not available, fallback rate Not available."
        )
        assert lines[1] == "Model portfolio: Not available."
        assert lines[2] == "Adoption: Live Institutions: Not available. Requests served: Not available."
        assert " vs " not in lines[2]

    def test_sender_name_is_escaped_in_html(self, portal, monkeypatch):
        monkeypatch.setattr("app.services.usage_report.mailer.settings.usage_report_sender_name",
                            "<script>x</script>")
        msg = mailer.render_email(_full_data(), "viewer@x.gov.in")
        assert "<script>" not in msg.html_body and "&lt;script&gt;" in msg.html_body


def _email_cfg(**kw) -> EmailSettings:
    base = dict(email_provider="smtp", email_from="noreply@x.gov.in", email_from_name="AI4I",
                smtp_host="smtp.x.gov.in", environment="production")
    base.update(kw)
    return EmailSettings(_env_file=None, **base)


class TestRenderedOnce:
    @pytest.mark.asyncio
    async def test_the_template_is_rendered_once_for_any_number_of_recipients(self, portal, monkeypatch):
        # Before: rendered once per recipient although the template never uses the
        # address — 50 Usage Viewers meant 50 identical renderings.
        calls = []
        real = mailer._renderer.render
        monkeypatch.setattr(mailer._renderer, "render", lambda *a, **k: calls.append(1) or real(*a, **k))
        sent_to = []

        async def send(mime, cfg):
            sent_to.append(mime["To"])

        recipients = ["a@x.gov.in", "b@x.gov.in", "c@x.gov.in"]
        sent, failed = await mailer.deliver(_full_data(), b"%PDF", recipients, _email_cfg(), send=send)
        assert len(calls) == 1
        assert sent == recipients and sent_to == recipients and failed == {}


class TestReportMime:
    def test_pdf_is_attached_alongside_html_and_text(self, portal):
        msg = mailer.render_email(_full_data(), "viewer@x.gov.in")
        mime = mailer.build_report_mime(msg, b"%PDF-1.4 test", "report.pdf", _email_cfg())
        parsed = email.message_from_bytes(mime.as_bytes())
        assert parsed.get_content_type() == "multipart/mixed"
        assert parsed["To"] == "viewer@x.gov.in"
        types = [p.get_content_type() for p in parsed.walk()]
        assert "text/plain" in types and "text/html" in types and "application/pdf" in types
        pdf_part = next(p for p in parsed.walk() if p.get_content_type() == "application/pdf")
        assert pdf_part.get_filename() == "report.pdf"
        assert pdf_part.get_payload(decode=True) == b"%PDF-1.4 test"

    @pytest.mark.asyncio
    async def test_unconfigured_smtp_raises_instead_of_pretending_to_send(self):
        with pytest.raises(EmailDeliveryError, match="SMTP is not configured"):
            await mailer.send_report_mime(MagicMock(), _email_cfg(smtp_host=None, environment="development"))
        with pytest.raises(EmailDeliveryError):
            await mailer.send_report_mime(MagicMock(), _email_cfg(email_provider="console"))


class TestDeliver:
    @pytest.mark.asyncio
    async def test_one_email_per_recipient_and_a_failure_does_not_stop_the_rest(self, portal):
        seen = []

        async def send(mime, cfg):
            seen.append(mime["To"])
            if mime["To"] == "b@x.gov.in":
                raise EmailDeliveryError("relay refused")

        sent, failed = await mailer.deliver(
            _full_data(), b"%PDF", ["a@x.gov.in", "b@x.gov.in", "c@x.gov.in"], _email_cfg(), send=send
        )
        assert seen == ["a@x.gov.in", "b@x.gov.in", "c@x.gov.in"]  # never more than one To
        assert sent == ["a@x.gov.in", "c@x.gov.in"] and list(failed) == ["b@x.gov.in"]
        assert "relay refused" in failed["b@x.gov.in"]

    @pytest.mark.asyncio
    async def test_header_injection_in_to_fails_that_recipient_only(self, portal):
        send = AsyncMock()
        sent, failed = await mailer.deliver(
            _full_data(), b"%PDF", ["a@x.gov.in\r\nBcc: evil@x.com", "c@x.gov.in"], _email_cfg(), send=send
        )
        assert sent == ["c@x.gov.in"] and len(failed) == 1
        assert send.await_count == 1


# ── PDF (HTML template → WeasyPrint) ─────────────────────────────────────────


def _weasyprint():
    """WeasyPrint needs Pango at runtime (installed in the service image)."""
    try:
        import weasyprint
    except (ImportError, OSError) as exc:  # OSError: Pango missing
        pytest.skip(f"WeasyPrint unavailable: {exc}")
    return weasyprint


def _pages(html: str) -> int:
    return len(_weasyprint().HTML(string=html).render().pages)


class TestReportHtml:
    def test_real_values_and_placeholders(self):
        html = render_report_html(_full_data())
        for real in ('September 2026 <span class="nowrap">(Monthly)</span></h1>', "42", "31 active", "11 inactive",
                     "36 total", "+2 new", "72% active", "84 total", "73% active", "18.40M", "+17.9%</span> vs August",
                     "Avg daily inferences", "613.33K", "Per day in this period", "6.10M", "₹500", "₹285",
                     '₹6.30<span class="unit"> Cr</span>', '₹21.00<span class="unit"> L/day</span>',
                     "Ministry A", "IndicTrans2", "Models by task type", "Top 5 institutions by spend",
                     "% of period spend", "Current budget status", "Spending activity", "Spent to date",
                     "Budget exhausted", "Nearing limit (80%–&lt;100%)", "Daily burn rate",
                     "Trailing 24 hours · as of 1 Oct 00:00 IST", "Report period: 1–30 Sep 2026", "In September"):
            assert real in html, real
        # Providers are not tracked, so not shown; nor is the untracked FY allocation.
        assert "Providers" not in html
        assert "Financial year" not in html

    def test_budget_status_is_kept_apart_from_period_spend(self):
        # AI4IDS-3683: period spend sat between Allocated and Remaining, so
        # Allocated − Spent didn't give Remaining. Balances now stand alone
        # (with spend to date), and period spend sits under Spending activity.
        html = render_report_html(_full_data())
        status, activity = html.split("Current budget status")[1].split("Spending activity")
        for balance in ("Allocated", "Spent to date", "Remaining"):
            assert balance in status
            assert balance not in activity
        assert "Spend in period" in activity
        assert "Spend in period" not in status
        b = report_context(_full_data())["budget"]
        assert [(c["label"], c["value"]) for c in b["status_cards"]] == [
            ("Allocated", "₹500"), ("Spent to date", "₹215"), ("Remaining", "₹285")]
        assert b["status_as_of"] == "As of 13 Oct 14:30 IST"   # balances are read as the report is generated
        assert (b["exhausted"], b["nearing"]) == ({"count": "2", "unit": "institutions"},
                                                  {"count": "3", "unit": "institutions"})

    def test_one_institution_is_singular(self):
        d = _full_data()
        d.budget = BudgetSummary(Decimal(500), Decimal(215), Decimal(285), 1, 0, 80)
        b = report_context(d)["budget"]
        assert (b["exhausted"], b["nearing"]) == ({"count": "1", "unit": "institution"},
                                                  {"count": "0", "unit": "institutions"})

    def test_top_spend_percentage_is_the_share_of_period_spend_and_bars_follow_the_top_spender(self):
        d = _full_data()
        d.top_by_spend = [InstitutionSpend("A", Decimal(3850), 20.9), InstitutionSpend("B", Decimal(1925), 10.45)]
        top = report_context(d)["budget"]["top_spend"]
        assert [(s["spent"], s["share"], s["width"]) for s in top] == [("₹3,850", "21%", 100.0),
                                                                     ("₹1,925", "10%", 50.0)]

    def test_sections_are_unnumbered_and_platform_health_comes_first(self):
        import re

        html = render_report_html(_full_data())
        assert re.findall(r"<h2>(.*?)</h2>", html) == [
            "Platform Health", "Model Portfolio", "Adoption Ratio", "Budget Utilisation",
        ]
        cards = report_context(_full_data())["health"]["cards"]
        assert [(c["label"], c["value"], c["change"]) for c in cards] == [
            ("Availability", "99.95%", "-0.03 pp"), ("Avg latency", "640 ms", None),
            ("Error rate", "0.4%", None), ("Fallback rate", "2.1%", None),
        ]
        assert '-0.03 pp</span> vs August' in html
        assert "P95" not in html
        assert "recorded from" not in html   # recorded for the whole period

    def test_legends_give_every_count(self):
        html = render_report_html(_full_data())
        for item in ('<span class="seg-active">26 active</span>',
                     '<span class="seg-other">4 not active this period</span>',
                     '<span class="seg-dormant">6 dormant</span>',
                     '<span class="seg-active">61 active</span>', '<span class="seg-other">23 inactive</span>'):
            assert item in html, item
        assert "2+ periods" not in html

    def test_untrusted_names_are_escaped(self):
        # An institution can be named by an admin; the name must stay text, not markup.
        d = _full_data()
        d.top_institutions = [RankedInstitution('<img src="file:///etc/passwd">', 50.0, ["NMT"])]
        html = render_report_html(d)
        assert '<img src="file:///etc/passwd">' not in html
        assert "&lt;img src=&#34;file:///etc/passwd&#34;&gt;" in html

    def test_unloaded_report_says_not_available(self):
        d = ReportData(period=SEP, generated_at=AFTER_SEP)
        d.failed = ["model_usage", "institution_usage", "budget"]
        html = render_report_html(d)
        for message in ("No model traffic", "No institution traffic", "No spend"):
            assert message not in html, message
        assert "N/A" not in html
        assert "Usage not recorded for this period" in html
        ctx = report_context(d)
        assert ctx["models"]["top_empty"] == ctx["adoption"]["top_empty"] == "Not available"
        assert ctx["budget"]["top_spend_empty"] == "Not available"
        b = ctx["budget"]
        assert [c["value"] for c in b["status_cards"]] == ["Not available"] * 3
        shown = [b["exhausted"]["count"], b["nearing"]["count"], b["burn"]["value"], b["period_spend"]["value"]]
        assert shown == ["Not available"] * 4
        # Not "Not available institutions".
        assert "Not available</span> institution" not in html

    @staticmethod
    def _quiet_period() -> ReportData:
        """Everything loaded, nothing happened: no requests, no spend."""
        d = ReportData(period=ReportPeriod.days("7d", date(2026, 10, 19), date(2026, 10, 25)),
                       generated_at=datetime(2026, 10, 27, tzinfo=UTC))
        d.total_requests, d.prev_total_requests = 0, 0
        d.total_models, d.active_models = 50, 0
        d.total_institutions, d.active_institutions, d.prev_active_institutions = 140, 0, 0
        d.dormant_institutions, d.new_institutions = 112, 0
        d.total_applications, d.active_applications = 2_170, 0
        d.budget = BudgetSummary(Decimal("712000000"), Decimal(3_000_000), Decimal("709000000"), 8, 2, 80)
        d.period_spend = PeriodSpend(Decimal(0), None)
        d.trailing_spend = PeriodSpend(Decimal(0), None)
        return d

    def test_quiet_period_shows_zeros_and_no_activity_messages(self):
        d = self._quiet_period()
        html = render_report_html(d)
        assert '19–25 Oct 2026 <span class="nowrap">(Weekly)</span></h1>' in html
        for message in ("No model traffic in this period", "No institution traffic in this period",
                        "No spend in this period"):
            assert html.count(message) == 1, message
        ctx = report_context(d)
        a, b = ctx["adoption"], ctx["budget"]
        assert (a["requests"], a["avg_daily"], a["requests_change"]) == ("0", "0", None)
        assert (a["institutions_active_pct"], a["applications_active_pct"]) == ("0% active", "0% active")
        # Lakh/Crore and /day are set as a smaller unit beside the amount.
        assert [(c["value"], c["unit"]) for c in b["status_cards"]] == [
            ("₹71.20", " Cr"), ("₹30.00", " L"), ("₹70.90", " Cr")]
        assert [(c["value"], c["unit"]) for c in (b["period_spend"], b["burn"])] == [("₹0", ""), ("₹0", "/day")]
        assert (b["used_pct"], b["remaining_pct"], b["exhausted"]["count"], b["nearing"]["count"]) == (
            "<1%", ">99%", "8", "2")
        # Bars: the 0 active segments are not drawn; the rest fill the bar by count.
        assert [(s["css"], s["count"], s["width"]) for s in a["institution_segments"]] == [
            ("seg-other", "28", 20.0), ("seg-dormant", "112", 80.0)]
        assert [(s["css"], s["count"], s["width"]) for s in a["application_segments"]] == [
            ("seg-other", "2.17K", 100.0)]
        assert ctx["models"]["active_width"] == 0.0

    def test_rates_with_nothing_to_divide_by_are_a_dash(self):
        d = self._quiet_period()
        d.total_applications = d.active_applications = 0
        d.budget = BudgetSummary(Decimal(0), Decimal(0), Decimal(0), 0, 0, 80)
        ctx = report_context(d)
        assert ctx["adoption"]["applications_active_pct"] == "Active: —"
        b = ctx["budget"]
        assert (b["used_pct"], b["remaining_pct"], b["used_width"]) == ("—", "—", None)

    def test_sub_day_period_has_no_avg_daily_inferences_but_has_a_burn_rate(self):
        # Dividing a 30-minute block's requests by one day would just repeat its
        # total; the burn rate is trailing-24-hour spend, so it is shown (AI4IDS-3683).
        from app.services.usage_report import pdf as pdf_module

        d = self._quiet_period()
        d.period = ReportPeriod.containing("30m", datetime(2026, 10, 27, 17, 30, tzinfo=UTC))
        d.total_requests = 10
        d.period_spend = PeriodSpend(Decimal(696), None)
        d.trailing_spend = PeriodSpend(Decimal(824_000), None)
        # The sections directly: a sub-day date_span uses %-d, which Windows' strftime rejects.
        adoption = pdf_module._adoption(d)
        assert (adoption["avg_daily"], adoption["avg_daily_note"], adoption["avg_daily_muted"]) == (
            "—", "Not calculated for periods under a day", True)
        b = pdf_module._budget(d)
        assert (b["period_spend"]["value"], b["period_spend"]["note"]) == ("₹696", "In this period")
        burn = b["burn"]
        assert (burn["value"], burn["unit"], burn["note"], burn["muted"]) == (
            "₹8.24", " L/day", "Trailing 24 hours · as of 27 Oct 23:30 IST", False)

    def test_burn_rate_without_usage_in_the_last_24_hours_is_not_available(self):
        d = self._quiet_period()
        d.trailing_spend = None
        assert report_context(d)["budget"]["burn"]["value"] == "Not available"

    def test_models_by_task_type_is_a_four_column_table(self):
        d = _full_data()
        d.models_by_task = {"LLM": 32, "NMT": 8, "ASR": 2, "TTS": 1, "OCR": 1}
        html = render_report_html(d)
        assert html.count('<div class="item">') == 5
        grid = html.split('<div class="grid">')[1].split('<div class="caption">')[0].split("Adoption Ratio")[0]
        rows = grid.split('<div class="tr">')[1:]
        assert [r.count('<div class="item">') for r in rows] == [4, 1]
        assert '<span class="n clip">LLM</span><span class="c">32</span>' in rows[0]

    def test_bars_match_the_values_beside_them(self):
        d = _full_data()
        d.top_models = [RankedModel("A", "NMT", 22.0), RankedModel("B", "ASR", 0.4)]
        d.top_institutions = [RankedInstitution("X", 24.0, ["NMT"])]
        ctx = report_context(d)
        assert [(m["share"], m["width"]) for m in ctx["models"]["top"]] == [("22%", 22.0), ("<1%", 0.4)]
        assert [(i["share"], i["width"]) for i in ctx["adoption"]["top_institutions"]] == [("24%", 24.0)]
        # Task bars: each task's share of all requests (6.1M + 4.4M).
        assert [t["width"] for t in ctx["adoption"]["tasks"]] == [58.1, 41.9]

    def test_narrow_segments_drop_their_label_but_keep_the_legend(self):
        d = _full_data()
        d.active_institutions, d.dormant_institutions, d.total_institutions = 1, 0, 100
        a = report_context(d)["adoption"]
        assert a["institution_segments"][0] == {"count": "", "css": "seg-active", "width": 1.0}
        assert a["institution_legend"][0]["text"] == "1 active"

    @pytest.mark.parametrize("active,total,width", [(10, 10, 100.0), (0, 10, 0.0), (1, 1000, 0.1)])
    def test_donut_width_edges(self, active, total, width):
        d = _full_data()
        d.active_models, d.total_models = active, total
        assert report_context(d)["models"]["active_width"] == width

    def test_bar_widths_are_clamped(self):
        d = _full_data()
        d.budget = BudgetSummary(Decimal(1), Decimal(5), Decimal(-4), 1, 0, 80)
        ctx = report_context(d)
        assert ctx["budget"]["used_width"] == 100.0


class TestThresholdsHaveOneSource:
    @pytest.mark.asyncio
    async def test_changing_the_nearing_limit_changes_counts_and_pdf_together(self, retention_90d, repo):
        # The configured threshold drives both the count and the PDF label.
        repo.nearing_pct = 70
        repo.budgets = {"1": _budget_ns(100, 75)}
        auth = _FakeAuthDB(tenants=TestCollector.TENANTS, budget_tenants=[("1", "Inst 1")])
        d = await UsageReportCollector(_fake_metering(), auth, AsyncMock()).collect(SEP, now=AFTER_SEP)
        assert d.budget.nearing_limit == 1
        budget = report_context(d)["budget"]
        assert budget["nearing_range"] == "70%–<100%"
        assert "Nearing limit (70%–&lt;100%)" in render_report_html(d)

    def test_no_range_when_budget_figures_failed(self):
        d = _full_data()
        d.budget = None
        assert report_context(d)["budget"]["nearing_range"] is None
        assert "Nearing limit</div>" in render_report_html(d)


class TestReportPdf:
    def test_full_report_is_one_a4_page(self):
        _weasyprint()
        pdf = render_report_pdf(_full_data())
        assert pdf.startswith(b"%PDF")
        assert _pages(render_report_html(_full_data())) == 1

    @staticmethod
    def _worst_case() -> ReportData:
        d = _full_data()
        d.top_models = [RankedModel("M" * 200, "Transliteration", 20.0)] * 5
        d.top_institutions = [RankedInstitution("I" * 300, 20.0, ["Speaker Diarization", "NMT"])] * 5
        d.requests_by_task = [(f"Task {i}", 10**9 - i) for i in range(20)]
        # Every registered task type (3 rows of 4): with only the two above, a
        # layout that overflowed a real month still passed.
        d.models_by_task = {f"Audio Language Detection {i}": 10**6 for i in range(12)}
        d.budget = BudgetSummary(Decimal(10**15), Decimal(10**15), Decimal(0), 99, 99, 80)
        d.top_by_spend = [InstitutionSpend("S" * 300, Decimal(10**15), 100.0)] * 5
        return d

    def test_worst_case_content_still_fits_one_page(self):
        assert _pages(render_report_html(self._worst_case())) == 1

    def test_worst_case_with_the_recorded_from_caption_still_fits_one_page(self):
        d = self._worst_case()
        d.platform_health = PlatformHealth(1000, 4, datetime(2026, 9, 20, 6, tzinfo=UTC), 400, 20, 4055.4)
        assert _pages(render_report_html(d)) == 1

    def test_long_names_do_not_push_percentages_off_the_page(self):
        # Without min-width: 0 on flex items, a 300-character institution name
        # widens its panel and the % column lands past the page edge (~1600px).
        from weasyprint.formatting_structure import boxes

        page = _weasyprint().HTML(string=render_report_html(self._worst_case())).render().pages[0]
        content_right = page.width - 12 * 96 / 25.4 + 1  # 12mm right margin, in CSS px
        pct_right = max(
            b.position_x + b.width for b in page._page_box.descendants()
            if isinstance(b, boxes.TextBox) and b.text.strip().endswith("%")
        )
        assert pct_right <= content_right

    def test_local_files_are_not_fetched(self, monkeypatch, tmp_path):
        # A template (or a future edit to it) referencing a local file must not
        # embed it: the renderer only allows data: URIs.
        from app.services.usage_report import pdf as pdf_module

        weasyprint = _weasyprint()
        png = tmp_path / "secret.png"
        png.write_bytes(bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
            "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
        ))
        html = f'<p>x</p><img src="file://{png}">'
        unrestricted = weasyprint.HTML(string=html).write_pdf()
        assert b"/Image" in unrestricted  # control: the image does load without the restriction
        monkeypatch.setattr(pdf_module, "render_report_html", lambda data: html)
        assert b"/Image" not in pdf_module.render_report_pdf(_full_data())


# ── script ───────────────────────────────────────────────────────────────────


class TestSendScript:
    @pytest.fixture
    def wired(self, monkeypatch):
        """The script's run() with every external dependency stubbed."""
        from ai4i_core import pii_crypto

        import app.core.database as database
        from app.scripts import send_usage_report as script

        monkeypatch.setattr("app.core.config.settings.prometheus_url", "http://prom:9090")
        prom_query = AsyncMock(return_value=[{"value": [0, "1"]}])
        monkeypatch.setattr("app.utils.prometheus_client.PrometheusClient.query", prom_query)
        monkeypatch.setattr(pii_crypto, "configure_key", lambda key: None)
        monkeypatch.setattr(pii_crypto, "validate_key", lambda: None)
        # conftest stubs app.core.database without these, so add them (raising=False).
        monkeypatch.setattr(database, "init_database", AsyncMock(), raising=False)
        monkeypatch.setattr(database, "close_database", AsyncMock(), raising=False)
        monkeypatch.setattr(database, "init_auth_database", lambda: None, raising=False)
        monkeypatch.setattr(database, "close_auth_database", AsyncMock(), raising=False)

        class _Session:
            async def __aenter__(self):
                return AsyncMock()

            async def __aexit__(self, *exc):
                return False

        monkeypatch.setattr(database, "get_auth_session_factory", lambda: _Session, raising=False)
        monkeypatch.setattr(database, "get_primary_session_factory", lambda: _Session, raising=False)
        state = SimpleNamespace(data=_full_data(), deliver=AsyncMock(return_value=(["v@x.gov.in"], {})),
                                prom_query=prom_query)
        monkeypatch.setattr(
            "app.services.usage_report.collector.UsageReportCollector.collect",
            AsyncMock(side_effect=lambda period: state.data),
        )
        monkeypatch.setattr("app.services.usage_report.recipients.usage_viewer_emails",
                            AsyncMock(return_value=["v@x.gov.in"]))
        monkeypatch.setattr("app.services.usage_report.mailer.deliver", state.deliver)
        monkeypatch.setattr("app.services.usage_report.mailer.email_settings", lambda: _email_cfg())
        set_branding(monkeypatch)
        return script, state

    @pytest.mark.asyncio
    async def test_sends_to_usage_viewers(self, wired):
        script, state = wired
        assert await script.run(script._parse_args(["--period", "2026-09"])) == script.EXIT_OK
        args = state.deliver.call_args.args
        assert args[2] == ["v@x.gov.in"] and args[1].startswith(b"%PDF")

    @pytest.mark.asyncio
    async def test_partial_figures_send_nothing_unless_allowed(self, wired):
        script, state = wired
        state.data.failed = ["total_requests"]
        assert await script.run(script._parse_args(["--period", "2026-09"])) == script.EXIT_FAILED
        state.deliver.assert_not_awaited()
        assert await script.run(script._parse_args(["--period", "2026-09", "--allow-partial"])) == script.EXIT_OK
        state.deliver.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_to_overrides_recipients(self, wired):
        script, state = wired
        await script.run(script._parse_args(["--period", "2026-09", "--to", "me@x.gov.in"]))
        assert state.deliver.call_args.args[2] == ["me@x.gov.in"]

    @pytest.mark.asyncio
    async def test_dry_run_writes_files_and_sends_nothing(self, wired, tmp_path):
        script, state = wired
        code = await script.run(script._parse_args(["--period", "2026-09", "--dry-run", "--out-dir", str(tmp_path)]))
        assert code == script.EXIT_OK
        state.deliver.assert_not_awaited()
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            "AI4I-Orchestrate_Programme-Report_India-AI-Mission_2026-09.pdf",
            "usage-report-2026-09.html", "usage-report-2026-09.txt",
        ]

    @pytest.mark.asyncio
    async def test_partial_send_exits_non_zero(self, wired):
        script, state = wired
        state.deliver.return_value = (["a@x.gov.in"], {"b@x.gov.in": "relay refused"})
        assert await script.run(script._parse_args(["--period", "2026-09"])) == script.EXIT_FAILED

    @pytest.mark.asyncio
    async def test_unreachable_prometheus_fails_once_and_sends_nothing(self, wired):
        script, state = wired
        state.prom_query.side_effect = RuntimeError("connection refused")
        assert await script.run(script._parse_args(["--period", "2026-09"])) == script.EXIT_FAILED
        state.deliver.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status,failed,code", [
        ("done", [], 0), ("nothing_due", [], 0), ("busy", [], 0),
        ("done", ["u2"], 1), ("not_ready", [], 1), ("no_recipients", [], 1),
    ])
    async def test_scheduled_runs_the_scheduler_and_maps_its_outcome(self, wired, monkeypatch, status, failed, code):
        from app.services.usage_report import scheduler

        script, state = wired
        run = AsyncMock(return_value=scheduler.RunResult(status, "weekly", "p", [], failed))
        monkeypatch.setattr(scheduler, "run_scheduled_report", run)
        assert await script.run(script._parse_args(["--scheduled", "--frequency", "weekly"])) == code
        assert run.await_args.args[0] == "weekly"
        state.deliver.assert_not_awaited()  # the manual path is not used

    @pytest.mark.asyncio
    async def test_scheduled_rejects_manual_options(self, wired):
        script, state = wired
        assert await script.run(script._parse_args(["--scheduled", "--to", "me@x.gov.in"])) == script.EXIT_USAGE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("missing", ["prometheus", "auth_db"])
    async def test_missing_configuration_fails_the_same_way_in_both_paths(self, wired, monkeypatch, missing):
        # One check (report_sources) now serves the manual and the scheduled path.
        import app.core.database as database
        from app.services.usage_report import scheduler

        script, state = wired
        if missing == "prometheus":
            monkeypatch.setattr("app.core.config.settings.prometheus_url", None)
        else:
            monkeypatch.setattr(database, "get_auth_session_factory", lambda: None, raising=False)
        assert await script.run(script._parse_args(["--period", "2026-09"])) == script.EXIT_FAILED
        state.deliver.assert_not_awaited()

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def lock(engine):
            yield True
        monkeypatch.setattr("app.services.usage_report.send_log.report_lock", lock)
        monkeypatch.setattr(database, "get_engine", lambda: None, raising=False)
        with pytest.raises(RuntimeError, match="PROMETHEUS_URL" if missing == "prometheus" else "AUTH_DB_NAME"):
            await scheduler.run_scheduled_report("monthly", http_client=None)

    @pytest.mark.asyncio
    async def test_bad_period_is_a_usage_error(self, wired):
        script, state = wired
        assert await script.run(script._parse_args(["--period", "Sept"])) == script.EXIT_USAGE
        state.deliver.assert_not_awaited()


# ── platform health ──────────────────────────────────────────────────────────


class TestPlatformHealth:
    def _collector(self):
        auth = _FakeAuthDB(tenants=TestCollector.TENANTS, budget_tenants=[("1", "Ministry A")])
        return UsageReportCollector(_fake_metering(), auth, AsyncMock())

    def test_figures_are_one_decimal_and_whole_ms(self):
        v = fmt.platform_health(PlatformHealth(3, 1, SEP_START, 3, 2, 4055.4))
        assert v == {"avg_latency": "4,055 ms", "error_rate": "33.3%", "fallback_rate": "66.7%"}

    def test_no_requests_is_a_dash(self):
        v = fmt.platform_health(PlatformHealth(0, 0, SEP_START, 0, 0, None))
        assert v == {"avg_latency": "—", "error_rate": "—", "fallback_rate": "—"}

    def test_response_times_not_recorded_are_not_available(self):
        v = fmt.platform_health(PlatformHealth(1000, 4))
        assert (v["avg_latency"], v["fallback_rate"], v["error_rate"]) == ("Not available", "Not available", "0.4%")

    def test_unloaded_health_is_not_available(self):
        assert set(fmt.platform_health(None).values()) == {"Not available"}

    @pytest.mark.parametrize("value,shown", [
        (99.951, "99.95%"), (99.959, "99.95%"), (99.996, "99.99%"),  # rounded down: never a false 100%
        (100.0, "100.00%"), (0.0, "0.00%"), (99.5, "99.50%"), (None, "Not available"),
    ])
    def test_availability_is_two_decimals_rounded_down(self, value, shown):
        assert fmt.availability(value) == shown

    @pytest.mark.parametrize("value,shown", [
        (0.05, "+0.05 pp"), (-1.2, "-1.20 pp"), (0.0, "0.00 pp"), (None, "—"),
    ])
    def test_availability_change_is_in_percentage_points(self, value, shown):
        assert fmt.signed_points(value) == shown

    def test_change_is_between_the_figures_as_shown(self):
        d = ReportData(period=SEP, generated_at=AFTER_SEP)
        d.availability_pct, d.prev_availability_pct = 99.959, 99.901   # shown 99.95% and 99.90%
        assert d.availability_change == 0.05
        d.prev_availability_pct = None
        assert d.availability_change is None

    @pytest.mark.asyncio
    async def test_availability_reads_the_configured_deployments(self, retention_90d, repo, monkeypatch):
        monkeypatch.setattr("app.core.config.settings.usage_report_availability_deployments",
                            " inference-service , api-gateway ,")
        monkeypatch.setattr("app.core.config.settings.usage_report_availability_namespace", " staging ")
        metering = _fake_metering()
        await UsageReportCollector(metering, _FakeAuthDB(tenants=TestCollector.TENANTS), AsyncMock()).collect(
            SEP, now=AFTER_SEP
        )
        rng, deployments, namespace = metering.availability_pct.call_args_list[0].args
        assert (rng.start, rng.end, deployments, namespace) == (
            SEP_START, SEP_END, ["inference-service", "api-gateway"], "staging"
        )

    @pytest.mark.asyncio
    async def test_no_namespace_configured_fails_the_figure(self, retention_90d, repo, monkeypatch):
        monkeypatch.setattr("app.core.config.settings.usage_report_availability_namespace", None)
        metering = _fake_metering()
        d = await UsageReportCollector(metering, _FakeAuthDB(tenants=TestCollector.TENANTS), AsyncMock()).collect(
            SEP, now=AFTER_SEP
        )
        assert "availability" in d.failed and d.availability_pct is None
        metering.availability_pct.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_readiness_samples_in_the_period_fails_the_figure(self, retention_90d, repo):
        # A wrong service name must be flagged, not mailed as "Not available".
        metering = _fake_metering(availability_pct=AsyncMock(return_value=None))
        d = await UsageReportCollector(metering, _FakeAuthDB(tenants=TestCollector.TENANTS), AsyncMock()).collect(
            SEP, now=AFTER_SEP
        )
        assert "availability" in d.failed and d.availability_pct is None
        assert metering.availability_pct.await_count == 1   # no comparison without a figure

    @pytest.mark.asyncio
    async def test_previous_period_not_scraped_just_drops_the_comparison(self, retention_90d, repo):
        metering = _fake_metering(availability_pct=AsyncMock(
            side_effect=lambda rng, deployments, namespace: 99.9 if rng.start == SEP_START else None
        ))
        d = await UsageReportCollector(metering, _FakeAuthDB(tenants=TestCollector.TENANTS), AsyncMock()).collect(
            SEP, now=AFTER_SEP
        )
        assert (d.availability_pct, d.prev_availability_pct, d.availability_change) == (99.9, None, None)
        assert not {"availability", "availability_vs_previous"} & set(d.failed)
        assert "pp" not in mailer.summary_lines(d)[0]

    @pytest.mark.asyncio
    async def test_previous_period_past_retention_is_not_queried(self, monkeypatch, repo):
        monkeypatch.setattr("app.utils.metering_promql_builder.retention_days", lambda: 60)
        metering = _fake_metering()
        d = await UsageReportCollector(metering, _FakeAuthDB(tenants=TestCollector.TENANTS), AsyncMock()).collect(
            SEP, now=AFTER_SEP
        )
        assert d.availability_pct == 99.951 and d.prev_availability_pct is None
        assert all(c.args[0].start == SEP_START for c in metering.availability_pct.call_args_list)

    @pytest.mark.asyncio
    async def test_requests_not_recorded_by_the_period_end_is_none_not_failed(self, retention_90d, repo):
        repo.request_rows_from = None
        d = await self._collector().collect(SEP, now=AFTER_SEP)
        assert d.platform_health is None and "platform_health" not in d.failed

    @pytest.mark.asyncio
    async def test_response_times_not_recorded_leave_latency_and_fallback_untracked(self, retention_90d, repo):
        repo.response_times_from = None
        h = (await self._collector().collect(SEP, now=AFTER_SEP)).platform_health
        assert (h.requests, h.server_errors, h.tracked_from, h.avg_latency_ms) == (1000, 4, None, None)

    @pytest.mark.asyncio
    async def test_recording_that_began_mid_period_covers_only_those_days(self, retention_90d, repo):
        since = datetime(2026, 9, 20, 6, 0, tzinfo=UTC)
        repo.response_times_from = since
        repo.totals[since] = (400, 20, 120_000, 400)   # requests from the 20th on
        h = (await self._collector().collect(SEP, now=AFTER_SEP)).platform_health
        assert (h.tracked_from, h.tracked_requests, h.fallbacks) == (since, 400, 20)
        assert h.avg_latency_ms == pytest.approx(300.0)        # of the 400 since the 20th
        assert h.fallback_rate_pct == pytest.approx(5.0)       # of the 400, not the month's 1000
        assert h.error_rate_pct == pytest.approx(0.4)          # still the whole month
        d = _full_data()
        d.platform_health = h
        assert report_context(d)["health"]["since"] == (
            "Average latency and fallback rate are recorded from 20 Sep 2026."
        )
        assert "recorded from 20 Sep 2026" in render_report_html(d)

    @pytest.mark.asyncio
    async def test_no_response_times_in_the_tracked_days_is_a_dash(self, retention_90d, repo):
        repo.totals[SEP_START] = (1000, 21, 0, 0)
        d = await self._collector().collect(SEP, now=AFTER_SEP)
        assert d.platform_health.avg_latency_ms is None
        assert fmt.platform_health(d.platform_health)["avg_latency"] == "—"

    @pytest.mark.asyncio
    async def test_a_failed_query_marks_health_failed_and_the_rest_still_load(self, retention_90d, repo):
        from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository

        MeteringUsageRepository.server_errors.side_effect = RuntimeError("db down")
        d = await self._collector().collect(SEP, now=AFTER_SEP)
        assert d.failed == ["platform_health"] and d.platform_health is None
        assert d.total_requests == 1000
