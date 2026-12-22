"""Tool registry: credentials, tool servers (create, refresh with drift,
status/credential changes), the tool catalog, tool versions (publish,
deprecate, retire), tool visibility and the mm_models tool-capability flags.

Every read and write goes through ``scope``: a row from another tenant is
404 unless a read opts in to its public tools, a global row is changed by
ADMIN only, and tool servers and credentials are never shared. A tool whose
server holds a stored credential can't be public: a credential is never used
for another tenant. Each function owns its transaction and commits once.
"""

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import service_credentials_crypto as crypto
from app.core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, ValidationError
from app.models.agent_registry.agent import RegistryAuditAction
from app.models.agent_registry.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolStatus,
    ToolVersion,
    Visibility,
)
from app.repositories.agent_registry.audit_repository import RegistryAuditRepository
from app.repositories.agent_registry.tool_repository import ToolRepository
from app.repositories.agent_registry.version_status import step_version_status
from app.repositories.agent_registry.visibility import RUNNABLE_VERSION_STATUSES, ListQuery, Owner
from app.schemas.agent_registry.sharing import VisibilityData, VisibilityUpdate
from app.schemas.agent_registry.tool import (
    BindableToolVersion,
    BindableToolVersionListData,
    BlockedTool,
    DiscoveredTool,
    NewToolVersion,
    RefreshData,
    ToolCapabilityData,
    ToolCapabilityUpdate,
    ToolCredentialCreate,
    ToolCatalogItem,
    ToolCatalogListData,
    ToolCredentialItem,
    ToolItem,
    ToolServerCreate,
    ToolServerDetail,
    ToolServerItem,
    ToolServerListItem,
    ToolServerRef,
    ToolServerUpdate,
    ToolVersionItem,
)
from app.services.agent_registry import sharing, tool_gateway_client
from app.services.agent_registry.drift import StoredTool, index_discovered, plan_refresh
from app.services.agent_registry.scope import (
    CallerScope,
    ensure_visible,
    ensure_writable,
    is_owned,
    is_public,
    owning_tenant,
    require_admin,
    require_list_access,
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


def _shown_endpoint_url(url: str, owned: bool) -> str:
    """The server URL as the caller may see it: the owner sees it in full;
    anyone else gets it without userinfo, query or fragment, which can carry
    a key (``https://user:pass@host/mcp``, ``.../mcp?api_key=...``)."""
    if owned:
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _server_snapshot(server: ToolServer) -> Dict[str, Any]:
    return {
        "name": server.name,
        "source_type": _value(server.source_type),
        "endpoint_url": server.endpoint_url,
        "status": _value(server.status),
        "credential_id": str(server.credential_id) if server.credential_id else None,
    }


async def _server_detail(repo: ToolRepository, scope: CallerScope, server: ToolServer) -> ToolServerDetail:
    tools = await repo.list_tools(server.id)
    versions = await repo.versions_by_tool([t.id for t in tools])
    published = RegistryVersionStatus.PUBLISHED.value
    owned = is_owned(scope, server.tenant_id)
    item = ToolServerItem.model_validate(server).model_dump()
    item["endpoint_url"] = _shown_endpoint_url(server.endpoint_url, owned)
    return ToolServerDetail(
        **item,
        owned=owned,
        openapi_doc=server.openapi_doc,
        tools=[
            ToolItem.model_validate(t).model_copy(
                update={
                    "latest_published_version": max(
                        (v.version for v in versions[t.id] if _value(v.status) == published), default=None
                    )
                }
            )
            for t in tools
        ],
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
        visibility=Visibility.PRIVATE.value,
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
    # ADMIN reads every tenant's servers; credentials are never returned.
    ensure_visible(scope, server.tenant_id, f"Tool server {server_id}", shared=scope.is_admin)
    return await _server_detail(repo, scope, server)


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
        detail = await _server_detail(repo, scope, server)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "uq_tool_servers_tenant_name" in str(exc.orig):
            raise DuplicateEntityError(f"Tool server '{body.name}'")
        raise
    return detail


async def _writable_server(repo: ToolRepository, scope: CallerScope, server_id: UUID) -> ToolServer:
    """The server locked for update, if the caller may change it and it is not retired."""
    server = await repo.get_server(server_id, for_update=True)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_writable(scope, server.tenant_id, f"Tool server {server_id}")
    if server.status == ToolServerStatus.RETIRED.value:
        raise AppError(f"Tool server {server_id} is retired.", code="TOOL_SERVER_RETIRED", status_code=409)
    return server


async def update_server(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: ToolServerUpdate
) -> ToolServerItem:
    require_write(scope)
    repo = ToolRepository(session)
    server = await _writable_server(repo, scope, server_id)

    audit = RegistryAuditRepository(session)
    actor = scope.user_id
    before = _server_snapshot(server)
    if "credential_id" in body.model_fields_set and body.credential_id != server.credential_id:
        if body.credential_id is not None:
            await _attachable_credential(repo, body.credential_id, server.tenant_id)
            # The server row is locked: a concurrent make-public (FOR SHARE on
            # it) waits, then sees this credential.
            public = await repo.public_tool_names(server.id)
            if public:
                raise AppError(
                    f"Tools {', '.join(public)} on this server are shared with other institutions, which must "
                    "never use your credential. Make them private before adding one.",
                    code="PUBLIC_TOOLS_ON_SERVER",
                    status_code=409,
                )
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
    server = await _writable_server(repo, scope, server_id)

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

    data = RefreshData(server=await _server_detail(repo, scope, server), new_versions=new_versions, blocked=blocked)
    await session.commit()
    return data


# ── tool versions ──


def _sees_all_versions(scope: CallerScope, tool: Tool) -> bool:
    """Own and global tools show every version, and so does every tool to
    ADMIN; another tenant's public tool shows its published and deprecated ones."""
    return tool.tenant_id is None or is_owned(scope, tool.tenant_id) or scope.is_admin


async def _visible_tool(
    repo: ToolRepository, scope: CallerScope, tool_id: UUID, *, for_update=False, shared=False
) -> Tool:
    """The tool if the caller may see it. ``shared`` (reads only) also admits
    any tool for ADMIN, and another tenant's active public tool that has a
    published or deprecated version, as the lists do."""
    tool = await repo.get_tool(tool_id, for_update=for_update)
    if tool is None:
        raise EntityNotFoundError(f"Tool {tool_id}")
    visible_shared = shared and (
        scope.is_admin
        or (
            is_public(tool.visibility)
            and tool.status == ToolStatus.ACTIVE.value
            and await repo.has_runnable_version(tool.id)
        )
    )
    ensure_visible(scope, tool.tenant_id, f"Tool {tool_id}", shared=visible_shared)
    return tool


async def list_tool_versions(session: AsyncSession, scope: CallerScope, tool_id: UUID) -> List[ToolVersionItem]:
    require_read(scope)
    repo = ToolRepository(session)
    tool = await _visible_tool(repo, scope, tool_id, shared=True)
    versions = await repo.list_versions(tool_id)
    if not _sees_all_versions(scope, tool):
        versions = [v for v in versions if _value(v.status) in RUNNABLE_VERSION_STATUSES]
    owned = is_owned(scope, tool.tenant_id)
    return [_shown_version(ToolVersionItem.model_validate(v), owned) for v in versions]


def _shown_version(item: ToolVersionItem, owned: bool) -> ToolVersionItem:
    """An OpenAPI version's ``http_binding.base_url`` is the server URL; it
    gets the same treatment as the URL itself."""
    binding = item.http_binding
    if owned or not binding or not binding.get("base_url"):
        return item
    return item.model_copy(
        update={"http_binding": {**binding, "base_url": _shown_endpoint_url(binding["base_url"], owned)}}
    )


def _catalog_item(scope: CallerScope, tool: Tool, server: ToolServer, versions: List[ToolVersion]) -> ToolCatalogItem:
    owned = is_owned(scope, tool.tenant_id)
    if not _sees_all_versions(scope, tool):
        versions = [v for v in versions if _value(v.status) in RUNNABLE_VERSION_STATUSES]
    published = [v for v in versions if _value(v.status) == RegistryVersionStatus.PUBLISHED.value]
    shown = published[-1] if published else (versions[-1] if versions else None)
    return ToolCatalogItem(
        id=tool.id,
        tenant_id=tool.tenant_id,
        name=tool.name,
        status=_value(tool.status),
        visibility=_value(tool.visibility),
        owned=owned,
        tool_server=ToolServerRef(
            id=server.id,
            name=server.name,
            source_type=_value(server.source_type),
            endpoint_url=_shown_endpoint_url(server.endpoint_url, owned),
        ),
        latest_version=versions[-1].version if versions else None,
        latest_published_version=published[-1].version if published else None,
        description=shown.description if shown else None,
        side_effect=_value(shown.side_effect) if shown else None,
        credential_attached=(server.credential_id is not None) if owned else None,
    )


async def list_tools(session: AsyncSession, scope: CallerScope, query: ListQuery) -> ToolCatalogListData:
    """The tools the caller can see, by name: its tenant's, global ones and
    other tenants' public ones (``query.owner`` narrows it; ``every`` is every
    tenant's, for ADMIN)."""
    require_read(scope)
    require_list_access(scope, query.owner.value)
    repo = ToolRepository(session)
    rows, truncated = query.cut(await repo.list_visible_tools(scope.tenant_id, query))
    versions = await repo.versions_by_tool([tool.id for tool, _server in rows])
    return ToolCatalogListData(
        items=[_catalog_item(scope, tool, server, versions[tool.id]) for tool, server in rows], truncated=truncated
    )


async def list_bindable_versions(
    session: AsyncSession, scope: CallerScope, status: Optional[str], query: ListQuery
) -> BindableToolVersionListData:
    """Versions of the tools the caller's tenant can bind (its own, global,
    and other tenants' public ones: their published and deprecated versions
    only), optionally of one status. Not for ``owner=every``: another
    tenant's private versions can't be bound."""
    require_read(scope)
    if query.owner is Owner.EVERY:
        raise ValidationError(message="owner=every lists nothing that can be bound.", code="INVALID_PARAMETER")
    rows, truncated = query.cut(await ToolRepository(session).list_versions_with_tools(scope.tenant_id, query, status))
    items = [
        BindableToolVersion(
            id=tv.id,
            tool_id=tool.id,
            tool_name=tool.name,
            tool_status=_value(tool.status),
            tool_server_id=server.id,
            tool_server_name=server.name,
            tenant_id=tool.tenant_id,
            visibility=_value(tool.visibility),
            owned=is_owned(scope, tool.tenant_id),
            version=tv.version,
            status=_value(tv.status),
            upstream_name=tv.upstream_name,
            side_effect=_value(tv.side_effect),
            description=tv.description,
            input_schema=tv.input_schema,
        )
        for tv, tool, server in rows
    ]
    return BindableToolVersionListData(items=items, truncated=truncated)


async def set_tool_visibility(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, body: VisibilityUpdate
) -> VisibilityData:
    """Share the tool with every tenant, or stop sharing it (see sharing.py).
    A tool can be public only while its server holds no stored credential."""
    require_write(scope)
    repo = ToolRepository(session)
    found = await _visible_tool(repo, scope, tool_id)
    ensure_writable(scope, found.tenant_id, f"Tool {tool_id}")
    # Lock order server → tool, as refresh_server and update_server take them.
    # FOR SHARE on the server: a concurrent credential attach (FOR UPDATE)
    # waits for this transaction, then sees the tool as public and refuses.
    server = await repo.get_server(found.tool_server_id, for_share=True)
    tool = await _visible_tool(repo, scope, tool_id, for_update=True)
    label = f"Tool '{tool.name}'"
    sharing.ensure_tenant_scoped(tool.tenant_id, label)
    before = sharing.current_visibility(tool)
    if body.visibility == before:
        return sharing.result(tool.id, before)

    if sharing.is_making_private(body):
        sharing.require_confirmation(body, label, await repo.count_external_bindings(tool.id, tool.tenant_id))
    else:
        if tool.status == ToolStatus.RETIRED.value:
            raise AppError(f"Tool {tool_id} is retired.", code="TOOL_RETIRED", status_code=409)
        sharing.ensure_publishable(await repo.has_published_version(tool.id), label)
        if server.credential_id is not None:
            raise AppError(
                f"{label} can't be shared: it signs in with your institution's credential, which other "
                "institutions must never use.",
                code="CREDENTIAL_NOT_SHAREABLE",
                status_code=409,
            )

    await repo.set_tool_visibility(tool, body.visibility, scope.user_id)
    await sharing.record_change(
        RegistryAuditRepository(session),
        entity_type="tool",
        entity_id=tool.id,
        tenant_id=tool.tenant_id,
        actor=scope.user_id,
        before=before,
        after=body.visibility,
    )
    data = sharing.result(tool.id, body.visibility)
    await session.commit()
    return data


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
