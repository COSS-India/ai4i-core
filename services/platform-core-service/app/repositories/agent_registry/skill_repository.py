"""Repository for skills and skill_versions.

Writes only flush; the calling service owns the transaction. A published
skill version is never edited here: ``publish_version`` accepts a draft only
(the DB trigger enforces the same rule underneath).
"""

from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models.agent_registry.agent import Agent, AgentVersion
from app.models.agent_registry.skill import AgentSkillBinding, Skill, SkillStatus, SkillVersion
from app.models.agent_registry.tool import RegistryVersionStatus
from app.repositories.agent_registry.errors import version_immutable
from app.repositories.agent_registry.visibility import (
    RUNNABLE_VERSION_STATUSES,
    PageQuery,
    VisibleRows,
    has_version_in,
    runnable_exists,
    visible_page_ids,
)

_SKILL_RUNNABLE = runnable_exists(SkillVersion, SkillVersion.skill_id, Skill.id)


class SkillRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, row) -> None:
        self._db.add(row)
        await self._db.flush()

    # ── skills ──

    async def get_skill(self, skill_id: UUID, *, for_update: bool = False) -> Optional[Skill]:
        stmt = select(Skill).where(Skill.id == skill_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_skill_by_name(self, tenant_id: Optional[int], name: str) -> Optional[Skill]:
        """The active skill of that name; a retired one has given its name up."""
        tenant_match = Skill.tenant_id.is_(None) if tenant_id is None else Skill.tenant_id == tenant_id
        stmt = select(Skill).where(tenant_match, Skill.name == name, Skill.status == SkillStatus.ACTIVE.value)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def page_skill_ids(
        self, tenant_id: Optional[int], page: PageQuery, status: Optional[str]
    ) -> Tuple[List[Tuple[UUID, str]], bool]:
        extra = (Skill.status == status,) if status is not None else ()
        rows = VisibleRows(
            model=Skill, runnable=_SKILL_RUNNABLE, usable=Skill.status == SkillStatus.ACTIVE.value, extra=extra
        )
        return await visible_page_ids(self._db, rows, tenant_id, page)

    async def skills_by_ids(self, skill_ids: List[UUID]) -> List[Skill]:
        if not skill_ids:
            return []
        return list((await self._db.execute(select(Skill).where(Skill.id.in_(skill_ids)))).scalars().all())

    async def has_runnable_version(self, skill_id: UUID) -> bool:
        return await has_version_in(self._db, SkillVersion, SkillVersion.skill_id, skill_id)

    async def count_external_bindings(self, skill_id: UUID, owner_tenant_id: Optional[int]) -> Tuple[int, int]:
        """(agent versions, tenants) of other tenants whose non-retired agent
        versions bind any version of the skill."""
        stmt = (
            select(func.count(func.distinct(AgentVersion.id)), func.count(func.distinct(Agent.tenant_id)))
            .select_from(AgentSkillBinding)
            .join(SkillVersion, SkillVersion.id == AgentSkillBinding.skill_version_id)
            .join(AgentVersion, AgentVersion.id == AgentSkillBinding.agent_version_id)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(
                SkillVersion.skill_id == skill_id,
                AgentVersion.status != RegistryVersionStatus.RETIRED.value,
                Agent.tenant_id.is_distinct_from(owner_tenant_id),
            )
        )
        versions, tenants = (await self._db.execute(stmt)).one()
        return int(versions), int(tenants)

    async def set_skill_visibility(self, skill: Skill, visibility: str, actor: Optional[str]) -> None:
        skill.visibility = visibility
        skill.updated_by = actor
        await self._db.flush()

    async def set_skill_status(self, skill: Skill, status: str, actor: Optional[str]) -> None:
        skill.status = status
        skill.updated_by = actor
        await self._db.flush()

    async def count_live_agent_bindings(self, skill_id: UUID, agent_tenant_id: Optional[int] = None) -> int:
        """Published or deprecated agent versions bound to any version of the
        skill; only that tenant's agents when ``agent_tenant_id`` is given."""
        stmt = (
            select(func.count(func.distinct(AgentVersion.id)))
            .select_from(AgentSkillBinding)
            .join(SkillVersion, SkillVersion.id == AgentSkillBinding.skill_version_id)
            .join(AgentVersion, AgentVersion.id == AgentSkillBinding.agent_version_id)
            .where(SkillVersion.skill_id == skill_id, AgentVersion.status.in_(RUNNABLE_VERSION_STATUSES))
        )
        if agent_tenant_id is not None:
            stmt = stmt.join(Agent, Agent.id == AgentVersion.agent_id).where(Agent.tenant_id == agent_tenant_id)
        return int((await self._db.execute(stmt)).scalar_one())

    # ── versions ──

    async def list_version_rows(self, skill_id: UUID) -> List[Tuple[SkillVersion, int]]:
        """Every version with its content size in bytes, oldest first. The
        content itself is not read: its attribute must not be touched."""
        stmt = (
            select(SkillVersion, func.octet_length(SkillVersion.content))
            .options(defer(SkillVersion.content))
            .where(SkillVersion.skill_id == skill_id)
            .order_by(SkillVersion.version)
        )
        return [(row, int(size)) for row, size in (await self._db.execute(stmt)).all()]

    async def version_summaries(self, skill_ids: List[UUID]) -> Dict[UUID, List[tuple]]:
        """(version, status, description) of every version, per skill, without
        the content."""
        out: Dict[UUID, List[tuple]] = {sid: [] for sid in skill_ids}
        if not skill_ids:
            return out
        stmt = (
            select(SkillVersion.skill_id, SkillVersion.version, SkillVersion.status, SkillVersion.description)
            .where(SkillVersion.skill_id.in_(skill_ids))
            .order_by(SkillVersion.version)
        )
        for skill_id, version, status, description in (await self._db.execute(stmt)).all():
            out[skill_id].append((version, getattr(status, "value", status), description))
        return out

    async def get_version(self, skill_id: UUID, version: int, *, for_update: bool = False) -> Optional[SkillVersion]:
        stmt = select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.version == version)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_version(self, skill_id: UUID) -> Optional[SkillVersion]:
        stmt = (
            select(SkillVersion)
            .where(SkillVersion.skill_id == skill_id)
            .order_by(SkillVersion.version.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_published_version(self, skill_id: UUID) -> Optional[SkillVersion]:
        stmt = (
            select(SkillVersion)
            .where(
                SkillVersion.skill_id == skill_id,
                SkillVersion.status == RegistryVersionStatus.PUBLISHED.value,
            )
            .order_by(SkillVersion.version.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_version_number(self, skill_id: UUID) -> int:
        stmt = (
            select(SkillVersion.version)
            .where(SkillVersion.skill_id == skill_id)
            .order_by(SkillVersion.version.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none() or 0

    async def publish_version(self, row: SkillVersion, actor: Optional[str]) -> None:
        if row.status != RegistryVersionStatus.DRAFT.value:
            raise version_immutable("Skill version", row.version, row.status)
        row.status = RegistryVersionStatus.PUBLISHED.value
        row.published_at = datetime.now(timezone.utc)
        row.published_by = actor
        row.updated_by = actor
        await self._db.flush()
