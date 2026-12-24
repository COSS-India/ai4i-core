"""Unit tests for OpenAIProxyService — MMS resolution and proxy error mapping."""

import sys
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import io
import wave

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# Reusable stub service_info returned by the MMS resolver.
_STUB_SERVICE_INFO = {
    "is_published": True,
    "tier_ids": ["tier-1"],
    "adapter_config": {"model_name": "google/gemma-4-E4B-it"},
    "endpoint": "http://vllm:8000",
    "model_id": "hash-gemma-v1",
}


async def _sse_lines(lines):
    """Stand in for proxy_stream's generator: yields already-framed SSE lines."""
    for line in lines:
        yield f"{line}\n"


async def _drain(stream):
    """Consume a streaming generator to completion and return what it yielded.

    proxy_traced_stream() only finalises its spans and token counts once the
    stream is fully drained, so tests must consume it rather than discard it.
    """
    return [chunk async for chunk in stream]


def _wav_bytes(seconds: float, sample_rate: int = 8000) -> bytes:
    """A real, minimal mono PCM WAV of exactly ``seconds`` duration — used to
    exercise _multipart_audio_minutes()'s real soundfile.info() parsing
    rather than mocking the third-party library."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x00\x00" * int(seconds * sample_rate))
    return buf.getvalue()


# ── _build_headers ────────────────────────────────────────────────────────────

class TestBuildHeaders:
    def test_no_token_configured_yields_no_authorization_header(self, llm_service):
        """Existing services with nothing configured must see the exact
        same outbound headers as before this feature existed."""
        headers = llm_service._build_headers({}, content_type="application/json")
        assert headers == {"Content-Type": "application/json"}

    def test_configured_token_adds_bearer_authorization(self, llm_service):
        headers = llm_service._build_headers(
            {"llm_auth_token": "sk-vllm-secret"}, content_type="application/json"
        )
        assert headers["Authorization"] == "Bearer sk-vllm-secret"
        assert headers["Content-Type"] == "application/json"

    def test_no_content_type_when_omitted(self, llm_service):
        """proxy_multipart() must not force a Content-Type — httpx computes
        the multipart boundary header itself from `files`."""
        headers = llm_service._build_headers({"llm_auth_token": "sk-vllm-secret"})
        assert "Content-Type" not in headers
        assert headers["Authorization"] == "Bearer sk-vllm-secret"

    def test_falsy_token_yields_no_authorization_header(self, llm_service):
        headers = llm_service._build_headers({"llm_auth_token": ""})
        assert "Authorization" not in headers


@pytest.mark.asyncio
async def test_forward_sends_configured_token_as_bearer_header(llm_service):
    """End-to-end: forward() must actually attach the Authorization header
    on the real outbound call, not just build it in isolation."""
    mock_response = MagicMock()
    mock_response.json.return_value = {"choices": []}
    mock_response.status_code = 200

    with patch("services.llm_service.httpx.AsyncClient") as mock_client_cls:
        client = mock_client_cls.return_value.__aenter__.return_value
        client.post = AsyncMock(return_value=mock_response)

        await llm_service.forward(
            "http://vllm:8000/v1/chat/completions",
            {"model": "gemma"},
            {"llm_auth_token": "sk-vllm-secret"},
        )

    _, kwargs = client.post.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer sk-vllm-secret"


@pytest.mark.asyncio
async def test_forward_omits_authorization_when_no_token(llm_service):
    """Existing services with nothing configured must see byte-identical
    outbound headers to before this feature existed."""
    mock_response = MagicMock()
    mock_response.json.return_value = {"choices": []}
    mock_response.status_code = 200

    with patch("services.llm_service.httpx.AsyncClient") as mock_client_cls:
        client = mock_client_cls.return_value.__aenter__.return_value
        client.post = AsyncMock(return_value=mock_response)

        await llm_service.forward("http://vllm:8000/v1/chat/completions", {"model": "gemma"}, {})

    _, kwargs = client.post.call_args
    assert kwargs["headers"] == {"Content-Type": "application/json"}


# ── resolve_upstream_url ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_resolve_returns_url_and_service_info(llm_service):
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=_STUB_SERVICE_INFO)
        url, info = await llm_service.resolve_upstream_url("svc-1", "/v1/chat/completions")
    assert url == "http://vllm:8000/v1/chat/completions"
    assert info == _STUB_SERVICE_INFO


@pytest.mark.asyncio
async def test_resolve_strips_trailing_slash_from_base_url(llm_service):
    service_info = {**_STUB_SERVICE_INFO, "endpoint": "http://vllm:8000/"}
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=service_info)
        url, _ = await llm_service.resolve_upstream_url("svc-1", "/v1/chat/completions")
    assert url == "http://vllm:8000/v1/chat/completions"


@pytest.mark.parametrize("endpoint", [
    "http://host:8000", "http://host:8000/", "http://host:8000/v1", "http://host:8000/v1/",
])
@pytest.mark.parametrize("path, expected_route", [
    ("/v1/chat/completions", "/v1/chat/completions"),
    ("/audio/speech", "/v1/audio/speech"),
    ("/audio/transcriptions", "/v1/audio/transcriptions"),
])
@pytest.mark.asyncio
async def test_resolve_joins_exactly_one_v1_whatever_the_registration(
    llm_service, endpoint, path, expected_route,
):
    """A service registered with or without /v1 is reached at host/v1/<route>
    from every OpenAI route: never /v1/v1/<route>, never a missing /v1."""
    service_info = {**_STUB_SERVICE_INFO, "endpoint": endpoint}
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=service_info)
        url, _ = await llm_service.resolve_upstream_url("svc-1", path)
    assert url == f"http://host:8000{expected_route}"


@pytest.mark.parametrize("endpoint, expected", [
    # A path prefix in front of /v1 is kept.
    ("http://gw/openai/v1", "http://gw/openai/v1/chat/completions"),
    ("http://gw/openai", "http://gw/openai/v1/chat/completions"),
    # A host named v1 is not a /v1 path.
    ("http://v1", "http://v1/v1/chat/completions"),
    ("http://v1:8000", "http://v1:8000/v1/chat/completions"),
])
@pytest.mark.asyncio
async def test_resolve_strips_only_a_trailing_v1_path(llm_service, endpoint, expected):
    service_info = {**_STUB_SERVICE_INFO, "endpoint": endpoint}
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=service_info)
        url, _ = await llm_service.resolve_upstream_url("svc-1", "/v1/chat/completions")
    assert url == expected


@pytest.mark.asyncio
async def test_resolve_raises_lookup_error_when_service_not_found(llm_service):
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(side_effect=LookupError("not found"))
        with pytest.raises(LookupError):
            await llm_service.resolve_upstream_url("missing-svc", "/v1/chat/completions")


@pytest.mark.asyncio
async def test_resolve_raises_lookup_error_when_service_not_published(llm_service):
    unpublished = {**_STUB_SERVICE_INFO, "is_published": False}
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=unpublished)
        with pytest.raises(LookupError, match="not published"):
            await llm_service.resolve_upstream_url("unpublished-svc", "/v1/chat/completions")


@pytest.mark.asyncio
async def test_resolve_raises_value_error_when_endpoint_missing(llm_service):
    no_endpoint = {**_STUB_SERVICE_INFO, "endpoint": ""}
    with patch("services.llm_service._resolver") as mock_resolver:
        mock_resolver.resolve_service = AsyncMock(return_value=no_endpoint)
        with pytest.raises(ValueError, match="No endpoint configured"):
            await llm_service.resolve_upstream_url("svc-1", "/v1/chat/completions")


# ── proxy_traced — MMS resolution + tier gate + billing spans ─────────────────

@pytest.mark.asyncio
async def test_proxy_traced_returns_404_when_service_not_found(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "missing-svc", "messages": []}
        )
    assert status == 404
    assert "not found" in body["detail"].lower()


@pytest.mark.asyncio
async def test_proxy_traced_returns_503_when_mms_unavailable(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=ConnectionError("mms down"))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "svc-1", "messages": []}
        )
    assert status == 503


@pytest.mark.asyncio
async def test_proxy_traced_returns_403_when_tier_not_entitled(llm_service):
    mock_request = MagicMock()
    mock_request.headers.get.return_value = "tier-2"  # not in allowed_tiers

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions",
            {"model": "svc-1", "messages": []},
            request=mock_request,
        )
    assert status == 403
    assert "quota" in body["detail"].lower()


@pytest.mark.asyncio
async def test_proxy_traced_passes_tier_check_when_entitled(llm_service):
    mock_request = MagicMock()
    mock_request.headers.get.return_value = "tier-1"  # in allowed_tiers

    expected = {"choices": [{"message": {"content": "hi"}}], "model": "gemma", "usage": {}}
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      new=AsyncMock(return_value=(200, expected))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions",
            {"model": "svc-1", "messages": []},
            request=mock_request,
        )
    assert status == 200
    assert body == expected


@pytest.mark.asyncio
async def test_proxy_traced_injects_model_name_from_adapter_config(llm_service):
    """Payload forwarded to upstream must contain model from MMS adapter_config."""
    captured = {}

    async def capture_forward(url, payload, service_info=None):
        captured["payload"] = payload
        return 200, {"choices": [], "model": "google/gemma-4-E4B-it", "usage": {}}

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward", side_effect=capture_forward):
        await llm_service.proxy_traced(
            "/v1/chat/completions",
            {"model": "svc-1", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert captured["payload"].get("model") == "google/gemma-4-E4B-it"


@pytest.mark.asyncio
async def test_proxy_traced_replaces_client_model_with_upstream_model(llm_service):
    """The client's `model` is the service ID; it must be replaced by the real
    upstream model from adapter_config before forwarding to vLLM."""
    captured = {}

    async def capture_forward(url, payload, service_info=None):
        captured["payload"] = payload
        return 200, {"choices": [], "model": "gemma", "usage": {}}

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward", side_effect=capture_forward):
        await llm_service.proxy_traced(
            "/v1/chat/completions",
            {"model": "svc-1", "messages": []},
        )
    # "svc-1" was the service ID sent as `model`; upstream must get the real model.
    assert captured["payload"]["model"] == "google/gemma-4-E4B-it"


@pytest.mark.asyncio
async def test_proxy_traced_returns_502_on_connect_error(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      side_effect=httpx.ConnectError("unreachable")):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "svc-1", "messages": []}
        )
    assert status == 502
    assert body["detail"] == "Upstream LLM request failed"


def _capture_ai_inference_attrs(finalize_calls):
    """Pick out the ai-inference span's finalized attrs from every
    finalize_span() call recorded during a proxy_traced() run.

    The ai-inference span is the only one seeded with input_type/output_type
    (see traced_inference()), which distinguishes it from the sibling "model"
    span finalized in the same call.
    """
    for attrs, kwargs in finalize_calls:
        if "input_type" in attrs:
            return attrs, kwargs
    raise AssertionError("no ai-inference span finalize() call was captured")


@pytest.fixture
def capture_finalize_span():
    """Patch trace.request_span.finalize_span to record every (attrs, kwargs)
    it's called with, so tests can assert on the real span attrs a
    traced_span/traced_inference block finalizes with — this is the exact
    seam that regressed: proxy_traced()'s failure branches must set
    status/status_code on infer_attrs before returning, or this capture
    (and the real Kafka exporter downstream) sees a false "success"."""
    from trace import request_span
    calls = []

    def _capture(span, attributes, **kwargs):
        calls.append((dict(attributes), kwargs))

    with patch.object(request_span, "finalize_span", side_effect=_capture):
        yield calls


def _capture_model_attrs(finalize_calls):
    """Pick out the "model" span's finalized attrs — the only span in these
    early-rejection tests, since resolution fails before ai-inference (which
    always carries input_type) is ever opened."""
    for attrs, kwargs in finalize_calls:
        if "input_type" not in attrs:
            return attrs, kwargs
    raise AssertionError("no model span finalize() call was captured")


# ── proxy_traced — a "model" span (task_type) must exist even when MMS
#    resolution/tier-gate rejects the request before reaching the actual
#    forward() call ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_proxy_traced_emits_model_span_task_type_on_service_not_found(
    llm_service, capture_finalize_span,
):
    """Regression test: a 404 from _prepare_request() used to return before
    any "model" span was opened, so telemetry's task_type stayed null and the
    trace silently dropped out of the ?task_types=llm filter."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "missing-svc", "messages": []}
        )

    assert status == 404
    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "LLM"
    assert model_attrs["service_id"] == "missing-svc"
    # Regression: proxy_multipart() shares this same rejection-span pattern
    # and has NO "request" span at all — without status/status_code here,
    # a rejected request would export with no failure marker anywhere in the
    # trace. proxy_traced() also has a sibling "request" span (routes/
    # inference.py) that independently marks failure, but this span should
    # be self-consistent regardless of whether that sibling exists.
    assert model_attrs["status"] == "failure"
    assert model_attrs["status_code"] == 404


@pytest.mark.asyncio
async def test_proxy_traced_emits_model_span_task_type_on_tier_rejected(
    llm_service, capture_finalize_span,
):
    """Regression test for the model_name-loss bug: MMS has already resolved
    the real upstream model name by the time the tier gate rejects the
    request, so the 403's model span must carry it — not "unknown"."""
    mock_request = MagicMock()
    mock_request.headers.get.return_value = "tier-2"  # not in allowed_tiers

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions",
            {"model": "svc-1", "messages": []},
            request=mock_request,
        )

    assert status == 403
    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "LLM"
    assert model_attrs["status"] == "failure"
    assert model_attrs["status_code"] == 403
    assert model_attrs["service_id"] == "svc-1"
    assert model_attrs["model_name"] == "google/gemma-4-E4B-it"


@pytest.mark.asyncio
async def test_proxy_traced_stream_returns_model_ctx_on_service_not_found(
    llm_service, capture_finalize_span,
):
    """Same regression, for the streaming entry point's LLMProxyError path.

    proxy_traced_stream() no longer opens the "model" span itself for a
    rejection — it returns (service_id, model_name) as model_ctx, the 4th
    tuple element, so the caller (_run_llm_chat_stream) can build that span
    from inside its own already-open "request" span instead (see
    test_llm_chat_stream_bridge.py for that nesting behavior — asserting it
    here would require the real OTel plumbing this unit test deliberately
    doesn't set up)."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        kind, status, _, model_ctx = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "missing-svc", "stream": True}
        )

    assert kind == "error"
    assert status == 404
    assert model_ctx == {"service_id": "missing-svc", "model_name": ""}
    # No "model" span should have been opened by proxy_traced_stream itself.
    assert not any("input_type" not in attrs for attrs, _ in capture_finalize_span), (
        "proxy_traced_stream() should no longer emit its own 'model' span "
        "on rejection — that responsibility moved to the route layer"
    )


@pytest.mark.asyncio
async def test_proxy_traced_stream_returns_model_ctx_on_upstream_error(
    llm_service, capture_finalize_span,
):
    """proxy_stream() failing (real upstream 4xx/5xx or transport error) is
    the second rejection branch with the same model_ctx contract."""
    from services.llm_service import UpstreamStreamError

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "open_stream",
                      new=AsyncMock(side_effect=UpstreamStreamError(500, {"detail": "model server error"}))):
        kind, status, body, model_ctx = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "svc-1", "stream": True}
        )

    assert kind == "error"
    assert status == 500
    assert model_ctx == {"service_id": "svc-1", "model_name": "google/gemma-4-E4B-it"}
    assert not any("input_type" not in attrs for attrs, _ in capture_finalize_span), (
        "proxy_traced_stream() should no longer emit its own 'model' span on rejection"
    )


# ── proxy_traced — ai-inference span must reflect real failures ──────────────

@pytest.mark.asyncio
async def test_proxy_traced_marks_ai_inference_span_failed_on_connect_error(
    llm_service, capture_finalize_span,
):
    """Regression test: a transport failure returned (not raised) from
    proxy_traced() must not leave the ai-inference span looking successful —
    this is the span the PPU/metering pipeline reads, so a mismarked span
    means the failed request never shows up as a failure in the logs UI."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      side_effect=httpx.ConnectError("unreachable")):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "svc-1", "messages": []}
        )

    assert status == 502
    infer_attrs, finalize_kwargs = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["status"] == "failure"
    assert infer_attrs["status_code"] == 502
    # Confirms the failure path really did exit through traced_span's
    # "normal" branch (ok=False, no exception) rather than raising — i.e.
    # this asserts the exact mechanism of the bug, not just its symptom.
    assert finalize_kwargs.get("error") is None


@pytest.mark.asyncio
async def test_proxy_traced_marks_ai_inference_span_failed_on_upstream_4xx(
    llm_service, capture_finalize_span,
):
    """Same regression, for a real (non-transport) upstream error status —
    e.g. the model server itself returns 400/500 with a JSON error body."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      new=AsyncMock(return_value=(500, {"detail": "model server error"}))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "svc-1", "messages": []}
        )

    assert status == 500
    assert body == {"detail": "model server error"}
    infer_attrs, finalize_kwargs = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["status"] == "failure"
    assert infer_attrs["status_code"] == 500
    assert finalize_kwargs.get("error") is None


@pytest.mark.asyncio
async def test_proxy_traced_marks_ai_inference_span_success_on_200(
    llm_service, capture_finalize_span,
):
    """Sanity check the fix doesn't regress the success path."""
    expected = {"choices": [], "model": "gemma", "usage": {}}
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      new=AsyncMock(return_value=(200, expected))):
        status, body = await llm_service.proxy_traced(
            "/v1/chat/completions", {"model": "svc-1", "messages": []}
        )

    assert status == 200
    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["status"] == "success"
    assert infer_attrs["status_code"] == 200


# ── streaming — include_usage injection ──────────────────────────────────────

def test_with_include_usage_injects_when_absent(llm_service):
    out = llm_service._with_include_usage({"model": "svc-1", "stream": True})
    assert out["stream_options"] == {"include_usage": True}


def test_with_include_usage_honours_explicit_false(llm_service):
    """A client that deliberately opts out must not be overridden."""
    out = llm_service._with_include_usage(
        {"model": "svc-1", "stream_options": {"include_usage": False}}
    )
    assert out["stream_options"]["include_usage"] is False


def test_with_include_usage_preserves_other_stream_options(llm_service):
    out = llm_service._with_include_usage(
        {"model": "svc-1", "stream_options": {"something_else": 1}}
    )
    assert out["stream_options"] == {"something_else": 1, "include_usage": True}


def test_with_include_usage_replaces_non_dict_stream_options(llm_service):
    """A malformed stream_options must not crash the request."""
    out = llm_service._with_include_usage({"model": "svc-1", "stream_options": "bogus"})
    assert out["stream_options"] == {"include_usage": True}


def test_with_include_usage_does_not_mutate_caller_payload(llm_service):
    payload = {"model": "svc-1", "stream": True}
    llm_service._with_include_usage(payload)
    assert "stream_options" not in payload


# ── streaming — proxy_traced_stream shares the buffered path's pre-flight ─────

@pytest.mark.asyncio
async def test_proxy_traced_stream_returns_404_when_service_not_found(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        kind, status, _, _ = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "missing-svc", "stream": True}
        )
    assert kind == "error"
    assert status == 404


@pytest.mark.asyncio
async def test_proxy_traced_stream_returns_503_when_mms_unavailable(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=ConnectionError("mms down"))):
        kind, status, _, _ = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "svc-1", "stream": True}
        )
    assert kind == "error"
    assert status == 503


@pytest.mark.asyncio
async def test_proxy_traced_stream_enforces_tier_gate(
    llm_service, capture_finalize_span,
):
    """Streaming must not be a way around the entitlement check. Also the
    streaming counterpart of the model_name-loss regression: MMS has already
    resolved the real model name by the time the tier gate rejects — that
    now reaches the caller via model_ctx, the 4th return element, since
    proxy_traced_stream() no longer opens the "model" span itself (that
    moved to the route layer so it nests under "request" — see
    test_llm_chat_stream_bridge.py for the span-nesting assertion)."""
    mock_request = MagicMock()
    mock_request.headers.get.return_value = "tier-2"  # not in allowed_tiers

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))):
        kind, status, body, model_ctx = await llm_service.proxy_traced_stream(
            "/v1/chat/completions",
            {"model": "svc-1", "stream": True},
            request=mock_request,
        )
    assert kind == "error"
    assert status == 403
    assert "quota" in body["detail"].lower()
    assert model_ctx == {"service_id": "svc-1", "model_name": "google/gemma-4-E4B-it"}
    assert not any("input_type" not in attrs for attrs, _ in capture_finalize_span), (
        "proxy_traced_stream() should no longer emit its own 'model' span on rejection"
    )


@pytest.mark.asyncio
async def test_proxy_traced_stream_injects_upstream_model_and_include_usage(llm_service):
    """The streaming payload gets the same adapter_config model swap as JSON,
    plus stream_options so the usage chunk is emitted."""
    captured = {}

    async def capture_stream(path, payload, service_info=None):
        captured["path"] = path
        captured["payload"] = payload
        return "stream", 200, _sse_lines([])

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "proxy_stream", side_effect=capture_stream):
        kind, _, result, _ = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "svc-1", "stream": True}
        )
        await _drain(result)

    assert kind == "stream"
    assert captured["payload"]["model"] == "google/gemma-4-E4B-it"
    assert captured["payload"]["stream_options"]["include_usage"] is True
    # proxy_stream receives the resolved upstream URL, not the bare route path.
    assert captured["path"] == "http://vllm:8000/v1/chat/completions"


@pytest.mark.asyncio
async def test_proxy_traced_stream_passes_sse_lines_through_untouched(llm_service):
    lines = [
        'data: {"choices":[{"delta":{"content":"Hel"}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"lo"}}]}',
        "",
        "data: [DONE]",
    ]
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "proxy_stream",
                      new=AsyncMock(return_value=("stream", 200, _sse_lines(lines)))):
        _, _, result, _ = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "svc-1", "stream": True}
        )
        received = await _drain(result)

    assert received == [f"{line}\n" for line in lines]


@pytest.mark.asyncio
async def test_proxy_traced_stream_records_usage_from_final_chunk(llm_service):
    """Tokens from the usage chunk must reach the ai4i_core context vars, which
    is how ObservabilityMiddleware bills a stream without buffering it."""
    from ai4i_core.context import (
        get_llm_usage_input_tokens,
        get_llm_usage_model_id,
        get_llm_usage_model_name,
        get_llm_usage_output_tokens,
        set_llm_usage_input_tokens,
        set_llm_usage_model_id,
        set_llm_usage_model_name,
        set_llm_usage_output_tokens,
    )

    set_llm_usage_input_tokens(None)
    set_llm_usage_output_tokens(None)
    set_llm_usage_model_name(None)
    set_llm_usage_model_id(None)

    lines = [
        'data: {"choices":[{"delta":{"content":"hi"}}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":19,"completion_tokens":82,"total_tokens":101}}',
        "data: [DONE]",
    ]
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "proxy_stream",
                      new=AsyncMock(return_value=("stream", 200, _sse_lines(lines)))):
        _, _, result, _ = await llm_service.proxy_traced_stream(
            "/v1/chat/completions", {"model": "svc-1", "stream": True}
        )
        await _drain(result)

    assert get_llm_usage_input_tokens() == 19
    assert get_llm_usage_output_tokens() == 82
    # The model span carries the real upstream model, not the service ID.
    assert get_llm_usage_model_name() == "google/gemma-4-E4B-it"
    # Registry identity — set from MMS's service_info, not the response body.
    assert get_llm_usage_model_id() == "hash-gemma-v1"


@pytest.mark.asyncio
async def test_prepare_request_sets_model_id_from_service_info(llm_service):
    """model_id is known as soon as MMS resolves the service — unlike
    model_name, it doesn't depend on the upstream response, so both the
    buffered and streaming paths get it via the shared _prepare_request."""
    from ai4i_core.context import get_llm_usage_model_id, set_llm_usage_model_id

    set_llm_usage_model_id(None)

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))):
        await llm_service._prepare_request("/v1/chat/completions", {"model": "svc-1"})

    assert get_llm_usage_model_id() == "hash-gemma-v1"


@pytest.mark.asyncio
async def test_prepare_request_defaults_model_id_to_empty_string(llm_service):
    from ai4i_core.context import get_llm_usage_model_id, set_llm_usage_model_id

    set_llm_usage_model_id(None)
    service_info_without_model_id = {k: v for k, v in _STUB_SERVICE_INFO.items() if k != "model_id"}

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", service_info_without_model_id))):
        await llm_service._prepare_request("/v1/chat/completions", {"model": "svc-1"})

    assert get_llm_usage_model_id() == ""


def test_record_stream_usage_records_genuine_zero_usage(llm_service):
    """A real all-zero usage block must be recorded, not mistaken for absent."""
    infer_attrs = {}
    llm_service._record_stream_usage(
        'data: {"usage":{"prompt_tokens":0,"completion_tokens":0}}', infer_attrs
    )
    assert infer_attrs["input_tokens"] == 0
    assert infer_attrs["output_tokens"] == 0


@pytest.mark.parametrize("line", [
    "data: [DONE]",
    "",
    ": keep-alive comment",
    'data: {"choices":[{"delta":{"content":"hi"}}]}',
    "data: not-json",
])
def test_record_stream_usage_ignores_non_usage_lines(llm_service, line):
    infer_attrs = {}
    llm_service._record_stream_usage(line, infer_attrs)
    assert infer_attrs == {}


@pytest.mark.asyncio
async def test_open_stream_raises_upstream_stream_error_on_4xx(llm_service):
    """A 4xx before any SSE body must surface as a normal JSON error, so the
    route can answer with JSON instead of an empty event-stream."""
    from services.llm_service import UpstreamStreamError

    mock_response = MagicMock()
    mock_response.status_code = 400
    mock_response.aread = AsyncMock(return_value=b'{"detail":"bad request"}')
    mock_response.aclose = AsyncMock()

    with patch("services.llm_service.httpx.AsyncClient") as mock_client_cls:
        client = mock_client_cls.return_value
        client.build_request = MagicMock(return_value=MagicMock())
        client.send = AsyncMock(return_value=mock_response)
        client.aclose = AsyncMock()

        with pytest.raises(UpstreamStreamError) as exc_info:
            await llm_service.open_stream("http://vllm:8000/v1/chat/completions", {}, {})

    assert exc_info.value.status_code == 400
    assert exc_info.value.body == {"detail": "bad request"}


@pytest.mark.asyncio
async def test_proxy_stream_maps_upstream_error_to_error_tuple(llm_service):
    from services.llm_service import UpstreamStreamError

    with patch.object(llm_service, "open_stream",
                      new=AsyncMock(side_effect=UpstreamStreamError(429, {"detail": "rate limited"}))):
        kind, status, body = await llm_service.proxy_stream(
            "http://vllm:8000/v1/chat/completions", {}, {}
        )
    assert (kind, status) == ("error", 429)
    assert body == {"detail": "rate limited"}


@pytest.mark.asyncio
async def test_proxy_stream_maps_transport_error_to_502(llm_service):
    with patch.object(llm_service, "open_stream",
                      new=AsyncMock(side_effect=httpx.ConnectError("unreachable"))):
        kind, status, body = await llm_service.proxy_stream(
            "http://vllm:8000/v1/chat/completions", {}, {}
        )
    assert (kind, status) == ("error", 502)
    assert body["error"]["type"] == "upstream_error"


# ── proxy_multipart — error mapping ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_proxy_multipart_returns_404_when_service_not_found(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", b"RIFF", "audio/wav")},
            data={"model": "missing-svc"},
        )
    assert status == 404
    assert body["error"]["type"] == "not_found"


@pytest.mark.asyncio
async def test_proxy_multipart_returns_503_when_mms_unavailable(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=ValueError("no endpoint"))):
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", b"RIFF", "audio/wav")},
            data={"model": "svc-1"},
        )
    assert status == 503
    assert body["error"]["type"] == "api_error"


@pytest.mark.asyncio
async def test_proxy_multipart_returns_502_on_connect_error(llm_service):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/audio/transcriptions", _STUB_SERVICE_INFO))), \
         patch("services.llm_service.httpx.AsyncClient") as mock_client:
        mock_client.return_value.__aenter__.return_value.post = AsyncMock(
            side_effect=httpx.ConnectError("unreachable")
        )
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", b"RIFF", "audio/wav")},
            data={"model": "svc-1"},
        )
    assert status == 502
    assert body["error"]["type"] == "upstream_error"


@pytest.mark.asyncio
async def test_proxy_multipart_emits_model_span_task_type_on_service_not_found(
    llm_service, capture_finalize_span,
):
    """Same task_type-null regression as proxy_traced(): resolve_upstream_url()
    failing here used to return before the "model" span (further down in
    proxy_multipart) was ever opened."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", b"RIFF", "audio/wav")},
            data={"model": "missing-svc"},
        )

    assert status == 404
    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "LLM"
    assert model_attrs["service_id"] == "missing-svc"
    # proxy_multipart() never opens a "request" span — this model span is
    # the ONLY span in the trace, so it must carry the failure itself or the
    # rejected request is untraceable as a failure anywhere in the pipeline.
    assert model_attrs["status"] == "failure"
    assert model_attrs["status_code"] == 404


@pytest.mark.asyncio
async def test_proxy_multipart_emits_model_span_task_type_on_tier_rejected(
    llm_service, capture_finalize_span,
):
    """Regression test for the model_name-loss bug: MMS has already resolved
    the real upstream model name by the time the tier gate rejects the
    request, so the 403's model span must carry it — not "unknown"."""
    mock_request = MagicMock()
    mock_request.headers.get.return_value = "tier-2"  # not in allowed_tiers

    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/audio/transcriptions", _STUB_SERVICE_INFO))):
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", b"RIFF", "audio/wav")},
            data={"model": "svc-1"},
            request=mock_request,
        )

    assert status == 403
    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "LLM"
    assert model_attrs["status"] == "failure"
    assert model_attrs["status_code"] == 403
    assert model_attrs["service_id"] == "svc-1"
    assert model_attrs["model_name"] == "google/gemma-4-E4B-it"

# routes._proxy_audio_upload's 25 MB cap has its own dedicated regression
# test in tests/test_audio_upload_span.py (pre-existing in this repo,
# already covers "emits a model span" + "still reaches proxy_multipart when
# under the cap" — no need to duplicate here).


# ── cached input tokens on the ai-inference span (LLM token pricing) ─────────

_VLLM_BODY_WITH_CACHE = {
    "choices": [],
    "model": "google/gemma-4-31B-it",
    "usage": {
        "prompt_tokens": 1200,
        "completion_tokens": 150,
        "total_tokens": 1350,
        "prompt_tokens_details": {"cached_tokens": 1024, "created_cache_tokens": 0, "multimodal_tokens": None},
    },
}


@pytest.mark.asyncio
async def test_proxy_traced_puts_cached_input_tokens_on_the_span(llm_service, capture_finalize_span):
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward",
                      new=AsyncMock(return_value=(200, _VLLM_BODY_WITH_CACHE))):
        await llm_service.proxy_traced("/v1/chat/completions", {"model": "svc-1", "messages": []})

    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["input_tokens"] == 1200
    assert infer_attrs["cached_input_tokens"] == 1024
    assert infer_attrs["output_tokens"] == 150

    from ai4i_core.context import get_llm_usage_cached_input_tokens
    assert get_llm_usage_cached_input_tokens() == 1024   # feeds the Prometheus metric


@pytest.mark.asyncio
async def test_proxy_traced_without_prompt_tokens_details_records_zero_cached(
    llm_service, capture_finalize_span,
):
    """vLLM without --enable-prompt-tokens-details sends prompt_tokens_details: null."""
    body = {**_VLLM_BODY_WITH_CACHE, "usage": {"prompt_tokens": 23, "completion_tokens": 9, "prompt_tokens_details": None}}
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(return_value=("http://vllm:8000/v1/chat/completions", _STUB_SERVICE_INFO))), \
         patch.object(llm_service, "forward", new=AsyncMock(return_value=(200, body))):
        await llm_service.proxy_traced("/v1/chat/completions", {"model": "svc-1", "messages": []})

    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["cached_input_tokens"] == 0


def test_record_stream_usage_records_cached_input_tokens(llm_service):
    infer_attrs = {}
    llm_service._record_stream_usage(
        'data: {"usage":{"prompt_tokens":1200,"completion_tokens":150,'
        '"prompt_tokens_details":{"cached_tokens":1024,"created_cache_tokens":16}}}',
        infer_attrs,
    )
    assert infer_attrs["cached_input_tokens"] == 1024   # created_cache_tokens is not a cache hit

    from ai4i_core.context import get_llm_usage_cached_input_tokens
    assert get_llm_usage_cached_input_tokens() == 1024


# ── _multipart_audio_minutes — audio-duration billing unit for ASR uploads ────

from services.llm_service import _multipart_audio_minutes  # noqa: E402


@pytest.mark.asyncio
async def test_multipart_audio_minutes_computes_real_duration_from_wav_bytes():
    files = {"file": ("clip.wav", _wav_bytes(6, sample_rate=8000), "audio/wav")}
    assert await _multipart_audio_minutes(files) == pytest.approx(6 / 60)


@pytest.mark.asyncio
async def test_multipart_audio_minutes_zero_when_file_key_missing():
    assert await _multipart_audio_minutes({}) == 0.0


@pytest.mark.asyncio
async def test_multipart_audio_minutes_zero_on_undecodable_bytes():
    """A corrupt/non-audio, non-ffprobe-parseable upload must not raise — it
    degrades to a 0-unit bill (logged) rather than 500ing or crashing the
    response."""
    files = {"file": ("clip.wav", b"not actually audio", "audio/wav")}
    assert await _multipart_audio_minutes(files) == 0.0


@pytest.mark.asyncio
async def test_multipart_audio_minutes_falls_back_to_ffprobe_for_m4a():
    """soundfile can't parse mp4-family containers — m4a must still bill a
    real duration via the ffprobe fallback, not silently bill 0 units."""
    import subprocess

    wav_bytes = _wav_bytes(3, sample_rate=8000)
    with tempfile.NamedTemporaryFile(suffix=".wav") as wav_f, \
         tempfile.NamedTemporaryFile(suffix=".m4a") as m4a_f:
        wav_f.write(wav_bytes)
        wav_f.flush()
        subprocess.run(
            ["ffmpeg", "-y", "-i", wav_f.name, "-c:a", "aac", m4a_f.name],
            check=True, capture_output=True,
        )
        m4a_bytes = m4a_f.read()

    files = {"file": ("clip.m4a", m4a_bytes, "audio/m4a")}
    assert await _multipart_audio_minutes(files) == pytest.approx(3 / 60, abs=0.01)


@pytest.mark.asyncio
async def test_multipart_audio_minutes_falls_back_to_last_packet_for_live_webm():
    """A live-recorded WebM (e.g. browser MediaRecorder output, muxed to a
    non-seekable stream) has no Duration element in its header — ffprobe
    reports "N/A" for format=duration on such a file even though it is
    complete. The real duration must still be recovered (via the last
    packet's timestamp), not silently billed as 0 units."""
    import subprocess

    wav_bytes = _wav_bytes(6, sample_rate=8000)
    with tempfile.NamedTemporaryFile(suffix=".wav") as wav_f:
        wav_f.write(wav_bytes)
        wav_f.flush()
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", wav_f.name, "-c:a", "libopus", "-f", "webm", "pipe:1"],
            check=True, capture_output=True,
        )
        webm_bytes = result.stdout

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", "-"],
        input=webm_bytes, capture_output=True,
    )
    assert probe.stdout.decode().strip() == "N/A"

    files = {"file": ("clip.webm", webm_bytes, "audio/webm")}
    assert await _multipart_audio_minutes(files) == pytest.approx(6 / 60, abs=0.01)


# ── proxy_multipart(task_type=...) — ASR classification threads through ──────

@pytest.mark.asyncio
async def test_proxy_multipart_asr_task_type_on_model_span_when_service_not_found(
    llm_service, capture_finalize_span,
):
    """/audio/transcriptions passes task_type="ASR" — the rejection-branch
    model span (opened before any ai-inference span exists) must carry it,
    not fall back to the proxy's "LLM" default."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        status, body = await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(1), "audio/wav")},
            data={"model": "missing-svc"},
            task_type="ASR",
        )

    assert status == 404
    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "ASR"


@pytest.mark.asyncio
async def test_proxy_multipart_defaults_to_llm_task_type_when_unspecified(
    llm_service, capture_finalize_span,
):
    """Sanity check: every pre-existing caller that omits task_type (the
    JSON-only callers never pass it) must be completely unaffected."""
    with patch.object(llm_service, "resolve_upstream_url",
                      new=AsyncMock(side_effect=LookupError("not found"))):
        await llm_service.proxy_multipart(
            "/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(1), "audio/wav")},
            data={"model": "missing-svc"},
        )

    model_attrs, _ = _capture_model_attrs(capture_finalize_span)
    assert model_attrs["task_type"] == "LLM"


# ── _forward_multipart_traced — the new ai-inference span for multipart ──────

@pytest.mark.asyncio
async def test_forward_multipart_traced_bills_real_audio_minutes_on_success(
    llm_service, capture_finalize_span,
):
    """The ai-inference span's input_tokens must be the uploaded clip's real
    duration in minutes (the ASR billing unit), computed from the file's own
    header — not a token count, since this is an audio upload, not text."""
    files = {"file": ("clip.wav", _wav_bytes(12, sample_rate=16000), "audio/wav")}
    with patch.object(llm_service, "_post_multipart",
                      new=AsyncMock(return_value=(200, {"text": "hello"}))):
        status, body = await llm_service._forward_multipart_traced(
            "/audio/transcriptions", "http://triton:8011/v1/audio/transcriptions",
            files, {"model": "indic-conformer"}, "indic-conformer", "indic-conformer-v1",
            _STUB_SERVICE_INFO, "ASR",
        )

    assert status == 200
    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    # traced_inference() lowercases task_type for the ai-inference span (see
    # trace/request_span.py) — the "model" span keeps the caller's exact
    # casing instead, which is covered separately above.
    assert infer_attrs["task_type"] == "asr"
    assert infer_attrs["service_id"] == "indic-conformer"
    assert infer_attrs["model_name"] == "indic-conformer-v1"
    assert infer_attrs["output_type"] == "text"
    assert infer_attrs["is_fallback"] is False
    assert infer_attrs["input_tokens"] == pytest.approx(12 / 60)
    assert infer_attrs["status"] != "failure"


@pytest.mark.asyncio
async def test_forward_multipart_traced_marks_ai_inference_span_failed_on_5xx(
    llm_service, capture_finalize_span,
):
    files = {"file": ("clip.wav", _wav_bytes(1), "audio/wav")}
    with patch.object(llm_service, "_post_multipart",
                      new=AsyncMock(return_value=(500, {"error": {"message": "boom"}}))):
        status, _ = await llm_service._forward_multipart_traced(
            "/audio/transcriptions", "http://triton:8011/v1/audio/transcriptions",
            files, {"model": "indic-conformer"}, "indic-conformer", "indic-conformer-v1",
            _STUB_SERVICE_INFO, "ASR",
        )

    assert status == 500
    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["status"] == "failure"
    assert infer_attrs["status_code"] == 500
    # A failed upstream call must never be billed — the PPU consumer only
    # gates on total_tokens, not on status/status_code.
    assert infer_attrs["input_tokens"] == 0


@pytest.mark.asyncio
async def test_forward_multipart_traced_marks_is_fallback_true_when_requested(
    llm_service, capture_finalize_span,
):
    files = {"file": ("clip.wav", _wav_bytes(1), "audio/wav")}
    with patch.object(llm_service, "_post_multipart",
                      new=AsyncMock(return_value=(200, {"text": "hi"}))):
        await llm_service._forward_multipart_traced(
            "/audio/transcriptions", "http://triton:8011/v1/audio/transcriptions",
            files, {"model": "fb-svc"}, "fb-svc", "fb-model",
            _STUB_SERVICE_INFO, "ASR", is_fallback=True,
        )

    infer_attrs, _ = _capture_ai_inference_attrs(capture_finalize_span)
    assert infer_attrs["is_fallback"] is True


# ── _multipart_with_fallbacks — failover attempt is traced/billed the same ───

@pytest.mark.asyncio
async def test_multipart_with_fallbacks_retries_and_bills_the_fallback(
    llm_service, capture_finalize_span,
):
    """A 5xx from the primary service must move the upload to its Application
    fallback, and that second attempt must go through the same traced/billed
    path (is_fallback=True) as the primary — not a bare, untraced retry."""
    fb_service_info = {**_STUB_SERVICE_INFO, "adapter_config": {"model_name": "fallback-model"}}

    with patch.object(llm_service, "_post_multipart",
                      new=AsyncMock(side_effect=[
                          (500, {"error": {"message": "primary down"}}),
                          (200, {"text": "ok from fallback"}),
                      ])), \
         patch("services.llm_service.get_fallbacks", new=AsyncMock(return_value=["fb-svc"])), \
         patch.object(llm_service, "_prepare_request", new=AsyncMock(return_value=(
             "http://triton:9000/audio/transcriptions", "fb-svc", "fallback-model",
             {"model": "fallback-model"}, fb_service_info,
         ))):
        status, body = await llm_service._multipart_with_fallbacks(
            "/audio/transcriptions",
            "http://triton:8011/v1/audio/transcriptions",
            {"file": ("clip.wav", _wav_bytes(1), "audio/wav")},
            {"model": "primary-svc"},
            "primary-svc",
            _STUB_SERVICE_INFO,
            request=None,
            task_type="ASR",
        )

    assert status == 200
    assert body == {"text": "ok from fallback"}
    # Two ai-inference spans: primary (failed) then fallback (succeeded).
    ai_spans = [attrs for attrs, _ in capture_finalize_span if "input_type" in attrs]
    assert len(ai_spans) == 2
    assert ai_spans[0]["is_fallback"] is False
    assert ai_spans[0]["status"] == "failure"
    # The failed primary attempt must bill 0 units — only the fallback that
    # actually transcribed the clip should be billed, not both.
    assert ai_spans[0]["input_tokens"] == 0
    assert ai_spans[1]["is_fallback"] is True
    assert ai_spans[1]["service_id"] == "fb-svc"
    assert ai_spans[1]["task_type"] == "asr"  # ai-inference span lowercases task_type
    assert ai_spans[1]["input_tokens"] == pytest.approx(1 / 60)
