"""
Unit tests for POST /audio/speech (OpenAI text-to-speech, AI4IDS-3923).

Drives the real route, the chat flow (OpenAIProxyService.proxy_traced with
task_type TTS) and resolver output against a mocked upstream (httpx.MockTransport)
— no live TTS server needed.
Service resolution is stubbed at the resolver; the Tier gate, task-type
check, header passthrough, error shapes, fallbacks and the billed character
count all run as in production.
"""
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from inference.inference_server_resolver import InferenceServerResolver
from routes.inference import router
from services import llm_service

_MP3 = b"ID3\x04\x00" + bytes(range(256)) * 8
_WAV = b"RIFF" + b"\x00" * 1020
_HINDI = "नमस्ते, आप कैसे हैं?"


def _service(**overrides: Any) -> Dict[str, Any]:
    info = {
        "name": "indic-tts",
        "endpoint": "http://tts-host:8000/v2/models/indic-tts/infer",
        "base_endpoint": "http://tts-host:8000/v1",
        "task_type": "tts",
        "is_published": True,
        "tier_ids": [],
        "adapter_config": {"model_name": "ai4b/indic-parler-tts"},
        "model_id": "model-123",
    }
    info.update(overrides)
    return info


class _Upstream:
    """Records every upstream request and answers with ``handler``."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]):
        self.handler = handler
        self.requests: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@pytest.fixture
def harness():
    """Yields a setup(services, handler, fallbacks) -> (client, upstream, spans)."""
    patches = []
    spans: List[Dict[str, Any]] = []

    real_traced_inference = llm_service.traced_inference

    @asynccontextmanager
    async def recording_traced_inference(payload, task_name, logger_, start_time=None):
        async with real_traced_inference(payload, task_name, logger_, start_time) as attrs:
            yield attrs
        spans.append(dict(attrs))

    def setup(services: Dict[str, Dict[str, Any]], handler, fallbacks: Optional[List[str]] = None):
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
        ])
        for p in patches:
            p.start()
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        return TestClient(app), upstream, spans

    yield setup
    for p in patches:
        p.stop()


def _audio(body: bytes, content_type: str, **extra: str):
    return lambda _req: httpx.Response(200, content=body, headers={"Content-Type": content_type, **extra})


# ── AC-1/2/3: passthrough ────────────────────────────────────────────────────

def test_mp3_bytes_and_headers_pass_through_unchanged(harness):
    client, upstream, _ = harness(
        {"indic-tts": _service()},
        _audio(_MP3, "audio/mpeg", **{"X-Sample-Rate": "24000", "X-Model-Latency": "12"}),
    )
    resp = client.post("/api/v1/audio/speech", json={
        "model": "indic-tts", "input": "hello", "voice": "alloy",
        "response_format": "mp3", "speed": 1.25, "instructions": "calm",
    })
    assert resp.status_code == 200, resp.text
    assert resp.content == _MP3
    assert resp.headers["content-type"] == "audio/mpeg"
    assert resp.headers["x-sample-rate"] == "24000"
    assert resp.headers["x-model-latency"] == "12"


def test_request_forwarded_to_base_endpoint_with_upstream_model_name(harness):
    client, upstream, _ = harness({"indic-tts": _service()}, _audio(_WAV, "audio/wav"))
    body = {"model": "indic-tts", "input": "hi", "voice": "v1", "response_format": "wav", "speed": 0.9}
    client.post("/api/v1/audio/speech", json=body)

    (sent,) = upstream.requests
    # Not the Triton /v2/models/.../infer endpoint the resolver builds for tts.
    assert str(sent.url) == "http://tts-host:8000/v1/audio/speech"
    import json
    forwarded = json.loads(sent.content)
    assert forwarded == {**body, "model": "ai4b/indic-parler-tts"}


def test_wav_content_type_preserved(harness):
    client, _, _ = harness({"indic-tts": _service()}, _audio(_WAV, "audio/wav"))
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "x", "response_format": "wav"})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    assert resp.content == _WAV


def test_upstream_auth_token_sent(harness):
    client, upstream, _ = harness(
        {"indic-tts": _service(llm_auth_token="secret")}, _audio(_MP3, "audio/mpeg"),
    )
    client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "x"})
    assert upstream.requests[0].headers["authorization"] == "Bearer secret"


# ── AC-6 + AC-10: Hindi input, billed per character under tts ───────────────

def test_hindi_input_billed_in_characters_as_tts(harness):
    client, _, spans = harness({"indic-tts": _service()}, _audio(_MP3, "audio/mpeg"))
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": _HINDI})
    assert resp.status_code == 200
    assert resp.content == _MP3
    (span,) = spans
    assert span["task_type"] == "tts"
    assert span["service_id"] == "indic-tts"
    assert span["unit_type"] == "characters"
    assert span["input_tokens"] == len(_HINDI)


def test_failed_upstream_call_is_not_billed(harness):
    client, _, spans = harness(
        {"indic-tts": _service()},
        lambda _r: httpx.Response(400, json={"error": {"message": "bad voice", "type": "invalid_request_error"}}),
    )
    client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"})
    assert spans[0]["input_tokens"] == 0


# ── AC-7: request validation, model never called ─────────────────────────────
# Errors follow OpenAI: {"error": {"message", "type", "param"}}.

@pytest.mark.parametrize("body, field", [
    ({"model": "indic-tts", "input": ""}, "input"),
    ({"model": "indic-tts", "input": "   "}, "input"),
    ({"model": "indic-tts"}, "input"),
    ({"model": "indic-tts", "input": 42}, "input"),
    ({"input": "hello"}, "model"),
    ({"model": "", "input": "hello"}, "model"),
])
def test_invalid_request_rejected_before_upstream(harness, body, field):
    client, upstream, _ = harness({"indic-tts": _service()}, _audio(_MP3, "audio/mpeg"))
    resp = client.post("/api/v1/audio/speech", json=body)
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert f"'{field}'" in error["message"]
    assert error["param"] == field
    assert error["type"] == "invalid_request_error"
    assert upstream.requests == []


# ── Service resolution: task type, publish state, Tier (AC-9) ────────────────

def test_non_tts_model_rejected(harness):
    client, upstream, _ = harness({"gemma": _service(task_type="llm")}, _audio(_MP3, "audio/mpeg"))
    resp = client.post("/api/v1/audio/speech", json={"model": "gemma", "input": "hello"})
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert "not a text-to-speech service" in error["message"]
    assert error["param"] == "model"
    assert upstream.requests == []


@pytest.mark.parametrize("base", [
    "http://h:8000/v2", "http://h:8000/v2/models/indic-tts/infer", "http://h:8000/api",
])
def test_tts_service_with_non_openai_path_rejected_without_calling_it(harness, base):
    """An endpoint with a path other than /v1 (e.g. a Triton /v2 one) does not
    serve /v1/audio/speech: a clear 400, not a 404 from a call that could never work."""
    client, upstream, spans = harness(
        {"triton-tts": _service(base_endpoint=base)}, _audio(_MP3, "audio/mpeg"),
    )
    resp = client.post("/api/v1/audio/speech", json={"model": "triton-tts", "input": "hello"})
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert "/v1" in error["message"]
    assert "/tts/inference" in error["message"]
    assert error["param"] == "model"
    assert upstream.requests == []
    assert spans == []


@pytest.mark.parametrize("server_type", ["triton", "custom", None])
@pytest.mark.parametrize("base", [
    "http://tts-host:8000/v1", "http://tts-host:8000/v1/", "http://tts-host:8000", "http://tts-host:8000/",
])
def test_openai_base_tts_service_allowed_whatever_its_server_type(harness, base, server_type):
    """inferenceServerType defaults to "triton" for services the UI
    registers, so it must not block an OpenAI-compatible one."""
    client, upstream, _ = harness(
        {"indic-tts": _service(base_endpoint=base, inference_server_type=server_type)},
        _audio(_MP3, "audio/mpeg"),
    )
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"})
    assert resp.status_code == 200
    assert str(upstream.requests[0].url) == "http://tts-host:8000/v1/audio/speech"


def test_unknown_model_404(harness):
    client, upstream, _ = harness({}, _audio(_MP3, "audio/mpeg"))
    resp = client.post("/api/v1/audio/speech", json={"model": "nope", "input": "hello"})
    assert resp.status_code == 404
    assert resp.json() == {"error": {"message": "Service 'nope' not found", "type": "not_found"}}
    assert upstream.requests == []


def test_unpublished_model_404(harness):
    client, upstream, _ = harness({"indic-tts": _service(is_published=False)}, _audio(_MP3, "audio/mpeg"))
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"})
    assert resp.status_code == 404
    assert upstream.requests == []


def test_tier_not_entitled_403(harness):
    client, upstream, _ = harness({"indic-tts": _service(tier_ids=["2"])}, _audio(_MP3, "audio/mpeg"))
    resp = client.post(
        "/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"}, headers={"X-Tier-ID": "1"},
    )
    assert resp.status_code == 403
    error = resp.json()["error"]
    assert "not available for your quota" in error["message"]
    assert error["type"] == "permission_error"
    assert upstream.requests == []


def test_tier_entitled_allowed(harness):
    client, _, _ = harness({"indic-tts": _service(tier_ids=["1", "2"])}, _audio(_MP3, "audio/mpeg"))
    resp = client.post(
        "/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"}, headers={"X-Tier-ID": "2"},
    )
    assert resp.status_code == 200


# ── AC-8: upstream errors, OpenAI-shaped ─────────────────────────────────────

def test_upstream_openai_error_returned_unchanged(harness):
    upstream_err = {"error": {"message": "voice 'x' unknown", "type": "invalid_request_error", "param": "voice", "code": None}}
    client, _, _ = harness({"indic-tts": _service()}, lambda _r: httpx.Response(400, json=upstream_err))
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi", "voice": "x"})
    assert resp.status_code == 400
    assert resp.json() == upstream_err


def test_upstream_string_error_is_not_a_500(harness):
    client, _, _ = harness({"indic-tts": _service()}, lambda _r: httpx.Response(400, json={"error": "bad voice"}))
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi"})
    assert resp.status_code == 400
    assert resp.json() == {"error": {"message": "bad voice", "type": "invalid_request_error"}}


def test_upstream_non_json_error(harness):
    client, _, _ = harness(
        {"indic-tts": _service()}, lambda _r: httpx.Response(500, text="Internal Server Error"),
    )
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi"})
    assert resp.status_code == 500
    assert resp.json()["error"]["type"] == "api_error"


def test_upstream_detail_error_wrapped(harness):
    client, _, _ = harness(
        {"indic-tts": _service()}, lambda _r: httpx.Response(422, json={"detail": "speed out of range"}),
    )
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi", "speed": 9})
    assert resp.status_code == 422
    assert resp.json() == {"error": {"message": "speed out of range", "type": "invalid_request_error"}}


@pytest.mark.parametrize("content_type", ["application/json", "application/json; charset=utf-8", "application/problem+json"])
def test_json_reply_with_200_is_an_error_and_not_billed(harness, content_type):
    client, _, spans = harness(
        {"indic-tts": _service()},
        lambda _r: httpx.Response(200, content=b'{"error": "oops"}', headers={"Content-Type": content_type}),
    )
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hello"})
    assert resp.status_code == 502
    error = resp.json()["error"]
    assert error["type"] == "api_error"
    assert "oops" in error["message"]
    assert spans[0]["input_tokens"] == 0
    assert spans[0]["status"] == "failure"


@pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.ConnectError])
def test_upstream_transport_error_502(harness, exc):
    def fail(req):
        raise exc("down", request=req)
    client, _, _ = harness({"indic-tts": _service()}, fail)
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi"})
    assert resp.status_code == 502
    assert resp.json() == {"error": {"message": "Upstream LLM request failed", "type": "api_error"}}


# ── Application fallbacks ────────────────────────────────────────────────────

def test_fallback_serves_when_primary_down(harness):
    services = {
        "indic-tts": _service(),
        "backup-tts": _service(base_endpoint="http://backup:8000/v1", adapter_config={"model_name": "backup"}),
    }

    def handler(req):
        if req.url.host == "tts-host":
            return httpx.Response(503, text="down")
        return httpx.Response(200, content=_WAV, headers={"Content-Type": "audio/wav"})

    client, upstream, _ = harness(services, handler, fallbacks=["backup-tts"])
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi"})
    assert resp.status_code == 200
    assert resp.content == _WAV
    assert [r.url.host for r in upstream.requests] == ["tts-host", "backup"]


def test_non_tts_fallback_skipped(harness):
    services = {"indic-tts": _service(), "chat-llm": _service(task_type="llm", base_endpoint="http://llm:8000")}
    client, upstream, _ = harness(services, lambda _r: httpx.Response(503, text="down"), fallbacks=["chat-llm"])
    resp = client.post("/api/v1/audio/speech", json={"model": "indic-tts", "input": "hi"})
    assert resp.status_code == 503
    assert [r.url.host for r in upstream.requests] == ["tts-host"]


# ── Resolver: base endpoint and task type exposed ────────────────────────────

def test_resolver_exposes_base_endpoint_and_task_type():
    raw = {"success": True, "data": {
        "serviceName": "indic-tts", "endpoint": "http://tts-host:8000/", "taskType": "TTS",
        "isPublished": True, "model": {"schema": {"model_name": "indic-tts"}},
        "adapter_config": {"model_name": "x"},
    }}
    info = InferenceServerResolver()._normalize_mms_response(raw, "indic-tts")
    assert info["endpoint"] == "http://tts-host:8000/v2/models/indic-tts/infer"  # Triton path unchanged
    assert info["base_endpoint"] == "http://tts-host:8000"
    assert info["task_type"] == "tts"


# ── Chat shares the upstream-error parsing: a string `error` is not a 500 ────

@pytest.mark.parametrize("body, message", [
    ({"error": "bad request"}, "bad request"),
    ({"error": {"message": "context too long"}}, "context too long"),
    ({"detail": "nope"}, "nope"),
    ({"message": "plain"}, "plain"),
    ({}, "Upstream LLM error"),
])
def test_upstream_error_message(body, message):
    assert llm_service.upstream_error_message(body) == message


def test_chat_upstream_string_error_is_not_a_500(harness):
    client, _, _ = harness(
        {"gemma": _service(task_type="llm")}, lambda _r: httpx.Response(400, json={"error": "bad request"}),
    )
    no_guardrail = patch.object(
        llm_service.OpenAIProxyService, "_apply_guardrail_input",
        new=AsyncMock(side_effect=lambda _app, payload: (llm_service.GuardrailContext(), payload, None)),
    )
    with no_guardrail:
        resp = client.post("/api/v1/chat/completions", json={"model": "gemma", "messages": [{"role": "user", "content": "hi"}]})
    assert resp.status_code == 400
    assert resp.json() == {"detail": "bad request"}  # chat keeps its own error shape
