from typing import Any

from fastapi import APIRouter, Depends, Request
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from app.core.config import settings
from app.core.context import caller_headers, forwarded_headers
from app.graph import trace
from app.graph.cache import get_graph

router = APIRouter(prefix="/api/v1/agent", tags=["LangChain agent"])


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    answer: str
    decisions: list[dict[str, Any]]
    executions: list[dict[str, Any]]


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, request: Request,
               headers: dict[str, str] = Depends(caller_headers)) -> ChatResponse:
    tracer = trace.ToolTraceHandler()
    auth_token = forwarded_headers.set(headers)
    try:
        result = await get_graph(request.app).ainvoke(
            {"messages": [HumanMessage(body.message)]},
            # Each agent->tools round trip is 2 graph steps, plus the final answer.
            config={
                "recursion_limit": settings.agent_max_steps * 2 + 1,
                "callbacks": [tracer],
            },
        )
    finally:
        forwarded_headers.reset(auth_token)

    messages = result["messages"]
    return ChatResponse(
        answer=messages[-1].content,
        decisions=trace.decisions(messages),
        executions=tracer.executions(),
    )
