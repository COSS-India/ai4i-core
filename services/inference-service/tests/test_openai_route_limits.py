"""Size and timeout limits of the OpenAI-compatible routes."""
import asyncio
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


@pytest.mark.parametrize("name, default", [
    ("TIMEOUT_CHAT_COMPLETIONS_API", None),
    ("TIMEOUT_AUDIO_TRANSCRIPTIONS_API", 600),
    ("TIMEOUT_AUDIO_TRANSLATIONS_API", 600),
    ("TIMEOUT_AUDIO_SPEECH_API", 600),
    ("TIMEOUT_RESPONSES_API", 600),
    ("MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API", 500),
    ("MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API", 500),
])
def test_default_and_env_override(monkeypatch, name, default):
    assert Settings.model_fields[name].default == default
    monkeypatch.setenv(name, "42")
    assert getattr(Settings(), name) == 42


@pytest.mark.asyncio
async def test_each_endpoint_uses_its_own_timeout(monkeypatch, upstream):
    monkeypatch.setattr(settings, "TIMEOUT_LLM_INFERENCE", 60)
    monkeypatch.setattr(settings, "TIMEOUT_CHAT_COMPLETIONS_API", 400)
    monkeypatch.setattr(settings, "TIMEOUT_AUDIO_TRANSCRIPTIONS_API", 100)
    monkeypatch.setattr(settings, "TIMEOUT_AUDIO_TRANSLATIONS_API", 200)
    monkeypatch.setattr(settings, "TIMEOUT_AUDIO_SPEECH_API", 300)
    proxy = OpenAIProxyService()
    files = {"file": ("a.wav", b"x", "audio/wav")}

    for path in ("/audio/transcriptions", "/audio/translations"):
        await proxy._post_multipart(path, f"http://m/v1{path}", files, {}, {})
    await proxy.forward_audio("http://m/v1/audio/speech", {"input": "hi"}, {})
    await proxy.forward("http://m/v1/chat/completions", {}, {})

    assert [call.timeout["read"] for call in upstream] == [100, 200, 300, 400]
    # An unreachable model must still fail over quickly.
    assert [call.timeout["connect"] for call in upstream] == [60, 60, 60, 60]


@pytest.mark.asyncio
async def test_chat_uses_llm_timeout_when_its_own_is_unset(monkeypatch, upstream):
    monkeypatch.setattr(settings, "TIMEOUT_LLM_INFERENCE", 180)
    monkeypatch.setattr(settings, "TIMEOUT_CHAT_COMPLETIONS_API", None)
    await OpenAIProxyService().forward("http://m/v1/chat/completions", {}, {})
    assert upstream[0].timeout["read"] == 180


@pytest.mark.asyncio
async def test_streamed_chat_start_is_limited_by_the_chat_timeout(monkeypatch):
    """TIMEOUT_LLM_INFERENCE is far longer, so only the chat setting can end this."""
    monkeypatch.setattr(settings, "TIMEOUT_LLM_INFERENCE", 60)
    monkeypatch.setattr(settings, "TIMEOUT_CHAT_COMPLETIONS_API", 0.05)

    async def hang(request):
        await asyncio.sleep(5)

    def client(**kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(hang), **kwargs)

    with patch.object(llm_module.httpx, "AsyncClient", side_effect=client):
        kind, status, _ = await OpenAIProxyService().proxy_stream("http://m/v1/chat/completions", {}, {})
    assert (kind, status) == ("error", 502)


@pytest.mark.asyncio
async def test_connecting_never_outlasts_a_shorter_endpoint_timeout(monkeypatch, upstream):
    monkeypatch.setattr(settings, "TIMEOUT_LLM_INFERENCE", 180)
    monkeypatch.setattr(settings, "TIMEOUT_AUDIO_SPEECH_API", 30)
    await OpenAIProxyService().forward_audio("http://m/v1/audio/speech", {"input": "hi"}, {})
    assert upstream[0].timeout["connect"] == 30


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
@pytest.mark.parametrize("path, capped, other", [
    ("/audio/transcriptions", "MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API", "MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API"),
    ("/audio/translations", "MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API", "MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API"),
])
@pytest.mark.parametrize("extra_bytes, expected", [(0, 200), (1, 413)])
async def test_each_upload_endpoint_uses_its_own_cap(monkeypatch, path, capped, other, extra_bytes, expected):
    monkeypatch.setattr(settings, capped, 1)
    monkeypatch.setattr(settings, other, 10)
    upload = SimpleNamespace(
        filename="a.wav", content_type="audio/wav",
        file=io.BytesIO(b"\x00" * (1024 * 1024 + extra_bytes)),
    )
    request = SimpleNamespace(
        url=SimpleNamespace(path=path), method="POST",
        headers={}, state=SimpleNamespace(),
    )
    with patch.object(OpenAIProxyService, "proxy_multipart", new=AsyncMock(return_value=(200, {"text": "ok"}))):
        response = await inference_routes._proxy_audio_upload(
            request, upload, {"model": "svc"}, path,
        )
    assert response.status_code == expected
