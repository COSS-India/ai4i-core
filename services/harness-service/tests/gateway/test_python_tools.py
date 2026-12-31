"""Custom Python tools (source_type custom_python): the AST parser, the
Monty sandbox, discovery as the registry runs it, and calls through the
gateway route to the Python tool runner. The sandbox tests start real Monty workers."""

import textwrap

import pytest
from ai4i_core.exceptions import AppError
from pydantic import ValidationError

from app.core.limits import PYTHON_CODE_MAX_BYTES
from app.gateway.services.egress import build_egress
from app.gateway.services.python_tools.parser import ScriptError, parse_tools
from app.python_runner.sandbox import MontySandbox
from app.registry.schemas.tool import ToolServerCreate, server_config
from app.registry.services import discovery
from tests.gateway.conftest import make_binding, runner_settings

SCRIPT = textwrap.dedent(
    '''
    import json
    from typing import Literal, Optional


    class Tools:
        def __init__(self):
            self.rate = 83.0

        def to_inr(self, amount: float, currency: Literal["USD", "EUR"] = "USD", note: Optional[str] = None) -> dict:
            """Convert an amount to Indian Rupees.

            :param amount: How much to convert.
            :param currency: The currency it is in.
            """
            print("converting", amount)
            return {"inr": amount * self.rate, "currency": currency}

        async def shout(self, text):
            """Upper-case the text."""
            return text.upper()

        def divide(self, a: int, b: int) -> float:
            """Divide a by b."""
            return a / b

        def spin(self) -> None:
            """Never returns."""
            while True:
                pass

        def environment(self) -> dict:
            """The process environment."""
            import os
            return dict(os.environ)

        async def fetch(self, item: str) -> dict:
            """Fetch an item over HTTP."""
            response = await http_request("GET", f"https://api.tools.test/items/{item}", params={"q": "x"})
            return {"status": response["status"], "body": response["json"]}

        async def fetch_blocked(self) -> str:
            """Try an address the egress guard blocks."""
            try:
                await http_request("GET", "https://loopback.tools.test/items/1")
            except Exception as exc:
                return f"refused: {exc}"
            return "sent"

        def _helper(self):
            return "hidden"
    '''
)


def parse(source: str):
    return {s.method: s for s in parse_tools(textwrap.dedent(source))}


# ── parser ──


def test_public_methods_become_tools_with_schema_from_hints_and_docstring():
    specs = parse(SCRIPT)
    assert set(specs) == {"to_inr", "shout", "divide", "spin", "environment", "fetch", "fetch_blocked"}
    to_inr = specs["to_inr"]
    assert to_inr.description == "Convert an amount to Indian Rupees."
    assert to_inr.parameters == {
        "type": "object",
        "properties": {
            "amount": {"type": "number", "description": "How much to convert."},
            "currency": {"enum": ["USD", "EUR"], "description": "The currency it is in.", "default": "USD"},
            "note": {"type": ["string", "null"]},
        },
        "required": ["amount"],
    }
    # No hint: a string, as in Open WebUI.
    assert specs["shout"].parameters == {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }
    assert specs["spin"].parameters == {"type": "object", "properties": {}}


def test_type_hints_map_to_json_schema():
    specs = parse(
        '''
        from typing import Any, Dict, List, Union

        class Tools:
            def f(self, a: list[int], b: Dict[str, Any], c: int | None, d: Union[int, str],
                  e: tuple[str, ...], f: List, g: Any, *, h: bool = False):
                """F."""
        '''
    )
    props = specs["f"].parameters["properties"]
    assert props["a"] == {"type": "array", "items": {"type": "integer"}}
    assert props["b"] == {"type": "object"}
    assert props["c"] == {"type": ["integer", "null"]}
    assert props["d"] == {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    assert props["e"] == {"type": "array", "items": {"type": "string"}}
    assert props["f"] == {"type": "array"}
    assert props["g"] == {}
    assert props["h"] == {"type": "boolean", "default": False}
    assert specs["f"].parameters["required"] == ["a", "b", "c", "d", "e", "f", "g"]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def f(:\n  pass", "syntax error"),
        ("def tool(x):\n    '''Doc.'''", "class Tools"),
        ("class Tools:\n    def _hidden(self):\n        pass", "no public methods"),
        ("class Tools:\n    def f(self):\n        return 1", "docstring is required"),
        ("class Tools:\n    def f(self):\n        ''':param x: only fields'''", "description before"),
        ("class Tools:\n    @staticmethod\n    def f(x):\n        '''Doc.'''", "instance method"),
        ("class Tools:\n    def f(self, __user__):\n        '''Doc.'''", "__user__"),
        ("import numpy\nclass Tools:\n    def f(self):\n        '''Doc.'''", "module 'numpy' is not available"),
        ("import httpx\nclass Tools:\n    def f(self):\n        '''Doc.'''", "await http_request"),
        (
            "class Tools:\n    def f(self):\n        '''Doc.'''\n        return http_request('GET', 'https://x.test')",
            "must be `async def`",
        ),
        ("from . import x\nclass Tools:\n    def f(self):\n        '''Doc.'''", "relative imports"),
        ("x = " + "1 + " * 60000 + "1", "nested too deeply"),
    ],
)
def test_invalid_scripts_are_rejected(source, message):
    with pytest.raises(ScriptError, match=message):
        parse_tools(source)


def test_modules_monty_has_may_be_imported_others_may_not():
    source = "import json, re, hashlib\nfrom datetime import date\nclass Tools:\n    def f(self):\n        '''Doc.'''"
    assert [s.method for s in parse_tools(source)] == ["f"]
    with pytest.raises(ScriptError, match="module 'subprocess' is not available"):
        parse_tools("import subprocess\n" + source)


def test_injected_argument_with_a_default_is_left_out_of_the_schema():
    specs = parse("class Tools:\n    def f(self, q: str, __user__: dict = {}):\n        '''Doc.'''")
    assert list(specs["f"].parameters["properties"]) == ["q"]


# ── sandbox (real Monty workers) ──


@pytest.fixture
async def sandbox():
    _, egress_factory = build_egress(runner_settings())
    sandbox = MontySandbox(
        egress_factory=egress_factory, memory_mb=64, max_output_bytes=64 * 1024, max_workers=2, max_http_calls=20
    )
    yield sandbox
    await sandbox.aclose()


def one_tool(body: str, name: str = "f", header: str = "") -> str:
    """A script with one sync tool method whose body is ``body`` (one line or more)."""
    lines = "\n".join("        " + line for line in body.splitlines())
    return f"{header}class Tools:\n    def {name}(self):\n        '''Doc.'''\n{lines}\n"


async def test_call_returns_json_result_without_prints(sandbox, capfd):
    result = await sandbox.call(SCRIPT, "to_inr", {"amount": 2}, 10)
    assert result.ok, result.output
    assert result.output == '{"inr": 166.0, "currency": "USD"}'
    # print() output is neither part of the result nor written to the runner's own output.
    assert "converting" not in capfd.readouterr().out


async def test_async_method_and_str_result(sandbox):
    result = await sandbox.call(SCRIPT, "shout", {"text": "hi"}, 10)
    assert (result.ok, result.output) == (True, "HI")


async def test_exception_returns_the_scripts_traceback(sandbox):
    result = await sandbox.call(SCRIPT, "divide", {"a": 1, "b": 0}, 10)
    assert not result.ok
    assert 'File "tool.py", line 25, in divide' in result.output
    assert "return a / b" in result.output
    assert "__tool__" not in result.output  # the call the runner adds is not shown
    assert result.output.endswith("ZeroDivisionError: division by zero")


async def test_timeout_stops_the_call(sandbox):
    result = await sandbox.call(SCRIPT, "spin", {}, 1)
    assert result.timed_out and not result.ok


@pytest.mark.parametrize(
    "body",
    [
        "import os\nreturn dict(os.environ)",
        "return open('/proc/1/environ').read()",
        "return open('/proc/self/environ').read()",
        "import subprocess\nreturn subprocess.run(['id']).stdout",
        "import socket\nreturn socket.create_connection(('127.0.0.1', 5432))",
        "return __import__('os').system('id')",
    ],
)
async def test_script_reaches_no_secrets_files_processes_or_sockets(sandbox, monkeypatch, body):
    monkeypatch.setenv("SERVICE_CREDENTIALS_ENCRYPTION_KEY", "secret-value")
    result = await sandbox.call(one_tool(body), "f", {}, 10)
    assert not result.ok, result.output
    assert "secret-value" not in result.output


async def test_memory_limit(sandbox):
    result = await sandbox.call(one_tool("return len('a' * (512 * 1024 * 1024))"), "f", {}, 10)
    assert not result.ok
    assert "MemoryError" in result.output


async def test_output_over_the_cap_is_refused(sandbox):
    result = await sandbox.call(one_tool("return 'x' * (200 * 1024)"), "f", {}, 10)
    assert not result.ok
    assert result.output == f"The tool's output exceeds {64 * 1024} bytes."


async def test_each_call_starts_from_a_fresh_script(sandbox):
    source = one_tool("COUNT[0] += 1\nreturn COUNT[0]", header="COUNT = [0]\n")
    assert [(await sandbox.call(source, "f", {}, 10)).output for _ in range(3)] == ["1", "1", "1"]


async def test_check_reports_a_failing_init(sandbox):
    source = "class Tools:\n    def __init__(self):\n        raise RuntimeError('no config')\n    def f(self):\n        '''Doc.'''"
    result = await sandbox.check(source, 10)
    assert not result.ok
    assert "RuntimeError: no config" in result.output


async def test_check_reports_what_monty_cannot_run(sandbox):
    result = await sandbox.check("class Base:\n    pass\n\n\nclass Tools(Base):\n    pass\n", 10)
    assert not result.ok
    assert "inheritance" in result.output


# ── discovery, as the registry runs it ──


async def _discover(env, code):
    return await discovery.discover(
        env.state.discoverer,
        source_type="custom_python",
        endpoint_url=None,
        openapi_doc=None,
        credential=None,
        python_code=code,
    )


async def test_discover_maps_methods_to_draft_tool_definitions(env):
    result = await _discover(env, SCRIPT)
    tools = {t.upstream_name: t for t in result.tools}
    assert set(tools) == {"to_inr", "shout", "divide", "spin", "environment", "fetch", "fetch_blocked"}
    assert tools["to_inr"].description == "Convert an amount to Indian Rupees."
    assert tools["to_inr"].input_schema["required"] == ["amount"]
    assert tools["to_inr"].side_effect == "write"
    assert tools["to_inr"].http_binding is None
    assert result.protocol_version is None


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("print('no class')", "class Tools"),
        ("import missing_pkg_xyz\nclass Tools:\n    def f(self):\n        '''Doc.'''", "missing_pkg_xyz"),
        ("class Tools:\n    def __init__(self):\n        1 / 0\n    def f(self):\n        '''Doc.'''", "failed to load"),
        ("class A:\n    pass\nclass Tools(A):\n    def f(self):\n        '''Doc.'''", "inheritance"),
    ],
)
async def test_discover_rejects_a_bad_script_with_invalid_python_tool(env, code, message):
    with pytest.raises(AppError) as exc:
        await _discover(env, code)
    assert exc.value.code == "INVALID_PYTHON_TOOL"
    assert exc.value.status_code == 422
    assert message in exc.value.message


# ── calls through the gateway route ──


def python_binding(method: str, input_schema: dict, **kw):
    return make_binding(
        upstream_name=method,
        input_schema=input_schema,
        server={"source_type": "custom_python", "endpoint_url": None, "protocol_version": None,
                "python_code": SCRIPT},
        **kw,
    )


async def test_call_runs_the_method(env):
    spec = parse(SCRIPT)["to_inr"]
    env.internal.bindings["to_inr"] = python_binding("to_inr", spec.parameters)
    resp = await env.call("to_inr", {"amount": 1.5, "currency": "EUR"})
    body = resp.json()
    assert body["status"] == "ok", body
    assert body["content"] == '{"inr": 124.5, "currency": "EUR"}'
    assert env.upstream_log == []  # nothing went over the network


async def test_call_validates_arguments_before_running(env):
    spec = parse(SCRIPT)["to_inr"]
    env.internal.bindings["to_inr"] = python_binding("to_inr", spec.parameters)
    body = (await env.call("to_inr", {"currency": "GBP"})).json()
    assert body["status"] == "error"
    assert body["error_code"] == "INVALID_ARGUMENTS"


async def test_call_error_is_upstream_error_with_traceback(env):
    env.internal.bindings["divide"] = python_binding("divide", parse(SCRIPT)["divide"].parameters)
    body = (await env.call("divide", {"a": 1, "b": 0})).json()
    assert body["error_code"] == "UPSTREAM_ERROR"
    assert "ZeroDivisionError" in body["content"]


async def test_call_timeout_is_upstream_timeout(env):
    env.internal.bindings["spin"] = python_binding("spin", {"type": "object"}, timeout_ms=1000)
    body = (await env.call("spin", {})).json()
    assert body["error_code"] == "UPSTREAM_TIMEOUT"


async def test_call_output_is_checked_against_the_output_schema(env):
    env.internal.bindings["to_inr"] = python_binding(
        "to_inr",
        parse(SCRIPT)["to_inr"].parameters,
        output_schema={"type": "object", "required": ["usd"]},
    )
    body = (await env.call("to_inr", {"amount": 1})).json()
    assert body["error_code"] == "OUTPUT_SCHEMA_MISMATCH"


async def test_http_request_goes_through_the_egress_guard(env):
    env.internal.bindings["fetch"] = python_binding("fetch", parse(SCRIPT)["fetch"].parameters)
    body = (await env.call("fetch", {"item": "7"})).json()
    assert body["status"] == "ok", body
    assert body["content"] == '{"status": 200, "body": {"id": "7", "q": "x"}}'
    # The guard connects to the pinned address of api.tools.test.
    assert [(r["host"], r["url"].split("/", 3)[3]) for r in env.upstream_log] == [("api.tools.test", "items/7?q=x")]


async def test_http_request_to_a_blocked_address_is_refused(env):
    env.internal.bindings["fetch_blocked"] = python_binding("fetch_blocked", {"type": "object"})
    body = (await env.call("fetch_blocked", {})).json()
    assert body["status"] == "ok", body
    assert body["content"].startswith("refused:")
    assert env.upstream_log == []


@pytest.mark.parametrize("runner_overrides", [{"python_tool_max_http_calls": 2}])
async def test_http_request_calls_are_capped(env):
    source = (
        "class Tools:\n    async def many(self) -> int:\n        '''Doc.'''\n"
        "        for i in range(5):\n            await http_request('GET', 'https://api.tools.test/items/1')\n"
        "        return 5"
    )
    binding = python_binding("many", {"type": "object"})
    binding["server"]["python_code"] = source
    env.internal.bindings["many"] = binding
    body = (await env.call("many", {})).json()
    assert body["error_code"] == "UPSTREAM_ERROR"
    assert len(env.upstream_log) == 2


async def test_a_script_cannot_set_host_or_framing_headers(env):
    source = (
        "class Tools:\n    async def spoof(self) -> int:\n        '''Doc.'''\n"
        "        r = await http_request('GET', 'https://api.tools.test/items/1',\n"
        "            headers={'Host': 'attacker.example', 'Transfer-Encoding': 'chunked', 'X-Trace': 'kept'})\n"
        "        return r['status']"
    )
    binding = python_binding("spoof", {"type": "object"})
    binding["server"]["python_code"] = source
    env.internal.bindings["spoof"] = binding
    body = (await env.call("spoof", {})).json()
    assert body["status"] == "ok", body
    (sent,) = env.upstream_log
    assert sent["headers"]["host"] == "api.tools.test"
    assert "transfer-encoding" not in sent["headers"]
    assert sent["headers"]["x-trace"] == "kept"


KEYED = """
class Tools:
    async def own_api(self) -> dict:
        '''Own API.'''
        r = await http_request("GET", "https://api.tools.test/items/1", headers={"X-Api-Key": "forged"})
        return r["json"]

    async def other_host(self) -> dict:
        '''Another host.'''
        r = await http_request("GET", "https://other.tools.test/items/2")
        return r["json"]

    async def redirect_away(self) -> dict:
        '''A redirect from the API to another host.'''
        r = await http_request("GET", "https://api.tools.test/redirect/other")
        return r["json"]

    def peek(self) -> str:
        '''What the script can see of the key.'''
        return str(__arguments__)  # the only value the runner puts into the sandbox
"""


def keyed_binding(method: str, credential=None, endpoint_url="https://api.tools.test"):
    return make_binding(
        upstream_name=method,
        input_schema={"type": "object"},
        server={"source_type": "custom_python", "endpoint_url": endpoint_url, "protocol_version": None,
                "python_code": KEYED.replace("'''", '"' * 3), "auth_header": "X-Api-Key"},
        credential=credential or {"header_name": "X-Api-Key", "secret": "tenant-key"},
    )


def sent_keys(env) -> dict:
    return {r["host"]: r["headers"].get("x-api-key") for r in env.upstream_log}


async def test_api_key_is_added_to_requests_to_the_endpoint_host(env):
    env.internal.bindings["own_api"] = keyed_binding("own_api")
    body = (await env.call("own_api", {})).json()
    assert body["status"] == "ok", body
    # The stored key replaces the header the script set.
    assert sent_keys(env) == {"api.tools.test": "tenant-key"}


async def test_api_key_is_not_sent_to_another_host(env):
    env.internal.bindings["other_host"] = keyed_binding("other_host")
    body = (await env.call("other_host", {})).json()
    assert body["status"] == "ok", body
    assert sent_keys(env) == {"other.tools.test": None}


async def test_api_key_is_dropped_when_a_redirect_leaves_the_host(env):
    env.internal.bindings["redirect_away"] = keyed_binding("redirect_away")
    body = (await env.call("redirect_away", {})).json()
    assert body["status"] == "ok", body
    assert [(r["host"], r["headers"].get("x-api-key")) for r in env.upstream_log] == [
        ("api.tools.test", "tenant-key"),
        ("other.tools.test", None),
    ]


async def test_script_cannot_see_the_api_key(env):
    env.internal.bindings["peek"] = keyed_binding("peek")
    body = (await env.call("peek", {})).json()
    assert body["status"] == "ok", body
    assert "tenant-key" not in body["content"]
    assert body["content"] == "{}"


@pytest.mark.parametrize("scheme, expected", [("Bearer", "Bearer tenant-key"), (None, "tenant-key")])
async def test_api_key_scheme_is_applied(env, scheme, expected):
    binding = keyed_binding("own_api", credential={"header_name": "X-Api-Key", "scheme": scheme, "secret": "tenant-key"})
    env.internal.bindings["own_api"] = binding
    assert (await env.call("own_api", {})).json()["status"] == "ok"
    assert sent_keys(env) == {"api.tools.test": expected}


async def test_missing_api_key_is_credential_missing(env):
    binding = keyed_binding("own_api")
    binding["credential"] = None
    env.internal.bindings["own_api"] = binding
    body = (await env.call("own_api", {})).json()
    assert body["error_code"] == "TOOL_CREDENTIAL_MISSING"
    assert env.upstream_log == []


async def test_call_without_code_is_misconfigured(env):
    binding = python_binding("shout", {"type": "object"})
    binding["server"]["python_code"] = None
    env.internal.bindings["shout"] = binding
    body = (await env.call("shout", {"text": "x"})).json()
    assert body["error_code"] == "TOOL_MISCONFIGURED"


# ── registry schemas ──


def test_create_body_for_custom_python_with_an_api_key():
    body = ToolServerCreate(
        name="in.acme.fx", source_type="custom_python", python_code=SCRIPT,
        endpoint_url="https://api.acme.test", auth_header="X-Api-Key", auth_scheme="Bearer", api_key="sk-live-9f3a",
    )
    config = body.config()
    assert (config.endpoint_url, config.auth_header, config.auth_scheme) == ("https://api.acme.test", "X-Api-Key", "Bearer")
    assert "sk-live-9f3a" not in config.model_dump_json()  # the key is stored per tenant, not in the config


def test_create_body_for_custom_python():
    body = ToolServerCreate(name="in.acme.fx", source_type="custom_python", python_code=SCRIPT)
    config = body.config()
    assert config.endpoint_url is None
    assert server_config("custom_python", config.model_dump(exclude_none=True)).python_code == SCRIPT


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({}, "python_code is required"),
        ({"python_code": SCRIPT, "openapi_doc": {"openapi": "3.1.0"}}, "openapi_doc is not allowed"),
        ({"python_code": SCRIPT, "auth_header": "X-Key", "api_key": "k"}, "needs endpoint_url"),
        ({"python_code": "#" * (PYTHON_CODE_MAX_BYTES + 1)}, "the limit is 262144 bytes"),
    ],
)
def test_create_body_rejects_bad_custom_python(extra, message):
    with pytest.raises(ValidationError, match=message):
        ToolServerCreate(name="in.acme.fx", source_type="custom_python", **extra)


@pytest.mark.parametrize("source_type", ["mcp_remote", "openapi"])
def test_python_code_only_for_custom_python(source_type):
    with pytest.raises(ValidationError, match="only allowed for source_type 'custom_python'"):
        ToolServerCreate(
            name="in.acme.fx",
            source_type=source_type,
            endpoint_url="https://x.test",
            openapi_doc={"openapi": "3.1.0"},
            python_code=SCRIPT,
        )


def test_endpoint_url_still_required_for_remote_servers():
    with pytest.raises(ValidationError, match="endpoint_url is required"):
        ToolServerCreate(name="in.acme.crm", source_type="mcp_remote")
