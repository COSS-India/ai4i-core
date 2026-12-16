"""Internal resolution for agent-runtime and tool-gateway.

Both lookups take the caller-asserted ``tenant_id`` and answer 404 when
the agent (or its tool) is not that tenant's, so a forged id from another
tenant reveals nothing. The tool lookup is the only place a credential
leaves platform-core in plaintext.
"""

from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import EntityNotFoundError
from app.models.agent_registry.tool import RegistryVersionStatus
from app.repositories.agent_registry.agent_repository import AgentRepository
from app.schemas.agent_registry.agent import (
    ResolvedAgent,
    ResolvedCredential,
    ResolvedServer,
    ResolvedSkill,
    ResolvedTool,
    ResolvedToolBinding,
)
from app.services.agent_registry.tool_service import credential_payload

_RUNNABLE = (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)


def _value(v):
    return getattr(v, "value", v)


async def resolve_agent(
    session: AsyncSession, agent_id: UUID, tenant_id: int, version: Optional[int]
) -> ResolvedAgent:
    """``version`` omitted → highest published version. An explicit version
    must be published or deprecated."""
    repo = AgentRepository(session)
    agent = await repo.get_agent(agent_id)
    if agent is None or agent.tenant_id != tenant_id:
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
    tool_versions = await repo.tool_versions_with_tools([b.tool_version_id for b in bindings])
    tools = []
    for b in bindings:
        tv, _tool = tool_versions[b.tool_version_id]
        tools.append(
            ResolvedTool(
                exposed_name=b.exposed_name,
                description=tv.description,
                input_schema=tv.input_schema,
                side_effect=_value(tv.side_effect),
            )
        )
    # Pinned versions are returned whatever their own status (a deprecated one
    # keeps working); a retired skill or version is left out, so retiring a
    # skill (ADMIN ``force``) takes it away from running agents too.
    skills = [
        ResolvedSkill(name=b.skill_name, description=sv.description, content=sv.content)
        for b, sv, skill in await repo.get_skill_bindings(row.id)
        if _value(skill.status) != "retired" and _value(sv.status) != "retired"
    ]
    capability = await repo.model_service_capability(row.model_service_id)
    model = capability[1] if capability else None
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
        supports_parallel_tool_calls=bool(model is not None and model.supports_parallel_tool_calls),
        tools=tools,
        skills=skills,
    )


async def resolve_bound_tool(
    session: AsyncSession, agent_version_id: UUID, exposed_name: str, tenant_id: int
) -> ResolvedToolBinding:
    """Everything the gateway needs for one call, statuses included: the
    gateway itself decides whether they allow the call."""
    repo = AgentRepository(session)
    not_found = EntityNotFoundError(f"Tool '{exposed_name}' bound to agent version {agent_version_id}")
    av = await repo.get_version_by_id(agent_version_id)
    if av is None:
        raise not_found
    agent = await repo.get_agent(av.agent_id)
    if agent is None or agent.tenant_id != tenant_id:
        raise not_found
    binding = await repo.get_binding(agent_version_id, exposed_name)
    if binding is None:
        raise not_found
    chain = await repo.bound_tool_chain(binding.tool_version_id)
    if chain is None:
        raise not_found
    tv, tool, server, cred = chain
    if tool.tenant_id not in (tenant_id, None):
        raise not_found

    credential = credential_payload(cred)
    return ResolvedToolBinding(
        agent_id=agent.id,
        agent_status=_value(agent.status),
        agent_version_status=_value(av.status),
        tool_version_id=tv.id,
        tool_id=tool.id,
        tool_status=_value(tool.status),
        tool_version_status=_value(tv.status),
        upstream_name=tv.upstream_name,
        input_schema=tv.input_schema,
        output_schema=tv.output_schema,
        http_binding=tv.http_binding,
        side_effect=_value(tv.side_effect),
        timeout_ms=tv.timeout_ms,
        max_output_bytes=tv.max_output_bytes,
        approval_mode=_value(binding.approval_mode),
        arg_constraints=binding.arg_constraints,
        server=ResolvedServer(
            id=server.id,
            status=_value(server.status),
            source_type=_value(server.source_type),
            endpoint_url=server.endpoint_url,
            protocol_version=server.protocol_version,
        ),
        credential=ResolvedCredential(**credential) if credential else None,
    )
