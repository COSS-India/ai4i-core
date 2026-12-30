"""Bills the background /responses responses nobody fetches finished.

A background response is returned queued, without usage, and is billed by
the first GET or cancel that returns it finished. Every
RESPONSES_BILLING_POLL_SECONDS, one worker across every pod (take_poll_turn)
makes that GET itself for each pending response: to this service, with the
headers of the caller who made it, so the usual route checks its owner,
fetches it from the service that made it and bills it to that caller, once
(claim_billing_of). A finished response leaves the pending set; so does one
the GET cannot find any more (404) or that outlived its record.
"""

import asyncio
import logging
import time
from typing import Awaitable, Callable, Dict, Optional

import httpx

from config import settings
from services import response_store

logger = logging.getLogger(__name__)

# Responses fetched per poll, oldest first.
_BATCH = 100

# get(path, headers) -> status code, for a GET to this service.
Getter = Callable[[str, Dict[str, str]], Awaitable[int]]


async def poll_once(get: Getter) -> None:
    """Fetch every pending response, when this worker's turn comes."""
    interval = settings.RESPONSES_BILLING_POLL_SECONDS
    if not await response_store.take_poll_turn(interval):
        return
    for pending in await response_store.pending_responses(_BATCH):
        path = f"{settings.API_PREFIX}/responses/{pending.response_id}"
        try:
            status_code = await get(path, pending.headers)
        except Exception as exc:
            logger.warning("Billing poll of %s failed: %s", pending.response_id, type(exc).__name__)
            continue
        expired = time.time() - pending.recorded_at > settings.RESPONSES_STORE_TTL_SECONDS
        if status_code == 404 or expired:
            await response_store.drop_pending(pending.response_id)


async def run_forever(client: Optional[httpx.AsyncClient] = None) -> None:
    """poll_once every RESPONSES_BILLING_POLL_SECONDS, until cancelled."""
    interval = settings.RESPONSES_BILLING_POLL_SECONDS
    client = client or httpx.AsyncClient(base_url=f"http://127.0.0.1:{settings.PORT}", timeout=30)

    async def get(path: str, headers: Dict[str, str]) -> int:
        return (await client.get(path, headers=headers)).status_code

    async with client:
        while True:
            await asyncio.sleep(interval)
            try:
                await poll_once(get)
            except Exception as exc:
                logger.warning("Billing poll failed: %s", type(exc).__name__)
