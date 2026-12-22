"""Resolution for the harness runtime and tool gateway.

Both lookups take the run's ``tenant_id``.
- The agent must be that tenant's or public; anything else is 404, so a
  forged id from another tenant reveals nothing.
- A public agent is a service its owner offers: it runs with the owner's
  tools for whichever tenant runs it. A bound tool must still be usable
  by the owner: its own, global, or on another tenant's public server.
- The API key is always the run's tenant's own, or the server's default.
  Another tenant's key is never used.
- An agent runs only when every bound tool is published, on an active
  server, still shared, and has a key when its server takes one.
  ``unavailable_tools`` names the ones that aren't; the run start refuses
  the run (AGENT_TOOL_UNAVAILABLE), so a reviewed agent never runs with
  part of its tools.
"""

from typing import List, Optional, Tuple
from uuid import UUID

from ai4i_core.exceptions import AppError, EntityNotFoundError
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.core import error_codes as ec
from app.gateway.schemas import Binding
from app.registry.models.tool import RegistryVersionStatus, Tool, ToolServer, ToolServerStatus, ToolStatus
from app.registry.repositories.agent_repository import AgentRepository
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.schemas.agent import ResolvedAgent, ResolvedSkill, ResolvedTool
from app.registry.services.scope import is_public
from app.registry.services.call_targets import call_target

_RUNNABLE = (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)


def _value(v):
    return getattr(v, "value", v)


def _runs_for(agent, tenant_id: int) -> bool:
    return agent.tenant_id == tenant_id or is_public(agent.visibility)


def tool_shared_with_owner(tool: Tool, server: ToolServer, owner_tenant_id: int) -> bool:
    """A tool the agent's owner may use: its own, global, or on a public server."""
    return tool.tenant_id is None or tool.tenant_id == owner_tenant_id or is_public(server.visibility)


def key_not_shareable(tool: Tool, server: ToolServer) -> bool:
    """The tool takes an API key on a tenant's private server: other tenants
    can't store a key for it, so a public agent can't use it for them."""
    return bool(server.config.get("auth_header")) and tool.tenant_id is not None and not is_public(server.visibility)


def tool_problem(
    tool: Tool, server: ToolServer, owner_tenant_id: int, has_key: bool
) -> Optional[Tuple[str, str]]:
    """(error code, reason) when a run can't call the tool now; None when it can."""
    if not tool_shared_with_owner(tool, server, owner_tenant_id):
        return ec.TOOL_NOT_SHARED, "is no longer shared by its owner"
    if _value(tool.status) != ToolStatus.PUBLISHED.value:
        return ec.TOOL_NOT_PUBLISHED, f"is {_value(tool.status)}"
    if _value(server.status) != ToolServerStatus.ACTIVE.value:
        return ec.TOOL_SUSPENDED, f"is on a {_value(server.status)} server"
    if server.config.get("auth_header") and not has_key:
        return ec.TOOL_CREDENTIAL_MISSING, "needs an API key your institution has not set"
    return None


async def resolve_agent(
    session: AsyncSession, agent_id: UUID, tenant_id: int, version: Optional[int]
) -> ResolvedAgent:
    """``version`` omitted → highest published version. An explicit version
    must be published or deprecated."""
    repo = AgentRepository(session)
    tools_repo = ToolRepository(session)
    agent = await repo.get_agent(agent_id)
    if agent is None or not _runs_for(agent, tenant_id):
        raise EntityNotFoundError(f"Agent {agent_id}")
    if version is None:
        row = await repo.latest_published_version(agent_id)
    else:
        row = await repo.get_version(agent_id, version)
        if row is not None and row.status not in _RUNNABLE:
            row = None
    if row is None:
        raise EntityNotFoundError(f"Published version of agent {agent_id}")

    bindings = await repo.get_bindings(row.id)
    found = await tools_repo.tools_by_id([b.tool_id for b in bindings])
    keyed = await tools_repo.servers_with_key({server.id for _tool, server in found.values()}, tenant_id)
    tools: List[ResolvedTool] = []
    unavailable: List[str] = []
    for b in bindings:
        tool, server = found[b.tool_id]
        has_key = server.id in keyed
        problem = tool_problem(tool, server, agent.tenant_id, has_key)
        if problem is not None:
            unavailable.append(f"'{b.exposed_name}' {problem[1]}")
            continue
        tools.append(
            ResolvedTool(
                exposed_name=b.exposed_name,
                description=tool.description,
                input_schema=tool.input_schema,
                side_effect=_value(tool.side_effect),
            )
        )
    # Pinned versions are returned whatever their own status (a deprecated one
    # keeps working); a retired skill or version is left out, so retiring a
    # skill (ADMIN ``force``) takes it away from running agents too, and so is
    # a skill its owner no longer shares.
    skills = [
        ResolvedSkill(name=b.skill_name, description=sv.description, content=sv.content)
        for b, sv, skill in await repo.get_skill_bindings(row.id)
        if _value(skill.status) != "retired"
        and _value(sv.status) != "retired"
        and (skill.tenant_id in (None, agent.tenant_id) or is_public(skill.visibility))
    ]
    capability = await repo.model_service_capability(row.model_service_id)
    return ResolvedAgent(
        agent_id=agent.id,
        tenant_id=agent.tenant_id,
        name=agent.name,
        status=_value(agent.status),
        agent_version_id=row.id,
        version=row.version,
        spec=row.spec,
        spec_hash=row.spec_hash,
        model_service_id=row.model_service_id,
        supports_parallel_tool_calls=bool(capability and capability.supports_parallel_tool_calls),
        tools=tools,
        unavailable_tools=unavailable,
        skills=skills,
    )


async def resolve_bound_tool(
    session: AsyncSession, agent_version_id: UUID, exposed_name: str, tenant_id: int
) -> Binding:
    """Everything the gateway needs for one call, statuses included: the
    gateway itself decides whether they allow the call."""
    repo = AgentRepository(session)
    tools_repo = ToolRepository(session)
    not_found = EntityNotFoundError(f"Tool '{exposed_name}' bound to agent version {agent_version_id}")
    av = await repo.get_version_by_id(agent_version_id)
    if av is None:
        raise not_found
    agent = await repo.get_agent(av.agent_id)
    if agent is None or not _runs_for(agent, tenant_id):
        raise not_found
    binding = await repo.get_binding(agent_version_id, exposed_name)
    if binding is None:
        raise not_found
    tool, server = (await tools_repo.tools_by_id([binding.tool_id]))[binding.tool_id]
    if not tool_shared_with_owner(tool, server, agent.tenant_id):
        raise AppError(
            f"Tool '{exposed_name}' is no longer shared with this institution.",
            code="TOOL_NOT_SHARED",
            status_code=403,
        )
    target = call_target(tool, server, await tools_repo.credential_for(server.id, tenant_id))
    return Binding(
        **target.model_dump(),
        agent_id=str(agent.id),
        agent_status=_value(agent.status),
        agent_version_status=_value(av.status),
    )
