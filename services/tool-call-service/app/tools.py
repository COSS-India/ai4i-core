"""Tools, with no agent framework involved.

A tool is just two things:
  1. a plain Python function that does the work
  2. a JSON schema, in the exact shape OpenAI's function-calling API expects,
     that tells the LLM the tool's name, when to use it and what arguments
     it takes: https://developers.openai.com/api/docs/guides/function-calling

Add a new tool by writing the function, adding its schema to TOOL_SCHEMAS,
and mapping its name to the function in TOOLS. Nothing else needs to change.
"""
from typing import Any, Awaitable, Callable

import httpx

from app.config import settings
from app.context import forwarded_headers


async def get_tenant_details(tenant_id: str) -> dict:
    """Fetch one tenant's details (status, tier, budget, contact info) from auth-service."""
    headers = forwarded_headers.get()
    async with httpx.AsyncClient(base_url=settings.auth_service_url, timeout=settings.http_timeout_seconds) as client:
        resp = await client.get(f"/api/v1/auth/tenants/{tenant_id}", headers=headers)
        resp.raise_for_status()
        return resp.json()


async def get_application_details(tenant_id: str, application_id: str) -> dict:
    """Fetch one application's details (status, budget, domain) from auth-service. Applications are nested under their tenant."""
    headers = forwarded_headers.get()
    async with httpx.AsyncClient(base_url=settings.auth_service_url, timeout=settings.http_timeout_seconds) as client:
        resp = await client.get(f"/api/v1/auth/tenants/{tenant_id}/applications/{application_id}", headers=headers)
        resp.raise_for_status()
        return resp.json()


# Tool name -> the function that runs it. The agent loop dispatches on this.
TOOLS: dict[str, Callable[..., Awaitable[Any]]] = {
    "get_tenant_details": get_tenant_details,
    "get_application_details": get_application_details,
}

# Tool name -> JSON schema the LLM sees. This is the "tools" array you pass
# straight into the OpenAI (or any OpenAI-compatible) chat completions call.
TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_tenant_details",
            "description": (
                "Get the full details of one tenant: status, plan/tier, "
                "budget, contact info and creation date. Call this when "
                "asked about a specific tenant and you already have its "
                "tenant_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {
                        "type": "string",
                        "description": "The tenant's unique id, e.g. \"42\".",
                    },
                },
                "required": ["tenant_id"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_application_details",
            "description": (
                "Get the full details of one application: status, domain, "
                "allocated budget/percentage. Applications belong to a "
                "tenant, so call this when asked about a specific "
                "application and you already have both its tenant_id and "
                "application_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tenant_id": {
                        "type": "string",
                        "description": "The owning tenant's unique id, e.g. \"1\".",
                    },
                    "application_id": {
                        "type": "string",
                        "description": "The application's unique id, e.g. \"3\".",
                    },
                },
                "required": ["tenant_id", "application_id"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
]
