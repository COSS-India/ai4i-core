"""Unit tests for the /audio/transcriptions route itself: it must classify
its upload as ASR (not the proxy's default LLM) and must correctly build the
OpenAI-spec form fields — including the array field timestamp_granularities[]
and the stream flag — that routes/inference.py's _build_form_data /
_proxy_audio_upload forward to the upstream model.
"""
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, ".")

import routes.inference as inference_routes


def _fake_file() -> SimpleNamespace:
    return SimpleNamespace(filename="clip.wav", content_type="audio/wav")


@pytest.mark.asyncio
async def test_audio_transcriptions_passes_task_type_asr():
    """The whole point of this feature: transcriptions must be billed/traced
    as ASR, not fall through to the proxy's "LLM" default like every other
    OpenAI-compatible route (chat completions, translations)."""
    with patch.object(
        inference_routes, "_proxy_audio_upload",
        new=AsyncMock(return_value=SimpleNamespace(status_code=200)),
    ) as mock_proxy:
        await inference_routes.audio_transcriptions(
            request=SimpleNamespace(),
            file=_fake_file(),
            model="indic-conformer-600m-multilingual",
            language="hi",
            prompt=None,
            response_format="verbose_json",
            temperature=0.0,
            timestamp_granularities=None,
            stream=None,
        )

    mock_proxy.assert_awaited_once()
    assert mock_proxy.call_args.args[3] == "/audio/transcriptions"
    assert mock_proxy.call_args.kwargs.get("task_type") == "ASR"


@pytest.mark.asyncio
async def test_audio_transcriptions_omits_timestamp_granularities_when_not_given():
    with patch.object(
        inference_routes, "_proxy_audio_upload",
        new=AsyncMock(return_value=SimpleNamespace(status_code=200)),
    ) as mock_proxy:
        await inference_routes.audio_transcriptions(
            request=SimpleNamespace(),
            file=_fake_file(),
            model="svc-1",
            language=None,
            prompt=None,
            response_format="json",
            temperature=0.0,
            timestamp_granularities=None,
            stream=None,
        )

    data = mock_proxy.call_args.args[2]
    assert "timestamp_granularities[]" not in data


@pytest.mark.asyncio
async def test_audio_transcriptions_forwards_timestamp_granularities_as_list():
    """httpx needs a real list here (not a stringified one) so it serialises
    each entry as its own repeated multipart field, matching OpenAI's
    timestamp_granularities[] wire format."""
    with patch.object(
        inference_routes, "_proxy_audio_upload",
        new=AsyncMock(return_value=SimpleNamespace(status_code=200)),
    ) as mock_proxy:
        await inference_routes.audio_transcriptions(
            request=SimpleNamespace(),
            file=_fake_file(),
            model="svc-1",
            language=None,
            prompt=None,
            response_format="verbose_json",
            temperature=0.0,
            timestamp_granularities=["word", "segment"],
            stream=None,
        )

    data = mock_proxy.call_args.args[2]
    assert data["timestamp_granularities[]"] == ["word", "segment"]


@pytest.mark.asyncio
async def test_audio_transcriptions_forwards_stream_flag():
    with patch.object(
        inference_routes, "_proxy_audio_upload",
        new=AsyncMock(return_value=SimpleNamespace(status_code=200)),
    ) as mock_proxy:
        await inference_routes.audio_transcriptions(
            request=SimpleNamespace(),
            file=_fake_file(),
            model="svc-1",
            language=None,
            prompt=None,
            response_format="json",
            temperature=0.0,
            timestamp_granularities=None,
            stream=True,
        )

    data = mock_proxy.call_args.args[2]
    assert data["stream"] == "True"
