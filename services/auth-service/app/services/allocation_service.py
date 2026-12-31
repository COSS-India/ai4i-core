"""
AllocationService — orchestrator behind the three Budget Allocation
endpoints (PUT /auth/tenants/{id}/budget-allocation,
PUT /auth/applications/{id}/budget-allocation,
PUT /auth/api-keys/{id}/budget-allocation).

allocation_validator.resolve_level is the one place the actual reallocation
math lives; everything here is orchestration around it: authorizing the
caller, locking the right parent row(s), loading children plus their
consumed (₹ used) amounts from platform-core's budget_usage ledger, calling
resolve_level for the scope requested, cascading into a changed
Application's own Keys, persisting everything in one transaction, and
writing through the resolved ₹ ceiling into budget_usage.api_key_budget_snap
for every key that changed.

Three entry points, one shared implementation of every step except "which
repository holds the parent" and "is the parent's own share also up for
resolution this call, or is it fixed and echoed back." A child is NEVER
auto-resized just because its own parent's total changed this call, at
either edge of the hierarchy (Tenant -> Application or Application -> Key):
every un-listed child keeps its stored ₹ exactly, always, and only its
allocated_percentage is recomputed against the parent's new total (see
cascade_tenant_budget_revision's and _cascade_into_keys's own docstrings) —
a child's own ₹ moves only through an explicit Admin action naming that
child, never as a side effect of its parent being resized. One exception:
an Application holding a reserved percentage but no ₹ (created while its
Institution had no budget) gets its ₹ on the Institution's first non-zero
budget (cascade_tenant_budget_revision's fund_reservations). An explicit edit
is checked against whatever's genuinely unallocated (the parent's total
minus every OTHER child's current ₹, listed or not) and rejected
(ALLOCATION_TOTAL_EXCEEDED) if it doesn't fit, rather than made to fit by
shrinking a sibling — same rule whether "sibling" means another
Application, another Key, or every un-touched child of a just-resized
parent. See each method's own docstring for the exact shape at its edge.
"""

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Optional, Union

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import EntityNotFoundError, ValidationError
from app.models.api_key import APIKey
from app.models.application import Application, ApplicationStatus
from app.models.user import User
from app.repositories.api_key_repository import APIKeyRepository
from app.repositories.application_repository import ApplicationRepository
from app.repositories.role_repository import RoleRepository
from app.repositories.tenant_repository import TenantRepository
from app.schemas.allocation import (
    AllocationValue,
    APIKeyAllocationResponseItem,
    APIKeyAllocationRow,
    APIKeyBudgetAllocationRequest,
    ApplicationAllocationResponseItem,
    ApplicationAllocationRow,
    ApplicationBudgetAllocationRequest,
    TenantBudgetAllocationRequest,
)
from app.services import budget_usage
from app.services.allocation_validator import (
    AllocationRow,
    ExplicitInput,
    ResolvedRow,
    convert,
    resolve_level,
)
from app.services.api_key_service import APIKeyService
from app.services.authorization import authorize_institution_scope

_ZERO = Decimal("0")


def _explicit_input(id_, allocation: AllocationValue) -> ExplicitInput:
    """{type, value} -> the (percentage, amount) shape allocation_validator
    already works with — PERCENTAGE maps to percentage, FIXED to amount."""
    if allocation.type == "PERCENTAGE":
        return ExplicitInput(id=id_, percentage=allocation.value)
    return ExplicitInput(id=id_, amount=allocation.value)


def _response_allocation(id_, amount: Decimal, percentage: Decimal, fixed_ids: set) -> AllocationValue:
    """A response row reports type=FIXED only when that id was JUST
    submitted as FIXED in this same request — never persisted, never
    inferred for an unlisted/re-fit/otherwise-untouched row, which always
    reports PERCENTAGE (see allocation-reallocation-flow.md Section 4.4)."""
    if id_ in fixed_ids:
        return AllocationValue(type="FIXED", value=amount)
    return AllocationValue(type="PERCENTAGE", value=percentage)


class AllocationService:
    def __init__(
        self,
        application_repo: ApplicationRepository,
        api_key_repo: APIKeyRepository,
        tenant_repo: TenantRepository,
        role_repo: RoleRepository,
        db: AsyncSession,
        api_key_service: Optional[APIKeyService] = None,
    ) -> None:
        self._applications = application_repo
        self._api_keys = api_key_repo
        self._tenants = tenant_repo
        self._roles = role_repo
        self._db = db
        # Distinct from self._api_keys (the repository, used throughout this
        # file for plain row access) — this is the service layer, injected
        # only for its set_budget_exhausted_for_keys write-through (see
        # _sync_key_exhaustion_flags). Optional so existing tests that
        # construct AllocationService without it keep working; the sync is
        # skipped, not crashed, when it's absent.
        self._api_key_service = api_key_service

    # ── Edge 1: Tenant -> Applications ──────────────────────────────────

    async def update_tenant_application_allocations(
        self,
        tenant_id: int,
        body: TenantBudgetAllocationRequest,
        current_user: User,
        platform_core_db: Optional[AsyncSession],
    ) -> list[ApplicationAllocationResponseItem]:
        """PUT /auth/tenants/{tenant_id}/budget-allocation.

        The Tenant's own total isn't changing in this call, and an
        Application NOT listed here is left exactly as it is — resizing
        one Application never moves another Application. An explicit row
        is checked against whatever's
        genuinely unallocated (the Tenant's total minus every OTHER
        Application's current ₹, listed or not); it's rejected
        (ALLOCATION_TOTAL_EXCEEDED) rather than made to fit by shrinking a
        sibling. Every Application under the Tenant is still locked up
        front — not because an unlisted one might be written (it can't
        be), but so the feasibility check reads a consistent, race-free
        snapshot of every sibling's current ₹.

        An explicitly-resized Application's OWN Keys never move their ₹
        just because their parent Application resized — same "a parent's
        resize is not an Admin action on its children" rule
        cascade_tenant_budget_revision already applies one level up. Its
        Keys' allocated_percentage IS recomputed against the Application's
        new total (the same ₹ is now a different share of it), and a
        decrease that would no longer cover its Keys' existing ₹ is
        rejected (ALLOCATION_TOTAL_EXCEEDED), same as any other sibling
        check — when it is, the WHOLE call is rejected, including the
        Application's own resize. A nested, explicit ``api_keys`` row is
        still honored as an Admin action on that specific Key, whether or
        not the Application's own total changed this same call (see
        _cascade_into_keys).
        """
        await authorize_institution_scope(self._roles, current_user, tenant_id)

        tenant = await self._tenants.get_by_id_for_update(tenant_id)
        if tenant is None:
            raise EntityNotFoundError(f"Tenant {tenant_id}")
        if tenant.allocated_budget is None:
            raise ValidationError(
                message="This Institution has no Budget set yet — set one via "
                "PATCH /auth/tenants/{id}/budget before allocating it across Applications.",
                code="TENANT_BUDGET_NOT_SET",
            )

        # Every Application under the Tenant is locked, not just the listed
        # ones — the feasibility check needs a consistent, race-free
        # snapshot of every sibling's current ₹, whether or not this call
        # ends up writing them. One batched SELECT ... FOR UPDATE
        # (lock_tenant_applications), not one round trip per Application —
        # the result is already the locked, up-to-date rows, so no
        # separate unlocked list_by_tenant call is needed first.
        locked_applications = await self._applications.lock_tenant_applications(tenant_id)
        applications = self._active_applications(locked_applications)
        if not applications:
            raise EntityNotFoundError(f"Applications for tenant {tenant_id}")
        active_ids = {app.id for app in applications}

        # An explicitly-listed Application that's INACTIVE (not merely
        # unknown) gets its own error here, before resolve_level ever runs —
        # otherwise it falls out of resolve_level's known ids the same way a
        # genuinely nonexistent one does, and surfaces as a generic 404
        # naming an Application that actually exists and is visible in the
        # UI. Same reasoning _resolve_and_persist_keys' API_KEY_REVOKED
        # check already applies one level down for a revoked Key.
        for row in body.applications:
            if row.application_id in active_ids:
                continue
            inactive_app = next(
                (app for app in locked_applications if app.id == row.application_id), None
            )
            if inactive_app is not None:
                raise ValidationError(
                    message=f"application_id={row.application_id} is INACTIVE — its Budget "
                    f"allocation cannot be edited. Reactivate it first.",
                    code="APPLICATION_INACTIVE",
                )
                # else: unknown everywhere — resolve_level below raises
                # EntityNotFoundError for it, same as any other unknown id.

        keys_by_app, usage_map = await self._load_keys_and_usage(
            [app.id for app in applications], platform_core_db
        )

        # Phase 1: resolve and persist application-level allocations
        resolved_apps, fixed_ids = await self._resolve_and_persist_applications(
            parent_amount=tenant.allocated_budget,
            tenant_name=tenant.name,
            request_rows=body.applications,
            applications=applications,
            keys_by_app=keys_by_app,
            usage_map=usage_map,
            current_user=current_user,
        )

        # Phase 2: cascade into keys and build response
        request_row_by_id: dict[int, ApplicationAllocationRow] = {
            row.application_id: row for row in body.applications
        }
        applications_by_id = {app.id: app for app in applications}
        snapshot_writes: dict[int, Decimal] = {}
        response_rows: list[ApplicationAllocationResponseItem] = []
        resolved_ids = {resolved.id for resolved in resolved_apps}

        for resolved in resolved_apps:
            # resolve_level only returns explicitly listed rows, so every
            # resolved.id is guaranteed to be in request_row_by_id.
            nested_api_keys = request_row_by_id[resolved.id].api_keys
            key_allocations_out: Optional[list[APIKeyAllocationResponseItem]] = None
            if resolved.changed or nested_api_keys:
                key_allocations_out = await self._cascade_into_keys(
                    application_id=resolved.id,
                    application_name=applications_by_id[resolved.id].name,
                    new_application_amount=resolved.amount,
                    nested_explicit=nested_api_keys,
                    existing_keys=self._active(keys_by_app.get(resolved.id, [])),
                    usage_map=usage_map,
                    current_user=current_user,
                    snapshot_writes=snapshot_writes,
                    application_amount_changed=resolved.changed,
                )

            response_rows.append(
                ApplicationAllocationResponseItem(
                    application_id=resolved.id,
                    allocation=_response_allocation(
                        resolved.id, resolved.amount, resolved.percentage, fixed_ids
                    ),
                    allocated_budget=resolved.amount,
                    api_keys=key_allocations_out,
                )
            )

        for app in applications:
            if app.id in resolved_ids:
                continue
            response_rows.append(
                ApplicationAllocationResponseItem(
                    application_id=app.id,
                    allocation=AllocationValue(
                        type="PERCENTAGE", value=app.allocated_percentage or _ZERO
                    ),
                    allocated_budget=app.allocated_budget or _ZERO,
                    api_keys=None,
                )
            )

        await self._finalize(snapshot_writes, usage_map, platform_core_db)
        return response_rows

    # ── Edge 2: Application -> API Keys ─────────────────────────────────

    async def update_application_key_allocations(
        self,
        application_id: int,
        body: ApplicationBudgetAllocationRequest,
        current_user: User,
        platform_core_db: Optional[AsyncSession],
    ) -> ApplicationAllocationResponseItem:
        """PUT /auth/applications/{application_id}/budget-allocation.

        ``body.allocation`` (the Application's own value) is echo-only —
        this endpoint never changes an Application's share of the Tenant
        (that's the Tenant-level endpoint's job); it must match what's
        already stored, checked before anything else, or the call is
        rejected rather than silently accepted with a different value than
        what's shown.

        The Application's own total isn't changing in this call, and a Key
        NOT listed in ``api_keys`` is left exactly as it is — resizing
        one Key never moves another Key under the same Application. An
        explicit row is checked against
        whatever's genuinely unallocated within the Application (its total
        minus every OTHER Key's current ₹, listed or not); it's rejected
        (ALLOCATION_TOTAL_EXCEEDED) rather than made to fit by shrinking a
        sibling Key. Every Key under the Application is still returned in
        the response, though: the untouched ones are merged back in from
        their current DB values, since resolve_level itself only returns
        rows it actually resolved.
        """
        if body.application_id != application_id:
            raise ValidationError(
                message=f"application_id={body.application_id} in the request body does not "
                f"match {application_id} in the path.",
                code="APPLICATION_ID_MISMATCH",
            )

        application = await self._load_and_lock_application(application_id, current_user)
        self._assert_matches_current_application_allocation(application, body.allocation)

        # Revoked Keys are terminal (no reissue) — excluded from this
        # screen entirely, not just left unlisted: they no longer hold a
        # valid share of anything going forward, so they aren't eligible
        # resolve_level children (see _active's docstring).
        existing_keys = self._active(await self._api_keys.list_by_application(application_id))
        usage_map = await budget_usage.fetch_budget_usage(
            [k.id for k in existing_keys], platform_core_db
        )

        snapshot_writes: dict[int, Decimal] = {}
        resolved_keys, fixed_ids = await self._resolve_and_persist_keys(
            parent_amount=application.allocated_budget,
            nested_explicit=body.api_keys,
            existing_keys=existing_keys,
            usage_map=usage_map,
            current_user=current_user,
            snapshot_writes=snapshot_writes,
            owning_application_id=application_id,
            parent_label=f"{application.name}'s Budget",
        )
        key_allocations_out = self._build_key_response(resolved_keys, existing_keys, fixed_ids)

        await self._finalize(snapshot_writes, usage_map, platform_core_db)

        return ApplicationAllocationResponseItem(
            application_id=application_id,
            allocation=body.allocation,
            allocated_budget=application.allocated_budget,
            api_keys=key_allocations_out,
        )

    # ── API Key ──────────────────────────────────────────────────────────

    async def update_single_api_key_allocation(
        self,
        key_id: int,
        body: APIKeyBudgetAllocationRequest,
        current_user: User,
        platform_core_db: Optional[AsyncSession],
    ) -> ApplicationAllocationResponseItem:
        """PUT /auth/api-keys/{key_id}/budget-allocation.

        Resizing this Key never moves its siblings (same as
        update_application_key_allocations) — the request is checked
        against whatever's genuinely unallocated within the Application
        and rejected (ALLOCATION_TOTAL_EXCEEDED) rather than made to fit
        by shrinking another Key. The response is still the complete
        parent Application object, same shape as the Application-level
        endpoint's response — every sibling Key included, merged back in
        from its current (untouched) DB values — not just the one Key
        edited. Internally this is exactly update_application_key_allocations
        with a single-row api_keys list — same resolve_and_persist call,
        same behavior — the Application itself is just derived from the
        Key instead of given directly.
        """
        if body.api_key_id != key_id:
            raise ValidationError(
                message=f"api_key_id={body.api_key_id} in the request body does not match "
                f"{key_id} in the path.",
                code="KEY_ID_MISMATCH",
            )

        key = await self._api_keys.get_by_id(key_id)
        if key is None:
            raise EntityNotFoundError(f"API key {key_id}")
        if not key.is_active:
            raise ValidationError(
                message=f"API key {key_id} has been revoked — its Budget allocation "
                f"cannot be edited.",
                code="API_KEY_REVOKED",
            )

        application = await self._load_and_lock_application(key.application_id, current_user)

        existing_keys = self._active(await self._api_keys.list_by_application(application.id))
        usage_map = await budget_usage.fetch_budget_usage(
            [k.id for k in existing_keys], platform_core_db
        )

        snapshot_writes: dict[int, Decimal] = {}
        resolved_keys, fixed_ids = await self._resolve_and_persist_keys(
            parent_amount=application.allocated_budget,
            nested_explicit=[APIKeyAllocationRow(api_key_id=key_id, allocation=body.allocation)],
            existing_keys=existing_keys,
            usage_map=usage_map,
            current_user=current_user,
            snapshot_writes=snapshot_writes,
            owning_application_id=application.id,
            parent_label=f"{application.name}'s Budget",
        )
        key_allocations_out = self._build_key_response(resolved_keys, existing_keys, fixed_ids)

        await self._finalize(snapshot_writes, usage_map, platform_core_db)

        return ApplicationAllocationResponseItem(
            application_id=application.id,
            allocation=AllocationValue(
                type="PERCENTAGE", value=application.allocated_percentage or _ZERO
            ),
            allocated_budget=application.allocated_budget,
            api_keys=key_allocations_out,
        )

    # ── Tenant's own budget revision (PATCH /auth/tenants/{id}/budget) ──

    async def cascade_tenant_budget_revision(
        self,
        tenant_id: int,
        new_amount: Decimal,
        current_user: User,
        platform_core_db: Optional[AsyncSession],
        tenant_name: str = "This Institution",
        fund_reservations: bool = False,
    ) -> tuple[int, int, dict[int, Decimal]]:
        """A Tenant budget revision (top-up only) never moves a FUNDED
        Application's own ₹ (an unfunded reservation is filled in on the
        Institution's first non-zero budget, see ``fund_reservations``
        below) — Applications are this event's "siblings" in
        the same sense every other rebalancing edge now follows: the
        Tenant's total is what's changing, but no Application is forced to
        react just because it exists. Instead:

          - Every funded Application's allocated_budget stays EXACTLY what
            it was. Only allocated_percentage is recomputed (the same ₹ is
            now a different share of a different-sized total) and
            persisted where it actually changed.
          - A top-up always fits (the growth becomes additional
            unallocated headroom) — the MAX_TENANT_BUDGET ceiling is
            revise_tenant_budget's own separate check.
          - The total can no longer be reduced (top-down was removed), but
            the feasibility gate below is kept as a safety check: if what's
            already allocated (ALLOCATION_TOTAL_EXCEEDED) or spent
            (BUDGET_OVERCOMMITTED) across Applications exceeds the new
            total anyway, the revision is rejected — nothing auto-shrinks
            to make room.
          - No Application's own Keys are touched either — since no
            Application's ₹ moves here, there's nothing forcing its Keys
            to react.

        This calls resolve_level purely for its feasibility gate (every
        Application passed as an unlisted, untouched row and no explicit
        rows at all) — to get the "does this fit" check and the
        BUDGET_OVERCOMMITTED/ALLOCATION_TOTAL_EXCEEDED errors for free
        instead of re-deriving them. Its return value (always empty, since
        nothing is ever "explicit" here) is discarded. resolve_level used
        to also offer a proportional-scaling mode for the unlisted group;
        removed once nothing called it any more — see resolve_level's own
        docstring.

        Every Application is still locked up front (one batched
        SELECT ... FOR UPDATE) so the feasibility check reads a
        consistent, race-free snapshot — not because any of them might be
        written beyond their own allocated_percentage.

        Deliberately does NOT commit — the caller
        (TenantService.revise_tenant_budget) is expected to stage the
        Tenant's own allocated_budget change in the SAME uncommitted
        transaction and commit exactly once, after this returns
        successfully. A feasibility failure raises straight out of
        resolve_level, before anything here is persisted — the caller's
        session rollback on that exception is what makes "the whole
        revision is rejected, not just the piece that broke" actually
        true, not anything this method does specially.

        The one exception to "never moves an Application's own ₹" is
        ``fund_reservations``, set by the caller only on an Institution's
        FIRST non-zero budget (its allocated_budget was NULL or ₹0 until
        now, and the new one is above 0). An Application created before
        that has a reserved allocated_percentage but a NULL or ₹0
        allocated_budget, since create_application had no total to derive
        the ₹ from. Without this it would stay unfunded forever, blocking
        every Key under it (APPLICATION_BUDGET_NOT_SET). With it, each such
        Application's ₹ is derived from its reserved percentage against the
        new total, rounded down to the paisa, through resolve_level, so the
        reservations still have to fit inside the new total. A later
        top-up never funds a reservation
        (see test_never_funded_application_keeps_its_reserved_percentage_on_tenant_revision).

        Returns (applications_recomputed, keys_recomputed, snapshot_writes)
        — keys_recomputed and snapshot_writes are always 0/{} now (no Key
        is ever touched by a Tenant budget revision); kept in the return
        shape for the caller/response fields of the same name.
        """
        # One batched SELECT ... FOR UPDATE, not one round trip per
        # Application — see update_tenant_application_allocations's own
        # comment on lock_tenant_applications for why. Filtered to ACTIVE
        # only, same reasoning as that method's own filter: an INACTIVE
        # Application's allocated_budget must not count toward the
        # feasibility gate below (see _active_applications).
        applications = self._active_applications(
            await self._applications.lock_tenant_applications(tenant_id)
        )
        if not applications:
            return 0, 0, {}

        keys_by_app, usage_map = await self._load_keys_and_usage(
            [app.id for app in applications], platform_core_db
        )

        children = [
            AllocationRow(
                id=app.id,
                allocated_amount=app.allocated_budget or _ZERO,
                allocated_percentage=app.allocated_percentage or _ZERO,
                consumed_amount=self._consumed_total(keys_by_app.get(app.id, []), usage_map),
                has_children=True,
                label=app.name,
            )
            for app in applications
        ]

        # Every Application is counted at its CURRENT ₹ toward the
        # sibling-sum gate. Raises BUDGET_OVERCOMMITTED (already-spent >
        # new total) or ALLOCATION_TOTAL_EXCEEDED (already-allocated > new
        # total) before anything below runs. The only explicit rows are the
        # reservations being funded on a first assignment (see the
        # docstring); otherwise this is feasibility-only and returns [].
        # A ₹0 Application counts as unfunded too: create_application
        # stores ₹0 for a reservation made while the Institution's budget
        # was ₹0 rather than NULL.
        reserved = (
            [
                app for app in applications
                if not app.allocated_budget
                and app.allocated_percentage is not None
                and app.allocated_percentage > 0
            ]
            if fund_reservations
            else []
        )
        # Each reservation is passed as its ₹ rounded DOWN to the paisa,
        # not as a percentage: resolve_level rounds a percentage half up
        # and allows no tolerance on the explicit total, so reservations
        # adding up to exactly 100% (33.33 + 33.33 + 33.34 of ₹12,550)
        # would come to a paisa over the budget and be rejected.
        funded_reservations = resolve_level(
            new_amount, children,
            explicit=[
                ExplicitInput(
                    id=app.id,
                    amount=(new_amount * app.allocated_percentage / 100).quantize(
                        Decimal("0.01"), rounding=ROUND_DOWN
                    ),
                )
                for app in reserved
            ],
            parent_label=f"{tenant_name}'s Institution Budget",
        )
        reserved_by_id = {app.id: app for app in reserved}
        # The reserved % is stored as the admin entered it. row.percentage
        # is worked back from the rounded-down ₹, so on a small budget it
        # drifts (12.5% of ₹1 is ₹0.12, which reads back as 12.00%).
        for row in funded_reservations:
            await self._applications.update(
                reserved_by_id[row.id],
                {
                    "allocated_budget": row.amount,
                    "allocated_percentage": reserved_by_id[row.id].allocated_percentage,
                    "updated_by": current_user.id,
                },
            )

        # Recomputing each Application's percentage independently with
        # ROUND_HALF_UP (each one rounding to its own nearest cent) can
        # leave the STORED SUM reading above the true allocated share —
        # several apps each rounding up by a fraction can compound into a
        # sum that looks like more than what's actually allocated, which
        # sum_allocated_percentage (create_application's own room check)
        # would then read at face value. _recompute_unlisted_percentages
        # guards against that (ROUND_DOWN-then-residual) — shared with the
        # identical recompute one level down (Application -> its own
        # un-listed Keys, see _cascade_into_keys).
        # A just-funded reservation already holds its exact share of the
        # new total, so it's left out of the recompute.
        previously_funded = [app for app in applications if app.id not in reserved_by_id]
        original_percentages = {app.id: (app.allocated_percentage or _ZERO) for app in previously_funded}
        new_percentages = await self._recompute_unlisted_percentages(
            new_amount=new_amount,
            entities=previously_funded,
            repo=self._applications,
            current_user=current_user,
        )
        applications_recomputed = len(funded_reservations) + sum(
            1 for app_id, pct in new_percentages.items() if pct != original_percentages[app_id]
        )

        return applications_recomputed, 0, {}

    # ── Shared helpers ───────────────────────────────────────────────────

    @staticmethod
    def _assert_matches_current_application_allocation(
        application: Application, allocation: AllocationValue
    ) -> None:
        """The Application-level endpoint's own ``allocation`` field is
        echo-only (see update_application_key_allocations's docstring) —
        reject outright if it disagrees with what's actually stored,
        rather than silently accepting a value the call was never going to
        act on."""
        current = (
            application.allocated_percentage if allocation.type == "PERCENTAGE"
            else application.allocated_budget
        )
        if current is None or allocation.value != current:
            raise ValidationError(
                message=(
                    f"allocation ({allocation.type}={allocation.value}) does not match this "
                    f"Application's current allocation — this endpoint does not change an "
                    f"Application's own share of the Institution's Budget, only its Keys' "
                    f"shares of the Application. Use PUT /auth/tenants/{{tenant_id}}/"
                    f"budget-allocation to change the Application's own allocation."
                ),
                code="APPLICATION_ALLOCATION_MISMATCH",
            )

    async def _load_keys_and_usage(
        self, application_ids: list[int], platform_core_db: Optional[AsyncSession]
    ) -> tuple[dict[int, list[APIKey]], dict[int, tuple[Decimal, Decimal]]]:
        """One batched query for every Key under every given Application, plus
        one batched cross-DB usage lookup — reused for both the tenant-scope
        feasibility check (every Application's consumed total) and, for a
        resized Application, its own cascade (no second round trip).

        Deliberately UNFILTERED — includes revoked Keys. The Application's
        own consumed total must still count what a now-revoked Key already
        spent (that ₹ is genuinely gone); it's the Keys-level cascade that
        must exclude them from allocation eligibility, so callers passing
        this into resolve_level's ``existing_keys`` do that themselves via
        ``self._active(...)`` — see _active's docstring for why the split
        matters."""
        all_keys = await self._api_keys.list_by_applications(application_ids)
        usage_map = await budget_usage.fetch_budget_usage(
            [k.id for k in all_keys], platform_core_db
        )
        keys_by_app: dict[int, list[APIKey]] = {}
        for key in all_keys:
            keys_by_app.setdefault(key.application_id, []).append(key)
        return keys_by_app, usage_map

    @staticmethod
    def _active(keys: list[APIKey]) -> list[APIKey]:
        """A revoked Key is terminal, never reissued — it's excluded from
        every re-fit/allocation-eligibility computation (it can no longer
        hold a share of anything going forward, so it isn't a valid
        resolve_level child), but NOT from consumed-spend accounting: what
        it already spent is real and stays counted toward its parent
        Application's own consumed total (see _consumed_total, which is
        deliberately called on the UNFILTERED key list, not this one) —
        revocation doesn't undo money already spent. Call this only where
        the result feeds resolve_level's ``children``/``existing_keys``,
        never where it feeds a consumed-total sum."""
        return [k for k in keys if k.is_active]

    @staticmethod
    def _active_applications(applications: list[Application]) -> list[Application]:
        """The Application-level analogue of ``_active`` above: an INACTIVE
        Application is excluded from allocation eligibility — its
        allocated_budget doesn't count toward a sibling-sum/feasibility
        check, and it isn't returned in a Budget Allocation response —
        same reasoning as a revoked Key, one level up. This matters more
        here than it might look: with the sibling re-fit gone, a Tenant's
        or Application's siblings never auto-shrink any more, so an
        INACTIVE Application's ₹ — uneditable through the UI once
        deactivated — would otherwise permanently block that room from
        ever being reallocated to an active sibling, with no path to free
        it. Call this on the locked list before building ``children`` (and
        before the merge-back-untouched loop), same call sites _active
        governs for Keys."""
        return [app for app in applications if app.status == ApplicationStatus.ACTIVE]

    @staticmethod
    def _consumed_total(
        keys: list[APIKey], usage_map: dict[int, tuple[Decimal, Decimal]]
    ) -> Decimal:
        return sum((usage_map.get(k.id, (_ZERO, None))[0] for k in keys), _ZERO)

    async def _sync_key_exhaustion_flags(
        self,
        snapshot_writes: dict[int, Decimal],
        usage_map: dict[int, tuple[Decimal, Decimal]],
    ) -> None:
        """After write_budget_snapshot persists new ceilings, recompute
        every changed Key's own ``budget-exhausted`` cache flag from that
        new ceiling and its already-known usage — the same ``used >= snap``
        comparison the Kafka billing consumer uses (payperuse_consumer.
        _billing), evaluated here instead of waiting for that Key's next
        billed request to eventually self-correct it. Without this, an
        allocation edit that resolves a Key's ceiling down to (or below)
        its current usage leaves the flag exactly where it was — usually
        unset — so every request in between is let through with nothing
        left to spend.

        Safe to both SET and CLEAR here, unlike the tenant-aggregate
        recompute in TenantService._sync_ppu_wallet_and_exhaustion (which
        deliberately never clears a key that might still be individually
        over ITS OWN ceiling despite the tenant aggregate looking fine):
        this recomputes each Key's flag from that same Key's own new
        ceiling and own usage, so there's no aggregate to mask an
        independent constraint — a resize that gives a Key real headroom
        back genuinely un-exhausts it.

        No-op when this AllocationService wasn't given an APIKeyService
        (kept optional so existing direct-construction tests don't need to
        supply one) or when nothing was actually written.
        """
        if self._api_key_service is None or not snapshot_writes:
            return
        now_exhausted = []
        now_clear = []
        for key_id, new_snap in snapshot_writes.items():
            used, _ = usage_map.get(key_id, (_ZERO, None))
            (now_exhausted if used >= new_snap else now_clear).append(key_id)
        if now_exhausted:
            await self._api_key_service.set_budget_exhausted_for_keys(now_exhausted, True)
        if now_clear:
            await self._api_key_service.set_budget_exhausted_for_keys(now_clear, False)

    async def _finalize(
        self,
        snapshot_writes: dict[int, Decimal],
        usage_map: dict[int, tuple[Decimal, Decimal]],
        platform_core_db: Optional[AsyncSession],
    ) -> None:
        """Commit the transaction, write resolved key ceilings to the budget_usage
        snapshot, then recompute exhaustion flags for every key whose ceiling changed.
        Called at the end of every public endpoint after all DB writes are staged."""
        await self._db.commit()
        await budget_usage.write_budget_snapshot(snapshot_writes, platform_core_db)
        await self._sync_key_exhaustion_flags(snapshot_writes, usage_map)

    @staticmethod
    def _build_key_response(
        resolved_keys: list[ResolvedRow],
        existing_keys: list[APIKey],
        fixed_ids: set[int],
        recomputed_percentages: Optional[dict[int, Decimal]] = None,
    ) -> list[APIKeyAllocationResponseItem]:
        """Build the full per-key response for a parent Application.

        resolve_level only returns the explicitly edited keys — every
        untouched sibling is merged back in here from its current DB
        values, always reported as PERCENTAGE. ``recomputed_percentages``
        (from _recompute_unlisted_percentages, only ever non-empty when the
        owning Application's own amount changed this call) overrides an
        untouched Key's stale stored percentage with its freshly recomputed
        one — its ₹ never moved, but its share of the Application's new
        total did."""
        resolved_ids = {r.id for r in resolved_keys}
        recomputed_percentages = recomputed_percentages or {}
        rows = [
            APIKeyAllocationResponseItem(
                api_key_id=r.id,
                allocation=_response_allocation(r.id, r.amount, r.percentage, fixed_ids),
                allocated_budget=r.amount,
            )
            for r in resolved_keys
        ]
        for key in existing_keys:
            if key.id not in resolved_ids:
                percentage = recomputed_percentages.get(key.id, key.allocated_percentage or _ZERO)
                rows.append(
                    APIKeyAllocationResponseItem(
                        api_key_id=key.id,
                        allocation=AllocationValue(type="PERCENTAGE", value=percentage),
                        allocated_budget=key.allocated_budget or _ZERO,
                    )
                )
        return rows

    @staticmethod
    async def _recompute_unlisted_percentages(
        *,
        new_amount: Decimal,
        entities: list,
        repo: Union[ApplicationRepository, APIKeyRepository],
        current_user: User,
    ) -> dict[int, Decimal]:
        """A parent's own total changing recomputes every child's
        allocated_percentage ONLY, never its ₹ — the same ₹ is simply a
        different share of a different-sized parent now (see
        cascade_tenant_budget_revision's docstring for the full rule this
        implements: Tenant -> Applications and, via _cascade_into_keys,
        Application -> its own Keys, share this exact recompute).

        ROUND_DOWN every entity but the last (never rounds UP past its true
        share), the last absorbs whatever residual that leaves, so the
        group's stored percentage sum is exact by construction rather than
        the coincidental result of independently rounding each one.

        Persists only the entities whose percentage actually changed,
        always via ``allocated_percentage`` (never ``allocated_budget``).
        Returns every RECOMPUTED entity's resolved percentage, keyed by id —
        a never-funded entity (``allocated_budget`` None or 0) is omitted
        from the return value entirely, not included at 0: it has no ₹ to
        derive a share of the new total from, and this recompute exists to
        track "the same ₹ as a different share of a resized parent," which
        doesn't apply to a child that was never given any ₹ in the first
        place. Its own stored ``allocated_percentage`` — an Admin's
        reservation of a future share, not yet backed by an allocation — is
        left exactly as it is, unpersisted and unreported; callers building
        a response already fall back to an entity's own stored percentage
        for any id absent from this method's return value (see
        _build_key_response's ``recomputed_percentages.get(key.id, ...)``).

        Recomputing (and so persisting 0) a never-funded entity's stored
        percentage here was a real bug: on release-2.8,
        APIKeyService._committed_total_for_application treats
        allocated_percentage as a live ₹ reservation whenever it's not
        None — INCLUDING 0 — so zeroing it silently discarded an Admin's
        already-reserved future share the moment an unrelated sibling
        resize touched this method, with nothing surfacing that the
        reservation was gone.
        """
        result: dict[int, Decimal] = {}
        if not entities:
            return result
        funded = [e for e in entities if e.allocated_budget]
        if not funded:
            return result
        if new_amount:
            total_allocated = sum((e.allocated_budget or _ZERO) for e in entities)
            total_target_percentage = (total_allocated / new_amount * Decimal("100")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            running_total = _ZERO
            for index, entity in enumerate(funded):
                is_last = index == len(funded) - 1
                if is_last:
                    new_percentage = total_target_percentage - running_total
                else:
                    new_percentage = (entity.allocated_budget / new_amount * Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_DOWN
                    )
                running_total += new_percentage
                result[entity.id] = new_percentage
                if new_percentage != (entity.allocated_percentage or _ZERO):
                    await repo.update(
                        entity,
                        {"allocated_percentage": new_percentage, "updated_by": current_user.id},
                    )
        else:
            # new_amount == 0: the feasibility gate the caller already ran
            # rejects this unless every FUNDED entity is also at 0
            # allocated_budget — nothing to divide by, every funded
            # entity's percentage is trivially 0. (In practice ``funded``
            # is empty here too, by that same gate — handled uniformly
            # with the branch above regardless, rather than relying on it.)
            for entity in funded:
                result[entity.id] = _ZERO
                if (entity.allocated_percentage or _ZERO) != _ZERO:
                    await repo.update(
                        entity, {"allocated_percentage": _ZERO, "updated_by": current_user.id}
                    )
        return result

    async def _load_and_lock_application(self, application_id: int, current_user: User) -> Application:
        """Unlocked lookup (for tenant_id) → authorize → locked re-fetch → validate budget set.

        The two-step get/get_for_update is intentional: get_by_id_for_update's
        populate_existing=True can legitimately return None if the row is deleted
        between the unlocked read and the lock attempt."""
        application = await self._applications.get_by_id(application_id)
        if application is None:
            raise EntityNotFoundError(f"Application {application_id}")
        await authorize_institution_scope(self._roles, current_user, application.tenant_id)
        application = await self._applications.get_by_id_for_update(application_id)
        if application is None:
            raise EntityNotFoundError(f"Application {application_id}")
        if application.allocated_budget is None:
            raise ValidationError(
                message="This Application has no Budget allocation yet — it must be given a "
                "share of the Institution's Budget before its own Keys can be reallocated.",
                code="APPLICATION_BUDGET_NOT_SET",
            )
        return application

    async def _resolve_and_persist_level(
        self,
        *,
        parent_amount: Decimal,
        children: list[AllocationRow],
        explicit: list[ExplicitInput],
        entity_map: dict[int, Union[Application, APIKey]],
        repo: Union[ApplicationRepository, APIKeyRepository],
        current_user: User,
        snapshot_writes: Optional[dict[int, Decimal]] = None,
        parent_label: str = "the parent",
    ) -> list[ResolvedRow]:
        """Generic resolve-and-persist core shared by both levels (tenant→apps and app→keys).

        Calls resolve_level with the supplied children and explicit inputs — every
        unlisted child is left exactly as it is, full stop; there is no proportional
        re-fit mode any more (removed once every call site had migrated off it, see
        resolve_level's own docstring) — then persists every changed row via the given
        repo and entity_map. When snapshot_writes is provided (key-level calls only),
        each changed key's new ceiling is recorded there for the budget_usage
        write-through in _finalize. ``parent_label`` is cosmetic only — names the
        parent in an ALLOCATION_TOTAL_EXCEEDED message; each child's own name/key_name,
        passed via ``AllocationRow.label`` by the caller, names the children in that
        same message."""
        resolved = resolve_level(
            parent_amount,
            children,
            explicit,
            parent_label=parent_label,
        )
        for r in resolved:
            if r.changed:
                await repo.update(
                    entity_map[r.id],
                    {
                        "allocated_budget": r.amount,
                        "allocated_percentage": r.percentage,
                        "updated_by": current_user.id,
                    },
                )
                if snapshot_writes is not None:
                    snapshot_writes[r.id] = r.amount
        return resolved

    async def _resolve_and_persist_applications(
        self,
        *,
        parent_amount: Decimal,
        tenant_name: str,
        request_rows: list[ApplicationAllocationRow],
        applications: list[Application],
        keys_by_app: dict[int, list[APIKey]],
        usage_map: dict[int, tuple[Decimal, Decimal]],
        current_user: User,
    ) -> tuple[list[ResolvedRow], set[int]]:
        """Resolve and persist application-level allocations (tenant → apps).

        Builds children from the active Application list, calls
        _resolve_and_persist_level (an unlisted Application is never
        moved), and returns the resolved rows plus fixed_ids (for
        response type reporting).
        """
        applications_by_id = {app.id: app for app in applications}
        children = [
            AllocationRow(
                id=app.id,
                allocated_amount=app.allocated_budget or _ZERO,
                allocated_percentage=app.allocated_percentage or _ZERO,
                consumed_amount=self._consumed_total(keys_by_app.get(app.id, []), usage_map),
                has_children=True,
                label=app.name,
            )
            for app in applications
        ]
        explicit = [_explicit_input(row.application_id, row.allocation) for row in request_rows]
        fixed_ids = {row.application_id for row in request_rows if row.allocation.type == "FIXED"}

        resolved_rows = await self._resolve_and_persist_level(
            parent_amount=parent_amount,
            children=children,
            explicit=explicit,
            entity_map=applications_by_id,
            repo=self._applications,
            current_user=current_user,
            parent_label=f"{tenant_name}'s Institution Budget",
        )

        return resolved_rows, fixed_ids

    async def _cascade_into_keys(
        self,
        *,
        application_id: int,
        application_name: str,
        new_application_amount: Decimal,
        nested_explicit: list[APIKeyAllocationRow],
        existing_keys: list[APIKey],
        usage_map: dict[int, tuple[Decimal, Decimal]],
        current_user: User,
        snapshot_writes: dict[int, Decimal],
        application_amount_changed: bool,
    ) -> list[APIKeyAllocationResponseItem]:
        """An Application's own amount changing NEVER moves an existing
        Key's own ₹ any more — the same "a parent's resize is not an Admin
        action on its children" rule cascade_tenant_budget_revision already
        applies one level up now applies here too (see its docstring):

        - A nested, explicit ``api_keys`` row is still honored as an Admin
          action on that specific Key, checked against whatever's genuinely
          unallocated within the (possibly just-resized) Application —
          same sibling rule as the two direct Key-level endpoints.
        - Every OTHER (un-listed) Key keeps its stored ₹ exactly. When the
          Application's own amount DID change this call
          (``application_amount_changed=True``), each un-listed Key's
          allocated_percentage (only) is additionally recomputed against
          the new Application total — the same ₹ is now a different share
          of a different-sized Application — via
          _recompute_unlisted_percentages, the same recompute
          cascade_tenant_budget_revision runs one level up for an
          un-listed Application against a new Tenant total. When it did
          NOT change (only nested ``api_keys`` edits, Application's own
          total fixed), nothing about an un-listed Key's percentage needs
          to move either, so this step is skipped.

        Because resolve_level's own sibling-sum check already counts
        every un-listed Key at its CURRENT ₹ against new_application_amount,
        an Application decrease that would no longer cover its Keys'
        existing ₹ is rejected (ALLOCATION_TOTAL_EXCEEDED) before any of
        this runs — no Key ever auto-shrinks to make room.
        """
        resolved_keys, fixed_ids = await self._resolve_and_persist_keys(
            parent_amount=new_application_amount,
            nested_explicit=nested_explicit,
            existing_keys=existing_keys,
            usage_map=usage_map,
            current_user=current_user,
            snapshot_writes=snapshot_writes,
            owning_application_id=application_id,
            parent_label=f"{application_name}'s Budget",
        )
        recomputed_percentages: dict[int, Decimal] = {}
        if application_amount_changed:
            resolved_ids = {r.id for r in resolved_keys}
            unlisted_keys = [key for key in existing_keys if key.id not in resolved_ids]
            recomputed_percentages = await self._recompute_unlisted_percentages(
                new_amount=new_application_amount,
                entities=unlisted_keys,
                repo=self._api_keys,
                current_user=current_user,
            )
        return self._build_key_response(
            resolved_keys, existing_keys, fixed_ids, recomputed_percentages
        )

    async def _resolve_and_persist_keys(
        self,
        *,
        parent_amount: Decimal,
        nested_explicit: list[APIKeyAllocationRow],
        existing_keys: list[APIKey],
        usage_map: dict[int, tuple[Decimal, Decimal]],
        current_user: User,
        snapshot_writes: dict[int, Decimal],
        owning_application_id: Optional[int] = None,
        parent_label: str = "This Application's Budget",
    ) -> tuple[list[ResolvedRow], set[int]]:
        """The one place every Key-resolution call site (the Application-scope
        cascade, the direct Application-level endpoint, and the single-Key
        endpoint) actually resolves + persists Keys — same
        _resolve_and_persist_level call, same persistence, same snapshot
        bookkeeping; only the KEY_APPLICATION_MISMATCH check (only
        meaningful when nested under a specific Application) differs per
        call site. An unlisted Key is always left exactly as it is —
        resizing a Key (explicitly, or because its owning Application just
        resized) never moves another Key under the same Application;
        _cascade_into_keys handles its Application-resize case by
        recomputing un-listed Keys' percentages separately, not by asking
        resolve_level to re-fit their ₹.

        Every caller-submitted (``nested_explicit``) row must also resolve
        to a POSITIVE ceiling — same rule as APIKeyService.create_api_key:
        an edit that resolves to ₹0 (or a value that rounds to it) would
        turn a live Key into the ₹0 "Active" Key create already refuses to
        issue, and an edit against an Application with no available Budget
        at all can never resolve to anything usable either. Only
        caller-submitted rows are checked this way — an un-listed Key's
        percentage-only recompute (see _cascade_into_keys) never moves its
        ₹, so it can't newly trip this floor.

        Returns (resolved_keys, fixed_ids).
        """
        known_key_ids = {k.id for k in existing_keys}
        if owning_application_id is not None:
            for row in nested_explicit:
                if row.api_key_id not in known_key_ids:
                    other = await self._api_keys.get_by_id(row.api_key_id)
                    if other is not None and other.application_id == owning_application_id:
                        # Belongs here but isn't in existing_keys (already
                        # filtered to is_active by the caller) — it's
                        # revoked, not misattributed. Distinct code: the
                        # mismatch message below would be actively wrong
                        # ("doesn't belong") for a key that does belong.
                        raise ValidationError(
                            message=f"api_key_id={row.api_key_id} has been revoked — its "
                            f"Budget allocation cannot be edited.",
                            code="API_KEY_REVOKED",
                        )
                    if other is not None:
                        raise ValidationError(
                            message=(
                                f"api_key_id={row.api_key_id} does not belong to "
                                f"application_id={owning_application_id}."
                            ),
                            code="KEY_APPLICATION_MISMATCH",
                        )
                        # else: unknown everywhere — resolve_level below raises
                        # EntityNotFoundError for it, same as any other unknown id.

        for row in nested_explicit:
            if parent_amount is None or parent_amount <= 0:
                raise ValidationError(
                    message="This Application has no available Budget — allocate Budget to "
                    "the Application before allocating it to its API Keys.",
                    code="APPLICATION_BUDGET_NOT_SET",
                )
            amount, percentage = convert(_explicit_input(row.api_key_id, row.allocation), parent_amount)
            if amount <= 0 or percentage <= 0:
                raise ValidationError(
                    message=(
                        f"api_key_id={row.api_key_id}: allocation must be greater than 0 — "
                        f"{row.allocation.value} ({row.allocation.type}) resolves to "
                        f"₹{amount} / {percentage}%, a ceiling this Key could never use. "
                        "Revoke the Key instead to free its share."
                    ),
                    code="BUDGET_TOO_SMALL",
                )

        keys_by_id = {key.id: key for key in existing_keys}
        explicit = [_explicit_input(row.api_key_id, row.allocation) for row in nested_explicit]
        fixed_ids = {row.api_key_id for row in nested_explicit if row.allocation.type == "FIXED"}
        key_rows = [
            AllocationRow(
                id=key.id,
                allocated_amount=key.allocated_budget or _ZERO,
                allocated_percentage=key.allocated_percentage or _ZERO,
                consumed_amount=usage_map.get(key.id, (_ZERO, None))[0],
                label=key.key_name,
            )
            for key in existing_keys
        ]

        resolved_keys = await self._resolve_and_persist_level(
            parent_amount=parent_amount,
            children=key_rows,
            explicit=explicit,
            entity_map=keys_by_id,
            repo=self._api_keys,
            current_user=current_user,
            snapshot_writes=snapshot_writes,
            parent_label=parent_label,
        )

        return resolved_keys, fixed_ids
