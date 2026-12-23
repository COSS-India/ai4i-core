"""Custom Python tools (source_type custom_python): the AST parser, the
isolated runner, discovery as the registry runs it, and calls through the
gateway route. The runner tests start real child processes."""

import textwrap

import pytest
from ai4i_core.exceptions import AppError
from pydantic import ValidationError

from app.core.limits import PYTHON_CODE_MAX_BYTES
from app.gateway.services.python_tools.parser import ScriptError, parse_tools
from app.gateway.services.python_tools.runner import PythonRunner
from app.registry.schemas.tool import ToolServerCreate, server_config
from app.registry.services import discovery
from tests.gateway.conftest import make_binding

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

        def _helper(self):
            return "hidden"
    '''
)


def parse(source: str, allowed=frozenset()):
    return {s.method: s for s in parse_tools(textwrap.dedent(source), allowed)}


# ── parser ──


def test_public_methods_become_tools_with_schema_from_hints_and_docstring():
    specs = parse(SCRIPT)
    assert set(specs) == {"to_inr", "shout", "divide", "spin", "environment"}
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
        ("import numpy\nclass Tools:\n    def f(self):\n        '''Doc.'''", "package 'numpy' is not available"),
        ("from . import x\nclass Tools:\n    def f(self):\n        '''Doc.'''", "relative imports"),
    ],
)
def test_invalid_scripts_are_rejected(source, message):
    with pytest.raises(ScriptError, match=message):
        parse_tools(source)


def test_allowed_packages_and_the_standard_library_may_be_imported():
    source = "import json, httpx\nfrom datetime import date\nclass Tools:\n    def f(self):\n        '''Doc.'''"
    assert [s.method for s in parse_tools(source, frozenset({"httpx"}))] == ["f"]
    with pytest.raises(ScriptError, match="httpx"):
        parse_tools(source)


def test_injected_argument_with_a_default_is_left_out_of_the_schema():
    specs = parse("class Tools:\n    def f(self, q: str, __user__: dict = {}):\n        '''Doc.'''")
    assert list(specs["f"].parameters["properties"]) == ["q"]


# ── runner (real child processes) ──


@pytest.fixture
def runner():
    return PythonRunner(memory_mb=256, max_output_bytes=64 * 1024)


async def test_call_returns_json_result_and_captures_prints(runner):
    result = await runner.call(SCRIPT, "to_inr", {"amount": 2}, 10)
    assert result.ok, result.output
    assert result.output == '{"inr": 166.0, "currency": "USD"}'
    assert result.logs == "converting 2\n"


async def test_async_method_and_str_result(runner):
    result = await runner.call(SCRIPT, "shout", {"text": "hi"}, 10)
    assert (result.ok, result.output) == (True, "HI")


async def test_exception_returns_the_scripts_traceback(runner):
    result = await runner.call(SCRIPT, "divide", {"a": 1, "b": 0}, 10)
    assert not result.ok
    assert 'File "tool.py"' in result.output
    assert result.output.endswith("ZeroDivisionError: division by zero")
    assert "child.py" not in result.output


async def test_timeout_kills_the_child(runner):
    result = await runner.call(SCRIPT, "spin", {}, 1)
    assert result.timed_out and not result.ok


async def test_child_gets_no_service_environment(runner, monkeypatch):
    monkeypatch.setenv("SERVICE_CREDENTIALS_ENCRYPTION_KEY", "secret")
    result = await runner.call(SCRIPT, "environment", {}, 10)
    assert result.ok
    assert "secret" not in result.output
    assert "SERVICE_CREDENTIALS_ENCRYPTION_KEY" not in result.output


async def test_memory_limit(runner):
    source = "class Tools:\n    def hog(self):\n        '''Doc.'''\n        return len(bytearray(1024 ** 3))"
    result = await runner.call(source, "hog", {}, 10)
    assert not result.ok
    assert "MemoryError" in result.output


async def test_output_over_the_cap_is_refused(runner):
    source = "class Tools:\n    def big(self):\n        '''Doc.'''\n        return 'x' * (200 * 1024)"
    result = await runner.call(source, "big", {}, 10)
    assert result.too_large and not result.ok


async def test_check_reports_a_failing_init(runner):
    source = "class Tools:\n    def __init__(self):\n        raise RuntimeError('no config')\n    def f(self):\n        '''Doc.'''"
    result = await runner.check(source, ["f"], 10)
    assert not result.ok
    assert "RuntimeError: no config" in result.output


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
    assert set(tools) == {"to_inr", "shout", "divide", "spin", "environment"}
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


async def test_call_without_code_is_misconfigured(env):
    binding = python_binding("shout", {"type": "object"})
    binding["server"]["python_code"] = None
    env.internal.bindings["shout"] = binding
    body = (await env.call("shout", {"text": "x"})).json()
    assert body["error_code"] == "TOOL_MISCONFIGURED"


# ── registry schemas ──


def test_create_body_for_custom_python():
    body = ToolServerCreate(name="in.acme.fx", source_type="custom_python", python_code=SCRIPT)
    config = body.config()
    assert config.endpoint_url is None
    assert server_config("custom_python", config.model_dump(exclude_none=True)).python_code == SCRIPT


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({}, "python_code is required"),
        ({"python_code": SCRIPT, "endpoint_url": "https://x.test"}, "not allowed"),
        ({"python_code": SCRIPT, "auth_header": "X-Key"}, "takes no API key"),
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

