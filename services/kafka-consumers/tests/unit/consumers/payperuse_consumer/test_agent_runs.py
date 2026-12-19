"""Agent-run metering (agentic framework design §9).

LLM spans of a run carry its run/agent ids into usage_events.metadata; the
tool gateway's tool-call records are billed as inference type tool_call,
with no mm_services row. Nothing here needs a broker, database or Redis.
"""
from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest

from consumers.payperuse_consumer import handler as h
from consumers.payperuse_consumer._billing import BillingWriteResult, record_usage_event

from .test_billing import _SavepointDb, _usage_event
from .test_handler import TestBillUsageThreadsInferenceTypeId, TestRecordRequest

RUN_ATTRS = {
    "authType": "run",
    "ai4i.run_id": "run-1",
    "gen_ai.agent.id": "agent-1",
    "ai4i.agent_version_id": "agentver-1",
}
RUN_METADATA = {"run_id": "run-1", "agent_id": "agent-1", "agent_version_id": "agentver-1"}


class _Msg:
    def offset(self):
        return 0


def _prepare(monkeypatch, name: str, attributes: dict):
    message = {
        "name": name,
        "context": {"span_id": "0x00000000000000ab"},
        "end_time": 1_791_786_600_000_000_000,
        "attributes": {
            "tenantId": "12", "correlation_id": "corr-1", "api_key_id": "31", "tier_id": "tier-1",
            **attributes,
        },
    }

    async def _not_billed(*args):
        return False

    monkeypatch.setattr(h, "_get_billing_data", lambda msg: message)
    monkeypatch.setattr(h, "_is_already_billed", _not_billed)
    return asyncio.run(h._prepare_billing_context(_Msg()))


def _llm_span(**attrs):
    return {"service_id": "svc-llm", "input_tokens": 10, "output_tokens": 5, **attrs}


def _tool_call(**attrs):
    base = {
        **RUN_ATTRS,
        "task_type": "tool_call", "input_tokens": 1, "output_tokens": 0, "status": "error",
        "error_code": "UPSTREAM_TIMEOUT", "ai4i.tool_id": "tool-1", "ai4i.tool_version_id": "toolver-1",
        "gen_ai.tool.name": "get_usage", "gen_ai.tool.call.id": "call-1",
    }
    base.update(attrs)
    return {k: v for k, v in base.items() if v is not None}


class TestLlmSpansOfARun:
    def test_run_ids_go_to_metadata(self, monkeypatch):
        ctx = _prepare(monkeypatch, "ai-inference", _llm_span(**RUN_ATTRS))
        assert ctx.metadata == RUN_METADATA
        assert (ctx.tool_call, ctx.service_id, ctx.api_key_id) == (False, "svc-llm", 31)

    def test_run_ids_are_ignored_unless_auth_type_is_run(self, monkeypatch):
        ctx = _prepare(monkeypatch, "ai-inference", _llm_span(**{**RUN_ATTRS, "authType": "api_key"}))
        assert ctx.metadata is None

    def test_plain_api_key_span_has_no_metadata(self, monkeypatch):
        assert _prepare(monkeypatch, "ai-inference", _llm_span(authType="api_key")).metadata is None

    def test_run_without_an_api_key_is_not_billed(self, monkeypatch):
        # Started by a JWT user: billed like that user's own requests, i.e. not at all.
        assert _prepare(monkeypatch, "ai-inference", _llm_span(**RUN_ATTRS, api_key_id="")) is None

    def test_usage_row_carries_the_metadata(self, monkeypatch):
        helpers = TestBillUsageThreadsInferenceTypeId()
        captured = helpers._patch(monkeypatch, resolved_id=1, task_type="llm")
        asyncio.run(h._bill_usage(helpers._FakeDb(), helpers._ctx(metadata=RUN_METADATA)))
        assert captured["event"].metadata == RUN_METADATA

    def test_request_row_carries_the_metadata(self, monkeypatch):
        rr = TestRecordRequest()
        (event,) = rr._run(monkeypatch, rr._span(**RUN_ATTRS))["events"]
        assert event.metadata == RUN_METADATA
        assert rr._run(monkeypatch, rr._span(**RUN_ATTRS, api_key_id=None))["events"] == []


class TestToolCallContext:
    def test_tool_call_record_is_a_one_unit_context_without_a_service(self, monkeypatch):
        ctx = _prepare(monkeypatch, "tool-call", _tool_call())
        assert ctx.tool_call is True
        assert (ctx.service_id, ctx.input_tokens, ctx.total_tokens) == ("", 1.0, 1.0)
        assert (ctx.tenant_id, ctx.api_key_id, ctx.tier_id) == ("12", 31, "tier-1")
        assert ctx.metadata == {
            **RUN_METADATA, "tool_id": "tool-1", "tool_version_id": "toolver-1",
            "exposed_name": "get_usage", "status": "error", "error_code": "UPSTREAM_TIMEOUT",
        }

    def test_ok_call_has_no_error_code(self, monkeypatch):
        ctx = _prepare(monkeypatch, "tool-call", _tool_call(status="ok", error_code=None))
        assert ctx.metadata["status"] == "ok"
        assert "error_code" not in ctx.metadata

    @pytest.mark.parametrize("attrs", [{"authType": "api_key"}, {"authType": None}, {"api_key_id": ""}])
    def test_only_runs_started_from_an_api_key_are_billed(self, monkeypatch, attrs):
        assert _prepare(monkeypatch, "tool-call", _tool_call(**attrs)) is None

    def test_record_name_passes_the_span_filter(self):
        from consumers.payperuse_consumer._billing import _get_billing_data

        class _M(_Msg):
            def value(self):
                return json.dumps({"name": "tool-call"}).encode()

            def topic(self):
                return "t"

            def partition(self):
                return 0

        assert _get_billing_data(_M()) == {"name": "tool-call"}


class TestBillToolCall:
    helpers = TestBillUsageThreadsInferenceTypeId

    def _run(self, monkeypatch, *, rate=None, write=None, **ctx_overrides):
        helpers = self.helpers()
        captured = helpers._patch(monkeypatch, resolved_id=13)

        async def _no_service_pricing(db, service_id):
            raise AssertionError("tool calls are not priced from mm_services")

        monkeypatch.setattr(h, "get_service_pricing", _no_service_pricing)
        if rate is not None:
            monkeypatch.setenv("TOOL_CALL_UNIT_RATE", rate)
        h.cfg.get_settings.cache_clear()
        if write is not None:
            async def _write(db, **kwargs):
                captured.update(kwargs)
                return write
            monkeypatch.setattr(h, "deduct_balance_and_update_quota", _write)

        notified = []

        async def _notify(path, body):
            notified.append(path)

        monkeypatch.setattr(h, "_notify_auth", _notify)
        ctx = helpers._ctx(
            service_id="", input_tokens=1.0, total_tokens=1.0, api_key_id=31, tool_call=True,
            metadata={"run_id": "run-1", "tool_id": "tool-1"}, **ctx_overrides,
        )
        db = helpers._FakeDb()
        try:
            outcome = asyncio.run(h._bill_usage(db, ctx))
            if outcome is not None:
                asyncio.run(h._post_billing(
                    outcome.wallet_exhausted, outcome.quota_exhausted, ctx.tenant_id, ctx.api_key_id,
                    outcome.pricing.task_type,
                ))
        finally:
            h.cfg.get_settings.cache_clear()
        return captured, outcome, db, notified

    def test_default_price_zero_is_still_recorded_and_counted(self, monkeypatch):
        captured, outcome, db, _ = self._run(monkeypatch)
        assert outcome is not None
        assert outcome.cost == Decimal(0)
        assert captured["resolve_arg"] == "tool_call"
        assert (captured["units"], captured["cost"], captured["inference_type_id"]) == (Decimal("1.0"), 0, 13)
        event = captured["event"]
        assert (event.task_type, event.inference_type_id, event.service_id) == ("tool_call", 13, "")
        assert (event.total_units, event.input_units_cost, event.status_code) == (Decimal("1.0"), 0, None)
        assert event.metadata == {"run_id": "run-1", "tool_id": "tool-1"}
        assert db.commits == 1

    def test_configured_rate_is_charged(self, monkeypatch):
        captured, outcome, _, _ = self._run(monkeypatch, rate="0.25")
        assert outcome.cost == captured["cost"] == Decimal("0.25")
        assert captured["event"].input_units_cost == Decimal("0.25")

    def test_tier_without_tool_call_quota_fails_open(self, monkeypatch):
        write = BillingWriteResult(
            api_key_budget_used=Decimal(0), api_key_budget_snap=None, tier_id="tier-1",
            budget_exhausted=False, quota_recorded=False, quota_exhausted=True,
        )
        _, outcome, _, notified = self._run(monkeypatch, write=write)
        assert outcome.quota_exhausted is False
        assert notified == []

    def test_no_tier_fails_open(self, monkeypatch):
        write = BillingWriteResult(
            api_key_budget_used=Decimal(0), api_key_budget_snap=None, tier_id=None,
            budget_exhausted=False, quota_recorded=False, quota_exhausted=True,
        )
        _, outcome, _, notified = self._run(monkeypatch, write=write, tier_id=None)
        assert outcome.quota_exhausted is False
        assert notified == []

    def test_configured_tool_call_quota_is_enforced(self, monkeypatch):
        write = BillingWriteResult(
            api_key_budget_used=Decimal(0), api_key_budget_snap=None, tier_id="tier-1",
            budget_exhausted=False, quota_recorded=True, quota_exhausted=True,
            quota_used=Decimal(100), quota_snap=Decimal(100),
        )
        _, outcome, _, notified = self._run(monkeypatch, write=write)
        assert outcome.quota_exhausted is True
        assert notified == ["/internal/ppu/tenant/tenant-1/quota-exhausted"]


class TestMetadataColumn:
    async def test_metadata_is_written_as_jsonb(self):
        db = _SavepointDb()
        await record_usage_event(db, _usage_event(metadata=RUN_METADATA))
        sql, params, _ = db.calls[0]
        assert "CAST(:metadata AS jsonb)" in sql
        assert json.loads(params["metadata"]) == RUN_METADATA

    async def test_no_metadata_is_null(self):
        db = _SavepointDb()
        await record_usage_event(db, _usage_event())
        assert db.calls[0][1]["metadata"] is None
