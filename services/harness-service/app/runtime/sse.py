"""SSE stream of run_events, resumable by seq (Last-Event-ID)."""

import json
import time
from typing import Any, AsyncIterator, Optional

import redis.asyncio as aioredis

from app.models import TERMINAL_STATUSES
from app.repositories.runs import TERMINAL_EVENTS, RunStore, events_channel


def format_event(seq: int, type_: str, data: dict) -> str:
    return f"id: {seq}\nevent: {type_}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


async def follow_events(
    store: RunStore,
    redis: aioredis.Redis,
    run_id,
    after_seq: int,
    wait_s: float,
    keepalive_s: float,
) -> AsyncIterator[Optional[Any]]:
    """Replay events after ``after_seq``, then follow new ones until a terminal event.
    Yields event rows, and None whenever ``keepalive_s`` passes without one."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(events_channel(run_id))
    last = after_seq
    last_sent = time.monotonic()
    try:
        while True:
            rows = await store.list_events(run_id, last)
            for row in rows:
                yield row
                last = row.seq
                last_sent = time.monotonic()
                if row.type in TERMINAL_EVENTS:
                    return
            if rows:
                continue
            run = await store.get_run(run_id)
            if run is None or (run.status in TERMINAL_STATUSES and run.last_event_seq <= last):
                return
            await pubsub.get_message(ignore_subscribe_messages=True, timeout=wait_s)
            if time.monotonic() - last_sent >= keepalive_s:
                yield None
                last_sent = time.monotonic()
    finally:
        await pubsub.unsubscribe()
        await pubsub.aclose()


async def stream_events(
    store: RunStore,
    redis: aioredis.Redis,
    run_id,
    after_seq: int,
    wait_s: float,
    keepalive_s: float,
) -> AsyncIterator[str]:
    """The run's events as SSE, resumable by seq (Last-Event-ID)."""
    async for row in follow_events(store, redis, run_id, after_seq, wait_s, keepalive_s):
        yield ": keepalive\n\n" if row is None else format_event(row.seq, row.type, row.data)
