"""Bills the background /responses responses nobody fetches finished.

A background response is returned queued, without usage, and is billed by
the first GET or cancel that returns it finished. Every
RESPONSES_BILLING_POLL_SECONDS, one worker across every pod (take_poll_turn)
makes that GET itself for each pending response: to this service, with the
headers of the caller who made it, so the usual route checks its owner,
fetches it from the service that made it and bills it to that caller, once
(claim_billing_of).

The fetch carries the internal service token, so it skips the publish and
Tier checks: a response made while its service was published and in the
caller's Tier is billed even if either changed meanwhile. A finished response
leaves the pending set; so does one the model server says it no longer has
(its own 404), or whose record expired. Any other one goes to the back of the
set, so stuck ones never hold up the rest.
"""

import asyncio
import hmac
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx

from config import settings
from services import response_store

logger = logging.getLogger(__name__)

# Responses fetched per poll (the oldest polled first), and at once.
_BATCH = 500
_CONCURRENCY = 10

# Marks the worker's fetch, with the internal service token as its value.
POLL_HEADER = "X-Responses-Billing-Poll"
# On the reply to that fetch: the model server's own status, empty when the
# request never reached it (our own 404 / 503 is not the model's).
UPSTREAM_STATUS_HEADER = "X-Upstream-Status"

# get(path, headers) -> a reply with status_code and headers.
Getter = Callable[[str, Dict[str, Any]], Awaitable[Any]]


def _token() -> str:
    return (settings.MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN or "").strip()


def is_poll(request: Any) -> bool:
    """Whether *request* is the billing worker's fetch: it carries the
    internal service token, which no caller through the gateway has."""
    token, sent = _token(), request.headers.get(POLL_HEADER) or ""
    return bool(token) and hmac.compare_digest(sent.encode(), token.encode())


def _poll_headers(caller: Dict[str, str]) -> Dict[str, Any]:
    """The caller's headers as bytes (latin-1, as the gateway sent them:
    httpx takes only ASCII in a str), plus the worker's mark."""
    headers: Dict[str, Any] = {k: v.encode("latin-1", "replace") for k, v in caller.items()}
    if _token():
        headers[POLL_HEADER] = _token()
    return headers


async def _poll_one(get: Getter, pending: response_store.PendingResponse) -> None:
    path = f"{settings.API_PREFIX}/responses/{pending.response_id}"
    try:
        reply = await get(path, _poll_headers(pending.headers))
    except Exception as exc:
        logger.warning("Billing poll of %s failed: %s", pending.response_id, type(exc).__name__)
        await response_store.requeue_pending(pending.response_id)
        return
    if reply.headers.get(UPSTREAM_STATUS_HEADER) == "404":
        await response_store.drop_pending(pending.response_id)
    else:
        # Still pending (or already dropped, as finished): to the back.
        await response_store.requeue_pending(pending.response_id)


async def poll_once(get: Getter) -> None:
    """Fetch the pending responses, when this worker's turn comes."""
    if not await response_store.take_poll_turn(settings.RESPONSES_BILLING_POLL_SECONDS):
        return
    limit = asyncio.Semaphore(_CONCURRENCY)

    async def bounded(pending: response_store.PendingResponse) -> None:
        async with limit:
            await _poll_one(get, pending)

    await asyncio.gather(*(bounded(p) for p in await response_store.pending_responses(_BATCH)))


async def run_forever(client: Optional[httpx.AsyncClient] = None) -> None:
    """poll_once every RESPONSES_BILLING_POLL_SECONDS, until cancelled."""
    interval = settings.RESPONSES_BILLING_POLL_SECONDS
    client = client or httpx.AsyncClient(base_url=f"http://127.0.0.1:{settings.PORT}", timeout=30)

    async with client:
        while True:
            await asyncio.sleep(interval)
            try:
                await poll_once(lambda path, headers: client.get(path, headers=headers))
            except Exception as exc:
                logger.warning("Billing poll failed: %s", type(exc).__name__)
