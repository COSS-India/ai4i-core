"""
Unit tests for POST /responses (OpenAI Responses API, llm services).

Drives the real route and the chat flow (OpenAIProxyService.proxy_traced /
proxy_traced_stream) against a mocked upstream (httpx.MockTransport) — no live
model needed. Service resolution is stubbed at the resolver and the PII
policy lookup at build_guardrail_context; the Tier gate, fallbacks, error
shapes, guardrail masking and billed token counts all run as in production.
"""
import json
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.inference import router
from services import guardrail, llm_service
from services.guardrail import GuardrailContext


def _service(**overrides: Any) -> Dict[str, Any]:
    info = {
        "name": "gemma",
        "endpoint": "http://llm-host:8000",
        "base_endpoint": "http://llm-host:8000",
        "task_type": "llm",
        "is_published": True,
        "tier_ids": [],
        "adapter_config": {"model_name": "google/gemma-4-31B-it"},
        "model_id": "model-123",
    }
    info.update(overrides)
    return info


def _reply(text: str = "Suprabhat", **overrides: Any) -> Dict[str, Any]:
    body = {
        "id": "resp_123",
        "object": "response",
        "created_at": 1767000000,
        "status": "completed",
        "model": "google/gemma-4-31B-it",
        "output": [
            {"type": "reasoning", "id": "rs_1", "summary": []},
            {
                "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            },
        ],
        "usage": {
            "input_tokens": 36,
            "input_tokens_details": {"cached_tokens": 16},
            "output_tokens": 87,
            "output_tokens_details": {"reasoning_tokens": 12},
            "total_tokens": 123,
        },
    }
    body.update(overrides)
    return body


def _stream_events(text: str = "Suprabhat") -> List[Dict[str, Any]]:
    """The events an OpenAI-compatible server streams for one message."""
    final = _reply(text)
    created = {**final, "status": "in_progress", "output": [], "usage": None}
    item = final["output"][1]
    ids = {"item_id": "msg_1", "output_index": 1, "content_index": 0}
    return [
        {"type": "response.created", "response": created},
        {"type": "response.output_item.added", "output_index": 1, "item": {**item, "content": []}},
        {"type": "response.content_part.added", **ids, "part": {"type": "output_text", "text": ""}},
        *[{"type": "response.output_text.delta", **ids, "delta": word} for word in text.split(" ")],
        {"type": "response.output_text.done", **ids, "text": text},
        {"type": "response.output_item.done", "output_index": 1, "item": item},
        {"type": "response.completed", "response": final},
    ]


def _sse(events: List[Dict[str, Any]]) -> bytes:
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': n})}\n\n" for n, e in enumerate(events)
    ).encode()


def _parse_sse(text: str) -> List[Dict[str, Any]]:
    return [json.loads(line[len("data:"):]) for line in text.splitlines() if line.startswith("data:")]


class _Upstream:
    """Records every upstream request and answers with ``handler``."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]):
        self.handler = handler
        self.requests: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    def sent(self, index: int = 0) -> Dict[str, Any]:
        return json.loads(self.requests[index].content)


@pytest.fixture
def harness():
    """Yields setup(services, handler, fallbacks, guardrail_ctx) -> (client, upstream, spans)."""
    patches = []
    spans: List[Dict[str, Any]] = []
    real_traced_inference = llm_service.traced_inference

    @asynccontextmanager
    async def recording_traced_inference(payload, task_name, logger_, start_time=None):
        async with real_traced_inference(payload, task_name, logger_, start_time) as attrs:
            yield attrs
        spans.append(dict(attrs))

    def setup(
        services: Dict[str, Dict[str, Any]],
        handler,
        fallbacks: Optional[List[str]] = None,
        guardrail_ctx: Optional[GuardrailContext] = None,
    ):
        upstream = _Upstream(handler)
        real_client = httpx.AsyncClient

        def client_factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(upstream)
            return real_client(*args, **kwargs)

        async def resolve(service_id):
            if service_id not in services:
                raise LookupError(service_id)
            return dict(services[service_id])

        patches.extend([
            patch.object(llm_service._resolver, "resolve_service", new=AsyncMock(side_effect=resolve)),
            patch.object(llm_service.httpx, "AsyncClient", new=client_factory),
            patch.object(llm_service, "get_fallbacks", new=AsyncMock(return_value=fallbacks or [])),
            patch.object(llm_service, "traced_inference", new=recording_traced_inference),
            patch.object(
                llm_service, "build_guardrail_context",
                new=AsyncMock(return_value=guardrail_ctx or GuardrailContext()),
            ),
            patch.object(llm_service, "schedule_audit_log", new=MagicMock()),
        ])
        for p in patches:
            p.start()
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        return TestClient(app), upstream, spans

    yield setup
    for p in patches:
        p.stop()


def _json(body: Any, status: int = 200):
    return lambda _req: httpx.Response(status, json=body)


# ── Passthrough ──────────────────────────────────────────────────────────────

def test_response_object_returned_unchanged(harness):
    client, _, _ = harness({"gemma": _service()}, _json(_reply()))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "Good morning in Hindi?"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == _reply()


@pytest.mark.parametrize("base", ["http://llm-host:8000", "http://llm-host:8000/v1", "http://llm-host:8000/v1/"])
def test_forwarded_to_v1_responses_of_the_service(harness, base):
    client, upstream, _ = harness({"gemma": _service(base_endpoint=base, endpoint=base)}, _json(_reply()))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    (sent,) = upstream.requests
    assert str(sent.url) == "http://llm-host:8000/v1/responses"


def test_every_parameter_reaches_the_model_unchanged(harness):
    client, upstream, _ = harness({"gemma": _service()}, _json(_reply()))
    body = {
        "model": "gemma",
        "instructions": "Be brief.",
        "input": [
            {"role": "user", "content": [
                {"type": "input_text", "text": "What is in this image?"},
                {"type": "input_image", "image_url": "https://example.com/cat.png"},
                {"type": "input_file", "file_id": "file_123"},
            ]},
        ],
        "tools": [{"type": "function", "name": "get_weather", "parameters": {"type": "object"}}],
        "tool_choice": "auto",
        "text": {"format": {"type": "json_schema", "name": "answer", "schema": {"type": "object"}}},
        "reasoning": {"effort": "low", "summary": "auto"},
        "previous_response_id": "resp_000",
        "store": True,
        "background": False,
        "include": ["reasoning.encrypted_content"],
        "truncation": "auto",
        "max_output_tokens": 256,
        "temperature": 0.2,
        "top_p": 0.9,
        "parallel_tool_calls": False,
    }
    client.post("/api/v1/responses", json=body)
    # Only `model` changes: the service id becomes the upstream model name.
    assert upstream.sent() == {**body, "model": "google/gemma-4-31B-it"}


@pytest.mark.parametrize("path", ["/api/v1/responses", "/api/v1/chat/completions"])
@pytest.mark.parametrize(
    "adapter_config, inference_model_id, sent_model",
    [
        # adapter_config.model_name wins when both are set.
        ({"model_name": "google/gemma-4-31B-it"}, "other/id", "google/gemma-4-31B-it"),
        # Registered today: no adapter_config, the name is only on the service.
        (None, "google/gemma-4-31B-it", "google/gemma-4-31B-it"),
        ({}, "google/gemma-4-31B-it", "google/gemma-4-31B-it"),
        # Neither set: the client's value is kept.
        (None, None, "gemma"),
    ],
)
def test_upstream_model_name(harness, path, adapter_config, inference_model_id, sent_model):
    service = _service(adapter_config=adapter_config, inference_model_id=inference_model_id)
    client, upstream, _ = harness({"gemma": service}, _json(_reply()))
    body = {"model": "gemma", "input": "hi"} if "responses" in path else {
        "model": "gemma", "messages": [{"role": "user", "content": "hi"}]}
    client.post(path, json=body)
    assert upstream.sent()["model"] == sent_model


def test_resolver_reads_inference_model_id_from_the_service():
    from inference.inference_server_resolver import _normalize_mms_data

    data = {
        "serviceId": "gemma", "endpoint": "http://llm-host:8000", "task": {"type": "llm"},
        "inferenceEndPoint": {"callbackUrl": "http://llm-host:8000", "inferenceModelId": "google/gemma-4-31B-it"},
        "model": {"modelId": "m1", "task": {"type": "llm"}},
    }
    assert _normalize_mms_data(data, "gemma")["inference_model_id"] == "google/gemma-4-31B-it"
    data["inferenceEndPoint"].pop("inferenceModelId")
    assert _normalize_mms_data(data, "gemma")["inference_model_id"] is None


def test_caller_tags_are_not_sent_to_the_model(harness):
    client, upstream, _ = harness({"gemma": _service()}, _json(_reply()))
    client.post("/api/v1/responses", json={
        "model": "gemma", "input": "hi", "user": "u-1", "metadata": {"team": "a"},
    })
    sent = upstream.sent()
    assert "user" not in sent
    assert "metadata" not in sent


def test_background_reply_returned_unchanged(harness):
    queued = _reply(status="queued", output=[], usage=None)
    client, upstream, spans = harness({"gemma": _service()}, _json(queued))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "background": True})
    assert resp.status_code == 200
    assert resp.json() == queued
    assert upstream.sent()["background"] is True
    assert spans[0]["input_tokens"] == 0
    assert spans[0]["output_tokens"] == 0


def test_upstream_auth_token_sent(harness):
    client, upstream, _ = harness({"gemma": _service(llm_auth_token="secret")}, _json(_reply()))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    assert upstream.requests[0].headers["authorization"] == "Bearer secret"


# ── Billing and tracing ──────────────────────────────────────────────────────

def test_billed_from_responses_usage_as_llm(harness):
    client, _, spans = harness({"gemma": _service()}, _json(_reply()))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    (span,) = spans
    assert span["input_tokens"] == 36
    assert span["output_tokens"] == 87
    assert span["cached_input_tokens"] == 16
    assert span["service_id"] == "gemma"
    assert span["model_name"] == "google/gemma-4-31B-it"
    assert span["output_type"] == "text"


def test_failed_upstream_call_bills_nothing(harness):
    error = {"error": {"message": "bad", "type": "invalid_request_error", "param": "input", "code": None}}
    client, _, spans = harness({"gemma": _service()}, _json(error, 400))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    (span,) = spans
    assert span.get("input_tokens", 0) == 0
    assert span.get("output_tokens", 0) == 0
    assert span["status"] == "failure"
    assert span["status_code"] == 400


# ── Errors: OpenAI-shaped ────────────────────────────────────────────────────

def test_upstream_openai_error_returned_unchanged(harness):
    error = {"error": {
        "message": "Unsupported parameter: 'foo'.", "type": "invalid_request_error", "param": "foo", "code": "unknown_parameter",
    }}
    client, _, _ = harness({"gemma": _service()}, _json(error, 400))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "foo": 1})
    assert resp.status_code == 400
    assert resp.json() == error


@pytest.mark.parametrize("body, message", [
    ({"detail": "model overloaded"}, "model overloaded"),
    ({"error": "model overloaded"}, "model overloaded"),
])
def test_non_openai_upstream_error_wrapped(harness, body, message):
    client, _, _ = harness({"gemma": _service()}, _json(body, 422))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    assert resp.status_code == 422
    assert resp.json() == {"error": {"message": message, "type": "invalid_request_error"}}


def test_unknown_model_404(harness):
    client, upstream, _ = harness({}, _json(_reply()))
    resp = client.post("/api/v1/responses", json={"model": "nope", "input": "hi"})
    assert resp.status_code == 404
    assert resp.json() == {"error": {"message": "Service 'nope' not found", "type": "not_found"}}
    assert upstream.requests == []


def test_tier_not_entitled_403(harness):
    client, upstream, _ = harness({"gemma": _service(tier_ids=["gold"])}, _json(_reply()))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"}, headers={"X-Tier-ID": "free"})
    assert resp.status_code == 403
    assert resp.json()["error"]["type"] == "permission_error"
    assert upstream.requests == []


def test_invalid_caller_tags_400(harness):
    client, upstream, _ = harness({"gemma": _service()}, _json(_reply()))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "metadata": "not-a-dict"})
    assert resp.status_code == 400
    assert resp.json()["error"]["type"] == "invalid_request_error"
    assert upstream.requests == []


def test_upstream_unreachable_502(harness):
    def down(_req):
        raise httpx.ConnectError("refused")
    client, _, _ = harness({"gemma": _service()}, down)
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    assert resp.status_code == 502
    assert resp.json() == {"error": {"message": "Upstream LLM request failed", "type": "api_error"}}


def test_fallback_serves_when_primary_down(harness):
    def handler(req):
        if req.url.host == "down-host":
            return httpx.Response(503, json={"error": {"message": "down", "type": "server_error"}})
        return httpx.Response(200, json=_reply())
    services = {
        "gemma": _service(base_endpoint="http://down-host:8000", endpoint="http://down-host:8000"),
        "backup": _service(adapter_config={"model_name": "backup-model"}),
    }
    client, upstream, spans = harness(services, handler, fallbacks=["backup"])
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    assert resp.status_code == 200
    assert resp.json() == _reply()
    assert [str(r.url) for r in upstream.requests] == [
        "http://down-host:8000/v1/responses", "http://llm-host:8000/v1/responses",
    ]
    assert upstream.sent(1)["model"] == "backup-model"
    assert spans[-1]["is_fallback"] is True
    assert spans[-1]["input_tokens"] == 36


def test_all_services_down_503(harness):
    services = {
        "gemma": _service(),
        "backup": _service(),
    }
    client, _, _ = harness(services, _json({"error": {"message": "down", "type": "server_error"}}, 500), fallbacks=["backup"])
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"})
    assert resp.status_code == 503
    assert resp.json()["error"]["type"] == "all_services_unavailable"


# ── Streaming ────────────────────────────────────────────────────────────────

def _stream(events: List[Dict[str, Any]]):
    return lambda _req: httpx.Response(200, content=_sse(events), headers={"Content-Type": "text/event-stream"})


def test_stream_events_passed_through_unchanged(harness):
    events = _stream_events("Shubh prabhat")
    client, upstream, _ = harness({"gemma": _service()}, _stream(events))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.content == _sse(events)


def test_stream_request_has_no_chat_stream_options(harness):
    client, upstream, _ = harness({"gemma": _service()}, _stream(_stream_events()))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True})
    sent = upstream.sent()
    assert sent["stream"] is True
    assert "stream_options" not in sent


def test_stream_billed_from_completed_event(harness):
    client, _, spans = harness({"gemma": _service()}, _stream(_stream_events()))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True})
    (span,) = spans
    assert (span["input_tokens"], span["output_tokens"], span["cached_input_tokens"]) == (36, 87, 16)


def test_stream_upstream_error_is_openai_shaped(harness):
    error = {"error": {"message": "context too long", "type": "invalid_request_error", "param": "input", "code": None}}
    client, _, _ = harness({"gemma": _service()}, _json(error, 400))
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True})
    assert resp.status_code == 400
    assert resp.json() == error


def test_stream_unknown_model_404_is_openai_shaped(harness):
    client, _, _ = harness({}, _stream(_stream_events()))
    resp = client.post("/api/v1/responses", json={"model": "nope", "input": "hi", "stream": True})
    assert resp.status_code == 404
    assert resp.json() == {"error": {"message": "Service 'nope' not found", "type": "not_found"}}


def test_chat_stream_still_asks_for_usage(harness):
    chunk = {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
    client, upstream, _ = harness(
        {"gemma": _service()},
        lambda _req: httpx.Response(200, content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()),
    )
    client.post("/api/v1/chat/completions", json={"model": "gemma", "messages": [], "stream": True})
    assert upstream.sent()["stream_options"] == {"include_usage": True}


# ── PII guardrail ────────────────────────────────────────────────────────────

def _fake_mask(text, policy_types, entity_mapping=None):
    """Masks "Alice" as <PERSON_1>, like the Presidio-backed _mask."""
    if "Alice" not in text:
        return text, {}
    if entity_mapping is not None:
        entity_mapping.setdefault("PERSON", {})["Alice"] = "<PERSON_1>"
    return text.replace("Alice", "<PERSON_1>"), {"<PERSON_1>": "Alice"}


@pytest.fixture
def input_policy():
    with patch.object(guardrail, "_mask", new=_fake_mask):
        yield GuardrailContext(applied_policy_ids=[7], policy_types=[MagicMock()], scopes=["input"])


def test_guardrail_masks_instructions_and_input_and_unmasks_output(harness, input_policy):
    client, upstream, _ = harness(
        {"gemma": _service()}, _json(_reply("Hello <PERSON_1>")), guardrail_ctx=input_policy,
    )
    resp = client.post("/api/v1/responses", json={
        "model": "gemma",
        "instructions": "Greet Alice.",
        "input": [
            {"role": "user", "content": "I am Alice"},
            {"role": "user", "content": [
                {"type": "input_text", "text": "Alice again"},
                {"type": "input_image", "image_url": "https://example.com/Alice.png"},
            ]},
        ],
    })
    sent = upstream.sent()
    assert sent["instructions"] == "Greet <PERSON_1>."
    assert sent["input"][0]["content"] == "I am <PERSON_1>"
    assert sent["input"][1]["content"][0]["text"] == "<PERSON_1> again"
    # Only text is masked; a URL is not.
    assert sent["input"][1]["content"][1]["image_url"] == "https://example.com/Alice.png"
    assert resp.json()["output"][1]["content"][0]["text"] == "Hello Alice"
    assert resp.json()["output"][0] == _reply()["output"][0]


def test_guardrail_masks_string_input(harness, input_policy):
    client, upstream, _ = harness({"gemma": _service()}, _json(_reply()), guardrail_ctx=input_policy)
    client.post("/api/v1/responses", json={"model": "gemma", "input": "Call Alice"})
    assert upstream.sent()["input"] == "Call <PERSON_1>"


def test_guardrail_stream_rebuilt_with_processed_text(harness, input_policy):
    client, _, spans = harness(
        {"gemma": _service()}, _stream(_stream_events("Hello <PERSON_1>")), guardrail_ctx=input_policy,
    )
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "I am Alice", "stream": True})
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    types = [e["type"] for e in events]
    assert types == [
        "response.created",
        "response.output_item.added", "response.output_item.done",          # reasoning item
        "response.output_item.added", "response.content_part.added",
        "response.output_text.delta", "response.output_text.done",
        "response.content_part.done", "response.output_item.done",          # message item
        "response.completed",
    ]
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    assert "<PERSON_1>" not in resp.text
    delta = next(e for e in events if e["type"] == "response.output_text.delta")
    assert (delta["delta"], delta["item_id"], delta["output_index"], delta["content_index"]) == ("Hello Alice", "msg_1", 1, 0)
    assert events[-1]["response"]["output"][1]["content"][0]["text"] == "Hello Alice"
    # Every SSE event names its type, as OpenAI sends it.
    assert resp.text.count("event: ") == len(events)
    (span,) = spans
    assert (span["input_tokens"], span["output_tokens"]) == (36, 87)


def test_guardrail_stream_without_terminal_event_sends_only_errors(harness, input_policy):
    events = [
        *_stream_events("Hello <PERSON_1>")[:-1],
        {"type": "error", "code": "server_error", "message": "model crashed", "param": None},
    ]
    client, _, _ = harness({"gemma": _service()}, _stream(events), guardrail_ctx=input_policy)
    resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "I am Alice", "stream": True})
    assert [e["type"] for e in _parse_sse(resp.text)] == ["error"]


def test_guardrail_output_scope_masks_model_output(harness):
    ctx = GuardrailContext(applied_policy_ids=[7], policy_types=[MagicMock()], scopes=["output"])
    with patch.object(guardrail, "_mask", new=_fake_mask):
        client, upstream, _ = harness({"gemma": _service()}, _json(_reply("Ask Alice")), guardrail_ctx=ctx)
        resp = client.post("/api/v1/responses", json={"model": "gemma", "input": "Alice?"})
    assert upstream.sent()["input"] == "Alice?"        # output scope: input untouched
    assert resp.json()["output"][1]["content"][0]["text"] == "Ask <PERSON_1>"


# ── Guardrail helpers ────────────────────────────────────────────────────────

@pytest.mark.parametrize("payload, expected", [
    ({"input": "hi"}, True),
    ({"input": [{"role": "user", "content": "hi"}]}, True),
    ({"messages": [], "input": "hi"}, False),
    ({"messages": []}, False),
    ("not-a-dict", False),
])
def test_is_responses_payload(payload, expected):
    assert guardrail.is_responses_payload(payload) is expected


def test_audit_masks_responses_request_and_reply():
    with patch.object(guardrail, "_mask", new=_fake_mask):
        request = guardrail._mask_for_audit_payload({"input": "Alice", "instructions": "Alice"}, [MagicMock()])
        reply = guardrail._mask_for_audit_response(_reply("Hi Alice"), [MagicMock()])
    assert request == {"input": "<PERSON_1>", "instructions": "<PERSON_1>"}
    assert reply["output"][1]["content"][0]["text"] == "Hi <PERSON_1>"


def test_mask_payload_keeps_chat_behaviour_and_non_message_items():
    with patch.object(guardrail, "_mask", new=_fake_mask):
        chat, chat_map = guardrail._mask_payload({"messages": [
            {"role": "user", "content": "I am Alice"},
            {"role": "user", "content": [{"type": "text", "text": "Alice"}]},   # chat multimodal: unchanged
        ]}, [MagicMock()])
        responses, _ = guardrail._mask_payload({"input": [
            {"type": "function_call_output", "call_id": "c1", "output": "Alice"},
            {"role": "user", "content": "Alice"},
        ]}, [MagicMock()])
        no_messages = guardrail._mask_for_audit_payload({"model": "gemma"}, [MagicMock()])
    assert chat["messages"][0]["content"] == "I am <PERSON_1>"
    assert chat["messages"][1]["content"] == [{"type": "text", "text": "Alice"}]
    assert chat_map == {"<PERSON_1>": "Alice"}
    assert responses["input"][0] == {"type": "function_call_output", "call_id": "c1", "output": "Alice"}
    assert responses["input"][1]["content"] == "<PERSON_1>"
    assert "instructions" not in responses
    assert no_messages == {"model": "gemma"}
