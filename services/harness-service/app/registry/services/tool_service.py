"""Tool registry: tool servers and their keys, the tool catalog, tool edits,
review tests and the review itself.

Lifecycle of a tool: every discovered tool starts as ``draft``. Its owner
tests it with arguments of their choice (each call is stored in tool_tests
with its result and whether the output matched the output schema) and then
reviews it: ``approve`` publishes it, and needs an output schema and a
passing newest test of the current definition; ``reject`` needs a comment
and sets ``review_failed``. A changed definition (refresh, a new output
schema) sends a published or failed tool back to draft. ``disable`` takes a
published tool out of use; ``enable`` returns it to draft for a new review.

Who sees what: a tenant sees its own and global servers and tools, and
other tenants' published tools on public, active servers. ADMIN reads
everything. Only the owner (ADMIN for global rows) changes a server or tool.

API keys: one per server and tenant; the server's default key (tenant
NULL, global servers only) serves a tenant without its own, and so does the
owner's when the owner shares it (``share_key``). A call for a tenant never
uses another tenant's key otherwise. Keys are write-only.

Each function owns its transaction and commits once.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from ai4i_core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import errors as ec
from app.core.config import settings
from app.core.limits import TEST_LIST_LIMIT
from app.gateway.schemas import CallTarget
from app.registry.services.call_targets import call_target, server_config_of
from app.gateway.services.discovery import Discoverer
from app.gateway.services.executor import ToolExecutor
from app.registry.models.tool import (
    TOOL_IN_REVIEW_STATUSES,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolSourceType,
    ToolStatus,
    ToolTest,
    Visibility,
    enum_value,
)
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.repositories.visibility import ListQuery
from app.registry.schemas.sharing import VisibilityData, VisibilityUpdate
from app.registry.schemas.tool import (
    DEFINITION_FIELDS,
    ChangedTool,
    CredentialState,
    RefreshData,
    StoppedAgent,
    StoppedAgentTool,
    ReviewBody,
    TestCallResult,
    ToolCatalogItem,
    ToolCatalogListData,
    ToolCredentialSet,
    ToolDetail,
    ToolItem,
    ToolServerCreate,
    ToolServerDetail,
    ToolServerItem,
    ToolServerListItem,
    ToolServerRef,
    ToolServerShareKey,
    ToolServerUpdate,
    ToolTestBody,
    ToolTestItem,
    ToolUpdate,
)
from app.registry.services import discovery, sharing
from app.registry.services.credentials import credential_dict, credential_payload, encrypt
from app.registry.services.drift import Discovered, index_discovered, plan_refresh
from app.registry.services.hashing import definition_hash
from app.registry.services.scope import (
    CallerScope,
    ensure_visible,
    ensure_writable,
    is_owned,
    is_public,
    owning_tenant,
    require_list_access,
    require_read,
    require_write,
)

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── presentation ──


def shown_url(url: str, owned: bool) -> str:
    """The URL for someone who doesn't own the server: without userinfo,
    query or fragment, which may hold a key."""
    if owned:
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port is not None else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _shown_http_binding(binding: Optional[Dict[str, Any]], owned: bool) -> Optional[Dict[str, Any]]:
    if owned or not binding or not isinstance(binding.get("base_url"), str):
        return binding
    return {**binding, "base_url": shown_url(binding["base_url"], owned)}


def _server_item(scope: CallerScope, server: ToolServer) -> ToolServerItem:
    owned = is_owned(scope, server.tenant_id)
    config = server_config_of(server)
    return ToolServerItem(
        id=server.id,
        tenant_id=server.tenant_id,
        name=server.name,
        source_type=enum_value(server.source_type),
        version=server.version,
        endpoint_url=shown_url(config.endpoint_url, owned) if config.endpoint_url else None,
        protocol_version=config.protocol_version,
        auth_header=config.auth_header,
        auth_scheme=config.auth_scheme,
        visibility=enum_value(server.visibility),
        status=enum_value(server.status),
        share_key=server.share_key,
        owned=owned,
        created_at=server.created_at,
        updated_at=server.updated_at,
    )


def _server_ref(scope: CallerScope, server: ToolServer) -> ToolServerRef:
    config = server_config_of(server)
    return ToolServerRef(
        id=server.id,
        name=server.name,
        source_type=enum_value(server.source_type),
        endpoint_url=(
            shown_url(config.endpoint_url, is_owned(scope, server.tenant_id)) if config.endpoint_url else None
        ),
        auth_header=config.auth_header,
        auth_scheme=config.auth_scheme,
        visibility=enum_value(server.visibility),
        status=enum_value(server.status),
        share_key=server.share_key,
    )


def _tool_item(tool: Tool) -> ToolItem:
    return ToolItem(
        id=tool.id,
        name=tool.name,
        upstream_name=tool.upstream_name,
        description=tool.description,
        side_effect=enum_value(tool.side_effect),
        status=enum_value(tool.status),
        has_output_schema=tool.output_schema is not None,
        reviewed_at=tool.reviewed_at,
        published_at=tool.published_at,
        removed_at=tool.removed_at,
    )


def _tool_detail(scope: CallerScope, tool: Tool, server: ToolServer) -> ToolDetail:
    owned = is_owned(scope, tool.tenant_id)
    # Who reviewed it and what they wrote stay with the owner's institution.
    reviewer = owned or scope.is_admin
    return ToolDetail(
        id=tool.id,
        tenant_id=tool.tenant_id,
        name=tool.name,
        owned=owned,
        tool_server=_server_ref(scope, server),
        upstream_name=tool.upstream_name,
        description=tool.description,
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        http_binding=_shown_http_binding(tool.http_binding, owned),
        side_effect=enum_value(tool.side_effect),
        definition_hash=tool.definition_hash,
        timeout_ms=tool.timeout_ms,
        max_output_bytes=tool.max_output_bytes,
        status=enum_value(tool.status),
        review_comment=tool.review_comment if reviewer else None,
        reviewed_by=tool.reviewed_by if reviewer else None,
        reviewed_at=tool.reviewed_at,
        published_at=tool.published_at,
        published_by=tool.published_by if reviewer else None,
        removed_at=tool.removed_at,
        created_at=tool.created_at,
        updated_at=tool.updated_at,
    )


def _test_item(test: ToolTest, current_hash: str, result: Optional[TestCallResult] = None) -> ToolTestItem:
    return ToolTestItem(
        id=test.id,
        tool_id=test.tool_id,
        definition_hash=test.definition_hash,
        current=test.definition_hash == current_hash,
        arguments=test.arguments,
        passed=test.passed,
        error_code=test.error_code,
        result=result,
        tested_by=test.tested_by,
        tested_at=test.tested_at,
    )


async def _credential_state(repo: ToolRepository, scope: CallerScope, server: ToolServer) -> CredentialState:
    own = scope.tenant_id is not None and await repo.get_credential(server.id, scope.tenant_id) is not None
    default = await repo.get_credential(server.id, None) is not None
    owner = (
        server.share_key
        and server.tenant_id is not None
        and not is_owned(scope, server.tenant_id)
        and await repo.get_credential(server.id, server.tenant_id) is not None
    )
    return CredentialState(own=own, default=default, owner=owner)


async def _server_detail(repo: ToolRepository, scope: CallerScope, server: ToolServer) -> ToolServerDetail:
    owned = is_owned(scope, server.tenant_id)
    tools = await repo.list_tools(server.id)
    if not _sees_every_tool(scope, server):
        tools = [t for t in tools if enum_value(t.status) == ToolStatus.PUBLISHED.value]
    config = server_config_of(server)
    return ToolServerDetail(
        **_server_item(scope, server).model_dump(),
        # The document (or script) may carry the upstream's own URLs and keys: owner and ADMIN only.
        openapi_doc=config.openapi_doc if owned or scope.is_admin else None,
        python_code=config.python_code if owned or scope.is_admin else None,
        credential=await _credential_state(repo, scope, server),
        tools=[_tool_item(t) for t in tools],
    )


# ── visibility ──


def _sees_every_tool(scope: CallerScope, server: ToolServer) -> bool:
    """Own and global servers show every tool, and so does every server to
    ADMIN; another tenant's public server shows its published tools."""
    return server.tenant_id is None or is_owned(scope, server.tenant_id) or scope.is_admin


def _shared_server(server: ToolServer) -> bool:
    return is_public(server.visibility) and enum_value(server.status) == ToolServerStatus.ACTIVE.value


async def _visible_server(
    repo: ToolRepository, scope: CallerScope, server_id: UUID, *, shared: bool = False, for_update: bool = False
) -> ToolServer:
    """The server if the caller may see it. ``shared`` (reads, and a
    consumer's own key) also admits any server for ADMIN, and another
    tenant's public active server with a published tool."""
    server = await repo.get_server(server_id, for_update=for_update)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    visible_shared = shared and (
        scope.is_admin or (_shared_server(server) and await repo.has_published_tool(server.id))
    )
    ensure_visible(scope, server.tenant_id, f"Tool server {server_id}", shared=visible_shared)
    return server


async def _writable_server(repo: ToolRepository, scope: CallerScope, server_id: UUID) -> ToolServer:
    """The server locked for update, if the caller owns it and it is not retired."""
    server = await repo.get_server(server_id, for_update=True)
    if server is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_writable(scope, server.tenant_id, f"Tool server {server_id}")
    if server.status == ToolServerStatus.RETIRED.value:
        raise AppError(f"Tool server {server_id} is retired.", code="TOOL_SERVER_RETIRED", status_code=409)
    return server


async def _visible_tool(
    repo: ToolRepository, scope: CallerScope, tool_id: UUID, *, shared: bool = False
) -> Tuple[Tool, ToolServer]:
    """(tool, server) if the caller may see the tool: own or global, or with
    ``shared`` any tool for ADMIN and another tenant's published tool on a
    public active server."""
    tool = await repo.get_tool(tool_id)
    if tool is None:
        raise EntityNotFoundError(f"Tool {tool_id}")
    server = await repo.get_server(tool.tool_server_id)
    visible_shared = shared and (
        scope.is_admin or (_shared_server(server) and enum_value(tool.status) == ToolStatus.PUBLISHED.value)
    )
    ensure_visible(scope, tool.tenant_id, f"Tool {tool_id}", shared=visible_shared)
    return tool, server


async def _owned_tool(repo: ToolRepository, scope: CallerScope, tool_id: UUID) -> Tuple[Tool, ToolServer]:
    """(tool, server), both locked (server first, as refresh takes them), if the caller owns the tool."""
    found = await repo.get_tool(tool_id)
    if found is None:
        raise EntityNotFoundError(f"Tool {tool_id}")
    ensure_writable(scope, found.tenant_id, f"Tool {tool_id}")
    server = await repo.get_server(found.tool_server_id, for_update=True)
    tool = await repo.get_tool(tool_id, for_update=True)
    return tool, server


# ── review test calls ──


async def run_test_call(executor: ToolExecutor, target: CallTarget, arguments: Dict[str, Any]) -> TestCallResult:
    """One test call; it passes when the call succeeds and the output matches the output schema."""
    started = _now()
    outcome = await executor.call(target, arguments)
    response = outcome.response
    latency_ms = int((_now() - started).total_seconds() * 1000)
    return TestCallResult(
        status=response.status,
        content=outcome.output if outcome.output is not None else response.content,
        truncated=response.truncated,
        error_code=response.error_code,
        latency_ms=latency_ms,
        output_errors=outcome.output_errors,
    )


def test_passed(result: TestCallResult) -> bool:
    return result.status == "ok" and not result.output_errors


def test_error_code(result: TestCallResult) -> Optional[str]:
    """Why a test call failed; None when it passed."""
    if result.status != "ok":
        return result.error_code
    return ec.OUTPUT_SCHEMA_MISMATCH if result.output_errors else None


# ── servers ──


async def list_servers(session: AsyncSession, scope: CallerScope) -> Tuple[List[ToolServerListItem], bool]:
    """The servers, and whether the list stopped at REGISTRY_LIST_LIMIT."""
    require_read(scope)
    query = ListQuery(limit=settings.registry_list_limit)
    rows, truncated = query.cut(await ToolRepository(session).list_servers_with_counts(scope.tenant_id, query.fetch_limit))
    items = [
        ToolServerListItem(
            **_server_item(scope, server).model_dump(),
            tool_count=tools,
            published_count=published,
            draft_count=draft,
        )
        for server, tools, published, draft in rows
    ]
    return items, truncated


async def get_server(session: AsyncSession, scope: CallerScope, server_id: UUID) -> ToolServerDetail:
    require_read(scope)
    repo = ToolRepository(session)
    server = await _visible_server(repo, scope, server_id, shared=True)
    return await _server_detail(repo, scope, server)


def _new_tool(server: ToolServer, d: Discovered, actor: Optional[str]) -> Tool:
    t = d.tool
    return Tool(
        tenant_id=server.tenant_id,
        tool_server_id=server.id,
        name=d.name,
        upstream_name=t.upstream_name,
        description=t.description,
        input_schema=t.input_schema,
        output_schema=t.output_schema,
        http_binding=t.http_binding,
        side_effect=t.side_effect,
        definition_hash=d.definition_hash,
        status=ToolStatus.DRAFT.value,
        created_by=actor,
        updated_by=actor,
    )


def _back_to_draft(tool: Tool) -> None:
    """A changed definition needs a new review."""
    if enum_value(tool.status) in (ToolStatus.PUBLISHED.value, ToolStatus.REVIEW_FAILED.value):
        tool.status = ToolStatus.DRAFT.value
    tool.review_comment = None
    tool.reviewed_by = None
    tool.reviewed_at = None
    tool.published_at = None
    tool.published_by = None


async def create_server(
    session: AsyncSession, scope: CallerScope, body: ToolServerCreate, discoverer: Discoverer
) -> ToolServerDetail:
    """Discover the server's tools through the gateway, then store the
    server, the owner's key and one draft tool per discovered tool."""
    require_write(scope)
    tenant_id = owning_tenant(scope, body.is_global)
    repo = ToolRepository(session)
    if await repo.get_server_by_name(tenant_id, body.name) is not None:
        raise DuplicateEntityError(f"Tool server '{body.name}'")
    config = body.config()
    credential = credential_dict(config, body.api_key) if body.api_key else None
    await session.commit()  # end the read transaction: discovery calls the upstream
    result = await discovery.discover(
        discoverer,
        source_type=body.source_type,
        endpoint_url=config.endpoint_url,
        openapi_doc=config.openapi_doc,
        credential=credential,
        python_code=config.python_code,
    )
    discovered = index_discovered(result.tools)
    config.protocol_version = result.protocol_version

    actor = scope.user_id
    server = ToolServer(
        tenant_id=tenant_id,
        name=body.name,
        source_type=body.source_type,
        version=1,
        config=config.model_dump(exclude_none=True),
        # A global server is visible to every tenant already.
        visibility=Visibility.PRIVATE.value if tenant_id is None else body.visibility,
        status=ToolServerStatus.ACTIVE.value,
        created_by=actor,
        updated_by=actor,
    )
    try:
        await repo.add(server)
        if body.api_key:
            await repo.add(
                ToolCredential(
                    tool_server_id=server.id,
                    tenant_id=tenant_id,
                    api_key=encrypt(body.api_key),
                    created_by=actor,
                    updated_by=actor,
                )
            )
        for d in discovered.values():
            await repo.add(_new_tool(server, d, actor))
        detail = await _server_detail(repo, scope, server)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "uq_tool_servers_tenant_name" in str(exc.orig):
            raise DuplicateEntityError(f"Tool server '{body.name}'")
        raise
    return detail


async def _refuse_keyed_private_with_public_agents(repo: ToolRepository, server: ToolServer, change: str) -> None:
    """A server that takes a key and is private can't serve the owner's public
    agents: other tenants couldn't store a key for it (resolve.key_not_shareable).
    409 TOOL_KEY_NOT_SHAREABLE, as sharing such an agent is."""
    if server.tenant_id is None or server.share_key:
        return
    agents = await repo.owner_public_agents(server.id, server.tenant_id)
    if agents:
        raise AppError(
            f"Tool server '{server.name}' can't {change}: your shared agents {', '.join(agents)} use its tools, "
            "and other institutions could no longer set their API key. Make those agents private first.",
            code="TOOL_KEY_NOT_SHAREABLE",
            status_code=409,
        )


async def update_server(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: ToolServerUpdate
) -> ToolServerItem:
    require_write(scope)
    repo = ToolRepository(session)
    server = await _writable_server(repo, scope, server_id)
    actor = scope.user_id
    if body.status is not None and body.status != enum_value(server.status):
        server.status = body.status
        server.updated_by = actor
    if "auth_header" in body.model_fields_set:
        config = server_config_of(server)
        if (
            body.auth_header
            and enum_value(server.source_type) == ToolSourceType.CUSTOM_PYTHON.value
            and not config.endpoint_url
        ):
            raise ValidationError(
                message=f"Tool server '{server.name}' has no endpoint_url, so there is no API to send a key to. "
                "Register it again with endpoint_url.",
                code="INVALID_PARAMETER",
            )
        scheme = body.auth_scheme if body.auth_header else None
        if (body.auth_header, scheme) != (config.auth_header, config.auth_scheme):
            if body.auth_header and not config.auth_header and not is_public(server.visibility):
                await _refuse_keyed_private_with_public_agents(repo, server, "take an API key while private")
            config.auth_header = body.auth_header
            config.auth_scheme = scheme
            server.config = config.model_dump(exclude_none=True)
            server.version += 1
            server.updated_by = actor
            if not body.auth_header:
                server.share_key = False
    await session.flush()
    item = _server_item(scope, server)
    await session.commit()
    return item


async def set_server_share_key(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: ToolServerShareKey
) -> ToolServerItem:
    """Let other tenants' calls use the owner's stored key, or stop. Sharing
    needs a key the owner has stored; stopping is refused while the server is
    private and the owner's public agents use it."""
    require_write(scope)
    repo = ToolRepository(session)
    server = await _writable_server(repo, scope, server_id)
    if body.share_key != server.share_key:
        if body.share_key:
            if server.tenant_id is None:
                raise ValidationError(
                    message="A platform-wide server has a default key instead of sharing the owner's.",
                    code="SHARE_KEY_NOT_ALLOWED",
                )
            if not server_config_of(server).auth_header:
                raise ValidationError(message="The server takes no API key to share.", code="SHARE_KEY_NOT_ALLOWED")
            if await repo.get_credential(server.id, server.tenant_id) is None:
                raise ValidationError(
                    message="Store your institution's API key for the server before sharing it.",
                    code="SHARE_KEY_NOT_ALLOWED",
                )
        server.share_key = body.share_key
        server.updated_by = scope.user_id
        await _refuse_unshared_key_in_use(repo, server, "stop sharing its API key while private")
    await session.flush()
    item = _server_item(scope, server)
    await session.commit()
    return item


async def _refuse_unshared_key_in_use(repo: ToolRepository, server: ToolServer, change: str) -> None:
    """After ``share_key`` was turned off: a private keyed server used by the
    owner's public agents can't stop sharing (409 TOOL_KEY_NOT_SHAREABLE)."""
    if not server.share_key and not is_public(server.visibility) and server_config_of(server).auth_header:
        await _refuse_keyed_private_with_public_agents(repo, server, change)


def _credential_tenant(scope: CallerScope, server: ToolServer, default: bool) -> Optional[int]:
    """Whose key a PUT/DELETE addresses: the caller's tenant's, or with
    ``default`` the server's default key (ADMIN, global servers only)."""
    if default:
        if server.tenant_id is not None or not scope.is_admin:
            raise AppError(
                "Only a platform-wide server has a default key, set by ADMIN.",
                code="DEFAULT_KEY_NOT_ALLOWED",
                status_code=403,
            )
        return None
    if scope.tenant_id is None:
        raise ValidationError(message="X-Tenant-ID is required to store your key.", code="TENANT_REQUIRED")
    return scope.tenant_id


async def set_credential(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: ToolCredentialSet
) -> CredentialState:
    """Store (or replace) the caller's key for a server it can use: its own,
    a global one, or another tenant's public one."""
    require_write(scope)
    repo = ToolRepository(session)
    server = await _visible_server(repo, scope, server_id, shared=True)
    if not server_config_of(server).auth_header:
        raise AppError(
            f"Tool server '{server.name}' takes no API key.", code="CREDENTIAL_NOT_USED", status_code=409
        )
    tenant_id = _credential_tenant(scope, server, body.default)
    actor = scope.user_id
    row = await repo.get_credential(server.id, tenant_id, for_update=True)
    if row is None:
        row = ToolCredential(tool_server_id=server.id, tenant_id=tenant_id, created_by=actor)
        session.add(row)
    row.api_key = encrypt(body.api_key)
    row.rotated_at = _now()
    row.updated_by = actor
    try:
        await session.flush()
    except IntegrityError:
        # A concurrent PUT stored the same tenant's key first.
        await session.rollback()
        raise AppError("The key changed at the same time; try again.", code="CONCURRENT_UPDATE", status_code=409)
    state = await _credential_state(repo, scope, server)
    await session.commit()
    return state


async def delete_credential(
    session: AsyncSession, scope: CallerScope, server_id: UUID, default: bool
) -> CredentialState:
    """Remove the caller's own key (or, ``default``, a global server's default
    key). Works whatever the server's visibility now is, so an institution can
    always take back a key it stored."""
    require_write(scope)
    repo = ToolRepository(session)
    if default:
        server = await _visible_server(repo, scope, server_id, shared=True)
    else:
        # Locked like set_server_share_key, which reads the owner's key under this lock.
        server = await repo.get_server(server_id, for_update=True)
    row = None
    if server is not None:
        row = await repo.get_credential(server.id, _credential_tenant(scope, server, default), for_update=True)
    if row is None:
        # One answer whether the server is missing, hidden or just has no key of the caller's.
        raise EntityNotFoundError(f"API key for tool server {server_id}")
    if server.share_key and row.tenant_id == server.tenant_id:
        # The owner's key is the one shared: with it gone there is nothing to share.
        server.share_key = False
        server.updated_by = scope.user_id
        await _refuse_unshared_key_in_use(repo, server, "lose its API key while private")
    await repo.delete_credential(row)
    state = await _credential_state(repo, scope, server)
    await session.commit()
    return state


def _apply_definition(tool: Tool, d: Discovered, actor: Optional[str]) -> None:
    t = d.tool
    tool.upstream_name = t.upstream_name
    tool.description = t.description
    tool.input_schema = t.input_schema
    tool.output_schema = t.output_schema
    tool.http_binding = t.http_binding
    tool.side_effect = t.side_effect
    tool.definition_hash = d.definition_hash
    tool.updated_by = actor
    _back_to_draft(tool)


async def _stopped_agents(
    repo: ToolRepository, scope: CallerScope, changes: List[ChangedTool]
) -> Tuple[List[StoppedAgent], int]:
    """The active agents a refresh stopped: their published version binds a
    tool that changed (back to draft) or was removed, so resolve refuses their
    runs. The caller's own are named (every one for ADMIN); other
    institutions' are only counted."""
    hit = {c.tool_id: c for c in changes if c.change in ("changed", "removed")}
    named: Dict[UUID, StoppedAgent] = {}
    others: set = set()
    for agent_id, name, tenant_id, tool_id in await repo.active_agents_binding(hit):
        if not (scope.is_admin or tenant_id == scope.tenant_id):
            others.add(agent_id)
            continue
        agent = named.setdefault(agent_id, StoppedAgent(agent_id=agent_id, name=name, tools=[]))
        c = hit[tool_id]
        agent.tools.append(StoppedAgentTool(tool_id=c.tool_id, name=c.name, change=c.change))
    return list(named.values()), len(others)


async def refresh_server(
    session: AsyncSession,
    scope: CallerScope,
    server_id: UUID,
    discoverer: Discoverer,
    *,
    trust_empty: bool = True,
) -> RefreshData:
    """Re-discover: new tools are added as drafts; a changed definition is
    updated and the tool goes back to draft, so it is not called until it is
    approved again; a tool the server no longer has is marked removed, and one
    listed again is restored. The server's version goes up when anything
    changed. ``trust_empty=False`` (the scheduled check): a server that lists
    no tools at all is refused (409 DISCOVERY_EMPTY) rather than having every
    tool removed, as it may be starting up."""
    require_write(scope)
    repo = ToolRepository(session)
    found = await repo.get_server(server_id)
    if found is None:
        raise EntityNotFoundError(f"Tool server {server_id}")
    ensure_writable(scope, found.tenant_id, f"Tool server {server_id}")
    config = server_config_of(found)
    credential = credential_payload(await repo.credential_for(found.id, found.tenant_id), config)
    # Discovery calls the upstream: no transaction (and no row lock) is held across it.
    await session.commit()
    result = await discovery.discover(
        discoverer,
        source_type=enum_value(found.source_type),
        endpoint_url=config.endpoint_url,
        openapi_doc=config.openapi_doc,
        credential=credential,
        python_code=config.python_code,
    )
    discovered = index_discovered(result.tools)

    server = await _writable_server(repo, scope, server_id)
    tools = await repo.list_tools(server.id, for_update=True)
    plan = plan_refresh(tools, discovered)
    if not discovered and plan.removed and not trust_empty:
        raise AppError(
            f"Tool server '{server.name}' listed no tools; its tools are kept until a refresh by hand confirms it.",
            code="DISCOVERY_EMPTY",
            status_code=409,
        )
    actor = scope.user_id
    changes: List[ChangedTool] = []
    for d in plan.new_tools:
        tool = _new_tool(server, d, actor)
        await repo.add(tool)
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, change="added"))
    for tool, d in plan.changed:
        _apply_definition(tool, d, actor)
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, change="changed"))
        logger.info("Tool %s (%s) changed upstream; back to draft", tool.name, tool.id)
    for tool in plan.removed:
        tool.removed_at = _now()
        tool.updated_by = actor
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, change="removed"))
        logger.warning("Tool %s (%s) no longer on its server; not called until it is back", tool.name, tool.id)
    for tool in plan.restored:
        tool.removed_at = None
        tool.updated_by = actor
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, change="restored"))
        logger.info("Tool %s (%s) is on its server again", tool.name, tool.id)

    config = server_config_of(server)
    if result.protocol_version != config.protocol_version:
        config.protocol_version = result.protocol_version
        server.config = config.model_dump(exclude_none=True)
    if changes:
        server.version += 1
        server.updated_by = actor
    await session.flush()
    stopped, other_stopped = await _stopped_agents(repo, scope, changes)
    data = RefreshData(
        server=await _server_detail(repo, scope, server),
        changes=changes,
        stopped_agents=stopped,
        other_stopped_agents=other_stopped,
    )
    await session.commit()
    return data


async def set_server_visibility(
    session: AsyncSession, scope: CallerScope, server_id: UUID, body: VisibilityUpdate
) -> VisibilityData:
    """Share the server's published tools with every tenant, or stop (see sharing.py)."""
    require_write(scope)
    repo = ToolRepository(session)
    server = await _writable_server(repo, scope, server_id)
    label = f"Tool server '{server.name}'"
    sharing.ensure_tenant_scoped(server.tenant_id, label)
    before = sharing.current_visibility(server)
    if body.visibility == before:
        return sharing.result(server.id, before)
    if sharing.is_making_private(body):
        if server_config_of(server).auth_header:
            await _refuse_keyed_private_with_public_agents(repo, server, "be made private")
        sharing.require_confirmation(body, label, await repo.count_external_bindings(server.id, server.tenant_id))
    server.visibility = body.visibility
    server.updated_by = scope.user_id
    await session.flush()
    data = sharing.result(server.id, body.visibility)
    await session.commit()
    return data


# ── tools ──


async def list_tools(
    session: AsyncSession, scope: CallerScope, query: ListQuery, status: Optional[str] = None
) -> ToolCatalogListData:
    """The tools the caller can see, by name: its tenant's, global ones and
    other tenants' published tools on public servers (``query.owner``
    narrows it; ``every`` is every tenant's, for ADMIN)."""
    require_read(scope)
    require_list_access(scope, query.owner.value)
    rows, truncated = query.cut(await ToolRepository(session).list_visible_tools(scope.tenant_id, query, status))
    return ToolCatalogListData(
        items=[
            ToolCatalogItem(
                id=tool.id,
                tenant_id=tool.tenant_id,
                name=tool.name,
                status=enum_value(tool.status),
                owned=is_owned(scope, tool.tenant_id),
                tool_server=_server_ref(scope, server),
                description=tool.description,
                side_effect=enum_value(tool.side_effect),
                input_schema=tool.input_schema,
                has_output_schema=tool.output_schema is not None,
                published_at=tool.published_at,
                removed_at=tool.removed_at,
            )
            for tool, server in rows
        ],
        truncated=truncated,
    )


async def get_tool(session: AsyncSession, scope: CallerScope, tool_id: UUID) -> ToolDetail:
    require_read(scope)
    tool, server = await _visible_tool(ToolRepository(session), scope, tool_id, shared=True)
    return _tool_detail(scope, tool, server)


async def update_tool(session: AsyncSession, scope: CallerScope, tool_id: UUID, body: ToolUpdate) -> ToolDetail:
    """Set the output schema or limits. A new output schema changes the
    definition: the tool goes back to draft and the server's version goes up."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _owned_tool(repo, scope, tool_id)
    actor = scope.user_id
    if "output_schema" in body.model_fields_set and body.output_schema != tool.output_schema:
        tool.output_schema = body.output_schema
        new_hash = definition_hash({field: enum_value(getattr(tool, field)) for field in DEFINITION_FIELDS})
        if new_hash != tool.definition_hash:
            tool.definition_hash = new_hash
            _back_to_draft(tool)
            server.version += 1
            server.updated_by = actor
    if body.timeout_ms is not None:
        tool.timeout_ms = body.timeout_ms
    if body.max_output_bytes is not None:
        tool.max_output_bytes = body.max_output_bytes
    tool.updated_by = actor
    await session.flush()
    detail = _tool_detail(scope, tool, server)
    await session.commit()
    return detail


async def test_tool(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, body: ToolTestBody, executor: ToolExecutor
) -> ToolTestItem:
    """Call the tool once with ``body.arguments`` using the caller's key (or
    the server's default). Stores the arguments and the verdict; the output is
    in the answer only. No row is locked while the upstream answers."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _visible_tool(repo, scope, tool_id)
    ensure_writable(scope, tool.tenant_id, f"Tool {tool_id}")
    if enum_value(server.status) != ToolServerStatus.ACTIVE.value:
        raise AppError(
            f"Tool server '{server.name}' is {enum_value(server.status)}.", code="TOOL_SERVER_NOT_ACTIVE", status_code=409
        )
    target = call_target(tool, server, await repo.credential_for(server.id, scope.tenant_id))
    tested_hash = tool.definition_hash
    await session.commit()  # end the read transaction before the call

    result = await run_test_call(executor, target, body.arguments)
    test = ToolTest(
        tool_id=tool_id,
        tenant_id=scope.tenant_id,
        definition_hash=tested_hash,
        arguments=body.arguments,
        passed=test_passed(result),
        error_code=test_error_code(result),
        tested_by=scope.user_id,
    )
    await repo.add(test)
    current = await repo.get_tool(tool_id)
    await repo.prune_tests(tool_id, TEST_LIST_LIMIT, current.definition_hash)
    item = _test_item(test, current.definition_hash, result)
    await session.commit()
    return item


async def list_tool_tests(session: AsyncSession, scope: CallerScope, tool_id: UUID) -> List[ToolTestItem]:
    """The tool's newest test calls (owner and ADMIN only: they hold its
    arguments and output). A platform-global tool's tests are ADMIN's."""
    require_read(scope)
    repo = ToolRepository(session)
    tool, _server = await _visible_tool(repo, scope, tool_id, shared=scope.is_admin)
    if not (is_owned(scope, tool.tenant_id) or scope.is_admin):
        raise EntityNotFoundError(f"Tool {tool_id}")
    return [_test_item(t, tool.definition_hash) for t in await repo.list_tests(tool.id, TEST_LIST_LIMIT)]


async def review_tool(session: AsyncSession, scope: CallerScope, tool_id: UUID, body: ReviewBody) -> ToolDetail:
    """``approve``: draft or review_failed → published, when the tool has an
    output schema and its newest test of the current definition passed.
    ``reject``: → review_failed, with the reviewer's comment."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _owned_tool(repo, scope, tool_id)
    status = enum_value(tool.status)
    if status not in TOOL_IN_REVIEW_STATUSES:
        raise AppError(
            f"Tool '{tool.name}' is {status}; only a draft or failed tool can be reviewed.",
            code="INVALID_STATUS_TRANSITION",
            status_code=409,
        )
    actor = scope.user_id
    now = _now()
    if body.decision == "approve":
        if tool.output_schema is None:
            raise AppError(
                f"Tool '{tool.name}' has no output schema. Set one before publishing.",
                code="OUTPUT_SCHEMA_REQUIRED",
                status_code=409,
            )
        latest = await repo.latest_test(tool.id)
        if latest is None or latest.definition_hash != tool.definition_hash:
            raise AppError(
                f"Tool '{tool.name}' has no test of its current definition. Test it before publishing.",
                code="TEST_REQUIRED",
                status_code=409,
            )
        if not latest.passed:
            raise AppError(
                f"The latest test of tool '{tool.name}' failed. Reject it with a comment, or test it again.",
                code="TEST_FAILED",
                status_code=409,
            )
        tool.status = ToolStatus.PUBLISHED.value
        tool.published_at = now
        tool.published_by = actor
    else:
        tool.status = ToolStatus.REVIEW_FAILED.value
    tool.review_comment = body.comment
    tool.reviewed_by = actor
    tool.reviewed_at = now
    tool.updated_by = actor
    await session.flush()
    detail = _tool_detail(scope, tool, server)
    await session.commit()
    return detail


async def set_tool_enabled(session: AsyncSession, scope: CallerScope, tool_id: UUID, enabled: bool) -> ToolDetail:
    """``disable``: published → disabled; agents can no longer call it.
    ``enable``: disabled → draft, to be reviewed again."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _owned_tool(repo, scope, tool_id)
    status = enum_value(tool.status)
    required = ToolStatus.DISABLED.value if enabled else ToolStatus.PUBLISHED.value
    if status != required:
        raise AppError(
            f"Tool '{tool.name}' is {status}; only a {required} tool can be {'enabled' if enabled else 'disabled'}.",
            code="INVALID_STATUS_TRANSITION",
            status_code=409,
        )
    if enabled:
        _back_to_draft(tool)
        tool.status = ToolStatus.DRAFT.value
    else:
        tool.status = ToolStatus.DISABLED.value
    tool.updated_by = scope.user_id
    await session.flush()
    detail = _tool_detail(scope, tool, server)
    await session.commit()
    return detail
