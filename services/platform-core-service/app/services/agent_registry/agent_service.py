"""Agent registry: agents, draft versions, publish, deprecate, retire and
visibility.

Agents are always tenant-scoped. Another tenant's agent is 404, except that
reads see its public agents (published and deprecated versions, without the
instructions); every write is the owner's. A draft's tool bindings and skills
may name versions the agent's tenant can see: its own, global ones, and the
published versions of other tenants' public tools and skills. That is
checked when the draft is written and again at publish (publish_validation.py).
A skill bound without a version follows the skill's latest published version
until publish pins it. Each function owns its transaction and commits once.
"""

from typing import List, Optional
from uuid import UUID

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, ValidationError
from app.models.agent_registry.agent import Agent, AgentStatus, AgentVersion, RegistryAuditAction
from app.models.agent_registry.tool import RegistryVersionStatus, Visibility
from app.repositories.agent_registry.agent_repository import AgentRepository
from app.repositories.agent_registry.visibility import RUNNABLE_VERSION_STATUSES, PageQuery, order_like
from app.repositories.agent_registry.audit_repository import RegistryAuditRepository
from app.repositories.agent_registry.skill_repository import SkillRepository
from app.repositories.agent_registry.version_status import step_version_status
from app.services.agent_registry.auth_client import set_agent_revoked
from app.schemas.agent_registry.agent import (
    AgentCreate,
    AgentCreatedData,
    AgentDetail,
    AgentItem,
    AgentListData,
    AgentListItem,
    AgentStatusUpdate,
    AgentVersionBody,
    AgentVersionCreate,
    AgentVersionItem,
    AgentVersionSummary,
    BindingIn,
    BindingItem,
    SkillBindingIn,
    SkillBindingItem,
)
from app.schemas.agent_registry.sharing import VisibilityData, VisibilityUpdate
from app.services.agent_registry import sharing
from app.services.agent_registry.hashing import binding_row, skill_binding_row, spec_hash
from app.services.agent_registry.publish_validation import (
    BoundSkill,
    BoundTool,
    ModelServiceInfo,
    validate_agent_publish,
)
from app.services.agent_registry.paging import next_cursor
from app.services.agent_registry.scope import (
    CallerScope,
    ensure_visible,
    is_owned,
    is_public,
    owning_tenant,
    require_list_access,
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


def _status(row) -> str:
    return _value(row.status)


async def _visible_agent(
    repo: AgentRepository, scope: CallerScope, agent_id: UUID, *, for_update=False, for_share=False, shared=False
) -> Agent:
    """The agent if the caller may see it. ``shared`` (reads only) also admits
    any agent for ADMIN, and another tenant's active public agent that has a
    published or deprecated version, as the lists do."""
    agent = await repo.get_agent(agent_id, for_update=for_update, for_share=for_share)
    if agent is None:
        raise EntityNotFoundError(f"Agent {agent_id}")
    # Agents are never global: a NULL caller tenant sees only public ones.
    if scope.tenant_id is None and not shared:
        raise EntityNotFoundError(f"Agent {agent_id}")
    visible_shared = shared and (
        scope.is_admin
        or (
            is_public(agent.visibility)
            and agent.status == AgentStatus.ACTIVE.value
            and await repo.has_runnable_version(agent.id)
        )
    )
    ensure_visible(scope, agent.tenant_id, f"Agent {agent_id}", shared=visible_shared)
    return agent


def _writable_agent_status(agent: Agent) -> None:
    if agent.status == AgentStatus.RETIRED.value:
        raise AppError(f"Agent {agent.id} is retired.", code="AGENT_RETIRED", status_code=409)


async def _version_or_404(repo: AgentRepository, agent_id: UUID, version: int, *, for_update=False) -> AgentVersion:
    row = await repo.get_version(agent_id, version, for_update=for_update)
    if row is None:
        raise EntityNotFoundError(f"Agent {agent_id} version {version}")
    return row


async def _version_item(
    session: AsyncSession, repo: AgentRepository, row: AgentVersion, *, full: bool = True
) -> AgentVersionItem:
    """``full`` False (another tenant's public agent) leaves out the spec and
    what identifies or configures the owner's tools and skills: their names only."""
    bindings = await repo.get_bindings(row.id)
    skills = []
    skills_repo = SkillRepository(session)
    for b, sv, skill in await repo.get_skill_bindings(row.id):
        # A pin_latest binding follows the skill's latest published version, as publish does.
        if b.pin_latest:
            sv = await skills_repo.latest_published_version(skill.id) or sv
        skills.append((b, sv, skill))
    return AgentVersionItem(
        **AgentVersionSummary.model_validate(row).model_dump(),
        agent_id=row.agent_id,
        spec=row.spec if full else None,
        model_service_id=row.model_service_id,
        published_by=row.published_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        bindings=[
            BindingItem.model_validate(b)
            if full
            else BindingItem(exposed_name=b.exposed_name, approval_mode=_value(b.approval_mode))
            for b in bindings
        ],
        skills=[
            SkillBindingItem(
                skill_id=skill.id if full else None,
                skill_version_id=sv.id if full else None,
                name=b.skill_name,
                version=sv.version,
                pin_latest=b.pin_latest,
            )
            for b, sv, skill in skills
        ],
    )


def _bindable_tool_version(tenant_id: int, tool_version, tool) -> bool:
    """The tenant's own or a global tool's version, or a published or
    deprecated version of another tenant's public tool."""
    if tool.tenant_id in (tenant_id, None):
        return True
    return is_public(tool.visibility) and _status(tool_version) in RUNNABLE_VERSION_STATUSES


async def _check_bindings_visible(repo: AgentRepository, tenant_id: int, bindings: List[BindingIn]) -> None:
    """Every bound tool version exists and is bindable by the tenant (above);
    anything else is 404, so a draft can't probe another tenant's private ids."""
    found = await repo.tool_versions_with_tools([b.tool_version_id for b in bindings])
    for b in bindings:
        pair = found.get(b.tool_version_id)
        if pair is None or not _bindable_tool_version(tenant_id, *pair):
            raise EntityNotFoundError(f"Tool version {b.tool_version_id}")


async def _resolve_skills(session: AsyncSession, tenant_id: int, skills: List[SkillBindingIn]) -> List[dict]:
    """Binding rows for a draft's skills. Every skill and version must exist
    and be the tenant's own or global, or a published or deprecated version
    of another tenant's public skill; anything else is 404, so a draft can't
    probe another tenant's private ids. A skill named without a version is
    bound to its latest published version (else, for an own or global skill,
    its newest draft) and marked ``pin_latest``: publish re-points it at the
    latest published version."""
    cap = settings.agent_max_skills
    if len(skills) > cap:
        raise ValidationError(
            message=f"An agent version can bind at most {cap} skills; {len(skills)} given.",
            code="TOO_MANY_SKILLS",
        )
    repo = SkillRepository(session)
    values: List[dict] = []
    names = set()
    for b in skills:
        skill = await repo.get_skill(b.skill_id)
        own = skill is not None and skill.tenant_id in (tenant_id, None)
        if skill is None or not (own or is_public(skill.visibility)):
            raise EntityNotFoundError(f"Skill {b.skill_id}")
        if b.version is not None:
            version = await repo.get_version(skill.id, b.version)
        else:
            version = await repo.latest_published_version(skill.id)
            if version is None and own:
                version = await repo.latest_version(skill.id)
        if version is None or not (own or _status(version) in RUNNABLE_VERSION_STATUSES):
            raise EntityNotFoundError(f"Skill {b.skill_id} version {b.version}")
        if skill.name in names:
            raise ValidationError(
                message=f"A skill named '{skill.name}' is bound twice; names must be unique in an agent version.",
                code="DUPLICATE_SKILL_NAME",
            )
        names.add(skill.name)
        values.append({"skill_version_id": version.id, "skill_name": skill.name, "pin_latest": b.version is None})
    return values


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


async def list_agents(session: AsyncSession, scope: CallerScope, page: PageQuery) -> AgentListData:
    """One page of the agents the caller can see, by name: its tenant's and
    other tenants' public ones (``page.owner`` narrows it; ``every`` is every
    tenant's, for ADMIN)."""
    require_read(scope)
    require_list_access(scope, page.owner.value)
    repo = AgentRepository(session)
    page_rows, more = await repo.page_agent_ids(scope.tenant_id, page)
    ids = [row_id for row_id, _name in page_rows]
    rows = order_like(ids, await repo.agents_with_latest_published(ids), key=lambda row: row[0].id)
    items = [
        AgentListItem(
            **AgentItem.model_validate(agent).model_dump(),
            owned=is_owned(scope, agent.tenant_id),
            latest_published_version=version,
            model_service_id=service_id,
        )
        for agent, version, service_id in rows
    ]
    return AgentListData(items=items, next_cursor=next_cursor(page_rows, more))


async def get_agent(session: AsyncSession, scope: CallerScope, agent_id: UUID) -> AgentDetail:
    require_read(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id, shared=True)
    owned = is_owned(scope, agent.tenant_id)
    versions = await repo.list_versions(agent_id)
    if not (owned or scope.is_admin):
        versions = [v for v in versions if _status(v) in RUNNABLE_VERSION_STATUSES]
    return AgentDetail(
        **AgentItem.model_validate(agent).model_dump(),
        owned=owned,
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
    skill_values = await _resolve_skills(session, tenant_id, body.skills)

    actor = scope.user_id
    agent = Agent(
        tenant_id=tenant_id,
        name=body.name,
        status=AgentStatus.ACTIVE.value,
        visibility=Visibility.PRIVATE.value,
        created_by=actor,
        updated_by=actor,
    )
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
        await repo.replace_skill_bindings(version, skill_values, actor)
        await RegistryAuditRepository(session).record(
            entity_type="agent",
            entity_id=agent.id,
            tenant_id=tenant_id,
            action=RegistryAuditAction.CREATE.value,
            actor=actor,
            after={"name": body.name},
        )
        data = AgentCreatedData(agent=AgentItem.model_validate(agent), version=await _version_item(session, repo, version))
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
    agent = await _visible_agent(repo, scope, agent_id, shared=True)
    owned = is_owned(scope, agent.tenant_id)
    full = owned or scope.is_admin
    row = await _version_or_404(repo, agent_id, version)
    if not full and _status(row) not in RUNNABLE_VERSION_STATUSES:
        raise EntityNotFoundError(f"Agent {agent_id} version {version}")
    return await _version_item(session, repo, row, full=full)


async def update_agent_version(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int, body: AgentVersionBody
) -> AgentVersionItem:
    """Replace a draft's spec, model service, bindings and skills; 409 for any
    other status."""
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    await _check_bindings_visible(repo, agent.tenant_id, body.bindings)
    skill_values = await _resolve_skills(session, agent.tenant_id, body.skills)
    await repo.update_draft(row, spec=body.spec.model_dump(), model_service_id=body.model_service_id, actor=scope.user_id)
    await repo.replace_bindings(row, _binding_values(body.bindings), scope.user_id)
    await repo.replace_skill_bindings(row, skill_values, scope.user_id)
    item = await _version_item(session, repo, row)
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
    source_skills = await repo.get_skill_bindings(source.id)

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
    await repo.replace_skill_bindings(
        row,
        [{"skill_version_id": sv.id, "skill_name": b.skill_name, "pin_latest": b.pin_latest} for b, sv, _s in source_skills],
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
    item = await _version_item(session, repo, row)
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
    """Validate (publish_validation.py), pin skills bound without a version to
    their latest published version, set spec_hash and freeze the draft."""
    require_write(scope)
    repo = AgentRepository(session)
    # FOR SHARE: a concurrent make-public (FOR UPDATE) waits for this publish,
    # then checks the new version too; or commits first and this sees it public.
    agent = await _visible_agent(repo, scope, agent_id, for_share=True)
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
    credentialed = set(await repo.credentialed_tool_names([row.id]))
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
                tool_public=is_public(tool.visibility),
                credential_attached=b.exposed_name in credentialed,
            )
        )
    # Share-lock the skills so delete_skill can't retire one between this check
    # and the commit; it waits, then sees this version as a live binding (409).
    skill_rows = await repo.get_skill_bindings(row.id, lock_skills=True)
    skills_repo = SkillRepository(session)
    bound_skills: List[BoundSkill] = []
    pinned: List[dict] = []
    skill_hash_rows: List[dict] = []
    for b, sv, skill in skill_rows:
        target = sv
        if b.pin_latest:
            target = await skills_repo.latest_published_version(skill.id) or sv
        bound_skills.append(
            BoundSkill(
                name=b.skill_name,
                skill_id=skill.id,
                skill_version_id=target.id,
                version=target.version,
                skill_tenant_id=skill.tenant_id,
                skill_status=_value(skill.status),
                version_status=_value(target.status),
                skill_public=is_public(skill.visibility),
            )
        )
        pinned.append({"skill_version_id": target.id, "skill_name": b.skill_name, "pin_latest": False})
        skill_hash_rows.append(skill_binding_row(b.skill_name, target.id, target.content_hash))
    problems = validate_agent_publish(
        agent_tenant_id=agent.tenant_id,
        model_service_id=row.model_service_id,
        service=await _model_service_info(repo, row.model_service_id),
        spec=row.spec,
        bindings=bound,
        skills=bound_skills,
        max_skills=settings.agent_max_skills,
        agent_public=is_public(agent.visibility),
    )
    if problems:
        raise ValidationError(
            message=" ".join(p.message for p in problems),
            code=problems[0].code,
            errors=[p.as_dict() for p in problems],
        )

    rows = [binding_row(b.exposed_name, b.tool_version_id, _value(b.approval_mode), b.arg_constraints) for b in bindings]
    digest = spec_hash(row.spec, row.model_service_id, rows, skill_hash_rows)
    actor = scope.user_id
    if any(b.pin_latest for b, _sv, _skill in skill_rows):
        await repo.replace_skill_bindings(row, pinned, actor)
    await repo.publish_version(row, digest, actor)
    await RegistryAuditRepository(session).record(
        entity_type="agent_version",
        entity_id=row.id,
        tenant_id=agent.tenant_id,
        action=RegistryAuditAction.PUBLISH.value,
        actor=actor,
        after={"version": version, "spec_hash": digest, "bindings": rows, **({"skills": skill_hash_rows} if skill_hash_rows else {})},
    )
    item = await _version_item(session, repo, row)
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
    item = await _version_item(session, repo, row)
    await session.commit()
    return item


async def set_agent_visibility(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, body: VisibilityUpdate
) -> VisibilityData:
    """Let every tenant find and run the agent, or stop that (see sharing.py).
    Other tenants' runs use the agent's own tools, so a public agent binds no
    tool whose server holds a stored credential, in any runnable version."""
    require_write(scope)
    repo = AgentRepository(session)
    agent = await _visible_agent(repo, scope, agent_id, for_update=True)
    label = f"Agent '{agent.name}'"
    before = sharing.current_visibility(agent)
    if body.visibility == before:
        return sharing.result(agent.id, before)

    if sharing.is_making_private(body):
        sharing.require_confirmation(body, label)
    else:
        _writable_agent_status(agent)
        sharing.ensure_publishable(await repo.latest_published_version(agent.id) is not None, label)
        credentialed = await repo.credentialed_tool_names(await repo.runnable_version_ids(agent.id))
        if credentialed:
            raise AppError(
                f"{label} calls {', '.join(credentialed)} with a stored credential, which is never used "
                "for another tenant. Publish a version without them, and retire the versions that bind "
                "them, to make it public.",
                code="CREDENTIAL_NOT_SHAREABLE",
                status_code=409,
            )

    await repo.set_agent_visibility(agent, body.visibility, scope.user_id)
    await sharing.record_change(
        RegistryAuditRepository(session),
        entity_type="agent",
        entity_id=agent.id,
        tenant_id=agent.tenant_id,
        actor=scope.user_id,
        before=before,
        after=body.visibility,
    )
    data = sharing.result(agent.id, body.visibility)
    await session.commit()
    return data
