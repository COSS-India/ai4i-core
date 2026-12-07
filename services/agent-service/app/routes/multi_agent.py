from typing import Any

from fastapi import APIRouter, Depends, Request
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from app.core.context import caller_headers, forwarded_headers
from app.graph import trace
from app.graph.multi_agent import get_multi_agent_graph

router = APIRouter(prefix="/api/v1/multi-agent", tags=["Multi-agent"])


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    answer: str
    route_log: list[str]
    decisions: list[dict[str, Any]]
    executions: list[dict[str, Any]]


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, request: Request,
               headers: dict[str, str] = Depends(caller_headers)) -> ChatResponse:
    tracer = trace.ToolTraceHandler()
    auth_token = forwarded_headers.set(headers)
    try:
        result = await get_multi_agent_graph(request.app).ainvoke(
            {"messages": [HumanMessage(body.message)], "route_log": []},
            # Generous cap: each supervisor round plus a specialist's own
            # internal ReAct loop costs several graph steps, so this just
            # needs to be large enough not to cut off a legitimate
            # multi-hop POC conversation.
            config={"recursion_limit": 50, "callbacks": [tracer]},
        )
    finally:
        forwarded_headers.reset(auth_token)

    messages = result["messages"]
    return ChatResponse(
        answer=messages[-1].content,
        route_log=result["route_log"],
        decisions=trace.decisions(messages),
        executions=tracer.executions(),
    )
