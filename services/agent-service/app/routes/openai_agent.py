"""OpenAI agent: chat, list tools, upload / delete tool scripts.

The same endpoints as routes/agent.py + routes/tools.py (LangChain agent),
under /api/v1/agent/openai. Tools uploaded here live in their own store and
are only visible to this agent.
"""
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.core.config import settings
from app.core.context import caller_headers, forwarded_headers
from app.openai_agent import loop, tools
from app.routes.agent import ChatRequest, ChatResponse
from app.tools.dynamic import openai_tools
from app.tools.dynamic.parser import ScriptError

router = APIRouter(prefix="/api/v1/agent/openai", tags=["OpenAI agent"])


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, headers: dict[str, str] = Depends(caller_headers)) -> ChatResponse:
    auth_token = forwarded_headers.set(headers)
    try:
        return ChatResponse(**await loop.run(body.message))
    finally:
        forwarded_headers.reset(auth_token)


@router.get("/tools")
async def list_tools() -> list[dict[str, Any]]:
    """What the LLM sees: each tool's OpenAI function definition."""
    return [{"name": d["name"], "origin": tools.origin(d["name"]), "definition": d}
            for d in tools.definitions()]


@router.post("/tools", status_code=201)
async def upload_tool(id: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
    """Create or replace a tool script (multipart/form-data: `id` and a .py `file`).
    Each public method of `class Tools` becomes an OpenAI function named
    `<id>_<method>`, usable from the next chat request."""
    if not settings.dynamic_tools_enabled:
        raise HTTPException(403, "dynamic tools are disabled")
    try:
        source = (await file.read()).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "file must be a UTF-8 Python script") from exc
    try:
        names = openai_tools.install(id, source)
    except (ScriptError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": id, "tools": names}


@router.delete("/tools/{tool_id}")
async def delete_tool(tool_id: str) -> dict[str, Any]:
    try:
        removed = openai_tools.uninstall(tool_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not removed:
        raise HTTPException(404, f"no tool {tool_id!r}")
    return {"id": tool_id, "removed": removed}
