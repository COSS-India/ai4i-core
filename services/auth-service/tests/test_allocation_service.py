"""AllocationService — the orchestrator behind the three Budget Allocation
endpoints (PUT /auth/tenants/{id}/budget-allocation,
PUT /auth/applications/{id}/budget-allocation,
PUT /auth/api-keys/{id}/budget-allocation).

allocation_validator's own math is covered exhaustively in
test_allocation_validator.py; these tests focus on orchestration: scope
authorization, request-shape rejections (KEY_APPLICATION_MISMATCH,
KEY_ID_MISMATCH, APPLICATION_ID_MISMATCH, APPLICATION_ALLOCATION_MISMATCH),
which repository gets locked, persistence of resolved rows, the two
different "what happens to an unlisted child" rules at the two edges, the
Application -> its own Keys cascade, the {type, value} wire mapping
(including which rows report back FIXED vs PERCENTAGE), and the
budget_usage write-through.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.exceptions import EntityNotFoundError, ValidationError
from app.models.api_key import APIKey
from app.models.application import Application, ApplicationStatus
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.allocation import (
    AllocationValue,
    APIKeyAllocationRow,
    APIKeyBudgetAllocationRequest,
    ApplicationAllocationRow,
    ApplicationBudgetAllocationRequest,
    TenantBudgetAllocationRequest,
)
from app.services.allocation_service import AllocationService


def _user(*, tenant_id=None) -> User:
    return User(id=uuid4(), email="test-admin@example.invalid", username=uuid4().hex[:12], tenant_id=tenant_id)


def _tenant(allocated_budget=Decimal("100000")) -> Tenant:
    return Tenant(id=101, name="Acme", organisation="Acme", email="test@example.invalid", allocated_budget=allocated_budget)


def _application(
    id_, *, allocated_budget, allocated_percentage, tenant_id=101,
    status=ApplicationStatus.ACTIVE,
) -> Application:
    # status defaults to ACTIVE to match the column's own real default
    # (Column(server_default=...) only applies at INSERT time, not on a
    # plain Python-constructed object like this one) — pass
    # status=ApplicationStatus.INACTIVE to build a deactivated Application
    # for a test.
    return Application(
        id=id_, tenant_id=tenant_id, name=f"App{id_}",
        allocated_budget=allocated_budget, allocated_percentage=allocated_percentage,
        status=status,
    )


def _key(id_, application_id, *, allocated_budget, allocated_percentage, is_active=True) -> APIKey:
    # is_active defaults to True to match the column's own real default
    # (Column(default=True) only applies at INSERT time, not on a plain
    # Python-constructed object like this one) — pass is_active=False to
    # build a revoked Key for a test.
    return APIKey(
        id=id_, application_id=application_id, key_name=f"Key{id_}", api_key=uuid4().hex,
        allocated_budget=allocated_budget, allocated_percentage=allocated_percentage,
        is_active=is_active,
    )


def _svc(*, roles=("ADMIN",), api_key_service=None) -> AllocationService:
    svc = AllocationService(
        application_repo=AsyncMock(),
        api_key_repo=AsyncMock(),
        tenant_repo=AsyncMock(),
        role_repo=AsyncMock(),
        db=AsyncMock(),
        api_key_service=api_key_service,
    )
    svc._roles.get_user_roles = AsyncMock(return_value=list(roles))
    return svc


def _pct(value) -> AllocationValue:
    return AllocationValue(type="PERCENTAGE", value=Decimal(value))


def _fixed(value) -> AllocationValue:
    return AllocationValue(type="FIXED", value=Decimal(value))


# The acceptance-criteria worked example, reused across several tests:
# App A=50%/50000 (40000 used), App B=30%/30000 (30000 used, exhausted),
# App C=20%/20000 (5000 used).
def _three_apps():
    return [
        _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50")),
        _application(2, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("30")),
        _application(3, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("20")),
    ]


class TestTenantScopeAuthAndShape:
    @pytest.mark.asyncio
    async def test_no_qualifying_role_rejected(self) -> None:
        svc = _svc(roles=["MODERATOR"])
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with pytest.raises(HTTPException) as exc:
            await svc.update_tenant_application_allocations(101, body, _user(), None)
        assert exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_tenant_admin_of_different_tenant_masked_404(self) -> None:
        svc = _svc(roles=["TENANT ADMIN"])
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with pytest.raises(HTTPException) as exc:
            await svc.update_tenant_application_allocations(101, body, _user(tenant_id=999), None)
        assert exc.value.status_code == 404

    def test_empty_applications_list_rejected_by_schema(self) -> None:
        with pytest.raises(ValueError):
            TenantBudgetAllocationRequest(applications=[])

    @pytest.mark.asyncio
    async def test_tenant_not_found(self) -> None:
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=None)
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with pytest.raises(EntityNotFoundError):
            await svc.update_tenant_application_allocations(101, body, _user(), None)

    @pytest.mark.asyncio
    async def test_tenant_with_no_budget_set_rejected(self) -> None:
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant(allocated_budget=None))
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with pytest.raises(ValidationError) as exc:
            await svc.update_tenant_application_allocations(101, body, _user(), None)
        assert exc.value.code == "TENANT_BUDGET_NOT_SET"


class TestTenantScopeResolution:
    @pytest.mark.asyncio
    async def test_reduce_app_a_unmentioned_siblings_never_move(self) -> None:
        """Reducing App A never moves App B or C — they're merged back in
        from their current DB values, untouched, api_keys=None (not
        resolved this call). The freed room
        (50000 -> 45000 = 5000) becomes genuinely unallocated: 45000 (A) +
        30000 (B, untouched) + 20000 (C, untouched) = 95000, 5000 free."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        by_id = {row.application_id: row for row in data}
        assert set(by_id) == {1, 2, 3}
        assert by_id[1].allocated_budget == Decimal("45000.00")
        assert by_id[2].allocated_budget == Decimal("30000")  # untouched, merged back
        assert by_id[3].allocated_budget == Decimal("20000")  # untouched, merged back
        assert svc._applications.update.await_count == 1  # only App A written
        write_snap.assert_awaited_once()
        svc._db.commit.assert_awaited_once()
        # App A was resolved this call (empty api_keys — none in this
        # fixture); B/C were never touched — api_keys=None distinguishes
        # "not resolved" from "resolved, genuinely has none."
        assert by_id[1].api_keys == []
        assert by_id[2].api_keys is None
        assert by_id[3].api_keys is None

    @pytest.mark.asyncio
    async def test_growing_beyond_available_headroom_is_blocked_siblings_never_move(
        self,
    ) -> None:
        """The exact scenario "siblings never move" exists for: Applications
        are fully allocated (50+30+20=100%, no headroom). Growing App A to
        60% would require shrinking App B or C to fit — instead of doing
        that, the whole call is rejected. Nobody's ₹ moves, App A's own
        included."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("60"))]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._applications.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_inactive_application_excluded_from_sibling_sum_and_response(self) -> None:
        """App C is INACTIVE — deactivated Applications can't be edited
        through the UI, so with the sibling re-fit gone, its allocated_budget
        must not permanently block room a top-down/rebalance needs to free.
        50+30+20=100% fully allocated, but App C's 20% is excluded
        entirely: growing App A to 70% (70000) — which would be
        ALLOCATION_TOTAL_EXCEEDED if App C's 20000 still counted
        (70000+30000+20000=120000) — fits once it doesn't
        (70000+30000=100000). App C also never appears in the response,
        same as a revoked Key never appears in a Key-level response."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        apps[2].status = ApplicationStatus.INACTIVE  # App C
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("70"))]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        by_id = {row.application_id: row for row in data}
        assert set(by_id) == {1, 2}  # App C (inactive) excluded entirely
        assert by_id[1].allocated_budget == Decimal("70000.00")
        assert by_id[2].allocated_budget == Decimal("30000")  # untouched

    @pytest.mark.asyncio
    async def test_explicitly_listing_an_inactive_application_gets_a_distinct_error(
        self,
    ) -> None:
        """App C is INACTIVE and therefore excluded from `children` before
        resolve_level ever runs — an explicit row naming it would
        otherwise fall out as an unknown id and 404 as "not found," even
        though it genuinely exists and is visible in the UI. Same reasoning
        _resolve_and_persist_keys' API_KEY_REVOKED check already applies
        one level down for a revoked Key."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        apps[2].status = ApplicationStatus.INACTIVE  # App C
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=3, allocation=_pct("10"))]
        )
        with pytest.raises(ValidationError) as exc:
            await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "APPLICATION_INACTIVE"
        svc._applications.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_every_application_is_locked_not_just_listed(self) -> None:
        """Every Application under the Tenant is locked up front, not just
        the row(s) explicitly listed — via one batched
        lock_tenant_applications (SELECT ... FOR UPDATE over every row),
        not a per-row lock loop. Not because an unlisted one might be
        written (it can't be — it's left exactly as it is), but so the
        feasibility check reads a consistent, race-free snapshot of every
        sibling's current ₹."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("45"))]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            await svc.update_tenant_application_allocations(101, body, _user(), None)

        svc._applications.lock_tenant_applications.assert_awaited_once_with(101)
        svc._applications.get_by_id_for_update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reduce_fully_exhausted_app_b_blocked(self) -> None:
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        keys = [_key(21, 2, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("100"))]
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._api_keys.list_by_applications = AsyncMock(return_value=keys)

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=2, allocation=_pct("25"))]
        )
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={21: (Decimal("30000"), None)}),
        ):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)
        assert exc.value.code == "ALLOCATION_BELOW_CONSUMED"

    @pytest.mark.asyncio
    async def test_revoked_keys_spend_still_counts_toward_the_applications_own_floor(
        self,
    ) -> None:
        """Same scenario as test_reduce_fully_exhausted_app_b_blocked, but
        Key 21 is now revoked. Revocation doesn't undo the ₹ it already
        spent — App B's own consumed total must still include it, so
        shrinking App B below that is still rejected. (The Key itself would
        separately be excluded from any Keys-level cascade of App B's own
        Keys — a different concern from this Application-level floor.)"""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        keys = [
            _key(
                21, 2, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("100"),
                is_active=False,
            )
        ]
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._api_keys.list_by_applications = AsyncMock(return_value=keys)

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=2, allocation=_pct("25"))]
        )
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={21: (Decimal("30000"), None)}),
        ):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)
        assert exc.value.code == "ALLOCATION_BELOW_CONSUMED"

    @staticmethod
    def _resize_svc(key_budgets):
        """App A (₹50000, 50%) with one active Key per entry in key_budgets."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        keys = [
            _key(11 + i, 1, allocated_budget=Decimal(b), allocated_percentage=Decimal(b) / 500)
            for i, b in enumerate(key_budgets)
        ]
        svc._applications.lock_tenant_applications = AsyncMock(return_value=_three_apps())
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=keys)
        svc._api_keys.update = AsyncMock()
        return svc, keys

    @pytest.mark.asyncio
    async def test_shrinking_application_below_what_its_keys_hold_is_blocked(self) -> None:
        """Acceptance criteria: an Application's Budget can't be reduced
        below what's already allocated to its own Keys — nothing
        auto-shrinks a Key to make room, mirroring
        cascade_tenant_budget_revision's identical Tenant -> Application
        rule one level up. App A resized 50000 -> 40000, but its two Keys
        (unlisted) already sum to 50000 (30000 + 20000) — rejected
        outright, nothing written."""
        svc, _keys = self._resize_svc(["30000", "20000"])
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_fixed("40000"))]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        assert "50000" in exc.value.message
        svc._api_keys.update.assert_not_awaited()
        svc._db.commit.assert_not_awaited()
        write_snap.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_shrinking_application_that_still_fits_keeps_keys_rupees(self) -> None:
        """App A 50000 -> 45000 while its Keys hold 30000 + 10000 (fits).
        Allowed, and each Key keeps its exact ₹ — only its percentage is
        rebased onto the new amount (sum stays exactly 40000/45000)."""
        svc, _keys = self._resize_svc(["30000", "10000"])
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_fixed("45000"))]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        app_row = next(row for row in data if row.application_id == 1)
        assert app_row.allocated_budget == Decimal("45000.00")
        key_rows = {r.api_key_id: r for r in app_row.api_keys}
        assert key_rows[11].allocated_budget == Decimal("30000")
        assert key_rows[12].allocated_budget == Decimal("10000")
        assert key_rows[11].allocation == AllocationValue(type="PERCENTAGE", value=Decimal("66.66"))
        assert key_rows[12].allocation == AllocationValue(type="PERCENTAGE", value=Decimal("22.23"))
        # Only percentages are written — no ₹ change, so no ceiling snapshot.
        for call in svc._api_keys.update.await_args_list:
            assert "allocated_budget" not in call.args[1]
        write_snap.assert_awaited_once_with({}, None)

    @pytest.mark.asyncio
    async def test_growing_application_keeps_keys_rupees(self) -> None:
        """App A 50000 -> 100000: the growth becomes unallocated headroom,
        not a proportional raise — Keys keep 30000/20000, now 30%/20%."""
        svc, _keys = self._resize_svc(["30000", "20000"])
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_fixed("100000"))]
        )
        tenant = _tenant(allocated_budget=Decimal("200000"))
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=tenant)

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        key_rows = {r.api_key_id: r for r in next(r for r in data if r.application_id == 1).api_keys}
        assert key_rows[11].allocated_budget == Decimal("30000")
        assert key_rows[12].allocated_budget == Decimal("20000")
        assert key_rows[11].allocation.value == Decimal("30.00")
        assert key_rows[12].allocation.value == Decimal("20.00")

    @pytest.mark.asyncio
    async def test_shrink_with_nested_key_reductions_that_fit_is_allowed(self) -> None:
        """The caller can reduce Keys explicitly in the SAME call: App A
        50000 -> 30000 with Key 11 30000 -> 10000; unlisted Key 12 keeps
        20000. 10000 + 20000 = 30000 fits."""
        svc, _keys = self._resize_svc(["30000", "20000"])
        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_fixed("30000"),
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("10000"))],
                )
            ]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        key_rows = {r.api_key_id: r for r in next(r for r in data if r.application_id == 1).api_keys}
        assert key_rows[11].allocated_budget == Decimal("10000.00")
        assert key_rows[12].allocated_budget == Decimal("20000")
        write_snap.assert_awaited_once_with({11: Decimal("10000.00")}, None)

    @pytest.mark.asyncio
    async def test_shrink_with_nested_key_reductions_that_still_dont_fit_is_blocked(self) -> None:
        svc, _keys = self._resize_svc(["30000", "20000"])
        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_fixed("30000"),
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("15000"))],
                )
            ]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unchanged_application_with_explicit_key_edits_still_cascades(self) -> None:
        """App A is explicitly listed at its CURRENT value (50%, so
        resolved.changed is False at the Application level) but WITH
        nested api_keys — the cascade must still fire off the `or
        nested_api_keys` half of the check, not just a parent resize.
        Since App A's own total ISN'T changing here, its Keys follow the
        SAME sibling rule this level itself follows (an unlisted child left
        exactly as it is, application_amount_changed=False): Key 12 (unlisted) is left
        exactly as it is, not swept into a re-fit — reducing Key 11 frees
        room that stays genuinely unallocated within App A, not given to
        Key 12. App B/C are genuinely untouched too (no explicit row, no
        nesting) — their api_keys must come back None, not [], since they
        were never resolved this call at all."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_pct("50"),  # same as App A's current value
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("25000"))],
                )
            ]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        by_id = {row.application_id: row for row in data}
        # App A's own amount never changed -> no Application-level write.
        svc._applications.update.assert_not_awaited()
        # But its Keys still cascaded: Key 11 to the requested 25000; Key
        # 12 (unlisted) stays exactly at its current 20000 — NOT re-fit —
        # the freed 5000 is genuinely unallocated within App A.
        key_rows = {r.api_key_id: r for r in by_id[1].api_keys}
        assert key_rows[11].allocated_budget == Decimal("25000.00")
        assert key_rows[12].allocated_budget == Decimal("20000.00")
        svc._api_keys.update.assert_awaited_once()  # only Key 11 ever written
        # App B/C: no explicit row, no nesting -> genuinely not resolved
        # this call. None, not [] — they were never queried.
        assert by_id[2].api_keys is None

    @pytest.mark.asyncio
    async def test_unchanged_application_nested_key_growth_beyond_headroom_blocked(
        self,
    ) -> None:
        """The regression this whole edge exists to guard against: App A
        is submitted at its CURRENT value (unchanged) with a nested Key 11
        edit that would only fit if Key 12 (unlisted) silently shrank to
        make room. Since application_amount_changed is False here, Key 12
        does NOT shrink — the call is rejected instead of reintroducing
        the sibling Key re-fit the direct Key endpoints deliberately
        removed."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_pct("50"),  # same as App A's current value
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("35000"))],
                )
            ]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_key_application_mismatch(self) -> None:
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        apps = _three_apps()
        key_under_app2 = _key(99, 2, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("100"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key_under_app2])
        svc._api_keys.get_by_id = AsyncMock(return_value=key_under_app2)

        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_fixed("40000"),
                    api_keys=[APIKeyAllocationRow(api_key_id=99, allocation=_fixed("1000"))],
                )
            ]
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)
        assert exc.value.code == "KEY_APPLICATION_MISMATCH"


class TestTenantBudgetCascade:
    """AllocationService.cascade_tenant_budget_revision — PATCH
    /auth/tenants/{id}/budget's own cascade, called by
    TenantService.revise_tenant_budget (see test_tenant_tier_budget.py for
    that integration; these tests exercise this method directly, since
    nothing here otherwise did)."""

    @pytest.mark.asyncio
    async def test_batched_lock_not_per_row(self) -> None:
        """Every Application under the tenant is locked via one
        lock_tenant_applications call, not a get_by_id_for_update loop —
        same reasoning as update_tenant_application_allocations's own
        locking, since this cascade can end up writing any of them too."""
        svc = _svc()
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            await svc.cascade_tenant_budget_revision(
                101, Decimal("120000"), _user(), None
            )

        svc._applications.lock_tenant_applications.assert_awaited_once_with(101)
        svc._applications.get_by_id_for_update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_top_up_leaves_every_applications_budget_unchanged_recomputes_percentage(
        self,
    ) -> None:
        """A Tenant top-up never moves any Application's ₹ — only
        allocated_percentage is recomputed, since the same ₹ is now a
        different share of a bigger total: 100000 -> 120000, so
        50000/30000/20000 stay exactly 50000/30000/20000. Every app but the
        last (by id order) is ROUND_DOWN-quantized (41.66, 25.00); the last
        absorbs the residual against the once-quantized total_target of
        83.33% (100000/120000), landing on 16.67 — not because it happens
        to round that way on its own, but so the stored SUM is exactly
        83.33, never a hair over from independent per-app rounding (the
        growth itself becomes additional unallocated headroom, never
        distributed)."""
        svc = _svc()
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, keys_recomputed, snapshot_writes = (
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("120000"), _user(), None
                )
            )

        assert applications_recomputed == 3
        assert keys_recomputed == 0  # no Application's ₹ ever moves here -> nothing cascades
        assert snapshot_writes == {}
        assert svc._applications.update.await_count == 3
        updates_by_app = {
            call.args[0].id: call.args[1] for call in svc._applications.update.await_args_list
        }
        assert updates_by_app[1]["allocated_percentage"] == Decimal("41.66")
        assert updates_by_app[2]["allocated_percentage"] == Decimal("25.00")
        assert updates_by_app[3]["allocated_percentage"] == Decimal("16.67")  # last -> residual
        # allocated_budget is never in the update dict — it's never touched.
        assert "allocated_budget" not in updates_by_app[1]

    @pytest.mark.asyncio
    async def test_top_down_that_still_fits_every_applications_current_budget_succeeds(
        self,
    ) -> None:
        """100000 -> 90000: still >= 50000+30000+20000=100000? No — this
        must actually be infeasible (100000 already allocated > 90000).
        Use a case that DOES fit: only App1(50000)+App2(30000)=80000
        currently exist under the tenant (App3 excluded from this
        fixture), so 90000 still covers them; only percentages move."""
        svc = _svc()
        apps = _three_apps()[:2]  # App1 (50000/50%), App2 (30000/30%) only
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, keys_recomputed, snapshot_writes = (
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("90000"), _user(), None
                )
            )

        assert applications_recomputed == 2
        assert keys_recomputed == 0
        updates_by_app = {
            call.args[0].id: call.args[1] for call in svc._applications.update.await_args_list
        }
        # App1 (not last) ROUND_DOWN(50000/90000*100) = 55.55. App2 (last)
        # absorbs the residual against total_target = quantize(80000/90000*
        # 100, HALF_UP) = 88.89: 88.89 - 55.55 = 33.34. Budgets unchanged.
        assert updates_by_app[1]["allocated_percentage"] == Decimal("55.55")
        assert updates_by_app[2]["allocated_percentage"] == Decimal("33.34")

    @pytest.mark.asyncio
    async def test_top_down_below_what_applications_already_hold_is_rejected(self) -> None:
        """App1(50000) + App2(30000) + App3(20000) = 100000 already
        allocated. Topping the tenant down to 90000 doesn't leave enough
        room to cover what's already allocated — nobody auto-shrinks
        anymore, so the whole revision is rejected instead."""
        svc = _svc()
        apps = _three_apps()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("90000"), _user(), None
                )

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._applications.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_inactive_application_excluded_from_top_down_feasibility(self) -> None:
        """Same 100000-already-allocated setup as the rejection test right
        above, but App3 is now INACTIVE — its 20000 must not count toward
        what the new (smaller) total needs to cover. Topping down to 90000
        only needs to fit App1+App2 (80000) once App3 is excluded, so this
        succeeds where the otherwise-identical case above is rejected."""
        svc = _svc()
        apps = _three_apps()
        apps[2].status = ApplicationStatus.INACTIVE  # App3
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, keys_recomputed, snapshot_writes = (
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("90000"), _user(), None
                )
            )

        # App3 (inactive) is never even considered -> only App1/App2 could
        # possibly be recomputed. 50000/90000*100=55.56, 30000/90000*100=33.33.
        assert applications_recomputed == 2
        updated_ids = {call.args[0].id for call in svc._applications.update.await_args_list}
        assert updated_ids == {1, 2}

    @pytest.mark.asyncio
    async def test_never_funded_application_keeps_its_reserved_percentage_on_tenant_revision(
        self,
    ) -> None:
        """The same never-funded-child bug _recompute_unlisted_percentages
        had at the Application -> Key edge (see
        TestSyncKeyExhaustionFlags.test_funding_a_never_funded_application_alone_does_not_auto_fund_its_keys)
        already shipped one level up too, since this cascade calls the same
        shared helper: App2 was never given a ₹ share (allocated_budget is
        None) but had already been reserved a future 20% by an Admin,
        stored ahead of funding it. A Tenant top-up that recomputes App1's
        (funded) percentage must leave App2's reserved 20% exactly as it
        is — not zero it out just because App1's own resize touched this
        method — and must not write App2 at all, not even with
        allocated_percentage=0."""
        svc = _svc()
        app1 = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        app2 = _application(2, allocated_budget=None, allocated_percentage=Decimal("20"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app1, app2])
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, keys_recomputed, snapshot_writes = (
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("120000"), _user(), None
                )
            )

        # Only App1 (funded) is recomputed and written; App2 (never funded)
        # isn't counted as recomputed and isn't written at all.
        assert applications_recomputed == 1
        svc._applications.update.assert_awaited_once()
        written_app = svc._applications.update.await_args_list[0].args[0]
        assert written_app.id == 1
        assert svc._applications.update.await_args_list[0].args[1]["allocated_percentage"] == Decimal("41.67")

    @pytest.mark.asyncio
    async def test_first_assignment_funds_reserved_applications(self) -> None:
        """AI4IDS-3975: Applications created while the Institution had no
        budget hold a reserved percentage but a NULL ₹. The Institution's
        first assignment derives each one's ₹ from its reserved percentage,
        so Keys can be created under it."""
        svc = _svc()
        app1 = _application(1, allocated_budget=None, allocated_percentage=Decimal("50"))
        app2 = _application(2, allocated_budget=None, allocated_percentage=Decimal("30"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app1, app2])
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, keys_recomputed, snapshot_writes = (
                await svc.cascade_tenant_budget_revision(
                    101, Decimal("100000"), _user(), None, fund_reservations=True
                )
            )

        assert applications_recomputed == 2
        assert (keys_recomputed, snapshot_writes) == (0, {})
        updates_by_app = {
            call.args[0].id: call.args[1] for call in svc._applications.update.await_args_list
        }
        assert updates_by_app[1]["allocated_budget"] == Decimal("50000.00")
        assert updates_by_app[1]["allocated_percentage"] == Decimal("50.00")
        assert updates_by_app[2]["allocated_budget"] == Decimal("30000.00")
        assert updates_by_app[2]["allocated_percentage"] == Decimal("30.00")

    @pytest.mark.asyncio
    async def test_first_assignment_skips_inactive_and_unreserved_applications(self) -> None:
        """Only an ACTIVE Application with a reserved percentage is funded:
        one with no percentage at all, or one that's INACTIVE, is left
        unwritten."""
        svc = _svc()
        reserved = _application(1, allocated_budget=None, allocated_percentage=Decimal("40"))
        unreserved = _application(2, allocated_budget=None, allocated_percentage=None)
        inactive = _application(
            3, allocated_budget=None, allocated_percentage=Decimal("20"),
            status=ApplicationStatus.INACTIVE,
        )
        svc._applications.lock_tenant_applications = AsyncMock(
            return_value=[reserved, unreserved, inactive]
        )
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, _, _ = await svc.cascade_tenant_budget_revision(
                101, Decimal("1000"), _user(), None, fund_reservations=True
            )

        assert applications_recomputed == 1
        svc._applications.update.assert_awaited_once()
        written_app, data = svc._applications.update.await_args.args
        assert written_app.id == 1
        assert data["allocated_budget"] == Decimal("400.00")

    @pytest.mark.asyncio
    async def test_first_assignment_rejected_when_reservations_exceed_the_new_total(self) -> None:
        """Reservations are funded through resolve_level, so they still have
        to fit inside the new total: 70% + 50% can't both be funded."""
        svc = _svc()
        app1 = _application(1, allocated_budget=None, allocated_percentage=Decimal("70"))
        app2 = _application(2, allocated_budget=None, allocated_percentage=Decimal("50"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app1, app2])
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        new_total, user = Decimal("100000"), _user()

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.cascade_tenant_budget_revision(
                    101, new_total, user, None, fund_reservations=True
                )

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._applications.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_first_assignment_funds_reservations_stored_at_zero_rupees(self) -> None:
        """An Application reserved while the Institution's budget was ₹0
        (not NULL) is stored with ₹0. It is just as unfunded as a NULL one,
        so the first non-zero budget funds it too. A ₹0 Application with a
        0% reservation has nothing to fund and is left alone."""
        svc = _svc()
        at_zero = _application(1, allocated_budget=Decimal("0"), allocated_percentage=Decimal("50"))
        zero_pct = _application(2, allocated_budget=Decimal("0"), allocated_percentage=Decimal("0"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[at_zero, zero_pct])
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            await svc.cascade_tenant_budget_revision(
                101, Decimal("1000"), _user(), None, fund_reservations=True
            )

        funded = [
            call.args[1] for call in svc._applications.update.await_args_list
            if call.args[0].id == 1
        ]
        assert funded[0]["allocated_budget"] == Decimal("500.00")
        assert funded[0]["allocated_percentage"] == Decimal("50.00")

    @pytest.mark.asyncio
    async def test_first_assignment_keeps_the_reserved_percentage_on_a_small_budget(self) -> None:
        """12.5% of ₹1 is ₹0.12 once rounded down, which reads back as
        12.00%. The stored % stays the 12.5% the admin reserved."""
        svc = _svc()
        app = _application(1, allocated_budget=None, allocated_percentage=Decimal("12.5"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app])
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            await svc.cascade_tenant_budget_revision(
                101, Decimal("1"), _user(), None, fund_reservations=True
            )

        funded = svc._applications.update.await_args_list[0].args[1]
        assert funded["allocated_budget"] == Decimal("0.12")
        assert funded["allocated_percentage"] == Decimal("12.5")

    @pytest.mark.asyncio
    async def test_first_assignment_accepts_a_100_percent_split_that_does_not_divide_evenly(self) -> None:
        """33.33% + 33.33% + 33.34% of ₹12,550 rounded half up is ₹12,550.01,
        a paisa over the budget. Each share is rounded down instead, so the
        split fits and the assignment succeeds."""
        svc = _svc()
        apps = [
            _application(1, allocated_budget=None, allocated_percentage=Decimal("33.33")),
            _application(2, allocated_budget=None, allocated_percentage=Decimal("33.33")),
            _application(3, allocated_budget=None, allocated_percentage=Decimal("33.34")),
        ]
        svc._applications.lock_tenant_applications = AsyncMock(return_value=apps)
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[])

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            applications_recomputed, _, _ = await svc.cascade_tenant_budget_revision(
                101, Decimal("12550"), _user(), None, fund_reservations=True
            )

        assert applications_recomputed == 3
        updates_by_app = {
            call.args[0].id: call.args[1] for call in svc._applications.update.await_args_list
        }
        assert updates_by_app[1]["allocated_budget"] == Decimal("4182.91")
        assert updates_by_app[2]["allocated_budget"] == Decimal("4182.91")
        assert updates_by_app[3]["allocated_budget"] == Decimal("4184.17")
        assert sum(u["allocated_budget"] for u in updates_by_app.values()) <= Decimal("12550")
        assert [updates_by_app[i]["allocated_percentage"] for i in (1, 2, 3)] == [
            Decimal("33.33"), Decimal("33.33"), Decimal("33.34"),
        ]

    @pytest.mark.asyncio
    async def test_no_applications_under_tenant_is_a_no_op(self) -> None:
        svc = _svc()
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[])

        result = await svc.cascade_tenant_budget_revision(
            101, Decimal("120000"), _user(), None
        )

        assert result == (0, 0, {})
        svc._applications.update.assert_not_awaited()


class TestApplicationScope:
    @pytest.mark.asyncio
    async def test_tenant_admin_of_different_tenant_masked_404(self) -> None:
        """Adversarial cross-tenant case (code review #5): a Tenant Admin
        of tenant 999 passes application_id=1, which actually belongs to
        tenant 101. The tenant used for the scope check must come from the
        Application row itself (application.tenant_id), never from
        anything the caller supplies — otherwise a Tenant Admin could
        reallocate another Institution's Application budget. Masked as 404
        (not 403), matching TestTenantScopeAuthAndShape's own
        test_tenant_admin_of_different_tenant_masked_404 one level up, so
        the caller can't distinguish "wrong tenant" from "doesn't exist"."""
        svc = _svc(roles=["TENANT ADMIN"])
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"), tenant_id=101)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_pct("50"))

        with pytest.raises(HTTPException) as exc:
            await svc.update_application_key_allocations(1, body, _user(tenant_id=999), None)

        assert exc.value.status_code == 404
        # Rejected before the row is ever locked or any Key is touched.
        svc._applications.get_by_id_for_update.assert_not_called()
        svc._api_keys.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_application_id_mismatch(self) -> None:
        svc = _svc()
        body = ApplicationBudgetAllocationRequest(application_id=2, allocation=_pct("50"))
        with pytest.raises(ValidationError) as exc:
            await svc.update_application_key_allocations(1, body, _user(), None)
        assert exc.value.code == "APPLICATION_ID_MISMATCH"

    @pytest.mark.asyncio
    async def test_application_not_found(self) -> None:
        svc = _svc()
        svc._applications.get_by_id = AsyncMock(return_value=None)
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_pct("50"))
        with pytest.raises(EntityNotFoundError):
            await svc.update_application_key_allocations(1, body, _user(), None)

    @pytest.mark.asyncio
    async def test_application_deleted_between_unlocked_lookup_and_lock_is_not_found(self) -> None:
        """get_by_id (unlocked) finds it; get_by_id_for_update (the actual
        lock attempt) returns None because the row is gone by then — must
        not silently fall back to the earlier, now-stale unlocked object."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=None)
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_pct("50"))
        with pytest.raises(EntityNotFoundError):
            await svc.update_application_key_allocations(1, body, _user(), None)

    @pytest.mark.asyncio
    async def test_application_with_no_budget_set_rejected(self) -> None:
        svc = _svc()
        app = _application(1, allocated_budget=None, allocated_percentage=None)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_pct("50"))
        with pytest.raises(ValidationError) as exc:
            await svc.update_application_key_allocations(1, body, _user(), None)
        assert exc.value.code == "APPLICATION_BUDGET_NOT_SET"

    @pytest.mark.asyncio
    async def test_application_allocation_must_match_current_value(self) -> None:
        """This endpoint is echo-only for the Application's own allocation —
        it never changes an Application's share of the Tenant. Submitting a
        different percentage than what's stored is rejected outright."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_pct("40"))
        with pytest.raises(ValidationError) as exc:
            await svc.update_application_key_allocations(1, body, _user(), None)
        assert exc.value.code == "APPLICATION_ALLOCATION_MISMATCH"

    @pytest.mark.asyncio
    async def test_application_allocation_matching_current_fixed_value_is_accepted(self) -> None:
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[])
        body = ApplicationBudgetAllocationRequest(application_id=1, allocation=_fixed("50000"))
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_application_key_allocations(1, body, _user(), None)
        assert data.allocation == AllocationValue(type="FIXED", value=Decimal("50000"))

    @pytest.mark.asyncio
    async def test_direct_key_reduction_leaves_untouched_sibling_in_response(self) -> None:
        """Key 12 isn't listed and isn't re-fit (resizing one Key never
        moves another) — but it's still merged back into the response
        from its current DB values, since
        the contract returns every Key. Reducing Key 11 to 25000 leaves
        the freed 5000 (30000+20000=50000 was fully allocated) genuinely
        unallocated, not given to Key 12."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("25000"))],
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_application_key_allocations(1, body, _user(), None)

        assert data.application_id == 1
        by_id = {row.api_key_id: row for row in data.api_keys}
        assert set(by_id) == {11, 12}
        assert by_id[11].allocated_budget == Decimal("25000.00")
        assert by_id[11].allocation == AllocationValue(type="FIXED", value=Decimal("25000.00"))
        # Untouched sibling — merged back from its current DB values, still PERCENTAGE.
        assert by_id[12].allocated_budget == Decimal("20000.00")
        assert by_id[12].allocation == AllocationValue(type="PERCENTAGE", value=Decimal("40"))
        svc._api_keys.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_growing_a_key_beyond_available_headroom_is_blocked(self) -> None:
        """The exact scenario "siblings never move" exists for at this edge:
        Key 1 + Key 2 already sum to the Application's full 50000 (fully
        allocated). Growing Key 1 to 35000 would require shrinking Key 2 —
        instead the whole call is rejected, and neither Key's ₹ moves."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("35000"))],
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_application_key_allocations(1, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoked_sibling_is_excluded_not_refit_and_freed_room_stays_unallocated(
        self,
    ) -> None:
        """A revoked Key is terminal — it's excluded from the response
        entirely, unlike an active unlisted sibling (which is merged back
        in from its current DB values — see
        test_direct_key_reduction_leaves_untouched_sibling_in_response).
        Key 12's own stale allocated_budget never changes either way."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(
            12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"),
            is_active=False,
        )
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("25000"))],
        )
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_application_key_allocations(1, body, _user(), None)

        by_id = {row.api_key_id: row for row in data.api_keys}
        assert set(by_id) == {11}  # revoked Key 12 excluded entirely, not merged back in
        assert by_id[11].allocated_budget == Decimal("25000.00")
        svc._api_keys.update.assert_awaited_once()  # only Key 11 ever written

    @pytest.mark.asyncio
    async def test_explicit_edit_targeting_a_revoked_key_rejected(self) -> None:
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(
            12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"),
            is_active=False,
        )
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.get_by_id = AsyncMock(return_value=key2)

        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[APIKeyAllocationRow(api_key_id=12, allocation=_fixed("15000"))],
        )
        with pytest.raises(ValidationError) as exc:
            await svc.update_application_key_allocations(1, body, _user(), None)
        assert exc.value.code == "API_KEY_REVOKED"


class TestSingleApiKeyScope:
    @pytest.mark.asyncio
    async def test_tenant_admin_of_different_tenant_masked_404(self) -> None:
        """Adversarial cross-tenant case (code review #5): a Tenant Admin
        of tenant 999 targets api_key_id=11, whose owning Application
        actually belongs to tenant 101. The scope check derives the tenant
        from key -> application.tenant_id — the caller never supplies a
        tenant_id anywhere in this request, so there's no field to spoof;
        the guard is entirely about not trusting the ROUTE (application_id
        isn't even part of this endpoint's path) and always re-deriving
        ownership from the DB rows themselves."""
        svc = _svc(roles=["TENANT ADMIN"])
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"), tenant_id=101)
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("70"))

        with pytest.raises(HTTPException) as exc:
            await svc.update_single_api_key_allocation(11, body, _user(tenant_id=999), None)

        assert exc.value.status_code == 404
        svc._applications.get_by_id_for_update.assert_not_called()
        svc._api_keys.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_key_id_mismatch(self) -> None:
        svc = _svc()
        body = APIKeyBudgetAllocationRequest(api_key_id=99, allocation=_pct("50"))
        with pytest.raises(ValidationError) as exc:
            await svc.update_single_api_key_allocation(11, body, _user(), None)
        assert exc.value.code == "KEY_ID_MISMATCH"

    @pytest.mark.asyncio
    async def test_unknown_key_not_found(self) -> None:
        svc = _svc()
        svc._api_keys.get_by_id = AsyncMock(return_value=None)
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("50"))
        with pytest.raises(EntityNotFoundError):
            await svc.update_single_api_key_allocation(11, body, _user(), None)

    @pytest.mark.asyncio
    async def test_resolves_via_the_keys_own_application_and_returns_full_parent(self) -> None:
        """No application_id is given by the caller at all — it's derived
        from the Key itself. Response is the complete parent Application,
        siblings included, same shape as the Application-level endpoint.
        60% + 30% = 90%, leaving 10% (5000) genuinely unallocated headroom
        — Key 1 growing from 60% to 70% draws exactly that (+5000) without
        touching Key 2 at all (siblings never move, an explicit edit only
        ever draws on unallocated room)."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("15000"), allocated_percentage=Decimal("30"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("70"))
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_single_api_key_allocation(11, body, _user(), None)

        assert data.application_id == 1
        assert data.allocation == AllocationValue(type="PERCENTAGE", value=Decimal("50"))
        assert data.allocated_budget == Decimal("50000")
        by_id = {row.api_key_id: row for row in data.api_keys}
        assert by_id[11].allocated_budget == Decimal("35000.00")
        assert by_id[12].allocated_budget == Decimal("15000.00")  # untouched, merged back in
        svc._api_keys.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_growing_a_key_beyond_headroom_via_single_key_endpoint_is_blocked(
        self,
    ) -> None:
        """Same rejection as the Application-level endpoint's own headroom
        test, via the single-Key endpoint: Key 1 + Key 2 already fill the
        Application (30000+15000... plus this fixture's own 5000 slack is
        removed by pre-allocating Key 2 to fill it), so growing Key 1
        beyond what's left is rejected rather than shrinking Key 2."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        key2 = _key(12, 1, allocated_budget=Decimal("20000"), allocated_percentage=Decimal("40"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("70"))
        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_single_api_key_allocation(11, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_application_not_found_for_key(self) -> None:
        svc = _svc()
        key1 = _key(11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=None)
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("70"))
        with pytest.raises(EntityNotFoundError):
            await svc.update_single_api_key_allocation(11, body, _user(), None)

    @pytest.mark.asyncio
    async def test_revoked_key_itself_rejected(self) -> None:
        """A revoked Key is terminal, no reissue — its own Budget allocation
        can't be edited at all via this endpoint, regardless of siblings."""
        svc = _svc()
        key1 = _key(
            11, 1, allocated_budget=Decimal("30000"), allocated_percentage=Decimal("60"),
            is_active=False,
        )
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("70"))
        with pytest.raises(ValidationError) as exc:
            await svc.update_single_api_key_allocation(11, body, _user(), None)
        assert exc.value.code == "API_KEY_REVOKED"


class TestSyncKeyExhaustionFlags:
    """_sync_key_exhaustion_flags: after write_budget_snapshot persists new
    ceilings, each changed Key's own budget-exhausted cache flag is
    recomputed from that new ceiling and its already-known usage —
    otherwise an allocation edit that resolves a Key's ceiling down to (or
    below) its current usage leaves the enforcement flag exactly where it
    was, letting every request in between through."""

    @pytest.mark.asyncio
    async def test_noop_when_no_api_key_service_was_injected(self) -> None:
        """Optional collaborator — existing direct-construction callers
        that don't supply one must not crash."""
        svc = _svc()  # api_key_service=None by default
        await svc._sync_key_exhaustion_flags(
            {11: Decimal("0")}, {11: (Decimal("100"), Decimal("500"))}
        )
        # No assertion beyond "didn't raise" — there's no mock to inspect.

    @pytest.mark.asyncio
    async def test_noop_when_nothing_was_written(self) -> None:
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        await svc._sync_key_exhaustion_flags({}, {11: (Decimal("100"), Decimal("500"))})
        api_key_service.set_budget_exhausted_for_keys.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_splits_keys_into_exhausted_and_cleared_batches(self) -> None:
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        snapshot_writes = {
            11: Decimal("0"),       # used >= new_snap (0 >= 0) -> exhausted
            12: Decimal("100"),     # used (150) >= new_snap (100) -> exhausted
            13: Decimal("500"),     # used (100) < new_snap (500) -> cleared
        }
        usage_map = {
            11: (Decimal("0"), Decimal("0")),
            12: (Decimal("150"), Decimal("100")),
            13: (Decimal("100"), Decimal("500")),
        }

        await svc._sync_key_exhaustion_flags(snapshot_writes, usage_map)

        calls = {
            tuple(sorted(call.args[0])): call.args[1]
            for call in api_key_service.set_budget_exhausted_for_keys.await_args_list
        }
        assert calls[(11, 12)] is True
        assert calls[(13,)] is False

    @pytest.mark.asyncio
    async def test_key_with_no_usage_yet_and_a_zero_new_ceiling_is_exhausted(self) -> None:
        """A Key that's never been billed (absent from usage_map, used
        defaults to 0) but is resolved to a 0 ceiling is still exhausted —
        0 >= 0."""
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)

        await svc._sync_key_exhaustion_flags({11: Decimal("0")}, {})

        api_key_service.set_budget_exhausted_for_keys.assert_awaited_once_with([11], True)

    @pytest.mark.asyncio
    async def test_explicitly_funding_a_never_configured_key_clears_it(self) -> None:
        """The self-heal path for a Key created with allocated_budget=None
        (flagged budget-exhausted at creation now that "intentionally
        uncapped Application" is no longer a valid escape hatch, or seeded
        under a Tenant that had no Budget at all): the moment an admin
        explicitly gives this Key its own real ₹ share via a Budget
        Allocation edit, it resolves to a genuine ceiling and lands in
        snapshot_writes, clearing the flag through the exact same
        _sync_key_exhaustion_flags path every other allocation edit uses —
        no separate mechanism needed."""
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=None, allocated_percentage=None)
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()

        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_fixed("20000"))
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            await svc.update_single_api_key_allocation(11, body, _user(), None)

        api_key_service.set_budget_exhausted_for_keys.assert_awaited_once_with([11], False)

    @pytest.mark.asyncio
    async def test_funding_a_never_funded_application_alone_does_not_auto_fund_its_keys(
        self,
    ) -> None:
        """An admin funds the Application itself for the FIRST time (never
        touching the Key directly), via the tenant-level endpoint. A
        parent's own resize — including its first-ever funding — must
        NEVER move a child's own ₹ automatically (see
        cascade_tenant_budget_revision's docstring): Key 11 stays at its
        current None/0 ₹ and budget-exhausted, exactly like every other
        un-listed Key under a resized Application, until an Admin
        explicitly allocates it its own real ₹ (test above,
        test_explicitly_funding_a_never_configured_key_clears_it)."""
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        app = _application(1, allocated_budget=None, allocated_percentage=Decimal("0"))
        key1 = _key(11, 1, allocated_budget=None, allocated_percentage=Decimal("50"))
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app])
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()

        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_fixed("30000"))]
        )
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        app_row = next(row for row in data if row.application_id == 1)
        key_row = next(r for r in app_row.api_keys if r.api_key_id == 11)
        assert key_row.allocated_budget == Decimal("0")
        # _build_key_response reports None as 0 (`key.allocated_budget or
        # 0`) regardless of whether anything was actually written — the
        # assertion above alone would pass even if the never-funded Key's
        # stored percentage had been wrongly zeroed out. Assert the actual
        # write instead: Key 11's allocated_percentage (an Admin's existing
        # reservation, never backed by ₹) must stay exactly 50, and no
        # write happens for it at all — not one with allocated_percentage=0.
        assert key_row.allocation == AllocationValue(type="PERCENTAGE", value=Decimal("50"))
        svc._api_keys.update.assert_not_awaited()
        # Key 11's ₹ never moved, so it never lands in the budget_usage
        # snapshot write-through, so its exhaustion flag never gets synced
        # by this call either — it stays exhausted from creation.
        api_key_service.set_budget_exhausted_for_keys.assert_not_awaited()
        write_snap.assert_awaited_once_with({}, None)


class TestExhaustionFlagSyncWiredIntoEachEndpoint:
    """One test per Budget Allocation endpoint, confirming
    _sync_key_exhaustion_flags is actually called as part of the real
    flow (not just correct in isolation) — each endpoint populates
    snapshot_writes/usage_map slightly differently, so this pins the call
    site itself, not just the helper's own logic."""

    @pytest.mark.asyncio
    async def test_single_key_endpoint_flags_a_key_resolved_to_or_below_its_usage(self) -> None:
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("35000"), allocated_percentage=Decimal("70"))
        key2 = _key(12, 1, allocated_budget=Decimal("15000"), allocated_percentage=Decimal("30"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()

        # Shrink Key 1 (35000 -> 30000, a real change) down to exactly its
        # own usage (30000) — resolved ceiling == consumed, so it's
        # exhausted the instant this commits.
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_fixed("30000"))
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={11: (Decimal("30000"), Decimal("30000"))}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            await svc.update_single_api_key_allocation(11, body, _user(), None)

        api_key_service.set_budget_exhausted_for_keys.assert_awaited_once_with([11], True)

    @pytest.mark.asyncio
    async def test_application_level_endpoint_flags_an_exhausted_key(self) -> None:
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("35000"), allocated_percentage=Decimal("70"))
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1])

        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("30000"))],
        )
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={11: (Decimal("30000"), Decimal("30000"))}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            await svc.update_application_key_allocations(1, body, _user(), None)

        api_key_service.set_budget_exhausted_for_keys.assert_awaited_once_with([11], True)

    @pytest.mark.asyncio
    async def test_tenant_level_endpoint_flags_an_exhausted_key_under_a_resized_application(
        self,
    ) -> None:
        api_key_service = AsyncMock()
        svc = _svc(api_key_service=api_key_service)
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("40000"), allocated_percentage=Decimal("80"))
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        svc._applications.lock_tenant_applications = AsyncMock(return_value=[app])
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1])

        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_fixed("30000"),
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_fixed("30000"))],
                )
            ]
        )
        with patch(
            "app.services.budget_usage.fetch_budget_usage",
            AsyncMock(return_value={11: (Decimal("30000"), Decimal("30000"))}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            await svc.update_tenant_application_allocations(101, body, _user(), None)

        api_key_service.set_budget_exhausted_for_keys.assert_awaited_once_with([11], True)


class TestExplicitKeyAllocationMustBePositive:
    """Review finding: POST /auth/api-keys rejects a 0 allocation, but every
    Budget Allocation endpoint accepted {value: 0} for a Key and persisted
    0% / ₹0 — turning a live Key into the dead "Active" Key create refuses
    to issue. The exact scenario: Key 11 created at 50% (₹25000) of a
    ₹50000 Application, then edited to 0."""

    @staticmethod
    def _key_edit_svc():
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("50000"), allocated_percentage=Decimal("50"))
        key1 = _key(11, 1, allocated_budget=Decimal("25000"), allocated_percentage=Decimal("50"))
        key2 = _key(12, 1, allocated_budget=Decimal("10000"), allocated_percentage=Decimal("20"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1, key2])
        svc._api_keys.update = AsyncMock()
        return svc

    @pytest.mark.asyncio
    @pytest.mark.parametrize("allocation", [_pct("0"), _fixed("0"), _pct("0.00")])
    async def test_single_key_endpoint_rejects_zero(self, allocation) -> None:
        svc = self._key_edit_svc()
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=allocation)

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await svc.update_single_api_key_allocation(11, body, _user(), None)

        assert exc.value.code == "BUDGET_TOO_SMALL"
        svc._api_keys.update.assert_not_awaited()
        write_snap.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_application_endpoint_rejects_zero_for_a_listed_key(self) -> None:
        svc = self._key_edit_svc()
        body = ApplicationBudgetAllocationRequest(
            application_id=1,
            allocation=_pct("50"),
            api_keys=[
                APIKeyAllocationRow(api_key_id=12, allocation=_pct("30")),  # a valid sibling edit
                APIKeyAllocationRow(api_key_id=11, allocation=_pct("0")),
            ],
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            with pytest.raises(ValidationError) as exc:
                await svc.update_application_key_allocations(1, body, _user(), None)

        assert exc.value.code == "BUDGET_TOO_SMALL"
        # Rejected before anything is written — the valid sibling row too.
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_tenant_endpoint_rejects_zero_for_a_nested_key(self) -> None:
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        key1 = _key(11, 1, allocated_budget=Decimal("25000"), allocated_percentage=Decimal("50"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=_three_apps())
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()
        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_pct("50"),
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_pct("0"))],
                )
            ]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "BUDGET_TOO_SMALL"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_percentage_rounding_to_zero_rupees_is_rejected(self) -> None:
        """0.01% of a ₹1 Application quantizes to ₹0.00 — same dead Key."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("1.00"), allocated_percentage=Decimal("1"))
        key1 = _key(11, 1, allocated_budget=Decimal("0.50"), allocated_percentage=Decimal("50"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("0.01"))

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_single_api_key_allocation(11, body, _user(), None)

        assert exc.value.code == "BUDGET_TOO_SMALL"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_key_edit_under_zero_rupee_application_is_rejected(self) -> None:
        """_load_and_lock_application only rejects a NULL Application
        Budget; a ₹0 one must be rejected for an explicit Key edit too."""
        svc = _svc()
        app = _application(1, allocated_budget=Decimal("0"), allocated_percentage=Decimal("0"))
        key1 = _key(11, 1, allocated_budget=Decimal("0"), allocated_percentage=Decimal("50"))
        svc._api_keys.get_by_id = AsyncMock(return_value=key1)
        svc._applications.get_by_id = AsyncMock(return_value=app)
        svc._applications.get_by_id_for_update = AsyncMock(return_value=app)
        svc._api_keys.list_by_application = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("50"))

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})):
            with pytest.raises(ValidationError) as exc:
                await svc.update_single_api_key_allocation(11, body, _user(), None)

        assert exc.value.code == "APPLICATION_BUDGET_NOT_SET"
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_application_shrink_to_zero_with_active_keys_is_blocked(self) -> None:
        """Review finding: setting an Application to 0% with no Key rows
        skipped the explicit-row guard and re-fit every unlisted Key to ₹0
        — an Active ₹0 Key reached via the parent. Now rejected outright:
        its Keys still hold 25000."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        key1 = _key(11, 1, allocated_budget=Decimal("25000"), allocated_percentage=Decimal("50"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=_three_apps())
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("0"))]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        assert "25000" in exc.value.message
        svc._api_keys.update.assert_not_awaited()
        svc._db.commit.assert_not_awaited()
        write_snap.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_application_shrink_to_zero_after_revoking_its_keys_is_allowed(self) -> None:
        """The supported path: revoke the Keys first, then zero the
        Application. A revoked Key's ceiling no longer blocks the resize."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        revoked = _key(
            11, 1, allocated_budget=Decimal("25000"), allocated_percentage=Decimal("50"),
            is_active=False,
        )
        svc._applications.lock_tenant_applications = AsyncMock(return_value=_three_apps())
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[revoked])
        svc._api_keys.update = AsyncMock()
        body = TenantBudgetAllocationRequest(
            applications=[ApplicationAllocationRow(application_id=1, allocation=_pct("0"))]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert next(r for r in data if r.application_id == 1).allocated_budget == Decimal("0.00")
        svc._api_keys.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_positive_key_edit_still_allowed(self) -> None:
        svc = self._key_edit_svc()
        body = APIKeyBudgetAllocationRequest(api_key_id=11, allocation=_pct("10"))

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            data = await svc.update_single_api_key_allocation(11, body, _user(), None)

        by_id = {row.api_key_id: row for row in data.api_keys}
        assert by_id[11].allocated_budget == Decimal("5000.00")
        svc._api_keys.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_resize_plus_nested_zero_key_commits_nothing(self) -> None:
        """Adversarial: App A is resized 50% -> 40% (Phase 1 stages that
        write) and the same call sets its Key 11 to 0. The Key check runs
        in Phase 2, after the Application write is flushed — the call must
        still fail before _finalize commits, so the resize is rolled back
        with it rather than half-applied."""
        svc = _svc()
        svc._tenants.get_by_id_for_update = AsyncMock(return_value=_tenant())
        key1 = _key(11, 1, allocated_budget=Decimal("25000"), allocated_percentage=Decimal("50"))
        svc._applications.lock_tenant_applications = AsyncMock(return_value=_three_apps())
        svc._applications.update = AsyncMock()
        svc._api_keys.list_by_applications = AsyncMock(return_value=[key1])
        svc._api_keys.update = AsyncMock()
        body = TenantBudgetAllocationRequest(
            applications=[
                ApplicationAllocationRow(
                    application_id=1,
                    allocation=_pct("40"),
                    api_keys=[APIKeyAllocationRow(api_key_id=11, allocation=_pct("0"))],
                )
            ]
        )

        with patch("app.services.budget_usage.fetch_budget_usage", AsyncMock(return_value={})), \
             patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await svc.update_tenant_application_allocations(101, body, _user(), None)

        assert exc.value.code == "BUDGET_TOO_SMALL"
        svc._applications.update.assert_awaited()  # Phase 1 did stage the resize...
        svc._db.commit.assert_not_awaited()  # ...but nothing was committed
        svc._api_keys.update.assert_not_awaited()
        write_snap.assert_not_awaited()
