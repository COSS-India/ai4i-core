"""Size and timeout limits of the OpenAI-compatible /audio/* routes."""
import io
import sys
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

sys.path.insert(0, ".")

import routes.inference as inference_routes
import services.llm_service as llm_module
from config import Settings, settings
from services.llm_service import OpenAIProxyService, _multipart_audio_minutes

_REAL_CLIENT = httpx.AsyncClient


def _wav(seconds: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * 8000 * seconds)
    return buf.getvalue()


@pytest.fixture
def upstream():
    """Replaces the model server; records each call's body and timeouts."""
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(SimpleNamespace(body=await request.aread(), timeout=request.extensions["timeout"]))
        if request.url.path.endswith("/speech"):
            return httpx.Response(200, content=b"audio", headers={"content-type": "audio/mpeg"})
        return httpx.Response(200, json={"text": "ok"})

    def client(**kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    with patch.object(llm_module.httpx, "AsyncClient", side_effect=client):
        yield calls


def test_defaults_and_env_overrides(monkeypatch):
    fields = Settings.model_fields
    assert fields["AUDIO_INFERENCE_TIMEOUT"].default == 600
    assert fields["AUDIO_MAX_UPLOAD_MB"].default == 500

    monkeypatch.setenv("AUDIO_INFERENCE_TIMEOUT", "900")
    monkeypatch.setenv("AUDIO_MAX_UPLOAD_MB", "50")
    overridden = Settings()
    assert overridden.AUDIO_INFERENCE_TIMEOUT == 900
    assert overridden.AUDIO_MAX_UPLOAD_MB == 50


@pytest.mark.asyncio
async def test_audio_calls_use_the_audio_timeout_and_chat_does_not(monkeypatch, upstream):
    monkeypatch.setattr(settings, "AUDIO_INFERENCE_TIMEOUT", 600)
    monkeypatch.setattr(settings, "LLM_INFERENCE_TIMEOUT", 60)
    proxy = OpenAIProxyService()

    await proxy._post_multipart("/audio/transcriptions", "http://m/v1/audio/transcriptions",
                                {"file": ("a.wav", b"x", "audio/wav")}, {}, {})
    await proxy.forward_audio("http://m/v1/audio/speech", {"input": "hi"}, {})
    await proxy.forward("http://m/v1/chat/completions", {}, {})

    transcription, speech, chat = (call.timeout for call in upstream)
    assert transcription["read"] == 600
    assert speech["read"] == 600
    assert chat["read"] == 60
    # An unreachable model must still fail over quickly.
    assert transcription["connect"] == 60
    assert speech["connect"] == 60


@pytest.mark.asyncio
async def test_file_object_is_sent_whole_on_every_attempt_and_billed(upstream):
    """The upload is streamed from a file, so a fallback attempt and the
    duration read must each start from its beginning."""
    content = _wav(6)
    files = {"file": ("a.wav", io.BytesIO(content), "audio/wav")}
    proxy = OpenAIProxyService()

    for _ in range(2):
        await proxy._post_multipart("/audio/transcriptions", "http://m/v1", files, {}, {})

    assert len(upstream) == 2
    assert all(content in call.body for call in upstream)
    assert await _multipart_audio_minutes(files) == pytest.approx(6 / 60)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_bytes, expected", [(0, 200), (1, 413)])
async def test_upload_cap_boundary(monkeypatch, extra_bytes, expected):
    monkeypatch.setattr(settings, "AUDIO_MAX_UPLOAD_MB", 1)
    upload = SimpleNamespace(
        filename="a.wav", content_type="audio/wav",
        file=io.BytesIO(b"\x00" * (1024 * 1024 + extra_bytes)),
    )
    request = SimpleNamespace(
        url=SimpleNamespace(path="/audio/transcriptions"), method="POST",
        headers={}, state=SimpleNamespace(),
    )
    with patch.object(OpenAIProxyService, "proxy_multipart", new=AsyncMock(return_value=(200, {"text": "ok"}))):
        response = await inference_routes._proxy_audio_upload(
            request, upload, {"model": "svc"}, "/audio/transcriptions",
        )
    assert response.status_code == expected
