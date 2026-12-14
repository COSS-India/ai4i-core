"""Agent-run identity on inference spans (agentic framework design §9, §10).

A chat completion made by an agent run arrives with X-Auth-Type: run and the
gateway-injected X-Run-ID / X-Agent-ID / X-Agent-Version-ID. Every span the
billing consumer reads (request, ai-inference) must carry them as
ai4i.run_id / gen_ai.agent.id / ai4i.agent_version_id, so the usage_events
rows land with the run in metadata. Any other auth type must ignore them.

Drives the real route through FastAPI with RequestMiddleware and
RunIdentityMiddleware; only MMS resolution and the vLLM call are mocked.
"""
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, ".")

from ai4i_core.logging import RequestMiddleware

import routes.inference as inference_routes
import services.llm_service as llm_service_module
from services.guardrail import GuardrailContext
from trace.run_identity import (
    RunIdentityMiddleware,
    get_run_identity_attributes,
    run_attributes_from_headers,
)

from tests.test_llm_request_tags import (  # noqa: F401  (fixtures)
    ALL_SPANS,
    GATEWAY_HEADERS,
    SERVICE_ID,
    TAGGED_BODY,
    _spans_by_name,
    exporter,
    upstream,
)

RUN_HEADERS = {
    **GATEWAY_HEADERS,
    "X-Auth-Type": "run",
    "X-Run-ID": "8d3c2a7e-0000-4000-8000-000000000001",
    "X-Agent-ID": "8d3c2a7e-0000-4000-8000-000000000002",
    "X-Agent-Name": "usage-helper",
    "X-Agent-Version-ID": "8d3c2a7e-0000-4000-8000-000000000003",
}
RUN_ATTRS = {
    "ai4i.run_id": RUN_HEADERS["X-Run-ID"],
    "gen_ai.agent.id": RUN_HEADERS["X-Agent-ID"],
    "gen_ai.agent.name": RUN_HEADERS["X-Agent-Name"],
    "ai4i.agent_version_id": RUN_HEADERS["X-Agent-Version-ID"],
}
BODY = {"model": SERVICE_ID, "messages": TAGGED_BODY["messages"]}


@pytest.fixture(autouse=True)
def no_pii_policies():
    """No PII policy applies: the guardrail's Redis read is out of scope here."""
    with patch.object(llm_service_module, "build_guardrail_context",
                      new=AsyncMock(return_value=GuardrailContext())):
        yield


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestMiddleware)
    app.add_middleware(RunIdentityMiddleware)
    app.include_router(inference_routes.router)
    return app


async def _post(body, headers):
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/chat/completions", json=body, headers=headers)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["consolidated", "stream"])
async def test_run_headers_reach_every_span(exporter, upstream, stream):
    body = {**BODY, "stream": True} if stream else BODY
    response = await _post(body, RUN_HEADERS)

    assert response.status_code == 200
    spans = _spans_by_name(exporter)
    for name in ALL_SPANS:
        (span,) = spans[name]
        attrs = span.attributes
        assert {k: attrs.get(k) for k in RUN_ATTRS} == RUN_ATTRS, name
        assert attrs.get("authType") == "run", name
        assert attrs.get("api_key_id") == GATEWAY_HEADERS["X-API-Key-ID"], name


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_type", ["api_key", "jwt", None])
async def test_run_headers_ignored_unless_auth_type_is_run(exporter, upstream, auth_type):
    headers = {k: v for k, v in RUN_HEADERS.items() if k != "X-Auth-Type"}
    if auth_type is not None:
        headers["X-Auth-Type"] = auth_type
    response = await _post(BODY, headers)

    assert response.status_code == 200
    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        for key in RUN_ATTRS:
            assert key not in span.attributes, (span.name, key)


@pytest.mark.asyncio
async def test_identity_does_not_leak_into_the_next_request(exporter, upstream):
    await _post(BODY, RUN_HEADERS)
    exporter.clear()
    await _post(BODY, GATEWAY_HEADERS)
    for span in exporter.get_finished_spans():
        assert "ai4i.run_id" not in span.attributes, span.name
    assert get_run_identity_attributes() == {}


@pytest.mark.asyncio
async def test_run_request_metadata_names_agent_and_run(exporter, upstream):
    response = await _post(BODY, RUN_HEADERS)

    assert response.status_code == 200
    (request_span,) = _spans_by_name(exporter)["request"]
    assert list(request_span.attributes["metadata_kv"]) == [
        "orch_agent=usage-helper",
        f"orch_agent_id={RUN_HEADERS['X-Agent-ID']}",
        f"orch_run_id={RUN_HEADERS['X-Run-ID']}",
    ]


@pytest.mark.asyncio
async def test_run_metadata_follows_caller_metadata(exporter, upstream):
    response = await _post(TAGGED_BODY, RUN_HEADERS)

    assert response.status_code == 200
    (request_span,) = _spans_by_name(exporter)["request"]
    assert list(request_span.attributes["metadata_kv"]) == [
        "session_id=s-77",
        "feature=order-help",
        "orch_agent=usage-helper",
        f"orch_agent_id={RUN_HEADERS['X-Agent-ID']}",
        f"orch_run_id={RUN_HEADERS['X-Run-ID']}",
    ]


@pytest.mark.asyncio
async def test_non_run_request_gets_no_platform_metadata(exporter, upstream):
    response = await _post(TAGGED_BODY, GATEWAY_HEADERS)

    assert response.status_code == 200
    (request_span,) = _spans_by_name(exporter)["request"]
    assert list(request_span.attributes["metadata_kv"]) == ["session_id=s-77", "feature=order-help"]


def test_partial_headers_keep_what_is_present():
    headers = httpx.Headers({"X-Auth-Type": "run", "X-Run-ID": "r1"})
    assert run_attributes_from_headers(headers) == {"ai4i.run_id": "r1"}
    assert run_attributes_from_headers(httpx.Headers({"X-Auth-Type": "run"})) is None


def test_run_root_span_continues_runtime_traceparent():
    from trace.run_identity import run_parent_from_headers
    from opentelemetry import trace as ot

    tp = "00-93a45cacf466199842b9aa4cd8870abe-c658dc78e1b59e28-01"
    ctx = run_parent_from_headers({"x-auth-type": "run", "traceparent": tp})
    parent = ot.get_current_span(ctx).get_span_context()
    assert f"{parent.trace_id:032x}" == "93a45cacf466199842b9aa4cd8870abe"
    assert f"{parent.span_id:016x}" == "c658dc78e1b59e28"


def test_traceparent_ignored_outside_runs():
    from trace.run_identity import run_parent_from_headers

    tp = "00-93a45cacf466199842b9aa4cd8870abe-c658dc78e1b59e28-01"
    assert run_parent_from_headers({"x-auth-type": "api_key", "traceparent": tp}) is None
    assert run_parent_from_headers({"traceparent": tp}) is None
    assert run_parent_from_headers({"x-auth-type": "run"}) is None


@pytest.mark.asyncio
async def test_run_request_span_is_child_of_runtime_chat_span(exporter, upstream):
    tp = "00-93a45cacf466199842b9aa4cd8870abe-c658dc78e1b59e28-01"
    response = await _post(BODY, {**RUN_HEADERS, "traceparent": tp})

    assert response.status_code == 200
    (request_span,) = _spans_by_name(exporter)["request"]
    assert f"{request_span.context.trace_id:032x}" == "93a45cacf466199842b9aa4cd8870abe"
    assert f"{request_span.parent.span_id:016x}" == "c658dc78e1b59e28"


@pytest.mark.asyncio
async def test_non_run_request_span_ignores_traceparent(exporter, upstream):
    tp = "00-93a45cacf466199842b9aa4cd8870abe-c658dc78e1b59e28-01"
    headers = {**{k: v for k, v in RUN_HEADERS.items() if k != "X-Auth-Type"}, "X-Auth-Type": "api_key", "traceparent": tp}
    await _post(BODY, headers)
    (request_span,) = _spans_by_name(exporter)["request"]
    assert request_span.parent is None
    assert f"{request_span.context.trace_id:032x}" != "93a45cacf466199842b9aa4cd8870abe"
