"""Uploaded tools exposed in OpenAI's function-calling format (Responses API).

Same upload contract as manager.py (Open WebUI-style `class Tools`, schema
read from the AST by parser.py, script run in-process), but its own store
(OPENAI_DYNAMIC_TOOLS_DIR). The difference is the output: instead of LangChain tools in the registry, each public method
becomes a Responses-API function definition, like admin_apis_openai.py:

    {"type": "function", "name": "<tool_id>_<method>", "description": ...,
     "parameters": {...}, "strict": True}

https://developers.openai.com/api/docs/guides/function-calling?api-mode=responses

Strict mode needs every property in "required", "additionalProperties": False
and a concrete type on every schema. So:
  * an argument with a default becomes nullable (["string", "null"]); the model
    sends null to mean "use the default", and call_tool drops nulls;
  * the default value moves into the description (strict mode has no "default");
  * a method whose schema cannot be made strict (an untyped argument, a free-form
    dict, a list of untyped items) is emitted with "strict": False instead.

Usage:

    openai_tools.install("currency", source)        # on upload
    resp = client.responses.create(model=..., input=messages, tools=openai_tools.definitions())
    for item in resp.output:
        if item.type == "function_call":
            result = await openai_tools.call_tool(item.name, item.arguments)

WARNING: as in manager.py, uploaded code runs inside the service process.
"""
import copy
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.tools.admin_apis_openai import HANDLERS
from app.tools.dynamic.store import openai_store as store
from app.tools.dynamic.manager import _caller, _load
from app.tools.dynamic.parser import MethodSpec, ScriptError, parse_tools

logger = logging.getLogger(__name__)

# Built-in OpenAI-agent tools (app/openai_agent/tools.py); uploads may not shadow them.
BUILTIN_NAMES = frozenset(HANDLERS) | {"execute_python"}

# OpenAI function names: letters, digits, underscores and dashes, at most 64 chars.
FUNCTION_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


@dataclass
class _Entry:
    tool_id: str
    definition: dict[str, Any]
    call: Callable[..., Awaitable[Any]]


_tools: dict[str, _Entry] = {}  # function name -> entry


# ── schema conversion: parser.py's JSON schema -> OpenAI strict function ──

_PY_JSON = {str: "string", bool: "boolean", int: "integer", float: "number"}


def _type_enum(schema: dict[str, Any]) -> None:
    """Give a Literal[...] enum a "type" when all its values share one JSON type."""
    if "enum" in schema and "type" not in schema:
        kinds = {_PY_JSON.get(type(v)) for v in schema["enum"]}
        if len(kinds) == 1 and None not in kinds:
            schema["type"] = kinds.pop()


def _strict_ok(schema: dict[str, Any]) -> bool:
    """True if strict mode can express this property schema."""
    if "enum" in schema:
        return "type" in schema  # mixed-type Literal: no single type to give it
    t = schema.get("type")
    if t is None or t == "object":  # untyped, or free-form dict (strict needs fixed properties)
        return False
    if t == "array":
        return _strict_ok(schema.get("items") or {})
    return True


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    if "enum" in schema:
        schema["enum"] = [*schema["enum"], None]
        if "type" in schema:
            schema["type"] = [schema["type"], "null"]
    else:
        schema["type"] = [schema["type"], "null"]
    return schema


def _to_openai(name: str, spec: MethodSpec) -> dict[str, Any]:
    props: dict[str, Any] = copy.deepcopy(spec.parameters.get("properties", {}))
    required = set(spec.parameters.get("required", []))
    for schema in props.values():
        _type_enum(schema)
    strict = all(_strict_ok(p) for p in props.values())

    for arg, schema in props.items():
        if "default" in schema:
            default = schema.pop("default")
            note = f"Default: {json.dumps(default)}; send null to use it."
            schema["description"] = f"{schema['description']} {note}" if "description" in schema else note
        if strict and arg not in required:
            _nullable(schema)

    parameters: dict[str, Any] = {"type": "object", "properties": props}
    if strict:
        parameters["required"] = list(props)
        parameters["additionalProperties"] = False
    else:
        parameters["required"] = [a for a in props if a in required]

    return {"type": "function", "name": name, "description": spec.description,
            "parameters": parameters, "strict": strict}


# ── install / uninstall ──

def _register(tool_id: str, tools: Any, specs: list[MethodSpec]) -> list[str]:
    names = [f"{tool_id}_{s.method}" for s in specs]
    for name in names:
        if not FUNCTION_NAME.match(name):
            raise ScriptError(f"{name!r} is not a valid OpenAI function name (max 64 chars, [a-zA-Z0-9_-])")
        if name in BUILTIN_NAMES:
            raise ScriptError(f"function name {name!r} is already taken by a built-in tool")
        owner = _tools.get(name)
        if owner and owner.tool_id != tool_id:
            raise ScriptError(f"function name {name!r} is already taken by {owner.tool_id}")

    _remove(tool_id)  # replace on re-upload
    for name, s in zip(names, specs):
        _tools[name] = _Entry(tool_id, _to_openai(name, s), _caller(getattr(tools, s.method)))
    return names


def _remove(tool_id: str) -> list[str]:
    names = [n for n, e in _tools.items() if e.tool_id == tool_id]
    for n in names:
        del _tools[n]
    return names


def install(tool_id: str, source: str) -> list[str]:
    """Validate, load and save an uploaded script; returns the function names it adds."""
    store.path_for(tool_id)          # validate the id before anything else
    specs = parse_tools(source)      # raises ScriptError, nothing saved
    tools = _load(tool_id, source, store.path_for(tool_id))  # raises ScriptError, nothing saved
    names = _register(tool_id, tools, specs)  # raises ScriptError on a bad name, nothing saved
    store.save(tool_id, source)
    return names


def uninstall(tool_id: str) -> list[str]:
    store.delete(tool_id)
    return _remove(tool_id)


def load_all() -> dict[str, list[str]]:
    """Re-register every stored script at startup."""
    loaded = {}
    for tool_id in store.all_ids():
        try:
            source = store.path_for(tool_id).read_text()
            loaded[tool_id] = _register(tool_id, _load(tool_id, source, store.path_for(tool_id)), parse_tools(source))
        except Exception:  # one bad script must not stop the service
            logger.exception("skipping dynamic tool %s", tool_id)
    return loaded


# ── what the model sees / what runs ──

def definitions() -> list[dict[str, Any]]:
    """The `tools=` list for client.responses.create(...)."""
    return [e.definition for e in _tools.values()]


def names() -> list[str]:
    return list(_tools)


def origin(name: str) -> str | None:
    """The tool id an uploaded function came from, None if it is not an uploaded one."""
    entry = _tools.get(name)
    return entry.tool_id if entry else None


async def call_tool(name: str, arguments: str | dict[str, Any]) -> Any:
    """Run a function_call from the model. `arguments` is the JSON string the API returns."""
    entry = _tools.get(name)
    if entry is None:
        raise ValueError(f"unknown tool {name!r}")
    args = json.loads(arguments) if isinstance(arguments, str) else arguments
    # Strict mode sends every key; a null means "use the default".
    args = {k: v for k, v in (args or {}).items() if v is not None}
    return await entry.call(**args)
