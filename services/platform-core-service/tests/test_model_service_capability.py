"""ServiceService.get_tool_capability: what harness-service reads about a
model service when an agent version is published."""

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import EntityNotFoundError

ServiceService = importlib.import_module("app.services.model-management.service_service").ServiceService


def _service_svc(service, model) -> ServiceService:
    services = MagicMock(get_by_service_id=AsyncMock(return_value=service))
    models = MagicMock(get_by_id_version=AsyncMock(return_value=model))
    return ServiceService(services, models, MagicMock())


SERVICE = SimpleNamespace(service_id="ai4bharat/llm-7b", is_published=True, model_id="m-1", model_version="1.0")


@pytest.mark.asyncio
class TestGetToolCapability:
    async def test_published_service_with_tool_capable_model(self):
        model = SimpleNamespace(supports_tools=True, supports_parallel_tool_calls=True)
        cap = await _service_svc(SERVICE, model).get_tool_capability("ai4bharat/llm-7b")
        assert cap.model_dump() == {
            "service_id": "ai4bharat/llm-7b", "published": True,
            "supports_tools": True, "supports_parallel_tool_calls": True,
        }

    async def test_flags_come_from_the_services_model_version(self):
        svc = _service_svc(SERVICE, SimpleNamespace(supports_tools=True, supports_parallel_tool_calls=False))
        cap = await svc.get_tool_capability("ai4bharat/llm-7b")
        svc._models.get_by_id_version.assert_awaited_once_with("m-1", "1.0")
        assert (cap.supports_tools, cap.supports_parallel_tool_calls) == (True, False)

    async def test_missing_model_row_means_no_tool_capability(self):
        unpublished = SimpleNamespace(**{**vars(SERVICE), "is_published": False})
        cap = await _service_svc(unpublished, None).get_tool_capability("ai4bharat/llm-7b")
        assert (cap.published, cap.supports_tools, cap.supports_parallel_tool_calls) == (False, False, False)

    async def test_unknown_or_deleted_service_is_not_found(self):
        with pytest.raises(EntityNotFoundError):
            await _service_svc(None, None).get_tool_capability("missing")
