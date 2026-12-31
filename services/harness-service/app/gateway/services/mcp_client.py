"""Minimal MCP client over Streamable HTTP (JSON-RPC over POST).

Supports protocol versions 2025-11-25 and 2025-06-18: ``initialize`` →
``notifications/initialized`` → ``tools/list`` / ``tools/call``. The
``Mcp-Session-Id`` returned by ``initialize`` and the negotiated
``MCP-Protocol-Version`` are sent on every later request. Responses may be
``application/json`` or ``text/event-stream``.
"""

import json
from typing import Any, Optional

import httpx

from app.core.limits import TOOL_SERVER_MAX_TOOLS
from app.gateway.services.egress import EgressSession, read_capped

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
MAX_LIST_PAGES = 100

CLIENT_INFO = {"name": "ai4i-tool-gateway", "version": "1.0.0"}


class McpError(Exception):
    """Protocol or JSON-RPC failure. The message is safe to return to the model."""


class McpSession:
    def __init__(
        self,
        egress: EgressSession,
        endpoint_url: str,
        credential_headers: dict[str, str],
        max_response_bytes: int,
        protocol_version: Optional[str] = None,
    ):
        self._egress = egress
        self._url = endpoint_url
        self._credential_headers = credential_headers
        self._max_response_bytes = max_response_bytes
        self._requested_version = (
            protocol_version if protocol_version in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        )
        self.protocol_version: Optional[str] = None
        self._session_id: Optional[str] = None
        self._next_id = 0

    # ── Public API ──

    async def initialize(self) -> str:
        result, headers = await self._request(
            "initialize",
            {
                "protocolVersion": self._requested_version,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        version = result.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise McpError(f"Unsupported MCP protocol version: {version!r}")
        self.protocol_version = version
        self._session_id = headers.get("mcp-session-id") or None
        await self._notify("notifications/initialized")
        return version

    async def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        seen: set[str] = set()
        for _ in range(MAX_LIST_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result, _ = await self._request("tools/list", params)
            tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict))
            cursor = result.get("nextCursor")
            # Past the cap the server is refused anyway (TOO_MANY_SERVER_TOOLS): stop reading pages.
            if not cursor or len(tools) > TOOL_SERVER_MAX_TOOLS:
                return tools
            if cursor in seen:
                raise McpError("tools/list returned a repeated cursor")
            seen.add(cursor)
        raise McpError(f"tools/list exceeded {MAX_LIST_PAGES} pages")

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """Returns (text, is_error)."""
        result, _ = await self._request("tools/call", {"name": name, "arguments": arguments})
        return _result_text(result), bool(result.get("isError"))

    # ── Transport ──

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._credential_headers,
        }
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _notify(self, method: str) -> None:
        body = json.dumps({"jsonrpc": "2.0", "method": method}).encode()
        async with self._egress.stream(
            "POST", self._url, headers=self._headers(), content=body,
            credential_headers=self._credential_headers,
        ) as response:
            await read_capped(response, self._max_response_bytes)
            if not response.is_success:
                raise McpError(f"{method} rejected with HTTP {response.status_code}")

    async def _request(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], httpx.Headers]:
        self._next_id += 1
        request_id = self._next_id
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}).encode()
        async with self._egress.stream(
            "POST", self._url, headers=self._headers(), content=body,
            credential_headers=self._credential_headers,
        ) as response:
            if not response.is_success:
                raise McpError(f"{method} failed with HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type == "text/event-stream":
                message = await self._read_sse(response, request_id)
            elif content_type == "application/json":
                raw, exceeded = await read_capped(response, self._max_response_bytes)
                if exceeded:
                    raise McpError("MCP response exceeds the size limit")
                message = _find_response(_loads(raw), request_id)
            else:
                raise McpError(f"Unexpected MCP response content type: {content_type or 'none'}")
            headers = response.headers
        if message is None:
            raise McpError(f"No JSON-RPC response to {method}")
        if "error" in message:
            error = message.get("error") or {}
            raise McpError(f"{method} error {error.get('code')}: {error.get('message', '')}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpError(f"{method} returned no result object")
        return result, headers

    async def _read_sse(self, response: httpx.Response, request_id: int) -> Optional[dict[str, Any]]:
        """Read events until the response to ``request_id`` arrives.

        Bytes are counted as they arrive, so a stream that never sends a newline can't buffer past the cap.
        """
        total = 0
        pending = bytearray()
        data_lines: list[str] = []
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_response_bytes:
                raise McpError("MCP response exceeds the size limit")
            pending += chunk
            if b"\n" not in chunk:
                continue
            *lines, pending = pending.split(b"\n")
            for raw in lines:
                line = raw.decode("utf-8", errors="replace").rstrip("\r")
                if line:
                    value = _sse_data(line)
                    if value is not None:
                        data_lines.append(value)
                    continue
                found = _find_in_event(data_lines, request_id)
                data_lines = []
                if found is not None:
                    return found
        if pending:
            value = _sse_data(pending.decode("utf-8", errors="replace").rstrip("\r"))
            if value is not None:
                data_lines.append(value)
        return _find_in_event(data_lines, request_id)


def _sse_data(line: str) -> Optional[str]:
    """The value of an SSE ``data`` line; None for comments and other fields."""
    field, _, value = line.partition(":")
    return value.removeprefix(" ") if field == "data" else None


def _find_in_event(data_lines: list[str], request_id: int) -> Optional[dict[str, Any]]:
    if not data_lines:
        return None
    return _find_response(_loads("\n".join(data_lines).encode()), request_id)


def _loads(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deeply to parse
        raise McpError("MCP response is not valid JSON") from exc


def _find_response(payload: Any, request_id: int) -> Optional[dict[str, Any]]:
    """Pick the JSON-RPC response for ``request_id``; skip server notifications/requests."""
    items = payload if isinstance(payload, list) else [payload]
    for item in items:
        if isinstance(item, dict) and item.get("id") == request_id and ("result" in item or "error" in item):
            return item
    return None


def _result_text(result: dict[str, Any]) -> str:
    texts = [
        item["text"]
        for item in result.get("content") or []
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    if texts:
        return "\n".join(texts)
    structured = result.get("structuredContent")
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    return ""
