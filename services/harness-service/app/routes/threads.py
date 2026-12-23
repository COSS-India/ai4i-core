"""Thread history (design §6.2): messages from the latest checkpoint."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.agent.messages import to_openai
from app.core.errors import NotFound
from app.core.identity import get_api_key_identity
from app.dependencies import Runtime, get_runtime
from app.repositories.runs import Identity
from app.runtime.executor import langgraph_thread_id
from app.schemas import ThreadMessages

router = APIRouter(prefix="/threads", tags=["threads"])


@router.get("/{thread_id}/messages", response_model=ThreadMessages)
async def thread_messages(
    thread_id: uuid.UUID,
    identity: Annotated[Identity, Depends(get_api_key_identity)],
    rt: Annotated[Runtime, Depends(get_runtime)],
):
    # Visibility check before any checkpoint read (checkpoints carry no tenant column).
    thread = await rt.store.get_thread(thread_id, identity)
    if thread is None:
        raise NotFound("Thread")
    config = {"configurable": {"thread_id": langgraph_thread_id(identity.tenant_id, thread_id), "checkpoint_ns": ""}}
    latest = await rt.checkpointer.aget_tuple(config)
    messages = (latest.checkpoint["channel_values"].get("messages") or []) if latest else []
    return ThreadMessages(thread_id=thread_id, messages=to_openai(messages, instructions=""))
