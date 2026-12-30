"""
Tenant business logic — owns all tenant + tenant-user operations.

Routes are thin pass-throughs: they extract the current user, delegate here,
then shape the ORM result through a Pydantic schema. All scope enforcement,
repository access and provisioning lives in this file.
"""


import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Literal, Optional
from uuid import UUID

import httpx

from ai4i_core.audit import AuditAction, AuditEntity, AuditLogWriter, noop_audit_writer
from ai4i_core.email import EmailClient, EmailMessage
from fastapi import BackgroundTasks, HTTPException, status

from app.core.config import settings
from app.core.constants import USERNAME_MAX_LENGTH
from app.core.exceptions import (
    AppError,
    DuplicateEntityError,
    EntityNotFoundError,
    ValidationError,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import RoleName
from app.utils.budget_window import as_utc_date, is_budget_window_expired
from app.utils.common import role_name_to_str
from app.models.tenant import Tenant, TenantStatus
from app.models.tenant_plan import TenantPlan
from app.models.user import User, CreationType
from app.models.verification import TokenVerification
from app.repositories.credentials_repository import CredentialsRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository
from app.repositories.verification_repository import VerificationRepository
from app.core.responses import to_response
from app.services.notification_events import (
    publish_budget_event,
    publish_tier_event,
    refresh_tenant_subscriptions,
)
from app.schemas.tenant import (
    TenantCreate,
    TenantResponse,
    TenantStatusUpdate,
    TenantUpdate,
    TenantUserCreate,
    TenantUserResponse,
    TenantUserRole,
    TenantUserStatusUpdate,
    TenantUserUpdate,
)
from app.schemas.user import UserListResponse
from app.services.allocation_service import AllocationService
from app.services.api_key_service import APIKeyService
from app.services.auth_email_templates import (
    render_account_deleted,
    render_setup_link,
    render_verify_email,
)
from app.services.tenant_lifecycle import (
    TENANT_ONBOARDING_STATUSES,
    assert_default_tenant_not_targeted,
    assert_email_available,
    assert_status_reason,
    assert_tenant_email_editable,
    assert_valid_tenant_status_transition,
    is_default_tenant,
    sync_tenant_users_for_status,
)
from app.services.audit_messages import (
    TENANT_STATUS_AUDIT_PROPERTIES,
    tenant_status_template,
)
from app.services.email_helpers import (
    enqueue_email,
    persist_token_verification,
    reissue_setup_token,
    reissue_verify_token,
    resolve_tenant_id,
    setup_token_expires_at,
)
from app.services.budget_usage import fetch_budget_usage, write_budget_snapshot
from app.services.role_service import RoleService
from app.services.tenant_name_cache import tenant_name_cache
from app.services.token_service import TokenService
from app.utils.masking import drop_masked_pii, mask_pii_in_dict
from app.utils.username import allocate_unique_username, derive_username_from_email

logger = logging.getLogger(__name__)

# tier_name on GET /auth/tenants/{tenant_id} when a tier is assigned but its
# name can't be resolved — see TenantService.resolve_tier_name.
UNKNOWN_TIER_NAME = "Unknown"

# Derived from tenants.allocated_budget's own column type (NUMERIC(15, 2))
# rather than hand-computed, so widening that column can't silently leave
# this stale — a stale literal here would keep rejecting valid budgets with
# a confident-sounding "exceeds the maximum allowed" instead of the column
# actually being able to hold them.
_allocated_budget_type = Tenant.__table__.c.allocated_budget.type
MAX_TENANT_BUDGET = Decimal(10) ** (
    _allocated_budget_type.precision - _allocated_budget_type.scale
) - Decimal(1).scaleb(-_allocated_budget_type.scale)


def _validate_new_effective_from(budget_effective_from: datetime) -> None:
    """Only applies to a From being set for the first time (no active
    window exists yet) — an already-stored From is never re-validated
    against "today", since today has moved on since it was first set and
    that's expected (see revise_tenant_budget's locking rule)."""
    from_date = as_utc_date(budget_effective_from)
    today_utc = datetime.now(timezone.utc).date()
    if from_date < today_utc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "budget_effective_from_invalid",
                "message": (
                    f"budget_effective_from ({from_date.isoformat()}) must not be before "
                    f"today ({today_utc.isoformat()}) UTC."
                ),
            },
        )


def _validate_effective_to_after_from(budget_effective_from: datetime, budget_effective_to: datetime) -> None:
    """Compares whichever From is actually in effect — the one just
    supplied (fresh assignment) or the one already on file (extending an
    active window) — against the proposed To. Calendar dates in UTC, so a
    same-day pair is rejected consistently regardless of either side's time
    portion."""
    from_date = as_utc_date(budget_effective_from)
    to_date = as_utc_date(budget_effective_to)
    if to_date < from_date + timedelta(days=1):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "budget_effective_to_invalid",
                "message": (
                    f"budget_effective_to ({to_date.isoformat()}) must be at least one "
                    f"calendar day after budget_effective_from ({from_date.isoformat()})."
                ),
            },
        )


def _validate_new_effective_to_not_in_past(budget_effective_to: datetime) -> None:
    """Only applies when reactivating a lapsed window (budget_effective_from
    stays put, so _validate_new_effective_from can't run) — a caller
    extending an already-expired window must land on a To that actually
    reopens it, not one that's already in the past too."""
    to_date = as_utc_date(budget_effective_to)
    today_utc = datetime.now(timezone.utc).date()
    if to_date < today_utc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "budget_effective_to_invalid",
                "message": (
                    f"budget_effective_to ({to_date.isoformat()}) must not be before "
                    f"today ({today_utc.isoformat()}) UTC when reactivating a lapsed window."
                ),
            },
        )


def _resolve_revised_window(
    tenant: Tenant,
    action: Optional[str],
    budget_effective_from: Optional[datetime],
    budget_effective_to: Optional[datetime],
) -> tuple[datetime, Optional[datetime]]:
    """The (From, To) a revise_tenant_budget call leaves on the tenant — see
    that method's docstring for the full required-ness matrix."""
    if tenant.budget_effective_from is not None:
        return _resolve_existing_window(tenant, action, budget_effective_from, budget_effective_to)
    if budget_effective_from is not None:
        return _resolve_first_window(budget_effective_from, budget_effective_to)
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={
            "error": "effective_window_required",
            "message": (
                "This tenant has never had a budget window assigned — "
                "budget_effective_from and budget_effective_to are both "
                "required to assign one."
            ),
        },
    )


def _resolve_existing_window(
    tenant: Tenant,
    action: Optional[str],
    budget_effective_from: Optional[datetime],
    budget_effective_to: Optional[datetime],
) -> tuple[datetime, Optional[datetime]]:
    # AI4IDS-2995: budget_effective_from is locked once a window is
    # on file at all — active OR lapsed. It never moves again after
    # the tenant's first assignment.
    if budget_effective_from is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "effective_from_locked",
                "message": (
                    "budget_effective_from is locked once a budget window has "
                    f"been assigned ({tenant.budget_effective_from} to "
                    f"{tenant.budget_effective_to}), whether that window is "
                    "still active or has since lapsed — omit it, or extend "
                    "budget_effective_to instead."
                ),
            },
        )
    stored_from = tenant.budget_effective_from
    window_active = tenant.budget_effective_to is not None and not is_budget_window_expired(
        tenant.budget_effective_to
    )

    if budget_effective_to is None:
        # A top-up that leaves the window lapsed would only grow a balance
        # nobody can spend until it's reopened, so it must come with (or
        # after) a new budget_effective_to. A NULL To is open-ended, not
        # lapsed (see is_budget_window_expired), so it isn't refused here.
        if action is not None and not window_active and tenant.budget_effective_to is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "error": "budget_window_expired",
                    "message": (
                        "This tenant's budget window ended on "
                        f"{as_utc_date(tenant.budget_effective_to).isoformat()} — "
                        "give a new budget_effective_to with this top-up, or "
                        "extend it first."
                    ),
                },
            )
        return stored_from, tenant.budget_effective_to

    _validate_effective_to_after_from(stored_from, budget_effective_to)
    if not window_active:
        # Reactivating/extending a LAPSED window without moving its
        # original start date — e.g. Sep 1-16 expired on Sep 17, caller
        # now sends a later budget_effective_to (Sep 20) to reopen it.
        # allocated_budget and spend are never window-scoped (see
        # revise_tenant_budget's docstring), so the tenant's remaining
        # balance carries over untouched.
        _validate_new_effective_to_not_in_past(budget_effective_to)
    return stored_from, budget_effective_to


def _resolve_first_window(
    budget_effective_from: datetime, budget_effective_to: Optional[datetime]
) -> tuple[datetime, datetime]:
    # Explicit fresh founding — only reachable when this tenant has
    # never had a window on file before.
    if budget_effective_to is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "effective_window_required",
                "message": (
                    "budget_effective_to is required when supplying a new "
                    "budget_effective_from."
                ),
            },
        )
    _validate_new_effective_from(budget_effective_from)
    _validate_effective_to_after_from(budget_effective_from, budget_effective_to)
    return budget_effective_from, budget_effective_to


def _revised_budget(
    tenant: Tenant, action: Optional[str], amount: Optional[Decimal]
) -> tuple[Decimal, Decimal]:
    """(current, new) allocated_budget for a revise_tenant_budget call."""
    current_budget = tenant.allocated_budget or Decimal("0")
    if action is None:
        # Pure window edit (e.g. reactivating a lapsed window) — the
        # schema's own _validate_action_amount_pair guarantees amount is
        # also None here, since the two are only ever given together.
        return current_budget, current_budget
    new_budget = current_budget + amount
    if new_budget > MAX_TENANT_BUDGET:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "budget_limit_exceeded",
                "message": (
                    f"Top-up would raise the budget to {new_budget}, exceeding "
                    f"the maximum allowed ({MAX_TENANT_BUDGET})"
                ),
            },
        )
    return current_budget, new_budget


async def _seed_notification_subscriptions_for_new_tenant(
    platform_core_db: Optional[AsyncSession], tenant_id: int, admin_user_id: str
) -> None:
    """One tenant_notification_subscription row per catalog notification for
    a brand-new tenant, subscribed=false, recipients=[the new tenant admin's
    own user id] — the same shape
    c6e8f0a2b4d6_seed_tenant_notification_subscriptions.py backfilled for
    every tenant that existed when that migration ran. That migration is a
    one-time backfill; nothing else seeds a tenant created after it, so
    this is that missing piece, run inline at tenant-creation time instead
    of a periodic reconciliation job.

    Best-effort, same framing as _assign_plan_to_tenant right below: this
    must never fail tenant creation, and platform_core_db is Optional on
    create_tenant (some deployments don't wire it up) — skip quietly rather
    than raise. ON CONFLICT DO NOTHING makes this safe to re-run (e.g. a
    retried request after a prior partial failure) without duplicating
    rows.
    """
    if platform_core_db is None:
        logger.warning(
            "platform_core_db not configured; skipping notification-subscription "
            "seeding for tenant %s", tenant_id,
        )
        return
    try:
        notification_ids = (
            # MONITORING rows are platform-level — no tenant, no subscription.
            # ::text so this still runs on a DB whose enum predates MONITORING
            # (an unknown enum label errors, and the except below would then
            # skip seeding every row, not just these).
            await platform_core_db.execute(text(
                "SELECT id FROM configs_notification_alert WHERE type::text <> 'MONITORING'"
            ))
        ).scalars().all()
        for notification_id in notification_ids:
            await platform_core_db.execute(
                text(
                    "INSERT INTO tenant_notification_subscription"
                    "    (notification_id, tenant_id, subscribed, recipients)"
                    " VALUES (:notification_id, :tenant_id, false, CAST(:recipients AS varchar[]))"
                    " ON CONFLICT (notification_id, tenant_id) DO NOTHING"
                ),
                {
                    "notification_id": notification_id,
                    "tenant_id": str(tenant_id),
                    "recipients": [admin_user_id],
                },
            )
        await platform_core_db.commit()
        refresh_tenant_subscriptions(tenant_id)
    except Exception as exc:
        logger.exception(
            "Seeding tenant_notification_subscription failed for tenant %s "
            "(tenant was created): %s", tenant_id, exc,
        )


async def _assign_plan_to_tenant(
    tenant_id: int, plan_id: UUID, db: AsyncSession, created_by: Optional[UUID] = None
) -> None:
    base = (settings.platform_core_url or "").rstrip("/")
    if not base:
        logger.warning("platform_core_url not set; skipping plan assignment for tenant %s", tenant_id)
        return
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            plan_r = await client.get(f"{base}/api/v1/billing/policies/{plan_id}")
            svc_r = await client.get(f"{base}/api/v1/billing/policies/{plan_id}/services")
        if plan_r.status_code != 200:
            logger.error("platform-core GET policies/%s failed: %s %s", plan_id, plan_r.status_code, plan_r.text)
            return
        plan_data: Dict[str, Any] = plan_r.json()
        allowed_services = svc_r.json() if svc_r.status_code == 200 else []
    except Exception as e:
        logger.exception("_assign_plan_to_tenant HTTP error for tenant %s: %s", tenant_id, e)
        return

    try:
        cost = plan_data.get("cost")
        row = TenantPlan(
            tenant_id=tenant_id,
            plan_id=plan_id,
            plan_name=str(plan_data.get("plan_name") or ""),
            tier=str(plan_data.get("tier") or ""),
            plan_cost=Decimal(str(cost)) if cost is not None else None,
            quota_config=plan_data.get("quota_config") or {},
            rate_limit_config=plan_data.get("rate_limit_config") or {},
            allowed_services=allowed_services if isinstance(allowed_services, list) else [],
            created_by=created_by,
        )
        db.add(row)
        await db.commit()
        logger.info("TenantPlan created for tenant_id=%s plan_id=%s", tenant_id, plan_id)
    except Exception as e:
        await db.rollback()
        logger.exception("TenantPlan DB insert failed for tenant %s: %s", tenant_id, e)


def _assert_tenant_active_for_user_deactivation(
    tenant: Tenant, payload: dict
) -> None:
    """Tenant admins may set ``is_active=False`` only while the tenant is ACTIVE."""
    if payload.get("is_active") is not False:
        return
    if tenant.status != TenantStatus.ACTIVE:
        raise ValidationError(
            message="Tenant users can only be suspended while the tenant is active.",
            code="TENANT_NOT_ACTIVE",
        )


class TenantService:
    """All tenant + tenant-user operations. Routes never touch repos directly."""

    def __init__(
        self,
        tenant_repo: TenantRepository,
        user_repo: UserRepository,
        role_service: RoleService,
        verification_repo: VerificationRepository,
        credentials_repo: CredentialsRepository,
        token_service: TokenService,
        email_client: EmailClient,
        api_key_service: Optional[APIKeyService] = None,
        refresh_token_repo: Optional[RefreshTokenRepository] = None,
        allocation_service: Optional[AllocationService] = None,
        audit: Optional[AuditLogWriter] = None,
    ) -> None:
        self._tenants = tenant_repo
        self._users = user_repo
        self._roles = role_service
        self._verifications = verification_repo
        self._credentials = credentials_repo
        self._tokens = token_service
        self._email = email_client
        self._api_keys = api_key_service
        self._refresh_tokens = refresh_token_repo
        self._allocations = allocation_service
        # Status changes are audited to ai4iplatform_core: track() before the
        # change, log() after ai4iplatform_auth is committed.
        self._audit = audit or noop_audit_writer()

    # ── Helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _sanitize_username_segment(value: str) -> str:
        """Keep only [a-zA-Z0-9_]; collapse to a single underscore-separated segment."""
        return re.sub(r"[^a-zA-Z0-9_]", "_", (value or "").strip()).strip("_") or "user"

    @classmethod
    def derive_tenant_admin_username(cls, email: str, organisation: str) -> str:
        """Build a tenant-admin username from email local part + organisation.

        Same person at different orgs (e.g. name@tarento.com vs name@irctc.com)
        gets distinct usernames: ``ambarish_ganguly_tarento`` vs ``ambarish_ganguly_irctc``.
        """
        local = cls._sanitize_username_segment(email.split("@", 1)[0])
        org = cls._sanitize_username_segment(organisation)
        if len(local) < 3:
            local = f"{local}_user"[:50]
        base = f"{local}_{org}"
        if len(base) < 3:
            base = "tenant_admin"
        return base[:USERNAME_MAX_LENGTH]

    async def _allocate_unique_username(self, base: str) -> str:
        """Return ``base`` or ``base_2``, ``base_3`` if the username is taken."""
        return await allocate_unique_username(
            self._users.list_usernames_in_collision_family, base
        )

    async def is_system_admin(self, user: User) -> bool:
        roles = await self._roles.get_user_roles(user.id)
        return RoleName.ADMIN.value in roles or RoleName.MODERATOR.value in roles

    async def _deny_moderator(self, user: User) -> None:
        """Raise 403 if the caller is a Moderator. Use after enforce_scope on tenant-user operations."""
        roles = await self._roles.get_user_roles(user.id)
        if RoleName.MODERATOR.value in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Moderators cannot perform this action.",
                },
            )

    async def _assert_can_reveal_pii(self, user: User) -> None:
        """Gate unmasked-PII reads to the roles that can actually edit a tenant.

        Reading (masked) is available to anyone with tenant.read scope, but
        cleartext contact details are only needed by the Edit forms, which are
        limited to ADMIN and TENANT ADMIN. This excludes moderators and plain
        tenant users even when they hold read scope, so ``?unmask=true`` cannot
        be used to harvest cleartext PII. Callers must still pass
        ``enforce_scope`` first (a TENANT ADMIN is thereby limited to their own
        tenant; an ADMIN passes scope for any tenant).
        """
        roles = await self._roles.get_user_roles(user.id)
        if RoleName.ADMIN.value in roles or RoleName.TENANT_ADMIN.value in roles:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_PERMISSIONS",
                "message": "You do not have permission to view unmasked contact details.",
            },
        )

    async def _assert_not_last_tenant_admin(
        self, target: User, tenant: Tenant, *, action: str = "delete user"
    ) -> None:
        """Raise 422 if the target is the sole active TENANT ADMIN for their tenant.

        Prevents a tenant from becoming unmanageable by blocking deletion of
        the last admin. The check is on the target (not the caller) so it covers
        both self-deletion and an admin deleting another tenant admin.
        """
        roles = await self._roles.get_user_roles(target.id)
        if RoleName.TENANT_ADMIN.value not in roles:
            return
        # Serialize concurrent last-admin checks within the same tenant.
        await self._tenants._db.execute(
            text("SELECT pg_advisory_xact_lock(:tid)"), {"tid": tenant.id}
        )
        count = await self._roles.count_tenant_admins_in_tenant(tenant.id)
        if count <= 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "LAST_TENANT_ADMIN",
                    "message": (
                        f"Cannot {action}: {tenant.name} must retain at least one active Tenant Admin."
                    ),
                },
            )

    async def _assert_not_last_platform_admin(self, target: User, tenant: Tenant, *, action: str) -> None:
        """Raise 422 if the target is the sole active ADMIN (platform admin) in the Default Organization.

        Only applies within the Default Organization — that's the only tenant
        the ADMIN role is granted in. Mirrors ``_assert_not_last_tenant_admin``,
        but the check is skipped entirely for other tenants.
        """
        if not is_default_tenant(tenant):
            return
        if not target.is_active:
            # Already inactive — removing them doesn't change the active-admin
            # count, so this can't be the action that drops it to zero.
            return
        roles = await self._roles.get_user_roles(target.id)
        if RoleName.ADMIN.value not in roles:
            return
        # Serialize concurrent last-admin checks within the same tenant.
        await self._tenants._db.execute(
            text("SELECT pg_advisory_xact_lock(:tid)"), {"tid": tenant.id}
        )
        count = await self._roles.count_admins_in_tenant(tenant.id)
        if count <= 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "LAST_PLATFORM_ADMIN",
                    "message": (
                        f"Cannot {action} the only Admin in the Default Organization. "
                        "Promote another user to Admin first."
                    ),
                },
            )

    async def _assert_tenant_admin_demotable(self, target: User, tenant: Tenant) -> None:
        """Block removing TENANT ADMIN from the tenant's last admin or its contact.

        Same invariant ``delete_tenant_user`` enforces, plus the contact: "Change
        contact" only accepts an Institution Admin, so the contact must stay one.
        """
        roles = await self._roles.get_user_roles(target.id)
        if RoleName.TENANT_ADMIN.value not in roles:
            return
        if (target.email or "").lower().strip() == (tenant.email or "").lower().strip():
            raise AppError(
                message=(
                    "This Tenant Admin is the institution's contact. "
                    "Change the institution's contact before changing their role."
                ),
                code="CONTACT_ROLE_LOCKED",
                status_code=409,
            )
        if not target.is_active:
            # Inactive admins aren't counted, so demoting one can't drop the
            # active-admin count (mirrors _assert_not_last_platform_admin).
            return
        await self._assert_not_last_tenant_admin(
            target, tenant, action="remove the Tenant Admin role"
        )

    async def _set_tenant_user_role(
        self,
        user_id: UUID,
        role: TenantUserRole | RoleName | str,
        *,
        created_by: Optional[UUID] = None,
    ) -> bool:
        """Replace the user's tenant role with ``role``; flush only, caller commits.

        ``RoleService.assign_role`` is additive, so any other tenant-assignable
        role the user holds is removed. Roles outside ``TenantUserRole`` (e.g.
        USAGE VIEWER granted elsewhere) are left untouched. Returns True when
        the user's roles actually changed.
        """
        target = role.value if isinstance(role, TenantUserRole) else role_name_to_str(role)
        tenant_roles = {r.value for r in TenantUserRole}
        current = await self._roles.get_user_roles(user_id)
        changed = target not in current
        await self._roles.assign_role(user_id, target, commit=False, created_by=created_by)
        for existing in current:
            if existing in tenant_roles and existing != target:
                await self._roles.remove_role(user_id, existing, commit=False)
                changed = True
        return changed

    async def build_tenant_user_response(
        self, user: User, *, unmask_phone: bool = False
    ) -> dict:
        # Delegate to the batched builder so the payload shape is defined in
        # one place; the roles lookup handles a one-element list at no extra
        # cost.
        responses = await self.build_tenant_user_responses(
            [user], unmask_phone=unmask_phone
        )
        return responses[0]

    async def build_tenant_user_responses(
        self, users: list[User], *, unmask_phone: bool = False
    ) -> list[dict]:
        """Build list responses with a single batched role lookup.

        ``unmask_phone=True`` returns each user's phone number in cleartext so
        the Edit Tenant User form can pre-fill an editable value; the email is
        always masked (it is non-editable for tenant users).
        """
        if not users:
            return []
        user_ids = [u.id for u in users]
        roles_by_user = await self._roles.get_roles_for_users(user_ids)
        responses: list[dict] = []
        for user in users:
            # role = self.resolve_tenant_user_role(roles_by_user.get(user.id, []))
            base = to_response(user, UserListResponse)
            responses.append(
                mask_pii_in_dict(
                    TenantUserResponse(
                        **base,
                        roles=roles_by_user.get(user.id, []),
                        is_tenant_active=user.is_tenant_active,
                        is_activated=user.is_activated(),
                    ).model_dump(mode="json", by_alias=True),
                    mask_phones=not unmask_phone,
                )
            )
        return responses

    async def provision_user(
        self,
        email: str,
        username: str,
        full_name: Optional[str] = None,
        phone_number: Optional[str] = None,
        tenant_id: Optional[int | str] = None,
        creation_type: CreationType | str = CreationType.TENANT,
        role_name: str = RoleName.USER,
        background_tasks: Optional[BackgroundTasks] = None,
        email_kind: Literal["setup", "verify", "none"] = "setup",
        created_by: Optional[UUID] = None,
    ) -> tuple[str, str]:
        """Create an inactive user without credentials.

        Returns (user_id_str, token) where token is a setup or verify JWT.

        ``email_kind`` selects the onboarding email:
        - ``setup``: welcome + set-password link (new tenant admins and invited users)
        - ``verify``: verify-email link (/auth/register self-signup only)
        - ``none``: no email

        ``created_by`` is the acting admin's id — both current callers
        (create_tenant's own first-admin provisioning, create_tenant_user)
        are admin-triggered and always have one; left None only for a
        hypothetical future self-service caller with no admin actor.

        ``creation_type`` defaults to TENANT and an unknown value raises
        ``ValueError`` instead of falling back to DEFAULT: DEFAULT marks the
        user as self-registered, which locks them to the USER role.
        """
        creation = CreationType(creation_type)
        if await self._users.email_exists(email):
            raise DuplicateEntityError("User", "email")
        if await self._users.get_by_username(username):
            raise DuplicateEntityError("User", "username")

        parsed_tenant_id = await resolve_tenant_id(tenant_id, self._tenants)

        user = User(
            email=email,
            username=username,
            full_name=full_name,
            phone_number=phone_number,
            tenant_id=parsed_tenant_id,
            is_active=False,
            creation_type=creation,
            created_by=created_by,
        )
        await self._users.create(user)

        try:
            await self._roles.assign_role(user.id, role_name, created_by=created_by)
        except EntityNotFoundError:
            logger.warning("Role %r not found, skipping role assignment.", role_name)

        user_id_str = str(user.id)
        expires_at = setup_token_expires_at()

        if email_kind == "verify":
            token = self._tokens.create_verify_token(user_id=user_id_str, email=email)
            await persist_token_verification(
                self._verifications, token, user.id, expires_at
            )
            await self._users.commit()
            logger.info("User provisioned (verify email): %s (id=%s)", email, user.id)
            enqueue_email(
                background_tasks,
                self._email,
                lambda: render_verify_email(user, token),
            )
            return user_id_str, token

        token = self._tokens.create_setup_token(user_id=user_id_str, email=email)
        await persist_token_verification(
            self._verifications, token, user.id, expires_at
        )
        await self._users.commit()

        logger.info("User provisioned (no credentials): %s (id=%s)", email, user.id)
        if email_kind == "setup":
            enqueue_email(
                background_tasks,
                self._email,
                lambda: render_setup_link(user, token),
            )
        return user_id_str, token

    async def enforce_scope(self, user: User, target_tenant_id: int) -> None:
        """Allow system admins; otherwise tenant must equal caller's tenant."""
        if await self.is_system_admin(user):
            return
        if user.tenant_id is None or user.tenant_id != target_tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "TENANT_FORBIDDEN",
                    "message": "Cannot access a tenant you do not belong to.",
                },
            )

    async def _load_tenant_or_404(self, tenant_id: int) -> Tenant:
        tenant = await self._tenants.get_by_id(tenant_id)
        if not tenant:
            raise EntityNotFoundError(f"Tenant {tenant_id}")
        return tenant

    async def _load_tenant_for_update_or_404(self, tenant_id: int) -> Tenant:
        """Lock tenant row for the current transaction (see ``_require_tenant_active_for_user_creation``)."""
        tenant = await self._tenants.get_by_id_for_update(tenant_id)
        if not tenant:
            raise EntityNotFoundError(f"Tenant {tenant_id}")
        return tenant

    @staticmethod
    def _assert_tenant_active_for_user_creation(tenant: Tenant) -> None:
        if tenant.status != TenantStatus.ACTIVE:
            raise ValidationError(
                message="Tenant users can only be added when the tenant is active.",
                code="TENANT_NOT_ACTIVE",
            )

    async def _load_tenant_user_or_404(self, tenant_id: int, user_id: UUID) -> User:
        target = await self._users.get_by_id(user_id)
        if not target:
            raise EntityNotFoundError(f"User {user_id}")
        if target.tenant_id != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "USER_NOT_IN_TENANT", "message": "User does not belong to this tenant."},
            )
        return target

    # ── Tenant CRUD ──────────────────────────────────────────────────────

    async def create_tenant(
        self,
        body: TenantCreate,
        current_user: User,
        background_tasks: BackgroundTasks,
        platform_core_db: Optional[AsyncSession] = None,
    ) -> Tenant:
        """Create a tenant and auto-provision its first admin user.

        Atomic: tenant + user + verification token share the same DB session,
        so if user provisioning fails (duplicate email/username) the tenant
        insert is also rolled back.

        Tenant starts PENDING. The contact admin receives one welcome/set-password email.
        Tenant becomes ACTIVE only after they set a password (see AuthService.set_password_with_token).

        budget_effective_from/_to are optional (both omitted = no window
        assigned yet), but if given, both are required together and
        validated the same way revise_tenant_budget validates a fresh
        window — 422 effective_window_required if only one is given, 422
        budget_effective_from_invalid/budget_effective_to_invalid for a
        backdated From or an inverted/same-day window.
        """
        if await self._tenants.get_by_email(body.email):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "DUPLICATE_TENANT_EMAIL", "message": "A tenant with this email already exists."},
            )
        if await self._tenants.get_by_organisation(body.organisation):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "DUPLICATE_TENANT_ORGANISATION", "message": "A tenant with this organisation name already exists."},
            )
        if body.allocated_budget is not None and body.allocated_budget < 0:
            raise ValidationError(
                message="allocated_budget must not be negative.",
                code="INVALID_BUDGET",
            )
        # Same validation revise_tenant_budget applies when a tenant has no
        # window yet — these columns were inert display data before
        # create_api_key/validate started enforcing them (see
        # is_budget_window_expired's callers), so an unvalidated window set
        # here could create a tenant that's already dead on arrival (an
        # already-past budget_effective_to 422s every create_api_key call
        # with BUDGET_EXPIRED and no obvious cause) or inverted (To before
        # From). Both omitted is fine (no window assigned yet, same as
        # always); giving only one is rejected the same way
        # revise_tenant_budget rejects a partial window with nothing on
        # file to fall back to — reuses that endpoint's own
        # effective_window_required/budget_effective_*_invalid codes so a
        # client sees identical errors for the identical violation
        # regardless of which endpoint it came from.
        if (body.budget_effective_from is None) != (body.budget_effective_to is None):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "error": "effective_window_required",
                    "message": (
                        "budget_effective_from and budget_effective_to must be given "
                        "together, or both omitted."
                    ),
                },
            )
        if body.budget_effective_from is not None and body.budget_effective_to is not None:
            _validate_new_effective_from(body.budget_effective_from)
            _validate_effective_to_after_from(body.budget_effective_from, body.budget_effective_to)
        if body.tier_id is not None:
            # Same lookup assign_tenant_tier uses — without it, a tenant
            # created with an unknown/inactive tier id would pass
            # create_api_key's NO_ACTIVE_TIER gate (which only checks
            # tenants.tier_id is non-null) and have that id baked into every
            # key's cache payload and emitted downstream as X-Tier-ID.
            if platform_core_db is None:
                raise ValidationError(
                    message="tier_id cannot be verified: platform-core DB is not configured.",
                    code="PLATFORM_CORE_DB_NOT_CONFIGURED",
                )
            tier_row = (
                await platform_core_db.execute(
                    text("SELECT id FROM tiers WHERE id = :tid AND status = 'ACTIVE'"),
                    {"tid": body.tier_id},
                )
            ).first()
            if tier_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "TIER_NOT_FOUND", "message": f"Tier '{body.tier_id}' not found."},
                )

        tenant = Tenant(
            name=body.contact_name,
            organisation=body.organisation,
            email=body.email,
            phone_number=body.phone_number,
            status=TenantStatus.PENDING,
            created_by=current_user.id,
            tier_id=body.tier_id,
            allocated_budget=body.allocated_budget,
            budget_effective_from=body.budget_effective_from,
            budget_effective_to=body.budget_effective_to,
        )
        await self._tenants.create(tenant)  # flush only — tenant_id now populated

        admin_username = await self._allocate_unique_username(
            self.derive_tenant_admin_username(body.email, body.organisation)
        )
        admin_user_id, _setup_token = await self.provision_user(
            email=body.email,
            username=admin_username,
            full_name=body.contact_name,
            phone_number=body.phone_number,
            tenant_id=str(tenant.id),
            creation_type="tenant",
            role_name=RoleName.TENANT_ADMIN,
            background_tasks=background_tasks,
            email_kind="setup",
            created_by=current_user.id,
        )

        # provision_user committed; refresh to surface server-side defaults.
        await self._tenants.refresh(tenant)
        tenant_name_cache.set_name(tenant.id, tenant.organisation)

        await _seed_notification_subscriptions_for_new_tenant(
            platform_core_db, tenant.id, admin_user_id
        )

        if body.plan_id:
            try:
                await _assign_plan_to_tenant(
                    tenant.id, body.plan_id, self._tenants._db, created_by=current_user.id
                )
            except Exception as e:
                logger.exception("Plan assignment after tenant creation failed (tenant was created): %s", e)

        return tenant

    async def list_tenants(
        self,
        current_user: User,
        offset: int,
        limit: int,
        status_filter: Optional[TenantStatus],
        *,
        is_admin: bool = False,
        is_moderator: bool = False,
    ) -> list[Tenant]:
        if not (is_admin or is_moderator):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators and moderators can list all tenants.",
                },
            )
        return await self._tenants.list_all(offset=offset, limit=limit, status=status_filter)

    async def get_tenant(
        self, current_user: User, tenant_id: int, *, unmask: bool = False, is_admin: bool = False
    ) -> Tenant:
        if not is_admin:
            await self.enforce_scope(current_user, tenant_id)
        if unmask:
            await self._assert_can_reveal_pii(current_user)
        return await self._load_tenant_or_404(tenant_id)

    @staticmethod
    async def resolve_tier_name(
        tier_id: Optional[UUID], platform_core_db: Optional[AsyncSession]
    ) -> Optional[str]:
        """Name of ``tier_id`` from platform-core's ``tiers`` table (no
        cross-DB FK is possible). None only when no tier is assigned. Fails
        soft — unlike list_tenant_tiers — so the GET keeps working: a tier
        that is assigned but cannot be resolved (platform-core down or
        unconfigured, or no matching tiers row) comes back as
        UNKNOWN_TIER_NAME, which the client shows as-is, so it never reads
        as "no tier assigned"."""
        if tier_id is None:
            return None
        if platform_core_db is None:
            logger.warning("tier_name not resolved for tier %s: platform-core DB is not configured", tier_id)
            return UNKNOWN_TIER_NAME
        try:
            row = (
                await platform_core_db.execute(text("SELECT name FROM tiers WHERE id = :tid"), {"tid": tier_id})
            ).first()
        except Exception:
            logger.exception("tier_name lookup failed for tier %s", tier_id)
            return UNKNOWN_TIER_NAME
        if row is None:
            logger.warning("tier_name not resolved for tier %s: no matching tiers row", tier_id)
            return UNKNOWN_TIER_NAME
        return row.name

    @staticmethod
    async def resolve_tier_limits(
        tier_id: Optional[UUID], platform_core_db: Optional[AsyncSession]
    ) -> Optional[dict]:
        """Rate limit and per-task-type monthly quotas of ``tier_id``, read
        live from platform-core so a tier edit or reassignment shows up on
        the next GET. Quotas are listed in task-type catalogue order.
        ``monthly_quota`` is the one in effect now; an edit waiting for the
        1st-of-month promotion is returned as ``pending_monthly_quota``, which
        is None when nothing is scheduled or it equals ``monthly_quota``.
        Fails soft like resolve_tier_name: None when no tier is
        assigned or the tier can't be read — in that last case tier_name is
        already UNKNOWN_TIER_NAME, so the client can tell the two apart."""
        if tier_id is None or platform_core_db is None:
            return None
        try:
            tier = (
                await platform_core_db.execute(text("SELECT rate_limit FROM tiers WHERE id = :tid"), {"tid": tier_id})
            ).first()
            if tier is None:
                return None
            quotas = (
                await platform_core_db.execute(
                    text(
                        "SELECT it.name AS task_type, it.unit, tq.monthly_quota, tq.pending_monthly_quota "
                        "FROM tier_quotas tq JOIN inference_types it ON it.id = tq.inference_type_id "
                        "WHERE tq.tier_id = :tid ORDER BY it.id"
                    ),
                    {"tid": tier_id},
                )
            ).all()
        except Exception:
            logger.exception("tier_limits lookup failed for tier %s", tier_id)
            return None
        return {
            "rate_limit": tier.rate_limit,
            "quotas": [
                {
                    "task_type": q.task_type,
                    "unit": q.unit,
                    "monthly_quota": q.monthly_quota,
                    # platform-core stores the submitted limit on every tier save,
                    # even an unchanged one, so equal means nothing is scheduled.
                    "pending_monthly_quota": (
                        None if q.pending_monthly_quota == q.monthly_quota else q.pending_monthly_quota
                    ),
                }
                for q in quotas
            ],
        }

    async def resolve_contact_user_id(self, tenant: Tenant) -> Optional[UUID]:
        """Id of the tenant's current contact: the active Institution Admin of
        this tenant whose email matches ``tenant.email``. Lets the "Change
        contact" dropdown hide the current contact. None when no such user."""
        if not tenant.email:
            return None
        user = await self._users.get_by_email(tenant.email)
        if user is None or not await self._is_institution_admin(user, tenant.id):
            return None
        return user.id

    @staticmethod
    def build_tenant_response(tenant: Tenant, *, unmask: bool = False) -> dict:
        """Shape a tenant into its API dict, applying the PII-masking policy.

        Default (list/view): email and phone are masked. With ``unmask`` (Edit
        Tenant form): the phone is revealed; the contact email always stays
        masked. While the tenant is PENDING, both stay masked even with
        ``unmask``.
        """
        data = to_response(tenant, TenantResponse)
        if unmask and tenant.status != TenantStatus.PENDING:
            return mask_pii_in_dict(data, mask_emails=True, mask_phones=False)
        return mask_pii_in_dict(data)

    @staticmethod
    def _prepare_tenant_update_payload(body: TenantUpdate) -> dict:
        """Shape the incoming PATCH body into the tenant-column update dict.

        Drops a masked email/phone a client echoed back unchanged (responses
        return masked PII, so an unmodified value must never overwrite the
        stored plaintext), removes ``status`` (that goes through PATCH
        /status to keep authorization split clean), and renames the
        frontend-aligned ``contact_name`` to the model's ``name`` column.
        """
        data = body.model_dump(exclude_unset=True)
        data = drop_masked_pii(data)
        data.pop("status", None)
        if "contact_name" in data:
            data["name"] = data.pop("contact_name")
        return data

    async def _assert_organisation_available(self, data: dict, tenant_id: int) -> None:
        if "organisation" not in data:
            return
        existing = await self._tenants.get_by_organisation(data["organisation"])
        if existing and existing.id != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "DUPLICATE_TENANT_ORGANISATION",
                    "message": "A tenant with this organisation name already exists.",
                },
            )

    async def _is_institution_admin(self, user: User, tenant_id: int) -> bool:
        # Deactivated admins don't count — contact mail must reach a live account.
        if user.tenant_id != tenant_id or not user.is_active:
            return False
        roles = await self._roles.get_user_roles(user.id)
        return RoleName.TENANT_ADMIN.value in roles

    async def _resolve_pending_email_admin(
        self, tenant: Tenant, data: dict
    ) -> tuple[str, str, Optional[User]]:
        """Determine whether this update is a PENDING-tenant email change and,
        if so, load + validate the admin user that must be re-aligned.

        Returns (old_email, new_email, admin) — admin is None unless this is
        a pending-tenant email change, in which case it's guaranteed non-None
        (a missing admin raises rather than returning None) so the caller can
        use ``admin is not None`` as the single signal for "reissue needed".
        """
        old_email = (tenant.email or "").lower().strip()
        new_email_raw = data.get("email")
        new_email = (new_email_raw or "").lower().strip() if new_email_raw else ""
        email_changed = bool(new_email) and new_email != old_email
        if not (email_changed and tenant.status == TenantStatus.PENDING):
            return old_email, new_email, None

        # Look up the admin user BEFORE the email-uniqueness check below, so
        # that check can be admin-aware (a user row whose id matches the
        # admin we're about to re-align is not a real collision).
        admin = await self._users.get_by_email(old_email)
        if admin is None or admin.tenant_id != tenant.id:
            # No admin to re-issue against → fail loudly. Otherwise the
            # tenant.email would change while the original activation link
            # (bound to whichever user actually exists) stays live, which
            # is the inconsistency this flow exists to prevent.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "TENANT_ADMIN_NOT_FOUND",
                    "message": (
                        "Cannot update tenant email: the tenant's admin "
                        "user could not be located, so the existing "
                        "activation link cannot be invalidated."
                    ),
                },
            )
        return old_email, new_email, admin

    async def _resolve_new_contact(self, tenant: Tenant, contact_user_id: UUID) -> User:
        """The Institution Admin chosen by "Change contact". The
        tenant must be ACTIVE, and the user an active, set-up Institution
        Admin of it who is not already its contact; the change then applies
        immediately (they are already verified, so no email is sent)."""
        assert_tenant_email_editable(tenant)
        if tenant.status == TenantStatus.PENDING:
            # Activation fires when the contact sets their password; a picked
            # admin may already have one, leaving the tenant PENDING for good.
            # A PENDING tenant corrects its contact by email instead.
            raise AppError(
                message=(
                    "The contact can't be changed until the institution is active. "
                    "Correct the contact email instead."
                ),
                code="TENANT_EMAIL_EDIT_NOT_ALLOWED",
                status_code=409,
            )
        user = await self._users.get_by_id(contact_user_id)
        if user is None or not await self._is_institution_admin(user, tenant.id):
            raise AppError(
                message="The new contact must be an active Institution Admin of this institution.",
                code="CONTACT_NOT_INSTITUTION_ADMIN",
                status_code=409,
            )
        if await self._credentials.get_by_user_id(user.id) is None:
            raise AppError(
                message="The new contact has not finished setting up their account.",
                code="CONTACT_NOT_VERIFIED",
                status_code=409,
            )
        if (user.email or "").lower().strip() == (tenant.email or "").lower().strip():
            raise AppError(
                message="This Institution Admin is already the institution's contact.",
                code="CONTACT_ALREADY_CURRENT",
                status_code=409,
            )
        return user

    @staticmethod
    def _assert_typed_email_allowed(tenant: Tenant, old_email: str, new_email: str) -> None:
        """A typed email may only correct a PENDING tenant's contact; any
        other tenant changes its contact via ``contact_user_id``."""
        if not new_email or new_email == old_email or tenant.status == TenantStatus.PENDING:
            return
        raise AppError(
            message=(
                "The contact email can't be edited directly. Use Change contact "
                "to pick an Institution Admin of this institution."
            ),
            code="TENANT_EMAIL_EDIT_NOT_ALLOWED",
            status_code=409,
        )

    async def update_tenant(
        self,
        current_user: User,
        tenant_id: int,
        body: TenantUpdate,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> tuple[Tenant, bool]:
        """Patch a tenant's editable fields. Returns ``(tenant, link_sent)``.

        When the tenant is ``PENDING`` and the email changes, the
        auto-provisioned admin user's email is updated to match, their
        outstanding SETUP tokens are deactivated, and a fresh activation
        email is enqueued to the new address.

        Any other tenant changes its contact only via ``contact_user_id``
        (an existing, set-up Institution Admin), applied immediately with no
        email; a typed email change is refused. Contact changes are refused
        while PENDING/SUSPENDED/DEACTIVATED and for the Default Organisation.

        Transactional contract: every write — tenant column update, admin's
        ``users.email``, token deactivation, new ``token_verification`` row
        — flushes against the SAME ``AsyncSession`` and is committed once
        at the end. Any pre-commit failure (409 on duplicate email, admin
        not found, helper raise) aborts the whole change. Emails are
        enqueued **after** commit, so a rolled-back transaction can never
        leak a delivered email whose token no longer exists.
        """
        # TENANT ADMIN now holds tenant.update (perm 42), which the gateway
        # shares between this profile endpoint and the status endpoint. Without
        # a scope check a Tenant Admin could PATCH any tenant by id; restrict
        # non-admins to their own tenant (system admins pass through).
        await self.enforce_scope(current_user, tenant_id)
        tenant = await self._load_tenant_or_404(tenant_id)
        data = self._prepare_tenant_update_payload(body)
        if "organisation" in data and data["organisation"].strip().casefold() != tenant.organisation.strip().casefold():
            # The Default Organisation guards (status, TENANT ADMIN) key off
            # this name — renaming it would silently disable all of them.
            # Compare against the stored value (not just presence) so the
            # Edit Tenant form, which always echoes organisation back, can
            # still save unrelated field changes.
            assert_default_tenant_not_targeted(
                tenant,
                message="The Default Organisation cannot be renamed.",
            )

        # ── Pre-validation. Every failure-prone check runs BEFORE any write,
        # so the tenant.email change is never committed without the matching
        # admin-email update + token invalidation.
        await self._assert_organisation_available(data, tenant_id)
        contact_user_id = data.pop("contact_user_id", None)
        if contact_user_id is not None:
            # "Change contact": the picked admin's email and name replace any
            # the client echoed back, so both always belong to the same person.
            contact = await self._resolve_new_contact(tenant, contact_user_id)
            data["email"] = contact.email
            if (contact.full_name or "").strip():
                data["name"] = contact.full_name.strip()
            old_email, new_email, admin = "", "", None
        else:
            old_email, new_email, admin = await self._resolve_pending_email_admin(tenant, data)
            self._assert_typed_email_allowed(tenant, old_email, new_email)
        if "email" in data:
            await assert_email_available(self._tenants, self._users, data["email"], tenant_id, admin)

        # ── Stage writes against the open session (flush only, no commit).
        data["updated_by"] = current_user.id
        await self._tenants.update(tenant, data)

        new_setup_token: Optional[str] = None
        if admin is not None:
            # Aligns admin's email with the tenant's, then delegates the
            # SETUP-token deactivation + new token mint to the shared helper
            # (same path used by AuthService.resend_setup_link, so the
            # token-type scoping and credentials guard stay in lockstep).
            admin.email = new_email
            new_setup_token = await reissue_setup_token(
                admin,
                credentials_repo=self._credentials,
                verifications_repo=self._verifications,
                token_service=self._tokens,
                background_tasks=background_tasks,
            )

        # ── Single atomic commit + refresh.
        await self._tenants.commit()
        await self._tenants.refresh(tenant)
        if "organisation" in data:
            tenant_name_cache.set_name(tenant.id, tenant.organisation)

        # ── Email enqueue happens AFTER the commit so a rolled-back tx can't
        # leak a delivered email whose token row was never persisted.
        if admin is not None and new_setup_token is not None:
            logger.info(
                "Re-issued tenant activation link for tenant %s: %s → %s",
                tenant.id, old_email, new_email,
            )
            enqueue_email(
                background_tasks,
                self._email,
                lambda: render_setup_link(admin, new_setup_token),
            )
        return tenant, new_setup_token is not None

    async def update_tenant_status(
        self,
        current_user: User,
        tenant_id: int,
        body: TenantStatusUpdate,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> Tenant:
        roles = await self._roles.get_user_roles(current_user.id)
        if RoleName.ADMIN.value not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators can change tenant status.",
                },
            )
        assert_status_reason(body.status, body.reason)
        tenant = await self._load_tenant_for_update_or_404(tenant_id)
        if body.status != TenantStatus.ACTIVE:
            assert_default_tenant_not_targeted(
                tenant,
                message="The Default Organisation cannot be suspended or deactivated.",
            )
        assert_valid_tenant_status_transition(tenant.status, body.status)
        await sync_tenant_users_for_status(
            self._users, tenant_id, body.status, updated_by=current_user.id
        )
        # Audit: old values are read before the change; the row is written
        # after the commit, in the background (not awaited).
        trace = await self._audit.track(
            self._tenants._db, AuditEntity.TENANT, tenant_id, TENANT_STATUS_AUDIT_PROPERTIES
        )
        old_status = tenant.status
        # Every status change carries a reason (assert_status_reason), which
        # replaces the previous one; earlier reasons stay in the audit rows.
        await self._tenants.update(
            tenant,
            {
                "status": body.status,
                "reason": body.reason,
                "updated_by": current_user.id,
            },
        )
        await self._tenants.save_and_refresh(tenant)
        self._audit.log(
            trace,
            AuditAction.STATUS_CHANGE,
            tenant_status_template(old_status, body.status),
            {"status": body.status, "reason": body.reason},
            performed_by=current_user.id,
        )
        if self._api_keys is not None:
            if body.status == TenantStatus.SUSPENDED:
                # Keep is_active=True (Inactive): same key auto-resumes on reactivation.
                await self._api_keys.evict_keys_for_tenant(tenant_id)
            elif body.status == TenantStatus.DEACTIVATED:
                # Permanent revoke (is_active=False): reactivation requires a new key.
                await self._api_keys.revoke_keys_for_tenant(tenant_id)
            elif body.status == TenantStatus.ACTIVE:
                # Repopulates Redis only for keys that are still is_active=True.
                await self._api_keys.refresh_keys_cache_for_tenant(tenant_id)
        return tenant

    async def get_tenant_plan(self, tenant_id: int) -> dict:
        result = await self._tenants._db.execute(
            select(TenantPlan, Tenant)
            .join(Tenant, Tenant.id == TenantPlan.tenant_id)
            .where(TenantPlan.tenant_id == tenant_id)
            .order_by(TenantPlan.assigned_at.desc())
            .limit(1)
        )
        row = result.first()
        if not row:
            raise EntityNotFoundError(f"Plan for tenant {tenant_id}")
        plan, tenant = row
        return {
            "tenant_id": str(tenant_id),
            "tenant_name": tenant.name,
            "plan_id": str(plan.plan_id),
            "plan_name": plan.plan_name,
            "tier": plan.tier,
            "plan_cost": float(plan.plan_cost) if plan.plan_cost is not None else None,
            "quota_config": plan.quota_config or {},
            "rate_limit_config": plan.rate_limit_config or {},
            "allowed_services": plan.allowed_services or [],
        }

    # ── Tenant tier / budget ─────────────────────────────────────────────
    # Replaces the old platform-core-service pay-per-use endpoints
    # (POST/PATCH /pay-per-use/tenant/tier[, /reassign], PATCH
    # /pay-per-use/tenant/budget): tier and budget now live directly on
    # tenants.tier_id / tenants.allocated_budget, so these operate on the
    # local Tenant row with no cross-DB PPU-assignment bookkeeping and no
    # HTTP round trip to another service.

    async def assign_tenant_tier(
        self,
        current_user: User,
        tenant_id: int,
        tier_id_str: str,
        platform_core_db: Optional[AsyncSession],
    ) -> Tenant:
        """Assign (or reassign) a tenant's tier — PATCH /auth/tenants/{id}/tier.

        Restricted to ADMIN: this changes what a tenant is billed against,
        the same trust level as PATCH /auth/tenants/{id}/budget.

        409 TENANT_ALREADY_ON_TIER is raised whenever tenants.tier_id already
        matches the requested tier. tenants.tier_id is now the SOLE source of
        truth for a tenant's active tier (create_api_key's NO_ACTIVE_TIER gate
        already reads only this column, not a separate assignment table) — so
        this is a single atomic write with no second table to fall out of
        sync with. Previously this also write-through'd to platform-core's
        ppu_tenant_tier_assignments (dropped by AI4IDS-2923; see
        _sync_ppu_wallet_and_exhaustion for the equivalent fix on the budget
        side) and had to distinguish a genuine no-op from a partial failure
        between the two writes — that whole class of problem no longer exists
        with only one write to make.
        """
        roles = await self._roles.get_user_roles(current_user.id)
        if RoleName.ADMIN.value not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators can assign a tenant's tier.",
                },
            )
        try:
            tier_uuid = UUID(tier_id_str)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_TIER_ID", "message": "tier_id must be a valid UUID."},
            )

        tenant = await self._load_tenant_for_update_or_404(tenant_id)

        if platform_core_db is None:
            raise ValidationError(
                message="Tier assignment cannot be verified: platform-core DB is not configured.",
                code="PLATFORM_CORE_DB_NOT_CONFIGURED",
            )
        row = (
            await platform_core_db.execute(
                text("SELECT id, name FROM tiers WHERE id = :tid AND status = 'ACTIVE'"),
                {"tid": tier_uuid},
            )
        ).first()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "TIER_NOT_FOUND", "message": f"Tier '{tier_id_str}' not found."},
            )

        if tenant.tier_id == tier_uuid:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "TENANT_ALREADY_ON_TIER",
                    "message": f"Tenant '{tenant_id}' is already on tier '{row.name}'.",
                },
            )
        old_tier_id = tenant.tier_id
        await self._tenants.update(
            tenant, {"tier_id": tier_uuid, "updated_by": current_user.id}
        )
        await self._tenants.save_and_refresh(tenant)

        publish_tier_event(old_tier_id, tier_uuid, row.name, tenant_id, revised_at=tenant.updated_at)

        if self._api_keys is not None:
            # Quota is tier-scoped: flags earned under the old tier would
            # otherwise keep 429'ing requests under the new one until the
            # monthly cron. Cached tier_id also has to be force-written —
            # every other cache writer preserves the existing value instead
            # of recomputing it (see _preserved_tier_id), since a tier
            # reassignment is the one case that legitimately changes it for
            # already-issued keys.
            await self._api_keys.clear_quota_flags_for_tenant(tenant_id)
            await self._api_keys.set_tier_id_for_tenant(tenant_id, str(tier_uuid))
        return tenant

    async def unassign_tenant_tier(
        self, current_user: User, tenant_id: int
    ) -> tuple[Tenant, Optional[UUID]]:
        """Remove a tenant's tier — DELETE /auth/tenants/{id}/tier.

        Same ADMIN-only rule as assign_tenant_tier. Returns (tenant,
        previous_tier_id); previous_tier_id is None when the tenant was
        already unassigned, which is a 200 no-op rather than a 409 — the
        caller's desired end state already holds.

        Clearing tenants.tier_id alone is not enough: every already-issued
        key carries its own cached tier_id (see
        APIKeyService._preserved_tier_id), so it would keep being served —
        and billed — under the old tier. mark_tier_unassigned_for_tenant
        rewrites that cached value on every key that carries one, and
        /auth/validate then rejects those keys with NO_ACTIVE_TIER. Keys with
        no cached tier_id at all (legacy pre-tier keys) are left untouched
        and keep being served. It runs on the no-op path too, so a retry
        repairs a previous call whose DB write committed but whose cache
        write failed — without touching a never-tiered tenant's legacy keys.
        """
        roles = await self._roles.get_user_roles(current_user.id)
        if RoleName.ADMIN.value not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators can remove a tenant's tier.",
                },
            )

        tenant = await self._load_tenant_for_update_or_404(tenant_id)

        previous_tier_id = tenant.tier_id
        if previous_tier_id is not None:
            await self._tenants.update(
                tenant, {"tier_id": None, "updated_by": current_user.id}
            )
            await self._tenants.save_and_refresh(tenant)

        if self._api_keys is not None:
            await self._api_keys.mark_tier_unassigned_for_tenant(tenant_id)
        return tenant, previous_tier_id

    async def sync_budget_effective_to_cache(self, tenant_id: int) -> Optional[datetime]:
        """Force-push tenants.budget_effective_to onto every cached API key
        for this tenant via APIKeyService.set_budget_effective_to_for_tenant
        — the raw date /auth/validate compares directly against "now"
        (app.utils.budget_window.is_budget_window_expired), not a
        separately computed boolean flag.

        Called by revise_tenant_budget right after persisting a revised
        window: revise_tenant_budget changes tenants.budget_effective_to
        directly and never touches any api_key row, so nothing else would
        notice the change for an already-cached key until something
        unrelated (a rename, a tier reassignment) happened to rebuild its
        cache — see APIKeyService._refresh_redis_cache's own callers, which
        re-derive this value fresh from an already-loaded Tenant each time
        rather than needing a preserve-on-refresh mechanism the way
        budget-exhausted/quota-* do. This is the one path that genuinely
        needs an explicit tenant-wide push, the same reasoning
        set_tier_id_for_tenant already has for tier reassignment.

        Returns the value pushed (None if the tenant doesn't exist or
        APIKeyService isn't wired), mainly for tests/observability — no
        caller currently branches on it.
        """
        if self._api_keys is None:
            return None
        tenant = await self._tenants.get_by_id(tenant_id)
        if tenant is None:
            return None
        await self._api_keys.set_budget_effective_to_for_tenant(tenant_id, tenant.budget_effective_to)
        return tenant.budget_effective_to

    async def _sync_ppu_wallet_and_exhaustion(
        self,
        tenant_id: int,
        allocated_budget: Decimal,
        platform_core_db: AsyncSession,
    ) -> None:
        """Recompute budget-exhausted from ``allocated_budget`` (the value
        the caller just committed to tenants.allocated_budget — passed
        explicitly rather than re-read off the tenant object, so this does
        not depend on the caller's update()/save_and_refresh() having
        mutated it in place) minus this tenant's total spend, and mirror the
        result onto this tenant's cached API keys — the write-through the
        old revise_budget endpoint did via its budget-exhausted webhook to
        auth-service. Without this, a top-up moves tenants.allocated_budget
        but a key already flagged budget-exhausted=1 (e.g. after its spend
        caught up with the tenant's budget) has no path back to 0.

        Asymmetric on purpose, NOT a blanket set-or-clear of every key:
          * Tenant pool genuinely depleted (exhausted=True) -> every key
            under the tenant really is out of budget now regardless of its
            own individual ceiling, so every one is flagged
            (set_budget_exhausted_for_tenant, unchanged from before).
          * Tenant pool has headroom again (exhausted=False) -> must NOT
            blindly clear every key. A key's own budget_usage.
            api_key_budget_snap/api_key_budget_used is an INDEPENDENT
            constraint from this tenant-aggregate one (see
            set_budget_exhausted_for_key) — clearing a key that's still
            individually over its own ceiling just because the tenant's
            total looks fine again would let it bill again with zero
            headroom of its own. Only keys that are ALSO not individually
            exhausted get cleared, in one batched call
            (set_budget_exhausted_for_keys — one UPDATE plus one commit for
            the whole set, not a per-key round trip); an
            individually-exhausted key keeps its flag untouched by this
            path (it only clears via its own future reallocation, same as
            always).

        Previously read/wrote a dedicated wallet row on platform-core's
        ppu_tenant_tier_assignments (dropped by AI4IDS-2923). Reconstructed
        here the same way platform-core-service's own get_tenant_budgets was
        (see usage_repository.py): allocated_budget lives on tenants (this
        DB); spend lives in budget_usage (platform-core's DB), keyed by
        api_key_id — summed here across every api_key under this tenant's
        applications (this DB), not just active ones, since a revoked key's
        past spend still counts against the tenant's allocated_budget.

        Best-effort by design (unlike the tier write-through): the primary
        write — tenants.allocated_budget — has already committed by the time
        this runs, so a failure anywhere here (platform-core unreachable,
        cache write failure) degrades to a stale cached exhaustion flag
        rather than rolling back an otherwise-successful budget revision —
        hence the whole recompute-and-write, not just the fetch, sits inside
        one try/except.
        """
        if self._api_keys is None:
            return
        try:
            key_ids = await self._api_keys.list_key_ids_for_tenant(tenant_id)
            usage = await fetch_budget_usage(key_ids, platform_core_db, raise_on_error=True)
            total_spent = sum((used for used, _snap in usage.values()), Decimal("0"))
            exhausted = (allocated_budget - total_spent) <= 0

            if exhausted:
                await self._api_keys.set_budget_exhausted_for_tenant(tenant_id, True)
                return

            keys_to_clear = []
            for key_id in key_ids:
                used, snap = usage.get(key_id, (Decimal("0"), None))
                individually_exhausted = snap is not None and used >= snap
                if not individually_exhausted:
                    keys_to_clear.append(key_id)
            await self._api_keys.set_budget_exhausted_for_keys(keys_to_clear, False)
        except Exception:
            logger.exception(
                "Failed to recompute budget-exhausted state for tenant_id=%s "
                "after budget revision; tenants.allocated_budget was still updated.",
                tenant_id,
            )

    async def revise_tenant_budget(
        self,
        current_user: User,
        tenant_id: int,
        action: Optional[Literal["top-up"]],
        amount: Optional[Decimal],
        budget_effective_from: Optional[datetime] = None,
        budget_effective_to: Optional[datetime] = None,
        platform_core_db: Optional[AsyncSession] = None,
    ) -> tuple[Tenant, int, int, bool]:
        """Top-up a tenant's budget — PATCH /auth/tenants/{id}/budget.

        Restricted to ADMIN, same as assign_tenant_tier. Unlike the old
        platform-core endpoint this replaces, there is no available_balance
        (or any other spend-tracking figure) on ``tenants`` itself — spend
        lives in platform-core's budget_usage ledger, summed here across
        every API key under the tenant.

        ``budget_effective_from``/``budget_effective_to`` are both optional
        and their required-ness depends on whether this tenant currently has
        a LIVE window (``budget_effective_to`` set and not yet reached — see
        is_budget_window_expired):

          * Window still active: ``budget_effective_from`` is LOCKED — it
            can never move once the window it belongs to is live, so
            supplying it here raises 422 ``effective_from_locked``.
            ``budget_effective_to`` is optional: omitted means "leave
            unchanged" (a plain amount top-up untouches the
            window entirely — this is what the shipped UI already does,
            since it only ever sends action+amount); given, it's validated
            against the *stored* From (never a client-supplied one, since
            that's locked) and may only extend the window, never shrink or
            re-found it.
          * Window has LAPSED but this tenant has been assigned one before
            (``tenants.budget_effective_from`` is on file): ``budget_effective_from``
            is LOCKED here too (AI4IDS-2995 locks it once a window is on
            file at all, active or lapsed — not just while live), so
            supplying it raises 422 ``effective_from_locked`` exactly like
            the active-window branch. Omitting it REACTIVATES that same
            window — the stored From is reused as-is (never re-validated
            against "today", since it's not moving) and ``budget_effective_to``
            just needs to be a later date than that From, and not itself
            already in the past (422 ``budget_effective_to_invalid``
            either way). allocated_budget and spend are never window-
            scoped (see below), so this is a pure date change: a tenant
            with 700 left unspent from a lapsed Sep 1-16 window keeps
            that same 700 once ``budget_effective_to`` is pushed to Sep
            20 — nothing resets. ``action``/``amount`` are independent of
            this and may be omitted entirely for a pure window edit (both
            are optional; the two are only ever required together — see
            ``TenantBudgetRequest``), or given alongside it to top-up at
            the same time. A top-up WITHOUT a new ``budget_effective_to``
            is rejected (422 ``budget_window_expired``) — it would only
            grow a balance that can't be spent while the window is over.
          * No window on file at all (``tenants.budget_effective_from`` is
            None — never assigned before): both ``budget_effective_from``
            and ``budget_effective_to`` become REQUIRED (422
            ``effective_window_required`` if either is missing), since
            there's nothing on file to fall back to. From is validated
            against today (``_validate_new_effective_from``); To against
            the newly-given From (``_validate_effective_to_after_from``).
            This is the ONLY branch that can ever set a new
            ``budget_effective_from`` — once one is on file, it never
            moves again, active or lapsed.

        Either way, To is always validated against whichever From ends up
        in effect (the newly-given one, or the existing stored one) via
        ``_validate_effective_to_after_from`` — at least one calendar day
        after, comparing UTC calendar dates, not wall-clock instants (a
        same-day pair is rejected regardless of the time portion either side
        sent). This whole decision needs the Tenant row loaded first (to see
        what's already on file), so it runs right after
        ``_load_tenant_for_update_or_404`` below, not before it as a
        request-only check would.

        The revision never moves a funded Application's own ₹: every such
        Application under the tenant keeps exactly the allocated_budget it
        already had — only its allocated_percentage is recomputed (the same
        ₹ is now a different share of a different-sized total), via
        AllocationService.cascade_tenant_budget_revision, not a separate
        implementation. The exception is the tenant's FIRST non-zero budget
        (its allocated_budget was NULL or ₹0 and the new one is above 0):
        an Application created before that, holding a reserved
        allocated_percentage but no ₹, gets its ₹ set from that percentage
        (``fund_reservations``, AI4IDS-3975). No Application's own Keys are
        touched either: an Application with Keys is already funded, so its
        ₹ doesn't move and nothing forces its Keys to react. This is
        genuinely atomic with the Tenant's own row change: the cascade is
        resolved and staged (not committed) BEFORE
        ``self._tenants.update`` below, and everything commits together in
        one transaction. Top-down is no longer offered — a revision only
        ever grows the budget, so the new headroom simply becomes
        additional unallocated budget.

        No optimistic-locking (expected_version) either — deemed
        unnecessary for this release.

        Uses the error-body shape (``{"error": ..., "message": ...}``) the
        contract specifies for this endpoint specifically, matching the old
        endpoint it replaces — every other tenant endpoint in this file uses
        ``{"code": ..., "message": ...}``.

        ``platform_core_db`` also drives ``_sync_ppu_wallet_and_exhaustion``
        (best-effort, see its own docstring) to recompute and sync the
        cached budget-exhausted flag on this tenant's API keys after the
        revision commits — unaffected by the cascade above, which only
        ever writes allocated_percentage/allocated_budget, never the
        exhaustion flag itself.

        Returns (tenant, applications_recomputed, keys_recomputed,
        snapshot_write_failed) — the middle two straight from the cascade,
        for the response's own fields of the same name.
        ``snapshot_write_failed`` is True when the post-commit
        write_budget_snapshot call (mirroring the just-committed ceilings
        into platform-core's budget_usage.api_key_budget_snap) failed —
        the Tenant/Application/Key revision itself still succeeded and is
        NOT rolled back for this, since budget_usage is a best-effort
        cache of the ceiling, not its source of truth, and self-heals on
        the next successful allocation write for each affected key. Only
        surfaced so a caller can tell "the ledger cache is briefly behind"
        apart from a response that looks fully successful.
        """
        roles = await self._roles.get_user_roles(current_user.id)
        if RoleName.ADMIN.value not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators can revise a tenant's budget.",
                },
            )

        tenant = await self._load_tenant_for_update_or_404(tenant_id)

        new_effective_from, new_effective_to = _resolve_revised_window(
            tenant, action, budget_effective_from, budget_effective_to
        )
        current_budget, new_budget = _revised_budget(tenant, action, amount)

        if self._allocations is None:
            # Fail closed: an un-cascaded revision could silently leave
            # Applications or Keys out of sync with the Tenant's new total.
            # Refuse rather than guess.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "allocation_cascade_unavailable",
                    "message": "Cannot cascade this revision into Applications/Keys right now — "
                    "refusing rather than leaving them out of sync with the new budget.",
                },
            )
        applications_recomputed, keys_recomputed, snapshot_writes = (
            await self._allocations.cascade_tenant_budget_revision(
                tenant_id, new_budget, current_user, platform_core_db, tenant_name=tenant.name,
                # First non-zero budget: fund Applications created while
                # this Institution had none (AI4IDS-3975). "None" covers a
                # NULL budget and a ₹0 one (an Institution created with 0,
                # or a first dates-only call, which stores 0); a call that
                # leaves the budget at 0 has nothing to fund them from.
                fund_reservations=current_budget == 0 and new_budget > 0,
            )
        )

        # Staged, not committed, until the cascade above has fully
        # resolved without raising — see this method's own docstring for
        # why that's what makes "the whole revision is rejected, not just
        # the piece that broke" true.
        await self._tenants.update(
            tenant,
            {
                "allocated_budget": new_budget,
                "budget_effective_from": new_effective_from,
                "budget_effective_to": new_effective_to,
                "updated_by": current_user.id,
            },
        )
        await self._tenants.commit()
        await self._tenants.refresh(tenant)

        # A top-up (not a pure window-date edit) is the budget
        # change BUDGET_ASSIGNED / BUDGET_UPDATED report.
        if action is not None:
            publish_budget_event(
                tenant_id,
                current_budget,
                new_budget,
                new_effective_from.date() if new_effective_from is not None else None,
                revised_at=tenant.updated_at,
            )

        snapshot_write_failed = await self._after_budget_revision(
            tenant_id, new_budget, snapshot_writes, platform_core_db
        )
        return tenant, applications_recomputed, keys_recomputed, snapshot_write_failed

    async def _after_budget_revision(
        self,
        tenant_id: int,
        new_budget: Decimal,
        snapshot_writes: dict[int, Decimal],
        platform_core_db: Optional[AsyncSession],
    ) -> bool:
        """Best-effort follow-ups once revise_tenant_budget has committed —
        none of them roll the revision back. Returns snapshot_write_failed
        (see revise_tenant_budget's docstring)."""
        snapshot_write_failed = not await write_budget_snapshot(snapshot_writes, platform_core_db)
        if snapshot_write_failed:
            # budget_usage.api_key_budget_snap is now stale for these keys —
            # the write already happened here in auth-service's own DB, so
            # this is a real, silent divergence, not a rejected request.
            # Surfaced to the caller via snapshot_write_failed below rather
            # than only living in this log line.
            logger.error(
                "revise_tenant_budget: budget_usage snapshot write failed for tenant_id=%s "
                "(%d key(s)) — api_key_budget_snap is now out of step with the ceilings just "
                "committed; self-heals on the next successful allocation write for each key.",
                tenant_id, len(snapshot_writes),
            )
        if platform_core_db is not None:
            await self._sync_ppu_wallet_and_exhaustion(tenant_id, new_budget, platform_core_db)
        try:
            # Best-effort: the primary write already committed, so a
            # failure here degrades to a stale cached budget_effective_to
            # for this tenant's keys (self-heals whenever any OTHER cache
            # rebuild next happens for one of them — a rename, a tier
            # reassignment — since those re-derive it fresh from the
            # Tenant row too) rather than rolling back an otherwise-
            # successful revision. Unconditional — doesn't need
            # platform_core_db — so this still runs even when the sync
            # above is skipped for lacking it.
            await self.sync_budget_effective_to_cache(tenant_id)
        except Exception:
            logger.exception(
                "Failed to sync cached budget_effective_to for tenant_id=%s after a budget "
                "revision; tenants.budget_effective_to/_from were still updated.",
                tenant_id,
            )
        return snapshot_write_failed

    async def list_tenant_tiers(
        self,
        current_user: User,
        tier_id: Optional[str],
        platform_core_db: Optional[AsyncSession],
    ) -> list[dict]:
        """GET /auth/tenants/tier/list. ADMIN-only, matching the old
        GET /pay-per-use/tenant/tier's permission id (145, ppu.tenant.read)
        — enforced in-code here too, not just via api_permissions.json,
        the same defense-in-depth pattern as assign_tenant_tier /
        revise_tenant_budget. tier_name is resolved from platform-core's
        ``tiers`` table (no cross-DB FK is possible), batched for the set
        of tier_ids actually in play — the same cross-DB pattern
        create_api_key uses for tier_id lookups."""
        roles = await self._roles.get_user_roles(current_user.id)
        if RoleName.ADMIN.value not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "INSUFFICIENT_PERMISSIONS",
                    "message": "Only administrators can list tenant tier assignments.",
                },
            )
        # Fail closed on a missing platform-core connection, same as
        # assign_tenant_tier — previously this degraded silently instead:
        # tier_name came back null for every row with no log line, and the
        # tier_id filter's existence check was skipped outright, so
        # filtering by a nonexistent tier returned an empty list (200)
        # instead of 404. A misconfiguration should not present as "all
        # tiers happen to be unnamed" / "this tier happens to have no
        # tenants".
        if platform_core_db is None:
            raise ValidationError(
                message="Tier data cannot be resolved: platform-core DB is not configured.",
                code="PLATFORM_CORE_DB_NOT_CONFIGURED",
            )

        tier_uuid: Optional[UUID] = None
        if tier_id is not None:
            try:
                tier_uuid = UUID(tier_id)
            except ValueError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_TIER_ID", "message": "tier_id must be a valid UUID."},
                )
            # status = 'ACTIVE', matching assign_tenant_tier's lookup — a tier
            # listable here but rejected as not-found on assign would be a
            # visible inconsistency between the two endpoints.
            exists = (
                await platform_core_db.execute(
                    text("SELECT 1 FROM tiers WHERE id = :tid AND status = 'ACTIVE'"), {"tid": tier_uuid}
                )
            ).first()
            if exists is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "TIER_NOT_FOUND", "message": f"Tier '{tier_id}' not found"},
                )

        tenants = await self._tenants.list_with_tier(tier_uuid)

        tier_names: dict[UUID, str] = {}
        if tenants:
            ids = list({t.tier_id for t in tenants})
            rows = (
                await platform_core_db.execute(
                    text("SELECT id, name FROM tiers WHERE id = ANY((:ids)::uuid[])"), {"ids": ids}
                )
            ).all()
            tier_names = {row.id: row.name for row in rows}

        return [
            {
                "tenant_id": t.id,
                "tenant_name": t.organisation,
                "tier_id": str(t.tier_id),
                "tier_name": tier_names.get(t.tier_id),
                "allocated_budget": t.allocated_budget,
                "budget_effective_from": t.budget_effective_from,
                "budget_effective_to": t.budget_effective_to,
                "updated_at": t.updated_at,
            }
            for t in tenants
        ]

    # ── Tenant-user CRUD ─────────────────────────────────────────────────

    async def list_tenant_users(
        self,
        current_user: User,
        tenant_id: int,
        offset: int,
        limit: int,
        *,
        unmask: bool = False,
    ) -> list[User]:
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        # Cleartext phone numbers are only for the Edit Tenant User form, which
        # is limited to ADMIN / TENANT ADMIN (masked listing stays open).
        if unmask:
            await self._assert_can_reveal_pii(current_user)
        await self._load_tenant_or_404(tenant_id)
        return await self._users.list_by_tenant(tenant_id, offset=offset, limit=limit)

    async def create_tenant_user(
        self,
        current_user: User,
        tenant_id: int,
        body: TenantUserCreate,
        background_tasks: BackgroundTasks,
    ) -> tuple[str, str]:
        """Provision an inactive user for the tenant. Returns (user_id, setup_token)."""
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        # Lock tenant row until provision_user commits — prevents suspend/deactivate
        # between the ACTIVE check and user insert in the same request.
        tenant = await self._load_tenant_for_update_or_404(tenant_id)
        self._assert_tenant_active_for_user_creation(tenant)
        if body.role == TenantUserRole.TENANT_ADMIN:
            assert_default_tenant_not_targeted(tenant)
        email = body.email.lower().strip()
        username = await allocate_unique_username(
            self._users.list_usernames_in_collision_family,
            derive_username_from_email(email),
        )
        return await self.provision_user(
            email=email,
            username=username,
            full_name=body.full_name,
            phone_number=body.phone_number,
            tenant_id=str(tenant_id),
            creation_type="tenant",
            role_name=body.role.value,
            background_tasks=background_tasks,
            created_by=current_user.id,
        )

    async def update_tenant_user(
        self,
        current_user: User,
        tenant_id: int,
        user_id: UUID,
        body: TenantUserUpdate,
    ) -> tuple[User, bool]:
        """Returns the updated user and whether their roles changed."""
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        tenant = await self._load_tenant_or_404(tenant_id)
        target = await self._load_tenant_user_or_404(tenant_id, user_id)
        payload = body.model_dump(exclude_unset=True)
        # Drop masked email/phone a client echoed back unchanged (responses are
        # masked); scoped to PII keys so other ``*``-bearing fields survive.
        payload = drop_masked_pii(payload)
        role_update = payload.pop("role", None)
        if role_update == TenantUserRole.TENANT_ADMIN.value:
            assert_default_tenant_not_targeted(tenant)
        elif role_update == TenantUserRole.USER.value:
            await self._assert_tenant_admin_demotable(target, tenant)
        payload["updated_by"] = current_user.id
        await self._users.update(target, payload)
        role_changed = False
        if role_update is not None:
            # Single commit via save_and_refresh — role repo shares this session.
            role_changed = await self._set_tenant_user_role(
                target.id, role_update, created_by=current_user.id
            )
        await self._users.save_and_refresh(target)
        return target, role_changed

    async def update_tenant_user_status(
        self,
        current_user: User,
        tenant_id: int,
        user_id: UUID,
        body: TenantUserStatusUpdate,
    ) -> User:
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        tenant = await self._load_tenant_or_404(tenant_id)
        target = await self._load_tenant_user_or_404(tenant_id, user_id)
        if body.is_active is False and target.id == current_user.id:
            caller_roles = await self._roles.get_user_roles(current_user.id)
            if RoleName.TENANT_ADMIN.value in caller_roles:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "code": "SELF_DEACTIVATION_FORBIDDEN",
                        "message": "Tenant admins cannot deactivate their own account.",
                    },
                )
        if body.is_active is False:
            await self._assert_not_last_platform_admin(target, tenant, action="suspend")
        payload = {"is_active": body.is_active, "updated_by": current_user.id}
        if body.is_active and not target.is_activated():
            # An admin activating a never-activated user counts as activation,
            # so a later Suspend shows Suspended, not Pending Activation.
            payload["activated_at"] = datetime.now(timezone.utc)
        _assert_tenant_active_for_user_deactivation(tenant, payload)

        await self._users.update(target, payload)
        await self._users.save_and_refresh(target)
        # No per-user API key cache refresh: keys belong to Applications, not
        # Users (migration e9f0a1b2c3d4) — one tenant user's status has no
        # bearing on any key's eligibility.
        return target

    async def resend_tenant_user_setup_link(
        self,
        current_user: User,
        tenant_id: int,
        user_id: UUID,
        background_tasks: BackgroundTasks,
    ) -> Literal["setup", "verify"]:
        """Re-send the onboarding email for a not-yet-activated tenant user.

        Tenant users are provisioned passwordless (``email_kind="setup"``), so
        the onboarding email is a set-password link — NOT an email-verification
        link. ``/auth/resend-verification`` therefore no-ops for them (it only
        serves self-registered users who already hold credentials). Resolving
        by ``user_id`` (already unmasked in the tenant-user list) avoids the
        masked-email / PENDING-tenant limits of ``/auth/resend-setup-link``,
        which only targets the tenant contact admin.

        A self-registered user still waiting on email verification already has
        a password, so they get a fresh verification link instead. Returns
        which kind of link was sent.
        """
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        tenant = await self._load_tenant_or_404(tenant_id)
        # Match the window enforced at set-password time
        # (AuthService.assert_tenant_allows_onboarding). PENDING must stay
        # allowed: a PENDING tenant's contact admin is exactly the user who
        # needs a resend, and their set-password is what activates the tenant.
        # Only SUSPENDED/DEACTIVATED would produce a link that dies on click.
        if tenant.status not in TENANT_ONBOARDING_STATUSES:
            raise ValidationError(
                message="Setup links can only be resent while the tenant is pending or active.",
                code="TENANT_NOT_ACTIVE",
            )
        target = await self._load_tenant_user_or_404(tenant_id, user_id)
        # Per-user tenant lock, set either by the tenant status cascade or by
        # PATCH /tenants/{id}/users/{id}/status. set_password_with_token does
        # not check this flag, so the user could set a password and still be
        # refused at login — block the resend instead.
        if target.is_tenant_active is False:
            raise ValidationError(
                message="This user's access is suspended; reactivate before resending.",
                code="USER_SUSPENDED",
            )

        verify_token = await reissue_verify_token(
            target,
            credentials_repo=self._credentials,
            verifications_repo=self._verifications,
            token_service=self._tokens,
        )
        if verify_token is not None:
            await self._users.commit()
            logger.info(
                "Verification link resent for tenant user id=%s (tenant %s)",
                target.id,
                tenant_id,
            )
            enqueue_email(
                background_tasks,
                self._email,
                lambda: render_verify_email(target, verify_token),
            )
            return "verify"

        setup_token = await reissue_setup_token(
            target,
            credentials_repo=self._credentials,
            verifications_repo=self._verifications,
            token_service=self._tokens,
            background_tasks=background_tasks,
        )
        if setup_token is None:
            # reissue_setup_token returns None when the user already has
            # credentials (setup complete) — there is nothing to resend.
            raise ValidationError(
                message="This user has already set a password; no activation link is needed.",
                code="USER_ALREADY_ACTIVATED",
            )

        await self._users.commit()
        logger.info(
            "Set-password link resent for tenant user id=%s (tenant %s)",
            target.id,
            tenant_id,
        )
        enqueue_email(
            background_tasks,
            self._email,
            lambda: render_setup_link(target, setup_token),
        )
        return "setup"

    async def delete_tenant_user(
        self, current_user: User, tenant_id: int, user_id: UUID, background_tasks: BackgroundTasks
    ) -> None:
        await self.enforce_scope(current_user, tenant_id)
        await self._deny_moderator(current_user)
        tenant = await self._load_tenant_or_404(tenant_id)
        target = await self._load_tenant_user_or_404(tenant_id, user_id)
        await self._assert_not_last_tenant_admin(target, tenant)
        await self._assert_not_last_platform_admin(target, tenant, action="delete")

        # Capture PII before anonymisation — enqueue_email is called after commit
        # so a failed update/commit cannot leak a deletion email.
        deleted_email = target.email
        deleted_full_name = target.full_name

        await self._users.update(
            target,
            {
                "is_delete": True,
                "is_active": False,
                "full_name": f"del_{target.id}",
                "username": f"del_{target.id}",
                "prev_email": target.email,
                "email": f"del_{target.id}",
                "prev_phone_number": target.phone_number,
                "phone_number": None,
                "updated_by": current_user.id,
            },
        )
        if self._refresh_tokens is not None:
            await self._refresh_tokens.delete_by_user_id(target.id)
        await self._users.commit()

        enqueue_email(
            background_tasks,
            self._email,
            lambda: render_account_deleted(deleted_email, deleted_full_name),
        )
        # No per-user API key eviction: keys belong to Applications, not
        # Users (migration e9f0a1b2c3d4) — deleting a tenant user has no
        # bearing on any key's cache.
