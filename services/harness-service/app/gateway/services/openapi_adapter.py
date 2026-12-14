"""Calls an OpenAPI operation from its ``http_binding``.

``http_binding`` = ``{method, base_url, path, params: {name: "path"|"query"|"header"}, body}``.
The JSON request body is the ``body`` argument.
"""

import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.gateway.services.egress import EgressSession, read_capped

# Never settable from a model argument: connection/framing headers and anything
# a credential might use.
_RESERVED_HEADERS = {
    "host", "content-length", "content-type", "transfer-encoding", "connection",
    "authorization", "proxy-authorization", "cookie", "te", "upgrade",
}


class OpenApiBindingError(Exception):
    pass


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def build_request(
    http_binding: dict[str, Any], arguments: dict[str, Any]
) -> tuple[str, str, dict[str, str], list[tuple[str, str]], bytes | None]:
    """Returns (method, url, headers, query, body)."""
    method = str(http_binding.get("method") or "GET").upper()
    base_url = str(http_binding.get("base_url") or "").rstrip("/")
    path = str(http_binding.get("path") or "/")
    if not base_url:
        raise OpenApiBindingError("http_binding has no base_url")

    headers: dict[str, str] = {}
    query: list[tuple[str, str]] = []
    for name, location in (http_binding.get("params") or {}).items():
        placeholder = "{" + name + "}"
        if location == "path":
            if name not in arguments or arguments[name] is None:
                raise OpenApiBindingError(f"Missing path parameter '{name}'")
            raw = _scalar(arguments[name])
            # quote() leaves '.' alone, URL normalisation turns '..' into a step up
            # the path, and an upstream that decodes %2F before routing would see a
            # '../' hidden behind encoded slashes: any dot segment is refused.
            if raw == "" or any(part in (".", "..") for part in re.split(r"[/\\]", raw)):
                raise OpenApiBindingError(f"Path parameter '{name}' must not be empty or contain '.' or '..' segments")
            segment = quote(raw, safe="")
            path = path.replace(placeholder, segment)
            continue
        if name not in arguments or arguments[name] is None:
            continue
        value = arguments[name]
        if location == "query":
            if isinstance(value, list):
                query.extend((name, _scalar(v)) for v in value)
            else:
                query.append((name, _scalar(value)))
        elif location == "header" and name.lower() not in _RESERVED_HEADERS:
            headers[name] = _scalar(value)

    body = None
    if http_binding.get("body") and arguments.get("body") is not None:
        body = json.dumps(arguments["body"], ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    url = base_url + (path if path.startswith("/") else "/" + path)
    # Defence in depth: the request must target exactly the path built here.
    if httpx.URL(url).raw_path.decode().split("?", 1)[0] != httpx.URL(base_url).raw_path.decode().rstrip("/") + (
        path if path.startswith("/") else "/" + path
    ):
        raise OpenApiBindingError("The resolved URL leaves the bound operation path")
    return method, url, headers, query, body


async def call_operation(
    egress: EgressSession,
    http_binding: dict[str, Any],
    arguments: dict[str, Any],
    credential_headers: dict[str, str],
    max_response_bytes: int,
) -> tuple[int, str, bool]:
    """Returns (status_code, text, read_was_capped)."""
    method, url, headers, query, body = build_request(http_binding, arguments)
    if query:
        url = str(httpx.URL(url, params=query))
    headers = {"Accept": "application/json, */*;q=0.5", **headers, **credential_headers}
    async with egress.stream(
        method, url, headers=headers, content=body, credential_headers=credential_headers
    ) as response:
        raw, capped = await read_capped(response, max_response_bytes)
        encoding = response.charset_encoding or "utf-8"
        return response.status_code, raw.decode(encoding, errors="replace"), capped
