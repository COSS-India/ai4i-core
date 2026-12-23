"""
Unit tests for POST /responses (OpenAI Responses API for asr and tts services).

Drives the real route and OpenAIProxyService.proxy_responses against a mocked
upstream (httpx.MockTransport). Service resolution is stubbed at the
resolver; the service check, Tier gate, permission and quota checks, error
shapes, fallbacks and the billed units all run as in production.
"""
import json
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.inference import router
from services import llm_service, responses_url_guard

_HINDI = "नमस्ते, आप कैसे हैं?"
_AUDIO_URL = "http://files/test.wav"

_ASR_REQUEST = {
    "model": "indic-asr",
    "metadata": {"language": "hi"},
    "input": [{"role": "user", "content": [{"type": "input_audio", "audio_url": _AUDIO_URL}]}],
}
_TTS_REQUEST = {
    "model": "indic-tts",
    "input": _HINDI,
    "instructions": "A female speaker with a clear voice speaks at a moderate pace.",
    "audio": {"voice": "alloy", "format": "wav"},
}
_ZERO_USAGE = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def _asr_reply(audio_seconds: Any = "1.70", status: str = "completed") -> Dict[str, Any]:
    return {
        "id": "resp_1", "object": "response", "status": status, "model": "indic-conformer",
        "metadata": {"language": "hi", "audio_seconds": audio_seconds},
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "नमस्ते आप क्या से हैं"},
        ]}],
        "usage": _ZERO_USAGE,
    }


def _tts_reply() -> Dict[str, Any]:
    return {
        "id": "resp_2", "object": "response", "status": "completed", "model": "indic-parler-tts",
        "metadata": {"voice": "alloy", "format": "wav", "audio_seconds": "1.39"},
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_audio", "data": "UklGRg==", "format": "wav", "mime_type": "audio/wav"},
        ]}],
        "usage": _ZERO_USAGE,
    }


def _service(task_type: str, **overrides: Any) -> Dict[str, Any]:
    info = {
        "name": f"indic-{task_type}",
        "endpoint": f"http://{task_type}-host:8000/v2/models/x/infer",
        "base_endpoint": f"http://{task_type}-host:8000/v1",
        "task_type": task_type,
        "is_published": True,
        "tier_ids": [],
        "adapter_config": {"model_name": f"upstream-{task_type}"},
        "model_id": f"model-{task_type}",
    }
    info.update(overrides)
    return info


_SERVICES = {"indic-asr": _service("asr"), "indic-tts": _service("tts")}


class _Upstream:
    """Records every upstream request and answers with ``handler``."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]):
        self.handler = handler
        self.requests: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


# Hosts the stubbed DNS knows; any other host goes to the real lookup (IP
# literals and localhost resolve offline, *.invalid never does).
_DNS = {
    "files": ["93.184.216.34"], "cdn.example": ["93.184.216.35"],
    "internal.svc": ["10.1.2.3"], "mixed.example": ["93.184.216.34", "127.0.0.1"],
}
# url -> Location it redirects to (stubbed; no real request is made).
_REDIRECTS: Dict[str, str] = {}
_real_host_addresses = responses_url_guard._host_addresses


async def _fake_host_addresses(host: str) -> List[str]:
    if host in _DNS:
        return _DNS[host]
    return await _real_host_addresses(host)


async def _fake_redirect_location(url: str, transport: Any = None) -> Optional[str]:
    if url == "http://files/unreachable.wav":
        raise httpx.ConnectError("refused")
    if url == "http://files/forbidden.wav":
        raise responses_url_guard._NotFetchable(403)
    return _REDIRECTS.get(url)


def _json(body: Any, status: int = 200):
    return lambda _req: httpx.Response(status, json=body)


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
            patch.object(responses_url_guard, "_host_addresses", new=_fake_host_addresses),
            patch.object(responses_url_guard, "_redirect_location", new=_fake_redirect_location),
        ])
        for p in patches:
            p.start()
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        return TestClient(app), upstream, spans

    yield setup
    for p in patches:
        p.stop()


# ── passthrough and billing ──────────────────────────────────────────────────

def test_asr_forwarded_unchanged_and_reply_returned_as_is(harness):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 200, resp.text
    assert resp.json() == _asr_reply()
    (sent,) = upstream.requests
    assert str(sent.url) == "http://asr-host:8000/v1/responses"
    # metadata (the language) reaches the model: not stripped as a caller tag.
    assert json.loads(sent.content) == {**_ASR_REQUEST, "model": "upstream-asr"}


def test_asr_billed_in_minutes_from_audio_seconds(harness):
    client, _, spans = harness(_SERVICES, _json(_asr_reply("90")))
    client.post("/api/v1/responses", json=_ASR_REQUEST)

    (span,) = spans
    assert span["task_type"] == "asr"
    assert span["unit_type"] == "audio_minutes"
    assert span["input_tokens"] == pytest.approx(1.5)
    assert "input_type" not in span


@pytest.mark.parametrize("audio_seconds", [None, "", "n/a", "0", "0.0", 0, "-3", "inf", "nan", "1e999"])
def test_asr_without_usable_audio_seconds_is_refused_not_served_free(harness, audio_seconds):
    client, _, spans = harness(_SERVICES, _json(_asr_reply(audio_seconds)))
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "UNBILLABLE_REPLY"
    (span,) = spans
    assert span["status"] == "failure"
    assert span["input_tokens"] == 0


def test_asr_unbillable_reply_falls_back_to_a_billable_one(harness):
    services = {**_SERVICES, "asr-2": _service("asr", base_endpoint="http://asr-2:8000/v1")}

    def handler(req: httpx.Request) -> httpx.Response:
        seconds = None if req.url.host == "asr-host" else "60"
        return httpx.Response(200, json=_asr_reply(seconds))

    client, _, spans = harness(services, handler, fallbacks=["asr-2"])
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 200
    assert spans[-1]["input_tokens"] == pytest.approx(1.0)


def test_incomplete_asr_reply_without_audio_seconds_is_served_unbilled(harness):
    client, _, spans = harness(_SERVICES, _json(_asr_reply(None, status="incomplete")))
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 200
    assert spans[0]["input_tokens"] == 0


def test_tts_forwarded_and_billed_in_input_characters(harness):
    client, upstream, spans = harness(_SERVICES, _json(_tts_reply()))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST)

    assert resp.status_code == 200, resp.text
    assert resp.json() == _tts_reply()
    (sent,) = upstream.requests
    assert str(sent.url) == "http://tts-host:8000/v1/responses"
    assert json.loads(sent.content) == {**_TTS_REQUEST, "model": "upstream-tts"}
    (span,) = spans
    assert span["task_type"] == "tts"
    assert span["unit_type"] == "characters"
    assert span["input_tokens"] == len(_HINDI)


def test_tts_message_input_counts_text_parts():
    payload = {"input": [
        {"role": "user", "content": "abc"},
        {"role": "user", "content": [{"type": "input_text", "text": "de"}, {"type": "input_audio"}]},
    ]}
    assert llm_service.responses_characters(payload) == 5


def test_incomplete_reply_is_not_billed(harness):
    client, _, spans = harness(_SERVICES, _json(_asr_reply(status="incomplete")))
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 200
    assert spans[0]["input_tokens"] == 0


# ── service checks ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("task_type", ["llm", "nmt", ""])
def test_non_speech_service_rejected_before_any_call(harness, task_type):
    client, upstream, spans = harness({"m": _service(task_type)}, _json({}))
    resp = client.post("/api/v1/responses", json={**_TTS_REQUEST, "model": "m"})

    assert resp.status_code == 400
    assert resp.json()["error"]["param"] == "model"
    assert upstream.requests == []
    assert spans == []


def test_triton_endpoint_rejected(harness):
    services = {"indic-tts": _service("tts", base_endpoint="http://tts-host:8000")}
    client, upstream, _ = harness(services, _json({}))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST)

    assert resp.status_code == 400
    assert "/v1" in resp.json()["error"]["message"]
    assert upstream.requests == []


def test_unknown_model_is_openai_404(harness):
    client, _, _ = harness({}, _json({}))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST)

    assert resp.status_code == 404
    assert resp.json()["error"]["type"] == "not_found"


@pytest.mark.parametrize("payload, param", [
    ({"input": _HINDI}, "model"),
    ({"model": "indic-tts", "input": "  "}, "input"),
    ({"model": "indic-tts", "input": []}, "input"),
    ({"model": "indic-tts"}, "input"),
    ({**_TTS_REQUEST, "stream": True}, "stream"),
])
def test_invalid_request_rejected_before_resolution(harness, payload, param):
    client, upstream, _ = harness(_SERVICES, _json({}))
    resp = client.post("/api/v1/responses", json=payload)

    assert resp.status_code == 400
    assert resp.json()["error"]["param"] == param
    assert upstream.requests == []


# ── permission and quota ─────────────────────────────────────────────────────

def test_quota_exhausted_for_the_task_is_429_and_not_forwarded(harness):
    client, upstream, spans = harness(_SERVICES, _json(_tts_reply()))
    resp = client.post(
        "/api/v1/responses", json=_TTS_REQUEST, headers={"X-Quota-Exhausted-Services": "asr,tts"},
    )

    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "QUOTA_EXCEEDED"
    assert upstream.requests == []
    assert spans == []


def test_quota_of_another_task_does_not_block(harness):
    client, _, _ = harness(_SERVICES, _json(_tts_reply()))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST, headers={"X-Quota-Exhausted-Services": "asr"})
    assert resp.status_code == 200


@pytest.mark.parametrize("request_body, ids, status", [
    (_ASR_REQUEST, "[61]", 200),
    (_ASR_REQUEST, "[62,63]", 403),
    (_TTS_REQUEST, "[60, 62]", 200),
    (_TTS_REQUEST, "[61]", 403),
    (_TTS_REQUEST, "[]", 403),
])
def test_task_permission_required(harness, request_body, ids, status):
    reply = _asr_reply() if request_body is _ASR_REQUEST else _tts_reply()
    client, upstream, _ = harness(_SERVICES, _json(reply))
    resp = client.post("/api/v1/responses", json=request_body, headers={"X-Permission-IDS": ids})

    assert resp.status_code == status
    if status == 403:
        assert resp.json()["error"]["type"] == "permission_error"
        assert upstream.requests == []


def test_tier_gate_applies(harness):
    services = {"indic-tts": _service("tts", tier_ids=["tier-a"])}
    client, upstream, _ = harness(services, _json(_tts_reply()))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST, headers={"X-Tier-ID": "tier-b"})

    assert resp.status_code == 403
    assert upstream.requests == []


# ── upstream errors and fallbacks ────────────────────────────────────────────

def test_upstream_error_returned_as_openai_error_and_not_billed(harness):
    client, _, spans = harness(_SERVICES, _json({"detail": "audio_url unreachable"}, status=400))
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 400
    assert resp.json() == {"error": {"message": "audio_url unreachable", "type": "invalid_request_error"}}
    assert spans[0]["input_tokens"] == 0


def test_fallback_of_the_same_task_serves_a_5xx(harness):
    services = {**_SERVICES, "asr-2": _service("asr", base_endpoint="http://asr-2:8000/v1")}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr-host":
            return httpx.Response(500, json={"detail": "down"})
        return httpx.Response(200, json=_asr_reply("60"))

    client, upstream, spans = harness(services, handler, fallbacks=["asr-2"])
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 200
    assert [r.url.host for r in upstream.requests] == ["asr-host", "asr-2"]
    assert spans[-1]["input_tokens"] == pytest.approx(1.0)


def test_fallback_of_another_task_is_skipped(harness):
    services = {**_SERVICES, "tts-2": _service("tts", base_endpoint="http://tts-2:8000/v1")}
    client, upstream, _ = harness(services, _json({"detail": "down"}, status=500), fallbacks=["tts-2"])
    resp = client.post("/api/v1/responses", json=_ASR_REQUEST)

    assert resp.status_code == 503
    assert [r.url.host for r in upstream.requests] == ["asr-host"]


# ── request span ─────────────────────────────────────────────────────────────

@pytest.fixture
def request_spans():
    """The route's "request" span attrs, as they are when the span closes."""
    from contextlib import contextmanager
    from routes import inference as routes_module

    recorded: List[Dict[str, Any]] = []
    real = routes_module.traced_span

    @contextmanager
    def recording(name, **kwargs):
        with real(name, **kwargs) as attrs:
            yield attrs
            if name == "request":
                recorded.append(dict(attrs))

    with patch.object(routes_module, "traced_span", new=recording):
        yield recorded


@pytest.mark.parametrize("request_body, reply, task", [
    (_ASR_REQUEST, _asr_reply(), "asr"),
    (_TTS_REQUEST, _tts_reply(), "tts"),
])
def test_request_span_carries_the_resolved_task_type(harness, request_spans, request_body, reply, task):
    client, _, _ = harness(_SERVICES, _json(reply))
    client.post("/api/v1/responses", json=request_body)

    (span,) = request_spans
    assert span["task_type"] == task
    assert span["service_id"] == request_body["model"]


def test_request_span_of_a_rejected_quota_still_carries_the_task_type(harness, request_spans):
    client, _, _ = harness(_SERVICES, _json(_tts_reply()))
    client.post("/api/v1/responses", json=_TTS_REQUEST, headers={"X-Quota-Exhausted-Services": "tts"})

    (span,) = request_spans
    assert span["task_type"] == "tts"
    assert span["status_code"] == 429


# ── fail closed behind the gateway ───────────────────────────────────────────

# What APISIX delivers for an API-key call with nothing exhausted: auth-service
# sends X-Quota-Exhausted-Services empty and the gateway drops empty headers.
_GATEWAY_API_KEY = {"X-Auth-Type": "api_key", "X-Tenant-ID": "t1", "X-Permission-IDS": "[61,62]"}


def _without(headers: Dict[str, str], name: str) -> Dict[str, str]:
    return {k: v for k, v in headers.items() if k != name}


@pytest.mark.parametrize("headers, status", [
    (_GATEWAY_API_KEY, 200),
    ({**_GATEWAY_API_KEY, "X-Quota-Exhausted-Services": "asr"}, 200),
    (_without(_GATEWAY_API_KEY, "X-Permission-IDS"), 403),
    (_without(_GATEWAY_API_KEY, "X-Auth-Type"), 200),
    ({"X-Tenant-ID": "t1"}, 403),
    ({"X-Auth-Type": "access", "X-Tenant-ID": "t1", "X-Permission-IDS": "[62]"}, 200),
    ({"X-Auth-Type": "access", "X-Tenant-ID": "t1"}, 403),
    # No gateway headers at all: an internal call, checks skipped.
    ({}, 200),
])
def test_missing_gateway_header_fails_closed(harness, headers, status):
    client, upstream, _ = harness(_SERVICES, _json(_tts_reply()))
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST, headers=headers)

    assert resp.status_code == status
    if status == 403:
        assert resp.json()["error"]["type"] == "permission_error"
        assert upstream.requests == []


def test_asr_only_key_cannot_use_tts_through_the_gateway(harness):
    client, upstream, _ = harness(_SERVICES, _json(_tts_reply()))
    headers = {**_GATEWAY_API_KEY, "X-Permission-IDS": "[61]"}
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST, headers=headers)

    assert resp.status_code == 403
    assert upstream.requests == []


def test_exhausted_quota_through_the_gateway_is_429(harness):
    client, upstream, _ = harness(_SERVICES, _json(_tts_reply()))
    headers = {**_GATEWAY_API_KEY, "X-Quota-Exhausted-Services": "tts"}
    resp = client.post("/api/v1/responses", json=_TTS_REQUEST, headers=headers)

    assert resp.status_code == 429
    assert upstream.requests == []


# ── input URLs (SSRF) ────────────────────────────────────────────────────────

def _asr_request_for(url: str) -> Dict[str, Any]:
    return {**_ASR_REQUEST, "input": [{"role": "user", "content": [{"type": "input_audio", "audio_url": url}]}]}


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8080/a.wav",
    "http://localhost/a.wav",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/a.wav",
    "http://[::1]/a.wav",
    "http://[::ffff:127.0.0.1]/a.wav",
    "http://internal.svc/a.wav",
    "http://mixed.example/a.wav",
    "http://nonexistent.invalid/a.wav",
    "file:///etc/passwd",
    "gopher://files/a",
    "ftp://files/a.wav",
    "http:///a.wav",
    "http://[::1/a.wav",
])
def test_non_public_input_url_rejected_before_any_call(harness, url):
    client, upstream, spans = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for(url))

    assert resp.status_code == 400
    assert resp.json()["error"]["param"] == "input"
    assert upstream.requests == []
    assert spans == []


def test_url_nested_anywhere_in_input_is_checked(harness):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    body = {**_ASR_REQUEST, "input": [{"role": "user", "content": [
        {"type": "input_file", "file": {"url": "http://127.0.0.1/a.wav"}},
    ]}]}
    resp = client.post("/api/v1/responses", json=body)

    assert resp.status_code == 400
    assert upstream.requests == []


@pytest.mark.parametrize("url", ["https://files/a.wav", "http://files/a.wav", "data:audio/wav;base64,UklGRg=="])
def test_public_or_data_input_url_forwarded(harness, url):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for(url))

    assert resp.status_code == 200, resp.text
    assert len(upstream.requests) == 1



# ── input URL redirects (the model server follows them) ──────────────────────

@pytest.fixture
def redirects():
    _REDIRECTS.clear()
    yield _REDIRECTS
    _REDIRECTS.clear()


@pytest.mark.parametrize("target", [
    "http://169.254.169.254/latest/meta-data/",
    "http://internal.svc/a.wav",
    "http://127.0.0.1/a.wav",
    "file:///etc/passwd",
])
def test_redirect_to_a_non_public_url_rejected_before_any_call(harness, redirects, target):
    redirects["http://files/a.wav"] = "https://cdn.example/b.wav"
    redirects["https://cdn.example/b.wav"] = target
    client, upstream, spans = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for("http://files/a.wav"))

    assert resp.status_code == 400
    assert resp.json()["error"]["param"] == "input"
    assert upstream.requests == []
    assert spans == []


def test_redirecting_url_is_replaced_by_its_final_one(harness, redirects):
    redirects["http://files/a.wav"] = "https://cdn.example/b.wav"
    redirects["https://cdn.example/b.wav"] = "/c.wav"  # relative Location
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for("http://files/a.wav"))

    assert resp.status_code == 200, resp.text
    (sent,) = upstream.requests
    assert json.loads(sent.content)["input"][0]["content"][0]["audio_url"] == "https://cdn.example/c.wav"


def test_url_without_redirect_is_forwarded_unchanged(harness, redirects):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    client.post("/api/v1/responses", json=_ASR_REQUEST)

    (sent,) = upstream.requests
    assert json.loads(sent.content) == {**_ASR_REQUEST, "model": "upstream-asr"}


def test_redirect_loop_rejected(harness, redirects):
    redirects["http://files/a.wav"] = "http://files/b.wav"
    redirects["http://files/b.wav"] = "http://files/a.wav"
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for("http://files/a.wav"))

    assert resp.status_code == 400
    assert "redirects more than" in resp.json()["error"]["message"]
    assert upstream.requests == []


def test_unreachable_url_rejected(harness, redirects):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for("http://files/unreachable.wav"))

    assert resp.status_code == 400
    assert upstream.requests == []


def test_url_answering_an_error_rejected(harness, redirects):
    client, upstream, _ = harness(_SERVICES, _json(_asr_reply()))
    resp = client.post("/api/v1/responses", json=_asr_request_for("http://files/forbidden.wav"))

    assert resp.status_code == 400
    assert "HTTP 403" in resp.json()["error"]["message"]
    assert upstream.requests == []


@pytest.mark.asyncio
async def test_redirect_location_reads_only_status_and_headers():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://cdn.example/x.wav"})
        if req.url.path == "/gone":
            return httpx.Response(404)
        if req.url.path == "/no-location":
            return httpx.Response(302)
        return httpx.Response(200, content=b"RIFF....")

    transport = httpx.MockTransport(handler)
    assert await responses_url_guard._redirect_location("http://files/moved", transport) == "https://cdn.example/x.wav"
    assert await responses_url_guard._redirect_location("http://files/audio.wav", transport) is None
    for path in ("/gone", "/no-location"):
        with pytest.raises(responses_url_guard._NotFetchable):
            await responses_url_guard._redirect_location(f"http://files{path}", transport)
