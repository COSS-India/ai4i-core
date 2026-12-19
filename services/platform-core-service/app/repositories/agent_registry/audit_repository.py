"""Append-only writer for registry_audit."""

from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_registry.agent import RegistryAudit


class RegistryAuditRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def record(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        tenant_id: Optional[int],
        action: str,
        actor: Optional[str],
        before: Optional[Dict[str, Any]] = None,
        after: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._db.add(
            RegistryAudit(
                entity_type=entity_type,
                entity_id=entity_id,
                tenant_id=tenant_id,
                action=action,
                actor=actor,
                before=before,
                after=after,
            )
        )
        await self._db.flush()
