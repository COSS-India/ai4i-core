"""Agent registry: agents, draft versions, publish, deprecate and retire.

Agents are always tenant-scoped; an agent of another tenant is 404. A
draft's bindings may name only tool versions the agent's tenant can see
(its own or global), checked when the draft is written and again at
publish (publish_validation.py). Each function owns its transaction and
commits once.
"""

from typing import List, Optional
from uuid import UUID

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, ValidationError
from app.models.agent_registry.agent import Agent, AgentStatus, AgentVersion, RegistryAuditAction
from app.models.agent_registry.tool import RegistryVersionStatus
from app.repositories.agent_registry.agent_repository import AgentRepository
from app.repositories.agent_registry.audit_repository import RegistryAuditRepository
from app.repositories.agent_registry.version_status import step_version_status
from app.services.agent_registry.auth_client import set_agent_revoked
from app.schemas.agent_registry.agent import (
    AgentCreate,
    AgentCreatedData,
    AgentDetail,
    AgentItem,
    AgentListItem,
    AgentStatusUpdate,
    AgentVersionBody,
    AgentVersionCreate,
    AgentVersionItem,
    AgentVersionSummary,
    BindingIn,
    BindingItem,
)
from app.services.agent_registry.hashing import binding_row, spec_hash
from app.services.agent_registry.publish_validation import (
    BoundTool,
    ModelServiceInfo,
    validate_agent_publish,
)
from app.services.agent_registry.scope import (
    CallerScope,
    ensure_visible,
    owning_tenant,
    require_read,
    require_write,
)

_STATUS_ACTION = {
    AgentStatus.ACTIVE.value: RegistryAuditAction.ACTIVATE.value,
    AgentStatus.SUSPENDED.value: RegistryAuditAction.SUSPEND.value,
    AgentStatus.RETIRED.value: RegistryAuditAction.RETIRE.value,
}


def _value(v):
    return getattr(v, "value", v)


async def _visible_agent(repo: AgentRepository, scope: CallerScope, agent_id: UUID, *, for_update=False) -> Agent:
    agent = await repo.get_agent(agent_id, for_update=for_update)
    if agent is None:
        raise EntityNotFoundError(f"Agent {agent_id}")
    # Agents are never global: a NULL caller tenant sees none.
    if scope.tenant_id is None:
        raise EntityNotFoundError(f"Agent {agent_id}")
    ensure_visible(scope, agent.tenant_id, f"Agent {agent_id}")
    return agent


def _writable_agent_status(agent: Agent) -> None:
    if agent.status == AgentStatus.RETIRED.value:
        raise AppError(f"Agent {agent.id} is retired.", code="AGENT_RETIRED", status_code=409)


async def _version_or_404(repo: AgentRepository, agent_id: UUID, version: int, *, for_update=False) -> AgentVersion:
    row = await repo.get_version(agent_id, version, for_update=for_update)
    if row is None:
        raise EntityNotFoundError(f"Agent {agent_id} version {version}")
    return row


async def _version_item(repo: AgentRepository, row: AgentVersion) -> AgentVersionItem:
    bindings = await repo.get_bindings(row.id)
    return AgentVersionItem(
        **AgentVersionSummary.model_validate(row).model_dump(),
        agent_id=row.agent_id,
        spec=row.spec,
        model_service_id=row.model_service_id,
        published_by=row.published_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        bindings=[BindingItem.model_validate(b) for b in bindings],
    )


async def _check_bindings_visible(repo: AgentRepository, tenant_id: int, bindings: List[BindingIn]) -> None:
    """Every bound tool version exists and is the tenant's own or global;
    anything else is 404, so a draft can't probe another tenant's ids."""
    found = await repo.tool_versions_with_tools([b.tool_version_id for b in bindings])
    for b in bindings:
        pair = found.get(b.tool_version_id)
        if pair is None or pair[1].tenant_id not in (tenant_id, None):
            raise EntityNotFoundError(f"Tool version {b.tool_version_id}")


def _binding_values(bindings: List[BindingIn]) -> List[dict]:
    return [
        {
            "tool_version_id": b.tool_version_id,
            "exposed_name": b.exposed_name,
            "approval_mode": b.approval_mode,
            "arg_constraints": b.arg_constraints,
        }
        for b in bindings
    ]


# ── agents ──


async def list_agents(session: AsyncSession, scope: CallerScope) -> List[AgentListItem]:
    require_read(scope)
    if scope.tenant_id is None:
        return []
    rows = await AgentRepository(session).list_agents_with_latest_published(scope.tenant_id)
    return [
        AgentListItem(
            **AgentItem.model_validate(agent).model_dump(),
            latest_published_version=version,
            model_service_id=service_id,
        )
        for agent, version, service_id in rows
    ]


async def get_agent(session: AsyncSession, scope: CallerScope, agent_id: UUID) -> AgentDetail:
    require_read(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    versions = await repo.list_versions(agent_id)
    return AgentDetail(
        **AgentItem.model_validate(agent).model_dump(),
        versions=[AgentVersionSummary.model_validate(v) for v in versions],
    )


async def create_agent(session: AsyncSession, scope: CallerScope, body: AgentCreate) -> AgentCreatedData:
    """Agent plus version 1 as a draft."""
    require_write(scope)
    tenant_id = owning_tenant(scope, False)
    repo = AgentRepository(session)
    if await repo.get_agent_by_name(tenant_id, body.name) is not None:
        raise DuplicateEntityError(f"Agent '{body.name}'")
    await _check_bindings_visible(repo, tenant_id, body.bindings)

    actor = scope.user_id
    agent = Agent(tenant_id=tenant_id, name=body.name, status=AgentStatus.ACTIVE.value, created_by=actor, updated_by=actor)
    try:
        await repo.add(agent)
        version = AgentVersion(
            agent_id=agent.id,
            version=1,
            spec=body.spec.model_dump(),
            model_service_id=body.model_service_id,
            status=RegistryVersionStatus.DRAFT.value,
            created_by=actor,
            updated_by=actor,
        )
        await repo.add(version)
        await repo.replace_bindings(version, _binding_values(body.bindings), actor)
        await RegistryAuditRepository(session).record(
            entity_type="agent",
            entity_id=agent.id,
            tenant_id=tenant_id,
            action=RegistryAuditAction.CREATE.value,
            actor=actor,
            after={"name": body.name},
        )
        data = AgentCreatedData(agent=AgentItem.model_validate(agent), version=await _version_item(repo, version))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "uq_agents_tenant_name" in str(exc.orig):
            raise DuplicateEntityError(f"Agent '{body.name}'")
        raise
    return data


async def update_agent_status(
    session: AsyncSession,
    scope: CallerScope,
    agent_id: UUID,
    body: AgentStatusUpdate,
    http_client: httpx.AsyncClient,
) -> AgentItem:
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id, for_update=True)
    _writable_agent_status(agent)
    before = _value(agent.status)
    if body.status != before:
        await repo.set_agent_status(agent, body.status, scope.user_id)
        await RegistryAuditRepository(session).record(
            entity_type="agent",
            entity_id=agent.id,
            tenant_id=agent.tenant_id,
            action=_STATUS_ACTION[body.status],
            actor=scope.user_id,
            before={"status": before},
            after={"status": body.status},
        )
    # Applied on every PATCH, changed or not, and before commit: if auth-service
    # can't apply it the status change rolls back, and repeating the same PATCH
    # repairs a revoke marker left out of step by an earlier failed commit.
    await set_agent_revoked(http_client, agent.id, revoked=body.status != AgentStatus.ACTIVE.value)
    item = AgentItem.model_validate(agent)
    await session.commit()
    return item


# ── versions ──


async def get_agent_version(session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int) -> AgentVersionItem:
    require_read(scope)
    repo = AgentRepository(session)
    await _visible_agent(repo, scope, agent_id)
    return await _version_item(repo, await _version_or_404(repo, agent_id, version))


async def update_agent_version(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int, body: AgentVersionBody
) -> AgentVersionItem:
    """Replace a draft's spec, model service and bindings; 409 for any
    other status."""
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    await _check_bindings_visible(repo, agent.tenant_id, body.bindings)
    await repo.update_draft(row, spec=body.spec.model_dump(), model_service_id=body.model_service_id, actor=scope.user_id)
    await repo.replace_bindings(row, _binding_values(body.bindings), scope.user_id)
    item = await _version_item(repo, row)
    await session.commit()
    return item


async def create_agent_version(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, body: AgentVersionCreate
) -> AgentVersionItem:
    """New draft (latest + 1) copied from ``from_version``."""
    require_write(scope)
    repo = AgentRepository(session)
    # The agent row lock serialises version numbering.
    agent = await _visible_agent(repo, scope, agent_id, for_update=True)
    _writable_agent_status(agent)
    source = await _version_or_404(repo, agent_id, body.from_version)
    source_bindings = await repo.get_bindings(source.id)

    actor = scope.user_id
    row = AgentVersion(
        agent_id=agent_id,
        version=await repo.latest_version_number(agent_id) + 1,
        spec=source.spec,
        model_service_id=source.model_service_id,
        status=RegistryVersionStatus.DRAFT.value,
        created_by=actor,
        updated_by=actor,
    )
    await repo.add(row)
    await repo.replace_bindings(
        row,
        [
            {
                "tool_version_id": b.tool_version_id,
                "exposed_name": b.exposed_name,
                "approval_mode": _value(b.approval_mode),
                "arg_constraints": b.arg_constraints,
            }
            for b in source_bindings
        ],
        actor,
    )
    await RegistryAuditRepository(session).record(
        entity_type="agent_version",
        entity_id=row.id,
        tenant_id=agent.tenant_id,
        action=RegistryAuditAction.CREATE.value,
        actor=actor,
        after={"version": row.version, "from_version": body.from_version},
    )
    item = await _version_item(repo, row)
    await session.commit()
    return item


async def _model_service_info(repo: AgentRepository, service_id: str) -> Optional[ModelServiceInfo]:
    found = await repo.model_service_capability(service_id)
    if found is None:
        return None
    service, model = found
    return ModelServiceInfo(
        is_published=bool(service.is_published),
        supports_tools=bool(model is not None and model.supports_tools),
        supports_parallel_tool_calls=bool(model is not None and model.supports_parallel_tool_calls),
    )


async def publish_agent_version(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int
) -> AgentVersionItem:
    """Validate (publish_validation.py), set spec_hash and freeze the draft."""
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    if row.status != RegistryVersionStatus.DRAFT.value:
        raise AppError(
            f"Agent version {version} is {_value(row.status)}; only draft versions can be published.",
            code="VERSION_IMMUTABLE",
            status_code=409,
        )

    bindings = await repo.get_bindings(row.id)
    tools = await repo.tool_versions_with_tools([b.tool_version_id for b in bindings])
    bound = []
    for b in bindings:
        pair = tools.get(b.tool_version_id)
        if pair is None:
            bound.append(BoundTool(b.exposed_name, b.tool_version_id, _value(b.approval_mode), found=False))
            continue
        tv, tool = pair
        bound.append(
            BoundTool(
                exposed_name=b.exposed_name,
                tool_version_id=b.tool_version_id,
                approval_mode=_value(b.approval_mode),
                found=True,
                tool_tenant_id=tool.tenant_id,
                version_status=_value(tv.status),
                tool_status=_value(tool.status),
                side_effect=_value(tv.side_effect),
            )
        )
    problems = validate_agent_publish(
        agent_tenant_id=agent.tenant_id,
        model_service_id=row.model_service_id,
        service=await _model_service_info(repo, row.model_service_id),
        spec=row.spec,
        bindings=bound,
    )
    if problems:
        raise ValidationError(
            message=" ".join(p.message for p in problems),
            code=problems[0].code,
            errors=[p.as_dict() for p in problems],
        )

    rows = [binding_row(b.exposed_name, b.tool_version_id, _value(b.approval_mode), b.arg_constraints) for b in bindings]
    digest = spec_hash(row.spec, row.model_service_id, rows)
    actor = scope.user_id
    await repo.publish_version(row, digest, actor)
    await RegistryAuditRepository(session).record(
        entity_type="agent_version",
        entity_id=row.id,
        tenant_id=agent.tenant_id,
        action=RegistryAuditAction.PUBLISH.value,
        actor=actor,
        after={"version": version, "spec_hash": digest, "bindings": rows},
    )
    item = await _version_item(repo, row)
    await session.commit()
    return item


_STATUS_STEP_ACTION = {
    RegistryVersionStatus.DEPRECATED.value: RegistryAuditAction.DEPRECATE.value,
    RegistryVersionStatus.RETIRED.value: RegistryAuditAction.RETIRE.value,
}


async def step_agent_version_status(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int, target: str
) -> AgentVersionItem:
    """published → deprecated, or deprecated → retired. A deprecated version
    still runs when asked for by number; a retired one doesn't run."""
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    before = _value(row.status)
    await step_version_status(session, "Agent version", row, target, scope.user_id)
    await RegistryAuditRepository(session).record(
        entity_type="agent_version",
        entity_id=row.id,
        tenant_id=agent.tenant_id,
        action=_STATUS_STEP_ACTION[target],
        actor=scope.user_id,
        before={"status": before},
        after={"status": target, "version": version},
    )
    item = await _version_item(repo, row)
    await session.commit()
    return item
