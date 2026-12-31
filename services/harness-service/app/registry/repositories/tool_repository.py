"""Repository for tool_servers, tool_credentials, tools and tool_tests.
Writes only flush; the calling service owns the transaction.
"""

from typing import Dict, Iterable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import and_, delete, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.registry.models.agent import Agent, AgentStatus, AgentTool, AgentVersion
from app.registry.models.tool import (
    TOOL_IN_REVIEW_STATUSES,
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolSourceType,
    ToolStatus,
    ToolTest,
    Visibility,
)
from app.registry.repositories.visibility import RUNNABLE_VERSION_STATUSES, ListQuery, Owner


def _tenant_is(column, tenant_id: Optional[int]):
    return column.is_(None) if tenant_id is None else column == tenant_id


def _usable_key(tenant_id: Optional[int]):
    """Keys a call for ``tenant_id`` may use (query joined with ToolServer):
    its own, the server's default, and the owner's when the server shares it."""
    shared = and_(ToolServer.share_key.is_(True), ToolCredential.tenant_id == ToolServer.tenant_id)
    return or_(_own_or_global(ToolCredential.tenant_id, tenant_id), shared)


def _key_preference(tenant_id: Optional[int]) -> list:
    """ORDER BY for the usable keys: the tenant's own first (when there is a
    tenant), then the server's default, then the owner's shared key."""
    order = [ToolCredential.tenant_id.is_not(None)]
    if tenant_id is not None:
        order.insert(0, ToolCredential.tenant_id.is_distinct_from(tenant_id))
    return order


def _own_or_global(column, tenant_id: Optional[int]):
    """Own tenant's rows plus global rows; global only when no tenant."""
    if tenant_id is None:
        return column.is_(None)
    return or_(column == tenant_id, column.is_(None))


def shared_tool_clause(tenant_id: Optional[int]):
    """Another tenant's tool the caller may see and bind: published, on an
    active public server."""
    clause = and_(
        ToolServer.visibility == Visibility.PUBLIC.value,
        ToolServer.status == ToolServerStatus.ACTIVE.value,
        Tool.status == ToolStatus.PUBLISHED.value,
        Tool.tenant_id.is_not(None),
    )
    if tenant_id is not None:
        clause = and_(clause, Tool.tenant_id != tenant_id)
    return clause


def _visible_tools(tenant_id: Optional[int], query: ListQuery):
    owner = query.owner
    if owner is Owner.EVERY:
        return Tool.tenant_id == query.tenant_id if query.tenant_id is not None else true()
    groups = []
    if owner in (Owner.MINE, Owner.ALL) and tenant_id is not None:
        groups.append(Tool.tenant_id == tenant_id)
    if owner in (Owner.SHARED, Owner.ALL):
        groups.append(Tool.tenant_id.is_(None))
        groups.append(shared_tool_clause(tenant_id))
    return or_(*groups) if groups else false()


class ToolRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, row) -> None:
        self._db.add(row)
        await self._db.flush()

    # ── servers ──

    async def get_server(self, server_id: UUID, *, for_update: bool = False) -> Optional[ToolServer]:
        stmt = select(ToolServer).where(ToolServer.id == server_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_server_by_name(self, tenant_id: Optional[int], name: str) -> Optional[ToolServer]:
        stmt = select(ToolServer).where(_tenant_is(ToolServer.tenant_id, tenant_id), ToolServer.name == name)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_servers_with_counts(
        self, tenant_id: Optional[int], fetch_limit: int
    ) -> List[Tuple[ToolServer, int, int, int]]:
        """The tenant's and global servers with (tools, published, draft) counts."""
        stmt = (
            select(
                ToolServer,
                func.count(Tool.id),
                func.count(Tool.id).filter(Tool.status == ToolStatus.PUBLISHED.value),
                func.count(Tool.id).filter(Tool.status.in_(TOOL_IN_REVIEW_STATUSES)),
            )
            .outerjoin(Tool, Tool.tool_server_id == ToolServer.id)
            .where(_own_or_global(ToolServer.tenant_id, tenant_id))
            .group_by(ToolServer.id)
            .order_by(ToolServer.name, ToolServer.id)
            .limit(fetch_limit)
        )
        return [tuple(row) for row in (await self._db.execute(stmt)).all()]

    async def list_active_servers(self) -> List[ToolServer]:
        """Active servers the drift check re-discovers. A custom_python server's
        script is stored with it, so it has no upstream to drift and is left out."""
        stmt = (
            select(ToolServer)
            .where(
                ToolServer.status == ToolServerStatus.ACTIVE.value,
                ToolServer.source_type != ToolSourceType.CUSTOM_PYTHON.value,
            )
            .order_by(ToolServer.id)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def has_published_tool(self, server_id: UUID) -> bool:
        stmt = select(
            select(Tool.id)
            .where(Tool.tool_server_id == server_id, Tool.status == ToolStatus.PUBLISHED.value)
            .exists()
        )
        return bool((await self._db.execute(stmt)).scalar())

    async def count_external_bindings(self, server_id: UUID, owner_tenant_id: Optional[int]) -> Tuple[int, int]:
        """(agent versions, tenants) of other tenants whose non-retired agent
        versions bind any tool of the server."""
        stmt = (
            select(func.count(func.distinct(AgentVersion.id)), func.count(func.distinct(Agent.tenant_id)))
            .select_from(AgentTool)
            .join(Tool, Tool.id == AgentTool.tool_id)
            .join(AgentVersion, AgentVersion.id == AgentTool.agent_version_id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(
                Tool.tool_server_id == server_id,
                AgentVersion.status != RegistryVersionStatus.RETIRED.value,
                Agent.tenant_id.is_distinct_from(owner_tenant_id),
            )
        )
        versions, tenants = (await self._db.execute(stmt)).one()
        return int(versions), int(tenants)

    async def active_agents_binding(self, tool_ids: Iterable[UUID]) -> List[Tuple[UUID, str, int, UUID]]:
        """(agent id, name, tenant, tool id) of each active agent whose runnable
        version binds one of the tools, by agent name."""
        ids = list(tool_ids)
        if not ids:
            return []
        stmt = (
            select(Agent.id, Agent.name, Agent.tenant_id, AgentTool.tool_id)
            .distinct()
            .select_from(AgentTool)
            .join(AgentVersion, AgentVersion.id == AgentTool.agent_version_id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(
                AgentTool.tool_id.in_(ids),
                AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES),
                Agent.status == AgentStatus.ACTIVE.value,
            )
            .order_by(Agent.name)
        )
        return [tuple(r) for r in (await self._db.execute(stmt)).all()]

    async def owner_public_agents(self, server_id: UUID, owner_tenant_id: int) -> List[str]:
        """Names of the owner's public agents whose runnable versions bind a
        tool of the server: other tenants run them with their own keys unless the server shares its key."""
        stmt = (
            select(Agent.name)
            .distinct()
            .select_from(AgentTool)
            .join(Tool, Tool.id == AgentTool.tool_id)
            .join(AgentVersion, AgentVersion.id == AgentTool.agent_version_id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(
                Tool.tool_server_id == server_id,
                AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES),
                Agent.tenant_id == owner_tenant_id,
                Agent.visibility == Visibility.PUBLIC.value,
            )
            .order_by(Agent.name)
        )
        return list((await self._db.execute(stmt)).scalars())

    # ── credentials ──

    async def get_credential(
        self, server_id: UUID, tenant_id: Optional[int], *, for_update: bool = False
    ) -> Optional[ToolCredential]:
        """The key stored for exactly this tenant (NULL: the default key)."""
        stmt = select(ToolCredential).where(
            ToolCredential.tool_server_id == server_id, _tenant_is(ToolCredential.tenant_id, tenant_id)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def credential_for(self, server_id: UUID, tenant_id: Optional[int]) -> Optional[ToolCredential]:
        """The key a call for ``tenant_id`` uses: the tenant's own, else the
        server's default, else the owner's when the server shares it."""
        stmt = (
            select(ToolCredential)
            .join(ToolServer, ToolServer.id == ToolCredential.tool_server_id)
            .where(ToolCredential.tool_server_id == server_id, _usable_key(tenant_id))
            .order_by(*_key_preference(tenant_id))
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def servers_with_key(self, server_ids: Iterable[UUID], tenant_id: Optional[int]) -> Set[UUID]:
        """Of ``server_ids``, those with a key a call for ``tenant_id`` can use
        (``credential_for`` is not None), in one query."""
        ids = set(server_ids)
        if not ids:
            return set()
        stmt = (
            select(ToolCredential.tool_server_id)
            .join(ToolServer, ToolServer.id == ToolCredential.tool_server_id)
            .where(ToolCredential.tool_server_id.in_(ids), _usable_key(tenant_id))
        )
        return set((await self._db.execute(stmt)).scalars())

    async def delete_credential(self, row: ToolCredential) -> None:
        await self._db.delete(row)
        await self._db.flush()

    # ── tools ──

    async def get_tool(self, tool_id: UUID, *, for_update: bool = False) -> Optional[Tool]:
        """``for_update`` re-reads the row under the lock, also when the session already holds it."""
        stmt = select(Tool).where(Tool.id == tool_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def tools_by_id(self, tool_ids: List[UUID]) -> Dict[UUID, Tuple[Tool, ToolServer]]:
        if not tool_ids:
            return {}
        stmt = (
            select(Tool, ToolServer)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(Tool.id.in_(tool_ids))
        )
        return {tool.id: (tool, server) for tool, server in (await self._db.execute(stmt)).all()}

    async def list_tools(self, server_id: UUID, *, for_update: bool = False) -> List[Tool]:
        stmt = select(Tool).where(Tool.tool_server_id == server_id).order_by(Tool.name)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._db.execute(stmt)).scalars().all())

    async def list_visible_tools(
        self, tenant_id: Optional[int], query: ListQuery, status: Optional[str] = None
    ) -> List[Tuple[Tool, ToolServer]]:
        """The tools ``query`` lists to the caller, with their server, by name."""
        stmt = (
            select(Tool, ToolServer)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(_visible_tools(tenant_id, query))
            .order_by(Tool.name, Tool.id)
            .limit(query.fetch_limit)
        )
        if status is not None:
            stmt = stmt.where(Tool.status == status)
        return [tuple(row) for row in (await self._db.execute(stmt)).all()]

    async def lock_tools(self, tool_ids: Iterable[UUID]) -> None:
        """FOR SHARE on the tools, re-read: a concurrent review, disable or
        refresh waits until this transaction ends, and one that committed first is seen."""
        ids = list(set(tool_ids))
        if ids:
            stmt = (
                select(Tool)
                .where(Tool.id.in_(ids))
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            await self._db.execute(stmt)

    # ── tests ──

    async def latest_test(self, tool_id: UUID) -> Optional[ToolTest]:
        stmt = select(ToolTest).where(ToolTest.tool_id == tool_id).order_by(ToolTest.tested_at.desc()).limit(1)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_passing_tests(self, tools: List[Tool], tenant_id: Optional[int]) -> Dict[UUID, ToolTest]:
        """For each tool, the newest passing test of its current definition that
        ``tenant_id`` ran: another tenant's test arguments are never reused."""
        if not tools:
            return {}
        pairs = [and_(ToolTest.tool_id == t.id, ToolTest.definition_hash == t.definition_hash) for t in tools]
        stmt = (
            select(ToolTest)
            .where(ToolTest.passed.is_(True), _tenant_is(ToolTest.tenant_id, tenant_id), or_(*pairs))
            .order_by(ToolTest.tool_id, ToolTest.tested_at.desc())
            .distinct(ToolTest.tool_id)
        )
        return {row.tool_id: row for row in (await self._db.execute(stmt)).scalars().all()}

    async def prune_tests(self, tool_id: UUID, keep: int, definition_hash: str) -> None:
        """Delete all but the newest ``keep`` test calls, keeping each tenant's newest
        pass of ``definition_hash`` too: latest_passing_tests reads it per tenant."""
        newest = select(ToolTest.id).where(ToolTest.tool_id == tool_id).order_by(ToolTest.tested_at.desc()).limit(keep)
        newest_pass = (
            select(ToolTest.id)
            .where(ToolTest.tool_id == tool_id, ToolTest.passed.is_(True), ToolTest.definition_hash == definition_hash)
            .order_by(ToolTest.tenant_id, ToolTest.tested_at.desc())
            .distinct(ToolTest.tenant_id)
        )
        await self._db.execute(
            delete(ToolTest).where(
                ToolTest.tool_id == tool_id, ToolTest.id.not_in(newest), ToolTest.id.not_in(newest_pass)
            )
        )

    async def list_tests(self, tool_id: UUID, limit: int) -> List[ToolTest]:
        stmt = select(ToolTest).where(ToolTest.tool_id == tool_id).order_by(ToolTest.tested_at.desc()).limit(limit)
        return list((await self._db.execute(stmt)).scalars().all())
