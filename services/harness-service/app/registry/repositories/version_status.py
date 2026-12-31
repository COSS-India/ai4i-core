"""Lifecycle steps after publish for agent and skill versions:
published → deprecated → retired, one step at a time (the
``registry_published_immutable`` trigger allows the same steps only)."""

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ai4i_core.exceptions import AppError
from app.registry.models.agent import AgentVersion
from app.registry.models.skill import SkillVersion
from app.registry.models.tool import RegistryVersionStatus

# target status → the status a version must have to step into it
PREVIOUS_STATUS = {
    RegistryVersionStatus.DEPRECATED.value: RegistryVersionStatus.PUBLISHED.value,
    RegistryVersionStatus.RETIRED.value: RegistryVersionStatus.DEPRECATED.value,
}


async def step_version_status(
    db: AsyncSession, entity: str, row: AgentVersion | SkillVersion, target: str, actor: Optional[str]
) -> None:
    """Move ``row`` to ``target``; 409 unless it is in the one status that
    precedes ``target``."""
    current = getattr(row.status, "value", row.status)
    required = PREVIOUS_STATUS[target]
    if current != required:
        raise AppError(
            f"{entity} {row.version} is {current}; only a {required} version can become {target}.",
            code="INVALID_STATUS_TRANSITION",
            status_code=409,
        )
    row.status = target
    row.updated_by = actor
    await db.flush()
