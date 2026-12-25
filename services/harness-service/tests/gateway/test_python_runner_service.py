"""The boundary between harness and the Python tool runner (app/python_runner/):
the runner's API, its configuration, harness's client, and what harness does
when the runner is unset, down or answers badly. Custom Python tools never
run in harness's own process."""

import json
import os
import subprocess
import sys
import textwrap

import httpx
import pytest
from ai4i_core.exceptions import AppError
from pydantic import ValidationError

from app.gateway.services.python_tools.client import PythonRunnerClient, PythonRunnerUnavailable
from app.gateway.services.python_tools.wire import Credential
from app.python_runner.app import create_app
from app.python_runner.config import RunnerSettings
from app.registry.services import discovery
from tests.gateway.conftest import RUNNER_TOKEN, RUNNER_URL, make_binding, runner_settings

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCRIPT = textwrap.dedent(
    '''
    class Tools:
        def shout(self, text: str) -> str:
            """Upper-case the text."""
            return text.upper()
    '''
)
SHOUT_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


@pytest.fixture
async def runner():
    app = create_app(runner_settings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=RUNNER_URL) as client:
        yield client
    await app.state.sandbox.aclose()


def _call_body(**overrides) -> dict:
    body = {"code": SCRIPT, "method": "shout", "arguments": {"text": "hi"}, "timeout_s": 10}
    body.update(overrides)
    return body


# ── the runner's API ──


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", RUNNER_TOKEN, f"Basic {RUNNER_TOKEN}"])
async def test_runner_refuses_a_request_without_its_token(runner, authorization):
    headers = {"Authorization": authorization} if authorization else {}
    for path, body in (("/v1/call", _call_body()), ("/v1/check", {"code": SCRIPT, "timeout_s": 10})):
        response = await runner.post(path, json=body, headers=headers)
        assert response.status_code == 401, (path, response.text)


async def test_runner_refuses_before_reading_an_invalid_body_without_a_token(runner):
    response = await runner.post("/v1/call", json={"not": "a call"})
    assert response.status_code == 401


async def test_runner_runs_a_call_and_a_check_with_its_token(runner):
    headers = {"Authorization": f"Bearer {RUNNER_TOKEN}"}
    call = await runner.post("/v1/call", json=_call_body(), headers=headers)
    assert call.status_code == 200
    assert call.json() == {"ok": True, "output": "HI", "timed_out": False}
    check = await runner.post("/v1/check", json={"code": SCRIPT, "timeout_s": 10}, headers=headers)
    assert check.status_code == 200 and check.json()["ok"] is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"method": "_private"},
        {"method": "shout; import os"},
        {"timeout_s": 0},
        {"timeout_s": 121},
        {"code": ""},
        {"unexpected": 1},
        {"credential": {"endpoint_url": "https://api.tools.test", "headers": {}}},
    ],
)
async def test_runner_validates_the_request(runner, overrides):
    headers = {"Authorization": f"Bearer {RUNNER_TOKEN}"}
    response = await runner.post("/v1/call", json=_call_body(**overrides), headers=headers)
    assert response.status_code == 422, response.text


async def test_runner_refuses_a_body_over_its_cap():
    app = create_app(runner_settings(python_runner_max_request_bytes=2 * 256 * 1024))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=RUNNER_URL) as client:
        response = await client.post(
            "/v1/call",
            json=_call_body(arguments={"text": "x" * (600 * 1024)}),
            headers={"Authorization": f"Bearer {RUNNER_TOKEN}"},
        )
    assert response.status_code == 413
    await app.state.sandbox.aclose()


async def test_runner_health_needs_no_token(runner):
    response = await runner.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "python-tool-runner"}


# ── the runner's configuration ──


def test_runner_needs_a_long_token():
    with pytest.raises(ValidationError):
        RunnerSettings(environment="test", python_runner_token="short")
    with pytest.raises(ValidationError):
        RunnerSettings(environment="test")


def test_runner_never_reads_a_dotenv_file(tmp_path, monkeypatch):
    # Locally the runner starts next to harness, whose .env holds its secrets.
    (tmp_path / ".env").write_text(f"PYTHON_RUNNER_TOKEN={RUNNER_TOKEN}\nPOSTGRES_PASSWORD=secret\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_RUNNER_TOKEN", raising=False)
    with pytest.raises(ValidationError):
        RunnerSettings(environment="test")


def test_runner_applies_harness_egress_startup_checks():
    with pytest.raises(RuntimeError, match="EGRESS_PROXY_URL is required"):
        create_app(runner_settings(environment="staging"))
    with pytest.raises(RuntimeError, match="need a port"):
        create_app(
            runner_settings(
                environment="staging", egress_proxy_url="http://egress-proxy:3128", egress_allow_hosts="tools.internal"
            )
        )


def test_harness_never_loads_the_sandbox():
    """harness's app imports neither Monty nor the runner package: a custom
    Python tool can't run in harness's process, whatever the configuration."""
    probe = (
        "import sys, app.main; "
        "print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] == 'pydantic_monty' "
        "or m.startswith('app.python_runner'))))"
    )
    env = {
        **os.environ,
        "ENVIRONMENT": "test",
        "LLM_BASE_URL": "http://llm.invalid",
        "INTERNAL_SERVICE_TOKEN": "t",
    }
    result = subprocess.run(
        [sys.executable, "-c", f"import json; {probe}"],
        cwd=SERVICE_ROOT, env=env, capture_output=True, text=True, timeout=120, check=True,
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_harness_needs_the_runner_token_with_the_runner_url():
    from app.gateway.state import build_state
    from tests.gateway.conftest import gateway_settings

    with pytest.raises(RuntimeError, match="PYTHON_RUNNER_TOKEN is required"):
        build_state(gateway_settings(python_runner_token=None))


# ── harness's client ──


def _client(handler) -> PythonRunnerClient:
    return PythonRunnerClient(RUNNER_URL, RUNNER_TOKEN, transport=httpx.MockTransport(handler))


async def test_client_sends_the_token_and_the_key_only_as_data():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "output": "HI"})

    client = _client(handler)
    result = await client.call(
        SCRIPT, "shout", {"text": "hi"}, 5, credential=Credential(endpoint_url="https://api.tools.test", headers={"X-Api-Key": "k"})
    )
    await client.aclose()
    assert result.ok and result.output == "HI"
    assert seen["authorization"] == f"Bearer {RUNNER_TOKEN}"
    assert seen["body"]["credential"] == {"endpoint_url": "https://api.tools.test", "headers": {"X-Api-Key": "k"}}


async def test_a_call_still_waiting_for_a_worker_at_its_timeout_is_runner_busy():
    import asyncio

    app = create_app(runner_settings(python_tool_max_workers=1))
    headers = {"Authorization": f"Bearer {RUNNER_TOKEN}"}
    spin = "class Tools:\n    def spin(self) -> int:\n        '''Doc.'''\n        while True:\n            pass\n"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=RUNNER_URL) as client:
        holder = asyncio.create_task(
            client.post("/v1/call", json=_call_body(code=spin, method="spin", arguments={}, timeout_s=3), headers=headers)
        )
        await asyncio.sleep(0.5)
        waiter = await client.post("/v1/call", json=_call_body(timeout_s=0.5), headers=headers)
        assert waiter.status_code == 503
        assert waiter.json()["detail"]["code"] == "RUNNER_BUSY"
        held = await holder
        # The call that had the worker is the one that timed out.
        assert held.status_code == 200 and held.json()["timed_out"] is True
    await app.state.sandbox.aclose()


async def test_a_call_that_waited_for_a_worker_still_gets_its_whole_timeout():
    import asyncio

    app = create_app(runner_settings(python_tool_max_workers=1))
    headers = {"Authorization": f"Bearer {RUNNER_TOKEN}"}
    spin = "class Tools:\n    def spin(self) -> int:\n        '''Doc.'''\n        while True:\n            pass\n"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=RUNNER_URL) as client:
        holder = asyncio.create_task(
            client.post("/v1/call", json=_call_body(code=spin, method="spin", arguments={}, timeout_s=1.5), headers=headers)
        )
        await asyncio.sleep(0.3)
        # It waits about 1.2 s for the worker; with one deadline for both it would time out.
        waiter = await client.post("/v1/call", json=_call_body(timeout_s=1.5), headers=headers)
        assert waiter.status_code == 200 and waiter.json()["ok"] is True
        await holder
    await app.state.sandbox.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, json={"error": "RUNNER_BUSY", "message": "busy"}),
        httpx.Response(401, json={"detail": "no"}),
        httpx.Response(500, text="boom"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, text="not json"),
    ],
)
async def test_client_treats_any_other_answer_as_unavailable(response):
    client = _client(lambda request: response)
    with pytest.raises(PythonRunnerUnavailable):
        await client.check(SCRIPT, 5)
    await client.aclose()


async def test_client_unreachable_runner_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused")

    client = _client(handler)
    with pytest.raises(PythonRunnerUnavailable):
        await client.call(SCRIPT, "shout", {"text": "hi"}, 5)
    await client.aclose()


async def test_client_runner_that_does_not_answer_in_time_is_a_timeout():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    client = _client(handler)
    result = await client.call(SCRIPT, "shout", {"text": "hi"}, 5)
    await client.aclose()
    assert result.timed_out and not result.ok


# ── harness when the runner is unset or down ──


def _binding():
    return make_binding(
        upstream_name="shout",
        input_schema=SHOUT_SCHEMA,
        server={"source_type": "custom_python", "endpoint_url": None, "protocol_version": None, "python_code": SCRIPT},
    )


async def _register(env):
    return await discovery.discover(
        env.state.discoverer,
        source_type="custom_python",
        endpoint_url=None,
        openapi_doc=None,
        credential=None,
        python_code=SCRIPT,
    )


@pytest.mark.parametrize("settings_overrides", [{"python_runner_url": None, "python_runner_token": None}])
async def test_without_a_runner_python_tools_are_not_registered_or_called(env):
    with pytest.raises(AppError) as exc:
        await _register(env)
    assert exc.value.status_code == 503
    env.internal.bindings["shout"] = _binding()
    body = (await env.call("shout", {"text": "hi"})).json()
    assert body["error_code"] == "TOOL_MISCONFIGURED"
    assert "not enabled" in body["content"]


async def test_a_runner_that_is_down_fails_the_call_and_the_registration(env, monkeypatch):
    def refused(request):
        raise httpx.ConnectError("refused")

    down = _client(refused)
    monkeypatch.setattr(env.state.executor, "_python", down)
    monkeypatch.setattr(env.state.discoverer, "_python", down)
    with pytest.raises(AppError) as exc:
        await _register(env)
    assert exc.value.status_code == 503
    env.internal.bindings["shout"] = _binding()
    body = (await env.call("shout", {"text": "hi"})).json()
    assert body["status"] == "error"
    assert body["error_code"] == "TOOL_RUNNER_UNAVAILABLE"
    assert body["content"] == "The Python tool runner is unavailable."
    await down.aclose()


async def test_the_call_reaches_the_runner(env):
    env.internal.bindings["shout"] = _binding()
    body = (await env.call("shout", {"text": "hi"})).json()
    assert body["status"] == "ok", body
    assert body["content"] == "HI"


@pytest.mark.parametrize("settings_overrides", [{"discovery_timeout_ms": 300_000}])
async def test_a_long_discovery_timeout_still_checks_the_script(env):
    # The runner takes at most a tool's longest timeout (TOOL_TIMEOUT_MS_MAX).
    result = await _register(env)
    assert [t.upstream_name for t in result.tools] == ["shout"]
