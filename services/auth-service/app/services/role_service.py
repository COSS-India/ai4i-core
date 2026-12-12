"""
Role assignment and permission checking.
Per-user permission resolution reads role_ids from the DB and unions
their permission_ids from the in-process role_permission_cache.
"""

import logging
from typing import Optional
from uuid import UUID

from sqlalchemy import text

from app.core.exceptions import AppError, EntityNotFoundError, ValidationError
from app.models.role import Permission, Role
from app.models.user import User
from app.core.constants import API_KEY_EXTRA_PERMISSIONS, RoleName
from app.utils.common import role_name_to_str
from app.repositories.role_repository import RoleRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository
from app.services.role_permission_cache import role_permission_cache
from app.services.tenant_lifecycle import is_default_tenant

logger = logging.getLogger(__name__)


def _normalize_service_slug(value: str) -> str:
    return value.strip().lower().replace("_", "-")


class RoleService:
    def __init__(
        self,
        role_repo: RoleRepository,
        user_repo: UserRepository,
        tenant_repo: TenantRepository,
    ) -> None:
        self._roles = role_repo
        self._users = user_repo
        self._tenants = tenant_repo

    @staticmethod
    def _expanded_excluded_resources_for_platform_inference() -> tuple[str, ...]:
        base = (
            "model-management",
            "pii_guard",
        )
        expanded: set[str] = set()
        for res in base:
            expanded.add(res)
            expanded.add(res.replace("-", "_"))
            expanded.add(res.replace("_", "-"))
        return tuple(sorted(expanded))

    # ── Role management ──

    async def ensure_role_exists(self, role_name: str | RoleName) -> None:
        """Raise EntityNotFoundError when the role name is not in the database."""
        key = role_name_to_str(role_name)
        if not await self._roles.get_role_by_name(key):
            raise EntityNotFoundError(f"Role '{key}'")

    async def _lock_default_org_admin_roster(self, target: Optional[User]) -> None:
        """Take the per-tenant advisory lock used to guard the ADMIN roster.

        Called before both assigning and removing ADMIN so the two can't
        interleave: without this, a promote racing a remove's count check in
        ``_assert_role_removal_keeps_a_platform_admin`` could let the count
        used there go stale. No-ops outside the Default Organization.
        """
        if target is None or target.tenant_id is None:
            return
        tenant = await self._tenants.get_by_id(target.tenant_id)
        if tenant is None or not is_default_tenant(tenant):
            return
        await self._roles._db.execute(
            text("SELECT pg_advisory_xact_lock(:tid)"), {"tid": tenant.id}
        )

    async def _assert_role_removal_keeps_a_platform_admin(self, user_id: UUID) -> None:
        """Raise 422 if removing ADMIN would leave the Default Organization with none.

        This is the authoritative check: suspend and delete (``TenantService``)
        also guard against the last ADMIN, but role removal via ``/roles/remove``
        is the one path that could drop it to zero without going through either
        — the Institution Management UI's role dropdown demotes by assigning
        the new role then removing ADMIN, bypassing both suspend and delete.
        """
        target = await self._users.get_by_id(user_id)
        if target is None or not target.is_active or target.tenant_id is None:
            return
        tenant = await self._tenants.get_by_id(target.tenant_id)
        if tenant is None or not is_default_tenant(tenant):
            return
        await self._roles._db.execute(
            text("SELECT pg_advisory_xact_lock(:tid)"), {"tid": tenant.id}
        )
        count = await self._roles.count_admins_in_tenant(tenant.id)
        if count <= 1:
            raise AppError(
                message=(
                    "Cannot remove the Admin role from the only Admin in the "
                    "Default Organization. Promote another user to Admin first."
                ),
                code="LAST_PLATFORM_ADMIN",
                status_code=422,
            )

    @staticmethod
    def _assert_role_assignable_to_creation_type(target: Optional[User], role_key: str) -> None:
        """Raise 422 if a non-USER role is assigned to a self-registered user.

        Self-registered accounts (email/password signup, Google OAuth — see
        ``User.is_self_registered``) stay USER-only. A future OAuth provider
        is stored as ``default`` by OAuthService, so it is covered too.
        Enforced here because every role grant (``/roles/assign``, tenant
        user PATCH) funnels through ``assign_role``.
        """
        if target is None or not target.is_self_registered():
            return
        raise AppError(
            message=(
                f"Cannot assign role '{role_key}': self-registered users can "
                f"only hold the '{RoleName.USER.value}' role."
            ),
            code="SELF_REGISTERED_ROLE_RESTRICTED",
            status_code=422,
        )

    async def assign_role(
        self,
        user_id: UUID,
        role_name: str | RoleName,
        *,
        commit: bool = True,
        created_by: Optional[UUID] = None,
    ) -> None:
        """
        Assign a role to a user. Permissions are additive — existing roles are
        kept. Silently skips if the user already has this role.

        When ``commit=False``, flush only — caller commits the shared session
        (e.g. tenant user PATCH batches role + profile in one transaction).

        ``created_by`` is the acting admin's id for an admin-driven
        assignment (e.g. provision_user, update_tenant_user's role change);
        left None for a self-service default-role assignment (registration,
        OAuth signup) where there is no admin actor — the user is assigning
        their own default role, not being granted one by someone else.
        """
        key = role_name_to_str(role_name)
        role = await self._roles.get_role_by_name(key)
        if not role:
            raise EntityNotFoundError(f"Role '{key}'")

        # Platform ADMIN skips the route's tenant-scope lookup, so this is the
        # only existence check: without it the user_role FK insert fails as a 500.
        target = await self._users.get_by_id(user_id)
        if target is None:
            raise EntityNotFoundError(f"User {user_id}")

        if key != RoleName.USER.value:
            self._assert_role_assignable_to_creation_type(target, key)
            if key == RoleName.ADMIN.value:
                await self._lock_default_org_admin_roster(target)

        existing = await self._roles.get_user_role_record(user_id, role.id)
        if existing:
            return

        await self._roles.assign_role(user_id, role.id, created_by=created_by)
        if commit:
            await self._roles.commit()
            logger.info("Role '%s' assigned to user %s", key, user_id)

    async def remove_role(
        self, user_id: UUID, role_name: str | RoleName, *, commit: bool = True
    ) -> None:
        """When ``commit=False``, defer commit to the caller's session commit."""
        key = role_name_to_str(role_name)
        role = await self._roles.get_role_by_name(key)
        if not role:
            raise EntityNotFoundError(f"Role '{key}'")
        if key == RoleName.USER.value:
            target = await self._users.get_by_id(user_id)
            if target is not None and target.is_self_registered():
                raise AppError(
                    message=(
                        f"Cannot remove role '{key}': self-registered users must "
                        f"always hold the '{RoleName.USER.value}' role."
                    ),
                    code="SELF_REGISTERED_ROLE_RESTRICTED",
                    status_code=422,
                )
        if key == RoleName.ADMIN.value:
            await self._assert_role_removal_keeps_a_platform_admin(user_id)
        removed = await self._roles.remove_role(user_id, role.id)
        if not removed:
            raise AppError(message="The user does not have this role assigned.", code="NOT_FOUND", status_code=404)
        if commit:
            await self._roles.commit()

    async def get_user_roles(self, user_id: UUID) -> list[str]:
        return await self._roles.get_user_roles(user_id)

    async def get_roles_for_users(self, user_ids: list[UUID]) -> dict[UUID, list[str]]:
        return await self._roles.get_roles_for_users(user_ids)

    async def count_tenant_admins_in_tenant(self, tenant_id: int) -> int:
        return await self._roles.count_tenant_admins_in_tenant(tenant_id)

    async def count_admins_in_tenant(self, tenant_id: int) -> int:
        return await self._roles.count_admins_in_tenant(tenant_id)

    async def get_user_permission_ids(self, user_id: UUID) -> list[int]:
        """
        Union of permission IDs across all roles assigned to a user.
        Reads role_ids from DB and resolves permissions via the in-memory
        role_permission_cache (no per-role DB query on the hot path).
        """
        role_records = await self._roles.get_user_role_records(user_id)
        if not role_records:
            return []
        role_ids = [ur.role_id for ur in role_records]
        return role_permission_cache.get_user_permission_ids(role_ids)

    async def list_roles(self) -> list[Role]:
        return await self._roles.list_roles()

    async def list_permissions(self) -> list[Permission]:
        return await self._roles.list_permissions()

    async def list_inference_permissions(self) -> list[Permission]:
        return await self._roles.list_inference_permissions(
            excluded_resources=self._expanded_excluded_resources_for_platform_inference(),
        )

    async def list_api_key_permissions(self) -> list[Permission]:
        """The API-key create catalog: inference permissions plus the non-inference
        permissions a key may carry (API_KEY_EXTRA_PERMISSIONS)."""
        inference = await self.list_inference_permissions()
        extra = await self._roles.get_permissions_by_names(API_KEY_EXTRA_PERMISSIONS)
        return inference + extra

    async def assign_guest_inference_services(
        self, services: list[str], *, created_by: Optional[UUID] = None
    ) -> list[str]:
        managed = await self.list_inference_permissions()
        by_norm_resource: dict[str, Permission] = {}
        for perm in managed:
            key = _normalize_service_slug(perm.resource)
            by_norm_resource[key] = perm

        managed_ids = [p.id for p in managed]
        ordered_unique: list[str] = []
        seen: set[str] = set()
        for raw in services:
            key = _normalize_service_slug(raw)
            if not key:
                raise ValidationError(
                    message="Invalid service slug.",
                    code="INVALID_GUEST_SERVICE",
                    errors=["Empty service name is not allowed."],
                )
            if key in seen:
                continue
            seen.add(key)
            ordered_unique.append(raw)

        resolved: list[Permission] = []
        errors: list[str] = []
        for raw in ordered_unique:
            key = _normalize_service_slug(raw)
            perm = by_norm_resource.get(key)
            if perm is None:
                errors.append(f"Unknown or non-assignable inference service: {raw!r}")
            else:
                resolved.append(perm)
        if errors:
            raise ValidationError(
                message="One or more services are not assignable to the guest role.",
                code="INVALID_GUEST_SERVICE",
                errors=errors,
            )

        guest = await self._roles.get_role_by_name(RoleName.GUEST)
        if not guest:
            raise EntityNotFoundError(f"Role '{RoleName.GUEST.value}'")

        await self._roles.delete_role_permissions_for_permission_ids(guest.id, managed_ids)
        await self._roles.insert_role_permissions(
            guest.id, [p.id for p in resolved], created_by=created_by
        )
        await self._roles.commit()
        logger.info("GUEST inference services set to: %s", [p.resource for p in resolved])
        return [p.resource for p in resolved]

    async def list_guest_inference_services(self) -> list[str]:
        guest = await self._roles.get_role_by_name(RoleName.GUEST)
        if not guest:
            raise EntityNotFoundError(f"Role '{RoleName.GUEST.value}'")

        managed = await self.list_inference_permissions()
        managed_id_set = {p.id for p in managed}
        id_to_resource = {p.id: p.resource for p in managed}

        role_perm_ids = await self._roles.get_role_permission_ids(guest.id)
        active = sorted(
            id_to_resource[pid]
            for pid in role_perm_ids
            if pid in managed_id_set and pid in id_to_resource
        )
        return active
