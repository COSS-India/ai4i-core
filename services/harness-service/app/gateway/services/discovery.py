"""Tool discovery for registration and refresh (impl-contract.md §3.2)."""

import asyncio
import logging
from typing import Any, Optional

import httpx

from app.gateway.schemas import DiscoveredTool, DiscoverRequest, DiscoverResponse
from app.gateway.services.credentials import credential_headers
from app.gateway.services.egress import EgressDenied, EgressPolicy
from app.gateway.services.executor import EgressSessionFactory
from app.gateway.services.mcp_client import McpError, McpSession

logger = logging.getLogger(__name__)

_HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options", "trace")
_READ_METHODS = {"GET", "HEAD"}
_PARAM_LOCATIONS = {"path", "query", "header"}
_MAX_REF_DEPTH = 64
# Caps the inlined size of a whole document: refs that fan out (A refs B twice, B refs C twice, ...)
# grow exponentially while staying far under the depth limit.
_MAX_DEREF_NODES = 200_000


class DiscoveryFailed(Exception):
    pass


class Discoverer:
    def __init__(
        self,
        policy: EgressPolicy,
        egress_factory: EgressSessionFactory,
        max_response_bytes: int,
        timeout_ms: int,
    ):
        self._policy = policy
        self._egress_factory = egress_factory
        self._max_response_bytes = max_response_bytes
        self._timeout_s = timeout_ms / 1000

    async def discover(self, request: DiscoverRequest) -> DiscoverResponse:
        """Raises EgressDenied or DiscoveryFailed."""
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


def _deref(node: Any, doc: dict[str, Any], budget: list[int], stack: tuple[str, ...] = ()) -> Any:
    """Inline local ``#/`` refs. A recursive ref becomes ``{}`` (accept anything).

    ``budget`` is a one-item counter of nodes left for the whole document; running out raises.
    """
    budget[0] -= 1
    if budget[0] < 0:
        raise DiscoveryFailed("openapi_doc expands to too large a schema")
    if isinstance(node, list):
        return [_deref(item, doc, budget, stack) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str):
        if not ref.startswith("#/"):
            raise DiscoveryFailed(f"External $ref '{ref}' is not supported")
        if ref in stack or len(stack) >= _MAX_REF_DEPTH:
            return {}
        resolved = _deref(_pointer(doc, ref), doc, budget, stack + (ref,))
        siblings = {k: _deref(v, doc, budget, stack) for k, v in node.items() if k != "$ref"}
        return {**resolved, **siblings} if isinstance(resolved, dict) else resolved
    return {k: _deref(v, doc, budget, stack) for k, v in node.items()}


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
    budget = [_MAX_DEREF_NODES]
    for path, raw_item in doc["paths"].items():
        item = _deref(raw_item, doc, budget)
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        for method in _HTTP_METHODS:
            op = item.get(method)
            if not isinstance(op, dict) or not op.get("operationId"):
                continue
            tool = _operation_tool(op, method.upper(), path, shared, base_url)
            if tool is not None:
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
