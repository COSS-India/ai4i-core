from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.agent import DEFAULT_AGENT, run
from app.context import caller_headers

router = APIRouter(prefix="/api/v1/tool-call", tags=["tool-call"])


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, headers: dict = Depends(caller_headers)) -> ChatResponse:
    """Ask the LLM something. It decides on its own whether get_tenant_details is needed."""
    reply = await run(DEFAULT_AGENT, body.message, headers)
    return ChatResponse(reply=reply)
