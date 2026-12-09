"""PPU usage dashboard routes."""
from __future__ import annotations

from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_auth_db_optional, get_db
from app.core.exceptions import InsufficientPermissionsError, ValidationError
from app.core.permissions import (
    ROLE_ADMIN as _ROLE_ADMIN,
    authorize_own_tenant_or_admin as _authorize_tenant,
    permission_ids as _permission_ids,
)
from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository
from app.repositories.pay_per_use.usage_repository import UsageRepository
from app.services.pay_per_use import inference_type_cache
from app.schemas.pay_per_use.usage import (
    TenantHierarchicalListResponse,
    TenantUsageDetailResponse,
    UsageSummaryResponse,
)
from app.services.pay_per_use.application_activity_service import (
    ALL_INSTITUTIONS_SORT_KEYS,
    SHOW_FILTERS,
    ApplicationActivityService,
)
from app.services.pay_per_use.application_usage_service import ApplicationListQuery
from app.services.pay_per_use.usage_service import UsageService
from app.utils.usage_period import (
    FROM_DESCRIPTION,
    PERIOD_DESCRIPTION,
    TO_DESCRIPTION,
    period_from_request,
)

router = APIRouter(prefix="/pay-per-use", tags=["Usage"])


def _require_admin(request: Request) -> None:
    if not _permission_ids(request) & {_ROLE_ADMIN}:
        raise InsufficientPermissionsError()


def _validate_tier_id(tier_id: Optional[str]) -> Optional[str]:
    """Rejects a non-UUID tier_id with a clean 400 before it reaches the UUID column
    comparison in the repository, where it would otherwise surface as an unhandled 500."""
    if tier_id is None:
        return None
    try:
        UUID(tier_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tier_id format — expected a UUID",
        )
    return tier_id


async def _parse_task_type_ids(
    db: AsyncSession, task_types: Optional[str]
) -> Optional[list[int]]:
    """Comma-separated task types → catalogue ids, or None if not supplied.

    Mirrors tier_service._resolve_task_type_ids so /tiers and the usage endpoints
    reject unrecognized task_types the same way (422 VALIDATION_ERROR) instead of
    silently filtering to an empty/zeroed result.

    Validated against the live catalogue rather than TaskTypeEnum, so an
    admin-added type can be filtered on instead of 422ing.
    """
    if not task_types:
        return None
    requested = [raw.strip() for raw in task_types.split(",") if raw.strip()]
    if not requested:
        return None

    resolved = await inference_type_cache.get_ids_by_names(db, requested)
    unknown = sorted(name for name, type_id in resolved.items() if type_id is None)
    if unknown:
        known = sorted(entry["name"] for entry in await inference_type_cache.get_all(db))
        raise ValidationError(
            f"Invalid task type '{unknown[0]}'. Valid types: {', '.join(known)}"
        )
    return [type_id for type_id in resolved.values() if type_id is not None] or None


@router.get("/usage-summary", response_model=UsageSummaryResponse)
async def get_usage_summary(
    request: Request,
    billing_period: Annotated[
        Optional[str],
        Query(
            pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
            description="Billing month (YYYY-MM) for the quota block only; omit for all months up to "
            "now. The budget block is always all-time.",
        ),
    ] = None,
    tier_id: Optional[str] = Query(
        None,
        description="Tier ID. Budget: institutions currently on this tier. Quota: institutions "
        "whose most recent tier in the billing month is this tier.",
    ),
    task_types: Optional[str] = Query(
        None,
        description="Comma-separated task types for the quota block (frontend allowlist). Doesn't "
        "apply to the budget block: spend has no per-task-type split.",
    ),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    """Key metrics: ``budget`` (all-time, every institution with a budget) and
    ``quota`` (one billing month), each with its own time basis."""
    _require_admin(request)
    tier_id = _validate_tier_id(tier_id)
    svc = UsageService(UsageRepository(db))
    return await svc.get_summary(
        billing_period, tier_id, await _parse_task_type_ids(db, task_types), auth_db
    )


@router.get(
    "/usage-tenants",
    response_model=TenantHierarchicalListResponse,
    description="Institutions with usage in the period, sorted by spend in it. Each row also "
    "carries its applications and requests (applications); the response carries every "
    "institution's (applications), the 10 applications with the most requests across "
    "them (topApplications), and a page of every application across them "
    "(applicationList: searched, filtered, sorted and paged by the application* "
    "parameters), for the Applications tab's All Institutions view.",
)
async def get_tenant_usage_list(
    request: Request,
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    tier_id: Optional[str] = Query(None, description="Only institutions whose most recent tier in the period is this one."),
    modelTaskType: Optional[str] = Query(None, description="Only institutions that used this task type in the period (e.g. LLM, ASR, NMT)."),
    task_types: Optional[str] = Query(None, description="Comma-separated task types to include (frontend allowlist)."),
    sortOrder: Annotated[str, Query(pattern="^(asc|desc)$", description="Sort institutions by spend in the period, ascending or descending.")] = "desc",
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of tenants to return."),
    offset: int = Query(0, ge=0, description="Number of tenants to skip (for pagination)."),
    application_search: Optional[str] = Query(
        None, alias="applicationSearch", max_length=200,
        description="applicationList: application or institution name contains (ignoring case).",
    ),
    application_show: str = Query(
        "all", alias="applicationShow", pattern=f"^({'|'.join(SHOW_FILTERS)})$",
        description="applicationList: all | with_requests | without_requests | only_failed (every request failed).",
    ),
    application_sort_by: str = Query(
        "requests", alias="applicationSortBy", pattern=f"^({'|'.join(ALL_INSTITUTIONS_SORT_KEYS)})$",
        description="applicationList: requests | name | institution | successRate | fallback | fallbackRate. "
        "Rows without a rate sort last.",
    ),
    application_sort_order: str = Query("desc", alias="applicationSortOrder", pattern="^(asc|desc)$"),
    application_limit: int = Query(10, alias="applicationLimit", ge=1, le=1000),
    application_offset: int = Query(0, alias="applicationOffset", ge=0),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _require_admin(request)
    usage_period = period_from_request(request, period, from_, to)
    tier_id = _validate_tier_id(tier_id)
    svc = UsageService(UsageRepository(db), ApplicationActivityService(MeteringUsageRepository(db)))
    application_query = ApplicationListQuery(
        search=application_search, show=application_show, sort_by=application_sort_by,
        sort_order=application_sort_order, limit=application_limit, offset=application_offset,
    )
    # Resolved to an id here, at the edge. A name that is not in the catalogue
    # stays lenient (None = no narrowing), which is the behaviour this parameter
    # has always had — unlike task_types, it never validated.
    model_task_type_id = (
        await inference_type_cache.get_id_by_name(db, modelTaskType)
        if modelTaskType
        else None
    )
    return await svc.get_tenant_list(
        usage_period, tier_id, model_task_type_id, auth_db,
        sortOrder, limit, offset, task_type_ids=await _parse_task_type_ids(db, task_types),
        application_query=application_query,
    )


@router.get("/usage-tenant", response_model=TenantUsageDetailResponse)
async def get_tenant_usage_detail(
    request: Request,
    tenant_id: str = Query(..., description="Tenant ID."),
    period: Optional[str] = Query(None, description=PERIOD_DESCRIPTION),
    from_: Optional[str] = Query(None, alias="from", description=FROM_DESCRIPTION),
    to: Optional[str] = Query(None, description=TO_DESCRIPTION),
    task_types: Optional[str] = Query(None, description="Comma-separated task types to include (frontend allowlist)."),
    db: AsyncSession = Depends(get_db),
    auth_db: Optional[AsyncSession] = Depends(get_auth_db_optional),
):
    _authorize_tenant(request, tenant_id)
    usage_period = period_from_request(request, period, from_, to)

    svc = UsageService(UsageRepository(db))
    return await svc.get_tenant_detail(
        tenant_id, usage_period, auth_db,
        task_type_ids=await _parse_task_type_ids(db, task_types),
    )
