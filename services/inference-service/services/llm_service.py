"""OpenAI-compatible LLM proxy service."""

import asyncio
import io
import json
import logging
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
from services import response_store
from services.guardrail import (
    GuardrailContext,
    GuardrailError,
    apply_input_guardrail,
    build_guardrail_context,
    process_response_text,
    process_responses_output,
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

# OpenAI-compatible APIs are served under /v1.
_OPENAI_API_PREFIX = "/v1"


def _endpoint_path(endpoint: str) -> str:
    """The path of a registered endpoint, without a trailing slash."""
    return urlparse(endpoint).path.rstrip("/")


def _openai_upstream_url(endpoint: str, path: str) -> str:
    """``endpoint`` joined to the OpenAI route ``path`` with exactly one /v1.

    An OpenAI-compatible service may be registered as http://host:port or as
    http://host:port/v1, and routes pass their path with or without /v1
    (/v1/chat/completions, /audio/speech): every combination gives
    http://host:port/v1/<route>, never /v1/v1/<route> nor a missing /v1.
    """
    root = endpoint.strip().rstrip("/")
    if _endpoint_path(root).endswith(_OPENAI_API_PREFIX):
        root = root[: -len(_OPENAI_API_PREFIX)]
    if not path.startswith(_OPENAI_API_PREFIX + "/"):
        path = _OPENAI_API_PREFIX + path
    return f"{root}{path}"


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


# OpenAI Responses API (POST /v1/responses), for llm services. It runs the
# chat flow unchanged: request preparation, Tier gate, fallbacks, PII
# guardrail, spans and token billing. The request goes to the model as sent
# (bar `model`, swapped for the upstream model name, and the caller tags) and
# the model's reply comes back unchanged, errors included.
RESPONSES_PATH = "/v1/responses"
# Stream events that carry the final Response object, with its `usage`.
_RESPONSES_TERMINAL_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})
# The stream events whose Response is recorded for GET / cancel / DELETE
# /responses/{id}: the first one, and the terminal ones.
_RESPONSES_RECORDED_EVENTS = _RESPONSES_TERMINAL_EVENTS | {"response.created"}


def _stores(payload: Any) -> bool:
    """Whether the model is asked to keep the response (OpenAI's `store`,
    true unless set false), so its id is recorded for later calls."""
    return isinstance(payload, dict) and payload.get("store") is not False


async def _remember_response(path: str, status_code: int, payload: Any, body: Any, service_id: str) -> None:
    """Record a /v1/responses reply for GET / cancel / DELETE /responses/{id}:
    *service_id* is the service that answered, a fallback included."""
    if path == RESPONSES_PATH and status_code < 400 and _stores(payload):
        await response_store.remember(body, service_id)


def _sse_json(line: str) -> Any:
    """The JSON of one SSE ``data:`` line, or None (other lines, [DONE], bad JSON)."""
    if not line.startswith(_SSE_DATA_PREFIX):
        return None
    data = line[len(_SSE_DATA_PREFIX):].strip()
    if not data or data == "[DONE]":
        return None
    try:
        return json.loads(data)
    except Exception:
        return None


def _usage_carrier(chunk: Any) -> Optional[Dict[str, Any]]:
    """The object holding a stream chunk's ``usage`` block: the chunk itself
    (chat), or the Response object of a terminal Responses event."""
    if not isinstance(chunk, dict):
        return None
    if isinstance(chunk.get("usage"), dict):
        return chunk
    response = chunk.get("response")
    if isinstance(response, dict) and isinstance(response.get("usage"), dict):
        return response
    return None


def _sse_event(event: Dict[str, Any]) -> str:
    """One Responses API stream event, framed as OpenAI sends it."""
    return f"event: {event.get('type', '')}\ndata: {json.dumps(event)}\n\n"


def _replayed_part_events(ids: Dict[str, Any], part: Any) -> List[Dict[str, Any]]:
    """The events of one content part of a message: added / done, with the
    whole output_text sent as one delta in between."""
    if not (isinstance(part, dict) and part.get("type") == "output_text"):
        return [
            {"type": "response.content_part.added", **ids, "part": part},
            {"type": "response.content_part.done", **ids, "part": part},
        ]
    text = part.get("text") or ""
    return [
        {"type": "response.content_part.added", **ids, "part": {**part, "text": ""}},
        {"type": "response.output_text.delta", **ids, "delta": text, "logprobs": []},
        {"type": "response.output_text.done", **ids, "text": text, "logprobs": []},
        {"type": "response.content_part.done", **ids, "part": part},
    ]


def _replayed_item_events(index: int, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The events of one output item: added / done, with a message's content
    parts in between. Other items (function calls, reasoning) are sent whole."""
    parts = item.get("content") if item.get("type") == "message" else None
    if not isinstance(parts, list):
        return [
            {"type": "response.output_item.added", "output_index": index, "item": item},
            {"type": "response.output_item.done", "output_index": index, "item": item},
        ]
    events: List[Dict[str, Any]] = [{
        "type": "response.output_item.added", "output_index": index,
        "item": {**item, "content": [], "status": "in_progress"},
    }]
    for part_index, part in enumerate(parts):
        ids = {"item_id": item.get("id"), "output_index": index, "content_index": part_index}
        events.extend(_replayed_part_events(ids, part))
    events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    return events


def _replayed_response_events(created: Optional[Dict[str, Any]], final: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The events of a Responses stream rebuilt from its final Response
    object, for a stream buffered by the PII guardrail (masking needs the
    whole text): response.created as the model sent it, then each output
    item's events, then the terminal event. Numbered afresh, as only these
    events are sent."""
    response = final.get("response") or {}
    events: List[Dict[str, Any]] = [created] if created is not None else []
    for index, item in enumerate(response.get("output") or []):
        if isinstance(item, dict):
            events.extend(_replayed_item_events(index, item))
    events.append(final)
    return [{**event, "sequence_number": number} for number, event in enumerate(events)]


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

    def __init__(self, status_code: int, body: Any, *, service_id: str = "", model_name: str = ""):
        super().__init__(f"llm proxy error {status_code}")
        self.status_code = status_code
        self.body = body
        self.service_id = service_id
        self.model_name = model_name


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

    async def resolve_upstream_url(
        self, service_id: str, path: str, *, published_only: bool = True,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Look up the service in MMS and return (upstream_url, service_info).
        ``published_only=False`` also resolves an unpublished service (the
        billing worker's fetch of a response it made while published).

        Raises:
            LookupError: service not found in MMS (→ 404)
            ConnectionError: MMS unreachable (→ 503)
            ValueError: endpoint missing in MMS response (→ 503)
        """
        service_info = await _resolver.resolve_service(service_id)

        if published_only and not service_info.get("is_published", False):
            raise LookupError(
                f"Service '{service_id}' is not published and cannot be used for inference"
            )

        # base_endpoint is the endpoint as registered for every task type;
        # endpoint carries the Triton suffix for non-llm services. Identical
        # for llm services.
        base = (service_info.get("base_endpoint") or service_info.get("endpoint", "")).strip()
        if not base:
            raise ValueError(
                f"No endpoint configured in MMS for service '{service_id}'"
            )
        return _openai_upstream_url(base, path), service_info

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
        self, upstream_url: str, payload: Any, service_info: Dict[str, Any], *, method: str = "POST",
    ) -> Tuple[int, Any]:
        """
        POST ``payload`` to ``upstream_url`` and return (status_code, body).
        Body is parsed as JSON when possible, otherwise returned as
        ``{"raw": <text>}``. A ``None`` payload is a call on a stored
        response: ``method`` without a body.
        """
        timeout = httpx.Timeout(self.timeout, connect=self._connect_timeout(self.timeout))
        async with httpx.AsyncClient(timeout=timeout) as client:
            if payload is None:
                response = await client.request(method, upstream_url, headers=self._build_headers(service_info))
            else:
                response = await client.post(
                    upstream_url,
                    json=payload,
                    headers=self._build_headers(service_info, content_type=_JSON_CONTENT_TYPE),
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

    async def _prepare_request(
        self,
        path: str,
        payload: Any,
        request: Optional[Any] = None,
        *,
        task_type: str = _TASK_TYPE_LLM,
        service_id: Optional[str] = None,
        access_checks: bool = True,
    ) -> Tuple[str, str, str, Any, Dict[str, Any]]:
        """
        Shared pre-flight for both the buffered and the streaming proxy:

          1. Extract the service ID from the OpenAI `model` field
          2. Resolve endpoint + service_info from MMS (cached)
          3. Tier entitlement check — before any billing span is created
          4. Inject the real upstream model name into payload for vLLM

        ``access_checks=False`` skips the publish and Tier checks: only for
        the billing worker's fetch of a stored response (background_billing).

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
        # A call on a stored response passes the service that made it.
        if service_id is None:
            service_id = (payload.get("model", "") or "") if isinstance(payload, dict) else ""

        # Resolve service from MMS (result is TTL-cached).
        try:
            url, service_info = await self.resolve_upstream_url(
                service_id=service_id, path=path, published_only=access_checks,
            )
        except LookupError:
            logger.error("LLM service not found: %s", service_id)
            raise LLMProxyError(404, {"detail": f"Service '{service_id}' not found"}, service_id=service_id)
        except (ConnectionError, ValueError):
            logger.error("LLM proxy unavailable for service: %s", service_id)
            raise LLMProxyError(503, {"detail": "LLM service unavailable"}, service_id=service_id)

        # The real upstream model name from MMS adapter_config, replacing the
        # client's `model` value (which was the service ID) with the model
        # vLLM actually expects. Resolved here — before the tier gate, which
        # can itself raise — so a 403 rejection still carries the real model
        # name on its LLMProxyError instead of losing it to "unknown".
        model_name = (service_info.get("adapter_config") or {}).get("model_name", "") if payload is None or isinstance(payload, dict) else ""

        if task_type == _TASK_TYPE_TTS:
            self._check_speech_service(service_id, service_info, model_name)

        # Runs before creating billing spans so a 403 produces no ai-inference span.
        if access_checks:
            self._enforce_tier_gate(service_id, service_info, request, model_name=model_name)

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
        method: str = "POST",
        service_id: Optional[str] = None,
        access_checks: bool = True,
    ) -> Tuple[int, Any]:
        """
        Full LLM proxy with MMS resolution, tier gate, and OTel spans.

        A call on a stored Responses API response (GET / cancel / DELETE
        /responses/{id}) passes ``payload=None``, its ``method`` and the
        ``service_id`` that made the response: the same flow, without a body
        or fallbacks (only that server keeps the response).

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
                path=path, payload=payload, request=request, task_type=task_type, service_id=service_id,
                access_checks=access_checks,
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

        status_code, body = await self._forward_traced(
            path, url, service_id, model_name, payload, service_info, method=method,
        )
        if request is not None:
            # The model server's own status, told apart from our rejections
            # (the billing worker drops a response only on the model's 404).
            request.state.upstream_status_code = status_code
        if payload is not None:
            status_code, body = await self._run_fallback_chain_llm(
                path, payload, service_id, service_info, request, status_code, body
            )

        body, err = await self._apply_guardrail_output(guardrail_ctx, status_code, body, payload or {}, app_id)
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
        if ctx.active and payload is not None:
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
                if isinstance(body.get("output"), list):
                    # A Response object (/v1/responses): every output_text.
                    body = await asyncio.to_thread(process_responses_output, body, guardrail_ctx)
                elif choices and isinstance((choices[0].get("message") or {}).get("content"), str):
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
        if not payload and not (isinstance(body, dict) and body.get("output")):
            # A call on a stored response with nothing to audit (a poll that
            # returns it queued): no row per poll.
            return body, None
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

        A non-tts service would be billed in the wrong unit. An
        OpenAI-compatible service is registered as http://host:port or
        http://host:port/v1, like every service the OpenAI routes reach; an
        endpoint with any other path (e.g. a Triton /v2/... one) does not
        serve /v1/audio/speech, so it is rejected before any call. The
        endpoint is used rather than inferenceServerType, which defaults to
        "triton" for every service the UI registers.
        """
        reason = None
        service_task = str(service_info.get("task_type") or "").lower()
        base = service_info.get("base_endpoint") or service_info.get("endpoint") or ""
        if service_task and service_task != "tts":
            reason = f"Service '{service_id}' is not a text-to-speech service"
        elif _endpoint_path(base) not in ("", _OPENAI_API_PREFIX):
            reason = (
                f"Service '{service_id}' is not an OpenAI-compatible text-to-speech "
                "service: its endpoint must be http://host:port or http://host:port/v1. "
                "Triton TTS services are served by /tts/inference"
            )
        if reason:
            raise LLMProxyError(
                400,
                {"error": {"message": reason, "type": "invalid_request_error", "param": "model"}},
                service_id=service_id, model_name=model_name,
            )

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
        method: str = "POST",
    ) -> Tuple[int, Any]:
        """One upstream call inside its own model + ai-inference spans, so a
        fallback attempt is traced (and billed) exactly like the requested
        service. ``is_fallback`` marks both spans so the fallback attempt can
        be told apart from the originally requested one in a trace.

        With task_type TTS (/audio/speech) the audio is passed back
        untouched and billed per input character instead of from a ``usage``
        block."""
        speech = task_type == _TASK_TYPE_TTS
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
                if speech:
                    # Same span shape as the Triton TTS path.
                    infer_attrs.pop("input_type", None)
                    infer_attrs.pop("output_type", None)
                    infer_attrs["unit_type"] = "characters"

                logger.info("LLM proxy -> %s (service_id=%s)", url, service_id)
                try:
                    send = self.forward_audio if speech else self.forward
                    stored = {"method": method} if payload is None else {}
                    status_code, body = await send(url, payload, service_info, **stored)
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

                self._failure_reason = "upstream_5xx" if status_code >= 500 else None
                if status_code >= 400:
                    # Same reasoning as above: a real upstream 4xx/5xx doesn't
                    # raise, so the span must be marked failed explicitly or
                    # it silently reports success to the metering/logs pipeline.
                    infer_attrs["status"] = "failure"
                    infer_attrs["status_code"] = status_code
                    # Speech and /v1/responses keep the upstream body; the
                    # route returns it as an OpenAI error (see openai_error_body).
                    if isinstance(body, dict) and not speech and not path.startswith(RESPONSES_PATH):
                        body = {"detail": upstream_error_message(body)}

                if isinstance(body, SpeechAudio):
                    # Billed only when audio came back; the PPU consumer bills
                    # input_tokens for a tts service. Published through the
                    # same context vars as chat tokens, so the route's
                    # _bridge_llm_usage_to_request bills it unchanged.
                    characters = speech_characters(payload)
                    infer_attrs["input_tokens"] = characters
                    set_llm_usage_input_tokens(characters)
                    set_llm_usage_model_name(model_attrs["model_name"])
                elif isinstance(body, dict) and not speech and status_code < 400 and (
                    # Never an error body (a /v1/responses one is kept, usage
                    # and all). A retrieved response is billed once, when
                    # first seen finished.
                    payload is not None or await response_store.claim_billing_of(body)
                ):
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

        await _remember_response(path, status_code, payload, body, service_id)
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

        # Chat streams send usage only when asked; a Responses stream always
        # carries it in its terminal event, and stream_options.include_usage
        # is not a Responses API parameter.
        if path != RESPONSES_PATH:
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
            result, service_id, model_name, payload, guardrail_ctx, app_id, started_at, is_fallback,
            responses=path == RESPONSES_PATH,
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
        *,
        responses: bool = False,
    ) -> AsyncIterator[str]:
        """Async generator that wraps the upstream SSE stream in OTel spans.
        ``responses`` marks a /v1/responses stream, whose events the PII
        guardrail rebuilds in the Responses API's own shape."""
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

                record = responses and _stores(payload)
                if not guardrail_ctx.active:
                    async for line in result:
                        await self._record_responses_stream_usage(line, infer_attrs, stored=record)
                        if record:
                            await self._remember_stream_response(line, service_id)
                        yield line
                else:
                    # Guardrail active — buffer full content, process, re-emit.
                    # PII masking requires the complete text; streaming is
                    # sacrificed for correctness when a policy is applied.
                    if responses:
                        buffered = self._buffered_responses_guardrail_gen(
                            result, infer_attrs, guardrail_ctx, payload, app_id, service_id=service_id,
                        )
                    else:
                        buffered = self._buffered_guardrail_gen(result, infer_attrs, guardrail_ctx, payload, app_id)
                    async for line in buffered:
                        yield line

    @staticmethod
    async def _remember_stream_response(line: str, service_id: str) -> None:
        """Record the Response of a /v1/responses stream event: at
        response.created, so a background stream the client leaves is still
        retrievable, and again at the terminal event, marking it billed."""
        if not any(f'"{kind}"' in line for kind in _RESPONSES_RECORDED_EVENTS):
            return
        event = _sse_json(line)
        if isinstance(event, dict) and event.get("type") in _RESPONSES_RECORDED_EVENTS:
            await response_store.remember(event.get("response"), service_id)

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

    async def _buffered_responses_guardrail_gen(
        self,
        result: Any,
        infer_attrs: Dict[str, Any],
        guardrail_ctx: "GuardrailContext",
        payload: Any,
        app_id: str,
        *,
        service_id: str = "",
    ) -> AsyncIterator[str]:
        """_buffered_guardrail_gen for a /v1/responses stream: buffer every
        event, apply PII processing to the final Response object's
        output_text, then send the stream rebuilt from it. A stream that ends
        without a terminal event sends only its `error` events, as the text
        of its deltas has not been through the guardrail."""
        created: Optional[Dict[str, Any]] = None
        final: Optional[Dict[str, Any]] = None
        errors: List[Dict[str, Any]] = []
        stored = _stores(payload)
        async for line in result:
            await self._record_responses_stream_usage(line, infer_attrs, stored=stored)
            event = _sse_json(line)
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "response.created":
                created = event
                # Recorded now, as unbuffered: a background stream the client
                # leaves is still retrievable (and billed by its GET).
                await _remember_response(RESPONSES_PATH, 200, payload, event.get("response"), service_id)
            elif kind in _RESPONSES_TERMINAL_EVENTS and isinstance(event.get("response"), dict):
                final = event
            elif kind == "error":
                errors.append(event)

        await _remember_response(RESPONSES_PATH, 200, payload, (final or created or {}).get("response"), service_id)

        if final is None:
            for event in errors:
                yield _sse_event(event)
            schedule_audit_log(
                ctx=guardrail_ctx, trace_id=get_trace_id(),
                model_request=payload, response={}, app_id=app_id, status_code=200,
            )
            return

        response = await asyncio.to_thread(process_responses_output, final["response"], guardrail_ctx)
        for event in _replayed_response_events(created, {**final, "response": response}):
            yield _sse_event(event)
        schedule_audit_log(
            ctx=guardrail_ctx, trace_id=get_trace_id(),
            model_request=payload, response=response, app_id=app_id, status_code=200,
        )

    async def _record_responses_stream_usage(self, line: str, infer_attrs: Dict[str, Any], *, stored: bool) -> None:
        """_record_stream_usage for a /v1/responses stream. A stored response
        is retrievable from response.created on, so a GET polling it may bill
        it first: its terminal event is not billed when that one did. When
        Redis is down it is billed: no GET can bill it then (lookup is a 503)."""
        if stored and '"usage"' in line:
            event = _sse_json(line)
            response = event.get("response") if isinstance(event, dict) else None
            if isinstance(response, dict) and isinstance(response.get("usage"), dict):
                if await response_store.claim_billing_of(response) is False:
                    return
        self._record_stream_usage(line, infer_attrs)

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

        On a /v1/responses stream the block is in the Response object of the
        terminal event (response.completed / incomplete / failed).
        """
        chunk = _usage_carrier(_sse_json(line))
        if chunk is None:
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
