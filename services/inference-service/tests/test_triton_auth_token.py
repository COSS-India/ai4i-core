"""The Triton path (asr/tts/nmt/... /inference) sends the service's auth
token (inferenceEndPoint.authenticationToken, resolved as llm_auth_token),
falling back to the deprecated plaintext api_key."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.test_nmt_direct import MOCK_SERVICE_INFO, MOCK_TRITON_OUTPUT, _make_mock_inference_model

_PAYLOAD = {
    "input": [{"source": "Hello"}],
    "config": {"service_id": "indictrans-v2-all", "language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("token, api_key, sent", [
    ("triton-secret", None, "triton-secret"),
    ("triton-secret", "legacy-key", "triton-secret"),
    (None, "legacy-key", "legacy-key"),
    (None, None, None),
])
async def test_triton_call_uses_auth_token_then_api_key(token, api_key, sent):
    from services.nmt_service import NMTTaskService

    service_info = {**MOCK_SERVICE_INFO, "llm_auth_token": token, "api_key": api_key}
    service = NMTTaskService(service_info=service_info)
    call = AsyncMock(return_value=MOCK_TRITON_OUTPUT)
    with patch(
        "services.base.config_mapper.GenericTritonMapper",
        MagicMock(return_value=_make_mock_inference_model("नमस्ते")),
    ), patch.object(service, "_call_triton_inference", new=call):
        await service.process(_PAYLOAD, service_info)

    assert call.await_args.kwargs["api_key"] == sent


@pytest.mark.asyncio
async def test_triton_request_carries_bearer_header():
    from services.nmt_service import NMTTaskService

    service = NMTTaskService(service_info=MOCK_SERVICE_INFO)
    response = MagicMock(status_code=200)
    response.json.return_value = MOCK_TRITON_OUTPUT
    response.raise_for_status.return_value = None
    client = MagicMock()
    client.post = AsyncMock(return_value=response)
    with patch("services.base.task_service._get_triton_client", return_value=client):
        await service._call_triton_inference(
            triton_endpoint=MOCK_SERVICE_INFO["endpoint"], triton_inputs=[], triton_outputs=[],
            api_key="triton-secret",
        )

    assert client.post.await_args.kwargs["headers"]["Authorization"] == "Bearer triton-secret"
