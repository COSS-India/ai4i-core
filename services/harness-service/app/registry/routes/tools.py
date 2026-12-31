"""Tool registry endpoints (agentic framework).

Tenant scope comes from X-Tenant-ID: callers see their own tenant's rows,
platform-global ones and other tenants' published tools on public servers;
any other row of another tenant is 404. Reads need X-Tenant-ID or ADMIN;
writes need ADMIN or TENANT ADMIN, and global rows (``"global": true``) are
ADMIN only. API keys are write-only.

A tool starts as a draft. Its owner tests it (POST /tools/{id}/tests) and
reviews it (POST /tools/{id}/review): approve publishes it, reject needs a
comment. Only published tools can be called by agents.
"""

from typing import Optional
from uuid import UUID

from ai4i_core.bootstrap.database import get_db
from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.registry.repositories.visibility import ListQuery
from app.registry.schemas.common import MessageMeta, error_responses
from app.registry.schemas.sharing import UpdateVisibilityResponse, VisibilityUpdate
from app.registry.schemas.tool import (
    CreateToolServerResponse,
    CredentialResponse,
    GetToolResponse,
    GetToolServerResponse,
    ListToolCatalogResponse,
    ListToolServerResponse,
    ListToolTestResponse,
    RefreshToolServerResponse,
    ReviewBody,
    ToolCredentialSet,
    ToolServerCreate,
    ToolServerListData,
    ToolServerShareKey,
    ToolServerUpdate,
    ToolStatusValue,
    ToolTestBody,
    ToolTestListData,
    ToolTestResponse,
    ToolUpdate,
    UpdateToolResponse,
    UpdateToolServerResponse,
)
from app.registry.services import tool_service
from app.registry.services.listing import list_params
from app.registry.services.scope import caller_scope

router = APIRouter(tags=["Tool Registry"])


def _discoverer(request: Request):
    return request.app.state.gateway.discoverer


def _executor(request: Request):
    return request.app.state.gateway.executor


# ── servers ──


@router.get("/tool-servers", responses=error_responses(403))
async def list_tool_servers(request: Request, session: AsyncSession = Depends(get_db)) -> ListToolServerResponse:
    """Tool servers of the caller's tenant plus platform-global ones."""
    items, truncated = await tool_service.list_servers(session, caller_scope(request))
    return ListToolServerResponse(success=True, data=ToolServerListData(items=items, truncated=truncated))


@router.post("/tool-servers", status_code=status.HTTP_201_CREATED, responses=error_responses(403, 409, 503))
async def create_tool_server(
    payload: ToolServerCreate, request: Request, session: AsyncSession = Depends(get_db)
) -> CreateToolServerResponse:
    """Register a tool server. Its tools are discovered through the tool
    gateway (with ``api_key`` in ``auth_header`` when given) and each becomes
    a draft tool. 409 if the name is taken in the tenant, 422 if discovery fails."""
    item = await tool_service.create_server(session, caller_scope(request), payload, _discoverer(request))
    return CreateToolServerResponse(
        success=True,
        data=item,
        meta=MessageMeta(message=f"Tool server '{item.name}' created with {len(item.tools)} draft tool(s)."),
    )


@router.get("/tool-servers/{server_id}", responses=error_responses(403, 404))
async def get_tool_server(
    server_id: UUID, request: Request, session: AsyncSession = Depends(get_db)
) -> GetToolServerResponse:
    """The server and its tools; another tenant's public server shows its published tools only."""
    item = await tool_service.get_server(session, caller_scope(request), server_id)
    return GetToolServerResponse(success=True, data=item)


@router.patch("/tool-servers/{server_id}", responses=error_responses(403, 404, 409))
async def update_tool_server(
    server_id: UUID, payload: ToolServerUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateToolServerResponse:
    """Change status and/or the API-key header. ``suspended`` blocks every
    call to the server's tools; ``retired`` is final."""
    item = await tool_service.update_server(session, caller_scope(request), server_id, payload)
    return UpdateToolServerResponse(
        success=True, data=item, meta=MessageMeta(message=f"Tool server '{item.name}' updated.")
    )


@router.patch("/tool-servers/{server_id}/share-key", responses=error_responses(403, 404, 409))
async def update_tool_server_share_key(
    server_id: UUID, payload: ToolServerShareKey, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateToolServerResponse:
    """``share_key: true``: other institutions' calls use your stored key when
    they have none of their own (needs your key stored first). ``false`` is
    refused (409 TOOL_KEY_NOT_SHAREABLE) while the server is private and your
    shared agents use it."""
    item = await tool_service.set_server_share_key(session, caller_scope(request), server_id, payload)
    message = "Other institutions can use your API key." if item.share_key else "Your API key is no longer shared."
    return UpdateToolServerResponse(success=True, data=item, meta=MessageMeta(message=message))


@router.put("/tool-servers/{server_id}/credential", responses=error_responses(403, 404, 409))
async def set_tool_server_credential(
    server_id: UUID, payload: ToolCredentialSet, request: Request, session: AsyncSession = Depends(get_db)
) -> CredentialResponse:
    """Store your institution's API key for a server you can use (yours, a
    global one, or another institution's public one). ``default`` (ADMIN,
    global servers) sets the key for institutions without their own."""
    state = await tool_service.set_credential(session, caller_scope(request), server_id, payload)
    return CredentialResponse(success=True, data=state, meta=MessageMeta(message="API key stored."))


@router.delete("/tool-servers/{server_id}/credential", responses=error_responses(403, 404))
async def delete_tool_server_credential(
    server_id: UUID,
    request: Request,
    default: bool = Query(False, description="ADMIN: the global server's default key."),
    session: AsyncSession = Depends(get_db),
) -> CredentialResponse:
    state = await tool_service.delete_credential(session, caller_scope(request), server_id, default)
    return CredentialResponse(success=True, data=state, meta=MessageMeta(message="API key removed."))


@router.post("/tool-servers/{server_id}/refresh", responses=error_responses(403, 404, 409, 503))
async def refresh_tool_server(
    server_id: UUID, request: Request, session: AsyncSession = Depends(get_db)
) -> RefreshToolServerResponse:
    """Re-discover. A new tool is added with a draft version 1; a changed one
    gets a new draft version (or its draft is updated); a tool the server no
    longer has is marked removed and isn't called until it is listed again."""
    data = await tool_service.refresh_server(session, caller_scope(request), server_id, _discoverer(request))
    return RefreshToolServerResponse(
        success=True,
        data=data,
        meta=MessageMeta(message=f"{len(data.changes)} tool(s) added, changed, removed or restored."),
    )


@router.patch("/tool-servers/{server_id}/visibility", responses=error_responses(403, 404, 409))
async def update_tool_server_visibility(
    server_id: UUID, payload: VisibilityUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateVisibilityResponse:
    """``public``: every institution sees and can bind the server's published
    tools, using its own API key. Back to ``private`` needs ``confirm: true``
    (409 CONFIRMATION_REQUIRED first)."""
    data = await tool_service.set_server_visibility(session, caller_scope(request), server_id, payload)
    return UpdateVisibilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Tool server is {data.visibility}.")
    )


# ── tools ──


@router.get("/tools", responses=error_responses(403))
async def list_tools(
    request: Request,
    query: ListQuery = Depends(list_params),
    tool_status: Optional[ToolStatusValue] = Query(None, alias="status"),
    session: AsyncSession = Depends(get_db),
) -> ListToolCatalogResponse:
    """Tools by name: the caller's tenant's, global ones and other tenants'
    published tools on public servers (``owner`` narrows it; ``every`` is
    every tenant's, for ADMIN). At most REGISTRY_LIST_LIMIT rows."""
    data = await tool_service.list_tools(session, caller_scope(request), query, tool_status)
    return ListToolCatalogResponse(success=True, data=data)


@router.get("/tools/{tool_id}", responses=error_responses(403, 404))
async def get_tool(tool_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> GetToolResponse:
    data = await tool_service.get_tool(session, caller_scope(request), tool_id)
    return GetToolResponse(success=True, data=data)


@router.patch("/tools/{tool_id}", responses=error_responses(403, 404))
async def update_tool(
    tool_id: UUID, payload: ToolUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateToolResponse:
    """Set the output schema (required to publish) or the call limits. A new
    output schema sends a published or failed tool back to draft."""
    data = await tool_service.update_tool(session, caller_scope(request), tool_id, payload)
    return UpdateToolResponse(success=True, data=data, meta=MessageMeta(message=f"Tool '{data.name}' updated."))


@router.post("/tools/{tool_id}/tests", status_code=status.HTTP_201_CREATED, responses=error_responses(403, 404, 409))
async def test_tool(
    tool_id: UUID, payload: ToolTestBody, request: Request, session: AsyncSession = Depends(get_db)
) -> ToolTestResponse:
    """Call the tool once with ``arguments`` and store the result. It passes
    when the call succeeds and the output matches the output schema."""
    item = await tool_service.test_tool(session, caller_scope(request), tool_id, payload, _executor(request))
    return ToolTestResponse(
        success=True, data=item, meta=MessageMeta(message="Test passed." if item.passed else "Test failed.")
    )


@router.get("/tools/{tool_id}/tests", responses=error_responses(403, 404))
async def list_tool_tests(tool_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> ListToolTestResponse:
    """The tool's newest test calls, newest first."""
    items = await tool_service.list_tool_tests(session, caller_scope(request), tool_id)
    return ListToolTestResponse(success=True, data=ToolTestListData(items=items))


@router.post("/tools/{tool_id}/review", responses=error_responses(403, 404, 409))
async def review_tool(
    tool_id: UUID, payload: ReviewBody, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateToolResponse:
    """``approve`` publishes a draft or failed tool: it needs an output
    schema and a passing newest test of the current definition (409
    OUTPUT_SCHEMA_REQUIRED, TEST_REQUIRED, TEST_FAILED). ``reject`` sets
    review_failed and needs a comment."""
    data = await tool_service.review_tool(session, caller_scope(request), tool_id, payload)
    return UpdateToolResponse(success=True, data=data, meta=MessageMeta(message=f"Tool '{data.name}' is {data.status}."))


@router.post("/tools/{tool_id}/disable", responses=error_responses(403, 404, 409))
async def disable_tool(tool_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> UpdateToolResponse:
    """published → disabled: agents can no longer call it."""
    data = await tool_service.set_tool_enabled(session, caller_scope(request), tool_id, enabled=False)
    return UpdateToolResponse(success=True, data=data, meta=MessageMeta(message=f"Tool '{data.name}' disabled."))


@router.post("/tools/{tool_id}/enable", responses=error_responses(403, 404, 409))
async def enable_tool(tool_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> UpdateToolResponse:
    """disabled → draft, to be tested and reviewed again."""
    data = await tool_service.set_tool_enabled(session, caller_scope(request), tool_id, enabled=True)
    return UpdateToolResponse(
        success=True, data=data, meta=MessageMeta(message=f"Tool '{data.name}' is a draft again; review it to publish.")
    )
