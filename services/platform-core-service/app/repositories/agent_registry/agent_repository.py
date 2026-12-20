"""Repository for agents, agent_versions, agent_tool_bindings and
agent_skill_bindings, plus the lookups agent publish and internal resolution
need (bound tool versions, model service capability).

Writes only flush; the calling service owns the transaction. Version
content and bindings change only while the version is a draft
(``update_draft``/``replace_bindings``/``publish_version`` check it; the DB
triggers enforce the same rule underneath).
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import delete, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_registry.agent import Agent, AgentStatus, AgentToolBinding, AgentVersion
from app.models.agent_registry.skill import AgentSkillBinding, Skill, SkillVersion
from app.models.agent_registry.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolVersion,
)
from app.models.model_management.model import Model
from app.models.model_management.service import Service
from app.repositories.agent_registry.errors import version_immutable
from app.repositories.agent_registry.visibility import (
    RUNNABLE_VERSION_STATUSES,
    PageQuery,
    VisibleRows,
    has_version_in,
    runnable_exists,
    visible_page_ids,
)

# Agents are never platform-global.
_VISIBLE_AGENTS = VisibleRows(
    model=Agent,
    runnable=runnable_exists(AgentVersion, AgentVersion.agent_id, Agent.id),
    usable=Agent.status == AgentStatus.ACTIVE.value,
    has_global=False,
)


def _assert_draft(row: AgentVersion) -> None:
    if row.status != RegistryVersionStatus.DRAFT.value:
        raise version_immutable("Agent version", row.version, row.status)


class AgentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, row) -> None:
        self._db.add(row)
        await self._db.flush()

    # ── agents ──

    async def get_agent(
        self, agent_id: UUID, *, for_update: bool = False, for_share: bool = False
    ) -> Optional[Agent]:
        """``for_share``: a concurrent visibility or status change (FOR UPDATE)
        waits for this transaction, or has committed and is seen."""
        stmt = select(Agent).where(Agent.id == agent_id)
        if for_update:
            stmt = stmt.with_for_update()
        elif for_share:
            stmt = stmt.with_for_update(read=True)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_agent_by_name(self, tenant_id: int, name: str) -> Optional[Agent]:
        stmt = select(Agent).where(Agent.tenant_id == tenant_id, Agent.name == name)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def page_agent_ids(self, tenant_id: Optional[int], page: PageQuery) -> Tuple[List[Tuple[UUID, str]], bool]:
        return await visible_page_ids(self._db, _VISIBLE_AGENTS, tenant_id, page)

    async def agents_with_latest_published(
        self, agent_ids: List[UUID]
    ) -> List[Tuple[Agent, Optional[int], Optional[str]]]:
        """The agents, each with its highest published version number and
        that version's model_service_id (None when unpublished), in one query."""
        if not agent_ids:
            return []
        latest = (
            select(AgentVersion.version, AgentVersion.model_service_id)
            .where(
                AgentVersion.agent_id == Agent.id,
                AgentVersion.status == RegistryVersionStatus.PUBLISHED.value,
            )
            .order_by(AgentVersion.version.desc())
            .limit(1)
            .lateral()
        )
        stmt = (
            select(Agent, latest.c.version, latest.c.model_service_id)
            .outerjoin(latest, true())
            .where(Agent.id.in_(agent_ids))
        )
        return [(agent, version, service_id) for agent, version, service_id in (await self._db.execute(stmt)).all()]

    async def has_runnable_version(self, agent_id: UUID) -> bool:
        return await has_version_in(self._db, AgentVersion, AgentVersion.agent_id, agent_id)

    async def credentialed_tool_names(self, agent_version_ids: List[UUID]) -> List[str]:
        """Exposed names of the bound tenant tools, across these agent versions,
        whose server holds a stored credential. Global tools are left out: a
        global credential is the platform's and serves every tenant."""
        if not agent_version_ids:
            return []
        stmt = (
            select(AgentToolBinding.exposed_name)
            .join(ToolVersion, ToolVersion.id == AgentToolBinding.tool_version_id)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .where(
                AgentToolBinding.agent_version_id.in_(agent_version_ids),
                ToolServer.credential_id.is_not(None),
                Tool.tenant_id.is_not(None),
            )
            .distinct()
            .order_by(AgentToolBinding.exposed_name)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def runnable_version_ids(self, agent_id: UUID) -> List[UUID]:
        stmt = select(AgentVersion.id).where(
            AgentVersion.agent_id == agent_id, AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def set_agent_visibility(self, agent: Agent, visibility: str, actor: Optional[str]) -> None:
        agent.visibility = visibility
        agent.updated_by = actor
        await self._db.flush()

    async def set_agent_status(self, agent: Agent, status: str, actor: Optional[str]) -> None:
        agent.status = status
        agent.updated_by = actor
        await self._db.flush()

    # ── versions ──

    async def list_versions(self, agent_id: UUID) -> List[AgentVersion]:
        stmt = select(AgentVersion).where(AgentVersion.agent_id == agent_id).order_by(AgentVersion.version)
        return list((await self._db.execute(stmt)).scalars().all())

    async def get_version(self, agent_id: UUID, version: int, *, for_update: bool = False) -> Optional[AgentVersion]:
        stmt = select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.version == version)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_version_by_id(self, agent_version_id: UUID) -> Optional[AgentVersion]:
        return await self._db.get(AgentVersion, agent_version_id)

    async def latest_published_version(self, agent_id: UUID) -> Optional[AgentVersion]:
        stmt = (
            select(AgentVersion)
            .where(
                AgentVersion.agent_id == agent_id,
                AgentVersion.status == RegistryVersionStatus.PUBLISHED.value,
            )
            .order_by(AgentVersion.version.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_version_number(self, agent_id: UUID) -> int:
        stmt = (
            select(AgentVersion.version)
            .where(AgentVersion.agent_id == agent_id)
            .order_by(AgentVersion.version.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none() or 0

    async def update_draft(
        self, row: AgentVersion, *, spec: Dict[str, Any], model_service_id: str, actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        row.spec = spec
        row.model_service_id = model_service_id
        row.updated_by = actor
        await self._db.flush()

    async def publish_version(self, row: AgentVersion, spec_hash: str, actor: Optional[str]) -> None:
        _assert_draft(row)
        row.status = RegistryVersionStatus.PUBLISHED.value
        row.spec_hash = spec_hash
        row.published_at = datetime.now(timezone.utc)
        row.published_by = actor
        row.updated_by = actor
        await self._db.flush()

    # ── bindings ──

    async def get_bindings(self, agent_version_id: UUID) -> List[AgentToolBinding]:
        stmt = (
            select(AgentToolBinding)
            .where(AgentToolBinding.agent_version_id == agent_version_id)
            .order_by(AgentToolBinding.exposed_name)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def replace_bindings(
        self, row: AgentVersion, bindings: List[Dict[str, Any]], actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        await self._db.execute(delete(AgentToolBinding).where(AgentToolBinding.agent_version_id == row.id))
        for b in bindings:
            self._db.add(AgentToolBinding(agent_version_id=row.id, created_by=actor, updated_by=actor, **b))
        await self._db.flush()

    async def get_binding(self, agent_version_id: UUID, exposed_name: str) -> Optional[AgentToolBinding]:
        return await self._db.get(AgentToolBinding, (agent_version_id, exposed_name))

    # ── skill bindings ──

    async def get_skill_bindings(
        self, agent_version_id: UUID, *, lock_skills: bool = False
    ) -> List[Tuple[AgentSkillBinding, SkillVersion, Skill]]:
        """The version's skill bindings with their skill version and skill, by skill name.

        ``lock_skills`` takes FOR SHARE on the skill rows until the transaction
        ends: a concurrent retire (FOR UPDATE) then waits, and counts this agent
        version once it commits. The skills are re-read, so a retire that
        committed first is seen."""
        stmt = (
            select(AgentSkillBinding, SkillVersion, Skill)
            .join(SkillVersion, SkillVersion.id == AgentSkillBinding.skill_version_id)
            .join(Skill, Skill.id == SkillVersion.skill_id)
            .where(AgentSkillBinding.agent_version_id == agent_version_id)
            .order_by(AgentSkillBinding.skill_name)
        )
        if lock_skills:
            stmt = stmt.with_for_update(read=True, of=Skill).execution_options(populate_existing=True)
        return [tuple(r) for r in (await self._db.execute(stmt)).all()]

    async def replace_skill_bindings(
        self, row: AgentVersion, bindings: List[Dict[str, Any]], actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        await self._db.execute(delete(AgentSkillBinding).where(AgentSkillBinding.agent_version_id == row.id))
        for b in bindings:
            self._db.add(AgentSkillBinding(agent_version_id=row.id, created_by=actor, updated_by=actor, **b))
        await self._db.flush()

    # ── lookups across the registry ──

    async def tool_versions_with_tools(self, tool_version_ids: List[UUID]) -> Dict[UUID, Tuple[ToolVersion, Tool]]:
        if not tool_version_ids:
            return {}
        stmt = (
            select(ToolVersion, Tool)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .where(ToolVersion.id.in_(tool_version_ids))
        )
        return {tv.id: (tv, tool) for tv, tool in (await self._db.execute(stmt)).all()}

    async def bound_tool_chain(
        self, tool_version_id: UUID
    ) -> Optional[Tuple[ToolVersion, Tool, ToolServer, Optional[ToolCredential]]]:
        stmt = (
            select(ToolVersion, Tool, ToolServer, ToolCredential)
            .join(Tool, Tool.id == ToolVersion.tool_id)
            .join(ToolServer, ToolServer.id == Tool.tool_server_id)
            .outerjoin(ToolCredential, ToolCredential.id == ToolServer.credential_id)
            .where(ToolVersion.id == tool_version_id)
        )
        row = (await self._db.execute(stmt)).first()
        return tuple(row) if row is not None else None

    async def model_service_capability(self, service_id: str) -> Optional[Tuple[Service, Optional[Model]]]:
        """The (non-deleted) service and the mm_models row for its
        (model_id, model_version); None when the service doesn't exist."""
        stmt = (
            select(Service, Model)
            .outerjoin(Model, (Model.model_id == Service.model_id) & (Model.version == Service.model_version))
            .where(Service.service_id == service_id, Service.deleted_at.is_(None))
        )
        row = (await self._db.execute(stmt)).first()
        return tuple(row) if row is not None else None
