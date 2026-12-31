"""Tenant + tenant-user CRUD routes — thin handlers; logic in TenantService."""

import logging
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import RoleId
from app.core.database import get_platform_core_db
from app.core.responses import to_response
from app.utils.auth_helper import has_permission_id
from app.utils.masking import mask_pii_in_dict
from app.dependencies.auth import get_current_user
from app.dependencies.services import get_cache_service, get_tenant_service
from app.models.tenant import TenantStatus
from app.models.user import User
from app.schemas.common import MessageData, error_responses
from app.schemas.tenant import (
    CreateTenantResponse,
    CreateTenantUserResponse,
    DeleteTenantUserData,
    DeleteTenantUserResponse,
    GetTenantPlanResponse,
    GetTenantResponse,
    ListTenantsResponse,
    ListTenantTiersResponse,
    ListTenantUsersResponse,
    ResendTenantUserSetupLinkResponse,
    TenantBudgetData,
    TenantBudgetRequest,
    TenantCreate,
    TenantResponse,
    TenantStatusUpdate,
    TenantTierAssignData,
    TenantTierAssignRequest,
    TenantTierAssignResponse,
    TenantTierUnassignData,
    TenantTierUnassignResponse,
    TenantUpdate,
    TenantUserCreate,
    TenantUserCreateResponse,
    TenantUserStatusUpdate,
    TenantUserUpdate,
    UpdateTenantResponse,
    UpdateTenantStatusResponse,
    UpdateTenantUserResponse,
    UpdateTenantUserStatusResponse,
)
from app.services.cache_service import CacheService
from app.services.tenant_service import TenantService

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/auth/tenants",
    tags=["Tenants"],
    responses=error_responses(401),
)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=CreateTenantResponse,
    responses=error_responses(403, 404, 409, 422),
)
async def create_tenant(
    body: TenantCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
    platform_core_db: Optional[AsyncSession] = Depends(get_platform_core_db),
):
    """Create a tenant and provision its first contact admin.

    The tenant starts PENDING. The contact admin receives a set-password
    email; the tenant becomes ACTIVE after they set a password. Duplicate
    email or organisation returns 409. An unknown/inactive tier_id returns
    404 TIER_NOT_FOUND. budget_effective_from/_to are optional but must be
    given together — 422 effective_window_required if only one is given,
    422 budget_effective_from_invalid/budget_effective_to_invalid for a
    backdated From or an inverted/same-day window. Returned contact PII is
    masked.
    """
    tenant = await svc.create_tenant(body, current_user, background_tasks, platform_core_db)
    return CreateTenantResponse(
        data=mask_pii_in_dict(to_response(tenant, TenantResponse))
    )


@router.get(
    "",
    response_model=ListTenantsResponse,
    responses=error_responses(403),
)
async def list_tenants(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    status_filter: Optional[TenantStatus] = Query(None, alias="status"),
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """List tenants with optional status filter.

    Restricted to ADMIN, MODERATOR, and USAGE_VIEWER. Contact PII is masked.
    """
    is_admin = has_permission_id(request, RoleId.ADMIN)
    is_moderator = has_permission_id(request, RoleId.MODERATOR)
    tenants = await svc.list_tenants(
        current_user, offset, limit, status_filter, is_admin=is_admin, is_moderator=is_moderator
    )
    return ListTenantsResponse(
        data=[mask_pii_in_dict(to_response(t, TenantResponse)) for t in tenants]
    )


@router.get(
    "/tier/list",
    response_model=ListTenantTiersResponse,
    responses=error_responses(403, 404),
)
async def list_tenant_tiers(
    tier_id: Optional[str] = Query(None, description="Filter to tenants on this tier (UUID)."),
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
    platform_core_db: Optional[AsyncSession] = Depends(get_platform_core_db),
):
    """List tenants that have a tier assigned, optionally filtered to one tier.

    ADMIN-only. ``/tier/list`` (not ``/tier``) so this path can never be
    mistaken for a ``/{tenant_id}`` value — it always has two segments after
    ``/tenants``.
    """
    data = await svc.list_tenant_tiers(current_user, tier_id, platform_core_db)
    return ListTenantTiersResponse(data=data)


@router.get(
    "/{tenant_id}",
    response_model=GetTenantResponse,
    responses=error_responses(403, 404),
)
async def get_tenant(
    request: Request,
    tenant_id: int,
    unmask: bool = Query(
        False,
        description=(
            "Return editable PII for the Edit Tenant form. Phone number is "
            "returned unmasked; the contact email is always masked. While the "
            "tenant is PENDING both stay masked. List/view screens must omit "
            "this flag so they keep showing masked values."
        ),
    ),
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
    platform_core_db: Optional[AsyncSession] = Depends(get_platform_core_db),
):
    """Return one tenant by id, including its assigned ``tier_name`` and
    ``tier_limits`` (rate limit in requests/min and monthly quota per task
    type) for the read-only "Tier and usage limits" section, and the
    current contact's ``contact_user_id`` (null when it can't be resolved).

    Tenant admins are limited to their own tenant; ADMIN and MODERATOR can
    view any tenant (TenantService.is_system_admin treats both as
    platform-wide). Pass `unmask=true` only for the edit form (ADMIN /
    TENANT_ADMIN).
    """
    is_admin = has_permission_id(request, RoleId.ADMIN)
    tenant = await svc.get_tenant(current_user, tenant_id, unmask=unmask, is_admin=is_admin)
    data = svc.build_tenant_response(tenant, unmask=unmask)
    data["tier_name"] = await svc.resolve_tier_name(tenant.tier_id, platform_core_db)
    data["tier_limits"] = await svc.resolve_tier_limits(tenant.tier_id, platform_core_db)
    data["contact_user_id"] = await svc.resolve_contact_user_id(tenant)
    return GetTenantResponse(data=data)


@router.patch(
    "/{tenant_id}",
    response_model=UpdateTenantResponse,
    responses=error_responses(403, 404, 409),
)
async def update_tenant(
    tenant_id: int,
    body: TenantUpdate,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Update tenant profile fields (not status).

    Status changes go through PATCH /{tenant_id}/status. Duplicate
    organisation or email returns 409. Returned contact PII is masked.

    Contact change: send ``contact_user_id`` (an active, set-up Institution
    Admin of this tenant) — ``email`` and ``contact_name`` switch to theirs
    immediately (overriding any sent ``contact_name``), no email is sent.
    409 CONTACT_NOT_INSTITUTION_ADMIN / CONTACT_NOT_VERIFIED /
    CONTACT_ALREADY_CURRENT, or TENANT_EMAIL_EDIT_NOT_ALLOWED while
    PENDING/SUSPENDED/DEACTIVATED, for the Default Organisation, or for a
    typed email change on a non-PENDING tenant. A PENDING tenant may still correct
    its email directly (activation link re-sent; ``email_verification_sent``).
    """
    tenant, link_sent = await svc.update_tenant(current_user, tenant_id, body, background)
    data = to_response(tenant, TenantResponse)
    data["email_verification_sent"] = link_sent
    return UpdateTenantResponse(data=mask_pii_in_dict(data))


@router.patch(
    "/{tenant_id}/status",
    response_model=UpdateTenantStatusResponse,
    responses=error_responses(403, 404),
)
async def update_tenant_status(
    tenant_id: int,
    body: TenantStatusUpdate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Change a tenant's status (ACTIVE / SUSPENDED / DEACTIVATED).

    Admin-only. Suspend/deactivate also updates tenant users and API-key
    cache. Returned contact PII is masked.
    """
    tenant = await svc.update_tenant_status(
        current_user, tenant_id, body, background_tasks
    )
    return UpdateTenantStatusResponse(
        data=mask_pii_in_dict(to_response(tenant, TenantResponse))
    )


@router.patch(
    "/{tenant_id}/tier",
    response_model=TenantTierAssignResponse,
    responses=error_responses(400, 403, 404, 409),
)
async def assign_tenant_tier(
    tenant_id: int,
    body: TenantTierAssignRequest,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
    platform_core_db: Optional[AsyncSession] = Depends(get_platform_core_db),
):
    """Assign (or reassign) a tenant's tier. ADMIN-only.

    Replaces the old POST /pay-per-use/tenant/tier and PATCH
    /pay-per-use/tenant/tier/reassign — now a single idempotent PATCH.
    """
    tenant = await svc.assign_tenant_tier(current_user, tenant_id, str(body.tier_id), platform_core_db)
    return TenantTierAssignResponse(
        data=TenantTierAssignData(
            tenant_id=tenant.id,
            tier_id=tenant.tier_id,
            updated_at=tenant.updated_at,
            updated_by=tenant.updated_by,
        )
    )


@router.delete(
    "/{tenant_id}/tier",
    response_model=TenantTierUnassignResponse,
    responses=error_responses(403, 404),
)
async def unassign_tenant_tier(
    tenant_id: int,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Remove a tenant's tier assignment (tenants.tier_id → null). ADMIN-only.

    Idempotent: a tenant that is already unassigned returns 200 with
    ``previous_tier_id: null`` and nothing is written. The tenant drops out
    of ``GET /tenants/tier/list`` immediately. Its existing API keys that
    were issued under a tier are rejected by /auth/validate with 403
    NO_ACTIVE_TIER until a tier is assigned again via
    ``PATCH /tenants/{id}/tier`` — the same state create_api_key already
    refuses to issue keys in. Legacy keys issued before tiers existed carry
    no tier and are not affected.
    """
    tenant, previous_tier_id = await svc.unassign_tenant_tier(current_user, tenant_id)
    return TenantTierUnassignResponse(
        data=TenantTierUnassignData(
            tenant_id=tenant.id,
            tier_id=tenant.tier_id,
            previous_tier_id=previous_tier_id,
            updated_at=tenant.updated_at,
            updated_by=tenant.updated_by,
        )
    )


@router.patch(
    "/{tenant_id}/budget",
    response_model=TenantBudgetData,
    responses=error_responses(404, 409, 422, 503),
)
async def revise_tenant_budget(
    tenant_id: int,
    body: TenantBudgetRequest,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
    platform_core_db: Optional[AsyncSession] = Depends(get_platform_core_db),
):
    """Top-up a tenant's budget by an amount, effective immediately. ADMIN-only.

    Replaces platform-core-service's PATCH /pay-per-use/tenant/budget —
    budget now lives on tenants.allocated_budget directly; available_balance
    no longer exists. Response is unwrapped (no success/data envelope),
    matching the endpoint it replaces.

    ``action`` only accepts ``"top-up"``. ``action``/``amount`` are both
    optional — a pure window edit
    (e.g. extending ``budget_effective_to`` to reactivate a lapsed window)
    sends neither; the two are otherwise only ever accepted together (422
    on a schema validation error if only one is given), and at least one of
    action+amount or budget_effective_from/budget_effective_to must be
    present.

    ``budget_effective_from``/``budget_effective_to`` are both optional —
    both omitted is a plain amount top-up that leaves an active
    window untouched. Whether either is actually required depends on
    whether this tenant currently has a LIVE window:
      * Active: ``budget_effective_from`` is locked (422
        ``effective_from_locked`` if given) and ``budget_effective_to`` may
        only extend it.
      * Lapsed, but a window was assigned before: ``budget_effective_from``
        is locked here too (422 ``effective_from_locked`` if given) —
        AI4IDS-2995 locks it once a window is on file at all, active or
        lapsed, not just while live. Omitting it reuses the stored one
        as-is and just extends ``budget_effective_to`` — reactivating the
        SAME window (remaining balance carries over, since
        allocated_budget/spend are never window-scoped) rather than
        forcing a brand-new one. A top-up without a new
        ``budget_effective_to`` is rejected (422 ``budget_window_expired``)
        while the window stays lapsed.
      * No window on file at all: this is the ONLY case that can ever set
        a new ``budget_effective_from`` — this call IS the assignment and
        both fields become required (422 ``effective_window_required`` if
        either is missing).
    See TenantService.revise_tenant_budget for the full matrix and the
    remaining 422s (``budget_effective_from_invalid`` /
    ``budget_effective_to_invalid``).

    A funded Application's own ₹ never moves as a result of this revision —
    only its allocated_percentage is recomputed, since the same ₹ is now a
    different share of a different-sized total. The exception is the
    Tenant's first non-zero budget: an Application that reserved a
    percentage while the Tenant had no budget (so holds no ₹ yet) gets its
    ₹ set from that percentage. ``applications_recomputed`` reports how
    many Applications changed either way; ``keys_recomputed`` is always 0 —
    an Application that already has Keys is funded, so its ₹ does not move
    and nothing forces its Keys to react. Once a revision commits, it
    best-effort recomputes and syncs the cached budget-exhausted flag on
    this tenant's API keys too (see
    TenantService._sync_ppu_wallet_and_exhaustion).
    """
    tenant, applications_recomputed, keys_recomputed, snapshot_write_failed = (
        await svc.revise_tenant_budget(
            current_user,
            tenant_id,
            body.action,
            body.amount,
            body.budget_effective_from,
            body.budget_effective_to,
            platform_core_db,
        )
    )
    return TenantBudgetData(
        tenant_id=tenant.id,
        allocated_budget=tenant.allocated_budget,
        budget_effective_from=tenant.budget_effective_from,
        budget_effective_to=tenant.budget_effective_to,
        applications_recomputed=applications_recomputed,
        keys_recomputed=keys_recomputed,
        snapshot_write_failed=snapshot_write_failed,
        updated_at=tenant.updated_at,
    )


@router.get(
    "/{tenant_id}/plan",
    response_model=GetTenantPlanResponse,
    responses=error_responses(404),
)
async def get_tenant_plan(
    tenant_id: int,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Return the tenant's current plan assignment.

    404 if the tenant has no plan row.
    """
    plan = await svc.get_tenant_plan(tenant_id)
    return GetTenantPlanResponse(data=plan)


@router.get(
    "/{tenant_id}/users",
    response_model=ListTenantUsersResponse,
    responses=error_responses(403, 404),
)
async def list_tenant_users(
    tenant_id: int,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    unmask: bool = Query(
        False,
        description=(
            "Return editable PII for the Edit Tenant User form. Only the phone "
            "number is returned unmasked; the email stays masked because it is "
            "non-editable for tenant users. The list/view screens must omit "
            "this flag so they keep showing masked values."
        ),
    ),
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """List users belonging to a tenant.

    Moderators cannot call this. Pass `unmask=true` only for the edit form
    (ADMIN / TENANT_ADMIN); email stays masked.
    """
    users = await svc.list_tenant_users(
        current_user, tenant_id, offset, limit, unmask=unmask
    )
    data = await svc.build_tenant_user_responses(users, unmask_phone=unmask)
    return ListTenantUsersResponse(data=data)


@router.post(
    "/{tenant_id}/users",
    status_code=status.HTTP_201_CREATED,
    response_model=CreateTenantUserResponse,
    responses=error_responses(403, 404, 409),
)
async def create_tenant_user(
    tenant_id: int,
    body: TenantUserCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Provision an inactive tenant user and send a set-password email.

    Moderators cannot create users. Duplicate email/username returns 409.
    """
    user_id_str, setup_token = await svc.create_tenant_user(
        current_user, tenant_id, body, background_tasks
    )
    return CreateTenantUserResponse(
        data=TenantUserCreateResponse(user_id=user_id_str, setup_token=setup_token)
    )


@router.patch(
    "/{tenant_id}/users/{user_id}/status",
    response_model=UpdateTenantUserStatusResponse,
    responses=error_responses(403, 404),
)
async def update_tenant_user_status(
    tenant_id: int,
    user_id: UUID,
    body: TenantUserStatusUpdate,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Set a tenant user's `is_active` flag.

    Tenant-lock (`is_tenant_active`) is owned by tenant status, not this
    endpoint. Moderators cannot call this.
    """
    target = await svc.update_tenant_user_status(current_user, tenant_id, user_id, body)
    return UpdateTenantUserStatusResponse(
        data=await svc.build_tenant_user_response(target)
    )


@router.post(
    "/{tenant_id}/users/{user_id}/resend-setup-link",
    response_model=ResendTenantUserSetupLinkResponse,
    responses=error_responses(403, 404),
)
async def resend_tenant_user_setup_link(
    tenant_id: int,
    user_id: UUID,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Re-send the set-password (SETUP) onboarding email to a tenant user.

    Use this — not /auth/resend-verification — for users created under a tenant,
    who are provisioned passwordless and onboard via a set-password link.
    A self-registered user still waiting on email verification gets a new
    verification link instead.
    """
    link_kind = await svc.resend_tenant_user_setup_link(
        current_user, tenant_id, user_id, background_tasks
    )
    message = (
        "A verification link has been sent to the user's email."
        if link_kind == "verify"
        else "A password setup link has been sent to the user's email."
    )
    return ResendTenantUserSetupLinkResponse(data=MessageData(message=message))


@router.patch(
    "/{tenant_id}/users/{user_id}",
    response_model=UpdateTenantUserResponse,
    responses=error_responses(403, 404, 409, 422),
)
async def update_tenant_user(
    tenant_id: int,
    user_id: UUID,
    body: TenantUserUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    svc: Annotated[TenantService, Depends(get_tenant_service)],
    cache_svc: Annotated[CacheService, Depends(get_cache_service)],
):
    """Update a tenant user's profile and/or role.

    Provide at least one field. Duplicate email/username returns 409.
    A role change signs the user out: access tokens carry permission_ids,
    so a token issued under the old role would keep its permissions.
    """
    target, role_changed = await svc.update_tenant_user(current_user, tenant_id, user_id, body)
    if role_changed:
        try:
            await cache_svc.revoke_all_sessions(str(target.id))
        except Exception:
            logger.error("Failed to revoke sessions for user id=%s after role change", target.id)
    return UpdateTenantUserResponse(
        data=await svc.build_tenant_user_response(target)
    )


@router.delete(
    "/{tenant_id}/users/{user_id}",
    response_model=DeleteTenantUserResponse,
    responses=error_responses(403, 404),
)
async def delete_tenant_user(
    tenant_id: int,
    user_id: UUID,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    svc: TenantService = Depends(get_tenant_service),
):
    """Delete a tenant user.
    """
    await svc.delete_tenant_user(current_user, tenant_id, user_id, background_tasks)
    return DeleteTenantUserResponse(
        data=DeleteTenantUserData(user_id=str(user_id), deleted=True)
    )
