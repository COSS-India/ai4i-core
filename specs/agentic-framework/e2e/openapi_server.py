"""Test OpenAPI (HTTP) tool upstream on :8100.

Operations (DOC below is what a tenant registers as `openapi_doc`):
  GET  /tenants/{tenant_id}/usage?month=YYYY-MM   getTenantUsage  (read)
  GET  /plans?active=&limit=                       listPlans       (read)
  POST /tenants/{tenant_id}/notes  {"text": ...}   addTenantNote   (write)
Every operation requires X-Api-Key: e2e-openapi-secret (the registered credential).

Test-only extras: GET /_doc returns DOC; GET /_seen returns every operation call as
{method, path, query, headers, body}.
"""
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

SECRET = "e2e-openapi-secret"
PLANS = [{"plan": "BASIC", "active": True}, {"plan": "PLUS", "active": True}, {"plan": "LEGACY", "active": False}]
DOC = {
    "openapi": "3.0.3",
    "info": {"title": "e2e tenant ops", "version": "1.0.0"},
    "paths": {
        "/tenants/{tenant_id}/usage": {
            "parameters": [{"name": "tenant_id", "in": "path", "required": True, "schema": {"type": "string"},
                            "description": "Tenant id."}],
            "get": {
                "operationId": "getTenantUsage",
                "summary": "Monthly request count of a tenant.",
                "parameters": [{"name": "month", "in": "query", "required": True,
                                "schema": {"type": "string", "pattern": "^\\d{4}-\\d{2}$"}}],
                "responses": {"200": {"description": "ok", "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Usage"}}}}},
            },
        },
        "/plans": {
            "get": {
                "operationId": "listPlans",
                "summary": "List subscription plans.",
                "parameters": [
                    {"name": "active", "in": "query", "schema": {"type": "boolean"}},
                    {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1}},
                ],
                "responses": {"200": {"description": "ok"}},
            },
        },
        "/tenants/{tenant_id}/notes": {
            "post": {
                "operationId": "addTenantNote",
                "summary": "Attach a note to a tenant.",
                "parameters": [{"name": "tenant_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}},
                "responses": {"201": {"description": "created"}},
            },
        },
        "/internal/no-operation-id": {"get": {"summary": "Skipped: no operationId.", "responses": {"200": {"description": "ok"}}}},
    },
    "components": {"schemas": {"Usage": {"type": "object", "properties": {
        "tenant_id": {"type": "string"}, "month": {"type": "string"}, "requests": {"type": "integer"}}}}},
}
SEEN: list[dict] = []
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


async def _record(request: Request):
    raw = await request.body()
    SEEN.append({
        "method": request.method,
        "path": request.url.path,
        "query": dict(request.query_params),
        "headers": {k.lower(): v for k, v in request.headers.items()},
        "body": json.loads(raw) if raw else None,
    })
    return request.headers.get("x-api-key") == SECRET


@app.get("/tenants/{tenant_id}/usage")
async def usage(tenant_id: str, request: Request, month: str):
    if not await _record(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"tenant_id": tenant_id, "month": month, "requests": 7731}


@app.get("/plans")
async def plans(request: Request, active: bool | None = None, limit: int = 10):
    if not await _record(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    items = [p for p in PLANS if active is None or p["active"] == active]
    return items[:limit]


@app.post("/tenants/{tenant_id}/notes", status_code=201)
async def add_note(tenant_id: str, request: Request):
    if not await _record(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"tenant_id": tenant_id, "note_id": len(SEEN), "saved": True}


@app.get("/_doc")
def doc():
    return DOC


@app.get("/_seen")
def seen():
    return SEEN
