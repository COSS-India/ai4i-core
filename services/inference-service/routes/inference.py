"""
Main inference router with unified /inference endpoint.
Handles all inference requests regardless of task type.
Integrates orchestration, factory, and telemetry.
"""
import logging
import os
from urllib.parse import quote, urlencode
from typing import Any, Dict, List, Optional, Tuple

from ai4i_core.context import (
    get_llm_usage_cached_input_tokens,
    get_llm_usage_input_tokens,
    get_llm_usage_model_id,
    get_llm_usage_model_name,
    get_llm_usage_output_tokens,
    set_request_tags,
)
from fastapi import (
    APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile,
)
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from ai4i_core.observability import set_billed_state, set_metric_labels

from config import settings
from models.common import ChatCompletionResponse, GenericInferenceResponse
from orchestrator import Orchestrator
from services.llm_service import RESPONSES_PATH, OpenAIProxyService, SpeechAudio, openai_error_body
from services import background_billing, response_store
from services.service_fallback import fallback_span_attrs
from trace.request_span import traced_span, get_context_attributes
from utils.failover import AllServicesUnavailableError
from utils.http_status import http_status_for
from trace.request_tags import strip_caller_tags, validate_request_tags

logger = logging.getLogger(__name__)
router = APIRouter(tags=["inference"])

# Module-level singleton: a fresh Orchestrator per request would rebuild the
# InferenceServerResolver each time, so its in-memory service cache never got
# a hit and every request blocked on a live MMS lookup.
_orchestrator = Orchestrator()


def get_orchestrator() -> Orchestrator:
    """
    Dependency for Orchestrator instance.
    Can be overridden in tests.
    """
    return _orchestrator


def _http_error_for(exc: Exception, task_type: str) -> HTTPException:
    """
    Map an orchestration failure to a client-safe HTTPException.

    Walks the exception __cause__ chain (raised with `from exc` throughout)
    so the original error classifies the response. Builtin exceptions only:
      ValueError          → 400 (validation messages are user-facing by design)
      NotImplementedError → 501 (unimplemented task, e.g. PII)
      LookupError         → 404 (unknown serviceId)
      ConnectionError     → 502 (MMS / Triton unreachable)
      RuntimeError        → 502 (server-side config / backend mismatch)
      anything else       → 500

    Only validation messages are echoed to the client. Resolver and backend
    errors previously leaked internal endpoints via str(exc) — those now get
    a generic detail; the full chain is logged server-side by the caller.

    The status comes from utils.http_status.http_status_for, which the
    Triton "request" span uses too, so the span records what the client got.
    """
    status_code = http_status_for(exc)
    if status_code in (400, 403, 404, 501):
        # The message of the exception that decided the status.
        decisive = {400: ValueError, 403: PermissionError, 501: NotImplementedError}
        cause: Optional[BaseException] = exc
        while cause is not None:
            if (type(cause) is LookupError) if status_code == 404 else isinstance(cause, decisive[status_code]):
                return HTTPException(status_code=status_code, detail=str(cause))
            cause = cause.__cause__
    if status_code == 503:
        # The requested service and every configured fallback failed; the
        # message names only service ids, never upstream endpoints.
        cause = exc
        while cause is not None and not isinstance(cause, AllServicesUnavailableError):
            cause = cause.__cause__
        return HTTPException(status_code=503, detail=str(cause))
    if status_code == 502:
        return HTTPException(status_code=502, detail=f"{task_type}: upstream inference dependency failed")
    return HTTPException(status_code=500, detail=f"{task_type}: internal error")


async def _run_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator,
    default_task_type: Optional[str] = None,
    strip: Tuple[str, ...] = (),
) -> Dict[str, Any]:
    """
    Shared handler body for every inference route:
    default the task_type, route via the Orchestrator, strip response keys
    the endpoint contract excludes, and map failures to client-safe HTTP
    errors (full details logged server-side only).
    """
    # Unwrap TryItRequest envelope ({ service_name, serviceId?, payload: <inner> })
    # when present. Normal inference payloads carry input/audio/image at the top
    # level and never have a nested 'payload' wrapper, so this detection is safe.
    # Handles the case where APISIX rewrites /nmt/try-it → /nmt/inference while
    # passing the original client body through unchanged.
    inner = payload.get("payload")
    if isinstance(inner, dict) and "service_name" in payload:
        top_service_id = payload.get("serviceId")
        payload = inner
        if top_service_id and not (payload.get("config") or {}).get("serviceId"):
            payload = {**payload, "config": {**(payload.get("config") or {}), "serviceId": top_service_id}}

    # No manual timing here: the logging middleware records duration_ms for
    # every request, and the request span carries total_time_ms.
    if default_task_type and not payload.get("task_type"):
        payload = {**payload, "task_type": default_task_type}
    task_type = str(payload.get("task_type", "")).upper()
    logger.info(f"Inference request: task_type={task_type}")

    try:
        result = await orchestrator.route_inference(payload=payload, request=request)
    except Exception as exc:
        # No exc_info=True — the formatted traceback embeds chained
        # exception messages, which (for httpx-class errors below the
        # orchestrator) contain the resolved Triton URL. That traceback
        # then ships to OpenSearch via fluent-bit and ends up in the
        # Logs Dashboard. The `from exc` on the raise below preserves
        # the full chain for in-process / debug-shell inspection.
        # Log the chain's TYPE names so a developer triaging a 502 can
        # see "RuntimeError → ConnectionError → OSError" without exposing
        # any underlying str(e) (which is the URL-leak vector).
        chain_types: list[str] = []
        c: Optional[BaseException] = exc
        while c is not None and len(chain_types) < 16:
            chain_types.append(type(c).__name__)
            c = c.__cause__
        logger.error(
            "Inference failed: task_type=%s exc_chain=%s",
            task_type, "→".join(chain_types),
        )
        raise _http_error_for(exc, task_type) from exc

    for key in strip:
        result.pop(key, None)
    return result


@router.post(
    "/inference",
    response_model=GenericInferenceResponse,
    summary="Unified Inference Endpoint",
    description="Route inference requests to appropriate TaskService based on task_type",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "task_type": "NMT",
        "input": [{"source": "hello world"}],
        "config": {"language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
    }}}}},
)
async def run_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """
    Unified inference endpoint accepting requests for all task types.
    Routes to appropriate TaskService via Orchestrator.

    Request payload structure:
    {
        "task_type": "NMT|ASR|OCR|NER|...",
        "input"|"audio"|"image": [...],  # Polymorphic input array
        "config": {...},                  # Task-specific config
        "control_config": {...}          # Optional control parameters
    }
    """
    return await _run_inference(request, payload, orchestrator)


@router.post(
    "/nmt/inference",
    response_model=GenericInferenceResponse,
    response_model_exclude={"config"},
    summary="NMT Inference Endpoint",
    description="Route inference requests to NMT TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "hello world"}],
        "config": {"language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
    }}}}},
)
async def run_nmt_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for NMT inference requests."""
    return await _run_inference(request, payload, orchestrator, default_task_type="NMT")


@router.post(
    "/nmt/try-it",
    response_model=GenericInferenceResponse,
    response_model_exclude={"config"},
    summary="NMT Try-It Endpoint (anonymous)",
    description="Anonymous try-it endpoint. Accepts either a TryItRequest envelope "
                "({ service_name, serviceId?, payload: NMTPayload }) or a plain NMT "
                "payload directly (for when APISIX has already unwrapped the envelope).",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "hello world"}],
        "config": {"language": {"sourceLanguage": "en", "targetLanguage": "hi"}},
    }}}}},
)
async def run_nmt_try_it(
    request: Request,
    body: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    # Unwrap TryItRequest envelope if present; fall back to body as-is when
    # APISIX has already extracted the inner payload before forwarding here.
    inner: Dict[str, Any] = body.get("payload") or body
    # Hoist top-level serviceId into config so the orchestrator finds it
    # regardless of which level the client placed it.
    top_service_id = body.get("serviceId")
    if top_service_id and not (inner.get("config") or {}).get("serviceId"):
        inner = {**inner, "config": {**(inner.get("config") or {}), "serviceId": top_service_id}}
    return await _run_inference(request, inner, orchestrator, default_task_type="NMT")


_CHAT_EXAMPLE: Dict[str, Any] = {
    "model": "llm-service-1",
    "messages": [{"role": "user", "content": "Hello, how are you?"}],
    "stream": False,
}


@router.post(
    "/llm/try-it",
    summary="LLM Try-It Endpoint (anonymous)",
    description=(
        "Anonymous try-it endpoint. Accepts an OpenAI-compatible chat completions "
        "payload (same shape as /api/v1/chat). Also accepts a TryItRequest envelope "
        "({ service_name, serviceId?, payload: ... }) when APISIX forwards the "
        "wrapped body."
    ),
    responses={200: {"model": ChatCompletionResponse, "description": "Successful Response"}},
)
async def run_llm_try_it(
    request: Request,
    body: Dict[str, Any] = Body(..., examples=[_CHAT_EXAMPLE]),
) -> Response:
    """Anonymous LLM try-it endpoint; unwraps the TryItRequest envelope when present."""
    # Unwrap TryItRequest envelope if present; otherwise treat body as the
    # OpenAI-compatible chat payload (what the portal try-it UI sends).
    inner = body.get("payload")
    if isinstance(inner, dict) and "service_name" in body:
        payload = dict(inner)
    else:
        payload = body
    # OpenAIProxyService resolves MMS via `model`; accept top-level serviceId too.
    service_id = payload.get("model") or body.get("serviceId")
    if service_id and not payload.get("model"):
        payload = {**payload, "model": service_id}
    return await _run_llm_chat(request, payload, path="/v1/chat/completions")


@router.post(
    "/ner/inference",
    # response_model deliberately None: NER's response carries a top-level
    # "taskType" (see config_mapper.build_response_envelope) that
    # GenericInferenceResponse doesn't declare — enforcing it as
    # response_model would silently strip that field (commit b883a4b6).
    # responses= documents the shape for Swagger without filtering it.
    response_model=None,
    responses={200: {"model": GenericInferenceResponse, "description": "Successful Response"}},
    summary="NER Inference Endpoint",
    description="Route inference requests to NER TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "John lives in New York"}],
        "config": {"language": {"sourceLanguage": "en"}},
    }}}}},
)
async def run_ner_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for NER inference requests."""
    return await _run_inference(
        request, payload, orchestrator,
        default_task_type="NER", strip=("smr_response", "elapsed_time_ms"),
    )


@router.post(
    "/transliteration/inference",
    response_model=GenericInferenceResponse,
    response_model_exclude={"config", "smr_response"},
    summary="TRANSLITERATION Inference Endpoint",
    description="Route inference requests to TRANSLITERATION TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "namaste"}],
        "config": {"language": {"sourceLanguage": "hi", "targetLanguage": "en"}},
    }}}}},
)
async def run_transliteration_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for Transliteration inference requests."""
    return await _run_inference(
        request, payload, orchestrator, default_task_type="TRANSLITERATION"
    )


@router.post(
    "/language-detection/inference",
    response_model=GenericInferenceResponse,
    response_model_exclude={"smr_response"},
    summary="LANGUAGE_DETECTION Inference Endpoint",
    description="Route inference requests to LANGUAGE_DETECTION TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "hello world"}],
        "config": {"language": {"sourceLanguage": "hi"}},
    }}}}},
)
async def run_language_detection_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for Language Detection inference requests."""
    return await _run_inference(
        request, payload, orchestrator, default_task_type="LANGUAGE_DETECTION"
    )


@router.post(
    "/asr/inference",
    response_model=GenericInferenceResponse,
    summary="ASR Inference Endpoint",
    description="Route inference requests to ASR TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "audio": [{"audioContent": "<base64-encoded-audio>", "audioFormat": "wav"}],
        "config": {"language": {"sourceLanguage": "en"}},
    }}}}},
)
async def run_asr_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for ASR inference requests."""
    return await _run_inference(request, payload, orchestrator, default_task_type="ASR")


@router.post(
    "/tts/inference",
    # response_model must stay None: TTSTaskService.postprocess_output returns
    # {"audio", "config", "smr_response"} with no "output" key, which is
    # required on GenericInferenceResponse — using it here would make every
    # successful call fail FastAPI's response validation with a 500.
    response_model=None,
    summary="TTS Inference Endpoint",
    description="Route inference requests to TTS TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "input": [{"source": "यह एक परीक्षण है"}],
        "config": {
            "language": {"sourceLanguage": "hi"},
            "gender": "female",
            "samplingRate": 22050,
            "audioFormat": "mp3",
        },
    }}}}},
)
async def run_tts_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for TTS inference requests."""
    return await _run_inference(request, payload, orchestrator, default_task_type="TTS")


@router.post(
    "/audio-lang-detection/inference",
    # response_model deliberately None: the adapter-driven envelope includes
    # a top-level "taskType" GenericInferenceResponse doesn't declare, which
    # response_model would otherwise silently strip (commit 20dbead1).
    response_model=None,
    responses={200: {"model": GenericInferenceResponse, "description": "Successful Response"}},
    summary="Audio Language Detection Inference Endpoint",
    description="Route inference requests to Audio Language Detection TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "audio": [{"audioContent": "<base64-encoded-audio>", "audioFormat": "wav"}],
        "config": {},
    }}}}},
)
async def run_audio_lang_detection_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for Audio Language Detection inference requests."""
    return await _run_inference(
        request, payload, orchestrator,
        default_task_type="AUDIO_LANGUAGE_DETECTION",
        strip=("smr_response", "elapsed_time_ms"),
    )


@router.post(
    "/speaker-diarization/inference",
    # response_model deliberately None: postprocess_output returns a
    # top-level "taskType" GenericInferenceResponse doesn't declare, which
    # response_model would otherwise silently strip (commit ec33418a).
    response_model=None,
    responses={200: {"model": GenericInferenceResponse, "description": "Successful Response"}},
    summary="Speaker Diarization Inference Endpoint",
    description="Route inference requests to Speaker Diarization TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "audio": [{"audioContent": "<base64-encoded-audio>", "audioFormat": "wav"}],
        "config": {"numSpeakers": "2"},
    }}}}},
)
async def run_speaker_diarization_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for Speaker Diarization inference requests."""
    return await _run_inference(
        request, payload, orchestrator,
        default_task_type="SPEAKER_DIARIZATION",
        strip=("smr_response", "elapsed_time_ms"),
    )


@router.post(
    "/language-diarization/inference",
    # response_model deliberately None: the adapter-driven envelope includes
    # a top-level "taskType" GenericInferenceResponse doesn't declare, which
    # response_model would otherwise silently strip (commit d07f5672).
    response_model=None,
    responses={200: {"model": GenericInferenceResponse, "description": "Successful Response"}},
    summary="Language Diarization Inference Endpoint",
    description="Route inference requests to Language Diarization TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "audio": [{"audioContent": "<base64-encoded-audio>", "audioFormat": "wav"}],
        "config": {},
    }}}}},
)
async def run_language_diarization_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for Language Diarization inference requests."""
    return await _run_inference(
        request, payload, orchestrator,
        default_task_type="LANGUAGE_DIARIZATION",
        strip=("smr_response", "elapsed_time_ms"),
    )


@router.post(
    "/ocr/inference",
    response_model=GenericInferenceResponse,
    summary="OCR Inference Endpoint",
    description="Route inference requests to OCR TaskService",
    openapi_extra={"requestBody": {"content": {"application/json": {"example": {
        "serviceId": "your-service-id",
        "image": [{"imageContent": "<base64-encoded-image>", "imageFormat": "png"}],
        "config": {"language": {"sourceLanguage": "en"}},
    }}}}},
)
async def run_ocr_inference(
    request: Request,
    payload: Dict[str, Any],
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """Dedicated endpoint for OCR inference requests."""
    return await _run_inference(request, payload, orchestrator, default_task_type="OCR")


def _bridge_llm_usage_to_request(request: Request) -> None:
    """
    Copy the LLM token counts and model name from the ai4i_core context vars
    onto ``request.state`` via the set_billed_state/set_metric_labels contract
    ObservabilityMiddleware reads.

    ContextVars set inside the app task are not visible in the
    BaseHTTPMiddleware task where ObservabilityMiddleware drains the response
    body, but ``request.state`` is backed by the shared ASGI scope, which does
    cross that boundary. This is the handoff that lets the middleware emit
    token metrics without buffering (and re-parsing) the response — essential
    for the SSE stream, where usage only exists after the final chunk.
    """
    set_billed_state(
        request,
        billed_input=get_llm_usage_input_tokens() or 0,
        billed_output=get_llm_usage_output_tokens() or 0,
        billed_cached_input=get_llm_usage_cached_input_tokens() or 0,
    )
    set_metric_labels(
        request,
        model=get_llm_usage_model_name() or "",
        model_id=get_llm_usage_model_id() or "",
    )


def _seed_llm_request_attrs(req_attrs: dict, request: Request, task_type: str = "llm") -> None:
    """The LLM "request" span's own attributes: url, method, the request
    context, and the service and task it was for — set on every path
    (success, upstream error, tag rejection) so a failed request still
    carries them. The billing consumer writes the request's usage_events row
    from this span; service_id is the client's `model`, as _run_llm_chat
    puts it on request.state before anything can fail."""
    req_attrs["url"] = request.url.path
    req_attrs["method"] = request.method
    req_attrs.update(get_context_attributes())
    req_attrs["service_id"] = getattr(request.state, "service_id", "") or ""
    req_attrs["task_type"] = task_type
    _apply_llm_fallback_attrs(req_attrs, request)


def _apply_llm_fallback_attrs(req_attrs: dict, request: Request) -> None:
    """Mark the request span when the request was sent to a configured
    fallback, answered or not: the fallback chain (llm_service
    mark_sent_to_fallback / mark_served_by_fallback) keeps the service the
    client asked for on request.state."""
    requested = getattr(request.state, "requested_service_id", None)
    if requested:
        req_attrs.update(fallback_span_attrs(requested))


def _llm_error_description(status_code: int, body: Any) -> str:
    """Extract a safe error description for the OTel span status from an upstream error response."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        detail = body.get("detail")
        if detail:
            if isinstance(detail, dict) and detail.get("message"):
                return str(detail["message"])
            return str(detail)
    return f"LLM upstream error {status_code}"


async def _run_llm_chat_consolidated(
    request: Request, payload: Optional[Dict[str, Any]], path: str, task_type: str = "LLM",
    *, method: str = "POST", service_id: Optional[str] = None, access_checks: bool = True,
) -> Response:
    """``task_type`` classifies the spans and billing (default "LLM",
    unchanged for the chat routes); /audio/speech passes "TTS" and gets the
    audio back as is."""
    with traced_span("request", root=True, classify_status=True) as req_attrs:
        _seed_llm_request_attrs(req_attrs, request, task_type=task_type.lower())

        status_code, body = await OpenAIProxyService().proxy_traced(
            path=path, payload=payload, request=request, task_type=task_type,
            method=method, service_id=service_id, access_checks=access_checks,
        )
        # A configured fallback may have answered (request.state.service_id
        # is updated by proxy_traced): the request span names the service
        # that actually served it, like the Triton path.
        req_attrs["service_id"] = getattr(request.state, "service_id", "") or req_attrs["service_id"]
        _apply_llm_fallback_attrs(req_attrs, request)
        # Same values llm_service.py already read from the vLLM `usage` block
        # onto the ai-inference span (via ai4i_core.context) — bridged here so
        # ObservabilityMiddleware reads one shared count instead of re-parsing
        # this response body itself.
        _bridge_llm_usage_to_request(request)

        if status_code >= 400:
            req_attrs["status"] = "failure"
            req_attrs["status_code"] = status_code
            req_attrs["_error_description"] = _llm_error_description(status_code, body)

    if isinstance(body, SpeechAudio):
        return Response(content=body.content, status_code=status_code, headers=body.headers)
    if (task_type == "TTS" or path.startswith(RESPONSES_PATH)) and status_code >= 400:
        # /audio/speech and /responses follow OpenAI: errors are {"error": {...}}.
        body = openai_error_body(status_code, body)
    return JSONResponse(status_code=status_code, content=body)


async def _run_llm_chat_stream(
    request: Request,
    payload: Dict[str, Any],
    path: str) -> StreamingResponse | JSONResponse:
    """
    Streaming counterpart to _run_llm_chat. The upstream connection (and its
    status code) is resolved eagerly so a misconfiguration, entitlement
    rejection or upstream failure can still return a normal JSON error — only
    a genuine 200 SSE stream turns into a StreamingResponse.

    The "request" span can't be closed when this function returns (the client
    is still reading the body at that point), so on the success path it's
    opened inside the generator and kept alive until the stream ends, the same
    trick proxy_traced_stream() uses for the model/ai-inference spans.
    """
    kind, status_code, result, model_ctx = await OpenAIProxyService().proxy_traced_stream(
        path=path, payload=payload, request=request,
    )

    if kind == "error":
        with traced_span("request", root=True, classify_status=True) as req_attrs:
            _seed_llm_request_attrs(req_attrs, request)
            req_attrs["status"] = "failure"
            req_attrs["status_code"] = status_code
            req_attrs["_error_description"] = _llm_error_description(status_code, result)
            # Built here, inside "request" (now the active OTel context),
            # instead of inside proxy_traced_stream() — which returns before
            # this span exists, so a "model" span opened there would have no
            # parent and export as its own disconnected root. See
            # proxy_traced_stream()'s docstring for the full reasoning.
            with traced_span("model") as model_attrs:
                OpenAIProxyService._seed_model_attrs(
                    model_attrs,
                    model_ctx.get("service_id", ""),
                    model_ctx.get("model_name"),
                    failure_status_code=status_code,
                )
        # Unlike the success path below, this branch never reaches the
        # generator's post-stream bridge call — without this, a failed
        # streaming request carries no model_id (model_breakdown drops the
        # empty-model_id bucket entirely, so the failure silently vanishes
        # from the model's totals instead of counting against its
        # success_pct). model_id may itself be "" here too (e.g. resolution
        # failed before MMS ever returned one) — the bridge handles that via
        # its own `or ""` fallback, same as the success path.
        _bridge_llm_usage_to_request(request)
        if path == RESPONSES_PATH:
            # /responses follows OpenAI: errors are {"error": {...}}.
            result = openai_error_body(status_code, result)
        return JSONResponse(status_code=status_code, content=result)

    async def gen():
        with traced_span(
            "request", root=True, classify_status=True, start_time=(model_ctx or {}).get("started_at"),
        ) as req_attrs:
            _seed_llm_request_attrs(req_attrs, request)
            async for chunk in result:
                yield chunk
        # Token usage only arrives in the final SSE chunk, so this must run
        # after the stream is fully drained. The bridge writes the billed
        # counts + model label via set_billed_state/set_metric_labels — the
        # contract ObservabilityMiddleware._wrap_llm_response reads after
        # this generator completes.
        _bridge_llm_usage_to_request(request)

    return StreamingResponse(
        gen(),
        status_code=status_code,
        media_type="text/event-stream",
        # Anti-buffering headers: without these an intermediate proxy can
        # accumulate the whole SSE body and defeat live streaming.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _trace_llm_rejection(request: Request, status_code: int, message: str) -> None:
    """The request + model spans of an LLM request rejected before it is
    proxied (never an ai-inference span, so never billed), so the failure
    shows up in traces and the Usage Dashboard's failure count."""
    service_id = getattr(request.state, "service_id", "") or ""
    with traced_span("request", root=True, classify_status=True) as req_attrs:
        _seed_llm_request_attrs(req_attrs, request)
        req_attrs["status"] = "failure"
        req_attrs["status_code"] = status_code
        req_attrs["_error_description"] = message
        with traced_span("model") as model_attrs:
            OpenAIProxyService._seed_model_attrs(
                model_attrs, service_id, failure_status_code=status_code,
            )
    _bridge_llm_usage_to_request(request)


async def _run_llm_chat(request: Request, payload: Dict[str, Any], path: str) -> JSONResponse | StreamingResponse:
    """
    Shared handler for LLM chat routes. Owns only the request span — MMS
    resolution, tier gate, model + ai_inference spans are managed inside
    OpenAIProxyService.proxy_traced(), mirroring the Orchestrator +
    BaseTaskService pattern for Triton services.

    Requests with a truthy "stream" field are delegated to
    _run_llm_chat_stream, which returns a real text/event-stream response
    instead of buffering the upstream SSE body into a JSON payload.
    """
    # Set service_id on request state so the observability middleware picks it
    # up for Prometheus metrics without reading the body a second time.
    # LLM follows the OpenAI spec: the client sends the model name in `model`,
    # and we treat that as the service ID (used for MMS resolution and PPU
    # billing). Reading the same field proxy_traced resolves/bills on keeps
    # metrics tagging from ever diverging from what's billed downstream.

    is_stream_enabled = True if (isinstance(payload, dict) and payload.get("stream")) else False
    service_id = payload.get("model", "")
    request.state.service_id = service_id

    # Caller tags (OpenAI `user` / `metadata`) are checked before anything is
    # proxied: a rejection here never opens an ai-inference span, so it is
    # never billed. Like the tier-gate/404 rejections in proxy_traced(), it
    # still emits request + model spans so the failure shows up in traces.
    tag_error = validate_request_tags(payload)
    if tag_error:
        param, message = tag_error
        _trace_llm_rejection(request, 400, message)
        return _openai_error(400, message=message, param=param)

    # Every span of this request picks the tags up via get_context_attributes().
    # Set unconditionally (even when empty) so nothing from an earlier set in
    # the same context can carry over.
    set_request_tags(user=payload.get("user"), metadata=payload.get("metadata"))
    payload = strip_caller_tags(payload)

    if is_stream_enabled:
        return await _run_llm_chat_stream(request, payload, path)
    return await _run_llm_chat_consolidated(request, payload, path)


@router.post(
    "/chat/completions",
    summary="OpenAI-compatible Chat Completions",
    description="Forwards the request to the upstream LLM at /v1/chat/completions",
    responses={200: {"model": ChatCompletionResponse, "description": "Successful Response"}},
)
async def chat_completions(
    request: Request,
    payload: Dict[str, Any] = Body(..., examples=[_CHAT_EXAMPLE]),
) -> Response:
    """OpenAI-compatible chat completions, proxied to the upstream LLM (minus `user`/`metadata`)."""
    return await _run_llm_chat(request, payload, path="/v1/chat/completions")


@router.post(
    "/chat",
    summary="LLM Chat",
    description="Forwards the request to the upstream LLM at /v1/chat/completions",
    responses={200: {"model": ChatCompletionResponse, "description": "Successful Response"}},
)
async def chat(
    request: Request,
    payload: Dict[str, Any] = Body(..., examples=[_CHAT_EXAMPLE]),
) -> Response:
    """Alias of /chat/completions; proxied to the upstream LLM (minus `user`/`metadata`)."""
    return await _run_llm_chat(request, payload, path="/v1/chat/completions")


# ─────────────────────────────────────────────────────────────────────────────
# OpenAI Responses API (/v1/responses) for llm services — JSON in, JSON or SSE
# out.
#
# Runs the chat flow above unchanged (caller tags, request preparation, Tier
# gate, fallbacks, PII guardrail, spans, token billing, streaming); only the
# upstream path differs. The model implements the Responses API, so every
# parameter (tools, text.format, reasoning, previous_response_id, store,
# background, image and file input, ...) reaches it as sent, and its Response
# object or stream events come back unchanged. Billed from the reply's
# `usage` (input_tokens / output_tokens), or from the terminal stream event.
# Errors follow OpenAI: {"error": {...}}, an upstream one returned unchanged.
# ─────────────────────────────────────────────────────────────────────────────

_RESPONSES_EXAMPLE: Dict[str, Any] = {
    "model": "your-llm-service-id",
    "instructions": "You are a helpful assistant.",
    "input": "Translate 'Good morning' into Hindi.",
}


@router.post(
    "/responses",
    summary="OpenAI-compatible Responses API",
    description=(
        "Forwards the request to the upstream LLM at /v1/responses. Request, "
        "response and stream events follow OpenAI's Responses API; set "
        "`stream: true` for server-sent events."
    ),
)
async def responses(
    request: Request,
    payload: Dict[str, Any] = Body(..., examples=[_RESPONSES_EXAMPLE]),
) -> Response:
    """OpenAI Responses API, proxied to the upstream LLM (minus `user`/`metadata`)."""
    response_store.set_caller(request)
    # vLLM takes a body `request_id` as the response id: a caller must not
    # choose it (someone else's record or billed marker).
    payload.pop("request_id", None)
    # The model loads a previous response by id alone: only its owner may
    # continue it, with the same 404 as GET /responses/{id}.
    previous_id = payload.get("previous_response_id")
    if previous_id:
        request.state.service_id = payload.get("model", "")
        try:
            stored = await response_store.lookup(str(previous_id))
        except response_store.ResponseStoreError:
            body = openai_error_body(503, {"detail": "Response store unavailable"})
            _trace_llm_rejection(request, 503, body["error"]["message"])
            return JSONResponse(status_code=503, content=body)
        if stored is None:
            body = response_store.not_found_body(str(previous_id))
            _trace_llm_rejection(request, 404, body["error"]["message"])
            return JSONResponse(status_code=404, content=body)
    return await _run_llm_chat(request, payload, path=RESPONSES_PATH)


# Calls on a stored response: proxy_traced, as POST /responses, sent to the
# service recorded for the response (response_store), for the caller who made
# it. The query string is passed to the model as sent (bar `stream`: replies
# are JSON); the declared parameters only document it. A finished background
# response is billed by the first GET or cancel that returns it.

async def _run_stored_response(
    request: Request, response_id: str, *, method: str, suffix: str = "",
) -> Response:
    request.state.service_id = ""
    # Metric labels: the middleware names the id segment (one series per id
    # otherwise); the tokens of a background response count under the POST
    # that made it.
    request.state.billed_endpoint = request.url.path.split(f"/{response_id}")[0]
    response_store.set_caller(request)
    try:
        stored = await response_store.lookup(response_id)
    except response_store.ResponseStoreError:
        return JSONResponse(status_code=503, content=openai_error_body(503, {"detail": "Response store unavailable"}))
    if stored is None:
        return JSONResponse(status_code=404, content=response_store.not_found_body(response_id))
    request.state.service_id = stored.service_id
    if method == "DELETE" and await response_store.is_pending(response_id):
        # A background response nobody fetched finished: fetched once first,
        # so it is billed (by claim_billing_of) before it is gone.
        await OpenAIProxyService().proxy_traced(
            path=f"{RESPONSES_PATH}/{quote(response_id, safe='')}", payload=None, request=request,
            method="GET", service_id=stored.service_id,
        )
    query = urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "stream"])
    path = f"{RESPONSES_PATH}/{quote(response_id, safe='')}{suffix}" + (f"?{query}" if query else "")
    # The billing worker's fetch: a response made while its service was
    # published and in the caller's Tier is billed even if either changed.
    poll = background_billing.is_poll(request)
    response = await _run_llm_chat_consolidated(
        request, None, path, method=method, service_id=stored.service_id, access_checks=not poll,
    )
    if poll:
        response.headers[background_billing.UPSTREAM_STATUS_HEADER] = str(
            getattr(request.state, "upstream_status_code", "")
        )
    if method == "DELETE" and response.status_code < 400:
        await response_store.forget(response_id)
    return response


@router.get(
    "/responses/{response_id}",
    summary="Retrieve a response",
    description=(
        "Returns a response made through POST /responses, from the model server that made it. "
        "Poll a background response until its status is final."
    ),
)
async def retrieve_response(
    request: Request,
    response_id: str,
    include: Optional[List[str]] = Query(None, description="Additional output data to include"),
) -> Response:
    """OpenAI retrieve response, proxied to the service that made it."""
    return await _run_stored_response(request, response_id, method="GET")


@router.post(
    "/responses/{response_id}/cancel",
    summary="Cancel a response",
    description="Cancels a background response that is still queued or in progress.",
)
async def cancel_response(request: Request, response_id: str) -> Response:
    """OpenAI cancel response, proxied to the service that made it."""
    return await _run_stored_response(request, response_id, method="POST", suffix="/cancel")


@router.delete(
    "/responses/{response_id}",
    summary="Delete a response",
    description="Deletes a response from the model server that made it.",
)
async def delete_response(request: Request, response_id: str) -> Response:
    """OpenAI delete response, proxied to the service that made it."""
    return await _run_stored_response(request, response_id, method="DELETE")


@router.get(
    "/responses/{response_id}/input_items",
    summary="List a response's input items",
    description="Returns the input items of a response, from the model server that made it.",
)
async def list_response_input_items(
    request: Request,
    response_id: str,
    after: Optional[str] = Query(None, description="List items after this item id"),
    limit: Optional[int] = Query(None, description="Number of items to return (1-100)"),
    order: Optional[str] = Query(None, description="asc or desc"),
    include: Optional[List[str]] = Query(None, description="Additional fields to include"),
) -> Response:
    """OpenAI list input items, proxied to the service that made the response."""
    return await _run_stored_response(request, response_id, method="GET", suffix="/input_items")


# ─────────────────────────────────────────────────────────────────────────────
# OpenAI-compatible audio endpoints — pure multipart passthrough.
#
# Upstream (vLLM/gemma server) is expected to implement /v1/audio/transcriptions
# and /v1/audio/translations conforming to OpenAI's OpenAPI spec. See
# DESIGN_audio_llm_endpoints.md §2 for the upstream contract this passthrough
# assumes.
# ─────────────────────────────────────────────────────────────────────────────

_TRANSCRIPTIONS_PATH = "/audio/transcriptions"
_TRANSLATIONS_PATH = "/audio/translations"

# Upload cap setting of each audio upload endpoint.
_AUDIO_MAX_UPLOAD_SETTINGS = {
    _TRANSCRIPTIONS_PATH: "MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API",
    _TRANSLATIONS_PATH: "MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API",
}


def _max_upload_mb(path: str) -> int:
    return getattr(settings, _AUDIO_MAX_UPLOAD_SETTINGS[path])


def _audio_file_description(path: str) -> str:
    return (
        "Audio file (flac/mp3/mp4/mpeg/mpga/m4a/ogg/wav/webm). "
        f"Capped at {_max_upload_mb(path)} MB."
    )


def _upload_size(file: UploadFile) -> int:
    """Size of the upload in bytes, leaving the file at its start."""
    file.file.seek(0, os.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)
    return size


def _openai_error(
    status: int,
    *,
    message: str,
    type_: str = "invalid_request_error",
    param: Optional[str] = None,
    code: Optional[str] = None,
) -> JSONResponse:
    """OpenAI-shape error envelope: {"error": {message, type, param?, code?}}."""
    payload: Dict[str, Any] = {"message": message, "type": type_}
    if param is not None:
        payload["param"] = param
    if code is not None:
        payload["code"] = code
    return JSONResponse(status_code=status, content={"error": payload})


# Response shapes for OpenAPI docs. The actual body comes from upstream
# verbatim; this annotation just describes what callers should expect.
_AUDIO_RESPONSES: Dict[int | str, Dict[str, Any]] = {
    200: {
        "description": "Successful transcription/translation.",
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {"text": {"type": "string"}},
                },
                "example": {"text": "Hello, how are you?"},
            },
            "text/plain": {
                "schema": {"type": "string"},
                "example": "Hello, how are you?",
            },
        },
    },
    413: {"description": "Uploaded file exceeds the endpoint's size cap."},
    502: {"description": "Upstream LLM unreachable."},
    503: {"description": "No upstream LLM endpoint configured."},
}


def _seed_audio_request_attrs(req_attrs: dict, request: Request, task_type: str) -> None:
    """The audio-upload "request" span's own attributes — same contract as
    _seed_llm_request_attrs, so /audio/* requests get a request/failure count
    on the Usage Dashboard and a service label on Prometheus, like every
    other inference route."""
    req_attrs["url"] = request.url.path
    req_attrs["method"] = request.method
    req_attrs.update(get_context_attributes())
    req_attrs["service_id"] = getattr(request.state, "service_id", "") or ""
    req_attrs["task_type"] = task_type.lower()
    _apply_llm_fallback_attrs(req_attrs, request)


async def _proxy_audio_upload(
    request: Request,
    file: UploadFile,
    data: Dict[str, Any],
    upstream_path: str,
    task_type: str = "LLM",
) -> Response:
    """Edge cap + multipart forwarding + response shaping. Each route owns
    its own form-field set and supplies the ``data`` dict; this helper only
    handles the mechanics shared between transcriptions and translations.

    ``task_type`` classifies this call's spans/billing (default "LLM",
    unchanged for routes that don't pass it) — transcriptions passes "ASR"
    so its traces and billed units line up with the native ASR pipeline.

    httpx emits each list value in ``data`` as a repeated form field, which
    is how OpenAI's array form fields (`timestamp_granularities[]`,
    `include[]`, etc.) are serialised on the wire."""
    # Set before anything can fail, same as _run_llm_chat: the client's
    # `model` form field is the service ID used for MMS resolution and PPU
    # billing, and ObservabilityMiddleware reads it off request.state.
    request.state.service_id = data.get("model", "") or ""

    with traced_span("request", root=True, classify_status=True) as req_attrs:
        _seed_audio_request_attrs(req_attrs, request, task_type)

        file_size = _upload_size(file)
        max_upload_mb = _max_upload_mb(upstream_path)
        if file_size > max_upload_mb * 1024 * 1024:
            with traced_span("model") as model_attrs:
                OpenAIProxyService._seed_model_attrs(
                    model_attrs, data.get("model", "") or "", failure_status_code=413,
                )
            req_attrs["status"] = "failure"
            req_attrs["status_code"] = 413
            response: Response = _openai_error(
                413,
                message=(
                    f"File exceeds the {max_upload_mb} MB limit "
                    f"(received {file_size} bytes)."
                ),
                param="file",
                code="file_too_large",
            )
        else:
            # The file object, not its bytes: httpx streams it in chunks, so
            # a large upload stays on disk instead of in memory.
            files = {
                "file": (
                    file.filename,
                    file.file,
                    file.content_type or "application/octet-stream",
                )
            }

            status_code, body = await OpenAIProxyService().proxy_multipart(
                path=upstream_path, files=files, data=data, request=request, task_type=task_type,
            )
            # A configured fallback may have answered (request.state.service_id
            # is updated by proxy_multipart): the request span names the
            # service that actually served it, like the JSON chat route.
            req_attrs["service_id"] = getattr(request.state, "service_id", "") or req_attrs["service_id"]
            _apply_llm_fallback_attrs(req_attrs, request)
            _bridge_llm_usage_to_request(request)
            if status_code >= 400:
                req_attrs["status"] = "failure"
                req_attrs["status_code"] = status_code

            # Body shape decides response type: dict → JSON, str → text/plain.
            # Preserves both response_format=json and =text behaviours without
            # peeking at the form field ourselves.
            if isinstance(body, dict):
                response = JSONResponse(status_code=status_code, content=body)
            else:
                response = PlainTextResponse(status_code=status_code, content=body or "")

    return response


def _build_form_data(**fields: Any) -> Dict[str, Any]:
    """Drop None / empty-list values; coerce non-list scalars to str.
    Keeps array form fields (e.g. ``timestamp_granularities[]``) as lists
    so httpx repeats them as separate parts on the wire."""
    out: Dict[str, Any] = {}
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, list):
            if value:  # drop empty lists too
                out[key] = value
            continue
        out[key] = str(value)
    return out


@router.post(
    _TRANSCRIPTIONS_PATH,
    summary="OpenAI-compatible speech-to-text (same language as audio).",
    description=(
        "Multipart passthrough to the upstream LLM at "
        "/v1/audio/transcriptions. Request and response shapes follow "
        "OpenAI's OpenAPI spec; this service does not transform either."
    ),
    responses=_AUDIO_RESPONSES,
)
async def audio_transcriptions(
    request: Request,
    file: UploadFile = File(
        ..., description=_audio_file_description(_TRANSCRIPTIONS_PATH),
    ),
    model: str = Form(
        ...,
        examples=["llm-service-1"],
        description="Model name (OpenAI `model` field); the service identifier as registered in the platform.",
    ),
    language: Optional[str] = Form(
        None, description="ISO-639-1 source language code (optional).",
    ),
    prompt: Optional[str] = Form(
        None, description="Optional text to guide the model's style.",
    ),
    response_format: Optional[str] = Form(
        "json",
        description="One of `json`, `text`, `srt`, `verbose_json`, `vtt`. Default `json`.",
    ),
    temperature: Optional[float] = Form(
        0.0, ge=0.0, le=1.0, description="Sampling temperature, 0.0–1.0.",
    ),
    timestamp_granularities: Optional[List[str]] = Form(
        None, alias="timestamp_granularities[]",
        description="word/segment; only honoured when response_format=verbose_json.",
    ),
    stream: Optional[bool] = Form(
        None, description="SSE streaming of partial results (model-dependent).",
    ),
) -> Response:
    data = _build_form_data(
        model=model,
        language=language,
        prompt=prompt,
        response_format=response_format,
        temperature=temperature,
        stream=stream,
    )
    if timestamp_granularities:
        data["timestamp_granularities[]"] = timestamp_granularities
    return await _proxy_audio_upload(request, file, data, _TRANSCRIPTIONS_PATH, task_type="ASR")


@router.post(
    _TRANSLATIONS_PATH,
    summary="OpenAI-compatible audio → English translation.",
    description=(
        "Multipart passthrough to the upstream LLM at "
        "/v1/audio/translations. Request and response shapes follow "
        "OpenAI's OpenAPI spec; this service does not transform either."
    ),
    responses=_AUDIO_RESPONSES,
)
async def audio_translations(
    request: Request,
    file: UploadFile = File(
        ..., description=_audio_file_description(_TRANSLATIONS_PATH),
    ),
    model: str = Form(
        ...,
        examples=["llm-service-1"],
        description="Model name (OpenAI `model` field); the service identifier as registered in the platform.",
    ),
    prompt: Optional[str] = Form(
        None,
        description=(
            "Optional text to guide the model's style or continue a previous "
            "audio segment. The prompt should be in English."
        ),
    ),
    response_format: Optional[str] = Form(
        "json",
        description="One of `json`, `text`, `srt`, `verbose_json`, `vtt`. Default `json`.",
    ),
    temperature: Optional[float] = Form(
        0.0, ge=0.0, le=1.0, description="Sampling temperature, 0.0–1.0.",
    ),
) -> Response:
    data = _build_form_data(
        model=model,
        prompt=prompt,
        response_format=response_format,
        temperature=temperature,
    )
    return await _proxy_audio_upload(request, file, data, _TRANSLATIONS_PATH)


# ─────────────────────────────────────────────────────────────────────────────
# OpenAI-compatible text-to-speech — JSON in, raw audio bytes out.
#
# The model's service must be a tts service whose upstream serves OpenAI's
# /v1/audio/speech, registered as http://host:port or http://host:port/v1 like
# every OpenAI-compatible service; the call goes to http://host:port/v1/audio/speech
# either way. The request body is forwarded unchanged (bar `model`,
# swapped for the upstream model name), and the audio bytes and headers
# (Content-Type, X-Sample-Rate, ...) come back unchanged. Billed per input
# character under the tts inference type, like /tts/inference.
# ─────────────────────────────────────────────────────────────────────────────

_SPEECH_EXAMPLE = {
    "model": "your-tts-service-id",
    "input": "नमस्ते, आप कैसे हैं?",
    "voice": "alloy",
    "response_format": "mp3",
    "speed": 1.0,
}

_SPEECH_RESPONSES: Dict[int | str, Dict[str, Any]] = {
    200: {
        "description": "The generated audio, as returned by the model.",
        "content": {
            "audio/mpeg": {"schema": {"type": "string", "format": "binary"}},
            "audio/wav": {"schema": {"type": "string", "format": "binary"}},
        },
    },
    400: {"description": "Invalid request (e.g. empty `input`, or `model` is not a text-to-speech model)."},
    403: {"description": "The model is not available for the caller's tier."},
    404: {"description": "Model not found or not published."},
    502: {"description": "Upstream speech model unreachable."},
}


def _speech_request_error(payload: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """``(param, message)`` when the request must not reach the model, else None."""
    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        return "model", "'model' is required."
    text = payload.get("input")
    if not isinstance(text, str):
        return "input", "'input' must be a string."
    if not text.strip():
        return "input", "'input' must not be empty."
    return None


@router.post(
    "/audio/speech",
    summary="OpenAI-compatible text-to-speech.",
    description=(
        "Generates audio from the input text with a text-to-speech model, "
        "following OpenAI's /v1/audio/speech. The response body is the "
        "audio itself, with the model's Content-Type and headers."
    ),
    response_class=Response,
    responses=_SPEECH_RESPONSES,
)
async def audio_speech(
    request: Request,
    payload: Dict[str, Any] = Body(..., examples=[_SPEECH_EXAMPLE]),
) -> Response:
    service_id = payload.get("model", "")
    request.state.service_id = service_id if isinstance(service_id, str) else ""

    # Checked before anything is proxied, so never billed; like the chat
    # routes' tag rejection it still emits request + model spans.
    invalid = _speech_request_error(payload)
    if invalid is not None:
        param, message = invalid
        with traced_span("request", root=True, classify_status=True) as req_attrs:
            _seed_llm_request_attrs(req_attrs, request, task_type="tts")
            req_attrs["status"] = "failure"
            req_attrs["status_code"] = 400
            req_attrs["_error_description"] = message
            with traced_span("model") as model_attrs:
                OpenAIProxyService._seed_model_attrs(
                    model_attrs, request.state.service_id, task_type="TTS", failure_status_code=400,
                )
        set_billed_state(request, billed_input=0)
        return _openai_error(400, message=message, param=param)

    # The chat flow with task_type TTS, as /audio/transcriptions runs the
    # multipart flow with ASR.
    return await _run_llm_chat_consolidated(request, payload, "/audio/speech", task_type="TTS")


@router.get(
    "/inference/health",
    summary="Health Check",
    description="Check if inference service is healthy",
)
async def health_check() -> Dict[str, str]:
    """Health check endpoint for inference service."""
    return {"status": "healthy", "message": "Inference service is operational"}


@router.get(
    "/inference/tasks",
    summary="List Available Tasks",
    description="Get list of supported inference task types",
)
async def list_available_tasks() -> Dict[str, list]:
    """List all available inference task types."""
    return {"tasks": ["NMT", "ASR", "OCR", "NER", "TTS", "PII", "LANGUAGE_DETECTION", "SPEAKER_DIARIZATION",
                      "LANGUAGE_DIARIZATION", "TRANSLITERATION", "AUDIO_LANGUAGE_DETECTION", "SMR"]}
