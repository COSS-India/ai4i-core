"""Tool management: list what the LLM sees, upload / delete scripts.

Uploading a tool is uploading code the platform will run.
TODO(design): admin-only permission in api_permissions.json, a review or
approval step, and an audit log entry per upload/delete.
"""
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.core.config import settings
from app.tools import registry
from app.tools.dynamic import manager
from app.tools.dynamic.parser import ScriptError

router = APIRouter(prefix="/api/v1/agent/tools", tags=["LangChain agent"])


@router.get("")
async def list_tools() -> list[dict[str, Any]]:
    """What the LLM sees: each tool's name, description and argument schema."""
    return [
        {"name": t.name, "origin": registry.origin(t.name), "description": t.description, "args": t.args}
        for t in registry.all()
    ]


@router.post("", status_code=201)
async def upload_tool(id: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
    """Create or replace a tool script (multipart/form-data: `id` and a .py `file`).
    Each public method of `class Tools` becomes a tool named `<id>_<method>`,
    usable from the next chat request."""
    if not settings.dynamic_tools_enabled:
        raise HTTPException(403, "dynamic tools are disabled")
    try:
        source = (await file.read()).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "file must be a UTF-8 Python script") from exc
    try:
        names = manager.install(id, source)
    except (ScriptError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": id, "tools": names}


@router.delete("/{tool_id}")
async def delete_tool(tool_id: str) -> dict[str, Any]:
    try:
        removed = manager.uninstall(tool_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not removed:
        raise HTTPException(404, f"no tool {tool_id!r}")
    return {"id": tool_id, "removed": removed}
