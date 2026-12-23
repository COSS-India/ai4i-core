"""Repository for tool_servers, tool_credentials, tools, tool_versions and
tool_tests. Writes only flush; the calling service owns the transaction.
"""

from typing import Dict, Iterable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import and_, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.registry.models.agent import Agent, AgentTool, AgentVersion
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
)
from app.registry.repositories.visibility import OPEN_VERSION_STATUSES, RUNNABLE_VERSION_STATUSES, ListQuery, Owner


def _tenant_is(column, tenant_id: Optional[int]):
    return column.is_(None) if tenant_id is None else column == tenant_id


def _usable_key(tenant_id: Optional[int]):
    """Keys a call for ``tenant_id`` may use (query joined with ToolServer):
    its own, the server's default, and the owner's when the server shares it."""
    shared = and_(ToolServer.share_key.is_(True), ToolCredential.tenant_id == ToolServer.tenant_id)
    return or_(_own_or_global(ToolCredential.tenant_id, tenant_id), shared)


def _own_or_global(column, tenant_id: Optional[int]):
    """Own tenant's rows plus global rows; global only when no tenant."""
    if tenant_id is None:
        return column.is_(None)
    return or_(column == tenant_id, column.is_(None))


PUBLISHED = RegistryVersionStatus.PUBLISHED.value
def has_version_in(statuses):
    """The Tool row has a version in one of ``statuses``."""
    return (
        select(ToolVersion.id)
        .where(ToolVersion.tool_id == Tool.id, ToolVersion.status.in_(statuses))
        .exists()
    )


def shared_tool_clause(tenant_id: Optional[int]):
    """Another tenant's tool the caller may see and bind: with a published
    version, on an active public server."""
    clause = and_(
        ToolServer.visibility == Visibility.PUBLIC.value,
        ToolServer.status == ToolServerStatus.ACTIVE.value,
        has_version_in((PUBLISHED,)),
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

    async def flush(self) -> None:
        await self._db.flush()

    # ── servers ──

    async def get_server(
        self, server_id: UUID, *, for_update: bool = False, for_share: bool = False
    ) -> Optional[ToolServer]:
        stmt = select(ToolServer).where(ToolServer.id == server_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        elif for_share:
            stmt = stmt.with_for_update(read=True)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_server_by_name(self, tenant_id: Optional[int], name: str) -> Optional[ToolServer]:
        stmt = select(ToolServer).where(_tenant_is(ToolServer.tenant_id, tenant_id), ToolServer.name == name)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_servers_with_counts(
        self, tenant_id: Optional[int], fetch_limit: int
    ) -> List[Tuple[ToolServer, int, int, int]]:
        """The tenant's and global servers with counts of tools, tools with a
        published version and tools with a version in review."""
        flags = (
            select(
                ToolVersion.tool_id,
                func.bool_or(ToolVersion.status == PUBLISHED).label("published"),
                func.bool_or(ToolVersion.status.in_(OPEN_VERSION_STATUSES)).label("in_review"),
            )
            .group_by(ToolVersion.tool_id)
            .subquery()
        )
        stmt = (
            select(
                ToolServer,
                func.count(Tool.id),
                func.count(Tool.id).filter(flags.c.published.is_(True)),
                func.count(Tool.id).filter(flags.c.in_review.is_(True)),
            )
            .outerjoin(Tool, Tool.tool_server_id == ToolServer.id)
            .outerjoin(flags, flags.c.tool_id == Tool.id)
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
            select(Tool.id).where(Tool.tool_server_id == server_id, has_version_in((PUBLISHED,))).exists()
        )
        return bool((await self._db.execute(stmt)).scalar())

    async def count_external_bindings(self, server_id: UUID, owner_tenant_id: Optional[int]) -> Tuple[int, int]:
        """(agent versions, tenants) of other tenants whose non-retired agent
        versions bind any tool of the server."""
        stmt = (
            select(func.count(func.distinct(AgentVersion.id)), func.count(func.distinct(Agent.tenant_id)))
            .select_from(AgentTool)
            .join(ToolVersion, ToolVersion.id == AgentTool.tool_version_id)
            .join(Tool, Tool.id == ToolVersion.tool_id)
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

    async def owner_public_agents(self, server_id: UUID, owner_tenant_id: int) -> List[str]:
        """Names of the owner's public agents whose runnable versions bind a
        tool of the server: other tenants run them with their own keys unless the server shares its key."""
        stmt = (
            select(Agent.name)
            .distinct()
            .select_from(AgentTool)
            .join(ToolVersion, ToolVersion.id == AgentTool.tool_version_id)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .join(AgentVersion, AgentVersion.id == AgentTool.agent_version_id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(
                Tool.tool_server_id == server_id,
                AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES),
                Agent.tenant_id == owner_tenant_id,
                Agent.visibility == "public",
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
            .order_by(
                ToolCredential.tenant_id.is_distinct_from(tenant_id) if tenant_id is not None else true(),
                ToolCredential.tenant_id.is_not(None),
            )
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
        """The tools ``query`` lists to the caller, with their server, by name;
        ``status``: only tools with a version in that status."""
        stmt = (
            select(Tool, ToolServer)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(_visible_tools(tenant_id, query))
            .order_by(Tool.name, Tool.id)
            .limit(query.fetch_limit)
        )
        if status is not None:
            # Another tenant's tool shows only its published versions: the filter sees no others.
            sees_all = true() if query.owner is Owner.EVERY else _own_or_global(Tool.tenant_id, tenant_id)
            stmt = stmt.where(
                or_(
                    and_(sees_all, has_version_in((status,))),
                    and_(~sees_all, true() if status == PUBLISHED else false()),
                )
            )
        return [tuple(row) for row in (await self._db.execute(stmt)).all()]

    # ── versions ──

    async def get_version(self, tool_id: UUID, version: int, *, for_update: bool = False) -> Optional[ToolVersion]:
        stmt = select(ToolVersion).where(ToolVersion.tool_id == tool_id, ToolVersion.version == version)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_versions(self, tool_id: UUID, *, for_update: bool = False) -> List[ToolVersion]:
        """Newest first."""
        stmt = select(ToolVersion).where(ToolVersion.tool_id == tool_id).order_by(ToolVersion.version.desc())
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._db.execute(stmt)).scalars().all())

    async def versions_of(self, tool_ids: Iterable[UUID]) -> Dict[UUID, List[ToolVersion]]:
        """Each tool's versions, newest first."""
        ids = list(set(tool_ids))
        if not ids:
            return {}
        stmt = (
            select(ToolVersion)
            .where(ToolVersion.tool_id.in_(ids))
            .order_by(ToolVersion.tool_id, ToolVersion.version.desc())
        )
        out: Dict[UUID, List[ToolVersion]] = {i: [] for i in ids}
        for v in (await self._db.execute(stmt)).scalars().all():
            out[v.tool_id].append(v)
        return out

    async def versions_by_id(self, version_ids: Iterable[UUID]) -> Dict[UUID, Tuple[ToolVersion, Tool, ToolServer]]:
        ids = list(set(version_ids))
        if not ids:
            return {}
        stmt = (
            select(ToolVersion, Tool, ToolServer)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(ToolVersion.id.in_(ids))
        )
        return {v.id: (v, t, s) for v, t, s in (await self._db.execute(stmt)).all()}

    async def latest_published(self, tool_ids: Iterable[UUID]) -> Dict[UUID, ToolVersion]:
        """Each tool's newest published version, for tools that have one."""
        ids = list(set(tool_ids))
        if not ids:
            return {}
        stmt = (
            select(ToolVersion)
            .where(ToolVersion.tool_id.in_(ids), ToolVersion.status == PUBLISHED)
            .order_by(ToolVersion.tool_id, ToolVersion.version.desc())
            .distinct(ToolVersion.tool_id)
        )
        return {v.tool_id: v for v in (await self._db.execute(stmt)).scalars().all()}

    async def lock_versions(self, version_ids: Iterable[UUID]) -> None:
        """FOR SHARE on the versions, re-read: a concurrent status change waits
        until this transaction ends, and one that committed first is seen."""
        ids = list(set(version_ids))
        if ids:
            stmt = (
                select(ToolVersion)
                .where(ToolVersion.id.in_(ids))
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            await self._db.execute(stmt)

    async def count_runnable_agent_versions(self, version_id: UUID) -> int:
        """Published or deprecated agent versions pinned to the tool version."""
        stmt = (
            select(func.count(func.distinct(AgentTool.agent_version_id)))
            .join(AgentVersion, AgentVersion.id == AgentTool.agent_version_id)
            .where(AgentTool.tool_version_id == version_id, AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES))
        )
        return int((await self._db.execute(stmt)).scalar_one())

    # ── tests ──

    async def latest_test(self, version_id: UUID) -> Optional[ToolTest]:
        stmt = (
            select(ToolTest)
            .where(ToolTest.tool_version_id == version_id)
            .order_by(ToolTest.tested_at.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_passing_tests(self, versions: List[ToolVersion], tenant_id: Optional[int]) -> Dict[UUID, ToolTest]:
        """For each version, the newest passing test of its current definition
        that ``tenant_id`` ran: another tenant's test arguments are never reused."""
        if not versions:
            return {}
        pairs = [
            and_(ToolTest.tool_version_id == v.id, ToolTest.definition_hash == v.definition_hash) for v in versions
        ]
        stmt = (
            select(ToolTest)
            .where(ToolTest.passed.is_(True), _tenant_is(ToolTest.tenant_id, tenant_id), or_(*pairs))
            .order_by(ToolTest.tool_version_id, ToolTest.tested_at.desc())
            .distinct(ToolTest.tool_version_id)
        )
        return {row.tool_version_id: row for row in (await self._db.execute(stmt)).scalars().all()}

    async def list_tests(self, version_id: UUID, limit: int) -> List[ToolTest]:
        stmt = (
            select(ToolTest)
            .where(ToolTest.tool_version_id == version_id)
            .order_by(ToolTest.tested_at.desc())
            .limit(limit)
        )
        return list((await self._db.execute(stmt)).scalars().all())
