"""Unit tests for GET /internal/services/{id} — the route inference-service
uses to resolve a service's real (unmasked) credentials, gated on a
shared-secret header. Loaded by file path like test_service_rbac_filtering.py
(app/routes/__init__.py eagerly imports every route module plus
ai4i_core.bootstrap, which this suite's conftest doesn't fully stub)."""

from __future__ import annotations

import importlib.util
import sys
import types
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

# internal.py pulls in tier_service.py, which needs ai4i_core.kafka.
import ai4i_core.kafka  # noqa: E402,F401

_spec = importlib.util.spec_from_file_location(
    "app.routes.internal", "app/routes/internal.py"
)
_internal_route_mod = importlib.util.module_from_spec(_spec)
sys.modules["app.routes.internal"] = _internal_route_mod
_spec.loader.exec_module(_internal_route_mod)

_require_internal_caller = _internal_route_mod._require_internal_caller
internal_get_service = _internal_route_mod.internal_get_service
settings = _internal_route_mod.settings


class TestRequireInternalCaller:
    @pytest.mark.asyncio
    async def test_rejects_when_no_shared_secret_configured(self, monkeypatch) -> None:
        """A blank/unset secret must never be treated as "any header value
        matches" — the gate is fail-closed, not fail-open."""
        monkeypatch.setattr(settings, "internal_service_shared_secret", None)
        with pytest.raises(HTTPException) as exc_info:
            await _require_internal_caller(x_internal_service_token="")
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    @pytest.mark.parametrize("token", ["wrong-value", "é"])
    async def test_rejects_wrong_or_non_ascii_token(self, monkeypatch, token) -> None:
        monkeypatch.setattr(settings, "internal_service_shared_secret", "the-real-secret")
        with pytest.raises(HTTPException) as exc_info:
            await _require_internal_caller(x_internal_service_token=token)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_accepts_matching_token(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "internal_service_shared_secret", "the-real-secret")
        await _require_internal_caller(x_internal_service_token="the-real-secret")  # must not raise


class TestInternalGetService:
    @pytest.mark.asyncio
    async def test_returns_unmasked_service_detail(self) -> None:
        """Unlike the public GET /services/{id} (mask_service_secrets
        applied unconditionally), this route hands back exactly what
        ServiceService.get_service_detail returns — real credential values,
        for inference-service's own outbound-header use."""
        svc = MagicMock()
        svc.get_service_detail = AsyncMock(return_value={
            "serviceId": "svc-1",
            "api_key": "super-secret-key",
            "inferenceEndPoint": {"authenticationToken": "sk-vllm-secret"},
        })

        result = await internal_get_service(service_id="svc-1", svc=svc)

        assert result["data"]["api_key"] == "super-secret-key"
        assert result["data"]["inferenceEndPoint"]["authenticationToken"] == "sk-vllm-secret"


internal_model_service_capability = _internal_route_mod.internal_model_service_capability


class TestInternalModelServiceCapability:
    @pytest.mark.asyncio
    async def test_returns_the_services_capability(self) -> None:
        svc = MagicMock()
        svc.get_tool_capability = AsyncMock(return_value="capability")
        assert await internal_model_service_capability(service_id="ai4bharat/llm-7b", svc=svc) == "capability"
        svc.get_tool_capability.assert_awaited_once_with("ai4bharat/llm-7b")

    def test_route_requires_the_internal_caller_token(self) -> None:
        # The capability route must carry the same shared-secret gate as the
        # other internal routes, and keep service ids that contain slashes.
        route = next(
            r for r in _internal_route_mod.router.routes
            if getattr(r, "path", "") == "/model-services/{service_id:path}/capability"
        )
        assert _require_internal_caller in [d.dependency for d in route.dependencies]
        assert route.matches({"type": "http", "path": "/model-services/ai4bharat/llm-7b/capability", "method": "GET"})[0].name == "FULL"
