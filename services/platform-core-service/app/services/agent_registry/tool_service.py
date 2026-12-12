"""Tool registry: credentials, tool servers (create, refresh with drift,
status/credential changes), tool versions (publish, deprecate, retire) and
the mm_models tool-capability flags.

Every read and write goes through ``scope``: a row from another tenant is
404, a global row is changed by ADMIN only. Each function owns its
transaction and commits once.
"""

import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import service_credentials_crypto as crypto
from app.core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError
from app.models.agent_registry.agent import RegistryAuditAction
from app.models.agent_registry.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolStatus,
    ToolVersion,
)
from app.repositories.agent_registry.audit_repository import RegistryAuditRepository
from app.repositories.agent_registry.tool_repository import ToolRepository
from app.repositories.agent_registry.version_status import step_version_status
from app.schemas.agent_registry.tool import (
    BindableToolVersion,
    BlockedTool,
    DiscoveredTool,
    NewToolVersion,
    RefreshData,
    ToolCapabilityData,
    ToolCapabilityUpdate,
    ToolCredentialCreate,
    ToolCredentialItem,
    ToolItem,
    ToolServerCreate,
    ToolServerDetail,
    ToolServerItem,
    ToolServerListItem,
    ToolServerUpdate,
    ToolVersionItem,
)
from app.services.agent_registry import tool_gateway_client
from app.services.agent_registry.drift import StoredTool, index_discovered, plan_refresh
from app.services.agent_registry.scope import (
    CallerScope,
    ensure_visible,
    ensure_writable,
    owning_tenant,
    require_admin,
    require_read,
    require_write,
)
from app.services.cache_service import CacheService

logger = logging.getLogger(__name__)

_SERVER_STATUS_ACTION = {
    ToolServerStatus.ACTIVE.value: RegistryAuditAction.ACTIVATE.value,
    ToolServerStatus.SUSPENDED.value: RegistryAuditAction.SUSPEND.value,
    ToolServerStatus.RETIRED.value: RegistryAuditAction.RETIRE.value,
}


def _value(v: Any) -> Any:
    return getattr(v, "value", v)


def _server_snapshot(server: ToolServer) -> Dict[str, Any]:
    return {
        "name": server.name,
        "source_type": _value(server.source_type),
        "endpoint_url": server.endpoint_url,
        "status": _value(server.status),
        "credential_id": str(server.credential_id) if server.credential_id else None,
    }


async def _server_detail(repo: ToolRepository, server: ToolServer) -> ToolServerDetail:
    tools = await repo.list_tools(server.id)
    return ToolServerDetail(
        **ToolServerItem.model_validate(server).model_dump(),
        openapi_doc=server.openapi_doc,
        tools=[ToolItem.model_validate(t) for t in tools],
    )


async def _attachable_credential(
    repo: ToolRepository, credential_id: UUID, server_tenant_id: Optional[int]
) -> ToolCredential:
    """The credential, which must belong to the server's own tenant (a
    global server takes a global credential); anything else is 404."""
    cred = await repo.get_credential(credential_id)
    if cred is None or cred.tenant_id != server_tenant_id:
        raise EntityNotFoundError(f"Tool credential {credential_id}")
    return cred


def credential_payload(cred: Optional[ToolCredential]) -> Optional[Dict[str, Any]]:
    """Plaintext credential for internal callers only (tool-gateway)."""
    if cred is None:
        return None
    secret = crypto.decrypt(cred.secret_enc, crypto.TOOL_CREDENTIAL_CONTEXT)
    if secret is None:
        raise AppError(
            f"Tool credential {cred.id} cannot be decrypted.", code="CREDENTIAL_UNREADABLE", status_code=500
        )
    return {"kind": _value(cred.kind), "header_name": cred.header_name, "secret": secret}


def _new_version(tool_id: UUID, version: int, d: DiscoveredTool, definition_hash: str, actor) -> ToolVersion:
    return ToolVersion(
        tool_id=tool_id,
        version=version,
        upstream_name=d.upstream_name,
        description=d.description,
        input_schema=d.input_schema,
        output_schema=d.output_schema,
        http_binding=d.http_binding,
        side_effect=d.side_effect,
        definition_hash=definition_hash,
        status=RegistryVersionStatus.DRAFT.value,
        created_by=actor,
        updated_by=actor,
    )


async def _create_tool(
    repo: ToolRepository, audit: RegistryAuditRepository, server: ToolServer, name: str, d, definition_hash, actor
) -> Tool:
    tool = Tool(
        tenant_id=server.tenant_id,
        tool_server_id=server.id,
        name=name,
        status=ToolStatus.ACTIVE.value,
        created_by=actor,
        updated_by=actor,
    )
    await repo.add(tool)
    await repo.add(_new_version(tool.id, 1, d, definition_hash, actor))
    await audit.record(
        entity_type="tool",
        entity_id=tool.id,
        tenant_id=tool.tenant_id,
        action=RegistryAuditAction.CREATE.value,
        actor=actor,
        after={"name": name, "tool_server_id": str(server.id), "definition_hash": definition_hash},
    )
    return tool


# ── credentials ──


async def create_credential(
    session: AsyncSession, scope: CallerScope, body: ToolCredentialCreate
) -> ToolCredentialItem:
    require_write(scope)
    tenant_id = owning_tenant(scope, body.is_global)
    cred = ToolCredential(
        tenant_id=tenant_id,
        kind=body.kind,
        header_name=body.header_name,
        secret_enc=crypto.encrypt(body.secret, crypto.TOOL_CREDENTIAL_CONTEXT),
        created_by=scope.user_id,
        updated_by=scope.user_id,
    )
    repo = ToolRepository(session)
    await repo.add(cred)
    await RegistryAuditRepository(session).record(
        entity_type="tool_credential",
        entity_id=cred.id,
        tenant_id=tenant_id,
        action=RegistryAuditAction.CREATE.value,
        actor=scope.user_id,
        after={"kind": body.kind, "header_name": body.header_name},
    )
    item = ToolCredentialItem.model_validate(cred)
    await session.commit()
    return item


# ── servers ──


async def list_servers(session: AsyncSession, scope: CallerScope) -> List[ToolServerListItem]:
    require_read(scope)
    rows = await ToolRepository(session).list_servers_with_counts(scope.tenant_id)
    return [
        ToolServerListItem(
            **ToolServerItem.model_validate(server).model_dump(), tool_count=tools, blocked_count=blocked
        )
        for server, tools, blocked in rows
    ]


async def get_server(session: AsyncSession, scope: CallerScope, server_id: UUID) -> ToolServerDetail:
    require_read(scope)
    repo = ToolRepository(session)
    server = await repo.get_server(server_id)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_visible(scope, server.tenant_id, f"Tool server {server_id}")
    return await _server_detail(repo, server)


async def create_server(
    session: AsyncSession, scope: CallerScope, body: ToolServerCreate, http_client: httpx.AsyncClient
) -> ToolServerDetail:
    """Discover the server's tools through the gateway, then store the
    server with one tool row and a draft v1 per discovered tool."""
    require_write(scope)
    tenant_id = owning_tenant(scope, body.is_global)
    repo = ToolRepository(session)
    if await repo.get_server_by_name(tenant_id, body.name) is not None:
        raise DuplicateEntityError(f"Tool server '{body.name}'")
    cred = None
    if body.credential_id is not None:
        cred = await _attachable_credential(repo, body.credential_id, tenant_id)

    result = await tool_gateway_client.discover(
        http_client,
        source_type=body.source_type,
        endpoint_url=body.endpoint_url,
        openapi_doc=body.openapi_doc,
        credential=credential_payload(cred),
    )
    discovered = index_discovered(result.tools)

    actor = scope.user_id
    audit = RegistryAuditRepository(session)
    server = ToolServer(
        tenant_id=tenant_id,
        name=body.name,
        source_type=body.source_type,
        endpoint_url=body.endpoint_url,
        openapi_doc=body.openapi_doc,
        protocol_version=result.protocol_version,
        credential_id=body.credential_id,
        status=ToolServerStatus.ACTIVE.value,
        created_by=actor,
        updated_by=actor,
    )
    try:
        await repo.add(server)
        await audit.record(
            entity_type="tool_server",
            entity_id=server.id,
            tenant_id=tenant_id,
            action=RegistryAuditAction.CREATE.value,
            actor=actor,
            after=_server_snapshot(server),
        )
        for name, d in discovered.items():
            await _create_tool(repo, audit, server, name, d.tool, d.definition_hash, actor)
        detail = await _server_detail(repo, server)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "uq_tool_servers_tenant_name" in str(exc.orig):
            raise DuplicateEntityError(f"Tool server '{body.name}'")
        raise
    return detail


async def update_server(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: ToolServerUpdate
) -> ToolServerItem:
    require_write(scope)
    repo = ToolRepository(session)
    server = await repo.get_server(server_id, for_update=True)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_writable(scope, server.tenant_id, f"Tool server {server_id}")
    if server.status == ToolServerStatus.RETIRED.value:
        raise AppError(f"Tool server {server_id} is retired.", code="TOOL_SERVER_RETIRED", status_code=409)

    audit = RegistryAuditRepository(session)
    actor = scope.user_id
    before = _server_snapshot(server)
    if "credential_id" in body.model_fields_set and body.credential_id != server.credential_id:
        if body.credential_id is not None:
            await _attachable_credential(repo, body.credential_id, server.tenant_id)
        server.credential_id = body.credential_id
        server.updated_by = actor
        await session.flush()
        await audit.record(
            entity_type="tool_server",
            entity_id=server.id,
            tenant_id=server.tenant_id,
            action=RegistryAuditAction.UPDATE.value,
            actor=actor,
            before={"credential_id": before["credential_id"]},
            after={"credential_id": str(body.credential_id) if body.credential_id else None},
        )
    if body.status is not None and body.status != _value(server.status):
        server.status = body.status
        server.updated_by = actor
        await session.flush()
        await audit.record(
            entity_type="tool_server",
            entity_id=server.id,
            tenant_id=server.tenant_id,
            action=_SERVER_STATUS_ACTION[body.status],
            actor=actor,
            before={"status": before["status"]},
            after={"status": body.status},
        )
    item = ToolServerItem.model_validate(server)
    await session.commit()
    return item


async def refresh_server(
    session: AsyncSession, scope: CallerScope, server_id: UUID, http_client: httpx.AsyncClient
) -> RefreshData:
    """Re-discover: new or changed definitions become drafts; drift blocks
    the tool (see drift.py) and writes a ``block`` audit row."""
    require_write(scope)
    repo = ToolRepository(session)
    server = await repo.get_server(server_id, for_update=True)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_writable(scope, server.tenant_id, f"Tool server {server_id}")
    if server.status == ToolServerStatus.RETIRED.value:
        raise AppError(f"Tool server {server_id} is retired.", code="TOOL_SERVER_RETIRED", status_code=409)

    cred = await repo.get_credential(server.credential_id) if server.credential_id else None
    result = await tool_gateway_client.discover(
        http_client,
        source_type=_value(server.source_type),
        endpoint_url=server.endpoint_url,
        openapi_doc=server.openapi_doc,
        credential=credential_payload(cred),
    )
    discovered = index_discovered(result.tools)

    tools = await repo.list_tools(server.id)
    versions = await repo.versions_by_tool([t.id for t in tools])
    stored = []
    for t in tools:
        tv = versions[t.id]
        published = [v for v in tv if v.status in (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)]
        stored.append(
            StoredTool(
                tool_id=t.id,
                name=t.name,
                status=_value(t.status),
                latest_version=tv[-1].version,
                latest_hash=tv[-1].definition_hash,
                latest_published_hash=published[-1].definition_hash if published else None,
            )
        )
    plan = plan_refresh(stored, discovered)

    actor = scope.user_id
    audit = RegistryAuditRepository(session)
    tools_by_id = {t.id: t for t in tools}
    new_versions: List[NewToolVersion] = []
    blocked: List[BlockedTool] = []

    for d in plan.new_tools:
        tool = await _create_tool(repo, audit, server, d.name, d.tool, d.definition_hash, actor)
        new_versions.append(NewToolVersion(tool_id=tool.id, name=tool.name, version=1))
    for s, version, d in plan.new_versions:
        await repo.add(_new_version(s.tool_id, version, d.tool, d.definition_hash, actor))
        new_versions.append(NewToolVersion(tool_id=s.tool_id, name=s.name, version=version))
    for s, reason in plan.blocks:
        tool = tools_by_id[s.tool_id]
        await repo.set_tool_status(tool, ToolStatus.BLOCKED.value, actor)
        discovered_hash = discovered[s.name].definition_hash if s.name in discovered else None
        await audit.record(
            entity_type="tool",
            entity_id=tool.id,
            tenant_id=tool.tenant_id,
            action=RegistryAuditAction.BLOCK.value,
            actor=actor,
            before={"status": s.status, "definition_hash": s.latest_published_hash},
            after={"status": ToolStatus.BLOCKED.value, "reason": reason, "definition_hash": discovered_hash},
        )
        blocked.append(BlockedTool(tool_id=tool.id, name=tool.name, reason=reason))
        logger.warning("Tool %s (%s) blocked by drift: %s", tool.name, tool.id, reason)

    if result.protocol_version != server.protocol_version:
        server.protocol_version = result.protocol_version
        server.updated_by = actor
        await session.flush()

    data = RefreshData(server=await _server_detail(repo, server), new_versions=new_versions, blocked=blocked)
    await session.commit()
    return data


# ── tool versions ──


async def _visible_tool(repo: ToolRepository, scope: CallerScope, tool_id: UUID, *, for_update=False) -> Tool:
    tool = await repo.get_tool(tool_id, for_update=for_update)
    if tool is None:
        raise EntityNotFoundError(f"Tool {tool_id}")
    ensure_visible(scope, tool.tenant_id, f"Tool {tool_id}")
    return tool


async def list_tool_versions(session: AsyncSession, scope: CallerScope, tool_id: UUID) -> List[ToolVersionItem]:
    require_read(scope)
    repo = ToolRepository(session)
    await _visible_tool(repo, scope, tool_id)
    return [ToolVersionItem.model_validate(v) for v in await repo.list_versions(tool_id)]


async def list_bindable_versions(
    session: AsyncSession, scope: CallerScope, status: Optional[str]
) -> List[BindableToolVersion]:
    """Tool versions the caller's tenant can bind (its own and global),
    optionally of one status."""
    require_read(scope)
    rows = await ToolRepository(session).list_versions_with_tools(scope.tenant_id, status)
    return [
        BindableToolVersion(
            id=tv.id,
            tool_id=tool.id,
            tool_name=tool.name,
            tool_status=_value(tool.status),
            tool_server_id=server.id,
            tool_server_name=server.name,
            tenant_id=tool.tenant_id,
            version=tv.version,
            status=_value(tv.status),
            upstream_name=tv.upstream_name,
            side_effect=_value(tv.side_effect),
            description=tv.description,
            input_schema=tv.input_schema,
        )
        for tv, tool, server in rows
    ]


async def publish_tool_version(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int
) -> ToolVersionItem:
    """draft → published. Publishing the latest version of a blocked tool
    unblocks it; an older draft of a blocked tool can't be published, since
    it isn't the definition the upstream serves now."""
    require_write(scope)
    repo = ToolRepository(session)
    tool = await _visible_tool(repo, scope, tool_id, for_update=True)
    ensure_writable(scope, tool.tenant_id, f"Tool {tool_id}")
    if tool.status == ToolStatus.RETIRED.value:
        raise AppError(f"Tool {tool_id} is retired.", code="TOOL_RETIRED", status_code=409)
    row = await repo.get_version(tool_id, version, for_update=True)
    if row is None:
        raise EntityNotFoundError(f"Tool {tool_id} version {version}")
    blocked = tool.status == ToolStatus.BLOCKED.value
    if blocked and row.status == RegistryVersionStatus.DRAFT.value and version != await repo.latest_version_number(tool_id):
        raise AppError(
            f"Tool {tool_id} is blocked; only its latest version can be published.",
            code="TOOL_VERSION_SUPERSEDED",
            status_code=409,
        )

    actor = scope.user_id
    audit = RegistryAuditRepository(session)
    await repo.publish_version(row, actor)
    await audit.record(
        entity_type="tool_version",
        entity_id=row.id,
        tenant_id=tool.tenant_id,
        action=RegistryAuditAction.PUBLISH.value,
        actor=actor,
        after={"tool_id": str(tool_id), "version": version, "definition_hash": row.definition_hash},
    )
    if blocked:
        await repo.set_tool_status(tool, ToolStatus.ACTIVE.value, actor)
        await audit.record(
            entity_type="tool",
            entity_id=tool.id,
            tenant_id=tool.tenant_id,
            action=RegistryAuditAction.UNBLOCK.value,
            actor=actor,
            before={"status": ToolStatus.BLOCKED.value},
            after={"status": ToolStatus.ACTIVE.value, "published_version": version},
        )
    item = ToolVersionItem.model_validate(row)
    await session.commit()
    return item


_STATUS_STEP_ACTION = {
    RegistryVersionStatus.DEPRECATED.value: RegistryAuditAction.DEPRECATE.value,
    RegistryVersionStatus.RETIRED.value: RegistryAuditAction.RETIRE.value,
}


async def step_tool_version_status(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int, target: str
) -> ToolVersionItem:
    """published → deprecated, or deprecated → retired. A retired version
    can no longer be called (the gateway accepts published and deprecated
    only); agent versions bound to it stay pinned to it."""
    require_write(scope)
    repo = ToolRepository(session)
    tool = await _visible_tool(repo, scope, tool_id)
    ensure_writable(scope, tool.tenant_id, f"Tool {tool_id}")
    row = await repo.get_version(tool_id, version, for_update=True)
    if row is None:
        raise EntityNotFoundError(f"Tool {tool_id} version {version}")
    before = _value(row.status)
    await step_version_status(session, "Tool version", row, target, scope.user_id)
    await RegistryAuditRepository(session).record(
        entity_type="tool_version",
        entity_id=row.id,
        tenant_id=tool.tenant_id,
        action=_STATUS_STEP_ACTION[target],
        actor=scope.user_id,
        before={"status": before},
        after={"status": target, "tool_id": str(tool_id), "version": version},
    )
    item = ToolVersionItem.model_validate(row)
    await session.commit()
    return item


# ── mm_models tool capability ──


async def set_tool_capability(
    session: AsyncSession, scope: CallerScope, model_id: str, body: ToolCapabilityUpdate, cache: CacheService
) -> ToolCapabilityData:
    """ADMIN only; sets the flags on the one mm_models row with this
    model_id (each model version has its own model_id), then drops the
    model's cached GET /models entries so they show the new flags."""
    require_admin(scope)
    updated = await ToolRepository(session).set_model_tool_capability(
        model_id,
        body.supports_tools,
        body.supports_parallel_tool_calls,
        body.tool_call_parser,
        scope.user_id,
    )
    if updated == 0:
        await session.rollback()
        raise EntityNotFoundError(f"Model '{model_id}'")
    await session.commit()
    await cache.invalidate_all_versions(model_id)
    return ToolCapabilityData(model_id=model_id, **body.model_dump())
