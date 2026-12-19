"""Repository for tool_credentials, tool_servers, tools and tool_versions.

Writes only flush; the calling service owns the transaction. A published
tool version is never edited here: ``publish_version`` accepts a draft only
(the DB trigger enforces the same rule underneath).
"""

from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_registry.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolStatus,
    ToolVersion,
)
from app.models.model_management.model import Model
from app.repositories.agent_registry.errors import version_immutable


def _visible_to(column, tenant_id: Optional[int]):
    """Own tenant's rows plus global rows; global only when no tenant."""
    if tenant_id is None:
        return column.is_(None)
    return or_(column == tenant_id, column.is_(None))


class ToolRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, row) -> None:
        self._db.add(row)
        await self._db.flush()

    # ── credentials ──

    async def get_credential(self, credential_id: UUID) -> Optional[ToolCredential]:
        return await self._db.get(ToolCredential, credential_id)

    # ── servers ──

    async def get_server(self, server_id: UUID, *, for_update: bool = False) -> Optional[ToolServer]:
        stmt = select(ToolServer).where(ToolServer.id == server_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_server_by_name(self, tenant_id: Optional[int], name: str) -> Optional[ToolServer]:
        tenant_match = ToolServer.tenant_id.is_(None) if tenant_id is None else ToolServer.tenant_id == tenant_id
        stmt = select(ToolServer).where(tenant_match, ToolServer.name == name)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_servers_with_counts(self, tenant_id: Optional[int]) -> List[Tuple[ToolServer, int, int]]:
        """Visible servers with (tool count, blocked tool count), one query."""
        stmt = (
            select(
                ToolServer,
                func.count(Tool.id),
                func.count(Tool.id).filter(Tool.status == ToolStatus.BLOCKED.value),
            )
            .outerjoin(Tool, Tool.tool_server_id == ToolServer.id)
            .where(_visible_to(ToolServer.tenant_id, tenant_id))
            .group_by(ToolServer.id)
            .order_by(ToolServer.name, ToolServer.id)
        )
        return [(server, tools, blocked) for server, tools, blocked in (await self._db.execute(stmt)).all()]

    async def list_active_servers(self) -> List[ToolServer]:
        """Active servers of every tenant, plus global ones."""
        stmt = (
            select(ToolServer)
            .where(ToolServer.status == ToolServerStatus.ACTIVE.value)
            .order_by(ToolServer.id)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    # ── tools ──

    async def get_tool(self, tool_id: UUID, *, for_update: bool = False) -> Optional[Tool]:
        stmt = select(Tool).where(Tool.id == tool_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_tools(self, server_id: UUID) -> List[Tool]:
        stmt = select(Tool).where(Tool.tool_server_id == server_id).order_by(Tool.name)
        return list((await self._db.execute(stmt)).scalars().all())

    async def set_tool_status(self, tool: Tool, status: str, actor: Optional[str]) -> None:
        tool.status = status
        tool.updated_by = actor
        await self._db.flush()

    # ── versions ──

    async def list_versions(self, tool_id: UUID) -> List[ToolVersion]:
        stmt = select(ToolVersion).where(ToolVersion.tool_id == tool_id).order_by(ToolVersion.version)
        return list((await self._db.execute(stmt)).scalars().all())

    async def versions_by_tool(self, tool_ids: List[UUID]) -> Dict[UUID, List[ToolVersion]]:
        out: Dict[UUID, List[ToolVersion]] = {tid: [] for tid in tool_ids}
        if not tool_ids:
            return out
        stmt = select(ToolVersion).where(ToolVersion.tool_id.in_(tool_ids)).order_by(ToolVersion.version)
        for row in (await self._db.execute(stmt)).scalars().all():
            out[row.tool_id].append(row)
        return out

    async def list_versions_with_tools(
        self, tenant_id: Optional[int], status: Optional[str]
    ) -> List[Tuple[ToolVersion, Tool, ToolServer]]:
        """Visible tool versions (own tenant + global) with their tool and
        server, optionally of one status, in one query."""
        stmt = (
            select(ToolVersion, Tool, ToolServer)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(_visible_to(Tool.tenant_id, tenant_id))
            .order_by(ToolServer.name, Tool.name, ToolVersion.version.desc())
        )
        if status is not None:
            stmt = stmt.where(ToolVersion.status == status)
        return [tuple(row) for row in (await self._db.execute(stmt)).all()]

    async def get_version(self, tool_id: UUID, version: int, *, for_update: bool = False) -> Optional[ToolVersion]:
        stmt = select(ToolVersion).where(ToolVersion.tool_id == tool_id, ToolVersion.version == version)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_version_number(self, tool_id: UUID) -> int:
        stmt = select(ToolVersion.version).where(ToolVersion.tool_id == tool_id).order_by(
            ToolVersion.version.desc()
        ).limit(1)
        return (await self._db.execute(stmt)).scalar_one_or_none() or 0

    async def publish_version(self, row: ToolVersion, actor: Optional[str]) -> None:
        if row.status != RegistryVersionStatus.DRAFT.value:
            raise version_immutable("Tool version", row.version, row.status)
        row.status = RegistryVersionStatus.PUBLISHED.value
        row.published_at = datetime.now(timezone.utc)
        row.published_by = actor
        row.updated_by = actor
        await self._db.flush()

    # ── mm_models tool capability ──

    async def set_model_tool_capability(
        self,
        model_id: str,
        supports_tools: bool,
        supports_parallel_tool_calls: bool,
        tool_call_parser: Optional[str],
        actor: Optional[str],
    ) -> int:
        result = await self._db.execute(
            update(Model)
            .where(Model.model_id == model_id)
            .values(
                supports_tools=supports_tools,
                supports_parallel_tool_calls=supports_parallel_tool_calls,
                tool_call_parser=tool_call_parser,
                updated_by=actor,
            )
        )
        return result.rowcount
