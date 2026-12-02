import httpx
import pytest
from starlette.requests import Request

from app.core.context import caller_headers, forwarded_headers
from app.tools import http as tool_http


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw})


def test_only_auth_headers_are_picked():
    got = caller_headers(_request({
        "Authorization": "Bearer t", "X-User-ID": "u1", "X-Permission-IDs": "1,2",
        "Cookie": "secret", "Content-Type": "application/json",
    }))
    assert got == {"Authorization": "Bearer t", "X-User-ID": "u1", "X-Permission-IDs": "1,2"}


@pytest.mark.asyncio
async def test_tools_forward_caller_headers(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "downstream_via_gateway", False)  # direct-to-service mode
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(req.headers)
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(tool_http.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    token = forwarded_headers.set({"X-User-ID": "u1", "X-Tenant-ID": "t1"})
    try:
        assert await tool_http.get_json("http://pc", "/x") == {"ok": True}
    finally:
        forwarded_headers.reset(token)
    assert seen["x-user-id"] == "u1" and seen["x-tenant-id"] == "t1"


@pytest.mark.asyncio
async def test_via_gateway_sends_only_authorization(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "downstream_via_gateway", True)
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(req.headers)
        return httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(tool_http.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    token = forwarded_headers.set({"Authorization": "Bearer t", "X-User-ID": "u1"})
    try:
        await tool_http.get_json("https://gw", "/x")
    finally:
        forwarded_headers.reset(token)
    assert seen["authorization"] == "Bearer t" and "x-user-id" not in seen
