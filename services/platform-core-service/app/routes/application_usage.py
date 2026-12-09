"""Application-level usage routes for the Usage Dashboard's Applications tab:
budget and spend next to requests, active applications and API keys.

/usage-applications-summary and /usage-applications cover one institution
or, with tenant_id "all", all of them (Admin only); /usage-application one
application of an institution (the drill-down). The Applications with
Requests and Request Activity charts come from /metering/overview.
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
from app.schemas.pay_per_use.application_usage import (
    ApplicationUsageDetailResponse,
    ApplicationUsageListResponse,
    ApplicationUsageSummaryResponse,
)
from app.services.pay_per_use.application_activity_service import (
    SHOW_FILTERS,
    SORT_KEYS,
    ApplicationActivityService,
)
from app.services.pay_per_use.application_usage_service import (
    ApplicationListQuery,
    ApplicationUsageService,
)
from app.utils.usage_period import (
    FROM_DESCRIPTION,
    PERIOD_DESCRIPTION,
    TO_DESCRIPTION,
    period_from_request,
)

router = APIRouter(prefix="/pay-per-use", tags=["Usage"])

ALL_INSTITUTIONS = "all"
# "all" (any case) or a numeric institution ID of up to nine digits (within
# the Integer tenants.id range), so a blank, malformed or too-long tenant_id
# is a 422 (validation error) rather than an empty institution or a 500.
TENANT_ID_PATTERN = r"^\s*((?i:all)|[0-9]{1,9})\s*$"
SCOPE_TENANT_DESCRIPTION = (
    f'Institution (tenant) ID, or "{ALL_INSTITUTIONS}" for every institution (Admin only).'
)


def _authorize_scope(request: Request, tenant_id: Optional[str]) -> None:
    """One institution: _authorize_tenant (an Institution Admin only their
    own). All institutions (tenant_id "all", here None): Admin only."""
    if tenant_id is not None:
        _authorize_tenant(request, tenant_id)
        return
    require_usage_access(request)
    if not is_admin(request):
        raise InsufficientPermissionsError()


def _scope_tenant(tenant_id: str) -> Optional[str]:
    """The institution's ID, or None for "all" (every institution, any case).
    Any other value never gets here: TENANT_ID_PATTERN rejects it with a 422."""
    tenant_id = tenant_id.strip()
    return None if tenant_id.lower() == ALL_INSTITUTIONS else tenant_id


def _service(db: AsyncSession) -> ApplicationUsageService:
    return ApplicationUsageService(
        ApplicationUsageRepository(db), ApplicationActivityService(MeteringUsageRepository(db)),
    )


@router.get(
    "/usage-applications-summary",
    response_model=ApplicationUsageSummaryResponse,
    description="Applications totals for one institution, or all of them: spend in the "
    "selected period (periodSpend) next to the all-time allocated, spent and remaining "
    "budget (billingPeriod \"lifetime\"); and the request KPIs — institutionCount "
    "(current) and activeApplications (with requests in the period).",
)
async def get_application_usage_summary(
    request: Request,
    tenant_id: str = Query(..., pattern=TENANT_ID_PATTERN, description=SCOPE_TENANT_DESCRIPTION),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    tenant_id = _scope_tenant(tenant_id)
    _authorize_scope(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    return await _service(db).get_summary(tenant_id, usage_period, auth_db)


@router.get(
    "/usage-applications",
    response_model=ApplicationUsageListResponse,
    description="The Applications table for one institution, or all of them: each "
    "application's spend in the selected period next to all-time figures, with its "
    "requests (successful, failed, fallback). Searchable, filterable by "
    "Show, sortable; sorted by spend in the period unless sortBy says otherwise.",
)
async def get_application_usage_list(
    request: Request,
    tenant_id: str = Query(..., pattern=TENANT_ID_PATTERN, description=SCOPE_TENANT_DESCRIPTION),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    search: Optional[str] = Query(
        None, max_length=200,
        description=f'Application name contains (ignoring case); with tenant_id "{ALL_INSTITUTIONS}", or institution name.',
    ),
    show: str = Query(
        "all", pattern=f"^({'|'.join(SHOW_FILTERS)})$",
        description="all | with_requests | without_requests | only_failed (every request failed).",
    ),
    sort_by: str = Query(
        "periodSpend", alias="sortBy", pattern=f"^({'|'.join(SORT_KEYS)})$",
        description="periodSpend | name | institution | requests | successRate | fallback | "
        "fallbackRate. Rows without a rate sort last.",
    ),
    sort_order: str = Query("desc", alias="sortOrder", pattern="^(asc|desc)$"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    tenant_id = _scope_tenant(tenant_id)
    _authorize_scope(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)
    query = ApplicationListQuery(
        search=search, show=show, sort_by=sort_by, sort_order=sort_order, limit=limit, offset=offset,
    )
    return await _service(db).get_application_list(tenant_id, usage_period, auth_db, query)


@router.get(
    "/usage-application",
    response_model=ApplicationUsageDetailResponse,
    description="One application's drill-down: spend in the selected period per API key "
    "and in total, next to all-time figures; requestPerformance (requests as % of the "
    "institution's, successful, active API keys and fallback); and per API key its "
    "requests, request health and budget status.",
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
    return await _service(db).get_application_detail(application_id, tenant_id, usage_period, auth_db)
