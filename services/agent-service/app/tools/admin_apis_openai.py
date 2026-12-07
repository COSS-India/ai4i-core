import json
from typing import Any, Awaitable, Callable

from app.core.config import settings
from app.tools.http import get_json

PC = settings.platform_core_url
AUTH = settings.auth_service_url

PERIOD = {"type": "string", "enum": ["today", "yesterday", "last_7_days", "custom"],
          "description": 'Time range. Use "custom" together with from_date/to_date.'}
DATE = {"type": ["string", "null"], "description": "YYYY-MM-DD; only used when period is \"custom\"."}


def _fn(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    """Build one strict Responses-API function tool definition."""
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
        "strict": True,
    }


# ── tool definitions (what the model sees) ──

TOOLS: list[dict[str, Any]] = [
    # platform-core: budget, quota, usage
    _fn("get_usage_summary",
        "Platform-wide budget and quota summary across all tenants. billing_period only narrows "
        "the quota block; budget is all-time. Use for questions like \"how much budget is left "
        "overall\" or \"quota usage this month\".",
        {
            "billing_period": {"type": ["string", "null"], "description": "Billing month as YYYY-MM."},
            "tier_id": {"type": ["string", "null"], "description": "Limit the summary to one tier."},
        }),
    _fn("get_tenant_usage",
        "Budget, quota and per-service usage for ONE tenant. Needs the tenant_id (use "
        "list_tenants first if you only have a name).",
        {
            "tenant_id": {"type": "string", "description": "Tenant id."},
            "period": PERIOD,
            "from_date": DATE,
            "to_date": DATE,
        }),
    _fn("list_tiers",
        "Pay-per-use tiers with their prices and quota limits.",
        {
            "status": {"type": ["string", "null"], "enum": ["INACTIVE", "ACTIVE", "DEACTIVATED", None],
                       "description": "Filter by tier status; null for all."},
        }),
    _fn("get_model_consumption",
        "Which models are used most: request counts per model and share of traffic.",
        {
            "period": PERIOD,
            "from_date": DATE,
            "to_date": DATE,
            "limit": {"type": "integer", "description": "Max models to return (default 10)."},
        }),
    _fn("get_tenant_consumption",
        "Ranking of tenants by API consumption in a recent time window.",
        {
            "window": {"type": "string", "enum": ["1h", "24h", "7d", "30d"],
                       "description": "Look-back window (default 24h)."},
            "limit": {"type": "integer", "description": "Max tenants to return (default 10)."},
        }),

    # auth-service: tenants and audit logs
    _fn("list_tenants",
        "List tenants with their ids, names, status and plan. Use to resolve a tenant name to its id.",
        {
            "offset": {"type": "integer", "description": "Pagination offset (default 0)."},
            "limit": {"type": "integer", "description": "Page size (default 50)."},
        }),
    _fn("get_tenant",
        "Full details of one tenant: status, plan, tier, budget, created date.",
        {
            "tenant_id": {"type": "string", "description": "Tenant id."},
        }),
    _fn("list_tenant_audit_logs",
        "Audit trail of tenant status changes (activate / suspend / deactivate), newest first, "
        "with who made the change and the REASON they gave.",
        {
            "tenant_id": {"type": ["string", "null"], "description": "One tenant's id; null for all tenants."},
            "from_time": {"type": ["string", "null"], "description": "ISO-8601 start time."},
            "to_time": {"type": ["string", "null"], "description": "ISO-8601 end time."},
            "limit": {"type": "integer", "description": "Max entries to return (default 50)."},
        }),
]


# ── implementations (what runs when the model calls a tool) ──

async def get_usage_summary(billing_period=None, tier_id=None):
    return await get_json(PC, "/api/v1/pay-per-use/usage-summary",
                          {"billing_period": billing_period, "tier_id": tier_id})


async def get_tenant_usage(tenant_id, period="today", from_date=None, to_date=None):
    return await get_json(PC, "/api/v1/pay-per-use/usage-tenant",
                          {"tenant_id": tenant_id, "period": period, "from": from_date, "to": to_date})


async def list_tiers(status=None):
    return await get_json(PC, "/api/v1/pay-per-use/tiers", {"status": status})


async def get_model_consumption(period="today", from_date=None, to_date=None, limit=10):
    return await get_json(PC, "/api/v1/metering/model-consumption",
                          {"period": period, "from": from_date, "to": to_date, "limit": limit})


async def get_tenant_consumption(window="24h", limit=10):
    return await get_json(PC, "/api/v1/metering/tenant-consumption", {"window": window, "limit": limit})


async def list_tenants(offset=0, limit=50):
    return await get_json(AUTH, "/api/v1/auth/tenants", {"offset": offset, "limit": limit})


async def get_tenant(tenant_id):
    return await get_json(AUTH, f"/api/v1/auth/tenants/{tenant_id}")


async def list_tenant_audit_logs(tenant_id=None, from_time=None, to_time=None, limit=50):
    return await get_json(AUTH, "/api/v1/audit-logs", {
        "entity_name": "TENANT", "entity_id": tenant_id,
        "from": from_time, "to": to_time, "limit": limit,
    })


HANDLERS: dict[str, Callable[..., Awaitable[Any]]] = {
    "get_usage_summary": get_usage_summary,
    "get_tenant_usage": get_tenant_usage,
    "list_tiers": list_tiers,
    "get_model_consumption": get_model_consumption,
    "get_tenant_consumption": get_tenant_consumption,
    "list_tenants": list_tenants,
    "get_tenant": get_tenant,
    "list_tenant_audit_logs": list_tenant_audit_logs,
}


async def call_tool(name: str, arguments: str | dict[str, Any]) -> Any:
    """Run a function_call from the model. `arguments` is the JSON string the API returns."""
    if name not in HANDLERS:
        raise ValueError(f"unknown tool {name!r}")
    args = json.loads(arguments) if isinstance(arguments, str) else arguments
    # Strict mode sends every key; a null means "use the default".
    args = {k: v for k, v in (args or {}).items() if v is not None}
    return await HANDLERS[name](**args)
