"""PATCH /models/{model_id}/tool-capability: which model versions can call tools.
The route module is loaded by file path, as the other route tests do
(app/routes/__init__.py imports every router)."""

import importlib
import importlib.util
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError
from app.schemas.model_management.model import ToolCapabilityUpdate

_spec = importlib.util.spec_from_file_location("app.routes.model_tool_capability", "app/routes/model_tool_capability.py")
_route = importlib.util.module_from_spec(_spec)
sys.modules["app.routes.model_tool_capability"] = _route
_spec.loader.exec_module(_route)

ModelService = importlib.import_module("app.services.model-management.model_service").ModelService


def _client(updated: int):
    models = MagicMock(set_tool_capability=AsyncMock(return_value=updated), commit=AsyncMock(), rollback=AsyncMock())
    cache = MagicMock(invalidate_all_versions=AsyncMock())
    app = FastAPI()
    app.include_router(_route.router)
    app.dependency_overrides[_route.get_model_service] = lambda: ModelService(models, MagicMock(), cache)

    # conftest stubs the shared exceptions without their HTTP statuses.
    @app.exception_handler(AppError)
    async def _app_error(_request, exc):
        status = 403 if isinstance(exc, InsufficientPermissionsError) else 404 if isinstance(exc, EntityNotFoundError) else 400
        return JSONResponse(status_code=status, content={"detail": {"code": exc.code}})

    return TestClient(app), models, cache


def _patch(client, body, roles):
    return client.patch("/models/abc/tool-capability", json=body, headers={"X-Permission-IDS": roles, "X-User-ID": "u1"})


def test_admin_only():
    client, models, _ = _client(1)
    r = _patch(client, {"supports_tools": True, "supports_parallel_tool_calls": False}, "[5]")
    assert r.status_code == 403
    models.set_tool_capability.assert_not_awaited()


def test_updates_the_model_row_and_drops_its_cache():
    client, models, cache = _client(1)
    r = _patch(client, {"supports_tools": True, "supports_parallel_tool_calls": True, "tool_call_parser": "gemma4"}, "[1]")
    assert r.status_code == 200
    assert r.json()["data"] == {
        "model_id": "abc", "supports_tools": True, "supports_parallel_tool_calls": True, "tool_call_parser": "gemma4",
    }
    models.set_tool_capability.assert_awaited_once_with("abc", True, True, "gemma4", "u1")
    models.commit.assert_awaited_once()
    cache.invalidate_all_versions.assert_awaited_once_with("abc")


def test_unknown_model_is_404_and_keeps_cache():
    client, models, cache = _client(0)
    r = _patch(client, {"supports_tools": False, "supports_parallel_tool_calls": False}, "[1]")
    assert r.status_code == 404
    models.rollback.assert_awaited_once()
    cache.invalidate_all_versions.assert_not_awaited()


def test_parallel_capability_needs_tools():
    with pytest.raises(PydanticValidationError):
        ToolCapabilityUpdate(supports_tools=False, supports_parallel_tool_calls=True)
