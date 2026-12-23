"""Tool discovery for registration and refresh (impl-contract.md §3.2)."""

import asyncio
import logging
from typing import Any, Optional

import httpx

from app.core.limits import TOOL_TIMEOUT_MS_MAX
from app.gateway.schemas import DiscoveredTool, DiscoverRequest, DiscoverResponse
from app.gateway.services.credentials import credential_headers
from app.gateway.services.egress import EgressDenied, EgressPolicy, EgressSessionFactory
from app.gateway.services.mcp_client import McpError, McpSession
from app.gateway.services.python_tools.client import PythonRunnerClient, PythonRunnerUnavailable
from app.gateway.services.python_tools.parser import ScriptError, parse_tools

logger = logging.getLogger(__name__)

_HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options", "trace")
_READ_METHODS = {"GET", "HEAD"}
_PARAM_LOCATIONS = {"path", "query", "header"}
_MAX_REF_DEPTH = 64
# Nodes walked while inlining a document's refs. A resolved ref is reused, so a shared
# schema is walked once; refs inside a recursive cycle can't be reused, and this bounds them.
_MAX_DEREF_NODES = 200_000
# Nodes of one tool's input or output schema, expanded: refs that fan out (A refs B twice,
# B refs C twice, ...) share objects while inlining but would serialize exponentially.
_MAX_TOOL_SCHEMA_NODES = 20_000


class DiscoveryFailed(Exception):
    pass


class PythonToolInvalid(Exception):
    """A custom_python script that can't be registered: not a valid tool
    script, or it fails to load. The message says why."""


class Discoverer:
    def __init__(
        self,
        policy: EgressPolicy,
        egress_factory: EgressSessionFactory,
        max_response_bytes: int,
        timeout_ms: int,
        python_runner: Optional[PythonRunnerClient] = None,
    ):
        self._policy = policy
        self._egress_factory = egress_factory
        self._max_response_bytes = max_response_bytes
        self._timeout_s = timeout_ms / 1000
        # None (PYTHON_RUNNER_URL unset): custom_python servers can't be registered.
        self._python = python_runner

    async def discover(self, request: DiscoverRequest) -> DiscoverResponse:
        """Raises EgressDenied, DiscoveryFailed, PythonToolInvalid or PythonRunnerUnavailable."""
        if request.source_type == "custom_python":
            return await self._discover_python(request)
        if request.endpoint_url is None:
            raise DiscoveryFailed(f"endpoint_url is required for source_type '{request.source_type}'")
        if request.source_type == "mcp_remote":
            return await self._discover_mcp(request)
        if request.openapi_doc is None:
            raise DiscoveryFailed("openapi_doc is required for source_type 'openapi'")
        # The registered endpoint must pass the same egress check the calls will.
        await self._policy.resolve_pinned(httpx.URL(request.endpoint_url))
        return DiscoverResponse(
            protocol_version=None,
            tools=parse_openapi(request.openapi_doc, request.endpoint_url),
        )

    async def _discover_python(self, request: DiscoverRequest) -> DiscoverResponse:
        """The tools are read from the script's AST; then the script is loaded
        once in the Python tool runner (python_tools/client.py), so what Monty
        can't run or a failing ``Tools()`` is reported now, not at the first
        call. Nothing of the script runs in this service."""
        if self._python is None:
            raise PythonRunnerUnavailable("Custom Python tools are not enabled here.")
        code = request.python_code
        if not code or not code.strip():
            raise PythonToolInvalid("python_code is required for source_type 'custom_python'")
        try:
            specs = parse_tools(code)
        except ScriptError as exc:
            raise PythonToolInvalid(str(exc)) from exc
        # The runner accepts at most a tool's longest timeout.
        check = await self._python.check(code, min(self._timeout_s, TOOL_TIMEOUT_MS_MAX / 1000))
        if not check.ok:
            raise PythonToolInvalid(f"The script failed to load: {check.output}")
        return DiscoverResponse(
            protocol_version=None,
            tools=[
                DiscoveredTool(
                    upstream_name=s.method,
                    description=s.description,
                    input_schema=s.parameters,
                    output_schema=None,
                    http_binding=None,
                    # Nothing in the script says it only reads; as for MCP without readOnlyHint.
                    side_effect="write",
                )
                for s in specs
            ],
        )

    async def _discover_mcp(self, request: DiscoverRequest) -> DiscoverResponse:
        try:
            async with asyncio.timeout(self._timeout_s), self._egress_factory(self._timeout_s) as egress:
                session = McpSession(
                    egress,
                    request.endpoint_url,
                    credential_headers(request.credential),
                    self._max_response_bytes,
                )
                version = await session.initialize()
                raw_tools = await session.list_tools()
        except EgressDenied:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise DiscoveryFailed("The MCP server did not respond in time") from exc
        except McpError as exc:
            raise DiscoveryFailed(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise DiscoveryFailed(f"The MCP request failed ({type(exc).__name__})") from exc
        return DiscoverResponse(protocol_version=version, tools=[_map_mcp_tool(t) for t in raw_tools if t.get("name")])


def _reject_external_refs(node: Any, tool_name: str) -> None:
    if isinstance(node, list):
        for item in node:
            _reject_external_refs(item, tool_name)
    elif isinstance(node, dict):
        for key in ("$ref", "$dynamicRef"):
            ref = node.get(key)
            if isinstance(ref, str) and not ref.startswith("#"):
                raise DiscoveryFailed(f"Tool '{tool_name}': external {key} '{ref}' is not supported")
        for value in node.values():
            _reject_external_refs(value, tool_name)


def _map_mcp_tool(tool: dict[str, Any]) -> DiscoveredTool:
    annotations = tool.get("annotations") or {}
    input_schema = tool.get("inputSchema")
    output_schema = tool.get("outputSchema")
    _reject_external_refs(input_schema, tool["name"])
    _reject_external_refs(output_schema, tool["name"])
    return DiscoveredTool(
        upstream_name=tool["name"],
        description=tool.get("description") or "",
        input_schema=input_schema if isinstance(input_schema, dict) else {"type": "object"},
        output_schema=output_schema if isinstance(output_schema, dict) else None,
        http_binding=None,
        side_effect="read" if annotations.get("readOnlyHint") is True else "write",
    )


# ── OpenAPI ──


def _pointer(doc: dict[str, Any], ref: str) -> Any:
    node: Any = doc
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise DiscoveryFailed(f"Unresolvable $ref '{ref}'")
    return node


class _RefInliner:
    """Inlines a document's local ``#/`` refs. A recursive ref becomes ``{}`` (accept anything).

    A ref whose expansion is the same wherever it appears is resolved once and the result
    object shared; the result must not be mutated.
    """

    def __init__(self, doc: dict[str, Any]):
        self._doc = doc
        self._budget = _MAX_DEREF_NODES
        self._resolved: dict[str, Any] = {}

    def inline(self, node: Any) -> Any:
        return self._walk(node, ())[0]

    def _walk(self, node: Any, stack: tuple[str, ...]) -> tuple[Any, frozenset[str]]:
        """The inlined node, and the refs of ``stack`` its expansion cut as recursive."""
        self._budget -= 1
        if self._budget < 0:
            raise DiscoveryFailed("openapi_doc expands to too large a schema")
        if isinstance(node, list):
            items = [self._walk(item, stack) for item in node]
            return [value for value, _ in items], frozenset().union(*(cut for _, cut in items))
        if not isinstance(node, dict):
            return node, frozenset()
        ref = node.get("$ref")
        if not isinstance(ref, str):
            members = {k: self._walk(v, stack) for k, v in node.items()}
            return {k: value for k, (value, _) in members.items()}, frozenset().union(*(c for _, c in members.values()))
        if not ref.startswith("#/"):
            raise DiscoveryFailed(f"External $ref '{ref}' is not supported")
        if ref in stack or len(stack) >= _MAX_REF_DEPTH:
            return {}, frozenset({ref})
        if ref in self._resolved:
            resolved, cut = self._resolved[ref], frozenset()
        else:
            resolved, cut = self._walk(_pointer(self._doc, ref), stack + (ref,))
            cut = cut - {ref}
            if not cut:
                self._resolved[ref] = resolved
        siblings = {k: self._walk(v, stack) for k, v in node.items() if k != "$ref"}
        cut = cut.union(*(c for _, c in siblings.values()))
        if not isinstance(resolved, dict):
            return resolved, cut
        return {**resolved, **{k: value for k, (value, _) in siblings.items()}}, cut


def _expanded_nodes(node: Any, seen: dict[int, int]) -> int:
    """Nodes of ``node`` as serialized, counting a shared object at each place it appears."""
    if not isinstance(node, (dict, list)):
        return 1
    known = seen.get(id(node))
    if known is None:
        children = node.values() if isinstance(node, dict) else node
        known = 1 + sum(_expanded_nodes(child, seen) for child in children)
        seen[id(node)] = known
    return known


def _json_schema(content: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for media_type, media in (content or {}).items():
        mt = media_type.split(";", 1)[0].strip().lower()
        if mt == "application/json" or mt.endswith("+json"):
            schema = (media or {}).get("schema")
            return schema if isinstance(schema, dict) else {}
    return None


def _output_schema(responses: dict[str, Any]) -> Optional[dict[str, Any]]:
    for code in sorted(responses or {}, key=str):
        if str(code).startswith("2"):
            schema = _json_schema((responses[code] or {}).get("content"))
            if schema is not None:
                return schema
    return None


def parse_openapi(doc: dict[str, Any], base_url: str) -> list[DiscoveredTool]:
    if not isinstance(doc.get("paths"), dict):
        raise DiscoveryFailed("openapi_doc has no paths")
    tools: list[DiscoveredTool] = []
    inliner = _RefInliner(doc)
    sizes: dict[int, int] = {}
    for path, raw_item in doc["paths"].items():
        item = inliner.inline(raw_item)
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        for method in _HTTP_METHODS:
            op = item.get(method)
            if not isinstance(op, dict) or not op.get("operationId"):
                continue
            tool = _operation_tool(op, method.upper(), path, shared, base_url)
            if tool is None:
                continue
            for schema in (tool.input_schema, tool.output_schema):
                if _expanded_nodes(schema, sizes) > _MAX_TOOL_SCHEMA_NODES:
                    raise DiscoveryFailed(f"Operation '{op['operationId']}' has too large a schema")
            tools.append(tool)
    return tools


def _merge_parameters(op: dict[str, Any], shared: list[Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Path-level then operation-level parameters by (name, in); the operation's win."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for param in [*shared, *(op.get("parameters") or [])]:
        if isinstance(param, dict) and param.get("name") and param.get("in"):
            merged[(param["name"], param["in"])] = param
    return merged


def _parameter_schema(param: dict[str, Any]) -> dict[str, Any]:
    schema = param.get("schema")
    if not isinstance(schema, dict):
        schema = _json_schema(param.get("content")) or {}
    schema = dict(schema)
    if param.get("description") and "description" not in schema:
        schema["description"] = param["description"]
    return schema


def _operation_inputs(
    op: dict[str, Any], shared: list[Any]
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """The operation's path, query and header parameters: (properties, required, locations)."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    locations: dict[str, str] = {}
    for (name, location), param in _merge_parameters(op, shared).items():
        if location not in _PARAM_LOCATIONS:
            continue
        properties[name] = _parameter_schema(param)
        locations[name] = location
        if location == "path" or param.get("required"):
            required.append(name)
    return properties, required, locations


def _operation_tool(
    op: dict[str, Any], method: str, path: str, shared: list[Any], base_url: str
) -> Optional[DiscoveredTool]:
    properties, required, params = _operation_inputs(op, shared)

    request_body = op.get("requestBody") or {}
    body_schema = _json_schema(request_body.get("content"))
    has_body = body_schema is not None
    if has_body:
        if "body" in properties:
            logger.warning("Skipping operation %s: a parameter is named 'body'", op["operationId"])
            return None
        properties["body"] = body_schema
        if request_body.get("required"):
            required.append("body")

    input_schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        input_schema["required"] = required
    return DiscoveredTool(
        upstream_name=op["operationId"],
        description=op.get("description") or op.get("summary") or "",
        input_schema=input_schema,
        output_schema=_output_schema(op.get("responses") or {}),
        http_binding={
            "method": method,
            "base_url": base_url,
            "path": path,
            "params": params,
            "body": has_body,
        },
        side_effect="read" if method in _READ_METHODS else "write",
    )
