"""
Unit tests for the calls on a stored OpenAI Responses API response
(proxy_traced with the service recorded by POST /responses):
GET / cancel / DELETE /responses/{id} and GET /responses/{id}/input_items.

Uses the POST /responses harness of test_responses.py (mocked upstream,
stubbed resolver, recorded ai-inference spans) and the in-memory Redis that
conftest.py gives every test. ``caller`` sets who is calling, as the
gateway's headers would.
"""
import asyncio
import json
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import httpx
import pytest

from services import background_billing, guardrail, llm_service, response_store
from services.guardrail import GuardrailContext
from test_responses import _fake_mask, _reply, _service, _sse, _stream_events, harness  # noqa: F401

_BASE = "http://llm-host:8000/v1/responses"
# The harness routes every httpx.AsyncClient to the mocked model.
_RealAsyncClient = httpx.AsyncClient


@pytest.fixture
def caller(monkeypatch):
    """The caller response_store sees; change its keys to switch caller."""
    who = {"tenant": "1", "app": "10", "user": "u-1"}
    monkeypatch.setattr(response_store, "get_tenant_id", lambda: who["tenant"])
    monkeypatch.setattr(response_store, "get_application_id", lambda: who["app"])
    monkeypatch.setattr(response_store, "_caller_user_id", lambda: who["user"])
    return who


class _Model:
    """A model server that keeps responses: POST makes one, GET returns its
    current state (``states`` in order, the last one repeated), cancel and
    DELETE answer as OpenAI's do."""

    def __init__(self, created: Dict[str, Any], states: List[Dict[str, Any]] = (), routes=None):
        self.created, self.states, self.routes = created, list(states), routes or {}
        self.calls: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = (request.method, request.url.path)
        if key in self.routes:
            status, body = self.routes[key]
            return httpx.Response(status, json=body)
        if request.method == "POST" and request.url.path == "/v1/responses":
            return httpx.Response(200, json=self.created)
        if request.method == "GET" and request.url.path == f"/v1/responses/{self.created['id']}":
            state = self.states.pop(0) if len(self.states) > 1 else (self.states or [self.created])[0]
            return httpx.Response(200, json=state)
        return httpx.Response(404, json={"error": {"message": "not found", "type": "invalid_request_error"}})

    def gets(self) -> List[httpx.Request]:
        return [c for c in self.calls if c.method == "GET"]


def _queued() -> Dict[str, Any]:
    return _reply(status="queued", output=[], usage=None, background=True)


def _post(client, **body):
    return client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", **body})


def _billed(spans) -> List[Dict[str, Any]]:
    """The ai-inference spans that bill tokens."""
    return [s for s in spans if s.get("input_tokens")]


# ── POST /responses: caller-chosen ids ───────────────────────────────────────

def test_a_body_request_id_is_not_sent_to_the_model(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, request_id="resp_someone_elses")
    assert "request_id" not in json.loads(model.calls[0].content)


def test_previous_response_id_of_the_caller_reaches_the_model(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    assert _post(client, previous_response_id="resp_123").status_code == 200
    assert json.loads(model.calls[-1].content)["previous_response_id"] == "resp_123"


@pytest.mark.parametrize("change", [{"tenant": "2"}, {"app": "11"}])
def test_previous_response_id_of_someone_else_is_404_without_calling_a_model(harness, caller, change):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    caller.update(change)
    _assert_not_found(_post(client, previous_response_id="resp_123"))
    _assert_not_found(_post(client, previous_response_id="resp_unknown"), "resp_unknown")
    assert len(model.calls) == 1


def test_previous_response_id_with_redis_down_is_503(harness, caller, response_store_redis):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    response_store_redis.fail = True
    resp = _post(client, previous_response_id="resp_123")
    assert resp.status_code == 503
    assert model.calls == []


@pytest.fixture
def finished_spans():
    """The spans the routes emit, by a real tracer."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    import trace.request_span as request_span_module

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with patch.object(request_span_module, "tracer", new=provider.get_tracer("test")):
        yield exporter.get_finished_spans


@pytest.mark.parametrize("redis_down, status", [(False, 404), (True, 503)])
def test_a_previous_response_id_rejection_is_traced(harness, caller, response_store_redis, finished_spans,
                                                    redis_down, status):
    client, _, _ = harness({"gemma": _service()}, _Model(_reply()))
    response_store_redis.fail = redis_down
    assert _post(client, previous_response_id="resp_unknown").status_code == status
    spans = {s.name: s for s in finished_spans()}
    assert spans["request"].attributes["status"] == "failure"
    assert spans["request"].attributes["status_code"] == status
    assert spans["request"].attributes["service_id"] == "gemma"
    assert spans["model"].attributes["status_code"] == status
    assert "ai-inference" not in spans                # never billed


# ── Retrieve ─────────────────────────────────────────────────────────────────

def test_retrieve_returns_the_models_response_unchanged(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    resp = client.get("/api/v1/responses/resp_123")
    assert resp.status_code == 200, resp.text
    assert resp.json() == _reply()
    assert str(model.gets()[0].url) == f"{_BASE}/resp_123"


def test_retrieve_passes_the_query_string_to_the_model(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    client.get("/api/v1/responses/resp_123?include=message.output_text.logprobs&include=reasoning.encrypted_content")
    assert model.gets()[0].url.params.get_list("include") == [
        "message.output_text.logprobs", "reasoning.encrypted_content",
    ]


def test_retrieve_goes_to_the_fallback_that_made_the_response(harness, caller):
    def handler(request):
        if request.url.host == "llm-host":
            return httpx.Response(500, json={"error": {"message": "down", "type": "api_error"}})
        return httpx.Response(200, json=_reply())

    services = {"gemma": _service(), "backup": _service(base_endpoint="http://backup:8000", endpoint="http://backup:8000")}
    client, upstream, _ = harness(services, handler, fallbacks=["backup"])
    assert _post(client).status_code == 200
    client.get("/api/v1/responses/resp_123")
    assert str(upstream.requests[-1].url) == "http://backup:8000/v1/responses/resp_123"


def test_retrieve_sends_the_services_auth_token(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service(llm_auth_token="secret")}, model)
    _post(client)
    client.get("/api/v1/responses/resp_123")
    assert model.gets()[0].headers["authorization"] == "Bearer secret"


def test_upstream_error_is_returned_unchanged(harness, caller):
    error = {"error": {"message": "Response with id 'resp_123' not found.", "type": "invalid_request_error",
                       "param": "response_id", "code": 404}}
    model = _Model(_reply(), routes={("GET", "/v1/responses/resp_123"): (404, error)})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    resp = client.get("/api/v1/responses/resp_123")
    assert (resp.status_code, resp.json()) == (404, error)


# ── Not found / ownership ────────────────────────────────────────────────────

def _assert_not_found(resp, response_id="resp_123"):
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == f"Response with id '{response_id}' not found."
    assert resp.json()["error"]["type"] == "invalid_request_error"


def test_unknown_id_is_404_without_calling_a_model(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _assert_not_found(client.get("/api/v1/responses/resp_unknown"), "resp_unknown")
    assert model.calls == []


def test_store_false_is_not_recorded(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, store=False)
    _assert_not_found(client.get("/api/v1/responses/resp_123"))
    assert model.gets() == []


@pytest.mark.parametrize("change", [{"tenant": "2"}, {"app": "11"}])
def test_another_tenant_or_application_gets_404(harness, caller, change):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    caller.update(change)
    _assert_not_found(client.get("/api/v1/responses/resp_123"))
    _assert_not_found(client.post("/api/v1/responses/resp_123/cancel"))
    _assert_not_found(client.delete("/api/v1/responses/resp_123"))
    assert model.gets() == []


def test_another_user_of_the_same_application_can_read_it(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    caller["user"] = "u-2"
    assert client.get("/api/v1/responses/resp_123").status_code == 200


def test_without_an_application_only_the_same_user_can_read_it(harness, caller):
    caller["app"] = ""
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    assert client.get("/api/v1/responses/resp_123").status_code == 200
    caller["user"] = "u-2"
    _assert_not_found(client.get("/api/v1/responses/resp_123"))




def test_jwt_owner_is_the_x_user_id_header(harness, monkeypatch):
    """No Application (JWT): the X-User-ID header the request carried decides
    the owner, read for real rather than patched."""
    monkeypatch.setattr(response_store, "get_tenant_id", lambda: "1")
    monkeypatch.setattr(response_store, "get_application_id", lambda: "")
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi"}, headers={"X-User-ID": "u-1"})
    _assert_not_found(client.get("/api/v1/responses/resp_123", headers={"X-User-ID": "u-2"}))
    _assert_not_found(client.get("/api/v1/responses/resp_123"))
    assert client.get("/api/v1/responses/resp_123", headers={"X-User-ID": "u-1"}).status_code == 200

@pytest.mark.parametrize("recorded_as, reader", [
    # Without a user id, JWT callers of a tenant would all be the same caller.
    ({"app": "", "user": ""}, {"app": "", "user": ""}),
    ({"app": "", "user": ""}, {"app": "", "user": "u-2"}),
    # Without a tenant, callers with no identity headers would share responses.
    ({"tenant": "", "app": "", "user": ""}, {"tenant": "", "app": "", "user": ""}),
    ({"tenant": ""}, {"tenant": ""}),
])
def test_a_response_recorded_without_an_identity_is_nobodys(harness, caller, recorded_as, reader):
    caller.update(recorded_as)
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    caller.update(reader)
    _assert_not_found(client.get("/api/v1/responses/resp_123"))
    _assert_not_found(client.delete("/api/v1/responses/resp_123"))
    assert model.gets() == []

def test_deleted_service_is_404(harness, caller):
    services = {"gemma": _service()}
    client, _, _ = harness(services, _Model(_reply()))
    _post(client)
    del services["gemma"]
    resp = client.get("/api/v1/responses/resp_123")
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == "Service 'gemma' not found"


def test_tier_gate_applies(harness, caller):
    client, _, _ = harness({"gemma": _service(tier_ids=["gold"])}, _Model(_reply()))
    _post(client)
    resp = client.get("/api/v1/responses/resp_123", headers={"X-Tier-ID": "silver"})
    assert resp.status_code == 403
    assert "error" in resp.json()


def test_redis_down_on_read_is_503(harness, caller, response_store_redis):
    client, _, _ = harness({"gemma": _service()}, _Model(_reply()))
    _post(client)
    response_store_redis.fail = True
    resp = client.get("/api/v1/responses/resp_123")
    assert resp.status_code == 503
    assert resp.json()["error"]["message"] == "Response store unavailable"


def test_redis_down_on_write_does_not_fail_the_post(harness, caller, response_store_redis):
    response_store_redis.fail = True
    client, _, _ = harness({"gemma": _service()}, _Model(_reply()))
    resp = _post(client)
    assert resp.status_code == 200
    assert resp.json() == _reply()


def test_record_expires_after_the_configured_ttl(harness, caller, response_store_redis, monkeypatch):
    monkeypatch.setattr(response_store.settings, "RESPONSES_STORE_TTL_SECONDS", 3600)
    client, _, _ = harness({"gemma": _service()}, _Model(_reply()))
    _post(client)
    assert response_store_redis.ttl["inference:responses:resp_123"] == 3600


# ── Background mode and billing ──────────────────────────────────────────────

def test_background_response_is_billed_once_when_first_returned_finished(harness, caller):
    finished = _reply()
    model = _Model(_queued(), states=[_reply(status="in_progress", output=[], usage=None), finished])
    client, _, spans = harness({"gemma": _service()}, model)

    resp = _post(client, background=True)
    assert resp.json()["status"] == "queued"
    assert _billed(spans) == []                       # POST: no usage yet

    assert client.get("/api/v1/responses/resp_123").json()["status"] == "in_progress"
    assert _billed(spans) == []                       # still running

    assert client.get("/api/v1/responses/resp_123").json() == finished
    (bill,) = _billed(spans)
    assert (bill["input_tokens"], bill["output_tokens"], bill["cached_input_tokens"]) == (36, 87, 16)
    assert bill["service_id"] == "gemma"

    client.get("/api/v1/responses/resp_123")          # polled again
    assert len(_billed(spans)) == 1


def test_finished_response_billed_by_post_is_not_billed_again(harness, caller):
    client, _, spans = harness({"gemma": _service()}, _Model(_reply()))
    _post(client)
    assert len(_billed(spans)) == 1                   # the POST
    client.get("/api/v1/responses/resp_123")
    assert len(_billed(spans)) == 1



def test_an_error_reply_is_never_billed_even_with_usage(harness, caller):
    """A 5xx reply that looks finished (status and usage) neither bills nor
    takes the billed marker: the real finished response still bills once."""
    model = _Model(_queued(), routes={("GET", "/v1/responses/resp_123"): (500, _reply(status="failed"))})
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    assert client.get("/api/v1/responses/resp_123").status_code == 500
    assert _billed(spans) == []
    del model.routes[("GET", "/v1/responses/resp_123")]
    model.created = _reply()
    client.get("/api/v1/responses/resp_123")
    assert len(_billed(spans)) == 1


def test_a_failed_primary_with_usage_is_not_billed_beside_its_fallback(harness, caller):
    def handler(request):
        if request.url.host == "llm-host":
            return httpx.Response(500, json=_reply(status="failed"))
        return httpx.Response(200, json=_reply())
    services = {"gemma": _service(), "backup": _service(base_endpoint="http://backup:8000", endpoint="http://backup:8000")}
    client, _, spans = harness(services, handler, fallbacks=["backup"])
    assert _post(client).status_code == 200
    assert [s["service_id"] for s in _billed(spans)] == ["backup"]

def test_cancel_forwards_and_bills_the_cancelled_response(harness, caller):
    cancelled = _reply(status="cancelled")
    model = _Model(_queued(), routes={("POST", "/v1/responses/resp_123/cancel"): (200, cancelled)})
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    resp = client.post("/api/v1/responses/resp_123/cancel")
    assert (resp.status_code, resp.json()) == (200, cancelled)
    assert str(model.calls[-1].url) == f"{_BASE}/resp_123/cancel"
    assert len(_billed(spans)) == 1


def test_delete_forwards_then_forgets_the_response(harness, caller):
    deleted = {"id": "resp_123", "object": "response.deleted", "deleted": True}
    model = _Model(_reply(), routes={("DELETE", "/v1/responses/resp_123"): (200, deleted)})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    resp = client.delete("/api/v1/responses/resp_123")
    assert (resp.status_code, resp.json()) == (200, deleted)
    assert model.calls[-1].content == b""             # no body
    _assert_not_found(client.get("/api/v1/responses/resp_123"))


def test_stored_calls_do_not_go_to_fallbacks(harness, caller):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json=_reply())
        return httpx.Response(500, json={"error": {"message": "down", "type": "api_error"}})

    services = {"gemma": _service(), "backup": _service(base_endpoint="http://backup:8000", endpoint="http://backup:8000")}
    client, upstream, _ = harness(services, handler, fallbacks=["backup"])
    _post(client)
    assert client.get("/api/v1/responses/resp_123").status_code == 500
    assert all(r.url.host == "llm-host" for r in upstream.requests)


def test_delete_the_model_does_not_support_keeps_the_record(harness, caller):
    model = _Model(_reply(), routes={("DELETE", "/v1/responses/resp_123"): (405, {"detail": "Method Not Allowed"})})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    resp = client.delete("/api/v1/responses/resp_123")
    assert resp.status_code == 405
    assert resp.json()["error"]["message"] == "Method Not Allowed"
    assert client.get("/api/v1/responses/resp_123").status_code == 200


def test_input_items_are_returned_unchanged_and_not_billed(harness, caller):
    items = {"object": "list", "data": [{"id": "msg_0", "type": "message", "role": "user",
                                         "content": [{"type": "input_text", "text": "hi"}]}],
             "first_id": "msg_0", "last_id": "msg_0", "has_more": False}
    model = _Model(_queued(), routes={("GET", "/v1/responses/resp_123/input_items"): (200, items)})
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    resp = client.get("/api/v1/responses/resp_123/input_items?limit=5&order=asc")
    assert (resp.status_code, resp.json()) == (200, items)
    assert dict(model.calls[-1].url.params) == {"limit": "5", "order": "asc"}
    assert _billed(spans) == []


# ── Billing worker: background responses nobody fetches ───────────────────────

_PENDING = "inference:responses:pending"
_LOCK = "inference:responses:billing-poll-lock"
_GATEWAY = {"X-Tenant-Id": "1", "X-Tenant-Name": "Acme", "X-Application-ID": "10", "X-API-Key-ID": "7",
            "X-Tier-ID": "gold", "X-Auth-Type": "api_key", "X-Correlation-ID": "corr-1"}


@pytest.fixture(autouse=True)
def internal_token(monkeypatch):
    """The internal service token the billing worker's fetch carries."""
    monkeypatch.setattr(background_billing.settings, "MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN", "s3cret")


def _poll(client, redis, sent=None):
    """One billing worker turn, its GETs made through *client*. *sent*
    collects (path, headers as text) of each."""
    redis.data.pop(_LOCK, None)                       # a new interval

    async def get(path, headers):
        if sent is not None:
            sent.append((path, {k: v.decode("latin-1") if isinstance(v, bytes) else v for k, v in headers.items()}))
        return client.get(path, headers=headers)

    asyncio.run(background_billing.poll_once(get))


def test_a_background_response_nobody_fetches_is_billed_by_the_worker(harness, caller, response_store_redis, monkeypatch):
    monkeypatch.setattr(response_store, "get_trace_id", lambda: "corr-1")   # RequestMiddleware's
    model = _Model(_queued(), states=[_reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "background": True}, headers=_GATEWAY)
    assert "resp_123" in response_store_redis.zsets[_PENDING]

    sent = []
    _poll(client, response_store_redis, sent)
    assert len(_billed(spans)) == 1
    # The caller's gateway headers and correlation id, as the POST had them,
    # and the worker's mark.
    assert sent == [("/api/v1/responses/resp_123", {**_GATEWAY, background_billing.POLL_HEADER: "s3cret"})]
    assert response_store_redis.zsets[_PENDING] == {}

    _poll(client, response_store_redis)
    client.get("/api/v1/responses/resp_123")
    assert len(_billed(spans)) == 1                   # never twice


def test_the_running_worker_bills_over_http(harness, caller, response_store_redis, monkeypatch):
    """run_forever as the app starts it: its own HTTP client, one poll per
    interval, stopped by cancelling it."""
    monkeypatch.setattr(background_billing.settings, "RESPONSES_BILLING_POLL_SECONDS", 1)
    model = _Model(_queued(), states=[_reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)

    async def run():
        http = _RealAsyncClient(transport=httpx.ASGITransport(app=client.app), base_url="http://inference")
        worker = asyncio.create_task(background_billing.run_forever(http))
        for _ in range(40):
            await asyncio.sleep(0.1)
            if response_store_redis.zsets[_PENDING] == {}:
                break
        worker.cancel()

    asyncio.run(run())
    assert response_store_redis.zsets[_PENDING] == {}
    assert len(_billed(spans)) == 1


def test_get_and_cancel_after_the_worker_billed_bill_nothing(harness, caller, response_store_redis):
    finished = _reply()
    model = _Model(_queued(), states=[finished], routes={
        ("POST", "/v1/responses/resp_123/cancel"): (200, finished),
    })
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    _poll(client, response_store_redis)
    assert len(_billed(spans)) == 1                   # the worker
    for _ in range(3):
        assert client.get("/api/v1/responses/resp_123").status_code == 200
        assert client.post("/api/v1/responses/resp_123/cancel").status_code == 200
    assert len(_billed(spans)) == 1                   # never again


def test_the_worker_bills_nothing_after_the_owner_billed(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    client.get("/api/v1/responses/resp_123")          # the owner bills it
    response_store_redis.zsets[_PENDING]["resp_123"] = 0.0   # as if still pending
    _poll(client, response_store_redis)
    assert len(_billed(spans)) == 1


def test_owner_and_worker_at_the_same_time_bill_once(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    response_store_redis.data.pop(_LOCK, None)

    async def get(path, headers):
        return client.get(path, headers=headers)

    async def both():
        await asyncio.gather(
            background_billing.poll_once(get),
            asyncio.to_thread(client.get, "/api/v1/responses/resp_123"),
            asyncio.to_thread(client.post, "/api/v1/responses/resp_123/cancel"),
        )

    asyncio.run(both())
    assert len(_billed(spans)) == 1


def test_the_worker_keeps_a_response_until_it_is_finished(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply(status="in_progress", output=[], usage=None), _reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    _poll(client, response_store_redis)
    assert _billed(spans) == []
    assert "resp_123" in response_store_redis.zsets[_PENDING]
    _poll(client, response_store_redis)
    assert len(_billed(spans)) == 1
    assert response_store_redis.zsets[_PENDING] == {}


def test_a_response_fetched_finished_by_its_owner_is_not_polled(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply()])
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    client.get("/api/v1/responses/resp_123")
    assert response_store_redis.zsets[_PENDING] == {}
    sent = []
    _poll(client, response_store_redis, sent)
    assert sent == []
    assert len(_billed(spans)) == 1


def test_one_worker_polls_per_interval(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply(status="in_progress", output=[], usage=None)])
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, background=True)
    sent = []

    async def get(path, headers):
        sent.append(path)
        return client.get(path, headers=headers)

    async def two_workers():
        await background_billing.poll_once(get)
        await background_billing.poll_once(get)

    asyncio.run(two_workers())
    assert len(sent) == 1


def test_a_response_the_model_no_longer_has_leaves_the_set(harness, caller, response_store_redis):
    error = {"error": {"message": "not found", "type": "invalid_request_error"}}
    model = _Model(_queued(), routes={("GET", "/v1/responses/resp_123"): (404, error)})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, background=True)
    _poll(client, response_store_redis)
    assert response_store_redis.zsets[_PENDING] == {}


def test_an_unreachable_model_keeps_the_response_pending(harness, caller, response_store_redis):
    model = _Model(_queued(), routes={("GET", "/v1/responses/resp_123"): (502, {"error": {"message": "down"}})})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, background=True)
    _poll(client, response_store_redis)
    assert "resp_123" in response_store_redis.zsets[_PENDING]


def test_a_polled_response_goes_to_the_back_so_stuck_ones_never_block_the_rest(
    harness, caller, response_store_redis, monkeypatch,
):
    monkeypatch.setattr(background_billing, "_BATCH", 1)
    model = _Model(_queued(), routes={("GET", "/v1/responses/resp_123"): (502, {"error": {"message": "down"}})})
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client, background=True)
    response_store_redis.zsets[_PENDING]["resp_new"] = response_store_redis.zsets[_PENDING]["resp_123"] + 0.001
    response_store_redis.data["inference:responses:resp_new"] = response_store_redis.data["inference:responses:resp_123"]
    sent = []
    _poll(client, response_store_redis, sent)
    _poll(client, response_store_redis, sent)
    assert [path for path, _ in sent] == ["/api/v1/responses/resp_123", "/api/v1/responses/resp_new"]


def test_a_job_whose_service_was_unpublished_is_still_billed(harness, caller, response_store_redis):
    services = {"gemma": _service()}
    client, _, spans = harness(services, _Model(_queued(), states=[_reply()]))
    _post(client, background=True)
    services["gemma"]["is_published"] = False
    assert client.get("/api/v1/responses/resp_123").status_code == 404    # callers: unpublished
    _poll(client, response_store_redis)
    assert len(_billed(spans)) == 1
    assert response_store_redis.zsets[_PENDING] == {}


def test_a_job_whose_tier_changed_is_still_billed(harness, caller, response_store_redis):
    services = {"gemma": _service(tier_ids=["gold"])}
    client, _, spans = harness(services, _Model(_queued(), states=[_reply()]))
    client.post("/api/v1/responses", json={"model": "gemma", "input": "hi", "background": True},
                headers={"X-Tier-ID": "gold"})
    services["gemma"]["tier_ids"] = ["platinum"]
    _poll(client, response_store_redis)
    assert len(_billed(spans)) == 1


def test_our_own_404_keeps_the_job_pending(harness, caller, response_store_redis):
    services = {"gemma": _service()}
    client, _, _ = harness(services, _Model(_queued()))
    _post(client, background=True)
    del services["gemma"]                             # our lookup fails, not the model's
    _poll(client, response_store_redis)
    assert "resp_123" in response_store_redis.zsets[_PENDING]


@pytest.mark.parametrize("sent", [None, "wrong"])
def test_without_the_internal_token_the_checks_apply(harness, caller, sent):
    services = {"gemma": _service()}
    client, _, spans = harness(services, _Model(_queued(), states=[_reply()]))
    _post(client, background=True)
    services["gemma"]["is_published"] = False
    headers = {background_billing.POLL_HEADER: sent} if sent else {}
    resp = client.get("/api/v1/responses/resp_123", headers=headers)
    assert resp.status_code == 404
    assert background_billing.UPSTREAM_STATUS_HEADER not in resp.headers
    assert _billed(spans) == []


def test_no_token_configured_never_trusts_the_mark(harness, caller, monkeypatch):
    monkeypatch.setattr(background_billing.settings, "MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN", "")
    services = {"gemma": _service()}
    client, _, _ = harness(services, _Model(_queued(), states=[_reply()]))
    _post(client, background=True)
    services["gemma"]["is_published"] = False
    assert client.get("/api/v1/responses/resp_123", headers={background_billing.POLL_HEADER: ""}).status_code == 404


def test_a_latin1_tenant_name_is_replayed_as_the_gateway_sent_it(caller, response_store_redis):
    """auth-service sends a latin-1 name unencoded (Starlette reads it as
    "Société"); httpx refuses it as a str, so the worker sends the bytes."""
    record = {"service_id": "gemma", "tenant_id": "1", "application_id": "10", "user_id": "",
              "headers": {"X-Tenant-Id": "1", "X-Tenant-Name": "Société"}}
    response_store_redis.data["inference:responses:resp_123"] = json.dumps(record)
    response_store_redis.zsets[_PENDING] = {"resp_123": 1.0}
    with pytest.raises(UnicodeEncodeError):
        httpx.Request("GET", "http://inference/", headers={"X-Tenant-Name": "Société"})
    built = []

    async def get(path, headers):
        built.append(httpx.Request("GET", f"http://inference{path}", headers=headers))
        return httpx.Response(200)

    asyncio.run(background_billing.poll_once(get))
    assert (b"X-Tenant-Name", "Société".encode("latin-1")) in built[0].headers.raw


def test_a_pending_response_without_a_record_leaves_the_set(harness, caller, response_store_redis):
    client, _, _ = harness({"gemma": _service()}, _Model(_queued()))
    _post(client, background=True)
    del response_store_redis.data["inference:responses:resp_123"]
    sent = []
    _poll(client, response_store_redis, sent)
    assert sent == []
    assert response_store_redis.zsets[_PENDING] == {}


def test_a_synchronous_response_is_never_pending(harness, caller, response_store_redis):
    client, _, _ = harness({"gemma": _service()}, _Model(_reply()))
    _post(client)
    assert response_store_redis.zsets.get(_PENDING, {}) == {}


def test_delete_of_a_finished_unfetched_response_bills_it_first(harness, caller, response_store_redis):
    model = _Model(_queued(), states=[_reply()], routes={
        ("DELETE", "/v1/responses/resp_123"): (200, {"id": "resp_123", "object": "response.deleted", "deleted": True}),
    })
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client, background=True)
    assert client.delete("/api/v1/responses/resp_123").status_code == 200
    assert [c.method for c in model.calls] == ["POST", "GET", "DELETE"]
    assert len(_billed(spans)) == 1
    assert response_store_redis.zsets[_PENDING] == {}


def test_delete_of_a_response_already_billed_does_not_fetch_it(harness, caller):
    model = _Model(_reply(), routes={
        ("DELETE", "/v1/responses/resp_123"): (200, {"id": "resp_123", "object": "response.deleted", "deleted": True}),
    })
    client, _, spans = harness({"gemma": _service()}, model)
    _post(client)
    client.delete("/api/v1/responses/resp_123")
    assert [c.method for c in model.calls] == ["POST", "DELETE"]
    assert len(_billed(spans)) == 1


def test_a_background_stream_is_pending_until_its_terminal_event(harness, caller, response_store_redis):
    events = [{**e, "response": {**e["response"], "background": True}} if "response" in e else e
              for e in _stream_events()]
    seen = []

    def handler(request):
        seen.append(dict(response_store_redis.zsets.get(_PENDING, {})))
        return httpx.Response(200, content=_sse(events), headers={"content-type": "text/event-stream"})

    client, _, _ = harness({"gemma": _service()}, handler)
    body = {"model": "gemma", "input": "hi", "stream": True, "background": True}
    with client.stream("POST", "/api/v1/responses", json=body) as resp:
        resp.read()
    assert response_store_redis.zsets[_PENDING] == {}  # finished in the stream


# ── Streaming ────────────────────────────────────────────────────────────────

def test_streamed_post_is_recorded_and_billed_by_its_own_stream(harness, caller):
    events = _stream_events()

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, content=_sse(events), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=_reply())

    client, _, spans = harness({"gemma": _service()}, handler)
    with client.stream("POST", "/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True}) as resp:
        resp.read()
    assert len(_billed(spans)) == 1                   # the stream
    assert client.get("/api/v1/responses/resp_123").status_code == 200
    assert len(_billed(spans)) == 1                   # not billed twice


def _stream_handler(events):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, content=_sse(events), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=_reply())
    return handler


def test_a_stream_whose_response_a_get_billed_first_is_not_billed_again(harness, caller, response_store_redis):
    """A slow stream reader polling GET: the GET billed it, the stream's
    terminal event must not bill it a second time."""
    client, _, spans = harness({"gemma": _service()}, _stream_handler(_stream_events()))
    response_store_redis.data["inference:responses:resp_123:billed"] = "1"
    with client.stream("POST", "/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True}) as resp:
        resp.read()
    assert _billed(spans) == []


def test_a_stored_stream_is_billed_when_redis_is_down(harness, caller, response_store_redis):
    client, _, spans = harness({"gemma": _service()}, _stream_handler(_stream_events()))
    response_store_redis.fail = True
    with client.stream("POST", "/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True}) as resp:
        resp.read()
    assert len(_billed(spans)) == 1


def test_a_store_false_stream_is_billed_without_the_marker(harness, caller, response_store_redis):
    client, _, spans = harness({"gemma": _service()}, _stream_handler(_stream_events()))
    response_store_redis.fail = True
    body = {"model": "gemma", "input": "hi", "stream": True, "store": False}
    with client.stream("POST", "/api/v1/responses", json=body) as resp:
        resp.read()
    assert len(_billed(spans)) == 1


def test_a_buffered_stream_is_recorded_at_response_created(harness, caller, response_store_redis):
    """Under a PII policy the stream is buffered: a background stream the
    client leaves before its end is still retrievable."""
    ctx = GuardrailContext(applied_policy_ids=[7], policy_types=[MagicMock()], scopes=["input"])
    events = _stream_events()[:3]                     # cut before the terminal event
    with patch.object(guardrail, "_mask", new=_fake_mask):
        client, _, _ = harness({"gemma": _service()}, _stream_handler(events), guardrail_ctx=ctx)
        with client.stream("POST", "/api/v1/responses", json={"model": "gemma", "input": "hi", "stream": True}) as resp:
            resp.read()
    assert "inference:responses:resp_123" in response_store_redis.data


def test_retrieve_drops_stream_and_returns_json(harness, caller):
    model = _Model(_reply())
    client, _, _ = harness({"gemma": _service()}, model)
    _post(client)
    resp = client.get("/api/v1/responses/resp_123?stream=true&include=reasoning.encrypted_content")
    assert resp.json() == _reply()
    assert dict(model.gets()[0].url.params) == {"include": "reasoning.encrypted_content"}


# ── PII guardrail ────────────────────────────────────────────────────────────

def test_retrieved_output_is_masked_under_an_output_policy(harness, caller):
    ctx = GuardrailContext(applied_policy_ids=[7], policy_types=[MagicMock()], scopes=["output"])
    with patch.object(guardrail, "_mask", new=_fake_mask):
        client, _, _ = harness({"gemma": _service()}, _Model(_queued(), states=[_reply("Ask Alice")]), guardrail_ctx=ctx)
        _post(client, background=True)
        resp = client.get("/api/v1/responses/resp_123")
    assert resp.json()["output"][1]["content"][0]["text"] == "Ask <PERSON_1>"


def test_polls_with_no_output_write_no_audit_row(harness, caller):
    ctx = GuardrailContext(applied_policy_ids=[7], policy_types=[MagicMock()], scopes=["output"])
    model = _Model(_queued(), states=[_queued(), _queued(), _reply("Ask Alice")])
    with patch.object(guardrail, "_mask", new=_fake_mask):
        client, _, _ = harness({"gemma": _service()}, model, guardrail_ctx=ctx)
        _post(client, background=True)
        audit = llm_service.schedule_audit_log
        posted = audit.call_count
        client.get("/api/v1/responses/resp_123")
        client.get("/api/v1/responses/resp_123")
        assert audit.call_count == posted             # queued: no row
        client.get("/api/v1/responses/resp_123")
        assert audit.call_count == posted + 1         # finished, with output


# ── Store helpers ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("body, expected", [
    ({"object": "response", "id": "resp_1"}, "resp_1"),
    ({"object": "response", "id": ""}, None),
    ({"object": "response.deleted", "id": "resp_1"}, None),
    ({"id": "resp_1"}, None),
    ("text", None),
])
def test_response_id_of(body, expected):
    assert response_store.response_id_of(body) == expected


@pytest.mark.asyncio
async def test_claim_billing_is_none_when_redis_fails(response_store_redis):
    response_store_redis.fail = True
    assert await response_store.claim_billing("resp_1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("claim, stays_pending", [(None, True), (True, False), (False, False)])
async def test_a_finished_job_stays_pending_until_its_claim_is_settled(response_store_redis, monkeypatch,
                                                                       claim, stays_pending):
    response_store_redis.zsets[_PENDING] = {"resp_1": 0.0}

    async def claim_billing(_):
        return claim

    monkeypatch.setattr(response_store, "claim_billing", claim_billing)
    body = {"id": "resp_1", "object": "response", "status": "completed", "usage": {"total_tokens": 3}}
    assert await response_store.claim_billing_of(body) is claim
    assert ("resp_1" in response_store_redis.zsets[_PENDING]) is stays_pending


@pytest.mark.asyncio
async def test_claim_billing_succeeds_once(response_store_redis):
    assert await response_store.claim_billing("resp_1") is True
    assert await response_store.claim_billing("resp_1") is False


def test_the_store_ttl_must_be_positive():
    from pydantic import ValidationError
    from config import Settings
    with pytest.raises(ValidationError):
        Settings(RESPONSES_STORE_TTL_SECONDS=0)
