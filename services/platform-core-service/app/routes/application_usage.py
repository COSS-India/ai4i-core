"""Application-level usage routes for the Metering Dashboard's Applications tab.

/usage-application* report budget and spend for one institution.
/usage-applications-activity* report requests, active applications and API
keys (KPIs, chart, table), for one institution or, with no tenant_id, all of
them (Admin only).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_auth_db_optional, get_db
from app.core.exceptions import InsufficientPermissionsError
from app.core.permissions import authorize_own_tenant_or_admin as _authorize_tenant
from app.core.permissions import is_admin, require_usage_access
from app.repositories.pay_per_use.application_usage_repository import (
    ApplicationUsageRepository,
)
from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository
from app.schemas.pay_per_use.application_activity import (
    ApplicationActivityChartResponse,
    ApplicationActivityListResponse,
    ApplicationActivitySummaryResponse,
)
from app.schemas.pay_per_use.application_usage import (
    ApplicationUsageDetailResponse,
    ApplicationUsageListResponse,
    ApplicationUsageSummaryResponse,
)
from app.services.pay_per_use.application_activity_service import (
    SHOW_FILTERS,
    SORT_KEYS,
    ApplicationActivityService,
    ApplicationListQuery,
)
from app.services.pay_per_use.application_usage_service import ApplicationUsageService
from app.utils.usage_period import (
    FROM_DESCRIPTION,
    PERIOD_DESCRIPTION,
    TO_DESCRIPTION,
    period_from_request,
)

router = APIRouter(prefix="/pay-per-use", tags=["Usage"])

SCOPE_TENANT_DESCRIPTION = "Institution (tenant) ID. Omit for all institutions (Admin only)."


def _authorize_scope(request: Request, tenant_id: Optional[str]) -> None:
    """One institution: the same rule as every /usage-application* endpoint
    (_authorize_tenant). All institutions (no tenant_id): Admin only."""
    if tenant_id is not None:
        _authorize_tenant(request, tenant_id)
        return
    require_usage_access(request)
    if not is_admin(request):
        raise InsufficientPermissionsError()


def _scope_tenant(tenant_id: Optional[str]) -> Optional[str]:
    """A blank tenant_id means all institutions."""
    return (tenant_id or "").strip() or None


@router.get(
    "/usage-applications-summary",
    response_model=ApplicationUsageSummaryResponse,
    description="An institution's Applications totals: spend in the selected period "
    "(periodSpend) next to the all-time allocated, spent and remaining budget "
    "(billingPeriod \"lifetime\").",
)
async def get_application_usage_summary(
    request: Request,
    tenant_id: str = Query(..., description="Institution (tenant) ID."),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _authorize_tenant(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationUsageService(ApplicationUsageRepository(db))
    return await svc.get_summary(tenant_id, usage_period, auth_db)


@router.get(
    "/usage-applications",
    response_model=ApplicationUsageListResponse,
    description="Per-application spend in the selected period next to all-time "
    "figures, sorted by spend in the period.",
)
async def get_application_usage_list(
    request: Request,
    tenant_id: str = Query(..., description="Institution (tenant) ID."),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    sortOrder: str = Query("desc", pattern="^(asc|desc)$", description="Sort applications by spend in the period."),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _authorize_tenant(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationUsageService(ApplicationUsageRepository(db))
    return await svc.get_application_list(tenant_id, usage_period, auth_db, sortOrder, limit, offset)


@router.get(
    "/usage-application",
    response_model=ApplicationUsageDetailResponse,
    description="One application's spend in the selected period, per API key and "
    "in total, next to all-time figures.",
)
async def get_application_usage_detail(
    request: Request,
    application_id: int = Query(..., description="Application ID."),
    tenant_id: str = Query(..., description="Institution (tenant) ID."),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _authorize_tenant(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationUsageService(ApplicationUsageRepository(db))
    return await svc.get_application_detail(application_id, tenant_id, usage_period, auth_db)


@router.get(
    "/usage-applications-activity-summary",
    response_model=ApplicationActivitySummaryResponse,
    description="Applications tab KPIs: total applications, applications without API "
    "keys and total API keys (current, whatever the period), and applications and API "
    "keys with at least one request in the period, next to the previous period.",
)
async def get_application_activity_summary(
    request: Request,
    tenant_id: Optional[str] = Query(None, description=SCOPE_TENANT_DESCRIPTION),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    tenant_id = _scope_tenant(tenant_id)
    _authorize_scope(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationActivityService(MeteringUsageRepository(db))
    return await svc.get_summary(tenant_id, usage_period, auth_db)


@router.get(
    "/usage-applications-activity-chart",
    response_model=ApplicationActivityChartResponse,
    description="Applications with Requests chart: how many applications had at least "
    "one request in each bar — by hour for Today and Yesterday, by day up to 31 days, by "
    "week beyond. The last bar is marked partial when it is shorter than the step.",
)
async def get_application_activity_chart(
    request: Request,
    tenant_id: Optional[str] = Query(None, description=SCOPE_TENANT_DESCRIPTION),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    tenant_id = _scope_tenant(tenant_id)
    _authorize_scope(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationActivityService(MeteringUsageRepository(db))
    return await svc.get_chart(tenant_id, usage_period, auth_db)


@router.get(
    "/usage-applications-activity",
    response_model=ApplicationActivityListResponse,
    description="Applications table: each current application with its API keys, "
    "requests in the period (% of all applications' requests), successful and failed "
    "requests and fallback count and rate. Search by application or institution name, "
    "filter by domain and Show, sort and page. Top Applications by Requests is "
    "sortBy=requests&limit=5 (or 10).",
)
async def get_application_activity_list(
    request: Request,
    tenant_id: Optional[str] = Query(None, description=SCOPE_TENANT_DESCRIPTION),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    search: Optional[str] = Query(
        None, max_length=255, description="Application or institution name contains (case ignored).",
    ),
    domain: Optional[str] = Query(None, max_length=255, description="Application domain (case ignored)."),
    show: str = Query("all", pattern=f"^({'|'.join(SHOW_FILTERS)})$", description="Which applications to list."),
    sortBy: str = Query("requests", pattern=f"^({'|'.join(SORT_KEYS)})$", description="Column to sort by."),
    sortOrder: str = Query("desc", pattern="^(asc|desc)$"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    tenant_id = _scope_tenant(tenant_id)
    _authorize_scope(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    svc = ApplicationActivityService(MeteringUsageRepository(db))
    query = ApplicationListQuery(
        search=search, domain=domain, show=show, sort_by=sortBy, sort_order=sortOrder, limit=limit, offset=offset,
    )
    return await svc.get_list(tenant_id, usage_period, auth_db, query)
