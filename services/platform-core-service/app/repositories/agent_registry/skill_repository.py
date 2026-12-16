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

from app.models.agent_registry.agent import AgentVersion
from app.models.agent_registry.skill import AgentSkillBinding, Skill, SkillStatus, SkillVersion
from app.models.agent_registry.tool import RegistryVersionStatus
from app.repositories.agent_registry.errors import version_immutable
from app.repositories.agent_registry.tool_repository import _visible_to

# Agent versions that can still run: published, and deprecated ones (a run
# that names a deprecated version still starts).
_RUNNABLE_AGENT_STATUSES = (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)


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

    async def list_skills(self, tenant_id: Optional[int], status: Optional[str]) -> List[Skill]:
        """Visible skills (own tenant + global), optionally of one status."""
        stmt = select(Skill).where(_visible_to(Skill.tenant_id, tenant_id)).order_by(Skill.name, Skill.id)
        if status is not None:
            stmt = stmt.where(Skill.status == status)
        return list((await self._db.execute(stmt)).scalars().all())

    async def set_skill_status(self, skill: Skill, status: str, actor: Optional[str]) -> None:
        skill.status = status
        skill.updated_by = actor
        await self._db.flush()

    async def count_live_agent_bindings(self, skill_id: UUID) -> int:
        """Published or deprecated agent versions bound to any version of the skill."""
        stmt = (
            select(func.count(func.distinct(AgentVersion.id)))
            .select_from(AgentSkillBinding)
            .join(SkillVersion, SkillVersion.id == AgentSkillBinding.skill_version_id)
            .join(AgentVersion, AgentVersion.id == AgentSkillBinding.agent_version_id)
            .where(SkillVersion.skill_id == skill_id, AgentVersion.status.in_(_RUNNABLE_AGENT_STATUSES))
        )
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
