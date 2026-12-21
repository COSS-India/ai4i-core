"""Tool registry endpoints (agentic framework).

Tenant scope comes from X-Tenant-ID: callers see their own tenant's rows,
platform-global ones and other tenants' public tools (published versions
only); any other row of another tenant is 404. Tool servers and credentials
are never shared. Reads need
X-Tenant-ID or ADMIN; writes need ADMIN or TENANT ADMIN, and global rows
(``"global": true``) are ADMIN only. Credential secrets are write-only.
"""

from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.services import get_cache_service
from app.repositories.agent_registry.visibility import ListQuery
from app.schemas.agent_registry.sharing import UpdateVisibilityResponse, VisibilityUpdate
from app.schemas.common import MessageMeta, error_responses
from app.schemas.agent_registry.tool import (
    CreateToolCredentialResponse,
    CreateToolServerResponse,
    GetToolServerResponse,
    ListBindableToolVersionResponse,
    ListToolCatalogResponse,
    ListToolServerResponse,
    ListToolVersionResponse,
    PublishToolVersionResponse,
    RefreshToolServerResponse,
    ToolCapabilityUpdate,
    ToolCredentialCreate,
    ToolServerCreate,
    ToolServerListData,
    ToolServerUpdate,
    ToolVersionListData,
    ToolVersionStatusResponse,
    UpdateToolCapabilityResponse,
    UpdateToolServerResponse,
)
from app.services.agent_registry import tool_service
from app.services.agent_registry.listing import list_params
from app.services.cache_service import CacheService
from app.services.agent_registry.scope import caller_scope

router = APIRouter(tags=["Tool Registry"])

_VERSION = Path(..., gt=0, le=2_147_483_647)


@router.post(
    "/tool-credentials",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403),
)
async def create_tool_credential(
    payload: ToolCredentialCreate,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> CreateToolCredentialResponse:
    """Store a tool credential (encrypted). The secret is never returned."""
    item = await tool_service.create_credential(session, caller_scope(request), payload)
    return CreateToolCredentialResponse(
        success=True, data=item, meta=MessageMeta(message="Tool credential created.")
    )


@router.get("/tool-servers", responses=error_responses(403))
async def list_tool_servers(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> ListToolServerResponse:
    """Tool servers of the caller's tenant plus platform-global ones."""
    items = await tool_service.list_servers(session, caller_scope(request))
    return ListToolServerResponse(success=True, data=ToolServerListData(items=items))


@router.post(
    "/tool-servers",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 404, 409, 503),
)
async def create_tool_server(
    payload: ToolServerCreate,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> CreateToolServerResponse:
    """Register a tool server. Its tools are discovered through the tool
    gateway; each becomes a tool with a draft version 1. 409 if the name is
    taken in the tenant, 422 if discovery fails, 503 if the gateway is
    unreachable."""
    item = await tool_service.create_server(
        session, caller_scope(request), payload, request.app.state.http_client
    )
    return CreateToolServerResponse(
        success=True,
        data=item,
        meta=MessageMeta(message=f"Tool server '{item.name}' created with {len(item.tools)} tool(s)."),
    )


@router.get(
    "/tool-servers/{server_id}", responses=error_responses(403, 404)
)
async def get_tool_server(
    server_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> GetToolServerResponse:
    item = await tool_service.get_server(session, caller_scope(request), server_id)
    return GetToolServerResponse(success=True, data=item)


@router.patch(
    "/tool-servers/{server_id}",
    responses=error_responses(403, 404, 409),
)
async def update_tool_server(
    server_id: UUID,
    payload: ToolServerUpdate,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> UpdateToolServerResponse:
    """Change status and/or credential_id. ``suspended`` blocks every call
    to the server's tools; ``retired`` is final."""
    item = await tool_service.update_server(session, caller_scope(request), server_id, payload)
    return UpdateToolServerResponse(
        success=True, data=item, meta=MessageMeta(message=f"Tool server '{item.name}' updated.")
    )


@router.post(
    "/tool-servers/{server_id}/refresh",
    responses=error_responses(403, 404, 409, 503),
)
async def refresh_tool_server(
    server_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> RefreshToolServerResponse:
    """Re-discover. New or changed definitions become draft versions. A
    tool whose definition no longer matches its latest published version,
    or that disappeared upstream, is blocked until a version is published."""
    data = await tool_service.refresh_server(
        session, caller_scope(request), server_id, request.app.state.http_client
    )
    return RefreshToolServerResponse(
        success=True,
        data=data,
        meta=MessageMeta(
            message=f"{len(data.new_versions)} new draft version(s), {len(data.blocked)} tool(s) blocked."
        ),
    )


@router.get(
    "/tools/{tool_id}/versions", responses=error_responses(403, 404)
)
async def list_tool_versions(
    tool_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> ListToolVersionResponse:
    items = await tool_service.list_tool_versions(session, caller_scope(request), tool_id)
    return ListToolVersionResponse(success=True, data=ToolVersionListData(items=items))


@router.get(
    "/tool-versions", responses=error_responses(403)
)
async def list_bindable_tool_versions(
    request: Request,
    version_status: Optional[Literal["draft", "published", "deprecated", "retired"]] = Query(
        None, alias="status", description="Only versions in this status; 'published' lists what can be bound."
    ),
    query: ListQuery = Depends(list_params),
    session: AsyncSession = Depends(get_db),
) -> ListBindableToolVersionResponse:
    """Tool versions the caller's tenant can bind: its own, platform-global
    ones, and other tenants' public tools (published and deprecated versions
    only), each with its tool and server, ordered by server name, tool name,
    newest version first. At most REGISTRY_LIST_LIMIT rows."""
    data = await tool_service.list_bindable_versions(session, caller_scope(request), version_status, query)
    return ListBindableToolVersionResponse(success=True, data=data)


@router.get("/tools", responses=error_responses(403))
async def list_tools(
    request: Request, query: ListQuery = Depends(list_params), session: AsyncSession = Depends(get_db)
) -> ListToolCatalogResponse:
    """Tools by name, each with its server's name, type and
    endpoint: the caller's tenant's, platform-global ones and other tenants'
    public ones (``owner`` narrows it; ``every`` is every tenant's, for
    ADMIN). At most REGISTRY_LIST_LIMIT rows."""
    data = await tool_service.list_tools(session, caller_scope(request), query)
    return ListToolCatalogResponse(success=True, data=data)


@router.patch("/tools/{tool_id}/visibility", responses=error_responses(403, 404, 409))
async def update_tool_visibility(
    tool_id: UUID, payload: VisibilityUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateVisibilityResponse:
    """``public`` lets every tenant find, bind and call the tool: it needs a
    published version and a server without a stored credential (409
    CREDENTIAL_NOT_SHAREABLE). Back to ``private`` needs ``confirm: true``
    (409 CONFIRMATION_REQUIRED first, saying what still binds it)."""
    data = await tool_service.set_tool_visibility(session, caller_scope(request), tool_id, payload)
    return UpdateVisibilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Tool is {data.visibility}.")
    )


@router.post(
    "/tools/{tool_id}/versions/{version}/publish",
    responses=error_responses(403, 404, 409),
)
async def publish_tool_version(
    tool_id: UUID,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> PublishToolVersionResponse:
    """draft → published. The response is the definition that is now
    frozen. Publishing the latest version of a blocked tool unblocks it."""
    item = await tool_service.publish_tool_version(session, caller_scope(request), tool_id, version)
    return PublishToolVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Tool version {version} published.")
    )


@router.post(
    "/tools/{tool_id}/versions/{version}/deprecate",
    responses=error_responses(403, 404, 409),
)
async def deprecate_tool_version(
    tool_id: UUID,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> ToolVersionStatusResponse:
    """published → deprecated. Calls still succeed; 409 for any other status."""
    item = await tool_service.step_tool_version_status(
        session, caller_scope(request), tool_id, version, "deprecated"
    )
    return ToolVersionStatusResponse(
        success=True, data=item, meta=MessageMeta(message=f"Tool version {version} deprecated.")
    )


@router.post(
    "/tools/{tool_id}/versions/{version}/retire",
    responses=error_responses(403, 404, 409),
)
async def retire_tool_version(
    tool_id: UUID,
    request: Request,
    version: int = _VERSION,
    session: AsyncSession = Depends(get_db),
) -> ToolVersionStatusResponse:
    """deprecated → retired. Calls to a retired version are refused; 409
    for any other status."""
    item = await tool_service.step_tool_version_status(session, caller_scope(request), tool_id, version, "retired")
    return ToolVersionStatusResponse(
        success=True, data=item, meta=MessageMeta(message=f"Tool version {version} retired.")
    )


@router.patch(
    "/models/{model_id}/tool-capability",
    responses=error_responses(403, 404),
)
async def update_model_tool_capability(
    model_id: str,
    payload: ToolCapabilityUpdate,
    request: Request,
    session: AsyncSession = Depends(get_db),
    cache: CacheService = Depends(get_cache_service),
) -> UpdateToolCapabilityResponse:
    """Set the tool-calling flags of one model version (``model_id`` names
    a single mm_models row). ADMIN only; set after the model passes the
    tool-calling harness."""
    data = await tool_service.set_tool_capability(session, caller_scope(request), model_id, payload, cache)
    return UpdateToolCapabilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Tool capability updated for model '{model_id}'.")
    )
