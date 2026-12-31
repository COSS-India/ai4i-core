"""API key permission name resolution — create, read, and inference catalog."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import ValidationError
from app.models.api_key import APIKey
from app.models.application import Application
from app.models.role import Permission
from app.services.api_key_service import APIKeyService


def _api_key(*, permissions: list[int] | None = None, application_id: int = 1) -> APIKey:
    return APIKey(
        id=1,
        application_id=application_id,
        key_name="test-key",
        api_key="a" * 32,
        permissions=permissions if permissions is not None else [12, 15],
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
        is_active=True,
    )


def _service(*, name_to_id: dict[str, int] | None = None, id_to_name: dict[int, str] | None = None) -> APIKeyService:
    repo = AsyncMock()
    repo.get_permission_ids_by_names = AsyncMock(return_value=name_to_id or {})
    repo.get_permission_names_by_ids = AsyncMock(return_value=id_to_name or {})
    return APIKeyService(repo, AsyncMock())


class TestResolvePermissionNames:
    @pytest.mark.asyncio
    async def test_resolves_known_names_to_ids_in_request_order(self) -> None:
        svc = _service(name_to_id={"nmt.inference": 12, "asr.inference": 15})
        ids = await svc._resolve_permission_names(["nmt.inference", "asr.inference"])
        assert ids == [12, 15]

    @pytest.mark.asyncio
    async def test_deduplicates_names_while_preserving_first_occurrence_order(self) -> None:
        svc = _service(name_to_id={"nmt.inference": 12, "asr.inference": 15})
        ids = await svc._resolve_permission_names(["nmt.inference", "asr.inference", "nmt.inference"])
        assert ids == [12, 15]

    @pytest.mark.asyncio
    async def test_empty_list_returns_empty(self) -> None:
        svc = _service()
        assert await svc._resolve_permission_names([]) == []

    @pytest.mark.asyncio
    async def test_unknown_name_raises_invalid_permission_names(self) -> None:
        svc = _service(name_to_id={"nmt.inference": 12})
        with pytest.raises(ValidationError) as exc_info:
            await svc._resolve_permission_names(["nmt.inference", "unknown.permission"])
        exc = exc_info.value
        assert exc.code == "INVALID_PERMISSION_NAMES"
        assert exc.status_code == 422
        assert "Unknown permission: unknown.permission" in exc.errors

    @pytest.mark.asyncio
    async def test_all_unknown_names_are_reported(self) -> None:
        svc = _service(name_to_id={})
        with pytest.raises(ValidationError) as exc_info:
            await svc._resolve_permission_names(["foo.inference", "bar.inference"])
        assert exc_info.value.code == "INVALID_PERMISSION_NAMES"
        assert exc_info.value.errors == [
            "Unknown permission: foo.inference",
            "Unknown permission: bar.inference",
        ]


class TestPermissionIdsToNames:
    @pytest.mark.asyncio
    async def test_maps_stored_ids_to_names_in_order(self) -> None:
        svc = _service(id_to_name={12: "nmt.inference", 15: "asr.inference"})
        names = await svc.permission_ids_to_names([12, 15])
        assert names == ["nmt.inference", "asr.inference"]

    @pytest.mark.asyncio
    async def test_empty_ids_returns_empty(self) -> None:
        svc = _service()
        assert await svc.permission_ids_to_names([]) == []

    @pytest.mark.asyncio
    async def test_orphaned_id_is_omitted_from_response(self, caplog) -> None:
        """Deleted permissions leave stored IDs that no longer resolve — names are dropped."""
        svc = _service(id_to_name={12: "nmt.inference"})
        with caplog.at_level("WARNING"):
            names = await svc.permission_ids_to_names([12, 99], api_key_id=1)
        assert names == ["nmt.inference"]
        assert "api_key id=1 references unknown permission id=99" in caplog.text


class TestAPIKeyReadRoutes:
    @staticmethod
    def _admin_request() -> MagicMock:
        """require_any_role stashes the caller's roles on request.state; the
        route reads them back via _is_admin instead of a second DB call."""
        request = MagicMock()
        request.state.user_roles = ["ADMIN"]
        return request

    @pytest.mark.asyncio
    async def test_list_api_keys_returns_permission_names_not_ids(self) -> None:
        from app.routes.api_key import list_api_keys

        key = _api_key(permissions=[12, 15])
        application = Application(id=key.application_id, tenant_id=1, name="Test App")
        mock_svc = AsyncMock()
        mock_svc.list_grouped = AsyncMock(return_value=[(application, [key])])
        mock_svc.permission_name_map_for_keys = AsyncMock(
            return_value={12: "nmt.inference", 15: "asr.inference"},
        )

        response = await list_api_keys(
            request=self._admin_request(),
            application_id=None,
            current_user=MagicMock(tenant_id=None),
            svc=mock_svc,
        )

        assert response.success is True
        assert response.data[0].application_id == application.id
        assert response.data[0].api_keys[0].permissions == [
            "nmt.inference",
            "asr.inference",
        ]
        assert all(not isinstance(p, int) for p in response.data[0].api_keys[0].permissions)

    @pytest.mark.asyncio
    async def test_list_api_keys_omits_unresolved_permission_ids(self, caplog) -> None:
        from app.routes.api_key import list_api_keys

        key = _api_key(permissions=[12, 99])
        application = Application(id=key.application_id, tenant_id=1, name="Test App")
        mock_svc = AsyncMock()
        mock_svc.list_grouped = AsyncMock(return_value=[(application, [key])])
        mock_svc.permission_name_map_for_keys = AsyncMock(return_value={12: "nmt.inference"})

        with caplog.at_level("WARNING"):
            response = await list_api_keys(
                request=self._admin_request(),
                application_id=None,
                current_user=MagicMock(tenant_id=None),
                svc=mock_svc,
            )

        assert response.data[0].api_keys[0].permissions == ["nmt.inference"]
        assert "api_key id=1 references unknown permission id=99" in caplog.text


class TestInferencePermissionCatalog:
    @pytest.mark.asyncio
    async def test_list_inference_permissions_returns_slim_name_and_label_only(self) -> None:
        from app.routes.permission import list_inference_permissions

        permission = Permission(
            id=12,
            name="nmt.inference",
            resource="nmt",
            action="inference",
        )
        mock_svc = AsyncMock()
        mock_svc.list_api_key_permissions = AsyncMock(return_value=[permission])

        response = await list_inference_permissions(_admin=MagicMock(), svc=mock_svc)

        assert response.success is True
        items = [item.model_dump() for item in response.data]
        assert len(items) == 1
        assert items[0] == {"name": "nmt.inference", "label": "NMT.INFERENCE"}
        assert "id" not in items[0]
        assert "permission_id" not in items[0]
        assert "created_at" not in items[0]
        assert "updated_at" not in items[0]
        assert "resource" not in items[0]
        assert "action" not in items[0]


class TestApiKeyCatalogIncludesAgentsRun:
    @pytest.mark.asyncio
    async def test_catalog_is_inference_plus_agents_run(self) -> None:
        from app.services.role_service import RoleService

        nmt = Permission(id=12, name="nmt.inference", resource="nmt", action="inference")
        run = Permission(id=156, name="agents.run", resource="agents", action="run")
        svc = RoleService.__new__(RoleService)
        svc._roles = MagicMock()
        svc.list_inference_permissions = AsyncMock(return_value=[nmt])
        svc._roles.get_permissions_by_names = AsyncMock(return_value=[run])

        result = await svc.list_api_key_permissions()

        assert [p.name for p in result] == ["nmt.inference", "agents.run"]
        svc._roles.get_permissions_by_names.assert_awaited_once_with(("agents.run",))
