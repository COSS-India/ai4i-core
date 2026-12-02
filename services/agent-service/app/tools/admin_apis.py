"""Read-only tools over the platform-core and auth-service admin APIs.

Each docstring is what the LLM reads when choosing a tool: say what the tool
answers, not how it works. TODO(design): decide the final tool set and trim
the responses to the fields the model needs (smaller context, fewer tokens).
"""
from typing import Literal, Optional

from langchain_core.tools import tool

from app.core.config import settings
from app.tools.http import get_json
from app.tools.registry import registry

PC = settings.platform_core_url
AUTH = settings.auth_service_url

Period = Literal["today", "yesterday", "last_7_days", "custom"]


# ── platform-core: budget, quota, usage ──

@registry.add
@tool
async def get_usage_summary(billing_period: Optional[str] = None, tier_id: Optional[str] = None) -> dict:
    """Platform-wide budget and quota summary across all tenants.
    billing_period is YYYY-MM and only narrows the quota block; budget is all-time.
    Use for questions like "how much budget is left overall" or "quota usage this month"."""
    return await get_json(PC, "/api/v1/pay-per-use/usage-summary",
                          {"billing_period": billing_period, "tier_id": tier_id})


@registry.add
@tool
async def get_tenant_usage(tenant_id: str, period: Period = "today",
                           from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    """Budget, quota and per-service usage for ONE tenant.
    Needs the tenant_id (use list_tenants first if you only have a name).
    from_date/to_date are YYYY-MM-DD and only apply when period is "custom"."""
    return await get_json(PC, "/api/v1/pay-per-use/usage-tenant",
                          {"tenant_id": tenant_id, "period": period, "from": from_date, "to": to_date})


@registry.add
@tool
async def list_tiers(status: Optional[Literal["INACTIVE", "ACTIVE", "DEACTIVATED"]] = None) -> dict:
    """Pay-per-use tiers with their prices and quota limits."""
    return await get_json(PC, "/api/v1/pay-per-use/tiers", {"status": status})


@registry.add
@tool
async def get_model_consumption(period: Period = "today", from_date: Optional[str] = None,
                                to_date: Optional[str] = None, limit: int = 10) -> dict:
    """Which models are used most: request counts per model and share of traffic."""
    return await get_json(PC, "/api/v1/metering/model-consumption",
                          {"period": period, "from": from_date, "to": to_date, "limit": limit})


@registry.add
@tool
async def get_tenant_consumption(window: Literal["1h", "24h", "7d", "30d"] = "24h", limit: int = 10) -> dict:
    """Ranking of tenants by API consumption in a recent time window."""
    return await get_json(PC, "/api/v1/metering/tenant-consumption", {"window": window, "limit": limit})


# ── auth-service: tenants and audit logs ──

@registry.add
@tool
async def list_tenants(offset: int = 0, limit: int = 50) -> dict:
    """List tenants with their ids, names, status and plan. Use to resolve a tenant name to its id."""
    return await get_json(AUTH, "/api/v1/auth/tenants", {"offset": offset, "limit": limit})


@registry.add
@tool
async def get_tenant(tenant_id: str) -> dict:
    """Full details of one tenant: status, plan, tier, budget, created date."""
    return await get_json(AUTH, f"/api/v1/auth/tenants/{tenant_id}")


@registry.add
@tool
async def list_tenant_audit_logs(tenant_id: Optional[str] = None, from_time: Optional[str] = None,
                                 to_time: Optional[str] = None, limit: int = 50) -> dict:
    """Audit trail of tenant status changes (activate / suspend / deactivate), newest first,
    with who made the change and the REASON they gave. from_time/to_time are ISO-8601."""
    return await get_json(AUTH, "/api/v1/audit-logs", {
        "entity_name": "TENANT", "entity_id": tenant_id,
        "from": from_time, "to": to_time, "limit": limit,
    })
