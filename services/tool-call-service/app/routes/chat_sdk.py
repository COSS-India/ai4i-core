from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.agent_sdk import DEFAULT_SDK_AGENT, run
from app.context import caller_headers

router = APIRouter(prefix="/api/v1/tool-call", tags=["tool-call"])


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str


@router.post("/chat-sdk", response_model=ChatResponse)
async def chat_sdk(body: ChatRequest, headers: dict = Depends(caller_headers)) -> ChatResponse:
    """Same as /chat, but run through the openai-agents SDK instead of the hand-rolled loop."""
    reply = await run(DEFAULT_SDK_AGENT, body.message, headers)
    return ChatResponse(reply=reply)
