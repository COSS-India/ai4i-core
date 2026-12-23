"""Tool routes: request bounds checked before any database work."""

from __future__ import annotations

import importlib
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai4i_core.bootstrap.database import get_db

_tool_routes = importlib.import_module("app.registry.routes.tools")


def _client(session) -> TestClient:
    app = FastAPI()
    app.include_router(_tool_routes.router)
    app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


@pytest.mark.parametrize(
    "method, suffix, body",
    [
        ("get", "/tests", None),
        ("post", "/tests", {"arguments": {}}),
        ("patch", "", {"limits": {"timeout_ms": 1000}}),
        ("post", "/review", {"decision": "approve"}),
        ("post", "/status", {"status": "deprecated"}),
    ],
)
def test_a_version_beyond_int4_is_422(method, suffix, body):
    session = MagicMock()
    path = f"/tools/{uuid.uuid4()}/versions/2147483648{suffix}"
    r = getattr(_client(session), method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code == 422
    assert ["path", "version"] in [e["loc"] for e in r.json()["detail"]]
    assert not session.method_calls


def test_a_tool_server_body_past_the_request_cap_is_413_before_it_is_parsed():
    from app.core.body_limit import BodySizeLimitMiddleware

    session = MagicMock()
    client = _client(session)
    client.app.add_middleware(BodySizeLimitMiddleware, max_bytes=1024)
    body = {"name": "in.acme.crm", "source_type": "openapi", "endpoint_url": "https://x.example",
            "openapi_doc": {"openapi": "3.1.0", "paths": {}, "x-pad": "x" * 4096}}
    r = client.post("/tool-servers", json=body)
    assert r.status_code == 413
    assert not session.method_calls
