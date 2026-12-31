"""Test-only HTTP view of the registry's resolve functions, so the resolution
tests can assert on status codes and response bodies. The harness itself calls
these functions in process (clients.py, gateway/services/registry_client.py)."""

from typing import Optional
from uuid import UUID

from ai4i_core.bootstrap.database import get_db
from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.schemas import Binding
from app.registry.schemas.agent import ResolvedAgent
from app.registry.services import resolve

router = APIRouter()


@router.get("/agents/{agent_id}/resolved")
async def internal_resolve_agent(
    agent_id: UUID,
    tenant_id: int = Query(...),
    version: Optional[int] = Query(None, gt=0, le=2_147_483_647),
    session: AsyncSession = Depends(get_db),
) -> ResolvedAgent:
    return await resolve.resolve_agent(session, agent_id, tenant_id, version)


@router.get("/agent-versions/{agent_version_id}/tools/{exposed_name}")
async def internal_resolve_bound_tool(
    agent_version_id: UUID,
    exposed_name: str = Path(..., max_length=64),
    tenant_id: int = Query(...),
    session: AsyncSession = Depends(get_db),
) -> Binding:
    return await resolve.resolve_bound_tool(session, agent_version_id, exposed_name, tenant_id)
