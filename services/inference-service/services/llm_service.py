"""OpenAI-compatible LLM proxy service."""

import asyncio
import io
import json
import logging
import math
import os
import shutil
import tempfile
import time
from typing import Any, AsyncIterator, BinaryIO, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from ai4i_core.context import (
    get_application_id,
    get_trace_id,
    set_llm_usage_input_tokens,
    set_llm_usage_model_id,
    set_llm_usage_model_name,
    set_llm_usage_output_tokens,
    set_llm_usage_cached_input_tokens,
)
from ai4i_core.observability.utils import get_llm_cached_tokens, get_llm_usage
from config import settings
from inference.inference_server_resolver import InferenceServerResolver
from services.service_fallback import (
    get_fallbacks,
    log_all_failed,
    log_failover,
    log_fallback_skipped,
    mark_sent_to_fallback,
    mark_served_by_fallback,
)
from services.guardrail import (
    GuardrailContext,
    GuardrailError,
    apply_input_guardrail,
    build_guardrail_context,
    process_response_text,
    schedule_audit_log,
)
from trace.request_span import traced_span, traced_inference, get_context_attributes


logger = logging.getLogger(__name__)

# Module-level singleton — mirrors the Orchestrator pattern so the TTL cache
# is shared across requests rather than rebuilt on every /chat call.
_resolver = InferenceServerResolver()

# Shared by the buffered, streaming and multipart paths so upstream transport
# failures read identically in the logs whichever entry point hit them.
_UPSTREAM_FAILED_LOG = "LLM upstream request failed (path=%s): %s"


def _transport_reason(exc: BaseException) -> str:
    """Failover reason of a transport failure: the client still gets a 502."""
    return "timeout" if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) else "unreachable"


def _all_unavailable(service_id: str) -> Dict[str, Any]:
    """503 body when the requested service and every configured fallback failed."""
    return {
        "error": {
            "message": f"Service '{service_id}' and its fallback service(s) are unavailable",
            "type": "all_services_unavailable",
        }
    }


def _write_temp_file(source: BinaryIO) -> str:
    """Copy ``source`` to a new temp file and return its path. Run via
    ``asyncio.to_thread`` — plain sync I/O would block the event loop."""
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        shutil.copyfileobj(source, tmp)
        return tmp.name


def _soundfile_minutes(source: BinaryIO) -> float:
    import soundfile as sf
    info = sf.info(source)
    return info.frames / float(info.samplerate) / 60.0 if info.samplerate else 0.0


async def _multipart_audio_minutes(files: Dict[str, Any]) -> float:
    """Billed audio_minutes for a multipart upload.

    Tries soundfile first — a metadata-only header read, same approach as the
    pass-through ASR services' billing (see trace/span_attributes.py's
    _decode_audio_duration_seconds) — but soundfile/libsndfile can't parse
    mp4-family containers (m4a/mp4) or webm, three of the formats these
    /audio/* routes advertise as supported. For those, fall back to ffprobe
    (bundled in the runtime image, see Dockerfile), which reads any container
    ffmpeg demuxes. ffprobe needs a seekable file — mp4's moov atom can sit at
    the end of the stream — so this spools to a temp file rather than piping.
    """
    file_tuple = files.get("file")
    if not file_tuple:
        return 0.0
    _, content, _ = file_tuple
    source = io.BytesIO(content) if isinstance(content, bytes) else content
    try:
        source.seek(0)  # the upstream upload left it at the end
        # In a thread: some formats (mp3) are scanned in full for the duration.
        return await asyncio.to_thread(_soundfile_minutes, source)
    except Exception:
        pass

    tmp_path = None
    try:
        source.seek(0)
        tmp_path = await asyncio.to_thread(_write_temp_file, source)
        return await _ffprobe_duration_seconds(tmp_path) / 60.0
    except Exception:
        logger.exception(
            "Audio duration decode failed for multipart upload — request will bill 0 units"
        )
        return 0.0
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# Long enough to read every packet of a file at the upload cap: a probe that
# times out bills the request 0 units.
_FFPROBE_TIMEOUT_SECONDS = 60


async def _run_ffprobe(*args: str) -> str:
    """Run ffprobe with ``args`` and return its stripped stdout."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_FFPROBE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        # wait_for only cancels the await, not ffprobe itself — reap it
        # here or a hung probe keeps running (and its fd on the already
        # -unlinked temp file keeps the disk space held) indefinitely.
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode(errors="replace").strip())
    return stdout.decode().strip()


async def _ffprobe_duration_seconds(tmp_path: str) -> float:
    """
    Duration in seconds via ffprobe, for containers soundfile can't parse.

    Reads the container's ``format=duration`` header first. Live-recorded
    WebM (e.g. browser MediaRecorder output, written to a non-seekable
    stream rather than a finalized file) has no Duration element in its
    Segment Info — ffprobe prints "N/A" for it even though the file is
    complete — so ``float()`` on that would raise and the upload would
    silently bill 0 units. Falling back to the last packet's timestamp
    recovers the real duration in that case.
    """
    raw = await _run_ffprobe(
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", tmp_path,
    )
    if raw != "N/A":
        return float(raw)

    raw = await _run_ffprobe(
        "-show_entries", "packet=pts_time",
        "-of", "default=noprint_wrappers=1:nokey=1", tmp_path,
    )
    last_pts_time = [line for line in raw.splitlines() if line.strip()][-1]
    return float(last_pts_time)

# This service only ever proxies OpenAI-compatible LLM calls — task_type is
# never derived per-request (unlike Orchestrator's task services, which read
# it from the client's payload), so it's a fixed fact about which code is
# running rather than a value to compute. _seed_model_attrs() below is the
# single place that stamps it, so success and every rejection path get it
# the same way instead of repeating the literal at each call site.
# OpenAI error types for /audio/speech errors, by status.
_OPENAI_ERROR_TYPES = {403: "permission_error", 404: "not_found", 503: "api_error"}


def _openai_error_type(status_code: int) -> str:
    if status_code in _OPENAI_ERROR_TYPES:
        return _OPENAI_ERROR_TYPES[status_code]
    return "api_error" if status_code >= 500 else "invalid_request_error"


_UPSTREAM_ERROR = "Upstream LLM error"


def upstream_error_message(body: Dict[str, Any]) -> Any:
    """The message of an upstream error body: ``detail``, ``error`` (an
    OpenAI object or a plain string) or ``message``."""
    error = body.get("error")
    if isinstance(error, dict):
        error = error.get("message")
    return body.get("detail") or error or body.get("message") or _UPSTREAM_ERROR


def openai_error_body(status_code: int, body: Any) -> Dict[str, Any]:
    """*body* as an OpenAI error, ``{"error": {"message", "type", ...}}``.
    An upstream OpenAI error is returned unchanged, keeping ``param`` and
    ``code``."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body
    message = upstream_error_message(body) if isinstance(body, dict) else _UPSTREAM_ERROR
    return {"error": {"message": str(message), "type": _openai_error_type(status_code)}}


def _is_json_content_type(content_type: Optional[str]) -> bool:
    media_type = (content_type or "").split(";")[0].strip().lower()
    return media_type == _JSON_CONTENT_TYPE or media_type.endswith("+json")


_TASK_TYPE_LLM = "LLM"
_SSE_DATA_PREFIX = "data:"

# /audio/speech passes task_type TTS through the chat flow (as
# /audio/transcriptions passes ASR through the multipart one): spans stamped
# TTS, the audio returned untouched, billed per input character like the
# Triton TTS path (mm_services.task_type decides the PPU unit).
_TASK_TYPE_TTS = "TTS"
_JSON_CONTENT_TYPE = "application/json"
# Upstream response headers not copied onto ours: hop-by-hop, or set by our
# own server/ASGI stack. Everything else (Content-Type, X-Sample-Rate, ...) is
# passed through unchanged.
_SPEECH_DROP_HEADERS = frozenset({
    "connection", "keep-alive", "transfer-encoding", "content-length",
    "content-encoding", "server", "date", "set-cookie",
})


def speech_characters(payload: Any) -> int:
    """The billed size of a /audio/speech request: its input's characters."""
    text = payload.get("input") if isinstance(payload, dict) else None
    return len(text) if isinstance(text, str) else 0


# /responses (OpenAI Responses API) serves several task types on one path:
# the task is the resolved service's mm_services.task_type, not the route.
# Only asr and tts services are served for now.
_TASK_TYPE_ASR = "ASR"
_RESPONSES_PATH = "/responses"
# Placeholder task type until the service is resolved; never put on a span.
_TASK_TYPE_RESPONSES = "RESPONSES"
_RESPONSES_TASK_TYPES = {"asr": _TASK_TYPE_ASR, "tts": _TASK_TYPE_TTS}
# auth-service permission ids (api_permissions.json) the dedicated endpoints
# of each task require: asr.inference and tts.inference.
_RESPONSES_PERMISSION_IDS = {_TASK_TYPE_ASR: 61, _TASK_TYPE_TTS: 62}


def responses_characters(payload: Any) -> int:
    """Billed size of a tts /responses request: the characters of its
    ``input`` — a string, or messages whose content is a string or
    ``input_text`` parts."""
    text = payload.get("input") if isinstance(payload, dict) else None
    if isinstance(text, str):
        return len(text)
    return sum(_message_characters(message) for message in text) if isinstance(text, list) else 0


def _message_characters(message: Any) -> int:
    """Characters of one /responses input message: its string content, or
    the text of its ``input_text`` parts."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return len(content)
    return sum(_input_text_characters(part) for part in content) if isinstance(content, list) else 0


def _input_text_characters(part: Any) -> int:
    if isinstance(part, dict) and part.get("type") == "input_text" and isinstance(part.get("text"), str):
        return len(part["text"])
    return 0


def _reply_audio_seconds(body: Any) -> Any:
    metadata = body.get("metadata") if isinstance(body, dict) else None
    return metadata.get("audio_seconds") if isinstance(metadata, dict) else None


def responses_audio_minutes(body: Any) -> Optional[float]:
    """Billed size of an asr /responses reply: ``metadata.audio_seconds`` in
    minutes. The request carries only an audio URL, which the model fetches
    itself, so the model's own count is the only one there is. None when it
    is missing, not a number, negative or not finite: such a reply can't be
    billed and is refused (see _refuse_unbillable_reply), never billed 0."""
    try:
        seconds = float(_reply_audio_seconds(body))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds / 60.0


def _is_completed_reply(body: Any) -> bool:
    return isinstance(body, dict) and body.get("status", "completed") == "completed"


def _refuse_unbillable_reply(
    responses: bool, task_type: str, status_code: int, body: Any, service_id: str,
) -> Tuple[int, Any]:
    """A completed asr /responses reply without a usable
    ``metadata.audio_seconds`` becomes a 502, logged as an error to alert on,
    instead of being served unbilled. Anything else is returned as is."""
    if not (responses and task_type == _TASK_TYPE_ASR and status_code < 400 and _is_completed_reply(body)):
        return status_code, body
    if responses_audio_minutes(body) is not None:
        return status_code, body
    logger.error(
        "ASR /responses reply from service %s has no usable metadata.audio_seconds (%r): refused with 502",
        service_id, _reply_audio_seconds(body),
    )
    return 502, {"error": {
        "message": "The speech-to-text model's reply has no usable metadata.audio_seconds, so it cannot be billed.",
        "type": "server_error",
        "code": "UNBILLABLE_REPLY",
    }}


def _set_audio_unit_type(infer_attrs: Dict[str, Any], task_type: str) -> None:
    """Same ai-inference span shape as the Triton TTS / ASR paths."""
    infer_attrs.pop("input_type", None)
    infer_attrs.pop("output_type", None)
    infer_attrs["unit_type"] = "audio_minutes" if task_type == _TASK_TYPE_ASR else "characters"


def _publish_input_units(units: Any, model_attrs: Dict[str, Any], infer_attrs: Dict[str, Any]) -> None:
    infer_attrs["input_tokens"] = units
    set_llm_usage_input_tokens(units)
    set_llm_usage_model_name(model_attrs["model_name"])


def _record_responses_usage(
    task_type: str, status_code: int, payload: Any, body: Any,
    model_attrs: Dict[str, Any], infer_attrs: Dict[str, Any],
) -> None:
    """Bills a /responses call in its task's unit, only when it completed."""
    if status_code >= 400 or not _is_completed_reply(body):
        return
    units = responses_audio_minutes(body) if task_type == _TASK_TYPE_ASR else responses_characters(payload)
    if units is not None:  # an unusable asr count was already refused as a 502
        _publish_input_units(units, model_attrs, infer_attrs)


def _record_speech_usage(payload: Any, model_attrs: Dict[str, Any], infer_attrs: Dict[str, Any]) -> None:
    """Billed only when audio came back; the PPU consumer bills input_tokens
    for a tts service. Published through the same context vars as chat
    tokens, so the route's _bridge_llm_usage_to_request bills it unchanged."""
    _publish_input_units(speech_characters(payload), model_attrs, infer_attrs)


def _record_chat_usage(body: Dict[str, Any], model_attrs: Dict[str, Any], infer_attrs: Dict[str, Any]) -> None:
    input_tokens, output_tokens = get_llm_usage(body)
    infer_attrs["input_tokens"] = input_tokens
    infer_attrs["output_tokens"] = output_tokens
    # Part of input_tokens served from vLLM's prefix cache;
    # the PPU consumer prices it at the cached input price.
    infer_attrs["cached_input_tokens"] = get_llm_cached_tokens(body)
    infer_attrs["output_type"] = "text"
    # vLLM echoes the real upstream model name in the response —
    # capture it for the model span (the client's `model` field
    # carried the service ID, not the upstream model name).
    model_attrs["model_name"] = body.get("model", "unknown")
    infer_attrs["model_name"] = model_attrs["model_name"]
    # Publish to context vars so ObservabilityMiddleware can
    # emit Prometheus token metrics without re-reading (and
    # therefore buffering) the response body.
    set_llm_usage_input_tokens(input_tokens)
    set_llm_usage_output_tokens(output_tokens)
    set_llm_usage_cached_input_tokens(infer_attrs["cached_input_tokens"])
    set_llm_usage_model_name(model_attrs["model_name"])


def _mark_upstream_failure(infer_attrs: Dict[str, Any], status_code: int, body: Any, *, keep_body: bool) -> Any:
    """Marks the span failed and returns the body to send on. Speech and
    /responses keep the upstream body (the route returns it as an OpenAI
    error, see openai_error_body); chat gets ``{"detail": ...}``."""
    infer_attrs["status"] = "failure"
    infer_attrs["status_code"] = status_code
    if isinstance(body, dict) and not keep_body:
        return {"detail": upstream_error_message(body)}
    return body


def _record_usage(
    responses: bool, speech: bool, task_type: str, status_code: int, payload: Any, body: Any,
    model_attrs: Dict[str, Any], infer_attrs: Dict[str, Any],
) -> None:
    """Puts the call's billed units on the ai-inference span, in the route's unit."""
    if responses:
        _record_responses_usage(task_type, status_code, payload, body, model_attrs, infer_attrs)
    elif isinstance(body, SpeechAudio):
        _record_speech_usage(payload, model_attrs, infer_attrs)
    elif isinstance(body, dict) and not speech:
        _record_chat_usage(body, model_attrs, infer_attrs)


_AUTH_TYPE_API_KEY = "api_key"
_PERMISSION_DENIED = "You do not have permission to access this endpoint."


def _permission_denied(message: str = _PERMISSION_DENIED) -> Tuple[int, Dict[str, Any]]:
    return 403, {"error": {"message": message, "type": "permission_error"}}


def _missing_gateway_header_error(headers: Any) -> Optional[Tuple[int, Dict[str, Any]]]:
    """403 when the request came through forward-auth (X-Auth-Type or
    X-Tenant-ID set) without a header the /responses checks read.
    auth-service sends X-Quota-Exhausted-Services on API-key calls only (JWT
    calls have no pay-per-use quota), so it is required unless X-Auth-Type
    says the call is not an API-key one."""
    auth_type = headers.get("X-Auth-Type")
    if not (auth_type or headers.get("X-Tenant-ID")):
        return None
    missing = None
    if headers.get("X-Permission-IDS") is None:
        missing = "X-Permission-IDS"
    elif auth_type in (None, "", _AUTH_TYPE_API_KEY) and headers.get("X-Quota-Exhausted-Services") is None:
        missing = "X-Quota-Exhausted-Services"
    if missing is None:
        return None
    logger.error("/responses request without the gateway's %s header: refused with 403", missing)
    return _permission_denied(f"Request refused: the gateway did not forward {missing}.")


def _task_permission_error(headers: Any, task_type: str) -> Optional[Tuple[int, Dict[str, Any]]]:
    """403 without the task's permission (asr.inference / tts.inference)."""
    raw_ids = headers.get("X-Permission-IDS")
    required = _RESPONSES_PERMISSION_IDS.get(task_type)
    if raw_ids is None or required is None or required in _header_ids(raw_ids):
        return None
    return _permission_denied()


def _task_quota_error(headers: Any, task_type: str) -> Optional[Tuple[int, Dict[str, Any]]]:
    """429 when the task type's quota is exhausted for the tenant."""
    exhausted = {
        s.strip().lower() for s in (headers.get("X-Quota-Exhausted-Services") or "").split(",") if s.strip()
    }
    if task_type.lower() not in exhausted:
        return None
    return 429, {"error": {
        "message": f"Quota exhausted for service '{task_type.lower()}' in the current billing period.",
        "type": "insufficient_quota",
        "code": "QUOTA_EXCEEDED",
    }}


def _header_ids(value: str) -> List[int]:
    """X-Permission-IDS, ``[61,62]``, as ints; anything unreadable is skipped."""
    ids = []
    for part in value.strip().strip("[]").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids


class SpeechAudio:
    """A successful /audio/speech reply: the upstream audio bytes and the
    headers to send on with them. Stands in for the JSON body ``forward``
    returns, so the chat proxy's (status_code, body) plumbing carries it."""

    __slots__ = ("content", "headers")

    def __init__(self, content: bytes, headers: Dict[str, str]):
        self.content = content
        self.headers = headers


class LLMProxyError(Exception):
    """
    Raised by ``_prepare_request`` when the request cannot proceed (service
    not found, MMS unreachable, tier not entitled). Carries the
    ``(status_code, body)`` the caller should surface, because the buffered
    and streaming entry points return different shapes for the same failure.

    Also carries whatever ``service_id``/``model_name`` ``_prepare_request``
    already knows at the point of rejection, so callers building the
    rejection-branch "model" span read them off the exception instead of
    re-deriving service_id from the raw payload a second time. model_name is
    only ever non-empty for the 403 (tier) case — MMS has already resolved
    it by then; the 404/503 cases fail resolution itself, so it's genuinely
    unknown there and defaults to "" (→ "unknown" in _seed_model_attrs).
    """

    def __init__(
        self, status_code: int, body: Any, *, service_id: str = "", model_name: str = "", task_type: str = "",
    ):
        super().__init__(f"llm proxy error {status_code}")
        self.status_code = status_code
        self.body = body
        self.service_id = service_id
        self.model_name = model_name
        # /responses: the resolved service's task type, when known by then.
        self.task_type = task_type


class UpstreamStreamError(Exception):
    """
    Raised by ``open_stream`` when upstream responds with a 4xx/5xx before
    any SSE body arrives. Error bodies are small and JSON (not SSE), so
    they're read eagerly and surfaced here rather than force-fit into the
    stream, letting callers fall back to a normal JSON error response.
    """

    def __init__(self, status_code: int, body: Any):
        super().__init__(f"upstream returned {status_code}")
        self.status_code = status_code
        self.body = body


# Response timeout setting of each audio endpoint.
_AUDIO_TIMEOUT_SETTINGS = {
    "/audio/transcriptions": "TIMEOUT_AUDIO_TRANSCRIPTIONS_API",
    "/audio/translations": "TIMEOUT_AUDIO_TRANSLATIONS_API",
    "/audio/speech": "TIMEOUT_AUDIO_SPEECH_API",
    _RESPONSES_PATH: "TIMEOUT_RESPONSES_API",
}


class OpenAIProxyService:
    """
    Thin proxy to an OpenAI-compatible upstream LLM server.

    Follows the OpenAI spec: the client sends the model name in ``model``,
    which we treat as the service ID. Resolves the upstream base URL from MMS
    using that model name (the same lookup Triton-backed services do with
    serviceId), appends the OpenAI-compatible path, and forwards the payload.
    """

    def __init__(self) -> None:
        # Response timeout of the chat routes; /audio/* have their own.
        self.timeout = float(settings.TIMEOUT_CHAT_COMPLETIONS_API or settings.TIMEOUT_LLM_INFERENCE)
        # Why the last upstream call failed (timeout / unreachable / upstream_5xx),
        # for the service_failover log line; the client always gets a 502.
        self._failure_reason: Optional[str] = None

    @staticmethod
    def _connect_timeout(timeout: float) -> float:
        """Limit on connecting: TIMEOUT_LLM_INFERENCE unless the endpoint's own
        timeout is shorter, so a long response timeout doesn't also delay the
        fallback from an unreachable model."""
        return min(timeout, float(settings.TIMEOUT_LLM_INFERENCE))

    def _audio_timeout(self, path: str) -> httpx.Timeout:
        """Timeout of the audio endpoint at ``path``."""
        seconds = float(getattr(settings, _AUDIO_TIMEOUT_SETTINGS[path]))
        return httpx.Timeout(seconds, connect=self._connect_timeout(seconds))

    async def resolve_upstream_url(self, service_id: str, path: str) -> Tuple[str, Dict[str, Any]]:
        """
        Look up the service in MMS and return (upstream_url, service_info).

        Raises:
            LookupError: service not found in MMS (→ 404)
            ConnectionError: MMS unreachable (→ 503)
            ValueError: endpoint missing in MMS response (→ 503)
        """
        service_info = await _resolver.resolve_service(service_id)

        if not service_info.get("is_published", False):
            raise LookupError(
                f"Service '{service_id}' is not published and cannot be used for inference"
            )

        # base_endpoint is the bare host for every task type; endpoint carries
        # the Triton suffix for non-llm services. Identical for llm services.
        base = (service_info.get("base_endpoint") or service_info.get("endpoint", "")).strip()
        if not base:
            raise ValueError(
                f"No endpoint configured in MMS for service '{service_id}'"
            )
        return f"{base.rstrip('/')}{path}", service_info

    async def forward_responses(
        self, upstream_url: str, payload: Any, service_info: Dict[str, Any]
    ) -> Tuple[int, Any]:
        """``forward`` with the /responses timeout, which covers long audio."""
        headers = self._build_headers(service_info, content_type=_JSON_CONTENT_TYPE)
        async with httpx.AsyncClient(timeout=self._audio_timeout(_RESPONSES_PATH)) as client:
            response = await client.post(upstream_url, json=payload, headers=headers)
        try:
            body = response.json()
        except Exception:
            body = {"raw": response.text}
        return response.status_code, body

    @staticmethod
    def _build_headers(
        service_info: Dict[str, Any], *, content_type: Optional[str] = None
    ) -> Dict[str, str]:
        """
        Build outbound headers for a call to this service's upstream
        endpoint. Adds `Authorization: Bearer <token>` when configured —
        omitted entirely otherwise, so unconfigured services see no change.

        Never log the return value — it may carry the real token.
        """
        headers: Dict[str, str] = {}
        if content_type:
            headers["Content-Type"] = content_type
        token = service_info.get("llm_auth_token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def forward(
        self, upstream_url: str, payload: Any, service_info: Dict[str, Any]
    ) -> Tuple[int, Any]:
        """
        POST ``payload`` to ``upstream_url`` and return (status_code, body).
        Body is parsed as JSON when possible, otherwise returned as
        ``{"raw": <text>}``.
        """
        headers = self._build_headers(service_info, content_type=_JSON_CONTENT_TYPE)
        timeout = httpx.Timeout(self.timeout, connect=self._connect_timeout(self.timeout))
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                upstream_url,
                json=payload,
                headers=headers,
            )

        try:
            body = response.json()
        except Exception:
            body = {"raw": response.text}

        return response.status_code, body

    @staticmethod
    def _json_instead_of_audio(response: httpx.Response) -> Dict[str, Any]:
        try:
            body = response.json()
        except Exception:
            body = None
        detail = upstream_error_message(body) if isinstance(body, dict) else None
        message = "Upstream returned JSON instead of audio"
        if detail and detail != _UPSTREAM_ERROR:
            message = f"{message}: {detail}"
        return {"error": {"message": message, "type": "api_error"}}

    async def forward_audio(
        self, upstream_url: str, payload: Any, service_info: Dict[str, Any]
    ) -> Tuple[int, Any]:
        """``forward`` for /audio/speech: a success body is the audio itself
        (SpeechAudio, bytes and headers untouched), an error body is parsed
        like ``forward`` does."""
        headers = self._build_headers(service_info, content_type=_JSON_CONTENT_TYPE)
        async with httpx.AsyncClient(timeout=self._audio_timeout("/audio/speech")) as client:
            response = await client.post(upstream_url, json=payload, headers=headers)

        if response.status_code < 400 and _is_json_content_type(response.headers.get("content-type")):
            # An error reply sent with a success status: not audio, so it is
            # neither returned as a success nor billed.
            return 502, self._json_instead_of_audio(response)
        if response.status_code < 400:
            out_headers = {
                k: v for k, v in response.headers.items() if k.lower() not in _SPEECH_DROP_HEADERS
            }
            return response.status_code, SpeechAudio(response.content, out_headers)
        try:
            body = response.json()
        except Exception:
            body = {"raw": response.text}
        return response.status_code, body

    @staticmethod
    def _enforce_tier_gate(
        service_id: str,
        service_info: Dict[str, Any],
        request: Optional[Any],
        *,
        model_name: str = "",
    ) -> None:
        """
        Reject the request when the caller's tier is not entitled to the
        service. Mirrors orchestrator.py for Triton services, and is only
        enforced when the service has explicit tier assignments.

        ``model_name`` is passed in already-resolved (from _prepare_request,
        which computes it before calling this) so a 403 here still carries
        the real model name on its "model" span instead of "unknown".
        """
        if request is None:
            return
        tier_id = request.headers.get("X-Tier-ID", "")
        if not tier_id:
            return
        allowed_tiers = [str(t) for t in service_info.get("tier_ids", [])]
        if allowed_tiers and tier_id not in allowed_tiers:
            raise LLMProxyError(
                403, {"detail": f"Service '{service_id}' is not available for your quota"},
                service_id=service_id, model_name=model_name,
            )

    async def _resolve_service(self, service_id: str, path: str) -> Tuple[str, Dict[str, Any]]:
        """The upstream URL and service_info of ``service_id`` from MMS (result
        is TTL-cached), as an LLMProxyError 404 or 503 when it can't be had."""
        try:
            return await self.resolve_upstream_url(service_id=service_id, path=path)
        except LookupError:
            logger.error("LLM service not found: %s", service_id)
            raise LLMProxyError(404, {"detail": f"Service '{service_id}' not found"}, service_id=service_id)
        except (ConnectionError, ValueError):
            logger.error("LLM proxy unavailable for service: %s", service_id)
            raise LLMProxyError(503, {"detail": "LLM service unavailable"}, service_id=service_id)

    def _check_task_service(
        self,
        path: str,
        task_type: str,
        service_id: str,
        service_info: Dict[str, Any],
        model_name: str,
        request: Optional[Any],
    ) -> str:
        """Checks the service can serve the route's task. Returns the task a
        /responses service resolved to, else ""."""
        if path != _RESPONSES_PATH:
            if task_type == _TASK_TYPE_TTS:
                self._check_speech_service(service_id, service_info, model_name)
            return ""
        # The requested service sets the task; a fallback must match it.
        expected = None if task_type == _TASK_TYPE_RESPONSES else task_type
        resolved_task = self._check_responses_service(service_id, service_info, model_name, expected)
        if request is not None and expected is None:
            # Read by the route's request span and ObservabilityMiddleware.
            request.state.task_type = resolved_task.lower()
        return resolved_task

    async def _prepare_request(
        self,
        path: str,
        payload: Any,
        request: Optional[Any] = None,
        *,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[str, str, str, Any, Dict[str, Any]]:
        """
        Shared pre-flight for both the buffered and the streaming proxy:

          1. Extract the service ID from the OpenAI `model` field
          2. Resolve endpoint + service_info from MMS (cached)
          3. Tier entitlement check — before any billing span is created
          4. Inject the real upstream model name into payload for vLLM

        Returns ``(url, service_id, model_name, payload, service_info)`` —
        callers pass ``service_info`` into ``forward()``/``open_stream()`` so
        a configured auth token reaches the outbound headers. Raises
        ``LLMProxyError`` when the request must not reach upstream, so the
        streaming path can never diverge from the buffered path on resolution
        or entitlement (a tier gate that only guards one of the two would let
        clients bypass quota simply by setting ``stream: true``).
        """
        # LLM follows the OpenAI spec: the client sends the model name in
        # `model`, which we treat as the service ID for MMS resolution and PPU
        # billing. The real upstream model is injected from adapter_config in
        # step 4 below, overwriting this before the request reaches vLLM.
        service_id = (payload.get("model") or "") if isinstance(payload, dict) else ""
        url, service_info = await self._resolve_service(service_id, path)

        # The real upstream model name from MMS adapter_config, replacing the
        # client's `model` value (which was the service ID) with the model
        # vLLM actually expects. Resolved here — before the tier gate, which
        # can itself raise — so a 403 rejection still carries the real model
        # name on its LLMProxyError instead of losing it to "unknown".
        model_name = (service_info.get("adapter_config") or {}).get("model_name", "") if isinstance(payload, dict) else ""

        resolved_task = self._check_task_service(
            path, task_type, service_id, service_info, model_name, request,
        )

        # Runs before creating billing spans so a 403 produces no ai-inference span.
        try:
            self._enforce_tier_gate(service_id, service_info, request, model_name=model_name)
        except LLMProxyError as exc:
            exc.task_type = resolved_task
            raise

        if model_name and isinstance(payload, dict):
            payload = {**payload, "model": model_name}

        # Registry identity (mm_models.model_id, via MMS) is known as soon as
        # the service resolves — unlike model_name below (the upstream
        # engine's own echoed value, only known after the response) — so set
        # it once here rather than duplicating this in both proxy_traced and
        # proxy_traced_stream. Same task-scoped contextvar->request.state
        # bridge _bridge_llm_usage_to_request() uses for the others.
        set_llm_usage_model_id(service_info.get("model_id") or "")

        return url, service_id, model_name, payload, service_info

    @staticmethod
    def _seed_model_attrs(
        model_attrs: Dict[str, Any],
        service_id: str,
        model_name: Optional[str] = None,
        *,
        task_type: str = _TASK_TYPE_LLM,
        failure_status_code: Optional[int] = None,
        is_fallback: bool = False,
    ) -> None:
        """
        Stamp the attrs every "model" span carries, regardless of outcome.

        task_type defaults to _TASK_TYPE_LLM (every JSON chat-completions call
        site omits the param, so it is unaffected), but the multipart audio
        routes pass their own ("ASR") so those spans are classified correctly
        instead of being lumped in with LLM traffic.

        ``failure_status_code`` marks a rejection span as failed, mirroring
        ``req_attrs["status"] = "failure"`` in routes/inference.py's request
        span. It matters most for proxy_multipart(), which never opens a
        "request" span — the model span this seeds is the *only* span in
        that trace, so without this it carries task_type but nothing marking
        the request as failed, e.g. for a rejected/never-forwarded audio
        upload. Success spans (the default, param omitted) are unaffected —
        the model span has never carried a status attribute on that path,
        and this doesn't change that.

        ``is_fallback`` tells apart the "model" span of a fallback attempt
        from the one for the originally requested service — both carry the
        same span name, so without this a trace with more than one "model"
        span (because a fallback ran) is ambiguous in the Logs Dashboard.
        """
        model_attrs["task_type"] = task_type
        model_attrs["model_name"] = model_name or "unknown"
        model_attrs["model_version"] = "unknown"
        model_attrs.update(get_context_attributes())
        model_attrs["service_id"] = service_id
        model_attrs["is_fallback"] = is_fallback
        if failure_status_code is not None:
            model_attrs["status"] = "failure"
            model_attrs["status_code"] = failure_status_code

    async def proxy_traced(
        self,
        path: str,
        payload: Any,
        request: Optional[Any] = None,
        *,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[int, Any]:
        """
        Full LLM proxy with MMS resolution, tier gate, and OTel spans.

        ``task_type`` classifies the spans and billing (default "LLM",
        unchanged for the chat routes). /audio/speech passes "TTS": the reply
        is the audio itself (SpeechAudio) and the PII guardrail, which works
        on chat ``messages``, is not applied.

        Order matches the Orchestrator + BaseTaskService pattern: steps 1-4
        run in ``_prepare_request`` (shared with the streaming path), then
        model + ai-inference spans wrap the actual forward.
        """
        try:
            url, service_id, model_name, payload, service_info = await self._prepare_request(
                path=path, payload=payload, request=request, task_type=task_type,
            )
        except LLMProxyError as exc:
            # A rejection here (404/403/503) means resolution never reached
            # the point of opening a "model" span below — but the telemetry
            # dashboard's task_type comes exclusively from that span, so
            # without one this trace would show task_type=null and never
            # match a task_types=llm filter. Emit a minimal model span, seeded
            # the same way as the success span below, so the failure is still
            # classifiable as an LLM request. service_id/model_name come off
            # the exception (whatever _prepare_request already resolved)
            # rather than re-deriving service_id from payload a second time.
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(
                    model_attrs, exc.service_id, exc.model_name,
                    task_type=task_type, failure_status_code=exc.status_code,
                )
            return exc.status_code, exc.body

        if task_type != _TASK_TYPE_LLM:
            status_code, body = await self._forward_traced(
                path, url, service_id, model_name, payload, service_info, task_type=task_type,
            )
            return await self._run_fallback_chain_llm(
                path, payload, service_id, service_info, request, status_code, body, task_type=task_type,
            )

        app_id = get_application_id()
        guardrail_ctx, payload, err = await self._apply_guardrail_input(app_id, payload)
        if err is not None:
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(model_attrs, service_id, model_name, failure_status_code=err[0])
            return err

        status_code, body = await self._forward_traced(path, url, service_id, model_name, payload, service_info)
        status_code, body = await self._run_fallback_chain_llm(
            path, payload, service_id, service_info, request, status_code, body
        )

        body, err = await self._apply_guardrail_output(guardrail_ctx, status_code, body, payload, app_id)
        if err is not None:
            return err

        return status_code, body

    async def _apply_guardrail_input(
        self, app_id: str, payload: Any
    ) -> Tuple[GuardrailContext, Any, Optional[Tuple[int, Any]]]:
        """Build guardrail context and apply input masking.
        Returns (ctx, masked_payload, error_response).
        error_response is non-None if the request should be blocked early."""
        ctx = GuardrailContext()
        try:
            ctx = await build_guardrail_context(app_id)
        except GuardrailError as exc:
            logger.error("PII policy evaluation failed, blocking request: %s", exc)
            schedule_audit_log(ctx=ctx, trace_id=get_trace_id(), model_request=payload, response={}, app_id=app_id, status_code=503)
            return ctx, payload, (503, {"error": {"message": "Request blocked: PII policy could not be evaluated", "type": "guardrail_error"}})
        if ctx.active:
            logger.info("══ GUARDRAIL REQUEST (app_id=%s) ══════════════", app_id)
            try:
                payload = await asyncio.to_thread(apply_input_guardrail, payload, ctx)
            except GuardrailError as exc:
                logger.error("PII input masking failed, blocking request: %s", exc)
                schedule_audit_log(ctx=ctx, trace_id=get_trace_id(), model_request=payload, response={}, app_id=app_id, status_code=503)
                return ctx, payload, (503, {"error": {"message": "Request blocked: PII policy enforcement failed", "type": "guardrail_error"}})
            logger.info("Scope: %s", ctx.scopes)
        return ctx, payload, None

    async def _run_fallback_chain_llm(
        self,
        path: str,
        payload: Any,
        service_id: str,
        service_info: Dict[str, Any],
        request: Optional[Any],
        status_code: int,
        body: Any,
        *,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[int, Any]:
        """Run the Application's fallback chain if the primary service returned 5xx."""
        if status_code < 500:
            return status_code, body
        fallbacks = await get_fallbacks(service_id)
        reason, tried = self._failure_reason or "upstream_5xx", [service_id]
        async for fb_id, fb_url, fb_model, fb_payload, fb_info in self._fallbacks_for(
            path, payload, service_id, request, fallbacks, task_type=task_type,
        ):
            log_failover(service_id, fb_id, reason)
            tried.append(fb_id)
            mark_sent_to_fallback(request, service_id)
            status_code, body = await self._forward_traced(
                path, fb_url, fb_id, fb_model, fb_payload, fb_info, is_fallback=True, task_type=task_type,
            )
            if status_code < 500:
                mark_served_by_fallback(request, service_id, fb_id)
                break
            reason = self._failure_reason or "upstream_5xx"
        if fallbacks and status_code >= 500:
            log_all_failed(service_id, tried)
            # Metrics label the failed request with the requested model,
            # not the last fallback _prepare_request resolved.
            set_llm_usage_model_id(service_info.get("model_id") or "")
            status_code, body = 503, _all_unavailable(service_id)
        return status_code, body

    async def _apply_guardrail_output(
        self,
        guardrail_ctx: GuardrailContext,
        status_code: int,
        body: Any,
        payload: Any,
        app_id: str,
    ) -> Tuple[Any, Optional[Tuple[int, Any]]]:
        """Process response through guardrail and fire audit log.
        Returns (body, error_response). error_response is non-None on early exit."""
        if not guardrail_ctx.active:
            return body, None
        if status_code == 200 and isinstance(body, dict):
            try:
                choices = body.get("choices") or []
                if choices and isinstance((choices[0].get("message") or {}).get("content"), str):
                    content = choices[0]["message"]["content"]
                    content = await asyncio.to_thread(process_response_text, content, guardrail_ctx)
                    body = {
                        **body,
                        "choices": [
                            {**choices[0], "message": {**choices[0]["message"], "content": content}},
                            *choices[1:],
                        ],
                    }
            except Exception:
                logger.error("Guardrail response processing failed, blocking response", exc_info=True)
                schedule_audit_log(ctx=guardrail_ctx, trace_id=get_trace_id(), model_request=payload, response={}, app_id=app_id, status_code=500)
                return body, (500, {"error": {"message": "Response blocked: PII policy enforcement failed", "type": "guardrail_error"}})
        schedule_audit_log(
            ctx=guardrail_ctx,
            trace_id=get_trace_id(),
            model_request=payload,
            response=body,
            app_id=app_id,
            status_code=status_code,
        )
        return body, None

    @staticmethod
    def _check_speech_service(service_id: str, service_info: Dict[str, Any], model_name: str) -> None:
        """/audio/speech reaches only an OpenAI-compatible tts service.

        A non-tts service would be billed in the wrong unit. OpenAI-compatible
        services are registered with their /v1 base (like /audio/transcriptions
        services); a Triton one is registered as host:port and does not serve
        /v1/audio/speech, so it is rejected before any call. The endpoint is
        used rather than inferenceServerType, which defaults to "triton" for
        every service the UI registers.
        """
        reason = None
        service_task = str(service_info.get("task_type") or "").lower()
        base = service_info.get("base_endpoint") or service_info.get("endpoint") or ""
        if service_task and service_task != "tts":
            reason = f"Service '{service_id}' is not a text-to-speech service"
        elif not urlparse(base).path.rstrip("/").endswith("/v1"):
            reason = (
                f"Service '{service_id}' is not an OpenAI-compatible text-to-speech "
                "service: its endpoint must end in /v1 (e.g. http://host:port/v1). "
                "Triton TTS services are served by /tts/inference"
            )
        if reason:
            raise LLMProxyError(
                400,
                {"error": {"message": reason, "type": "invalid_request_error", "param": "model"}},
                service_id=service_id, model_name=model_name,
            )

    @staticmethod
    def _check_responses_service(
        service_id: str, service_info: Dict[str, Any], model_name: str, expected: Optional[str],
    ) -> str:
        """/responses reaches only an OpenAI-compatible asr or tts service
        (registered with its /v1 base, as for /audio/*). Returns its task
        type ("ASR"/"TTS"), which classifies the spans and billing. A
        fallback must have the ``expected`` task type of the requested
        service, or it would be billed in another unit."""
        service_task = str(service_info.get("task_type") or "").lower()
        resolved = _RESPONSES_TASK_TYPES.get(service_task, "")
        base = service_info.get("base_endpoint") or service_info.get("endpoint") or ""
        reason = None
        if not resolved:
            reason = (
                f"Service '{service_id}' is not a speech-to-text or text-to-speech service; "
                "/responses serves only asr and tts services"
            )
        elif expected and resolved != expected:
            reason = f"Service '{service_id}' is not a {expected.lower()} service"
        elif not urlparse(base).path.rstrip("/").endswith("/v1"):
            reason = (
                f"Service '{service_id}' is not an OpenAI-compatible service: its endpoint "
                "must end in /v1 (e.g. http://host:port/v1)"
            )
        if reason:
            raise LLMProxyError(
                400,
                {"error": {"message": reason, "type": "invalid_request_error", "param": "model"}},
                service_id=service_id, model_name=model_name, task_type=resolved,
            )
        return resolved

    @staticmethod
    def _enforce_responses_access(
        service_id: str, model_name: str, task_type: str, request: Optional[Any],
    ) -> None:
        """The checks auth-service makes by path for /asr and /tts routes,
        made here once /responses knows the task type. Both read headers the
        gateway sets from /auth/validate.

        Fails closed: a request that came through forward-auth (X-Auth-Type
        or X-Tenant-ID set) but lacks a header a check needs is refused with
        403, not let through unchecked. A request with no gateway headers at
        all (an internal call) skips both checks, as it skips the tier gate.

        403 without the task's permission (asr.inference / tts.inference);
        429 when the task type's quota is exhausted for the tenant."""
        if request is None:
            return
        error = (
            _missing_gateway_header_error(request.headers)
            or _task_permission_error(request.headers, task_type)
            or _task_quota_error(request.headers, task_type)
        )
        if error is not None:
            status_code, body = error
            raise LLMProxyError(
                status_code, body, service_id=service_id, model_name=model_name, task_type=task_type,
            )

    async def proxy_responses(self, payload: Any, request: Optional[Any] = None) -> Tuple[int, Any]:
        """/responses (OpenAI Responses API) for asr and tts services.

        The request is forwarded unchanged (bar ``model``, swapped for the
        upstream model name) and the reply returned as is. The task type is
        the resolved service's, so spans, billing and quota are those of
        /audio/transcriptions or /audio/speech: asr billed in minutes from
        the reply's ``metadata.audio_seconds``, tts in input characters.
        """
        try:
            url, service_id, model_name, payload, service_info = await self._prepare_request(
                path=_RESPONSES_PATH, payload=payload, request=request, task_type=_TASK_TYPE_RESPONSES,
            )
            task_type = _RESPONSES_TASK_TYPES[str(service_info.get("task_type")).lower()]
            self._enforce_responses_access(service_id, model_name, task_type, request)
        except LLMProxyError as exc:
            # Never forwarded, so never billed; still traced, under the task
            # type when the service got that far.
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(
                    model_attrs, exc.service_id, exc.model_name,
                    task_type=exc.task_type, failure_status_code=exc.status_code,
                )
            return exc.status_code, exc.body

        status_code, body = await self._forward_traced(
            _RESPONSES_PATH, url, service_id, model_name, payload, service_info, task_type=task_type,
        )
        return await self._run_fallback_chain_llm(
            _RESPONSES_PATH, payload, service_id, service_info, request, status_code, body, task_type=task_type,
        )

    def _sender(self, responses: bool, speech: bool):
        """The upstream call for the route: JSON /responses, speech audio or chat."""
        if responses:
            return self.forward_responses
        return self.forward_audio if speech else self.forward

    async def _forward_traced(
        self,
        path: str,
        url: str,
        service_id: str,
        model_name: str,
        payload: Any,
        service_info: Dict[str, Any],
        *,
        is_fallback: bool = False,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[int, Any]:
        """One upstream call inside its own model + ai-inference spans, so a
        fallback attempt is traced (and billed) exactly like the requested
        service. ``is_fallback`` marks both spans so the fallback attempt can
        be told apart from the originally requested one in a trace.

        With task_type TTS (/audio/speech) the audio is passed back
        untouched and billed per input character instead of from a ``usage``
        block. On /responses (asr or tts) the JSON reply is passed back
        untouched and billed in the task's own unit (its ``usage`` is zero)."""
        responses = path == _RESPONSES_PATH
        speech = task_type == _TASK_TYPE_TTS and not responses
        with traced_span("model") as model_attrs:
            self._seed_model_attrs(
                model_attrs, service_id, model_name, is_fallback=is_fallback, task_type=task_type,
            )

            async with traced_inference(payload, task_type, logger) as infer_attrs:
                # service_id, tenantId and model_name must be set explicitly:
                # the PPU Kafka consumer reads only the ai-inference span.
                infer_attrs["service_id"] = service_id
                infer_attrs["tenantId"] = model_attrs.get("tenantId", "")
                infer_attrs["model_name"] = model_attrs["model_name"]
                infer_attrs["is_fallback"] = is_fallback
                if speech or responses:
                    _set_audio_unit_type(infer_attrs, task_type)

                logger.info("LLM proxy -> %s (service_id=%s)", url, service_id)
                try:
                    status_code, body = await self._sender(responses, speech)(url, payload, service_info)
                except httpx.RequestError as exc:
                    logger.warning(_UPSTREAM_FAILED_LOG, path, exc)
                    # traced_span only marks the span "failure" when an
                    # exception propagates out of the `with` block; returning
                    # here instead of raising would otherwise exit through the
                    # success branch and mismark this span 200/success even
                    # though the request never reached upstream.
                    infer_attrs["status"] = "failure"
                    infer_attrs["status_code"] = 502
                    self._failure_reason = _transport_reason(exc)
                    return 502, {"detail": "Upstream LLM request failed"}

                status_code, body = _refuse_unbillable_reply(responses, task_type, status_code, body, service_id)
                self._failure_reason = "upstream_5xx" if status_code >= 500 else None
                if status_code >= 400:
                    # Same reasoning as above: a real upstream 4xx/5xx doesn't
                    # raise, so the span must be marked failed explicitly or
                    # it silently reports success to the metering/logs pipeline.
                    body = _mark_upstream_failure(infer_attrs, status_code, body, keep_body=speech or responses)

                _record_usage(responses, speech, task_type, status_code, payload, body, model_attrs, infer_attrs)

        return status_code, body

    async def _fallbacks_for(
        self, path: str, payload: Any, service_id: str, request: Optional[Any], fallbacks: List[str],
        *, task_type: str = _TASK_TYPE_LLM,
    ):
        """Those of ``fallbacks`` that still resolve and pass the Tier gate, each
        prepared like the requested service (same messages, ``model`` = the
        fallback's upstream model name); the rest are logged as skipped."""
        if not isinstance(payload, dict):
            return
        for fallback_id in fallbacks:
            try:
                url, _, model_name, fb_payload, service_info = await self._prepare_request(
                    path=path, payload={**payload, "model": fallback_id}, request=request, task_type=task_type,
                )
            except LLMProxyError as exc:  # unknown, unpublished, out of Tier or wrong task
                log_fallback_skipped(service_id, fallback_id, f"http_{exc.status_code}")
                continue
            yield fallback_id, url, model_name, fb_payload, service_info


    async def open_stream(
        self, upstream_url: str, payload: Any, service_info: Dict[str, Any]
    ) -> Tuple[httpx.AsyncClient, httpx.Response]:
        """
        Send ``payload`` to ``upstream_url`` with the response streamed
        rather than buffered, returning the still-open ``(client, response)``
        pair once headers arrive so the caller can inspect
        ``response.status_code`` before committing to a streaming reply.

        Caller owns closing both (proxy_stream does this for the success
        path). Raises ``UpstreamStreamError`` for a 4xx/5xx upstream response.

        No httpx read timeout: ``self.timeout`` is per read in httpx, and a
        slow model under load would otherwise abort the stream mid-response.
        Only the start is time-limited — the response headers here, the
        first line in proxy_stream — so a server that accepts the connection
        and sends nothing raises ``httpx.ReadTimeout`` instead of hanging,
        and the request can still fail over.
        """
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=self._connect_timeout(self.timeout), read=None, write=self.timeout, pool=self.timeout,
            )
        )
        headers = self._build_headers(service_info, content_type=_JSON_CONTENT_TYPE)
        request = client.build_request(
            "POST", upstream_url, json=payload,
            headers=headers,
        )
        try:
            response = await asyncio.wait_for(client.send(request, stream=True), timeout=self.timeout)
        except asyncio.TimeoutError as exc:
            await client.aclose()
            raise httpx.ReadTimeout("LLM upstream sent no response headers in time") from exc
        except Exception:
            await client.aclose()
            raise

        if response.status_code >= 400:
            raw = await response.aread()
            await response.aclose()
            await client.aclose()
            try:
                body = json.loads(raw)
            except Exception:
                body = {"raw": raw.decode("utf-8", errors="replace")}
            raise UpstreamStreamError(response.status_code, body)

        return client, response

    @staticmethod
    def _with_include_usage(payload: Any) -> Any:
        """
        Return ``payload`` with ``stream_options.include_usage`` requested.

        Token counts otherwise never arrive on the streaming path, so PPU
        billing and metering would silently record zeros. Server-side
        ``setdefault`` semantics: an explicit client value (including
        ``False``) is honoured, and a non-dict ``stream_options`` is replaced
        rather than crashing on ``.setdefault``.
        """
        if not isinstance(payload, dict):
            return payload
        stream_options = payload.get("stream_options")
        if not isinstance(stream_options, dict):
            stream_options = {}
        else:
            stream_options = dict(stream_options)
        stream_options.setdefault("include_usage", True)
        return {**payload, "stream_options": stream_options}

    async def proxy_stream(
        self, path: str, payload: Any, service_info: Dict[str, Any]
    ) -> Tuple[str, int, Any]:
        """
        Streaming counterpart to ``forward()``. Opens the upstream connection
        and returns one of:
          ("error", status_code, body)     - upstream failure
          ("stream", 200, async_generator) - success; generator yields raw
              SSE lines (each with a trailing "\\n"), passed through
              unchanged from upstream and terminated by its own
              "data: [DONE]" event.

        Upstream is expected to already be an OpenAI-spec SSE emitter
        (vLLM/gemma server), so this passes bytes through rather than
        re-parsing and re-serializing each chunk.

        The stream only counts as started once its first line arrives within
        ``self.timeout`` (the headers are limited in open_stream). Until then
        nothing has reached the client, so a hung upstream is a 502 "error"
        the caller can still fail over; after it there is no read limit.
        """
        logger.info("LLM proxy (stream) -> %s", path)
        try:
            client, response = await self.open_stream(path, payload, service_info)
        except UpstreamStreamError as exc:
            self._failure_reason = "upstream_5xx" if exc.status_code >= 500 else None
            return "error", exc.status_code, exc.body
        except httpx.RequestError as exc:
            logger.warning(_UPSTREAM_FAILED_LOG, path, exc)
            self._failure_reason = _transport_reason(exc)
            return "error", 502, {"error": {"message": str(exc), "type": "upstream_error"}}

        lines = response.aiter_lines()
        try:
            first_line: Optional[str] = await asyncio.wait_for(lines.__anext__(), timeout=self.timeout)
        except StopAsyncIteration:
            first_line = None
        except (asyncio.TimeoutError, httpx.RequestError) as exc:
            await response.aclose()
            await client.aclose()
            logger.warning(_UPSTREAM_FAILED_LOG, path, type(exc).__name__)
            self._failure_reason = _transport_reason(exc)
            return "error", 502, {
                "error": {"message": "Upstream LLM stream did not start in time", "type": "upstream_error"}
            }

        async def gen() -> AsyncIterator[str]:
            # Raw SSE lines, blank lines included (they frame events); closes
            # the client/response once the stream ends or the consumer stops
            # iterating early (e.g. the browser disconnects).
            try:
                if first_line is not None:
                    yield f"{first_line}\n"
                async for line in lines:
                    yield f"{line}\n"
            finally:
                await response.aclose()
                await client.aclose()

        return "stream", 200, gen()

    async def proxy_traced_stream(
        self,
        path: str,
        payload: Any,
        request: Optional[Any] = None,
    ) -> Tuple[str, int, Any, Optional[Dict[str, str]]]:
        """
        Streaming counterpart to ``proxy_traced()``. Shares
        ``_prepare_request`` with it, so MMS resolution, the tier gate and the
        upstream model-name injection behave identically whether the client
        asked for a stream or not.

        On the "stream" path the spans are opened lazily inside the returned
        generator and only finalize once the caller fully iterates it (i.e.
        once the client has read the whole SSE response) — callers must
        consume it to completion, not just discard it, or the ai-inference
        span used for PPU billing never gets logged.

        On the "error" path, the caller (``_run_llm_chat_stream`` in
        routes/inference.py) opens its "request" span only *after* this
        method returns — so a "model" span created eagerly in here, before
        that "request" span exists, has no parent in the active OTel context
        and exports as its own disconnected root (different otel_trace_id
        than its sibling "request" span). This method therefore does NOT
        open a "model" span for either error branch itself; it instead
        returns ``model_ctx`` — {"service_id", "model_name"} — as the 4th
        tuple element (``None`` for the "stream" kind) so the caller can
        build that span from inside its already-open "request" span, keeping
        the tree intact. The dashboard is unaffected either way (it groups
        by correlation_id, not OTel parent linkage), but the raw trace data
        is now consistent.
        """
        try:
            url, service_id, model_name, payload, service_info = await self._prepare_request(
                path=path, payload=payload, request=request,
            )
        except LLMProxyError as exc:
            model_ctx = {"service_id": exc.service_id, "model_name": exc.model_name}
            return "error", exc.status_code, exc.body, model_ctx

        app_id = get_application_id()
        guardrail_ctx, payload, guard_error = await self._prepare_stream_guardrail(
            app_id, payload, service_id, model_name
        )
        if guard_error is not None:
            return guard_error

        payload = self._with_include_usage(payload)

        # The request / model / ai-inference spans open only once the stream
        # has started (inside the generators below), so they measure from
        # here, or they would leave out the wait for the first token.
        started_at = time.time()
        kind, status_code, result, service_id, model_name, payload, service_info, is_fallback = (
            await self._proxy_stream_with_fallbacks(
                path, url, payload, service_id, model_name, request, service_info
            )
        )

        if kind == "error":
            if guardrail_ctx.active:
                schedule_audit_log(
                    ctx=guardrail_ctx,
                    trace_id=get_trace_id(),
                    model_request=payload,
                    response=result,
                    app_id=app_id,
                    status_code=status_code,
                )
            model_ctx = {"service_id": service_id, "model_name": model_name}
            return "error", status_code, result, model_ctx

        # 4th element on success: when the stream was requested, for the
        # route's "request" span (opened once the client starts reading).
        return "stream", 200, self._traced_stream_gen(
            result, service_id, model_name, payload, guardrail_ctx, app_id, started_at, is_fallback
        ), {"started_at": started_at}

    async def _prepare_stream_guardrail(
        self,
        app_id: str,
        payload: Any,
        service_id: str,
        model_name: str,
    ) -> Tuple["GuardrailContext", Any, Optional[Tuple]]:
        """Build guardrail context and apply input masking. Returns (ctx, payload, error_tuple_or_none)."""
        guardrail_ctx = GuardrailContext()
        try:
            guardrail_ctx = await build_guardrail_context(app_id)
        except GuardrailError as exc:
            logger.error("PII policy evaluation failed, blocking stream request: %s", exc)
            schedule_audit_log(
                ctx=guardrail_ctx, trace_id=get_trace_id(),
                model_request=payload, response={}, app_id=app_id, status_code=503,
            )
            model_ctx = {"service_id": service_id, "model_name": model_name}
            return guardrail_ctx, payload, (
                "error", 503,
                {"error": {"message": "Request blocked: PII policy could not be evaluated", "type": "guardrail_error"}},
                model_ctx,
            )

        if guardrail_ctx.active:
            try:
                payload = await asyncio.to_thread(apply_input_guardrail, payload, guardrail_ctx)
            except GuardrailError as exc:
                logger.error("PII input masking failed, blocking stream request: %s", exc)
                schedule_audit_log(
                    ctx=guardrail_ctx, trace_id=get_trace_id(),
                    model_request=payload, response={}, app_id=app_id, status_code=503,
                )
                model_ctx = {"service_id": service_id, "model_name": model_name}
                return guardrail_ctx, payload, (
                    "error", 503,
                    {"error": {"message": "Request blocked: PII policy enforcement failed", "type": "guardrail_error"}},
                    model_ctx,
                )

        return guardrail_ctx, payload, None

    async def _proxy_stream_with_fallbacks(
        self,
        path: str,
        url: str,
        payload: Any,
        service_id: str,
        model_name: str,
        request: Optional[Any],
        service_info: Dict[str, Any],
    ) -> Tuple[str, int, Any, str, str, Any, Dict[str, Any], bool]:
        """Run proxy_stream with automatic failover; return the winning (kind,
        status, result, ids, is_fallback)."""
        kind, status_code, result = await self.proxy_stream(path=url, payload=payload, service_info=service_info)
        if kind != "error" or status_code < 500:
            return kind, status_code, result, service_id, model_name, payload, service_info, False

        # Nothing has reached the client yet, so the stream can still move
        # to a fallback; once a stream has started it is never switched.
        fallbacks = await get_fallbacks(service_id)
        reason, tried = self._failure_reason or "upstream_5xx", [service_id]
        is_fallback = False
        async for fb_id, fb_url, fb_model, fb_payload, fb_info in self._fallbacks_for(
            path, payload, service_id, request, fallbacks
        ):
            log_failover(service_id, fb_id, reason)
            tried.append(fb_id)
            mark_sent_to_fallback(request, service_id)
            kind, status_code, result = await self.proxy_stream(path=fb_url, payload=fb_payload, service_info=fb_info)
            if kind == "stream" or status_code < 500:
                mark_served_by_fallback(request, service_id, fb_id)
                service_id, model_name, payload, service_info = fb_id, fb_model, fb_payload, fb_info
                is_fallback = True
                break
            reason = self._failure_reason or "upstream_5xx"

        if fallbacks and kind == "error" and status_code >= 500:
            log_all_failed(service_id, tried)
            set_llm_usage_model_id(service_info.get("model_id") or "")
            status_code, result = 503, _all_unavailable(service_id)

        return kind, status_code, result, service_id, model_name, payload, service_info, is_fallback

    async def _traced_stream_gen(
        self,
        result: Any,
        service_id: str,
        model_name: str,
        payload: Any,
        guardrail_ctx: "GuardrailContext",
        app_id: str,
        started_at: float,
        is_fallback: bool = False,
    ) -> AsyncIterator[str]:
        """Async generator that wraps the upstream SSE stream in OTel spans."""
        with traced_span("model", start_time=started_at) as model_attrs:
            self._seed_model_attrs(model_attrs, service_id, model_name, is_fallback=is_fallback)
            set_llm_usage_model_name(model_attrs["model_name"])

            async with traced_inference(payload, _TASK_TYPE_LLM, logger, start_time=started_at) as infer_attrs:
                # service_id, tenantId and model_name must be set explicitly:
                # the PPU Kafka consumer reads only the ai-inference span.
                infer_attrs["service_id"] = service_id
                infer_attrs["tenantId"] = model_attrs.get("tenantId", "")
                infer_attrs["model_name"] = model_attrs["model_name"]
                infer_attrs["is_fallback"] = is_fallback
                infer_attrs["output_type"] = "text"

                if not guardrail_ctx.active:
                    async for line in result:
                        self._record_stream_usage(line, infer_attrs)
                        yield line
                else:
                    # Guardrail active — buffer full content, process, re-emit.
                    # PII masking requires the complete text; streaming is
                    # sacrificed for correctness when a policy is applied.
                    async for line in self._buffered_guardrail_gen(
                        result, infer_attrs, guardrail_ctx, payload, app_id
                    ):
                        yield line

    async def _buffered_guardrail_gen(
        self,
        result: Any,
        infer_attrs: Dict[str, Any],
        guardrail_ctx: "GuardrailContext",
        payload: Any,
        app_id: str,
    ) -> AsyncIterator[str]:
        """Buffer the full SSE stream, apply PII masking, then emit a single synthetic chunk."""
        full_content: List[str] = []
        last_chunk: Optional[Dict[str, Any]] = None
        async for line in result:
            self._record_stream_usage(line, infer_attrs)
            if not line.startswith(_SSE_DATA_PREFIX):
                continue
            data = line[len(_SSE_DATA_PREFIX):].strip()
            if not data or data == "[DONE]":
                continue
            try:
                chunk = json.loads(data)
                delta_content = (
                    (chunk.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
                )
                if delta_content:
                    full_content.append(delta_content)
                last_chunk = chunk
            except Exception:
                pass

        raw_content = "".join(full_content)
        processed = await asyncio.to_thread(process_response_text, raw_content, guardrail_ctx)

        if last_chunk is not None:
            choices = last_chunk.get("choices") or [{}]
            synthetic = {
                **last_chunk,
                "choices": [{**choices[0], "delta": {"content": processed, "role": "assistant"}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(synthetic)}\n\n"
            schedule_audit_log(
                ctx=guardrail_ctx, trace_id=get_trace_id(),
                model_request=payload, response=synthetic, app_id=app_id, status_code=200,
            )
        else:
            schedule_audit_log(
                ctx=guardrail_ctx, trace_id=get_trace_id(),
                model_request=payload, response={}, app_id=app_id, status_code=200,
            )
        yield "data: [DONE]\n\n"

    @staticmethod
    def _record_stream_usage(line: str, infer_attrs: Dict[str, Any]) -> None:
        """
        Parse one raw SSE line and, when it carries a ``usage`` block, record
        the token counts onto the ai-inference span and the context vars.

        ``get_llm_usage()`` returns (0, 0) both when a chunk carries no
        ``usage`` block at all (every normal content-delta chunk) and when it
        carries a genuinely all-zero one (e.g. a request rejected/truncated
        before producing tokens). Checking the block's presence directly,
        instead of the truthiness of the extracted counts, tells those apart
        so a real zero-token usage chunk still gets recorded.
        """
        if not line.startswith(_SSE_DATA_PREFIX):
            return
        data = line[len(_SSE_DATA_PREFIX):].strip()
        if not data or data == "[DONE]":
            return
        try:
            chunk = json.loads(data)
        except Exception:
            return
        if not (isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict)):
            return

        input_tokens, output_tokens = get_llm_usage(chunk)
        infer_attrs["input_tokens"] = input_tokens
        infer_attrs["output_tokens"] = output_tokens
        infer_attrs["cached_input_tokens"] = get_llm_cached_tokens(chunk)
        set_llm_usage_input_tokens(input_tokens)
        set_llm_usage_output_tokens(output_tokens)
        set_llm_usage_cached_input_tokens(infer_attrs["cached_input_tokens"])

    async def proxy_multipart(
        self,
        path: str,
        *,
        files: Dict[str, Any],
        data: Optional[Dict[str, Any]] = None,
        request: Optional[Any] = None,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[int, Any]:
        """
        Forward a ``multipart/form-data`` POST. Used by the /audio/*
        passthrough routes — kept separate from ``proxy_traced()`` so the JSON
        path stays 1:1 unchanged.

        ``files`` is the ``{field_name: (filename, bytes, content_type)}``
        dict that ``httpx.AsyncClient.post`` expects. ``data`` carries the
        non-file form fields (e.g. ``language``, …).

        ``task_type`` classifies the spans this call opens (default "LLM",
        unchanged for callers that don't pass it) — e.g. "ASR" for
        /audio/transcriptions, so its traces and billed units line up with
        the native ASR pipeline instead of being lumped in as LLM traffic.

        Endpoint resolution uses MMS via the `model` form field — the OpenAI
        service identifier (same as JSON routes). The real upstream model name
        is injected from adapter_config before forwarding. If that upstream is
        unreachable (transport error / 5xx) the upload moves to the
        Application's fallbacks for the service, like the JSON routes.
        """
        data = dict(data or {})
        service_id = data.get("model", "") or ""

        url, service_info, err = await self._resolve_multipart_service(service_id, path, task_type=task_type)
        if err is not None:
            return err

        # Registry identity, same context-var bridge _prepare_request uses for
        # the JSON routes — read by the route's "request" span / Prometheus
        # metrics via _bridge_llm_usage_to_request().
        set_llm_usage_model_id(service_info.get("model_id") or "")

        # The real upstream model name from MMS adapter_config — resolved
        # here, before the tier gate, so a 403 rejection's model span still
        # carries it instead of "unknown" (service_info already has it;
        # mirrors _prepare_request's ordering for the JSON entry points).
        model_name = (service_info.get("adapter_config") or {}).get("model_name", "")

        tier_err = self._check_multipart_tier(service_id, model_name, service_info, request, task_type=task_type)
        if tier_err is not None:
            return tier_err

        if model_name:
            data["model"] = model_name

        logger.info("LLM proxy (multipart) -> %s (service_id=%s)", url, service_id)
        return await self._multipart_with_fallbacks(
            path, url, files, data, service_id, service_info, request, task_type=task_type
        )

    async def _resolve_multipart_service(
        self, service_id: str, path: str, *, task_type: str = _TASK_TYPE_LLM
    ) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[Tuple[int, Any]]]:
        """Resolve service URL from MMS. Returns (url, service_info, error_or_none)."""
        try:
            url, service_info = await self.resolve_upstream_url(service_id=service_id, path=path)
            return url, service_info, None
        except LookupError:
            logger.error("LLM audio service not found: %s", service_id)
            # proxy_multipart never opens a "request" span (see routes calling
            # it), so this model span is the ONLY span in the trace — without
            # a failure marking here, the whole request is untraceable as
            # failed anywhere in the pipeline.
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(model_attrs, service_id, task_type=task_type, failure_status_code=404)
            return None, None, (404, {"error": {"message": f"Service '{service_id}' not found", "type": "not_found"}})
        except (ConnectionError, ValueError):
            logger.error("LLM audio proxy unavailable for service: %s", service_id)
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(model_attrs, service_id, task_type=task_type, failure_status_code=503)
            return None, None, (503, {"error": {"message": "Service unavailable", "type": "api_error"}})

    def _check_multipart_tier(
        self,
        service_id: str,
        model_name: str,
        service_info: Dict[str, Any],
        request: Optional[Any],
        *,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Optional[Tuple[int, Any]]:
        """Check tier entitlement for multipart uploads. Returns error tuple or None."""
        if request is None:
            return None
        tier_id = request.headers.get("X-Tier-ID", "")
        if not tier_id:
            return None
        allowed_tiers = [str(t) for t in service_info.get("tier_ids", [])]
        if allowed_tiers and tier_id not in allowed_tiers:
            with traced_span("model") as model_attrs:
                self._seed_model_attrs(
                    model_attrs, service_id, model_name, task_type=task_type, failure_status_code=403
                )
            return 403, {"error": {
                "message": f"Service '{service_id}' is not available for your quota",
                "type": "permission_error",
            }}
        return None

    async def _forward_multipart_traced(
        self,
        path: str,
        url: str,
        files: Dict[str, Any],
        data: Dict[str, Any],
        service_id: str,
        model_name: str,
        service_info: Dict[str, Any],
        task_type: str,
        *,
        is_fallback: bool = False,
    ) -> Tuple[int, Any]:
        """One multipart upload inside its own model + ai-inference spans, so a
        fallback attempt is traced (and billed) exactly like the requested
        service — multipart counterpart of _forward_traced. Billed input_tokens
        is the uploaded file's real duration in minutes (audio_minutes unit),
        same basis the native ASR pipeline bills on."""
        with traced_span("model") as model_attrs:
            self._seed_model_attrs(model_attrs, service_id, model_name, task_type=task_type, is_fallback=is_fallback)

            async with traced_inference({}, task_type, logger) as infer_attrs:
                # service_id, tenantId and model_name must be set explicitly:
                # the PPU Kafka consumer reads only the ai-inference span.
                infer_attrs["service_id"] = service_id
                infer_attrs["tenantId"] = model_attrs.get("tenantId", "")
                infer_attrs["model_name"] = model_attrs["model_name"]
                infer_attrs["is_fallback"] = is_fallback
                infer_attrs["output_type"] = "text"

                status_code, body = await self._post_multipart(path, url, files, data, service_info)
                if status_code >= 400:
                    infer_attrs["status"] = "failure"
                    infer_attrs["status_code"] = status_code
                else:
                    infer_attrs["input_tokens"] = await _multipart_audio_minutes(files)

                # Published for the route's "request" span / Prometheus metrics
                # (_bridge_llm_usage_to_request) — a fallback attempt runs this
                # again, so the context var ends up holding whichever attempt
                # actually served the response, same as the JSON routes.
                set_llm_usage_input_tokens(infer_attrs["input_tokens"])
                set_llm_usage_model_name(infer_attrs["model_name"])

        return status_code, body

    async def _multipart_with_fallbacks(
        self,
        path: str,
        url: str,
        files: Dict[str, Any],
        data: Dict[str, Any],
        service_id: str,
        service_info: Dict[str, Any],
        request: Optional[Any],
        *,
        task_type: str = _TASK_TYPE_LLM,
    ) -> Tuple[int, Any]:
        """Post multipart upload with automatic failover on 5xx."""
        model_name = data.get("model", "")
        status_code, body = await self._forward_multipart_traced(
            path, url, files, data, service_id, model_name, service_info, task_type,
        )
        if status_code < 500:
            return status_code, body

        # Same rule as the JSON routes: only an unreachable model moves the
        # upload to the Application's fallbacks. The file bytes are in
        # memory, so every fallback gets the same upload.
        fallbacks = await get_fallbacks(service_id)
        reason, tried = self._failure_reason or "upstream_5xx", [service_id]
        async for fb_id, fb_url, fb_model, fb_data, fb_info in self._fallbacks_for(
            path, data, service_id, request, fallbacks
        ):
            log_failover(service_id, fb_id, reason)
            tried.append(fb_id)
            mark_sent_to_fallback(request, service_id)
            status_code, body = await self._forward_multipart_traced(
                path, fb_url, files, fb_data, fb_id, fb_model, fb_info, task_type, is_fallback=True,
            )
            if status_code < 500:
                mark_served_by_fallback(request, service_id, fb_id)
                break
            reason = self._failure_reason or "upstream_5xx"

        if fallbacks and status_code >= 500:
            log_all_failed(service_id, tried)
            # Metrics label the failed request with the requested model,
            # not the last fallback _prepare_request resolved.
            set_llm_usage_model_id(service_info.get("model_id") or "")
            status_code, body = 503, _all_unavailable(service_id)

        return status_code, body

    async def _post_multipart(
        self,
        path: str,
        url: str,
        files: Dict[str, Any],
        data: Dict[str, Any],
        service_info: Dict[str, Any],
    ) -> Tuple[int, Any]:
        """One multipart upload to ``url``; a transport failure is a 502."""
        # No content_type override: httpx computes the multipart boundary
        # Content-Type itself from `files`, as long as headers doesn't
        # already set one — _build_headers only ever adds Authorization.
        headers = self._build_headers(service_info)
        try:
            async with httpx.AsyncClient(timeout=self._audio_timeout(path)) as client:
                response = await client.post(url, files=files, data=data, headers=headers)
        except httpx.RequestError as exc:
            logger.warning(
                _UPSTREAM_FAILED_LOG, path, exc
            )
            self._failure_reason = _transport_reason(exc)
            return 502, {
                "error": {"message": str(exc), "type": "upstream_error"}
            }
        self._failure_reason = "upstream_5xx" if response.status_code >= 500 else None

        try:
            return response.status_code, response.json()
        except Exception:
            # Non-JSON 200 (response_format=text) or non-JSON error body
            # — return the raw text so the route layer can decide how to
            # surface it (text/plain vs JSON-wrapped).
            return response.status_code, response.text
