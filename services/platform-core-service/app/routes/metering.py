"""Metering dashboard tab endpoints — 3 GET routes, one per tab."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Literal, Optional, Union

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_auth_db_optional, get_db
from app.core.exceptions import InsufficientPermissionsError
from app.core.redis import get_redis
from app.dependencies.services import get_metering_service
from app.repositories.pay_per_use.usage_repository import UsageRepository
from app.schemas.metering import (
    Cell,
    Graph,
    HighestFailureModel,
    HighestFailureService,
    ModelConsumptionResponse,
    ModelConsumptionSummary,
    MostUsedModel,
    MostUsedService,
    ServiceModelRow,
    OverviewResponse,
    PeriodScope,
    PlatformAdoption,
    Scope,
    ServiceConsumptionResponse,
    ServiceRow,
    ServiceSummary,
    TenantConsumptionResponse,
    TenantRow,
    TopModelRow,
    UsageConcentration,
)
from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository
from app.services.metering_service import MeteringService
from app.services.metering_service_usage_events import UsageEventsMeteringService
from app.services.pay_per_use.application_activity_service import ApplicationActivityService
from app.utils.metering_promql_builder import (
    API_KEY_AUTH_TYPE,
    SERVICE_BREAKDOWN_CONFIG,
)
from app.utils.usage_period import (
    FROM_DESCRIPTION,
    PERIOD_DESCRIPTION,
    TO_DESCRIPTION,
    UsagePeriod,
    iso_ist,
    period_from_request,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/metering", tags=["Metering"])

_ROLE_ADMIN = 1
_ROLE_MODERATOR = 2
_ROLE_TENANT_ADMIN = 5

_CACHE_TTL = settings.metering_cache_ttl_seconds
_FIRST_USAGE_CACHE_TTL = settings.metering_first_usage_cache_ttl_seconds


# ── Auth helpers ─────────────────────────────────────────────────────────────


def _permission_ids(request: Request) -> set[int]:
    raw = request.headers.get("X-Permission-IDS", "")
    return {int(m) for m in re.findall(r"\d+", raw)}


def _require_metering_access(request: Request) -> None:
    ids = _permission_ids(request)
    if not ids & {_ROLE_ADMIN, _ROLE_MODERATOR, _ROLE_TENANT_ADMIN}:
        raise InsufficientPermissionsError()


def _is_platform_admin(request: Request) -> bool:
    return bool(_permission_ids(request) & {_ROLE_ADMIN, _ROLE_MODERATOR})


def _caller_tenant_id(request: Request) -> Optional[str]:
    return request.headers.get("X-Tenant-Id") or None


def _caller_tenant_name(request: Request) -> Optional[str]:
    """Organisation name for the caller's own tenant — X-Tenant-Name is the same
    value the observability middleware uses as the Prometheus ``tenant`` label,
    so it's what PromQL selectors must filter on (see build_base_selectors)."""
    return request.headers.get("X-Tenant-Name") or None


def _validate_scope_tenant(tenant_id: Optional[Union[str, int]]) -> Optional[str]:
    if tenant_id is None:
        return None
    if isinstance(tenant_id, int):
        # Query param path: already validated ge=1 by FastAPI — just coerce to str.
        return str(tenant_id)
    # Header path (X-Tenant-Id from gateway JWT): guard against malformed values.
    if not re.fullmatch(r"[0-9]+", tenant_id):
        raise HTTPException(status_code=422, detail="tenant_id must be a positive integer")
    return tenant_id


def _caller_role_label(request: Request) -> str:
    ids = _permission_ids(request)
    if ids & {_ROLE_ADMIN, _ROLE_MODERATOR}:
        return "admin"
    if _ROLE_TENANT_ADMIN in ids:
        return "tenant_admin"
    return "unknown"


# Task types the metering endpoints know how to filter/breakdown by — the same
# set service_breakdown() and build_task_type_selector() key off of. Anything
# outside this set can never match a real service, so letting it through used
# to silently produce an empty result set (200 OK, service_breakdown: []) instead
# of telling the caller their filter was wrong.
_VALID_TASK_TYPES = frozenset(SERVICE_BREAKDOWN_CONFIG)


def _parse_task_types(task_types: Optional[str]) -> Optional[list[str]]:
    """Parse the comma-separated ``task_types`` query param and validate each
    value against `_VALID_TASK_TYPES`.

    Raises 422 on any unsupported value (e.g. a typo like "a1c") instead of
    silently accepting it — matching the documented OpenAPI contract, same as
    WindowParam above.
    """
    if not task_types:
        return None
    values = [s.strip().lower() for s in task_types.split(",") if s.strip()]
    unknown = sorted(set(values) - _VALID_TASK_TYPES)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Unsupported task_types value(s): {', '.join(unknown)}. "
                f"Allowed: {', '.join(sorted(_VALID_TASK_TYPES))}."
            ),
        )
    return values


def _usage_period(
    request: Request, period: Optional[str], from_: Optional[str], to: Optional[str],
) -> UsagePeriod:
    """The period filter for /overview and /model-consumption (422
    INVALID_PERIOD on bad input, or when the removed `window` is sent).
    "Now" is read here so a test can freeze this module's clock."""
    return period_from_request(request, period, from_, to, now=datetime.now(timezone.utc))


def _iso_utc(dt: datetime) -> str:
    """UTC ISO-8601 — internal only (the first-usage cache, logs). Response
    timestamps are IST (iso_ist)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _first_usage_at(
    db: AsyncSession, tenant_id: Optional[str], tenant_name: Optional[str] = None,
) -> tuple[Optional[datetime], bool]:
    """(first billed usage from quota_usage, ok). Best-effort, like the
    auth-DB lookups: a failure logs, rolls the session back and yields
    (None, False) rather than failing the whole response. ok=False tells the
    caller not to cache that None, which would otherwise read as "no usage
    yet" for the whole TTL.

    A name-only scope (a tenant admin with X-Tenant-Name but no X-Tenant-Id)
    is skipped: quota_usage is keyed by tenant id, so tenant_id=None would
    take the MIN over every tenant and hand the platform's earliest usage to
    one tenant. _resolve_tenant_scope refuses to widen scope the same way.
    The Prometheus lookup filters by name and still covers this case."""
    if tenant_id is None and tenant_name is not None:
        return None, True
    try:
        first = await UsageRepository(db).get_first_usage_at(tenant_id)
    except Exception:
        logger.warning("first_usage_at lookup failed for tenant_id=%s", tenant_id, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            logger.warning("Core DB rollback after failed first_usage_at lookup also failed", exc_info=True)
        return None, False
    return first, True


async def _tenant_onboarded_at(
    svc: MeteringService, tenant_id: Optional[str],
) -> tuple[Optional[datetime], bool]:
    """(tenants.created_at for ``tenant_id``, ok) — the institution's
    onboarding date, the date picker's floor for an Institution admin. None
    without a tenant (platform-wide admin view) or an auth DB. Best-effort
    like the other auth-DB lookups: a failure logs, rolls the shared session
    back and yields (None, False), so the caller doesn't cache that None."""
    if not tenant_id or svc._auth_db is None:
        return None, True
    try:
        row = await svc._auth_db.execute(
            text("SELECT created_at FROM tenants WHERE id = :id"), {"id": int(tenant_id)},
        )
        return row.scalar(), True
    except Exception:
        logger.warning("onboarded_at lookup failed for tenant_id=%s", tenant_id, exc_info=True)
        await svc._safe_rollback_auth_db()
        return None, False


def _first_usage_cache_key(scope_tenant: Optional[str], scope_tenant_name: Optional[str]) -> str:
    """first_request_at depends only on the tenant scope, not on the window,
    task types, role or limit the overview key varies by. Both parts are in
    the key because first_request_at filters on the id when there is one and
    on the name otherwise; a name-only scope must not share the "all" entry.

    v2: v1 also cached a None result, which must not be served after deploy.
    v3: the Prometheus lookback no longer stops at PROMETHEUS_RETENTION_DAYS,
    so a v2 value found with the shorter lookback may be too late.
    v4: the lookback is now capped at the retention Prometheus reports, so a
    v3 value found by the fixed 400-day lookback may lie past it."""
    if not (scope_tenant or scope_tenant_name):
        return "metering:first-usage:v4:all"
    return f"metering:first-usage:v4:{scope_tenant or ''}:{scope_tenant_name or ''}"


def _parse_cached_first_request(cached: dict) -> Optional[datetime]:
    value = cached.get("first_request_at")
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _combine_first_usage(*candidates: Optional[datetime]) -> Optional[str]:
    """/overview's first_usage_at: the earliest of quota_usage's first billed
    usage (outlives metering retention, but misses untiered traffic) and the
    metering source's first API-key request (covers untiered traffic, but only
    within retention). None when neither has anything."""
    present = [c for c in candidates if c is not None]
    return iso_ist(min(present)) if present else None


# ── Cache helpers ─────────────────────────────────────────────────────────────


async def _metering_first_request(
    redis: aioredis.Redis, first_usage_key: str, cached: Optional[dict], queried,
) -> tuple[Optional[datetime], str]:
    """The metering half of /overview's first_usage_at, and where it came
    from (for the log): its own longer-lived cache, or ``queried`` — the
    first_request_at result, None, or the Exception it raised."""
    if cached is not None:
        return _parse_cached_first_request(cached), "cache_hit"
    if isinstance(queried, Exception):
        # Falls back to the quota value alone. Not degraded, and not cached
        # under its own key, so the next overview miss retries it. The
        # overview itself is still cached: blocking that too would make
        # every load pay for the slow query again while Prometheus struggles.
        logger.warning("first_request_at lookup failed: %s", queried)
        return None, "failed"
    if queried is None:
        return None, "none"
    # Only a real timestamp is cached. A None (no API-key requests yet)
    # would stick for the whole TTL, and for a tenant on untiered keys
    # quota_usage has nothing either, so first_usage_at would stay null
    # for up to an hour after its first request. Not caching it costs
    # one retry per overview miss until that first request shows up.
    await _cache_set(
        redis, first_usage_key, {"first_request_at": _iso_utc(queried)}, ttl=_FIRST_USAGE_CACHE_TTL,
    )
    return queried, "queried"


def _log_first_usage(
    scope_tenant: Optional[str],
    quota_first_usage: Optional[datetime],
    quota_ok: bool,
    metering_first_request: Optional[datetime],
    metering_source: str,
    first_usage_at: Optional[str],
) -> None:
    """Traces a null first_usage_at to the half that produced it without a
    debugger: INFO only when it is null (the case worth looking at), DEBUG
    otherwise, so routine overview misses don't add log volume. The tenant
    id is enough to trace; the organisation name stays out of the logs."""
    logger.log(
        logging.INFO if first_usage_at is None else logging.DEBUG,
        "first_usage_at tenant_id=%s quota=%s quota_ok=%s metering=%s metering_source=%s result=%s",
        scope_tenant,
        _iso_utc(quota_first_usage) if quota_first_usage else None, quota_ok,
        _iso_utc(metering_first_request) if metering_first_request else None, metering_source,
        first_usage_at,
    )


async def _cache_get(redis: aioredis.Redis, key: str) -> Optional[dict]:
    try:
        raw = await redis.get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def _cache_set(redis: aioredis.Redis, key: str, data: dict, ttl: int = _CACHE_TTL) -> None:
    try:
        await redis.set(key, json.dumps(data), ex=ttl)
    except Exception:
        pass


def _partition_results(results: list) -> tuple[list, bool]:
    """Unwrap ``asyncio.gather(..., return_exceptions=True)`` results into
    (values-with-None-for-failures, degraded) — every route below downgrades
    a partial Prometheus/DB failure to a "degraded" response instead of a 500.
    """
    degraded = False
    values: list = []
    for r in results:
        if isinstance(r, Exception):
            logger.warning("Metering query failed: %s", r)
            degraded = True
            values.append(None)
        else:
            values.append(r)
    return values, degraded


# ── Shared helpers ────────────────────────────────────────────────────────────


class _OrgLookupError(Exception):
    """Raised when the auth-DB lookup for a tenant's organisation fails —
    as opposed to a clean query finding no such tenant, which is a plain
    ``None`` return. Lets the caller tell "unknown tenant" (404) apart from
    "couldn't check right now" (503)."""


async def _resolve_org(svc: MeteringService, tenant_id: str) -> Optional[str]:
    if svc._auth_db is None or not tenant_id:
        return None
    try:
        row = await svc._auth_db.execute(
            text("SELECT organisation FROM tenants WHERE id = :id"),
            {"id": int(tenant_id)},
        )
        return row.scalar()
    except Exception as exc:
        logger.warning("Auth DB lookup failed for tenant_id=%s: %s", tenant_id, exc)
        raise _OrgLookupError(f"Auth DB lookup failed for tenant_id={tenant_id}") from exc


async def _resolve_tenant_scope(
    request: Request,
    svc: MeteringService,
    tenant_id: Optional[int],
    is_admin: bool,
) -> tuple[Optional[str], Optional[str]]:
    """Resolve (scope_tenant id, scope_tenant_name) and enforce the tenant
    scoping guard on the NAME — the value PromQL selectors actually filter on,
    not the id in scope_tenant. Checking the guard on the id while querying by
    name let a missing/unresolved name fall through to an unscoped,
    platform-wide query.

    Non-admins are scoped to their own tenant via the gateway-injected
    X-Tenant-Name header. An admin may narrow to another tenant_id; when that
    id's organisation can't be resolved (unknown tenant / DB error), raise
    rather than silently widening the query to platform-wide.
    """
    caller_tid = _caller_tenant_id(request)
    scope_tenant = _validate_scope_tenant(caller_tid if not is_admin else (tenant_id or None))

    if not is_admin:
        scope_tenant_name = _caller_tenant_name(request)
    elif scope_tenant:
        try:
            scope_tenant_name = await _resolve_org(svc, scope_tenant)
        except _OrgLookupError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not verify the requested tenant right now; please retry.",
            ) from exc
        if scope_tenant_name is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Could not resolve organisation for tenant_id={scope_tenant}.",
            )
    else:
        scope_tenant_name = None

    # Security backstop: a tenant admin (role 5) MUST carry a tenant context —
    # the gateway injects X-Tenant-Id and X-Tenant-Name from the JWT-resolved
    # tenant. Without either, the queries below would run unscoped, leaking
    # platform-wide aggregates: the usage_events source filters on the id,
    # Prometheus on the name. Refuse rather than widen scope (defense-in-depth;
    # the gateway should never let this through, but the backstop guarantees it).
    if not is_admin and (scope_tenant is None or scope_tenant_name is None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant admin requires a tenant context (X-Tenant-Id and X-Tenant-Name).",
        )

    return scope_tenant, scope_tenant_name


def _avg_requests_per_tenant_cell(
    ranking: Optional[dict], prev_avg: Optional[float]
) -> Optional[Cell]:
    """KPI card shown above the tenant ranking: avg requests per active
    tenant, with the vs-previous-window percentage change."""
    if not (ranking and ranking.get("total_tenant_count")):
        return None
    cur_avg = ranking.get("avg_per_active_tenant")
    pct = (
        round((cur_avg - prev_avg) / prev_avg * 100, 1)
        if (prev_avg and cur_avg is not None) else None
    )
    return Cell(
        key="avg_requests_per_tenant",
        label="Avg Requests Per Active Tenant",
        value=ranking["formatted_avg_per_active_tenant"],
        pct_change=pct,
    )


def _overview_kpis(rt: Optional[dict]) -> list[Cell]:
    """Successful/Failed show the COUNT as the value and the rate as
    sub-text (helper); both are colored on the frontend (green / red).
    Fallback requests (sent to a fallback service) come last, only from a
    source that records fallbacks (usage_events); they are part of Total
    Requests, not added. Fallback Successful / Fallback Failed split them,
    with their rate of the fallbacks as sub-text."""
    if not rt:
        return []
    success_rate = rt["success_rate"]["rate_pct"]
    # No traffic → 0% failure (not 100%); 100−0 would be wrong.
    failure_rate = round(100 - success_rate, 2) if rt["total_requests"]["count"] else 0.0
    kpis = [
        Cell(
            key="total_requests",
            label="Total Requests",
            value=rt["total_requests"]["formatted"],
            previous=rt["total_requests"]["previous_formatted"],
            pct_change=rt["total_requests"]["vs_previous_pct"],
        ),
        Cell(
            key="successful",
            label="Successful",
            value=rt["successful_requests"]["formatted"],
            previous=rt["successful_requests"]["previous_formatted"],
            pct_change=rt["successful_requests"]["vs_previous_pct"],
            helper=f"{success_rate:.2f}% success rate",
        ),
        Cell(
            key="failed",
            label="Failed",
            value=rt["failed_requests"]["formatted"],
            previous=rt["failed_requests"]["previous_formatted"],
            pct_change=rt["failed_requests"]["vs_previous_pct"],
            helper=f"{failure_rate:.2f}% failure rate",
        ),
        Cell(
            key="avg_rps",
            label="Avg RPS (req/s)",
            value=rt["avg_rps"]["value"],
            previous=rt["avg_rps"]["previous_value"],
            pct_change=rt["avg_rps"]["vs_previous_pct"],
        ),
    ]
    fallback = rt.get("fallback_requests")
    if fallback is not None:
        kpis.append(Cell(
            key="fallback_requests",
            label="Fallback Requests",
            value=fallback["formatted"],
            previous=fallback["previous_formatted"],
            pct_change=fallback["vs_previous_pct"],
        ))
        fb_total = fallback["count"]
        for key, label, rate_label in (
            ("successful", "Fallback Successful", "success rate"),
            ("failed", "Fallback Failed", "failure rate"),
        ):
            part = fallback.get(key)
            if part is None:
                continue
            rate = round(part["count"] / fb_total * 100, 2) if fb_total else 0.0
            kpis.append(Cell(
                key=f"fallback_{key}",
                label=label,
                value=part["formatted"],
                previous=part["previous_formatted"],
                pct_change=part["vs_previous_pct"],
                helper=f"{rate:.2f}% {rate_label}",
            ))
    return kpis


def _platform_adoption_block(
    is_admin: bool,
    tc: Optional[dict],
    at24: Optional[dict],
    at7: Optional[dict],
    at30: Optional[dict],
    model_usage_growth_pct: Optional[float] = None,
    total_models: Optional[int] = None,
    active_models_30d: Optional[int] = None,
) -> Optional[PlatformAdoption]:
    if not (is_admin and tc):
        return None
    return PlatformAdoption(
        total_tenants=tc["total_tenants"],
        new_tenants_15d=tc["new_tenants"],
        active_24h=at24["count"] if at24 else None,
        active_7d=at7["count"] if at7 else None,
        active_30d=at30["count"] if at30 else None,
        model_usage_growth_pct=model_usage_growth_pct,
        total_models=total_models,
        active_models_30d=active_models_30d,
    )


async def _platform_model_counts(
    svc: MeteringService, task_types: Optional[list[str]],
) -> tuple[Optional[int], Optional[int], bool]:
    """(total_models, active_models_30d, ok) for the Key metrics strip —
    the same figures /model-consumption's summary reports for a 30-day
    window, platform-wide, so the strip needs no model-consumption call.
    Sequential, not gathered: both read the shared per-request core-DB
    session (service/model repositories), which isn't safe for concurrent
    use. ok=False when the 30-day breakdown failed, so the response isn't
    cached with a missing figure."""
    total_models = await svc.registry_model_count(task_types=task_types)
    try:
        breakdown = await svc.model_breakdown(
            tenant=None, time_range="30d", tenant_id=None, task_types=task_types,
        )
    except Exception as exc:
        logger.warning("Key metrics active-models lookup failed: %s", exc)
        return total_models, None, False
    if breakdown is None:
        return total_models, None, True
    kpis = MeteringService.model_consumption_kpis(breakdown["services"], breakdown["model_totals"])
    return total_models, kpis["active_models"], True


def _usage_concentration_block(is_admin: bool, conc: Optional[dict]) -> Optional[UsageConcentration]:
    """``tenant`` is resolved via _resolve_tenant_names (DB lookup, falling
    back to the raw Prometheus label only on a miss) — see
    MeteringService.usage_concentration."""
    if not (is_admin and conc):
        return None
    return UsageConcentration(
        top_tenants=[
            TenantRow(
                rank=t["rank"],
                tenant=t["tenant"],
                organisation=t["tenant"],
                requests=t["requests"],
                formatted_requests=MeteringService._format_count(t["requests"]),
                percentage=t["percentage"],
            )
            for t in conc["top_tenants"]
        ],
        others=conc["others"],
        top_concentration_pct=conc["top_concentration_percentage"],
        grand_total=conc["grand_total"],
    )


def _tenant_ranking_rows(ranking_tenants: list[dict]) -> list[TenantRow]:
    return [
        TenantRow(
            rank=t["rank"],
            tenant=t["tenant"],
            organisation=t["tenant"],
            requests=t["requests"],
            formatted_requests=t["formatted_requests"],
            percentage=t["percentage"],
        )
        for t in ranking_tenants
    ]


def _service_consumption_summary(breakdown: Optional[dict]) -> Optional[ServiceSummary]:
    """Summary KPIs — computed over services with traffic (a 0-request
    service must not win "highest failure rate")."""
    if breakdown is None:
        return None
    active = [s for s in breakdown["services"] if s["requests"] > 0]
    most_used = max(active, key=lambda s: s["requests"]) if active else None
    worst = max(active, key=lambda s: 100 - s["success_pct"]) if active else None
    return ServiceSummary(
        most_used=(
            MostUsedService(service=most_used["service"], requests=most_used["requests"])
            if most_used else None
        ),
        highest_failure_rate=(
            HighestFailureService(
                service=worst["service"],
                failure_rate_pct=round(100 - worst["success_pct"], 2),
            )
            if worst else None
        ),
    )


def _model_consumption_summary(
    breakdown: Optional[dict], total_models: Optional[int], most_used: Optional[dict],
) -> Optional[ModelConsumptionSummary]:
    """Model Consumption KPI cards (AI4IDS-2790) — active_models/overall_success_rate_pct/
    worst all computed in one pass by MeteringService.model_consumption_kpis; `most_used`
    is model-level (pre-aggregated by MeteringService.model_consumption_ranking),
    `highest_failure_rate` stays service-level."""
    if breakdown is None:
        return None
    kpis = MeteringService.model_consumption_kpis(breakdown["services"], breakdown["model_totals"])
    worst = kpis["worst"]

    return ModelConsumptionSummary(
        total_models=total_models,
        active_models=kpis["active_models"],
        overall_success_rate_pct=kpis["overall_success_rate_pct"],
        most_used=(
            MostUsedModel(
                model_id=most_used["model_id"], name=most_used["model_name"], requests=most_used["requests"]
            )
            if most_used else None
        ),
        highest_failure_rate=(
            HighestFailureModel(
                service_id=worst["service_id"],
                name=worst["name"],
                failure_rate_pct=round(100 - worst["success_pct"], 2),
            )
            if worst else None
        ),
    )


# Allowed time windows, typed as a Literal so FastAPI validates the query param
# itself and returns the standard 422 for unsupported values (e.g. "15d") — matching
# the documented OpenAPI contract — instead of a hand-rolled 400. ("all" is internal
# only and intentionally not an accepted window for these dashboard endpoints.)
WindowParam = Literal["1h", "24h", "7d", "30d"]


# ── Tab 1: Overview ───────────────────────────────────────────────────────────


async def _scope_to_application(
    svc: MeteringService, application_id: int, scope_tenant: Optional[str], auth_db: Optional[AsyncSession],
) -> None:
    """Narrow the KPIs and request-volume chart to one application of the
    institution in scope (the Applications tab's drill-down). Only the
    usage_events source records requests by application."""
    if not isinstance(svc, UsageEventsMeteringService):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="application_id needs the usage_events metering source.",
        )
    if not scope_tenant:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="application_id needs tenant_id: the application's institution.",
        )
    if auth_db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="application_id needs the auth database to check the application's institution.",
        )
    owner = (await auth_db.execute(
        text("SELECT tenant_id FROM applications WHERE id = :id"), {"id": application_id},
    )).scalar_one_or_none()
    if owner is None or str(owner) != str(scope_tenant):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application {application_id} not found in tenant_id={scope_tenant}.",
        )
    svc.scope_to_application(application_id)


def _overview_cache_key(
    request: Request,
    usage_period: UsagePeriod,
    scope_tenant_name: Optional[str],
    task_type_filter: Optional[list[str]],
    ranking_limit: Optional[int],
    application_id: Optional[int],
    application_activity: bool,
) -> str:
    """/overview's cache key. ranking_limit: the usage-concentration limit
    when that ranking is shown, else None."""
    # v11: fallback_successful / fallback_failed; v10: fallback_requests; v9: usage_events source (v8: period.dataFrom/partial; v7: onboarded_at; v6: period filter).
    return (
        f"metering:overview:v11:{usage_period.cache_part}:{scope_tenant_name or 'all'}:"
        f"{_caller_role_label(request)}:{','.join(task_type_filter) if task_type_filter else 'all'}"
        + (f":{ranking_limit}" if ranking_limit is not None else "")
        + (f":app{application_id}" if application_id is not None else "")
        + (":activity" if application_activity else "")
    )


async def _application_activity_chart(
    svc: MeteringService,
    db: AsyncSession,
    auth_db: Optional[AsyncSession],
    scope_tenant: Optional[str],
    usage_period: UsagePeriod,
    task_type_filter: Optional[list[str]],
    application_id: Optional[int],
) -> Graph:
    """The Applications with Requests chart, narrowed by the same task types
    and application as the rest of the overview."""
    # get_overview rejects task_types with this chart on any other source.
    type_ids = await svc.type_ids_for(task_type_filter) if isinstance(svc, UsageEventsMeteringService) else None
    return await ApplicationActivityService(MeteringUsageRepository(db)).activity_chart(
        scope_tenant, usage_period, auth_db, type_ids=type_ids, application_id=application_id,
    )


@router.get("/overview", response_model=OverviewResponse)
async def get_overview(
    request: Request,
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    limit: int = Query(10, ge=1, le=50, description="Max tenants in usage concentration ranking"),
    tenant_id: Optional[int] = Query(None, ge=1, description="Narrow to a specific tenant (admin only)"),
    task_types: Optional[str] = Query(
        None, description="Comma-separated task types to scope KPIs, the request-volume "
        "chart, and usage concentration to (e.g. llm,nmt). Unsupported values are "
        "rejected with 422."
    ),
    application_id: Optional[int] = Query(
        None, ge=1, description="Narrow the KPIs and the request-volume chart to one application "
        "of the institution in scope (an admin passes tenant_id too). usage_events source only.",
    ),
    application_activity: bool = Query(
        False, description="Add application_activity: applications and API keys with at least "
        "one request per bar, bucketed as request_volume (the Applications tab's chart).",
    ),
    svc: MeteringService = Depends(get_metering_service),
    redis: aioredis.Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _require_metering_access(request)

    usage_period = _usage_period(request, period, from_, to)
    time_range = usage_period.absolute_range
    is_admin = _is_platform_admin(request)
    scope_tenant, scope_tenant_name = await _resolve_tenant_scope(request, svc, tenant_id, is_admin)
    task_type_filter = _parse_task_types(task_types)
    if application_id is not None:
        await _scope_to_application(svc, application_id, scope_tenant, auth_db)
    if application_activity and task_type_filter and not isinstance(svc, UsageEventsMeteringService):
        # The chart couldn't be narrowed by task type, unlike the rest.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="application_activity with task_types needs the usage_events metering source.",
        )
    # UI/playground calls are free — restrict the request-count KPI and the
    # request-volume chart to API-key-authenticated traffic only, same as
    # payperuse_consumer/handler.py already restricts billing.
    auth_type_filter = API_KEY_AUTH_TYPE

    ranking_active = is_admin and not scope_tenant
    cache_key = _overview_cache_key(
        request, usage_period, scope_tenant_name, task_type_filter,
        limit if ranking_active else None, application_id, application_activity,
    )
    cached = await _cache_get(redis, cache_key)
    if cached:
        return cached
    # How far back Prometheus holds data, for the custom-range clamp and the
    # first-usage lookback (cached per process; see metering_retention).
    await svc.refresh_retention()

    # tenant_count()/active_tenants() all touch self._auth_db (a single
    # AsyncSession — NOT safe for concurrent use), so they're fetched via
    # overview_tenant_data() rather than being thrown into the same gather()
    # as everything else below — see its docstring for the concurrency bug
    # that caused (sqlalchemy.exc.InvalidRequestError: "This session is
    # provisioning a new connection").
    tc, active_by_range = await svc.overview_tenant_data(["24h", "7d", "30d"])
    # Same auth-DB session as above, so sequential too (usage_concentration in
    # the gather below reads it as well).
    onboarded_at, onboarded_ok = await _tenant_onboarded_at(svc, scope_tenant)
    # Core-DB session is shared with the metering service's repositories, so
    # this stays out of the gather() below (AsyncSession isn't safe for
    # concurrent use — same reasoning as overview_tenant_data above).
    quota_first_usage, first_usage_ok = await _first_usage_at(db, scope_tenant, scope_tenant_name)
    first_usage_key = _first_usage_cache_key(scope_tenant, scope_tenant_name)
    first_request_cached = await _cache_get(redis, first_usage_key)

    results = await asyncio.gather(
        svc.request_total(
            inference_only=True, tenant=scope_tenant_name, service_id=None, time_range=time_range,
            task_types=task_type_filter, tenant_id=scope_tenant, auth_type=auth_type_filter,
        ),
        svc.request_volume_chart(
            time_range, scope_tenant_name, task_type_filter,
            tenant_id=scope_tenant, auth_type=auth_type_filter,
        ),
        # Usage Concentration is platform-wide; hide it when a tenant filter is applied.
        svc.usage_concentration(limit=limit, time_range=time_range, task_types=task_type_filter)
        if ranking_active else asyncio.sleep(0),
        # Key Metrics KPI #7 (model_usage_growth_pct) is admin-only, fixed
        # calendar-month comparison — independent of the period filter.
        svc.model_usage_growth_pct() if is_admin else asyncio.sleep(0),
        # Other half of first_usage_at, from its own longer-lived cache when
        # possible; kept out of _partition_results below.
        svc.first_request_at(scope_tenant_name, scope_tenant)
        if first_request_cached is None else asyncio.sleep(0),
        return_exceptions=True,
    )
    *results, metering_first_request = results
    metering_first_request, metering_source = await _metering_first_request(
        redis, first_usage_key, first_request_cached, metering_first_request,
    )
    first_usage_at = _combine_first_usage(quota_first_usage, metering_first_request)
    _log_first_usage(
        scope_tenant, quota_first_usage, first_usage_ok, metering_first_request, metering_source, first_usage_at,
    )
    # Merge both result sets through one _partition_results call so a failure
    # in either half still degrades the response instead of raising —
    # active_tenants() (unlike tenant_count()) doesn't catch a Prometheus
    # query failure internally, so its slot here can be a real Exception.
    combined, degraded = _partition_results([
        active_by_range["24h"], active_by_range["7d"], active_by_range["30d"], *results,
    ])
    at24, at7, at30, rt, chart, conc, model_usage_growth_pct = combined
    # Key metrics strip's model cards (admin-only, fixed 30 days); after the
    # gather because they share the core-DB session (see the helper).
    total_models = active_models_30d = None
    if is_admin:
        total_models, active_models_30d, models_ok = await _platform_model_counts(svc, task_type_filter)
        degraded = degraded or not models_ok

    org = scope_tenant_name

    kpis = _overview_kpis(rt)
    # Platform adoption / usage concentration are admin-only blocks.
    platform_adoption = _platform_adoption_block(
        is_admin, tc, at24, at7, at30, model_usage_growth_pct, total_models, active_models_30d,
    )
    usage_conc = _usage_concentration_block(is_admin, conc)

    # After the gather: it reads the shared core-DB session.
    data_since = await svc.data_since(usage_period)
    generated_at = iso_ist(datetime.now(tz=timezone.utc))
    # Also after it: the core-DB and auth-DB sessions are shared.
    activity_chart = (
        await _application_activity_chart(
            svc, db, auth_db, scope_tenant, usage_period, task_type_filter, application_id,
        )
        if application_activity else None
    )

    response = OverviewResponse(
        scope=PeriodScope(
            role=_caller_role_label(request), tenant_id=scope_tenant, organisation=org,
            task_types=task_type_filter,
            # When the source's data begins in the period (dataFrom / partial).
            period=usage_period.to_schema(data_since),
        ),
        kpis=kpis,
        platform_adoption=platform_adoption,
        usage_concentration=usage_conc,
        request_volume=chart,
        application_activity=activity_chart,
        first_usage_at=first_usage_at,
        onboarded_at=iso_ist(onboarded_at) if onboarded_at else None,
        degraded=degraded,
        generated_at=generated_at,
    )

    # A failed first_usage_at/onboarded_at lookup doesn't degrade the
    # response, but its None mustn't be cached as if there were no value.
    if not degraded and first_usage_ok and onboarded_ok:
        await _cache_set(redis, cache_key, response.model_dump(by_alias=True))

    return response


# ── Tab 2: Tenant Consumption ─────────────────────────────────────────────────


@router.get("/tenant-consumption", response_model=TenantConsumptionResponse)
async def get_tenant_consumption(
    request: Request,
    window: WindowParam = Query("24h", description="Time window: 1h | 24h | 7d | 30d"),
    limit: int = Query(10, ge=1, le=50, description="Max tenants to return"),
    tenant_id: Optional[int] = Query(None, ge=1, description="Scope to a single tenant (admin only)"),
    task_types: Optional[str] = Query(
        None,
        description="Comma-separated task types for the heatmap columns (default: all). "
        "Unsupported values are rejected with 422.",
    ),
    svc: MeteringService = Depends(get_metering_service),
    redis: aioredis.Redis = Depends(get_redis),
):
    _require_metering_access(request)

    if not _is_platform_admin(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant admins cannot access tenant consumption.",
        )

    # Admin-only endpoint: scope to the selected tenant when one is chosen,
    # otherwise platform-wide (tenant=None) for the cross-tenant ranking.
    # Routed through _resolve_tenant_scope (is_admin=True) so an unresolvable
    # tenant_id raises rather than silently falling through to a platform-wide
    # query that Scope.tenant_id would still report as tenant-scoped.
    scope_tenant, scope_tenant_name = await _resolve_tenant_scope(request, svc, tenant_id, True)

    task_type_filter = _parse_task_types(task_types)

    cache_key = (
        f"metering:tenant-consumption:v2:{window}:{limit}:{scope_tenant_name or 'all'}:"
        f"{','.join(task_type_filter) if task_type_filter else 'all'}"
    )
    cached = await _cache_get(redis, cache_key)
    if cached:
        return cached

    async def _ranking_then_heatmap():
        """tenant_ranking and usage_by_tenant_service both now resolve
        tenant names via self._auth_db (_resolve_tenant_names) — a single
        AsyncSession, not safe for concurrent use (see overview_tenant_data's
        docstring for the exact InvalidRequestError this avoids). Unlike
        that error, _resolve_tenant_names swallows the failure and falls
        back to the raw Prometheus tenant label — silently showing the
        stale pre-rename name on whichever call loses the race. So these
        two must run sequentially relative to EACH OTHER; each still
        degrades independently (mirrors _partition_results' per-item
        contract) rather than one failure taking both down.
        """
        try:
            ranking_result = await svc.tenant_ranking(
                limit=limit, time_range=window, tenant=scope_tenant_name, tenant_id=scope_tenant,
            )
        except Exception as exc:
            ranking_result = exc
        try:
            heatmap_result = await svc.usage_by_tenant_service(
                limit=limit, time_range=window, services=task_type_filter,
                tenant=scope_tenant_name, tenant_id=scope_tenant,
            )
        except Exception as exc:
            heatmap_result = exc
        return ranking_result, heatmap_result

    (ranking, heatmap), prev_avg = await asyncio.gather(
        _ranking_then_heatmap(),
        svc.avg_per_active_tenant_previous(window, tenant=scope_tenant_name, tenant_id=scope_tenant),
    )
    (ranking, heatmap, prev_avg), degraded = _partition_results([ranking, heatmap, prev_avg])

    ranking_tenants = ranking["tenants"] if ranking else []
    heatmap_rows = heatmap["tenants"] if heatmap else []

    # ``tenant`` is resolved via _resolve_tenant_names (DB lookup, falling
    # back to the raw Prometheus label only on a miss) — see
    # usage_by_tenant_service — so this is NOT always already the
    # organisation name; it's just already the best display value available.
    for r in heatmap_rows:
        r["organisation"] = r["tenant"]

    generated_at = iso_ist(datetime.now(tz=timezone.utc))

    response = TenantConsumptionResponse(
        scope=Scope(
            role=_caller_role_label(request),
            tenant_id=scope_tenant,
            organisation=scope_tenant_name,
            window=window,
            task_types=task_type_filter,
        ),
        avg_requests_per_tenant=_avg_requests_per_tenant_cell(ranking, prev_avg),
        tenant_ranking=_tenant_ranking_rows(ranking_tenants),
        usage_by_service=heatmap_rows,
        degraded=degraded,
        generated_at=generated_at,
    )

    if not degraded:
        await _cache_set(redis, cache_key, response.model_dump(by_alias=True))

    return response


# ── Tab 3: Service Consumption ────────────────────────────────────────────────


@router.get("/service-consumption", response_model=ServiceConsumptionResponse)
async def get_service_consumption(
    request: Request,
    window: WindowParam = Query("24h", description="Time window: 1h | 24h | 7d | 30d"),
    tenant_id: Optional[int] = Query(None, ge=1, description="Narrow to a specific tenant (admin only)"),
    task_types: Optional[str] = Query(
        None, description="Comma-separated task types to include (frontend allowlist). "
        "Unsupported values are rejected with 422."
    ),
    svc: MeteringService = Depends(get_metering_service),
    redis: aioredis.Redis = Depends(get_redis),
):
    _require_metering_access(request)

    is_admin = _is_platform_admin(request)
    scope_tenant, scope_tenant_name = await _resolve_tenant_scope(request, svc, tenant_id, is_admin)
    task_type_filter = _parse_task_types(task_types)

    cache_key = (
        f"metering:service-consumption:v2:{window}:{scope_tenant_name or 'all'}:"
        f"{','.join(task_type_filter) if task_type_filter else 'all'}:{_caller_role_label(request)}"
    )
    cached = await _cache_get(redis, cache_key)
    if cached:
        return cached

    results = await asyncio.gather(
        svc.service_breakdown(
            tenant=scope_tenant_name, time_range=window, service_filter=task_type_filter,
            tenant_id=scope_tenant,
        ),
        return_exceptions=True,
    )
    (breakdown,), degraded = _partition_results(results)

    org = scope_tenant_name

    services = breakdown["services"] if breakdown else []
    summary = _service_consumption_summary(breakdown)

    generated_at = iso_ist(datetime.now(tz=timezone.utc))

    response = ServiceConsumptionResponse(
        scope=Scope(
            role=_caller_role_label(request), tenant_id=scope_tenant, organisation=org,
            window=window, task_types=task_type_filter,
        ),
        summary=summary,
        service_breakdown=[
            ServiceRow(
                service=s["service"],
                requests=s["requests"],
                native_units=s["native_units"],
                native_unit_suffix=s["native_unit_suffix"],
                success_pct=s["success_pct"],
                # No traffic → nothing succeeded AND nothing failed. Without this
                # guard, success_pct=0 for a 0-request service makes 100-0=100%
                # failure, which is wrong (it should be 0%).
                failure_rate_pct=round(100 - s["success_pct"], 2) if s["requests"] else 0.0,
            )
            for s in services
        ],
        degraded=degraded,
        generated_at=generated_at,
    )

    if not degraded:
        await _cache_set(redis, cache_key, response.model_dump(by_alias=True))

    return response


# ── Tab 4: Model Consumption ──────────────────────────────────────────────────


@router.get("/model-consumption", response_model=ModelConsumptionResponse)
async def get_model_consumption(
    request: Request,
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    tenant_id: Optional[int] = Query(None, ge=1, description="Narrow to a specific tenant (admin only)"),
    limit: int = Query(10, ge=1, le=25, description="Max models to return in top_models"),
    task_types: Optional[str] = Query(
        None, description="Comma-separated Model Task Types to filter the drilldown/KPIs to "
        "(e.g. llm,nmt). Defaults to all task types (LLM + NLP). Unsupported values are "
        "rejected with 422."
    ),
    svc: MeteringService = Depends(get_metering_service),
    redis: aioredis.Redis = Depends(get_redis),
):
    _require_metering_access(request)

    usage_period = _usage_period(request, period, from_, to)
    is_admin = _is_platform_admin(request)
    scope_tenant, scope_tenant_name = await _resolve_tenant_scope(request, svc, tenant_id, is_admin)
    task_type_filter = _parse_task_types(task_types)

    # v7: usage_events source (v6: period.dataFrom/partial; v5: period filter and native_breakdown).
    cache_key = (
        f"metering:model-consumption:v7:{usage_period.cache_part}:{limit}:"
        f"{scope_tenant_name or 'all'}:"
        f"{','.join(task_type_filter) if task_type_filter else 'all'}:{_caller_role_label(request)}"
    )
    cached = await _cache_get(redis, cache_key)
    if cached:
        return cached
    # For the custom-range clamp (cached per process; see metering_retention).
    await svc.refresh_retention()

    results = await asyncio.gather(
        svc.model_breakdown(
            tenant=scope_tenant_name, time_range=usage_period.absolute_range, tenant_id=scope_tenant,
            task_types=task_type_filter,
        ),
        return_exceptions=True,
    )
    (breakdown,), degraded = _partition_results(results)
    # Not gathered with model_breakdown above: both end up querying the same
    # per-request AsyncSession (ServiceRepository(db) / ModelRepository(db) in
    # get_metering_service share `db`), and AsyncSession is not safe for
    # concurrent use — see the same note on tenant_count(). registry_model_count()
    # never raises (catches internally), so it can't regress `degraded`.
    total_models = await svc.registry_model_count(task_types=task_type_filter)

    org = scope_tenant_name

    services = breakdown["services"] if breakdown else []
    model_totals = breakdown["model_totals"] if breakdown else []
    # most_used/top_models rank model_breakdown's already-grouped, Registry-
    # validated model_totals — see MeteringService.model_consumption_ranking.
    # top_models_total_requests is the model-level denominator
    # consumption_pct is computed against — NOT the full window's total.
    most_used, ranked_models, top_models_total_requests = (
        svc.model_consumption_ranking(model_totals, limit) if breakdown is not None else (None, [], 0)
    )
    summary = _model_consumption_summary(breakdown, total_models, most_used)
    top_models = [TopModelRow(**m) for m in ranked_models]

    # After the gather: it reads the shared core-DB session.
    data_since = await svc.data_since(usage_period)
    generated_at = iso_ist(datetime.now(tz=timezone.utc))

    response = ModelConsumptionResponse(
        scope=PeriodScope(
            role=_caller_role_label(request), tenant_id=scope_tenant, organisation=org,
            task_types=task_type_filter,
            # When the source's data begins in the period (dataFrom / partial).
            period=usage_period.to_schema(data_since),
        ),
        summary=summary,
        top_models=top_models,
        top_models_total_requests=top_models_total_requests,
        breakdown=[
            ServiceModelRow(
                service_id=s["service_id"],
                name=s["name"],
                model_id=s["model_id"],
                model_name=s["model_name"],
                task_type=s["task_type"],
                requests=s["requests"],
                native_units=s["native_units"],
                native_unit_suffix=s["native_unit_suffix"],
                native_breakdown=s.get("native_breakdown"),
                success_pct=s["success_pct"],
                # No traffic → nothing succeeded AND nothing failed. Without this
                # guard, success_pct=0 for a 0-request service makes 100-0=100%
                # failure, which is wrong (it should be 0%).
                failure_rate_pct=round(100 - s["success_pct"], 2) if s["requests"] else 0.0,
            )
            for s in services
        ],
        degraded=degraded,
        generated_at=generated_at,
    )

    if not degraded:
        await _cache_set(redis, cache_key, response.model_dump(by_alias=True))

    return response
