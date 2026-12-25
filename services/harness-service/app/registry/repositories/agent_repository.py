"""Repository for agents, agent_versions, agent_tools, agent_skills and
agent_version_tests, plus the model-service capability read from model
management's tables (mm_services, mm_models) in the same database.

Writes only flush; the calling service owns the transaction. Version
content and bindings change only while the version is a draft (the DB
triggers enforce the same rule underneath).
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import delete, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.registry.models.agent import Agent, AgentStatus, AgentTool, AgentVersion, AgentVersionTest
from app.registry.models.skill import AgentSkill, Skill, SkillVersion
from app.registry.models.tool import RegistryVersionStatus
from app.registry.repositories.errors import version_immutable
from app.registry.repositories.visibility import (
    OPEN_VERSION_STATUSES,
    ListQuery,
    VisibleRows,
    has_version_in,
    runnable_exists,
    visible_filter,
)

# Agents are never platform-global.
_VISIBLE_AGENTS = VisibleRows(
    model=Agent,
    runnable=runnable_exists(AgentVersion, "agent_id", Agent.id),
    usable=Agent.status == AgentStatus.ACTIVE.value,
    has_global=False,
)

# A non-deleted model service and its model's tool capability (model management).
_MODEL_SERVICE_CAPABILITY = text(
    """
    SELECT s.is_published, m.supports_tools, m.supports_parallel_tool_calls
    FROM mm_services s
    LEFT JOIN mm_models m ON m.model_id = s.model_id AND m.version = s.model_version
    WHERE s.service_id = :service_id AND s.deleted_at IS NULL
    """
)


@dataclass(frozen=True)
class ModelServiceInfo:
    is_published: bool
    supports_tools: bool
    supports_parallel_tool_calls: bool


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

    async def list_agents_with_latest_published(
        self, tenant_id: Optional[int], query: ListQuery
    ) -> List[Tuple[Agent, Optional[int], Optional[str]]]:
        """The agents ``query`` lists to the caller, by name, each with its
        highest published version number and that version's model_service_id
        (None when unpublished), in one query."""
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
            .where(visible_filter(_VISIBLE_AGENTS, tenant_id, query))
            .order_by(Agent.name, Agent.id)
            .limit(query.fetch_limit)
        )
        return [(agent, version, service_id) for agent, version, service_id in (await self._db.execute(stmt)).all()]

    async def has_runnable_version(self, agent_id: UUID) -> bool:
        return await has_version_in(self._db, AgentVersion, AgentVersion.agent_id, agent_id)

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
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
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

    async def reopen(self, row: AgentVersion, actor: Optional[str]) -> None:
        """review_failed → draft, so it can be edited; the old review is cleared."""
        if row.status == RegistryVersionStatus.REVIEW_FAILED.value:
            row.status = RegistryVersionStatus.DRAFT.value
            row.review_comment = None
            row.reviewed_by = None
            row.reviewed_at = None
            row.updated_by = actor
            await self._db.flush()

    async def update_draft(
        self, row: AgentVersion, *, spec: Dict[str, Any], model_service_id: str, actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        row.spec = spec
        row.model_service_id = model_service_id
        row.updated_by = actor
        await self._db.flush()

    async def publish_version(
        self, row: AgentVersion, spec_hash: str, comment: Optional[str], actor: Optional[str]
    ) -> None:
        """The approving review."""
        _assert_draft(row)
        now = datetime.now(timezone.utc)
        row.status = RegistryVersionStatus.PUBLISHED.value
        row.spec_hash = spec_hash
        row.review_comment = comment
        row.reviewed_by = actor
        row.reviewed_at = now
        row.published_at = now
        row.published_by = actor
        row.updated_by = actor
        await self._db.flush()

    async def reject_version(self, row: AgentVersion, comment: str, actor: Optional[str]) -> None:
        if row.status not in OPEN_VERSION_STATUSES:
            raise version_immutable("Agent version", row.version, row.status)
        row.status = RegistryVersionStatus.REVIEW_FAILED.value
        row.review_comment = comment
        row.reviewed_by = actor
        row.reviewed_at = datetime.now(timezone.utc)
        row.updated_by = actor
        await self._db.flush()

    # ── tools ──

    async def get_bindings(self, agent_version_id: UUID) -> List[AgentTool]:
        stmt = (
            select(AgentTool)
            .where(AgentTool.agent_version_id == agent_version_id)
            .order_by(AgentTool.exposed_name)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def replace_bindings(
        self, row: AgentVersion, bindings: List[Dict[str, Any]], actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        await self._db.execute(delete(AgentTool).where(AgentTool.agent_version_id == row.id))
        for b in bindings:
            self._db.add(AgentTool(agent_version_id=row.id, created_by=actor, updated_by=actor, **b))
        await self._db.flush()

    async def get_binding(self, agent_version_id: UUID, exposed_name: str) -> Optional[AgentTool]:
        return await self._db.get(AgentTool, (agent_version_id, exposed_name))

    # ── skills ──

    async def get_skill_bindings(
        self, agent_version_id: UUID, *, lock_skills: bool = False
    ) -> List[Tuple[AgentSkill, SkillVersion, Skill]]:
        """The version's skills with their skill version and skill, by skill name.

        ``lock_skills`` takes FOR SHARE on the skill rows until the transaction
        ends: a concurrent retire (FOR UPDATE) then waits, and counts this agent
        version once it commits. The skills are re-read, so a retire that
        committed first is seen."""
        stmt = (
            select(AgentSkill, SkillVersion, Skill)
            .join(SkillVersion, SkillVersion.id == AgentSkill.skill_version_id)
            .join(Skill, Skill.id == SkillVersion.skill_id)
            .where(AgentSkill.agent_version_id == agent_version_id)
            .order_by(AgentSkill.skill_name)
        )
        if lock_skills:
            stmt = stmt.with_for_update(read=True, of=Skill).execution_options(populate_existing=True)
        return [tuple(r) for r in (await self._db.execute(stmt)).all()]

    async def replace_skill_bindings(
        self, row: AgentVersion, bindings: List[Dict[str, Any]], actor: Optional[str]
    ) -> None:
        _assert_draft(row)
        await self._db.execute(delete(AgentSkill).where(AgentSkill.agent_version_id == row.id))
        for b in bindings:
            self._db.add(AgentSkill(agent_version_id=row.id, created_by=actor, updated_by=actor, **b))
        await self._db.flush()

    # ── tests ──

    async def latest_test(self, agent_version_id: UUID) -> Optional[AgentVersionTest]:
        stmt = (
            select(AgentVersionTest)
            .where(AgentVersionTest.agent_version_id == agent_version_id)
            .order_by(AgentVersionTest.tested_at.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def prune_tests(self, agent_version_id: UUID, keep: int) -> None:
        """Delete all but the newest ``keep`` tests (publish reads the newest only)."""
        newest = (
            select(AgentVersionTest.id)
            .where(AgentVersionTest.agent_version_id == agent_version_id)
            .order_by(AgentVersionTest.tested_at.desc())
            .limit(keep)
        )
        await self._db.execute(
            delete(AgentVersionTest).where(
                AgentVersionTest.agent_version_id == agent_version_id, AgentVersionTest.id.not_in(newest)
            )
        )

    async def list_tests(self, agent_version_id: UUID, limit: int) -> List[AgentVersionTest]:
        stmt = (
            select(AgentVersionTest)
            .where(AgentVersionTest.agent_version_id == agent_version_id)
            .order_by(AgentVersionTest.tested_at.desc())
            .limit(limit)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    # ── model management ──

    async def model_service_capability(self, service_id: str) -> Optional[ModelServiceInfo]:
        """None when the service doesn't exist (or is deleted)."""
        row = (await self._db.execute(_MODEL_SERVICE_CAPABILITY, {"service_id": service_id})).first()
        if row is None:
            return None
        return ModelServiceInfo(
            is_published=bool(row.is_published),
            supports_tools=bool(row.supports_tools),
            supports_parallel_tool_calls=bool(row.supports_parallel_tool_calls),
        )
