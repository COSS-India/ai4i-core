"""Application service fallback (AI4IDS-3488): which failures fail over, the
Orchestrator and LLM proxy retry loops, the 503 mapping, and the Redis read."""

import asyncio
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

sys.path.insert(0, ".")

import services.service_fallback as service_fallback
from orchestrator.orchestrator import Orchestrator
from utils.failover import AllServicesUnavailableError, UpstreamUnavailableError, is_unavailable
from utils.http_status import http_status_for


def _run(coro):
    return asyncio.run(coro)


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://triton/infer")
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(code, request=request))


# ── Which failures fail over ──────────────────────────────────────────────────

@pytest.mark.parametrize(
    "exc, expected",
    [
        (httpx.ReadTimeout("t"), True),
        (httpx.ConnectError("c"), True),
        (_status_error(503), True),
        (_status_error(400), False),
        (ValueError("bad input"), False),
        (LookupError("Triton endpoint not found"), False),
    ],
)
def test_is_unavailable(exc, expected):
    assert is_unavailable(exc) is expected


def test_status_mapping():
    assert http_status_for(UpstreamUnavailableError("x")) == 502  # no fallback → as before
    assert http_status_for(AllServicesUnavailableError("nmt-a", ["nmt-a", "nmt-b"])) == 503


# ── Orchestrator loop ─────────────────────────────────────────────────────────

def _orchestrator() -> Orchestrator:
    with patch("orchestrator.orchestrator.InferenceServerResolver"):
        return Orchestrator()


def _info(service_id: str, tier_ids=()) -> dict:
    return {"serviceId": service_id, "name": service_id, "tier_ids": list(tier_ids)}


def _task_service(result=None, exc=None, completed_groups=0) -> MagicMock:
    svc = MagicMock(completed_groups=completed_groups)
    svc.process = AsyncMock(side_effect=exc, return_value=result)
    return svc


def _wire(orch: Orchestrator, services: dict, infos: dict | None = None) -> None:
    async def resolve(payload, *, is_fallback: bool = False):
        sid = payload["config"]["serviceId"]
        if sid not in services:
            raise LookupError(f"Service {sid} not found")
        return (infos or {}).get(sid) or _info(sid)

    orch._resolve_service_and_model = resolve
    orch._get_task_service = lambda info: services[info["serviceId"]]


def _unreachable():
    return UpstreamUnavailableError("nmt: Triton inference call failed")


PAYLOAD = {"task_type": "nmt", "config": {"serviceId": "nmt-a"}, "input": [{"source": "hi"}]}


def _run_loop(orch, fallbacks, request=None):
    with patch("orchestrator.orchestrator.get_fallbacks", AsyncMock(return_value=fallbacks)) as get:
        return _run(orch._run_with_fallbacks(PAYLOAD, _info("nmt-a"), request)), get


def test_success_never_reads_the_fallback_map():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service({"output": ["a"]}), "nmt-b": _task_service({"output": ["b"]})})
    (served, _, response), get = _run_loop(orch, ["nmt-b"])
    assert served["serviceId"] == "nmt-a" and response == {"output": ["a"]}
    get.assert_not_called()


def test_unreachable_primary_moves_to_fallback():
    orch = _orchestrator()
    fallback = _task_service({"output": ["b"]})
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": fallback})
    (served, svc, response), _ = _run_loop(orch, ["nmt-b"])
    assert served["serviceId"] == "nmt-b" and svc is fallback and response == {"output": ["b"]}
    assert fallback.process.call_args.args[0]["config"]["serviceId"] == "nmt-b"


def test_client_error_is_returned_without_fallback():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=ValueError("bad input")), "nmt-b": _task_service({})})
    with pytest.raises(ValueError):
        _run_loop(orch, ["nmt-b"])


def test_no_fallback_configured_raises_as_today():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable())})
    with pytest.raises(UpstreamUnavailableError):
        _run_loop(orch, [])


def test_already_answered_groups_are_never_rerun():
    # per_item tasks: group 1 was billed, group 2 failed → no fallback, no double billing
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable(), completed_groups=1), "nmt-b": _task_service({})})
    with pytest.raises(UpstreamUnavailableError):
        (_, get) = _run_loop(orch, ["nmt-b"])


def test_fallbacks_tried_in_order_and_ineligible_one_skipped():
    orch = _orchestrator()
    second = _task_service({"output": ["c"]})
    request = MagicMock(headers={"X-Tier-ID": "gold"})
    _wire(
        orch,
        {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service({}), "nmt-c": second},
        infos={"nmt-b": _info("nmt-b", tier_ids=["silver"])},  # out of the caller's Tier
    )
    (served, _, _), _ = _run_loop(orch, ["nmt-unknown", "nmt-b", "nmt-c"], request)
    assert served["serviceId"] == "nmt-c"


def test_fallback_rejecting_the_input_returns_that_error():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service(exc=ValueError("too long"))})
    with pytest.raises(ValueError):
        _run_loop(orch, ["nmt-b"])


def test_fallback_that_partly_answered_stops_the_chain():
    # per_item fallback billed group 1 then failed: the next fallback must not re-bill it
    orch = _orchestrator()
    second = _task_service({"output": ["c"]})
    _wire(orch, {
        "nmt-a": _task_service(exc=_unreachable()),
        "nmt-b": _task_service(exc=_unreachable(), completed_groups=1),
        "nmt-c": second,
    })
    with pytest.raises(AllServicesUnavailableError):
        _run_loop(orch, ["nmt-b", "nmt-c"])
    second.process.assert_not_called()


def test_every_service_failing_is_503():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service(exc=_unreachable())})
    with pytest.raises(AllServicesUnavailableError) as exc:
        _run_loop(orch, ["nmt-b"])
    assert "nmt-a, nmt-b" in str(exc.value)


# ── Request span: sent_to_fallback (the PPU consumer writes it to usage_events) ──

def _route(orch, fallbacks):
    """route_inference with the request span stubbed: returns (span attrs, result or error)."""
    from contextlib import contextmanager

    attrs = {}

    @contextmanager
    def span(*args, **kwargs):
        yield attrs

    orch._validate_task_type = lambda task_type: None
    orch._enforce_tier_gate = lambda info, request: None
    with patch("orchestrator.orchestrator.traced_span", span), \
            patch("orchestrator.orchestrator.get_context_attributes", return_value={}), \
            patch("orchestrator.orchestrator.get_endpoint_path", return_value="/api/v1/nmt/inference"), \
            patch("orchestrator.orchestrator.get_fallbacks", AsyncMock(return_value=fallbacks)):
        try:
            return attrs, _run(orch.route_inference(PAYLOAD, None))
        except Exception as exc:
            return attrs, exc


def test_triton_fallback_answer_marks_the_request_span():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service({"output": ["b"]})})
    attrs, _ = _route(orch, ["nmt-b"])
    assert (attrs["service_id"], attrs["sent_to_fallback"], attrs["requested_service_id"]) == ("nmt-b", True, "nmt-a")


def test_triton_primary_answer_leaves_the_span_unmarked():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service({"output": ["a"]})})
    attrs, _ = _route(orch, ["nmt-b"])
    assert attrs["service_id"] == "nmt-a" and "sent_to_fallback" not in attrs


def test_triton_fallback_4xx_still_counts_as_sent_to_fallback_like_llm():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service(exc=ValueError("too long"))})
    attrs, err = _route(orch, ["nmt-b"])
    assert isinstance(err, ValueError) and http_status_for(err) == 400
    assert (attrs["service_id"], attrs["sent_to_fallback"], attrs["requested_service_id"]) == ("nmt-b", True, "nmt-a")


def test_triton_fallback_5xx_still_counts_as_sent_to_a_fallback():
    # The request was sent to the fallback: flagged, but the span keeps the
    # requested service, as nothing served it.
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service(exc=RuntimeError("bad config"))})
    attrs, err = _route(orch, ["nmt-b"])
    assert isinstance(err, RuntimeError) and http_status_for(err) == 502
    assert (attrs["service_id"], attrs["sent_to_fallback"], attrs["requested_service_id"]) == ("nmt-a", True, "nmt-a")


def test_triton_every_fallback_failing_is_a_503_sent_to_a_fallback():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable()), "nmt-b": _task_service(exc=_unreachable())})
    attrs, err = _route(orch, ["nmt-b"])
    assert isinstance(err, AllServicesUnavailableError) and http_status_for(err) == 503
    assert (attrs["service_id"], attrs["sent_to_fallback"], attrs["requested_service_id"]) == ("nmt-a", True, "nmt-a")


def test_triton_fallbacks_only_skipped_were_never_sent_the_request():
    orch = _orchestrator()
    _wire(orch, {"nmt-a": _task_service(exc=_unreachable())})   # nmt-b no longer resolves
    attrs, err = _route(orch, ["nmt-b"])
    assert isinstance(err, AllServicesUnavailableError)
    assert "sent_to_fallback" not in attrs


# ── is_fallback (AI4IDS-3769): told apart on the model/ai-inference spans ──────

def _resolve_model_span(orch, payload, *, is_fallback=False):
    """Call the real (unstubbed) _resolve_service_and_model and capture the
    'model' span attrs it writes, same technique as _route() above."""
    from contextlib import contextmanager

    attrs = {}

    @contextmanager
    def span(*args, **kwargs):
        yield attrs

    with patch("orchestrator.orchestrator.traced_span", span), \
            patch("orchestrator.orchestrator.get_context_attributes", return_value={}):
        info = _run(orch._resolve_service_and_model(payload, is_fallback=is_fallback))
    return attrs, info


def test_triton_model_span_is_fallback_false_for_the_primary_resolve():
    orch = _orchestrator()
    orch.inference_server_resolver.resolve_service = AsyncMock(
        return_value={"name": "m", "is_published": True, "tier_ids": []}
    )
    attrs, info = _resolve_model_span(orch, PAYLOAD)
    assert attrs["is_fallback"] is False and info["is_fallback"] is False


def test_triton_model_span_is_fallback_true_for_a_fallback_resolve():
    orch = _orchestrator()
    orch.inference_server_resolver.resolve_service = AsyncMock(
        return_value={"name": "m", "is_published": True, "tier_ids": []}
    )
    attrs, info = _resolve_model_span(orch, PAYLOAD, is_fallback=True)
    assert attrs["is_fallback"] is True and info["is_fallback"] is True


def test_triton_ai_inference_span_carries_is_fallback_from_service_info():
    # run_inference (task_service.py) reads serviceInfo["is_fallback"] and
    # copies it onto the ai-inference span the PPU consumer bills on — the
    # "model" span tests above don't exercise that second copy.
    from contextlib import asynccontextmanager

    from services.base.task_service import BaseTaskService

    def run_inference_span(service_info):
        svc = BaseTaskService.__new__(BaseTaskService)
        svc.service_info = service_info
        svc.task_name = "NMT"
        svc.logger = MagicMock()
        svc.payload_key = "input"
        svc.TRITON_CALL_MODE = "batch"
        svc.convert_payload_to_triton_format = AsyncMock(return_value=([], ["OUTPUT_TEXT"]))
        svc._call_triton_inference = AsyncMock(return_value={})
        svc.convert_triton_output_to_task_format = AsyncMock(return_value=[{"target": "hi"}])
        captured = {}

        @asynccontextmanager
        async def fake_traced_inference(payload, task_name, logger):
            ctx = {}
            yield ctx
            captured.update(ctx)

        payload = {"task_type": "nmt", "input": [{"source": "hi"}], "config": {}}
        with patch("trace.request_span.traced_inference", fake_traced_inference):
            _run(svc.run_inference(payload, service_info))
        return captured

    primary = run_inference_span({"name": "nmt-a", "endpoint": "http://triton/infer", "serviceId": "nmt-a", "is_fallback": False})
    fallback = run_inference_span({"name": "nmt-b", "endpoint": "http://triton/infer", "serviceId": "nmt-b", "is_fallback": True})
    assert primary["is_fallback"] is False
    assert fallback["is_fallback"] is True


def test_resolved_service_info_is_a_distinct_object_per_call():
    # Pins the fix in orchestrator.py: resolve_service() returns the same
    # cached dict by reference on a cache hit (InferenceServerResolver's
    # _memory_cache), so the orchestrator must build a new dict instead of
    # mutating it — otherwise one caller's is_fallback/serviceId leaks onto
    # every other caller resolving the same service_id, including a primary
    # and a concurrent fallback request sharing one cached object.
    orch = _orchestrator()
    shared_cached_dict = {"name": "m", "is_published": True, "tier_ids": []}
    orch.inference_server_resolver.resolve_service = AsyncMock(return_value=shared_cached_dict)

    _, first = _resolve_model_span(orch, PAYLOAD)
    _, second = _resolve_model_span(orch, PAYLOAD, is_fallback=True)

    assert first is not second
    first["is_fallback"] = "mutated"
    assert second["is_fallback"] is True


def test_mark_served_by_fallback_keeps_the_requested_service():
    from types import SimpleNamespace

    request = SimpleNamespace(state=SimpleNamespace(service_id="llm-a"))
    service_fallback.mark_served_by_fallback(request, "llm-a", "llm-b")
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-b", "llm-a")
    service_fallback.mark_served_by_fallback(None, "llm-a", "llm-b")   # no request: nothing to mark


def test_llm_request_span_carries_the_fallback_only_when_one_answered():
    from types import SimpleNamespace

    import routes.inference as inference_routes

    def seeded(state):
        attrs = {}
        request = SimpleNamespace(url=SimpleNamespace(path="/api/v1/chat/completions"), method="POST", state=state)
        with patch("routes.inference.get_context_attributes", return_value={}):
            inference_routes._seed_llm_request_attrs(attrs, request)
        return attrs

    marked = seeded(SimpleNamespace(service_id="llm-b", requested_service_id="llm-a"))
    assert (marked["service_id"], marked["sent_to_fallback"], marked["requested_service_id"]) == ("llm-b", True, "llm-a")
    # Every fallback failed: still sent to one, and the span keeps the requested service.
    all_failed = seeded(SimpleNamespace(service_id="llm-a", requested_service_id="llm-a"))
    assert (all_failed["service_id"], all_failed["sent_to_fallback"]) == ("llm-a", True)
    assert "sent_to_fallback" not in seeded(SimpleNamespace(service_id="llm-a"))


# ── Redis read ────────────────────────────────────────────────────────────────

def _redis(value=None, exc=None):
    redis = MagicMock()
    redis.get = AsyncMock(return_value=value, side_effect=exc)
    return redis


def test_get_fallbacks_reads_the_application_key():
    with patch.object(service_fallback, "get_application_id", return_value="42"), \
            patch.object(service_fallback, "_get_redis", return_value=_redis('{"nmt-a": ["nmt-b", "nmt-a", ""]}')) as r:
        assert _run(service_fallback.get_fallbacks("nmt-a")) == ["nmt-b"]
        assert _run(service_fallback.get_fallbacks("nmt-x")) == []
    r.return_value.get.assert_called_with("auth:app:42:service_fallbacks")


def test_get_fallbacks_without_application_or_redis_is_empty():
    with patch.object(service_fallback, "get_application_id", return_value=None):
        assert _run(service_fallback.get_fallbacks("nmt-a")) == []
    with patch.object(service_fallback, "get_application_id", return_value="42"), \
            patch.object(service_fallback, "_get_redis", return_value=_redis(exc=ConnectionError("down"))):
        assert _run(service_fallback.get_fallbacks("nmt-a")) == []


# ── LLM proxy: buffered and streaming ─────────────────────────────────────────

PATH = "/v1/chat/completions"


def _proxy(upstreams: dict):
    """upstreams: service_id -> (status, body) of its upstream; a service not
    listed does not resolve (LLMProxyError 404 from _prepare_request)."""
    from services.guardrail import GuardrailContext
    from services.llm_service import LLMProxyError, OpenAIProxyService

    proxy = OpenAIProxyService()

    async def prepare(path, payload, request=None, **_kwargs):
        sid = payload["model"]
        if sid not in upstreams:
            raise LLMProxyError(404, {"detail": f"Service '{sid}' not found"}, service_id=sid)
        return f"http://{sid}/v1", sid, f"{sid}-model", {**payload, "model": f"{sid}-model"}, {"id": sid}

    async def forward(path, url, service_id, model_name, payload, service_info, *, is_fallback: bool = False, **_kwargs):
        return upstreams[service_id]

    async def stream(path, payload, service_info):
        status, body = upstreams[service_info["id"]]
        return ("stream", 200, body) if status == 200 else ("error", status, body)

    proxy._prepare_request = prepare
    proxy._forward_traced = AsyncMock(side_effect=forward)
    proxy.proxy_stream = AsyncMock(side_effect=stream)
    patches = [
        patch("services.llm_service.build_guardrail_context", AsyncMock(return_value=GuardrailContext())),
        patch("services.llm_service.set_llm_usage_model_id"),
    ]
    return proxy, patches


def _with(patches, fallbacks, coro):
    with patch("services.llm_service.get_fallbacks", AsyncMock(return_value=fallbacks)) as get:
        for p in patches:
            p.start()
        try:
            return _run(coro), get
        finally:
            for p in patches:
                p.stop()


def test_llm_buffered_moves_to_fallback_on_5xx():
    proxy, patches = _proxy({"llm-a": (502, {"detail": "down"}), "llm-b": (200, {"choices": []})})
    request = MagicMock()
    (status, body), _ = _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, request))
    assert (status, body) == (200, {"choices": []})
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-b", "llm-a")
    assert [c.args[2] for c in proxy._forward_traced.call_args_list] == ["llm-a", "llm-b"]
    assert proxy._forward_traced.call_args_list[1].args[4]["model"] == "llm-b-model"


def test_llm_buffered_is_fallback_true_only_on_the_fallback_call():
    proxy, patches = _proxy({"llm-a": (502, {"detail": "down"}), "llm-b": (200, {"choices": []})})
    request = MagicMock()
    _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, request))
    calls = proxy._forward_traced.call_args_list
    assert calls[0].kwargs.get("is_fallback", False) is False
    assert calls[1].kwargs.get("is_fallback") is True


def test_llm_buffered_fallback_4xx_counts_as_sent_to_fallback():
    proxy, patches = _proxy({"llm-a": (502, {}), "llm-b": (400, {"detail": "too long"})})
    request = MagicMock()
    (status, _), _ = _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, request))
    assert status == 400
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-b", "llm-a")


def test_llm_buffered_4xx_never_reads_the_fallback_map():
    proxy, patches = _proxy({"llm-a": (400, {"detail": "bad"}), "llm-b": (200, {})})
    (status, body), get = _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, None))
    assert (status, body) == (400, {"detail": "bad"})
    get.assert_not_called()


def test_llm_buffered_unresolvable_fallback_is_skipped_and_all_failing_is_503():
    proxy, patches = _proxy({"llm-a": (502, {}), "llm-c": (503, {})})
    (status, body), _ = _with(patches, ["llm-b", "llm-c"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, None))
    assert status == 503 and body["error"]["type"] == "all_services_unavailable"
    assert [c.args[2] for c in proxy._forward_traced.call_args_list] == ["llm-a", "llm-c"]


def test_llm_every_fallback_skipped_is_503_like_triton():
    from types import SimpleNamespace

    proxy, patches = _proxy({"llm-a": (502, {})})  # llm-b does not resolve
    request = SimpleNamespace(state=SimpleNamespace(service_id="llm-a"))
    (status, body), _ = _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, request))
    assert status == 503 and body["error"]["type"] == "all_services_unavailable"
    assert not hasattr(request.state, "requested_service_id")   # never sent to a fallback


def test_llm_every_fallback_failing_is_still_sent_to_a_fallback():
    from types import SimpleNamespace

    proxy, patches = _proxy({"llm-a": (502, {}), "llm-b": (503, {})})
    request = SimpleNamespace(state=SimpleNamespace(service_id="llm-a"))
    (status, _), _ = _with(patches, ["llm-b"], proxy.proxy_traced(PATH, {"model": "llm-a", "messages": []}, request))
    assert status == 503
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-a", "llm-a")


def test_llm_failure_reason_is_classified():
    from services.llm_service import OpenAIProxyService

    async def run(exc):
        proxy = OpenAIProxyService()
        proxy.forward = AsyncMock(side_effect=exc)
        status, _ = await proxy._forward_traced(PATH, "http://llm-a/v1", "llm-a", "m", {"model": "m"}, {})
        return status, proxy._failure_reason

    assert _run(run(httpx.ReadTimeout("slow"))) == (502, "timeout")
    assert _run(run(httpx.ConnectError("refused"))) == (502, "unreachable")


def test_llm_stream_moves_to_fallback_before_first_byte():
    proxy, patches = _proxy({"llm-a": (502, {"error": "down"}), "llm-b": (200, "sse-generator")})
    request = MagicMock()
    (kind, status, result, ctx), _ = _with(
        patches, ["llm-b"], proxy.proxy_traced_stream(PATH, {"model": "llm-a", "messages": [], "stream": True}, request)
    )
    assert (kind, status) == ("stream", 200)
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-b", "llm-a")
    assert ctx["started_at"] <= time.time()  # the route's request span measures from before the first attempt
    assert proxy.proxy_stream.call_args_list[1].kwargs["payload"]["model"] == "llm-b-model"


def _agen(lines):
    async def gen():
        for line in lines:
            yield line
    return gen()


async def _drain(gen):
    async for _ in gen:
        pass


def _capture_spans_and_run_stream(upstreams, fallbacks, request):
    """Patch services.llm_service's traced_span/traced_inference to capture
    every span's attrs (in call order), run proxy_traced_stream, then drain
    the returned generator so its model/ai-inference spans actually open."""
    from contextlib import asynccontextmanager, contextmanager

    proxy, patches = _proxy(upstreams)
    captured = []

    @contextmanager
    def span(*args, **kwargs):
        attrs = {}
        captured.append(attrs)
        yield attrs

    @asynccontextmanager
    async def fake_traced_inference(payload, task_name, logger, start_time=None):
        ctx = {}
        yield ctx
        captured.append(ctx)

    with patch("services.llm_service.get_fallbacks", AsyncMock(return_value=fallbacks)):
        for p in patches:
            p.start()
        try:
            with patch("services.llm_service.traced_span", span), \
                    patch("services.llm_service.traced_inference", fake_traced_inference):
                kind, status, result, ctx = _run(
                    proxy.proxy_traced_stream(PATH, {"model": "llm-a", "messages": [], "stream": True}, request)
                )
                if kind == "stream":
                    _run(_drain(result))
        finally:
            for p in patches:
                p.stop()
    return kind, status, captured


def test_llm_stream_primary_success_is_fallback_false():
    _, _, captured = _capture_spans_and_run_stream(
        {"llm-a": (200, _agen(["data: [DONE]\n\n"]))}, [], MagicMock()
    )
    assert captured[-1]["is_fallback"] is False


def test_llm_stream_fallback_marks_is_fallback_true():
    _, _, captured = _capture_spans_and_run_stream(
        {"llm-a": (502, {"error": "down"}), "llm-b": (200, _agen(["data: [DONE]\n\n"]))}, ["llm-b"], MagicMock()
    )
    assert captured[-1]["is_fallback"] is True


def test_llm_stream_all_failing_is_503():
    proxy, patches = _proxy({"llm-a": (502, {}), "llm-b": (502, {})})
    (kind, status, result, _), _ = _with(
        patches, ["llm-b"], proxy.proxy_traced_stream(PATH, {"model": "llm-a", "messages": [], "stream": True}, None)
    )
    assert (kind, status) == ("error", 503) and result["error"]["type"] == "all_services_unavailable"


def test_llm_stream_every_fallback_failing_is_still_sent_to_a_fallback():
    from types import SimpleNamespace

    proxy, patches = _proxy({"llm-a": (502, {}), "llm-b": (502, {})})
    request = SimpleNamespace(state=SimpleNamespace(service_id="llm-a"))
    (kind, status, _, _), _ = _with(
        patches, ["llm-b"], proxy.proxy_traced_stream(PATH, {"model": "llm-a", "messages": [], "stream": True}, request)
    )
    assert (kind, status) == ("error", 503)
    assert (request.state.service_id, request.state.requested_service_id) == ("llm-a", "llm-a")


# ── Stream start: headers and first line are time-limited ─────────────────────

class _FakeResponse:
    def __init__(self, lines, first_line_delay=0.0, status_code=200):
        self.lines, self.first_line_delay, self.status_code, self.closed = lines, first_line_delay, status_code, False

    async def aiter_lines(self):
        await asyncio.sleep(self.first_line_delay)
        for line in self.lines:
            yield line

    async def aread(self):
        return b"{}"

    async def aclose(self):
        self.closed = True


class _FakeClient:
    def __init__(self, response, send_delay=0.0):
        self.response, self.send_delay, self.closed = response, send_delay, False

    def build_request(self, *args, **kwargs):
        return object()

    async def send(self, request, stream=True):
        await asyncio.sleep(self.send_delay)
        return self.response

    async def aclose(self):
        self.closed = True


def _stream_proxy(client):
    from services.llm_service import OpenAIProxyService

    proxy = OpenAIProxyService()
    proxy.timeout = 0.05
    return proxy, patch("services.llm_service.httpx.AsyncClient", lambda *a, **k: client)


def test_stream_hung_headers_is_a_502_error():
    client = _FakeClient(_FakeResponse(["data: x"]), send_delay=1)
    proxy, p = _stream_proxy(client)
    with p:
        kind, status, body = _run(proxy.proxy_stream("http://llm/v1/chat/completions", {"model": "m"}, {}))
    assert (kind, status) == ("error", 502) and client.closed


def test_stream_hung_first_line_is_a_502_error():
    response = _FakeResponse(["data: x"], first_line_delay=1)
    client = _FakeClient(response)
    proxy, p = _stream_proxy(client)
    with p:
        kind, status, body = _run(proxy.proxy_stream("http://llm/v1/chat/completions", {"model": "m"}, {}))
    assert (kind, status) == ("error", 502) and response.closed and client.closed


def test_stream_first_line_is_re_yielded_and_nothing_is_lost():
    response = _FakeResponse(["data: a", "", "data: [DONE]"])
    client = _FakeClient(response)
    proxy, p = _stream_proxy(client)

    async def run():
        kind, status, gen = await proxy.proxy_stream("http://llm/v1/chat/completions", {"model": "m"}, {})
        return kind, status, [line async for line in gen]

    with p:
        kind, status, lines = _run(run())
    assert (kind, status) == ("stream", 200)
    assert lines == ["data: a\n", "\n", "data: [DONE]\n"]
    assert response.closed and client.closed


# ── Audio uploads fail over too ───────────────────────────────────────────────

def _multipart_proxy(upstreams: dict):
    from services.llm_service import LLMProxyError, OpenAIProxyService

    proxy = OpenAIProxyService()

    async def resolve(service_id, path):
        return f"http://{service_id}/v1", {"id": service_id, "adapter_config": {"model_name": f"{service_id}-model"}}

    async def prepare(path, payload, request=None, **_kwargs):
        sid = payload["model"]
        if sid not in upstreams:
            raise LLMProxyError(404, {"detail": "not found"}, service_id=sid)
        return f"http://{sid}/v1", sid, f"{sid}-model", {**payload, "model": f"{sid}-model"}, {"id": sid}

    async def post(path, url, files, data, service_info):
        return upstreams[url.split("//")[1].split("/")[0]]

    proxy.resolve_upstream_url = resolve
    proxy._prepare_request = prepare
    proxy._post_multipart = AsyncMock(side_effect=post)
    return proxy


FILES = {"file": ("a.wav", b"\x00\x01", "audio/wav")}


def test_multipart_moves_to_fallback_on_5xx_with_the_same_file():
    proxy = _multipart_proxy({"llm-a": (502, {"error": "down"}), "llm-b": (200, {"text": "hi"})})
    request = MagicMock(headers={})
    with patch("services.llm_service.get_fallbacks", AsyncMock(return_value=["llm-b"])):
        status, body = _run(proxy.proxy_multipart("/v1/audio/transcriptions", files=FILES, data={"model": "llm-a"}, request=request))
    assert (status, body) == (200, {"text": "hi"})
    calls = proxy._post_multipart.call_args_list
    assert [c.args[3]["model"] for c in calls] == ["llm-a-model", "llm-b-model"]
    assert all(c.args[2] is FILES for c in calls)
    assert request.state.service_id == "llm-b"


def test_multipart_fallback_model_span_marks_is_fallback_true():
    from contextlib import contextmanager

    proxy = _multipart_proxy({"llm-a": (502, {"error": "down"}), "llm-b": (200, {"text": "hi"})})
    request = MagicMock(headers={})
    captured = []

    @contextmanager
    def span(*args, **kwargs):
        attrs = {}
        captured.append(attrs)
        yield attrs

    with patch("services.llm_service.traced_span", span), \
            patch("services.llm_service.get_fallbacks", AsyncMock(return_value=["llm-b"])):
        _run(proxy.proxy_multipart("/v1/audio/transcriptions", files=FILES, data={"model": "llm-a"}, request=request))

    # captured[0]: primary's "model" span (proxy_multipart, no is_fallback kwarg)
    # captured[-1]: the fallback's "model" span (_multipart_with_fallbacks)
    assert captured[0]["is_fallback"] is False
    assert captured[-1]["is_fallback"] is True


def test_multipart_4xx_never_reads_the_fallback_map_and_all_failing_is_503():
    proxy = _multipart_proxy({"llm-a": (400, {"error": "bad"})})
    with patch("services.llm_service.get_fallbacks", AsyncMock(return_value=["llm-b"])) as get:
        status, body = _run(proxy.proxy_multipart("/v1/audio/transcriptions", files=FILES, data={"model": "llm-a"}))
    assert (status, body) == (400, {"error": "bad"})
    get.assert_not_called()

    proxy = _multipart_proxy({"llm-a": (502, {}), "llm-b": (503, {})})
    with patch("services.llm_service.get_fallbacks", AsyncMock(return_value=["llm-b"])):
        status, body = _run(proxy.proxy_multipart("/v1/audio/transcriptions", files=FILES, data={"model": "llm-a"}))
    assert status == 503 and body["error"]["type"] == "all_services_unavailable"


# ── Triton call: what the task service raises ─────────────────────────────────

def _triton_client(post):
    client = MagicMock()
    client.post = AsyncMock(side_effect=post)
    return client


def _triton_response(code: int) -> httpx.Response:
    return httpx.Response(code, request=httpx.Request("POST", "http://triton/infer"), json={})


def _call_triton(post):
    from services.base.task_service import BaseTaskService

    svc = BaseTaskService(service_info={"name": "m"})
    with patch("services.base.task_service._get_triton_client", return_value=_triton_client(post)):
        return _run(svc._call_triton_inference("http://triton/infer", [{"name": "x"}], ["out"]))


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), lambda *a, **k: _triton_response(503)])
def test_triton_unreachable_or_5xx_is_marked_for_failover(failure):
    with pytest.raises(UpstreamUnavailableError) as exc:
        _call_triton(failure)
    assert http_status_for(exc.value) == 502  # unchanged for the client when no fallback exists


def test_triton_404_stays_a_client_404():
    with pytest.raises(RuntimeError) as exc:
        _call_triton(lambda *a, **k: _triton_response(404))
    assert type(exc.value) is RuntimeError and type(exc.value.__cause__) is LookupError
    assert http_status_for(exc.value) == 404


# ── Streaming spans measure from before the first line was awaited ────────────

def test_traced_span_measures_from_an_earlier_start():
    from trace.request_span import traced_span

    with traced_span("request", root=True, start_time=time.time() - 1.5) as attrs:
        pass
    assert attrs["total_time_ms"] >= 1500
