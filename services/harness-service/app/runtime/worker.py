"""Run queue: Redis stream consumer, heartbeat and reaper.

- POST /runs appends ``{run_id}`` to stream RUN_STREAM; workers read it via
  consumer group RUN_CONSUMER_GROUP, WORKER_CONCURRENCY runs at a time.
- While a run executes, its heartbeat key is renewed and its stream entry is
  re-claimed by the same consumer (resets the entry's idle time) every
  HEARTBEAT_INTERVAL_S; runs.heartbeat_at is bumped too.
- The reaper takes over entries idle for HEARTBEAT_STALE_S (XAUTOCLAIM) and
  re-enqueues `running` rows whose heartbeat_at is that old (covers a lost
  stream). The heartbeat key is the lease, so a duplicate entry never runs a
  run twice at once.
- The entry is acked and deleted when processing returns; a TransientError
  or a cancelled task leaves it pending for the reaper.
"""

import asyncio
import logging
import os
import socket
import uuid

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from app.core.config import Settings
from app.core.errors import RUN_EXPIRED, TransientError
from app.repositories.runs import RunStore
from app.runtime.executor import RunExecutor, heartbeat_key

logger = logging.getLogger(__name__)


def _entry_run_id(fields: dict) -> str | None:
    """The run id of a stream entry; None for an entry no producer of ours wrote."""
    try:
        return str(uuid.UUID(fields["run_id"]))
    except (KeyError, TypeError, ValueError):
        return None


async def enqueue(redis: aioredis.Redis, stream: str, run_id) -> None:
    await redis.xadd(stream, {"run_id": str(run_id)})


class RunWorker:
    def __init__(self, settings: Settings, redis: aioredis.Redis, store: RunStore, executor: RunExecutor):
        self.settings = settings
        self.redis = redis
        self.store = store
        self.executor = executor
        self.stream = settings.run_stream
        self.group = settings.run_consumer_group
        self.consumer = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.slots = asyncio.Semaphore(settings.worker_concurrency)
        self.inflight: set[asyncio.Task] = set()
        self.active_runs: set[str] = set()
        self._loops: list[asyncio.Task] = []

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def start(self) -> None:
        await self.ensure_group()
        self._loops = [
            asyncio.create_task(self._consume_loop(), name="agent-runs-consumer"),
            asyncio.create_task(self._reaper_loop(), name="agent-runs-reaper"),
        ]
        logger.info("Run worker %s started (concurrency=%d)", self.consumer, self.settings.worker_concurrency)

    async def stop(self) -> None:
        for task in self._loops + list(self.inflight):
            task.cancel()
        await asyncio.gather(*self._loops, *self.inflight, return_exceptions=True)
        self._loops = []

    def _spawn(self, msg_id: str, run_id: str) -> None:
        self.active_runs.add(run_id)
        task = asyncio.create_task(self._handle(msg_id, run_id))
        self.inflight.add(task)
        task.add_done_callback(self.inflight.discard)

    async def _consume_loop(self) -> None:
        while True:
            await self.slots.acquire()
            try:
                response = await self.redis.xreadgroup(
                    self.group, self.consumer, {self.stream: ">"}, count=1, block=2000
                )
            except asyncio.CancelledError:
                self.slots.release()
                raise
            except Exception as exc:  # noqa: BLE001 - Redis blip; retry
                self.slots.release()
                logger.warning("Stream read failed: %s", type(exc).__name__)
                await asyncio.sleep(1)
                continue
            entries = [e for _stream, items in (response or []) for e in items]
            if not entries:
                self.slots.release()
                continue
            msg_id, fields = entries[0]
            run_id = _entry_run_id(fields)
            if run_id is None:
                try:
                    await self._drop(msg_id)
                except Exception as exc:  # noqa: BLE001 - Redis blip; the reaper meets the entry again
                    logger.warning("Dropping a malformed stream entry failed: %s", type(exc).__name__)
                finally:
                    self.slots.release()
                continue
            self._spawn(msg_id, run_id)

    async def _handle(self, msg_id: str, run_id: str) -> None:
        try:
            async def beat():
                await self.redis.xclaim(self.stream, self.group, self.consumer, 0, [msg_id], justid=True)

            await self.executor.process(uuid.UUID(run_id), on_beat=beat)
        except TransientError as exc:
            logger.warning("Run %s left for redelivery: %s", run_id, exc)
            return
        except Exception:  # noqa: BLE001 - executor already recorded what it could
            logger.exception("Run %s: unhandled error in worker", run_id)
        finally:
            self.slots.release()
            self.active_runs.discard(run_id)
        await self._drop(msg_id)

    async def _drop(self, msg_id: str) -> None:
        await self.redis.xack(self.stream, self.group, msg_id)
        await self.redis.xdel(self.stream, msg_id)

    async def reap_once(self) -> None:
        stale_ms = int(self.settings.heartbeat_stale_s * 1000)
        while not self.slots.locked():
            _next, claimed, *_ = await self.redis.xautoclaim(
                self.stream, self.group, self.consumer, min_idle_time=stale_ms, start_id="0-0", count=1
            )
            if not claimed:
                break
            msg_id, fields = claimed[0]
            run_id = _entry_run_id(fields)
            if run_id is None:
                await self._drop(msg_id)
                continue
            await self.slots.acquire()
            logger.info("Reclaimed run %s from a stale consumer", run_id)
            self._spawn(msg_id, run_id)
        for run_id in await self.store.queued_past_wall_clock():
            error = {"code": RUN_EXPIRED, "message": "Run exceeded max_wall_clock_s before a worker started it."}
            if await self.store.finalize(
                run_id, status="expired", error=error, output=None, totals=None, from_statuses=("queued",)
            ):
                logger.warning("Expired queued run %s: no worker received it", run_id)
        for run_id in await self.store.claim_stale_running(self.settings.heartbeat_stale_s):
            if str(run_id) not in self.active_runs and not await self.redis.exists(heartbeat_key(run_id)):
                logger.info("Re-enqueued running run %s with a stale heartbeat", run_id)
                await enqueue(self.redis, self.stream, run_id)

    async def _reaper_loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.reaper_interval_s)
            try:
                await self.reap_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next tick retries
                logger.warning("Reaper tick failed: %s", type(exc).__name__)
