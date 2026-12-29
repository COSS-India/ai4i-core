"""Who owns each OpenAI Responses API response, and which service made it.

POST /responses records, for every Response object a model returns, the
service that answered (the requested one or a fallback) and the caller
(tenant, Application, user). GET / cancel / DELETE /responses/{id} read it
back: the call goes to that same service, as only the model server that made
a response keeps it, and only its owner can reach it.

A separate marker records that a response's tokens were billed. The POST
that returns a finished response bills it; a background response is
returned queued, without usage, and is billed by the first GET or cancel
that returns it finished (claim_billing_of makes that happen once).

Kept in Redis for RESPONSES_STORE_TTL_SECONDS. A Redis failure while
recording never fails the POST (the response is then not retrievable through
this service); while reading, it is a 503.
"""

import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Optional

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from ai4i_core.context import get_application_id, get_tenant_id
from config import settings

logger = logging.getLogger(__name__)

_RECORD_KEY = "inference:responses:{}"
_BILLED_KEY = "inference:responses:{}:billed"

# The statuses a response ends in: its usage is final and can be billed.
FINAL_STATUSES = frozenset({"completed", "incomplete", "failed", "cancelled"})

_redis: Optional[aioredis.Redis] = None


class ResponseStoreError(Exception):
    """The record of a response could not be read."""


@dataclass(frozen=True)
class StoredResponse:
    response_id: str
    service_id: str


def _get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            password=settings.REDIS_PASSWORD,
            db=settings.REDIS_DB,
            # Written on every /responses reply: a Redis outage must not add
            # seconds to each of them (redis-py retries 10 times by default).
            socket_timeout=2,
            socket_connect_timeout=2,
            retry=Retry(NoBackoff(), 1),
            decode_responses=True,
        )
    return _redis


# The caller's platform user (X-User-ID), what identifies a JWT caller (no
# Application). Kept here, not in ai4i_core's user context: spans report that
# one as userId, and the key creator must not show up there as the end user.
_user_id: ContextVar[str] = ContextVar("responses_caller_user_id", default="")


def set_caller(request: Any) -> None:
    """Note the current request's X-User-ID as the caller's user."""
    _user_id.set((request.headers.get("X-User-ID") or "").strip())


def _caller_user_id() -> str:
    return _user_id.get()


def _owner() -> Dict[str, str]:
    """The current caller, from the gateway's headers."""
    return {
        "tenant_id": get_tenant_id() or "",
        "application_id": get_application_id() or "",
        "user_id": _caller_user_id(),
    }


def _is_owner(record: Dict[str, Any], caller: Dict[str, str]) -> bool:
    """Same tenant, and the same Application; the same user for a response
    made without one (JWT). A response recorded without a tenant, or without
    an Application and a user, is nobody's: empty never matches empty."""
    tenant_id = record.get("tenant_id") or ""
    if not tenant_id or tenant_id != caller["tenant_id"]:
        return False
    if record.get("application_id"):
        return record["application_id"] == caller["application_id"]
    user_id = record.get("user_id") or ""
    return bool(user_id) and user_id == caller["user_id"]


def response_id_of(body: Any) -> Optional[str]:
    """The id of a Response object, or None for any other body."""
    if not isinstance(body, dict) or body.get("object") != "response":
        return None
    response_id = body.get("id")
    return response_id if isinstance(response_id, str) and response_id else None


async def remember(body: Any, service_id: str) -> None:
    """Record the Response *body* as made by *service_id* for the current
    caller, and as billed when it is finished (the call that returned it
    billed its usage). Never raises."""
    response_id = response_id_of(body)
    if not response_id or not service_id:
        return
    ttl = settings.RESPONSES_STORE_TTL_SECONDS
    try:
        async with _get_redis().pipeline(transaction=False) as pipe:
            pipe.set(_RECORD_KEY.format(response_id), json.dumps({"service_id": service_id, **_owner()}), ex=ttl)
            if body.get("status") in FINAL_STATUSES:
                pipe.set(_BILLED_KEY.format(response_id), "1", ex=ttl)
            await pipe.execute()
    except Exception as exc:
        logger.warning("Could not record response %s: %s", response_id, type(exc).__name__)


async def lookup(response_id: str) -> Optional[StoredResponse]:
    """The current caller's response *response_id*, or None when it is
    unknown or someone else's (the same answer, so the ids of others cannot
    be probed). Raises ResponseStoreError when Redis cannot be read."""
    try:
        raw = await _get_redis().get(_RECORD_KEY.format(response_id))
    except Exception as exc:
        raise ResponseStoreError(type(exc).__name__) from exc
    try:
        record = json.loads(raw) if raw else None
    except ValueError:
        record = None
    if not isinstance(record, dict) or not record.get("service_id") or not _is_owner(record, _owner()):
        return None
    return StoredResponse(response_id=response_id, service_id=str(record["service_id"]))


async def claim_billing(response_id: str) -> bool:
    """True for exactly one caller once a response is finished, the one that
    bills it. False when it was billed already, and when Redis fails: a
    response is left unbilled rather than billed twice."""
    try:
        return bool(await _get_redis().set(
            _BILLED_KEY.format(response_id), "1", nx=True, ex=settings.RESPONSES_STORE_TTL_SECONDS,
        ))
    except Exception as exc:
        logger.warning("Could not claim billing of response %s: %s", response_id, type(exc).__name__)
        return False


async def claim_billing_of(body: Any) -> bool:
    """claim_billing for a retrieved Response: only a finished one with usage."""
    response_id = response_id_of(body)
    if not response_id or body.get("status") not in FINAL_STATUSES or not isinstance(body.get("usage"), dict):
        return False
    return await claim_billing(response_id)


def not_found_body(response_id: str) -> Dict[str, Any]:
    """OpenAI's 404 for an unknown response id."""
    return {"error": {
        "message": f"Response with id '{response_id}' not found.",
        "type": "invalid_request_error",
        "param": "response_id",
        "code": None,
    }}


async def forget(response_id: str) -> None:
    """Drop the record of a deleted response. Never raises."""
    try:
        await _get_redis().delete(_RECORD_KEY.format(response_id), _BILLED_KEY.format(response_id))
    except Exception as exc:
        logger.warning("Could not forget response %s: %s", response_id, type(exc).__name__)
