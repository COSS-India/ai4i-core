"""Tool registry: tool servers and their keys, the tool catalog, tool
versions, review tests and the review itself.

Lifecycle of a tool version: every discovered tool starts with a draft
version 1. Its owner tests the version with arguments of their choice (the
arguments and the verdict are stored in tool_tests) and then reviews it:
``approve`` publishes it, and needs an output schema and a passing newest test
of its current definition; ``reject`` needs a comment and sets
``review_failed``. A published version only steps to ``deprecated`` (still
runs for agents pinned to it) and then ``retired``; it never goes back to
draft. A changed definition is a new version: a refresh updates the tool's
draft or review_failed version, or adds a new draft one; the owner can also
copy a version into a new draft. A tool has at most one version in review.

Who sees what: a tenant sees its own and global servers and tools, and
other tenants' tools with a published version on public, active servers
(only their published and deprecated versions). ADMIN reads everything. Only
the owner (ADMIN for global rows) changes a server or tool.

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
from app.gateway.schemas import CallTarget
from app.registry.services.call_targets import call_target, server_config_of
from app.gateway.services.discovery import Discoverer
from app.gateway.services.executor import ToolExecutor
from app.registry.models.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolSourceType,
    ToolTest,
    ToolVersion,
    Visibility,
    enum_value,
)
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.repositories.visibility import OPEN_VERSION_STATUSES, RUNNABLE_VERSION_STATUSES, ListQuery
from app.registry.schemas.sharing import VisibilityData, VisibilityUpdate
from app.registry.schemas.tool import (
    ChangedTool,
    CredentialState,
    RefreshData,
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
    ToolVersionCreate,
    ToolVersionDetail,
    ToolVersionStatusBody,
    ToolVersionUpdate,
)
from app.registry.services import discovery, sharing
from app.registry.services.credentials import credential_payload, encrypt
from app.registry.services.drift import Discovered, index_discovered, plan_refresh
from app.registry.services.hashing import DEFINITION_FIELDS, definition_hash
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

_PUBLISHED = RegistryVersionStatus.PUBLISHED.value
_DEPRECATED = RegistryVersionStatus.DEPRECATED.value
_RETIRED = RegistryVersionStatus.RETIRED.value
TEST_LIST_LIMIT = 50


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


def _shown_version(versions: List[ToolVersion]) -> ToolVersion:
    """The version a list row describes: the newest published, else the newest."""
    return next((v for v in versions if enum_value(v.status) == _PUBLISHED), versions[0])


def _published_number(versions: List[ToolVersion]) -> Optional[int]:
    return next((v.version for v in versions if enum_value(v.status) == _PUBLISHED), None)


def _tool_item(tool: Tool, versions: List[ToolVersion]) -> ToolItem:
    shown = _shown_version(versions)
    return ToolItem(
        id=tool.id,
        name=tool.name,
        upstream_name=shown.upstream_name,
        description=shown.description,
        side_effect=enum_value(shown.side_effect),
        version=versions[0].version,
        status=enum_value(versions[0].status),
        published_version=_published_number(versions),
        has_output_schema=shown.output_schema is not None,
        published_at=shown.published_at,
        removed_at=tool.removed_at,
    )


def _version_detail(v: ToolVersion, owned: bool) -> ToolVersionDetail:
    return ToolVersionDetail(
        version=v.version,
        status=enum_value(v.status),
        upstream_name=v.upstream_name,
        description=v.description,
        input_schema=v.input_schema,
        output_schema=v.output_schema,
        http_binding=_shown_http_binding(v.http_binding, owned),
        side_effect=enum_value(v.side_effect),
        definition_hash=v.definition_hash,
        timeout_ms=v.timeout_ms,
        max_output_bytes=v.max_output_bytes,
        review_comment=v.review_comment,
        reviewed_by=v.reviewed_by,
        reviewed_at=v.reviewed_at,
        published_at=v.published_at,
        published_by=v.published_by,
        created_at=v.created_at,
        updated_at=v.updated_at,
    )


def _sees_every_version(scope: CallerScope, tool: Tool) -> bool:
    """The owner, ADMIN and anyone for a global tool see every version;
    another tenant sees the published and deprecated ones."""
    return tool.tenant_id is None or is_owned(scope, tool.tenant_id) or scope.is_admin


def _tool_detail(scope: CallerScope, tool: Tool, server: ToolServer, versions: List[ToolVersion]) -> ToolDetail:
    owned = is_owned(scope, tool.tenant_id)
    if not _sees_every_version(scope, tool):
        versions = [v for v in versions if enum_value(v.status) in RUNNABLE_VERSION_STATUSES]
    return ToolDetail(
        id=tool.id,
        tenant_id=tool.tenant_id,
        name=tool.name,
        owned=owned,
        tool_server=_server_ref(scope, server),
        versions=[_version_detail(v, owned) for v in versions],
        removed_at=tool.removed_at,
        created_at=tool.created_at,
        updated_at=tool.updated_at,
    )


def _test_item(
    test: ToolTest, tool_id: UUID, version: ToolVersion, result: Optional[TestCallResult] = None
) -> ToolTestItem:
    return ToolTestItem(
        id=test.id,
        tool_id=tool_id,
        version=version.version,
        definition_hash=test.definition_hash,
        current=test.definition_hash == version.definition_hash,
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
    versions = await repo.versions_of([t.id for t in tools])
    every = _sees_every_tool(scope, server)
    items = []
    for tool in tools:
        shown = versions[tool.id] if every else [v for v in versions[tool.id] if enum_value(v.status) == _PUBLISHED]
        if shown:
            items.append(_tool_item(tool, shown))
    config = server_config_of(server)
    return ToolServerDetail(
        **_server_item(scope, server).model_dump(),
        # The document (or script) may carry the upstream's own URLs and keys: owner and ADMIN only.
        openapi_doc=config.openapi_doc if owned or scope.is_admin else None,
        python_code=config.python_code if owned or scope.is_admin else None,
        credential=await _credential_state(repo, scope, server),
        tools=items,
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
    ``shared`` any tool for ADMIN and another tenant's tool with a published
    version on a public active server."""
    tool = await repo.get_tool(tool_id)
    if tool is None:
        raise EntityNotFoundError(f"Tool {tool_id}")
    server = await repo.get_server(tool.tool_server_id)
    visible_shared = shared and (
        scope.is_admin or (_shared_server(server) and tool.id in await repo.latest_published([tool.id]))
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


async def _owned_version(
    repo: ToolRepository, scope: CallerScope, tool_id: UUID, version: int
) -> Tuple[Tool, ToolServer, ToolVersion]:
    """The caller's tool and one of its versions, locked."""
    tool, server = await _owned_tool(repo, scope, tool_id)
    row = await repo.get_version(tool.id, version, for_update=True)
    if row is None:
        raise EntityNotFoundError(f"Version {version} of tool {tool_id}")
    return tool, server, row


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


def _new_version(
    tool_id: UUID, number: int, d: Discovered, actor: Optional[str], limits: Optional[ToolVersion] = None
) -> ToolVersion:
    """A draft version of ``d``'s definition; limits copied from ``limits``."""
    t = d.tool
    row = ToolVersion(
        tool_id=tool_id,
        version=number,
        upstream_name=t.upstream_name,
        description=t.description,
        input_schema=t.input_schema,
        output_schema=t.output_schema,
        http_binding=t.http_binding,
        side_effect=t.side_effect,
        definition_hash=d.definition_hash,
        status=RegistryVersionStatus.DRAFT.value,
        created_by=actor,
        updated_by=actor,
    )
    if limits is not None:
        row.timeout_ms = limits.timeout_ms
        row.max_output_bytes = limits.max_output_bytes
    return row


async def _add_tool(repo: ToolRepository, server: ToolServer, d: Discovered, actor: Optional[str]) -> Tool:
    """A new tool with its draft version 1."""
    tool = Tool(tenant_id=server.tenant_id, tool_server_id=server.id, name=d.name, created_by=actor, updated_by=actor)
    await repo.add(tool)
    await repo.add(_new_version(tool.id, 1, d, actor))
    return tool


def _reopen(version: ToolVersion) -> None:
    """An open version whose definition changed needs a new review."""
    version.status = RegistryVersionStatus.DRAFT.value
    version.review_comment = None
    version.reviewed_by = None
    version.reviewed_at = None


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
    credential = (
        {"header_name": config.auth_header, "scheme": config.auth_scheme, "secret": body.api_key}
        if body.api_key
        else None
    )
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
            await _add_tool(repo, server, d, actor)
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
        if body.auth_header and enum_value(server.source_type) == ToolSourceType.CUSTOM_PYTHON.value:
            raise AppError(
                f"Tool server '{server.name}' runs a Python script and takes no API key.",
                code="INVALID_PARAMETER",
                status_code=422,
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


def _apply_definition(version: ToolVersion, d: Discovered, actor: Optional[str]) -> None:
    t = d.tool
    version.upstream_name = t.upstream_name
    version.description = t.description
    version.input_schema = t.input_schema
    version.output_schema = t.output_schema
    version.http_binding = t.http_binding
    version.side_effect = t.side_effect
    version.definition_hash = d.definition_hash
    version.updated_by = actor
    _reopen(version)


async def refresh_server(
    session: AsyncSession,
    scope: CallerScope,
    server_id: UUID,
    discoverer: Discoverer,
    *,
    trust_empty: bool = True,
) -> RefreshData:
    """Re-discover: new tools get a draft version 1; a changed definition
    updates the tool's version in review or becomes a new draft version
    (published versions keep running), and so does a tool whose versions are
    all retired; a tool the server no longer has is marked removed, and one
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
    versions = await repo.versions_of([t.id for t in tools])
    plan = plan_refresh([(t, versions[t.id]) for t in tools], discovered)
    if not discovered and plan.removed and not trust_empty:
        raise AppError(
            f"Tool server '{server.name}' listed no tools; its tools are kept until a refresh by hand confirms it.",
            code="DISCOVERY_EMPTY",
            status_code=409,
        )
    actor = scope.user_id
    changes: List[ChangedTool] = []
    for d in plan.new_tools:
        tool = await _add_tool(repo, server, d, actor)
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, version=1, change="added"))
    for tool, open_version, base, d in plan.changed:
        if open_version is not None:
            _apply_definition(open_version, d, actor)
            number = open_version.version
        else:
            number = versions[tool.id][0].version + 1
            await repo.add(_new_version(tool.id, number, d, actor, limits=base))
        changes.append(ChangedTool(tool_id=tool.id, name=tool.name, version=number, change="changed"))
        logger.info("Tool %s (%s) changed upstream; draft version %s", tool.name, tool.id, number)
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
    data = RefreshData(server=await _server_detail(repo, scope, server), changes=changes)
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
    other tenants' tools with a published version on public servers
    (``query.owner`` narrows it; ``every`` is every tenant's, for ADMIN);
    ``status``: only tools with a version in that status."""
    require_read(scope)
    require_list_access(scope, query.owner.value)
    repo = ToolRepository(session)
    rows, truncated = query.cut(await repo.list_visible_tools(scope.tenant_id, query, status))
    versions = await repo.versions_of([tool.id for tool, _server in rows])
    items = []
    for tool, server in rows:
        mine = versions[tool.id]
        if not _sees_every_version(scope, tool):
            mine = [v for v in mine if enum_value(v.status) == _PUBLISHED]
        if not mine:
            # Its only published version was deprecated since the row was read.
            continue
        shown = _shown_version(mine)
        items.append(
            ToolCatalogItem(
                id=tool.id,
                tenant_id=tool.tenant_id,
                name=tool.name,
                owned=is_owned(scope, tool.tenant_id),
                tool_server=_server_ref(scope, server),
                version=mine[0].version,
                status=enum_value(mine[0].status),
                published_version=_published_number(mine),
                description=shown.description,
                side_effect=enum_value(shown.side_effect),
                input_schema=shown.input_schema,
                has_output_schema=shown.output_schema is not None,
                published_at=shown.published_at,
                removed_at=tool.removed_at,
            )
        )
    return ToolCatalogListData(items=items, truncated=truncated)


async def get_tool(session: AsyncSession, scope: CallerScope, tool_id: UUID) -> ToolDetail:
    require_read(scope)
    repo = ToolRepository(session)
    tool, server = await _visible_tool(repo, scope, tool_id, shared=True)
    return _tool_detail(scope, tool, server, await repo.list_versions(tool.id))


async def _detail_after_write(
    session: AsyncSession, repo: ToolRepository, scope: CallerScope, tool: Tool, server: ToolServer
) -> ToolDetail:
    await session.flush()
    detail = _tool_detail(scope, tool, server, await repo.list_versions(tool.id))
    await session.commit()
    return detail


def _require_open(tool: Tool, version: ToolVersion, action: str) -> None:
    status = enum_value(version.status)
    if status not in OPEN_VERSION_STATUSES:
        raise AppError(
            f"Version {version.version} of tool '{tool.name}' is {status}; only a draft or failed version "
            f"can be {action}. Create a new version from it instead.",
            code="VERSION_NOT_EDITABLE",
            status_code=409,
        )


async def create_version(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, body: ToolVersionCreate
) -> ToolDetail:
    """A new draft version copied from ``body.from_version``. A tool has at
    most one version in review, so this is refused while it has one."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _owned_tool(repo, scope, tool_id)
    versions = await repo.list_versions(tool.id, for_update=True)
    in_review = next((v for v in versions if enum_value(v.status) in OPEN_VERSION_STATUSES), None)
    if in_review is not None:
        raise AppError(
            f"Version {in_review.version} of tool '{tool.name}' is still in review; finish it first.",
            code="VERSION_IN_REVIEW",
            status_code=409,
        )
    source = next((v for v in versions if v.version == body.from_version), None)
    if source is None:
        raise EntityNotFoundError(f"Version {body.from_version} of tool {tool_id}")
    actor = scope.user_id
    await repo.add(
        ToolVersion(
            tool_id=tool.id,
            version=versions[0].version + 1,
            upstream_name=source.upstream_name,
            description=source.description,
            input_schema=source.input_schema,
            output_schema=source.output_schema,
            http_binding=source.http_binding,
            side_effect=source.side_effect,
            definition_hash=source.definition_hash,
            timeout_ms=source.timeout_ms,
            max_output_bytes=source.max_output_bytes,
            status=RegistryVersionStatus.DRAFT.value,
            created_by=actor,
            updated_by=actor,
        )
    )
    return await _detail_after_write(session, repo, scope, tool, server)


async def update_version(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int, body: ToolVersionUpdate
) -> ToolDetail:
    """Set a draft or failed version's output schema or limits. A new output
    schema changes the definition: a failed version goes back to draft and
    the server's version goes up."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server, row = await _owned_version(repo, scope, tool_id, version)
    _require_open(tool, row, "edited")
    actor = scope.user_id
    if "output_schema" in body.model_fields_set and body.output_schema != row.output_schema:
        row.output_schema = body.output_schema
        new_hash = definition_hash({field: enum_value(getattr(row, field)) for field in DEFINITION_FIELDS})
        if new_hash != row.definition_hash:
            row.definition_hash = new_hash
            _reopen(row)
            server.version += 1
            server.updated_by = actor
    if body.timeout_ms is not None:
        row.timeout_ms = body.timeout_ms
    if body.max_output_bytes is not None:
        row.max_output_bytes = body.max_output_bytes
    row.updated_by = actor
    return await _detail_after_write(session, repo, scope, tool, server)


async def test_version(
    session: AsyncSession,
    scope: CallerScope,
    tool_id: UUID,
    version: int,
    body: ToolTestBody,
    executor: ToolExecutor,
) -> ToolTestItem:
    """Call a version once with ``body.arguments`` using the caller's key (or
    the server's default). Stores the arguments and the verdict; the output is
    in the answer only. No row is locked while the upstream answers."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server = await _visible_tool(repo, scope, tool_id)
    ensure_writable(scope, tool.tenant_id, f"Tool {tool_id}")
    row = await repo.get_version(tool.id, version)
    if row is None:
        raise EntityNotFoundError(f"Version {version} of tool {tool_id}")
    if enum_value(row.status) == _RETIRED:
        raise AppError(f"Version {version} of tool '{tool.name}' is retired.", code="VERSION_RETIRED", status_code=409)
    if enum_value(server.status) != ToolServerStatus.ACTIVE.value:
        raise AppError(
            f"Tool server '{server.name}' is {enum_value(server.status)}.", code="TOOL_SERVER_NOT_ACTIVE", status_code=409
        )
    target = call_target(tool, row, server, await repo.credential_for(server.id, scope.tenant_id))
    version_id, tested_hash = row.id, row.definition_hash
    await session.commit()  # end the read transaction before the call

    result = await run_test_call(executor, target, body.arguments)
    test = ToolTest(
        tool_version_id=version_id,
        tenant_id=scope.tenant_id,
        definition_hash=tested_hash,
        arguments=body.arguments,
        passed=test_passed(result),
        error_code=test_error_code(result),
        tested_by=scope.user_id,
    )
    await repo.add(test)
    current = await repo.get_version(tool.id, version)
    item = _test_item(test, tool.id, current, result)
    await session.commit()
    return item


async def list_version_tests(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int
) -> List[ToolTestItem]:
    """A version's newest test calls (owner and ADMIN only: they hold its
    arguments). A platform-global tool's tests are ADMIN's."""
    require_read(scope)
    repo = ToolRepository(session)
    tool, _server = await _visible_tool(repo, scope, tool_id, shared=scope.is_admin)
    if not (is_owned(scope, tool.tenant_id) or scope.is_admin):
        raise EntityNotFoundError(f"Tool {tool_id}")
    row = await repo.get_version(tool.id, version)
    if row is None:
        raise EntityNotFoundError(f"Version {version} of tool {tool_id}")
    return [_test_item(t, tool.id, row) for t in await repo.list_tests(row.id, TEST_LIST_LIMIT)]


async def review_version(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int, body: ReviewBody
) -> ToolDetail:
    """``approve``: a draft or review_failed version → published, when it has
    an output schema and its newest test of the current definition passed.
    ``reject``: → review_failed, with the reviewer's comment."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server, row = await _owned_version(repo, scope, tool_id, version)
    _require_open(tool, row, "reviewed")
    actor = scope.user_id
    now = _now()
    label = f"Version {version} of tool '{tool.name}'"
    if body.decision == "approve":
        if row.output_schema is None:
            raise AppError(
                f"{label} has no output schema. Set one before publishing.",
                code="OUTPUT_SCHEMA_REQUIRED",
                status_code=409,
            )
        latest = await repo.latest_test(row.id)
        if latest is None or latest.definition_hash != row.definition_hash:
            raise AppError(
                f"{label} has no test of its current definition. Test it before publishing.",
                code="TEST_REQUIRED",
                status_code=409,
            )
        if not latest.passed:
            raise AppError(
                f"The latest test of {label.lower()} failed. Reject it with a comment, or test it again.",
                code="TEST_FAILED",
                status_code=409,
            )
        row.status = _PUBLISHED
        row.published_at = now
        row.published_by = actor
    else:
        row.status = RegistryVersionStatus.REVIEW_FAILED.value
    row.review_comment = body.comment
    row.reviewed_by = actor
    row.reviewed_at = now
    row.updated_by = actor
    return await _detail_after_write(session, repo, scope, tool, server)


async def set_version_status(
    session: AsyncSession, scope: CallerScope, tool_id: UUID, version: int, body: ToolVersionStatusBody
) -> ToolDetail:
    """published → deprecated (agents pinned to it keep running; new agents
    can't pick it), deprecated → retired (nothing runs it; refused while a
    published or deprecated agent version is pinned to it)."""
    require_write(scope)
    repo = ToolRepository(session)
    tool, server, row = await _owned_version(repo, scope, tool_id, version)
    status = enum_value(row.status)
    required = _PUBLISHED if body.status == _DEPRECATED else _DEPRECATED
    if status != required:
        raise AppError(
            f"Version {version} of tool '{tool.name}' is {status}; only a {required} version can become {body.status}.",
            code="INVALID_STATUS_TRANSITION",
            status_code=409,
        )
    if body.status == _RETIRED:
        in_use = await repo.count_runnable_agent_versions(row.id)
        if in_use:
            raise AppError(
                f"Version {version} of tool '{tool.name}' is pinned by {in_use} published agent version(s). "
                "Publish those agents with a newer tool version and retire their old versions first.",
                code="TOOL_VERSION_IN_USE",
                status_code=409,
            )
    row.status = body.status
    row.updated_by = scope.user_id
    return await _detail_after_write(session, repo, scope, tool, server)
