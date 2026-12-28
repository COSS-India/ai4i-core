"""
InferenceServerResolver — looks up Triton endpoints and adapter config from the
model management service, with a TTL'd in-memory cache.
"""

from datetime import datetime
from typing import Any, Dict, Optional, Tuple
import json
import logging
import time

import redis.asyncio as aioredis

from config import settings

from utils import HTTPServiceClient


logger = logging.getLogger(__name__)

# Written by platform-core (app/services/service_access_redis.py) after every
# service commit: {"is_published": bool, "tier_ids": [str], "updated_at": ISO-8601}.
_ACCESS_KEY_PREFIX = "core:service_access:"

_access_redis: Optional[aioredis.Redis] = None

# After a Redis error, skip the lookup for this long and use the cached state,
# so an outage doesn't add the connect timeout (and a warning) to every request.
_ACCESS_BACKOFF_SECONDS = 30.0
_access_down_until = 0.0


def _get_access_redis() -> aioredis.Redis:
    global _access_redis
    if _access_redis is None:
        _access_redis = aioredis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            password=settings.REDIS_PASSWORD,
            db=settings.REDIS_DB,
            # Read on every request: a slow or unreachable Redis must cost
            # little before falling back to the cached copy.
            socket_timeout=1,
            socket_connect_timeout=1,
            decode_responses=True,
        )
    return _access_redis


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _is_older(access: Dict[str, Any], service_info: Dict[str, Any]) -> bool:
    """True when the Redis value was written for an older version of the
    service than the cached copy. Unknown on either side counts as not older,
    so a value without a timestamp still overlays."""
    written = _parse_time(access.get("updated_at"))
    cached = _parse_time(service_info.get("updated_at"))
    if written is None or cached is None:
        return False
    try:
        return written < cached
    except TypeError:  # naive vs aware
        return False


def _mms_task_type(data: Dict[str, Any], model_block: Dict[str, Any]) -> str:
    # data.taskType is unset on some legacy service records; fall back
    # to the nested model.task.type, which is always populated.
    task_type = data.get("taskType") or (model_block.get("task") or {}).get("type") or ""
    return task_type.strip().lower()


def _mms_endpoint(base_endpoint: str, model_name: str, task_type: str) -> str:
    # LLM services are OpenAI-compatible — the caller appends a path
    # like /v1/chat/completions, so the base must stay bare here.
    # Only Triton-native task types get the /v2/models/.../infer template.
    if model_name and task_type != "llm":
        return f"{base_endpoint}/v2/models/{model_name}/infer"
    return base_endpoint


def _mms_adapter_config(data: Dict[str, Any], model_block: Dict[str, Any], service_id: str) -> Any:
    # adapter_config can be at data level or at model top-level
    adapter_config = (
        data.get("adapter_config")
        or model_block.get("adapterConfig")
        or model_block.get("adapter_config")
    )
    if not adapter_config:
        logger.warning(
            "Service %s: adapter_config missing from MMS response — "
            "model class must supply a default or this request will fail.",
            service_id,
        )
    return adapter_config


def _normalize_mms_data(data: Dict[str, Any], service_id: str) -> Dict[str, Any]:
    """The ``data`` of a real MMS response as internal service info."""
    model_block = data.get("model") or {}
    schema = model_block.get("schema") or {}
    base_endpoint = data.get("endpoint", "").rstrip("/")
    task_type = _mms_task_type(data, model_block)
    submitter = model_block.get("submitter") or {}
    return {
        "name": data.get("serviceName") or data.get("name"),
        "endpoint": _mms_endpoint(base_endpoint, schema.get("model_name", ""), task_type),
        # The host as registered, without the Triton
        # /v2/models/.../infer suffix: OpenAI-compatible routes
        # (e.g. /audio/speech for a tts service) append their own path.
        "base_endpoint": base_endpoint,
        "task_type": task_type,
        "api_key": data.get("apiKey") or data.get("api_key"),
        # Never log this — see llm_service.py's _build_headers().
        "llm_auth_token": (data.get("inferenceEndPoint") or {}).get("authenticationToken"),
        # The model id the model server expects (e.g. vLLM's served model
        # name), as registered on the service. Used for the upstream `model`
        # when the model's adapter_config carries no model_name.
        "inference_model_id": (data.get("inferenceEndPoint") or {}).get("inferenceModelId") or None,
        "adapter_config": _mms_adapter_config(data, model_block, service_id),
        "class_instance": model_block.get("classInstance"),
        "is_published": bool(data.get("isPublished", False)),
        "tier_ids": data.get("tierIds") or [],
        "updated_at": data.get("updatedAt"),
        # Model identity metadata — surfaced in the inference response
        # (models/common.py ModelMetadata) so clients can echo
        # modelProvider/modelVersion into the Feedback API.
        "model_id": model_block.get("modelId") or data.get("modelId"),
        "model_version": model_block.get("version") or data.get("modelVersion"),
        "model_provider": submitter.get("name") if isinstance(submitter, dict) else None,
        "language": model_block.get("languages") or [],
    }


class InferenceServerResolver:
    """
    Resolver for finding Triton inference endpoints and model information.

    Caches resolved services in memory for CACHE_TTL_SECONDS so MMS updates
    (e.g. adapter_config changes) propagate without a restart, while repeat
    requests within the TTL skip the MMS round-trip entirely.
    """

    def __init__(self):
        # service_id -> (service_info, cached_at)
        self._memory_cache: Dict[str, Tuple[Dict[str, Any], float]] = {}

    async def resolve_service(self, service_id: str) -> Dict[str, Any]:
        """
        Resolve inference service information (name, endpoint, api_key,
        llm_auth_token, adapter_config) for the given service_id, via cache
        or MMS.

        Raises:
            LookupError: If the service does not exist in MMS
            ConnectionError: If MMS is unreachable/unhealthy
        """
        cached = self._memory_cache.get(service_id)
        if cached and time.time() - cached[1] < settings.CACHE_TTL_SECONDS:
            logger.debug(f"Cache hit for service {service_id}")
            service_info = cached[0]
        else:
            service_info = await self._query_model_management_service(service_id)
            self._memory_cache[service_id] = (service_info, time.time())
        return await self._with_current_access(service_id, service_info)

    async def _with_current_access(
        self, service_id: str, service_info: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Overlay the live is_published and tier_ids from Redis on the cached
        service info, so an unpublish or Tier change takes effect on the next
        request instead of when this pod's cache expires (AI4IDS-3603).

        A missing key, a Redis failure, or a value older than the cached copy
        (a failed or out-of-order write in platform-core) keeps the cached
        values. Returns a new dict when it overlays: the cached one is shared
        by every caller."""
        global _access_down_until
        if time.monotonic() < _access_down_until:
            return service_info
        try:
            raw = await _get_access_redis().get(f"{_ACCESS_KEY_PREFIX}{service_id}")
        except Exception as exc:
            _access_down_until = time.monotonic() + _ACCESS_BACKOFF_SECONDS
            logger.warning(
                "Service access lookup failed, using cached state for %ss: %s",
                int(_ACCESS_BACKOFF_SECONDS), type(exc).__name__,
            )
            return service_info
        try:
            access = json.loads(raw) if raw else None
        except ValueError:
            logger.warning("Service access value for %s is not JSON, using cached state", service_id)
            return service_info
        if not isinstance(access, dict) or _is_older(access, service_info):
            return service_info
        return {
            **service_info,
            "is_published": bool(access.get("is_published", False)),
            "tier_ids": [str(t) for t in (access.get("tier_ids") or [])],
        }

    async def resolve_smr_service(self, payload: Dict[str, Any]) -> str:
        """
        Resolve service_id via SmartModelRouter when not explicitly provided.

        SMR is not implemented — requests must carry config.serviceId (or a
        top-level serviceId). Raising here surfaces a clear 400 instead of
        silently routing every serviceId-less request to a default model.
        """
        raise ValueError(
            "serviceId is required (config.serviceId or top-level serviceId); "
            "SmartModelRouter routing is not implemented"
        )

    async def _query_model_management_service(self, service_id: str) -> Dict[str, Any]:
        """
        Fetch service details from the model management service.

        Raises:
            LookupError: If the service is not found (404)
            ConnectionError: On transport/availability failures
        """
        model_management_url = settings.MODEL_MANAGEMENT_SERVICE_URL
        if not model_management_url:
            logger.error("MODEL_MANAGEMENT_SERVICE_URL not configured")
            raise RuntimeError("Model management service not configured")

        try:
            http_client = HTTPServiceClient(timeout=settings.MODEL_MANAGEMENT_SERVICE_TIMEOUT)
            # The internal, shared-secret-gated route, not the public
            # /api/v1/services/{id} — the public route's RBAC filter treats
            # any caller with no identity headers as non-admin and strips
            # api_key/inference_api_key/llm_auth_token, which this call
            # always is.
            url = f"{model_management_url.rstrip('/')}/internal/services/{service_id}"
            headers = {"X-Internal-Service-Token": settings.MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN or ""}
            raw = await http_client.get_json(url, headers=headers)
            service_info = self._normalize_mms_response(raw, service_id)
            # Never log the full service_info dict — it contains the resolved
            # Triton endpoint URL and api_key. Log only the safe identifiers
            # so we can correlate without exposing internal infra to anyone
            # who can read inference-service logs (incl. via Logs Dashboard).
            logger.debug(
                "Resolved service id=%s name=%s",
                service_id, service_info.get("name", ""),
            )
            return service_info

        except LookupError as e:
            # Don't include str(e) — upstream HTTP error reprs frequently
            # embed the MMS URL or the resolved Triton URL.
            logger.error("Service %s not found", service_id)
            raise LookupError(f"Service {service_id} not found") from e
        except ConnectionError:
            raise
        except Exception as e:
            # Transport/availability failure is NOT "service not found" — a
            # hung or unreachable MMS must surface as a 502-class dependency
            # error, not a 404 (and not pollute logs with "not found").
            # Log only the exception TYPE — str(e) on httpx/urllib3 errors
            # typically embeds the full URL.
            logger.error(
                "Model management service query failed for %s: %s",
                service_id, type(e).__name__,
            )
            raise ConnectionError(
                f"Model management service unavailable while resolving '{service_id}'"
            ) from e

    def _normalize_mms_response(self, raw: Dict[str, Any], service_id: str) -> Dict[str, Any]:
        """
        Normalize MMS response to internal service info format.

        Real MMS returns {"success": true, "data": {...camelCase...}} with base endpoint
        and inference path split across data.endpoint and data.model.schema.model_name.
        Flat shape (no envelope) is passed through as-is for legacy/fallback.

        Returns:
            Normalized dict with keys: name, endpoint, api_key, llm_auth_token,
            adapter_config
        """
        # Real MMS shape: {"success": true, "data": {...}}
        if "success" in raw and "data" in raw:
            return _normalize_mms_data(raw["data"], service_id)

        # Flat shape (legacy/fallback): pass through as-is, but ensure
        # is_published and tier_ids are always present so the orchestrator
        # gates are never skipped by a missing key.
        return {
            **raw,
            "is_published": bool(raw.get("is_published", False)),
            "tier_ids": raw.get("tier_ids", []),
        }
