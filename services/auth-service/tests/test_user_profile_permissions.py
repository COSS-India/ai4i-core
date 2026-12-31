"""GET /auth/me lists the user's permission names, so clients gate on them."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import user_service as user_service_module
from app.services.user_service import UserService


@pytest.mark.asyncio
async def test_profile_lists_the_permissions_of_every_role(monkeypatch):
    user = SimpleNamespace(
        id=uuid.uuid4(), email="a@example.org", username="a", full_name="A", is_active=True,
        is_tenant_active=True, creation_type=None, tenant_id=7, last_login=None, avatar_url=None,
        phone_number=None, timezone="UTC", created_at=None, updated_at=None,
    )
    roles = MagicMock()
    roles.get_user_roles = AsyncMock(return_value=["TENANT_ADMIN", "USER"])
    roles.get_user_role_records = AsyncMock(return_value=[SimpleNamespace(role_id=5), SimpleNamespace(role_id=2)])
    roles.get_permission_names_by_ids = AsyncMock(
        side_effect=lambda ids: {pid: name for pid, name in {150: "tools.read", 156: "agents.run"}.items() if pid in ids}
    )
    cache = MagicMock()
    cache.get_user_permission_ids = MagicMock(return_value=[156, 150])
    monkeypatch.setattr(user_service_module, "role_permission_cache", cache)

    profile = await UserService(MagicMock(), roles).get_user_profile(user)

    cache.get_user_permission_ids.assert_called_once_with([5, 2])
    assert profile["permissions"] == ["agents.run", "tools.read"]
    assert profile["roles"] == ["TENANT_ADMIN", "USER"]


@pytest.mark.asyncio
async def test_a_user_with_no_roles_has_no_permissions(monkeypatch):
    user = SimpleNamespace(
        id=uuid.uuid4(), email="b@example.org", username="b", full_name=None, is_active=True,
        is_tenant_active=None, creation_type=None, tenant_id=None, last_login=None, avatar_url=None,
        phone_number=None, timezone=None, created_at=None, updated_at=None,
    )
    roles = MagicMock()
    roles.get_user_roles = AsyncMock(return_value=[])
    roles.get_user_role_records = AsyncMock(return_value=[])
    roles.get_permission_names_by_ids = AsyncMock(return_value={})
    monkeypatch.setattr(user_service_module, "role_permission_cache", MagicMock(get_user_permission_ids=MagicMock(return_value=[])))

    profile = await UserService(MagicMock(), roles).get_user_profile(user)
    assert profile["permissions"] == []
