"""model_capability.fetch: platform-core's capability answer mapped to the
publish check's input. The registry conftest patches fetch for every other
test, so this module keeps the real function."""

import httpx
import pytest
import respx
from ai4i_core.exceptions import AppError

from app.core.config import settings
from app.registry.services.model_capability import fetch as real_fetch
from app.registry.services.publish_validation import ModelServiceInfo

SERVICE_ID = "org/qwen-7b"


def _url(service_id: str = SERVICE_ID) -> str:
    return f"{settings.platform_core_url.rstrip('/')}/internal/model-services/{service_id}/capability"


async def _fetch(service_id: str = SERVICE_ID):
    async with httpx.AsyncClient() as client:
        return await real_fetch(client, service_id)


@respx.mock
async def test_capability_is_read_with_the_internal_token():
    route = respx.get(_url()).respond(
        200,
        json={"service_id": SERVICE_ID, "published": True, "supports_tools": True, "supports_parallel_tool_calls": False},
    )

    info = await _fetch()

    assert info == ModelServiceInfo(is_published=True, supports_tools=True, supports_parallel_tool_calls=False)
    request = route.calls.last.request
    assert request.headers["X-Internal-Service-Token"] == settings.internal_service_token
    assert request.extensions["timeout"]["read"] == settings.internal_http_timeout_s


@respx.mock
async def test_unknown_service_is_none():
    respx.get(_url()).respond(404, json={"detail": "not found"})

    assert await _fetch() is None


@respx.mock
async def test_service_id_is_url_encoded_but_keeps_slashes():
    route = respx.get(_url("org/name%20with%20space")).respond(
        200, json={"published": False, "supports_tools": False, "supports_parallel_tool_calls": False}
    )

    info = await _fetch("org/name with space")

    assert route.called
    assert info.is_published is False


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "boom"}),
        httpx.Response(401, json={"detail": "bad token"}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"published": True}),
        httpx.Response(200, json=["not", "an", "object"]),
    ],
    ids=["server-error", "unauthorized", "not-json", "missing-fields", "wrong-shape"],
)
@respx.mock
async def test_unusable_answer_is_503(response):
    respx.get(_url()).mock(return_value=response)

    with pytest.raises(AppError) as err:
        await _fetch()

    assert (err.value.code, err.value.status_code) == ("UPSTREAM_ERROR", 503)


@respx.mock
async def test_unreachable_model_management_is_503():
    respx.get(_url()).mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(AppError) as err:
        await _fetch()

    assert (err.value.code, err.value.status_code) == ("UPSTREAM_ERROR", 503)
