import httpx
import pytest

from app import tools as tools_module
from app.context import forwarded_headers
from app.tools import TOOL_SCHEMAS, TOOLS, get_application_details, get_tenant_details


def _schema(name: str) -> dict:
    return next(s for s in TOOL_SCHEMAS if s["function"]["name"] == name)


def test_get_tenant_details_schema_matches_openai_function_calling_format():
    schema = _schema("get_tenant_details")
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["parameters"]["type"] == "object"
    assert fn["parameters"]["required"] == ["tenant_id"]
    assert fn["parameters"]["additionalProperties"] is False
    assert "tenant_id" in fn["parameters"]["properties"]


def test_get_application_details_schema_matches_openai_function_calling_format():
    schema = _schema("get_application_details")
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["parameters"]["type"] == "object"
    assert fn["parameters"]["required"] == ["tenant_id", "application_id"]
    assert fn["parameters"]["additionalProperties"] is False
    assert "tenant_id" in fn["parameters"]["properties"]
    assert "application_id" in fn["parameters"]["properties"]


def test_tool_registry_name_matches_schema_name():
    schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert schema_names == set(TOOLS.keys())


@pytest.mark.asyncio
async def test_get_tenant_details_calls_auth_service_and_forwards_headers(monkeypatch):
    seen_path = {}
    seen_headers = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_path["path"] = req.url.path
        seen_headers.update(req.headers)
        return httpx.Response(200, json={"tenant_id": 42, "organisation": "Acme"})

    real = httpx.AsyncClient
    monkeypatch.setattr(tools_module.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    token = forwarded_headers.set({"Authorization": "Bearer t", "X-Tenant-ID": "1"})
    try:
        result = await get_tenant_details(tenant_id="42")
    finally:
        forwarded_headers.reset(token)

    assert result == {"tenant_id": 42, "organisation": "Acme"}
    assert seen_path["path"] == "/api/v1/auth/tenants/42"
    assert seen_headers["authorization"] == "Bearer t"


@pytest.mark.asyncio
async def test_get_application_details_calls_auth_service_and_forwards_headers(monkeypatch):
    seen_path = {}
    seen_headers = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_path["path"] = req.url.path
        seen_headers.update(req.headers)
        return httpx.Response(200, json={"id": 3, "tenant_id": 1, "name": "Customer Portal", "status": "ACTIVE"})

    real = httpx.AsyncClient
    monkeypatch.setattr(tools_module.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    token = forwarded_headers.set({"Authorization": "Bearer t", "X-Tenant-ID": "1"})
    try:
        result = await get_application_details(tenant_id="1", application_id="3")
    finally:
        forwarded_headers.reset(token)

    assert result == {"id": 3, "tenant_id": 1, "name": "Customer Portal", "status": "ACTIVE"}
    assert seen_path["path"] == "/api/v1/auth/tenants/1/applications/3"
    assert seen_headers["authorization"] == "Bearer t"
