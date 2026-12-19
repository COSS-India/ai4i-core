"""create_api_key: the allocation-cap lock ordering, and the inference-only
permission restriction — both closing gaps a reviewer found with nothing
pinning them (a later refactor could silently reintroduce either with a
green build otherwise).
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import ValidationError
from app.models.application import Application, ApplicationStatus
from app.models.tenant import Tenant, TenantStatus
from app.schemas.api_key import CreateAPIKeyRequest
from app.services.api_key_service import APIKeyService


def _application(*, tenant_id: int = 1, allocated_budget=Decimal("100000.00")) -> Application:
    # Funded by default: Budget Allocation is mandatory, so every
    # successful create needs an Application with a positive Budget. Tests
    # of the unfunded case pass allocated_budget=None / Decimal("0").
    return Application(
        id=1, tenant_id=tenant_id, name="Test App",
        status=ApplicationStatus.ACTIVE, allocated_budget=allocated_budget,
    )


def _tenant(*, tier_id=uuid4(), allocated_budget=None) -> Tenant:
    return Tenant(
        id=1, name="Acme", organisation="Acme",
        email="test-contact@example.invalid", status=TenantStatus.ACTIVE, tier_id=tier_id,
        allocated_budget=allocated_budget,
    )


def _service(*, applications=None, tenants=None) -> tuple:
    repo = AsyncMock()
    repo.get_permission_ids_by_names = AsyncMock(return_value={})
    cache = AsyncMock()
    applications = applications if applications is not None else AsyncMock()
    tenants = tenants if tenants is not None else AsyncMock()
    svc = APIKeyService(repo, cache, application_repo=applications, tenant_repo=tenants)
    return svc, repo, applications, tenants


class TestAllocationCapLockOrdering:
    """Pins the fix for the over-allocation race: the application row must
    be locked (get_by_id_for_update) before the existing total is summed,
    and both must happen before the key is persisted — see
    ApplicationRepository.get_by_id_for_update's docstring. Mirrors the
    existing get_by_id_for_update.assert_not_called()/call-order pattern in
    test_tenant_status_transitions.py."""

    @pytest.mark.asyncio
    async def test_lock_acquired_before_sum_when_allocating(self) -> None:
        application = _application()
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("10"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        call_order: list[str] = []
        applications.get_by_id_for_update.side_effect = lambda *_: call_order.append("lock") or application
        applications.sum_api_key_allocated_percentage.side_effect = (
            lambda *_: call_order.append("sum") or Decimal("10")
        )

        await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("20"),
            caller_tenant_id=1,
        )

        applications.get_by_id_for_update.assert_awaited_once_with(1)
        applications.sum_api_key_allocated_percentage.assert_awaited_once_with(1)
        assert call_order == ["lock", "sum"]

    @pytest.mark.asyncio
    async def test_over_allocation_still_rejected(self) -> None:
        application = _application()
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("90"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("20"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        repo.create.assert_not_called()


class TestBudgetAllocationMandatory:
    """Budget Allocation is mandatory when creating an API Key: the admin
    must give a positive allocated_percentage or budget that fits within
    the Application's available Budget, and the server must never assign
    the Application's remaining Budget on its own."""

    _SAME_ROW = object()

    @classmethod
    def _svc(
        cls, application, *, locked_application=_SAME_ROW, existing_keys=(), pct_sum=Decimal("0")
    ):
        # locked_application defaults to "the lock returns the same row";
        # pass None explicitly to simulate the row vanishing before the lock.
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(
            return_value=application if locked_application is cls._SAME_ROW else locked_application
        )
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=pct_sum)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(
            return_value=_tenant(allocated_budget=Decimal("100000"))
        )
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=list(existing_keys))
        return svc, repo, applications

    @staticmethod
    async def _create(svc, **allocation):
        return await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            caller_tenant_id=1,
            **allocation,
        )

    @pytest.mark.asyncio
    async def test_exact_bug_omitting_allocation_no_longer_auto_assigns_remaining_budget(self) -> None:
        """The exact bug: a 50000 Application with one active Key at 30%
        (15000). Omitting both fields used to create a Key silently seeded
        with the remaining 35000. It must now be rejected, with nothing
        persisted and no remaining-budget computation run at all."""
        application = _application(allocated_budget=Decimal("50000"))
        existing_key = MagicMock(
            id=501, is_active=True, allocated_budget=Decimal("15000"),
            allocated_percentage=Decimal("30"),
        )
        svc, repo, applications = self._svc(
            application, existing_keys=[existing_key], pct_sum=Decimal("30")
        )

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage", new=AsyncMock()
        ) as fetch_usage, patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await self._create(svc)

        assert exc.value.code == "ALLOCATION_REQUIRED"
        repo.create.assert_not_awaited()
        applications.get_by_id_for_update.assert_not_awaited()
        fetch_usage.assert_not_awaited()
        write_snap.assert_not_awaited()
        svc._cache.set_api_key_cache.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_omitting_allocation_under_fully_committed_application_is_rejected(self) -> None:
        """Previously created a ₹0 "exhausted" Key instead of failing."""
        application = _application(allocated_budget=Decimal("50000"))
        svc, repo, _ = self._svc(application, pct_sum=Decimal("100"))

        with pytest.raises(ValidationError) as exc:
            await self._create(svc)

        assert exc.value.code == "ALLOCATION_REQUIRED"
        repo.create.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("application_budget", [None, Decimal("0"), Decimal("0.00")])
    async def test_percentage_under_unfunded_application_is_rejected(self, application_budget) -> None:
        """The exact percentage-path bug: 50% of an Application with no
        Budget (NULL) used to create an untracked no-ceiling Key; 50% of a
        ₹0 Application used to create a dead ₹0 Key. Both — even under a
        funded Tenant — must now be rejected with nothing persisted."""
        application = _application(allocated_budget=application_budget)
        svc, repo, _ = self._svc(application)

        with patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            with pytest.raises(ValidationError) as exc:
                await self._create(svc, allocated_percentage=Decimal("50"))

        assert exc.value.code == "APPLICATION_BUDGET_NOT_SET"
        repo.create.assert_not_awaited()
        write_snap.assert_not_awaited()
        svc._cache.set_api_key_cache.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unfunded_check_reads_the_locked_row_not_the_stale_unlocked_one(self) -> None:
        """Adversarial race: the unlocked read still shows a funded
        Application, but its Budget was reallocated to ₹0 before our lock
        was acquired. The decision must use the locked (current) row."""
        stale = _application(allocated_budget=Decimal("50000"))
        fresh = _application(allocated_budget=Decimal("0"))
        svc, repo, _ = self._svc(stale, locked_application=fresh)

        with pytest.raises(ValidationError) as exc:
            await self._create(svc, allocated_percentage=Decimal("50"))

        assert exc.value.code == "APPLICATION_BUDGET_NOT_SET"
        repo.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_application_deleted_before_lock_returns_404_not_stale_checks(self) -> None:
        """Exact review scenario: the unlocked read finds a funded
        Application, but the row is gone by the time it is locked
        (get_by_id_for_update -> None). Must 404 — not fall back to the
        stale unlocked row, pass every budget check on its ₹50000, and
        only fail later on the api_keys FK as a 500."""
        stale = _application(allocated_budget=Decimal("50000"))
        svc, repo, applications = self._svc(stale, locked_application=None)

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage", new=AsyncMock()
        ) as fetch_usage, patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            with pytest.raises(HTTPException) as exc:
                await self._create(svc, allocated_percentage=Decimal("50"))

        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == "APPLICATION_NOT_FOUND"
        applications.get_by_id_for_update.assert_awaited_once_with(1)
        # No check ran against the stale row, and nothing was persisted.
        applications.sum_api_key_allocated_percentage.assert_not_awaited()
        fetch_usage.assert_not_awaited()
        repo.create.assert_not_awaited()
        write_snap.assert_not_awaited()
        svc._cache.set_api_key_cache.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_percentage_rounding_to_zero_rupees_is_rejected(self) -> None:
        """0.01% of a ₹1 Application is ₹0.0001 — stored as ₹0.00 in the
        NUMERIC(15, 2) column, i.e. a dead Key. Mirrors the budget path's
        0.00% rejection."""
        application = _application(allocated_budget=Decimal("1.00"))
        svc, repo, _ = self._svc(application)

        with pytest.raises(ValidationError) as exc:
            await self._create(svc, allocated_percentage=Decimal("0.01"))

        assert exc.value.code == "BUDGET_TOO_SMALL"
        repo.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_explicit_zero_budget_is_rejected_at_the_service_layer(self) -> None:
        """The schema already rejects budget <= 0, but the service must not
        rely on every caller going through it."""
        svc, repo, applications = self._svc(_application())

        with pytest.raises(ValidationError) as exc:
            await self._create(svc, budget=Decimal("0"))

        assert exc.value.code == "BUDGET_TOO_SMALL"
        applications.get_by_id_for_update.assert_not_awaited()
        repo.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_valid_allocation_within_available_budget_is_created(self) -> None:
        application = _application(allocated_budget=Decimal("50000"))
        svc, repo, _ = self._svc(application, pct_sum=Decimal("30"))

        with patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            _raw, api_key, exhausted = await self._create(svc, allocated_percentage=Decimal("70"))

        assert api_key.allocated_percentage == Decimal("70")
        assert api_key.allocated_budget == Decimal("35000")
        assert exhausted is False
        write_snap.assert_awaited_once_with({api_key.id: Decimal("35000")}, None)
        repo.create.assert_awaited_once()

    @pytest.mark.parametrize(
        "allocation", [{"allocated_percentage": Decimal("-1")}, {"budget": Decimal("-1")}]
    )
    def test_request_schema_rejects_negative_allocation(self, allocation) -> None:
        with pytest.raises(PydanticValidationError):
            CreateAPIKeyRequest(
                key_name="test", permissions=["nmt.inference"], application_id=1, **allocation
            )

    @pytest.mark.parametrize(
        "allocation", [{"allocated_percentage": Decimal("0")}, {"budget": Decimal("0")}]
    )
    def test_request_schema_lets_zero_through_to_the_service(self, allocation) -> None:
        """0 must reach create_api_key so it gets BUDGET_TOO_SMALL — the
        schema only bounds negatives."""
        CreateAPIKeyRequest(
            key_name="test", permissions=["nmt.inference"], application_id=1, **allocation
        )


class TestZeroAllocationErrorShapeOverHttp:
    """Review finding: budget was gt=0 in the request schema, so
    POST /auth/api-keys {budget: 0} failed as a generic Pydantic 422 (a
    list, no code) while {allocated_percentage: 0} returned 422
    BUDGET_TOO_SMALL — the same mistake with two different error shapes.
    Sent through the real route and exception handlers, not just the
    service, since the bug was the schema short-circuiting the service."""

    @staticmethod
    def _client():
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.core.database import get_platform_core_db
        from app.core.exceptions import register_exception_handlers
        from app.dependencies.services import get_api_key_service
        from app.routes import api_key as api_key_routes

        svc, repo, applications, tenants = _service()
        applications.get_by_id = AsyncMock(return_value=_application())
        tenants.get_operational_fields = AsyncMock(return_value=_tenant())
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(api_key_routes.router)
        route = next(
            r for r in api_key_routes.router.routes
            if r.path == "/auth/api-keys" and "POST" in r.methods
        )
        role_dep = next(d.call for d in route.dependant.dependencies if d.name == "current_user")
        app.dependency_overrides[role_dep] = lambda: MagicMock(id=uuid4())
        app.dependency_overrides[get_api_key_service] = lambda: svc
        app.dependency_overrides[get_platform_core_db] = lambda: None
        return TestClient(app), repo, applications

    @pytest.mark.parametrize(
        "allocation", [{"budget": 0}, {"budget": "0.00"}, {"allocated_percentage": 0}]
    )
    def test_zero_returns_budget_too_small_for_either_field(self, allocation) -> None:
        client, repo, applications = self._client()

        with patch(
            "app.routes.api_key._resolve_caller_tenant_scope", return_value=None
        ):
            response = client.post(
                "/auth/api-keys",
                json={
                    "key_name": "k",
                    "permissions": ["nmt.inference"],
                    "application_id": 1,
                    **allocation,
                },
            )

        assert response.status_code == 422
        detail = response.json()["detail"]
        assert isinstance(detail, dict), detail  # named error, not a Pydantic list
        assert detail["code"] == "BUDGET_TOO_SMALL"
        applications.get_by_id_for_update.assert_not_awaited()
        repo.create.assert_not_awaited()

    def test_negative_budget_is_still_rejected_by_the_schema(self) -> None:
        client, repo, _ = self._client()

        response = client.post(
            "/auth/api-keys",
            json={"key_name": "k", "permissions": ["nmt.inference"], "application_id": 1, "budget": -1},
        )

        assert response.status_code == 422
        assert isinstance(response.json()["detail"], list)
        assert response.json()["detail"][0]["loc"] == ["body", "budget"]
        repo.create.assert_not_awaited()


class TestBudgetExpiredBlocksKeyCreation:
    """create_api_key must not hand out a new key against a tenant whose
    budget effective window has already ended — before this, nothing here
    ever looked at budget_effective_to at all: a key could be freely
    created (and would even work for its very first request, since
    /auth/validate's budget-expired Redis flag only gets set reactively by
    the next Kafka-billed message) for a tenant that was already expired.
    This checks tenants.budget_effective_to directly, not the Redis flag, so
    it can't have that same lag — see app.utils.budget_window."""

    @pytest.mark.asyncio
    async def test_expired_window_rejected_before_tier_check(self) -> None:
        """Checked ahead of NO_ACTIVE_TIER — a lapsed window is the more
        fundamental block, and cheaper (no further lookups needed either
        way, but this comes first in the method)."""
        application = _application()
        tenant = _tenant(tier_id=None)  # would ALSO fail NO_ACTIVE_TIER — proves ordering
        tenant.budget_effective_to = datetime.now(timezone.utc) - timedelta(days=1)
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("20"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "BUDGET_EXPIRED"
        repo.create.assert_not_called()
        applications.get_by_id_for_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_future_effective_to_is_allowed(self) -> None:
        application = _application()
        tenant = _tenant()
        tenant.budget_effective_to = datetime.now(timezone.utc) + timedelta(days=30)
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("20"),
            caller_tenant_id=1,
        )

        repo.create.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_effective_to_is_allowed(self) -> None:
        """None means no window was ever set (or a pre-fix row) — must not
        block key creation for every tenant that predates this feature."""
        application = _application()
        tenant = _tenant()
        tenant.budget_effective_to = None
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("20"),
            caller_tenant_id=1,
        )

        repo.create.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_naive_effective_to_treated_as_utc(self) -> None:
        application = _application()
        tenant = _tenant(tier_id=None)
        tenant.budget_effective_to = (datetime.now(timezone.utc) - timedelta(days=1)).replace(tzinfo=None)
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("20"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "BUDGET_EXPIRED"


class TestExplicitZeroAllocationRejected:
    """An explicit 0 means "a ₹0 ceiling," an "Active"-looking Key that can
    never spend anything. Rejected (before the application row is locked)
    the same way BUDGET_TOO_SMALL already rejects a `budget` that rounds to
    0.00% derived from a tiny amount."""

    @pytest.mark.asyncio
    async def test_explicit_zero_percentage_is_rejected(self) -> None:
        application = _application()
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("0"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "BUDGET_TOO_SMALL"
        applications.get_by_id_for_update.assert_not_called()
        repo.create.assert_not_called()


class TestCommittedTotalCountsActiveCeilingsAndRevokedSpend:
    """ALLOCATION_TOTAL_EXCEEDED above only weighs ACTIVE keys'
    allocated_percentage — it verifies ceilings sum to <=100%, but that's
    silent on ₹ once a revoked key's spend is added back into the picture.
    The BUDGET_OVERCOMMITTED check mirrors AllocationService's full
    two-half contract: each ACTIVE key is charged the greater of its own
    PERCENTAGE-derived ceiling (still reserved, whether spent or not) or
    what it's actually spent (an over-exhausted key, from the
    one-call-past-budget design, can overshoot its own allocated_budget);
    each REVOKED key is charged only its consumed spend (its ceiling is no
    longer reserved, but the spend is real and permanent). Missing the
    revoked half lets revoking an overspent key and creating a fresh one
    erase the overspend from every check this function runs; missing the
    active half leaves an active sibling's still-unspent — but already
    promised — ceiling invisible. Percentage-derived, not
    key.allocated_budget, on purpose: allocated_budget is kept as the exact
    ₹ a currency-path create/resize was given, which can disagree with its
    OWN stored allocated_percentage by up to allocated_budget / 20000 —
    measuring this check in raw ₹ would put it on a different basis than
    ALLOCATION_TOTAL_EXCEEDED and the frontend's available-percentage
    figure, both of which are percent-based, and could reject a Key
    allocated exactly the remaining share those checks just approved."""

    @pytest.mark.asyncio
    async def test_active_key_created_via_the_currency_path_is_charged_its_percentage_not_its_exact_rupees(
        self,
    ) -> None:
        """The reviewer's rounding-drift scenario: a 30,000 Application
        budget holds one active key created with budget=1000 — stored as
        allocated_percentage=3.33 (rounded) and allocated_budget=1000
        (kept exact, NOT re-derived from the rounded percentage — see the
        currency-path comment in create_api_key). A new key requesting the
        entire remaining 96.67% must succeed: charging the active key its
        raw ₹1000 would leave only 30000 - 1000 - 29001 = -1 of headroom
        and wrongly reject it; charging it its percentage-derived ceiling
        (3.33% of 30000 = 999.00) puts this check on the same percent basis
        as ALLOCATION_TOTAL_EXCEEDED (3.33 + 96.67 = 100.00, which already
        passed) and the request fits exactly."""
        application = _application(allocated_budget=Decimal("30000"))
        tenant = _tenant()
        active_key = MagicMock(
            id=902, is_active=True, allocated_budget=Decimal("1000"),
            allocated_percentage=Decimal("3.33"),
        )
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("3.33"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[active_key])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={902: (Decimal("0"), Decimal("1000"))}),
        ):
            _raw_key, api_key, _exhausted = await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("96.67"),
                caller_tenant_id=1,
            )

        assert api_key.allocated_budget == Decimal("29001.00")
        repo.create.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_active_keys_unspent_ceiling_blocks_a_new_key_even_with_small_revoked_spend(
        self,
    ) -> None:
        """The reviewer's exact scenario: a 10,000 Application budget, a
        revoked key that only spent 1,000, and an active key already
        holding a 5,000 ceiling it hasn't spent. A new 5,000 key must still
        be rejected (1,000 + 5,000 + 5,000 = 11,000 > 10,000) even though
        the revoked spend alone (1,000) would have left room — a
        consumed-only check would wrongly allow this."""
        application = _application(allocated_budget=Decimal("10000"))
        tenant = _tenant()
        revoked_key = MagicMock(id=901, is_active=False, allocated_budget=Decimal("9000"))
        active_key = MagicMock(
            id=902, is_active=True, allocated_budget=Decimal("5000"),
            allocated_percentage=Decimal("50"),
        )
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("50"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[revoked_key, active_key])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(
                return_value={
                    901: (Decimal("1000"), Decimal("1000")),
                    902: (Decimal("0"), Decimal("5000")),
                }
            ),
        ):
            with pytest.raises(ValidationError) as exc_info:
                await svc.create_api_key(
                    actor_user_id=uuid4(),
                    key_name="test",
                    permissions=["nmt.inference"],
                    application_id=1,
                    allocated_percentage=Decimal("50"),
                    caller_tenant_id=1,
                )

        assert exc_info.value.code == "BUDGET_OVERCOMMITTED"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_over_exhausted_active_key_is_charged_its_actual_spend_not_its_ceiling(
        self,
    ) -> None:
        """An active key that overspent past its own ceiling (the one call
        the design allows through after exhaustion) must be charged its
        real spend, not the smaller ceiling — max(ceiling, consumed)."""
        application = _application(allocated_budget=Decimal("10000"))
        tenant = _tenant()
        over_exhausted_key = MagicMock(
            id=902, is_active=True, allocated_budget=Decimal("3000"),
            allocated_percentage=Decimal("30"),
        )
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("30"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[over_exhausted_key])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={902: (Decimal("4000"), Decimal("3000"))}),
        ):
            with pytest.raises(ValidationError) as exc_info:
                await svc.create_api_key(
                    actor_user_id=uuid4(),
                    key_name="test",
                    permissions=["nmt.inference"],
                    application_id=1,
                    allocated_percentage=Decimal("65"),
                    caller_tenant_id=1,
                )

        # committed_total = max(3000, 4000) = 4000; new key = 6500; 10500 > 10000.
        assert exc_info.value.code == "BUDGET_OVERCOMMITTED"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_revoked_keys_spend_blocks_a_new_key_that_would_overcommit(self) -> None:
        application = _application(allocated_budget=Decimal("10000"))
        tenant = _tenant()
        revoked_key = MagicMock(id=901, is_active=False)
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[revoked_key])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={901: (Decimal("9500"), Decimal("9500"))}),
        ):
            with pytest.raises(ValidationError) as exc_info:
                await svc.create_api_key(
                    actor_user_id=uuid4(),
                    key_name="test",
                    permissions=["nmt.inference"],
                    application_id=1,
                    allocated_percentage=Decimal("90"),
                    caller_tenant_id=1,
                )

        assert exc_info.value.code == "BUDGET_OVERCOMMITTED"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_new_key_allowed_when_prior_spend_leaves_room(self) -> None:
        application = _application(allocated_budget=Decimal("10000"))
        tenant = _tenant()
        revoked_key = MagicMock(id=901, is_active=False)
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[revoked_key])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={901: (Decimal("2000"), Decimal("2000"))}),
        ):
            _raw_key, api_key, _exhausted = await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("50"),
                caller_tenant_id=1,
            )

        assert api_key.allocated_budget == Decimal("5000")
        repo.create.assert_awaited_once()

class TestBudgetDerivedFromLockedApplicationNotStaleRead:
    """Same bug class as ApplicationService.create_application (vipuldeveloper
    review, PR #1491): application is loaded unlocked first
    (get_by_id_for_tenant), then again — locked — via get_by_id_for_update,
    whose result is reassigned to `application` and later read for
    allocated_budget. Without ApplicationRepository.get_by_id_for_update
    forcing populate_existing(), a real AsyncSession would hand back the same
    identity-mapped object for both reads regardless of a concurrent budget
    revision landing in between. This pins the service-layer contract the
    same way: allocated_budget must derive from whatever get_by_id_for_update
    returns, not from the earlier get_by_id_for_tenant call."""

    @pytest.mark.asyncio
    async def test_uses_the_locked_read_not_the_earlier_unlocked_one(self) -> None:
        stale_application = _application(allocated_budget=Decimal("0.00"))
        # A concurrent tenant-budget revision recomputed this Application's
        # ceiling between the two reads — the locked read must see it.
        fresh_application = _application(allocated_budget=Decimal("1000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=stale_application)
        applications.get_by_id_for_update = AsyncMock(return_value=fresh_application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        _, api_key, _exhausted = await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("30"),
            caller_tenant_id=1,
        )

        # 1000.00 * 30% = 300.00, not 0.00 (the stale pre-revision figure).
        assert api_key.allocated_budget == Decimal("300.00")


class TestNewKeyExhaustionFlagSeeding:
    """A Key that resolves to a real, positive ceiling must not be seeded
    "budget-exhausted". The ₹0 / no-ceiling cases that used to be seeded
    exhausted are now rejected outright instead — see
    TestBudgetAllocationMandatory."""

    @pytest.mark.asyncio
    async def test_key_resolved_to_a_real_ceiling_is_not_flagged(self) -> None:
        application = _application(allocated_budget=Decimal("10000"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("50"),
            caller_tenant_id=1,
        )

        payload = svc._cache.set_api_key_cache.call_args.args[2]
        assert "budget-exhausted" not in payload

class TestLegacyUncappedKeysStillCountTowardCommittedTotal:
    """Keys created before Budget Allocation became mandatory may carry no
    allocated_percentage and only an allocated_budget seeded from their
    Application's remaining ₹. New Keys can no longer be created that way,
    but those rows still exist, so _committed_total_for_application must
    keep charging them their allocated_budget — otherwise a new Key could be
    given ₹ a legacy Key has already been promised."""

    @staticmethod
    def _legacy_key() -> MagicMock:
        return MagicMock(
            id=601, is_active=True, allocated_percentage=None, allocated_budget=Decimal("50000.00"),
        )

    @pytest.mark.asyncio
    async def test_legacy_uncapped_key_blocks_a_new_key_from_overcommitting(self) -> None:
        """The legacy Key holds the Application's entire 50000 but no
        percentage, so the %-sum reads 0 and ALLOCATION_TOTAL_EXCEEDED lets
        a 10% Key through — BUDGET_OVERCOMMITTED must still catch it."""
        application = _application(allocated_budget=Decimal("50000"))
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=_tenant())
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[self._legacy_key()])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={}),
        ):
            with pytest.raises(ValidationError) as exc:
                await svc.create_api_key(
                    actor_user_id=uuid4(),
                    key_name="second-key",
                    permissions=["nmt.inference"],
                    application_id=1,
                    allocated_percentage=Decimal("10"),
                    caller_tenant_id=1,
                )

        assert exc.value.code == "BUDGET_OVERCOMMITTED"
        repo.create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_legacy_uncapped_key_does_not_block_a_new_key_after_budget_top_up(self) -> None:
        """Application topped up from 50000 to 100000: committed 50000 (the
        legacy Key) + 10% of 100000 = 60000 <= 100000 — allowed."""
        application = _application(allocated_budget=Decimal("100000"))
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=_tenant())
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})
        repo.list_by_application = AsyncMock(return_value=[self._legacy_key()])

        with patch(
            "app.services.api_key_service.budget_usage.fetch_budget_usage",
            new=AsyncMock(return_value={}),
        ), patch("app.services.budget_usage.write_budget_snapshot", AsyncMock()):
            _raw_key, second_key, _exhausted = await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="second-key-after-topup",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("10"),
                caller_tenant_id=1,
            )

        assert second_key.allocated_percentage == Decimal("10")
        assert second_key.allocated_budget == Decimal("10000")
        repo.create.assert_awaited_once()


class TestBudgetParam:
    """budget (a raw ₹ ceiling, alternative to allocated_percentage) used to
    bypass ALLOCATION_TOTAL_EXCEEDED entirely and never populate
    allocated_percentage/allocated_budget — invisible to the sum both that
    check and the Budget Allocation endpoints' resolve_level depend on. Now
    converted to allocated_percentage up front, so it goes through the exact same
    path as any other request."""

    @pytest.mark.asyncio
    async def test_budget_and_percentage_together_rejected(self) -> None:
        application = _application(allocated_budget=Decimal("50000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                allocated_percentage=Decimal("20"),
                budget=Decimal("1000"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "PERCENTAGE_AMOUNT_MISMATCH"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("application_budget", [None, Decimal("0")])
    async def test_budget_without_application_budget_rejected(self, application_budget) -> None:
        application = _application(allocated_budget=application_budget)
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                budget=Decimal("1000"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "APPLICATION_BUDGET_NOT_SET"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_budget_is_converted_and_enforces_the_cap(self) -> None:
        """The bug this fixes: budget=15000 against a 50000 Application
        budget is 30% — an existing 80% already allocated must reject it,
        exactly as it would for an equivalent allocated_percentage=30 request."""
        application = _application(allocated_budget=Decimal("50000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("80"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                budget=Decimal("15000"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "ALLOCATION_TOTAL_EXCEEDED"
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_budget_populates_percentage_and_budget_columns(self) -> None:
        application = _application(allocated_budget=Decimal("50000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            _, api_key, _exhausted = await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                budget=Decimal("15000"),
                caller_tenant_id=1,
            )

        # 15000 / 50000 * 100 = 30.00% — no longer NULL/invisible to the cap check.
        assert api_key.allocated_percentage == Decimal("30.00")
        assert api_key.allocated_budget == Decimal("15000.00")
        write_snap.assert_awaited_once_with({api_key.id: Decimal("15000.00")}, None)

    @pytest.mark.asyncio
    async def test_budget_is_kept_exact_even_when_percentage_rounds(self) -> None:
        """The bug this fixes: budget=1000 against a 30000 Application
        budget is 3.333...%, which quantizes to 3.33% for the cap check —
        but allocated_budget must stay the exact 1000 requested, NOT
        re-derived as 30000 * 3.33 / 100 = 999.90. Re-deriving it would
        silently shrink the ceiling below what was actually asked for."""
        application = _application(allocated_budget=Decimal("30000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with patch(
            "app.services.budget_usage.write_budget_snapshot", AsyncMock()
        ) as write_snap:
            _, api_key, _exhausted = await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                budget=Decimal("1000"),
                caller_tenant_id=1,
            )

        assert api_key.allocated_percentage == Decimal("3.33")
        assert api_key.allocated_budget == Decimal("1000.00")
        write_snap.assert_awaited_once_with({api_key.id: Decimal("1000.00")}, None)

    @pytest.mark.asyncio
    async def test_budget_rounding_to_zero_percent_is_rejected(self) -> None:
        """A budget under 0.005% of the Application's own budget would
        quantize to 0.00% — the cap check (and the Budget Allocation
        endpoints' resolve_level, which sums percentages) would treat that as no
        allocation at all, exactly the invisibility bug this whole change
        exists to close. Must reject outright instead of silently creating
        a key with a real ₹ ceiling but a 0.00% footprint."""
        application = _application(allocated_budget=Decimal("10000000.00"))
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 1})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["nmt.inference"],
                application_id=1,
                budget=Decimal("1"),
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "BUDGET_TOO_SMALL"
        repo.create.assert_not_called()


class TestInferenceOnlyPermissionRestriction:
    """API keys may only ever hold inference permissions — see
    APIKeyRepository.get_permission_ids_by_names' docstring on why (no
    owning user to attribute a write to for API-key traffic any more, so an
    admin permission reaching a write via a key would silently NULL
    created_by/updated_by instead of failing). The repository itself
    enforces this with a SQL filter (action == 'inference'); at the service
    layer, a non-inference name is therefore indistinguishable from an
    unknown one — both come back missing from get_permission_ids_by_names,
    and _resolve_permission_names doesn't need to know which case it is."""

    @pytest.mark.asyncio
    async def test_non_inference_permission_name_is_rejected(self) -> None:
        application = _application()
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        # The real repository query filters action == 'inference' in SQL —
        # an admin permission like service.create simply never comes back,
        # the same as a genuinely unknown name. Mocking that absence here
        # is the correct unit-test boundary (repository is mocked
        # everywhere else in this suite too).
        repo.get_permission_ids_by_names = AsyncMock(return_value={})

        with pytest.raises(ValidationError) as exc_info:
            await svc.create_api_key(
                actor_user_id=uuid4(),
                key_name="test",
                permissions=["service.create"],
                application_id=1,
                caller_tenant_id=1,
            )

        assert exc_info.value.code == "INVALID_PERMISSION_NAMES"
        assert "service.create" in " ".join(exc_info.value.errors)
        repo.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_inference_permission_name_is_accepted(self) -> None:
        application = _application()
        tenant = _tenant()
        applications = AsyncMock()
        applications.get_by_id_for_tenant = AsyncMock(return_value=application)
        applications.get_by_id_for_update = AsyncMock(return_value=application)
        applications.sum_api_key_allocated_percentage = AsyncMock(return_value=Decimal("0"))
        tenants = AsyncMock()
        tenants.get_operational_fields = AsyncMock(return_value=tenant)
        svc, repo, applications, tenants = _service(applications=applications, tenants=tenants)
        repo.get_permission_ids_by_names = AsyncMock(return_value={"nmt.inference": 12})

        _raw_key, api_key, _exhausted = await svc.create_api_key(
            actor_user_id=uuid4(),
            key_name="test",
            permissions=["nmt.inference"],
            application_id=1,
            allocated_percentage=Decimal("10"),
            caller_tenant_id=1,
        )

        assert api_key.permissions == [12]
        repo.create.assert_awaited_once()


class TestApiKeyPermissionFilterSql:
    """The repository filter itself: inference permissions plus agents.run, nothing else."""

    @pytest.mark.asyncio
    async def test_filter_allows_inference_and_agents_run_only(self) -> None:
        from sqlalchemy.dialects import postgresql

        from app.repositories.api_key_repository import APIKeyRepository

        captured = {}

        class _Result:
            def all(self):
                return []

        async def _execute(stmt):
            captured["sql"] = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
            return _Result()

        db = AsyncMock()
        db.execute = _execute
        repo = APIKeyRepository.__new__(APIKeyRepository)
        repo._db = db
        await repo.get_permission_ids_by_names(["agents.run", "service.create"])

        sql = captured["sql"]
        assert "permissions.action = 'inference'" in sql
        assert "permissions.name IN ('agents.run')" in sql
        assert " OR " in sql
