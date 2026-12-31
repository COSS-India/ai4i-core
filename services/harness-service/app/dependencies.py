"""Process-wide runtime objects, built in the lifespan and read by routes."""

from dataclasses import dataclass

import redis.asyncio as aioredis
from fastapi import Request
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.clients import Clients
from app.core.config import Settings
from app.repositories.runs import RunStore


@dataclass
class Runtime:
    settings: Settings
    store: RunStore
    clients: Clients
    redis: aioredis.Redis
    checkpointer: BaseCheckpointSaver


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime
