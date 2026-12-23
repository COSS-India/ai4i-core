"""Agent registry: agents, versions, their review tests, the review, the
status steps after publish, and visibility.

Agents are always tenant-scoped. Another tenant's agent is 404, except that
reads see its public agents (published and deprecated versions, without the
instructions); every write is the owner's.

A version is edited while it is a draft; editing a ``review_failed``
version returns it to draft. Its tools may be the tenant's own or global
tools, or tools with a published version on other tenants' public servers.
A tool or skill bound without a version follows its latest published
version until the agent version is published, which pins it.

Review, as for tools: the owner tests the version (each bound tool version
called once, with arguments given or those of the version's newest passing
review test; any failing tool fails the test) and reviews it. ``approve`` needs a
passing newest test of the version as it is now, tools included, and the
publish checks (publish_validation.py); it publishes the version.
``reject`` needs a comment and sets ``review_failed``.

Each function owns its transaction and commits once.
"""

from typing import Dict, List, Optional, Tuple
from uuid import UUID

import httpx
from ai4i_core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.limits import TEST_LIST_LIMIT
from app.gateway.services.executor import ToolExecutor
from app.registry.models.agent import Agent, AgentStatus, AgentTool, AgentVersion, AgentVersionTest
from app.registry.models.tool import RegistryVersionStatus, Tool, ToolServer, ToolVersion, enum_value
from app.registry.repositories.agent_repository import AgentRepository
from app.registry.repositories.skill_repository import SkillRepository
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.repositories.version_status import step_version_status
from app.registry.repositories.visibility import OPEN_VERSION_STATUSES, RUNNABLE_VERSION_STATUSES, ListQuery
from app.registry.schemas.agent import (
    AgentCreate,
    AgentCreatedData,
    AgentDetail,
    AgentItem,
    AgentListData,
    AgentListItem,
    AgentStatusUpdate,
    AgentTestBody,
    AgentToolTestResult,
    AgentVersionBody,
    AgentVersionCreate,
    AgentVersionItem,
    AgentVersionSummary,
    AgentVersionTestItem,
    BindingIn,
    BindingItem,
    SkillBindingIn,
    SkillBindingItem,
)
from app.registry.schemas.sharing import VisibilityData, VisibilityUpdate
from app.registry.schemas.tool import ReviewBody
from app.registry.services import sharing
from app.registry.services.auth_client import set_agent_revoked
from app.registry.services.call_targets import call_target
from app.registry.services.hashing import binding_row, skill_binding_row, spec_hash
from app.registry.services.publish_validation import BoundSkill, BoundTool, validate_agent_publish
from app.registry.services.resolve import effective_versions, key_not_shareable, tool_problem, tool_shared_with_owner
from app.registry.services.scope import (
    CallerScope,
    ensure_visible,
    is_owned,
    is_public,
    owning_tenant,
    require_list_access,
    require_read,
    require_write,
)
from app.registry.services.tool_service import run_test_call, test_error_code, test_passed



def _status(row) -> str:
    return enum_value(row.status)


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
    tools = await effective_versions(ToolRepository(session), bindings) if full else {}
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
            BindingItem(
                exposed_name=b.exposed_name,
                tool_id=tools[b.exposed_name][1].id,
                tool_name=tools[b.exposed_name][1].name,
                tool_version_id=tools[b.exposed_name][0].id,
                version=tools[b.exposed_name][0].version,
                status=enum_value(tools[b.exposed_name][0].status),
                pin_latest=b.pin_latest,
            )
            if full
            else BindingItem(exposed_name=b.exposed_name)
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


async def _resolve_bindings(session: AsyncSession, tenant_id: int, bindings: List[BindingIn]) -> List[dict]:
    """Rows for a draft's tools. Every tool and version must exist and be the
    tenant's own or global, or a published or deprecated version of another
    tenant's tool on a public server; anything else is 404, so a draft can't
    probe another tenant's private ids. A tool named without a version is
    bound to its latest published version (else, for an own or global tool,
    its newest version) and marked ``pin_latest``: publish re-points it at
    the latest published version."""
    cap = settings.agent_max_tools
    if len(bindings) > cap:
        raise ValidationError(
            message=f"An agent version can bind at most {cap} tools; {len(bindings)} given.",
            code="TOO_MANY_TOOLS",
        )
    repo = ToolRepository(session)
    found = await repo.tools_by_id([b.tool_id for b in bindings])
    published = await repo.latest_published(found)
    values: List[dict] = []
    for b in bindings:
        pair = found.get(b.tool_id)
        own = pair is not None and pair[0].tenant_id in (tenant_id, None)
        shared = tool_shared_with_owner(*pair, tenant_id) if pair is not None else False
        usable = shared and b.tool_id in published and pair[0].removed_at is None
        if pair is None or not (own or usable):
            raise EntityNotFoundError(f"Tool {b.tool_id}")
        if b.version is not None:
            version = await repo.get_version(b.tool_id, b.version)
        else:
            version = published.get(b.tool_id)
            if version is None and own:
                version = (await repo.list_versions(b.tool_id))[0]
        if version is None or not (own or _status(version) in RUNNABLE_VERSION_STATUSES):
            raise EntityNotFoundError(f"Tool {b.tool_id} version {b.version}")
        values.append({"tool_version_id": version.id, "exposed_name": b.exposed_name, "pin_latest": b.version is None})
    return values


async def _resolve_skills(session: AsyncSession, tenant_id: int, skills: List[SkillBindingIn]) -> List[dict]:
    """Rows for a draft's skills. Every skill and version must exist and be
    the tenant's own or global, or a published or deprecated version of
    another tenant's public skill; anything else is 404, so a draft can't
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


async def _review_hash(
    session: AsyncSession, repo: AgentRepository, row: AgentVersion
) -> Tuple[str, List[AgentTool], Dict[str, Tuple[ToolVersion, Tool, ToolServer]]]:
    """The hash a review test is recorded with: the version as it is now,
    including the tool version each binding uses and its definition, so a
    later change to the agent version, a newly published tool version it
    follows, or an edit to a draft tool version needs a new test. Also returns
    the bindings and the (version, tool, server) each uses."""
    bindings = await repo.get_bindings(row.id)
    tools = await effective_versions(ToolRepository(session), bindings)
    rows = [
        binding_row(b.exposed_name, tools[b.exposed_name][0].id, tools[b.exposed_name][0].definition_hash)
        for b in bindings
    ]
    skills = [
        skill_binding_row(b.skill_name, sv.id, sv.content_hash) for b, sv, _s in await repo.get_skill_bindings(row.id)
    ]
    return spec_hash(row.spec, row.model_service_id, rows, skills), bindings, tools


def _test_item(test: AgentVersionTest, current_hash: Optional[str]) -> AgentVersionTestItem:
    return AgentVersionTestItem(
        id=test.id,
        agent_version_id=test.agent_version_id,
        spec_hash=test.spec_hash,
        current=current_hash is not None and test.spec_hash == current_hash,
        passed=test.passed,
        results=[AgentToolTestResult.model_validate(r) for r in test.results],
        tested_by=test.tested_by,
        tested_at=test.tested_at,
    )


# ── agents ──


async def list_agents(session: AsyncSession, scope: CallerScope, query: ListQuery) -> AgentListData:
    """The agents the caller can see, by name: its tenant's and other tenants'
    public ones (``query.owner`` narrows it; ``every`` is every tenant's, for ADMIN)."""
    require_read(scope)
    require_list_access(scope, query.owner.value)
    found = await AgentRepository(session).list_agents_with_latest_published(scope.tenant_id, query)
    rows, truncated = query.cut(found)
    items = [
        AgentListItem(
            **AgentItem.model_validate(agent).model_dump(),
            owned=is_owned(scope, agent.tenant_id),
            latest_published_version=version,
            model_service_id=service_id,
        )
        for agent, version, service_id in rows
    ]
    return AgentListData(items=items, truncated=truncated)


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
    tool_values = await _resolve_bindings(session, tenant_id, body.bindings)
    skill_values = await _resolve_skills(session, tenant_id, body.skills)

    actor = scope.user_id
    agent = Agent(
        tenant_id=tenant_id,
        name=body.name,
        status=AgentStatus.ACTIVE.value,
        visibility=body.visibility,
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
        await repo.replace_bindings(version, tool_values, actor)
        await repo.replace_skill_bindings(version, skill_values, actor)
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
    if body.status != enum_value(agent.status):
        await repo.set_agent_status(agent, body.status, scope.user_id)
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
    """Replace a draft's spec, model service, tools and skills. A
    review_failed version becomes a draft again; any other status is 409."""
    require_write(scope)
    repo = AgentRepository(session)
    # FOR SHARE: a concurrent status change (FOR UPDATE) waits for this edit.
    agent = await _visible_agent(repo, scope, agent_id, for_share=True)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    tool_values = await _resolve_bindings(session, agent.tenant_id, body.bindings)
    skill_values = await _resolve_skills(session, agent.tenant_id, body.skills)
    await repo.reopen(row, scope.user_id)
    await repo.update_draft(row, spec=body.spec.model_dump(), model_service_id=body.model_service_id, actor=scope.user_id)
    await repo.replace_bindings(row, tool_values, scope.user_id)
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
            {"tool_version_id": b.tool_version_id, "exposed_name": b.exposed_name, "pin_latest": b.pin_latest}
            for b in source_bindings
        ],
        actor,
    )
    await repo.replace_skill_bindings(
        row,
        [{"skill_version_id": sv.id, "skill_name": b.skill_name, "pin_latest": b.pin_latest} for b, sv, _s in source_skills],
        actor,
    )
    item = await _version_item(session, repo, row)
    await session.commit()
    return item


# ── review ──


async def _test_one(
    executor: ToolExecutor,
    exposed_name: str,
    version: ToolVersion,
    tool: Tool,
    server: ToolServer,
    owner_tenant_id: int,
    credential,
    arguments: Optional[dict],
) -> AgentToolTestResult:
    base = {"exposed_name": exposed_name, "tool_id": tool.id, "version": version.version}
    problem = tool_problem(tool, version, server, owner_tenant_id, credential is not None)
    if problem is not None:
        code, reason = problem
        return AgentToolTestResult(**base, passed=False, error_code=code, message=f"The tool {reason}.")
    if arguments is None:
        return AgentToolTestResult(
            **base,
            passed=False,
            error_code="TEST_INPUT_MISSING",
            message="No arguments given, and your institution has no passing test of this tool version to take them from.",
        )
    result = await run_test_call(executor, call_target(tool, version, server, credential), arguments)
    return AgentToolTestResult(
        **base, passed=test_passed(result), arguments=arguments, result=result, error_code=test_error_code(result)
    )


async def test_agent_version(
    session: AsyncSession,
    scope: CallerScope,
    agent_id: UUID,
    version: int,
    body: AgentTestBody,
    executor: ToolExecutor,
) -> AgentVersionTestItem:
    """Call each bound tool once, with the owner's keys, and store each
    tool's arguments and verdict (outputs are in the answer only); the test
    passes when every tool does. No row is locked while
    the tools answer."""
    require_write(scope)
    repo = AgentRepository(session)
    tools_repo = ToolRepository(session)
    agent = await _visible_agent(repo, scope, agent_id)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version)
    if _status(row) == RegistryVersionStatus.RETIRED.value:
        raise AppError(f"Agent version {version} is retired.", code="VERSION_RETIRED", status_code=409)
    unknown = sorted(set(body.arguments) - {b.exposed_name for b in await repo.get_bindings(row.id)})
    if unknown:
        raise ValidationError(
            message=f"arguments name tools this version doesn't have: {', '.join(unknown)}.", code="INVALID_PARAMETER"
        )
    tested_hash, bindings, tools = await _review_hash(session, repo, row)
    passing = await tools_repo.latest_passing_tests([v for v, _t, _s in tools.values()], agent.tenant_id)
    plans = []
    for b in bindings:
        version, tool, server = tools[b.exposed_name]
        arguments = body.arguments.get(b.exposed_name)
        if arguments is None and version.id in passing:
            arguments = passing[version.id].arguments
        credential = await tools_repo.credential_for(server.id, agent.tenant_id)
        plans.append((b.exposed_name, version, tool, server, credential, arguments))
    version_id = row.id
    await session.commit()  # end the read transaction before calling the tools

    results = [
        await _test_one(executor, name, version, tool, server, agent.tenant_id, cred, args)
        for name, version, tool, server, cred, args in plans
    ]
    test = AgentVersionTest(
        agent_version_id=version_id,
        spec_hash=tested_hash,
        passed=all(r.passed for r in results),
        # The outputs are in the answer only, not stored.
        results=[r.model_dump(mode="json", exclude={"result"}) for r in results],
        tested_by=scope.user_id,
    )
    await repo.add(test)
    current_hash, _b, _t = await _review_hash(session, repo, await repo.get_version_by_id(version_id))
    item = _test_item(test, current_hash)
    item.results = results
    await session.commit()
    return item


async def list_agent_version_tests(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int
) -> List[AgentVersionTestItem]:
    require_read(scope)
    repo = AgentRepository(session)
    await _visible_agent(repo, scope, agent_id, shared=scope.is_admin)
    row = await _version_or_404(repo, agent_id, version)
    current_hash, _b, _t = await _review_hash(session, repo, row)
    return [_test_item(t, current_hash) for t in await repo.list_tests(row.id, TEST_LIST_LIMIT)]


def _bound_tools(
    bindings: List[AgentTool], tools: Dict[str, Tuple[ToolVersion, Tool, ToolServer]]
) -> List[BoundTool]:
    bound = []
    for b in bindings:
        version, tool, server = tools[b.exposed_name]
        bound.append(
            BoundTool(
                exposed_name=b.exposed_name,
                tool_id=tool.id,
                tool_tenant_id=tool.tenant_id,
                version=version.version,
                version_status=enum_value(version.status),
                server_status=enum_value(server.status),
                server_public=is_public(server.visibility),
                key_not_shareable=key_not_shareable(tool, server),
                tool_removed=tool.removed_at is not None,
            )
        )
    return bound


async def review_agent_version(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int, body: ReviewBody
) -> AgentVersionItem:
    """``approve``: publish a draft or failed version whose newest test, of
    the version as it is now, passed, and which passes the publish checks;
    skills bound without a version are pinned to their latest published one.
    ``reject``: → review_failed with the reviewer's comment."""
    require_write(scope)
    repo = AgentRepository(session)
    # FOR SHARE: a concurrent status change (FOR UPDATE) waits for this review.
    agent = await _visible_agent(repo, scope, agent_id, for_share=True)
    _writable_agent_status(agent)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    if _status(row) not in OPEN_VERSION_STATUSES:
        raise AppError(
            f"Agent version {version} is {_status(row)}; only a draft or failed version can be reviewed.",
            code="INVALID_STATUS_TRANSITION",
            status_code=409,
        )
    actor = scope.user_id
    if body.decision == "reject":
        await repo.reject_version(row, body.comment, actor)
        item = await _version_item(session, repo, row)
        await session.commit()
        return item

    current_hash, bindings, tools = await _review_hash(session, repo, row)
    # Share-lock the tool versions it pins, as the skills below: a concurrent
    # retire waits, then counts this version as pinning them (409).
    await ToolRepository(session).lock_versions(v.id for v, _t, _s in tools.values())
    latest = await repo.latest_test(row.id)
    if latest is None or latest.spec_hash != current_hash:
        raise AppError(
            f"Agent version {version} has no test of it as it is now. Test it before publishing.",
            code="TEST_REQUIRED",
            status_code=409,
        )
    if not latest.passed:
        raise AppError(
            f"The latest test of agent version {version} failed. Reject it with a comment, or test it again.",
            code="TEST_FAILED",
            status_code=409,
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
                skill_status=enum_value(skill.status),
                version_status=enum_value(target.status),
                skill_public=is_public(skill.visibility),
            )
        )
        pinned.append({"skill_version_id": target.id, "skill_name": b.skill_name, "pin_latest": False})
        skill_hash_rows.append(skill_binding_row(b.skill_name, target.id, target.content_hash))
    problems = validate_agent_publish(
        agent_tenant_id=agent.tenant_id,
        model_service_id=row.model_service_id,
        service=await repo.model_service_capability(row.model_service_id),
        spec=row.spec,
        bindings=_bound_tools(bindings, tools),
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

    # The tool versions it was tested with, pinned: the test hash covers them.
    tool_rows = [
        {"tool_version_id": tools[b.exposed_name][0].id, "exposed_name": b.exposed_name, "pin_latest": False}
        for b in bindings
    ]
    rows = [binding_row(r["exposed_name"], r["tool_version_id"]) for r in tool_rows]
    digest = spec_hash(row.spec, row.model_service_id, rows, skill_hash_rows)
    await repo.reopen(row, actor)
    if any(b.pin_latest for b in bindings):
        await repo.replace_bindings(row, tool_rows, actor)
    if any(b.pin_latest for b, _sv, _skill in skill_rows):
        await repo.replace_skill_bindings(row, pinned, actor)
    await repo.publish_version(row, digest, body.comment, actor)
    item = await _version_item(session, repo, row)
    await session.commit()
    return item


async def step_agent_version_status(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, version: int, target: str
) -> AgentVersionItem:
    """published → deprecated, or deprecated → retired. A deprecated version
    still runs when asked for by number; a retired one doesn't run."""
    require_write(scope)
    repo = AgentRepository(session)
    await _visible_agent(repo, scope, agent_id)
    row = await _version_or_404(repo, agent_id, version, for_update=True)
    await step_version_status(session, "Agent version", row, target, scope.user_id)
    item = await _version_item(session, repo, row)
    await session.commit()
    return item


async def _keyed_private_tools(session: AsyncSession, repo: AgentRepository, agent_id: UUID) -> List[str]:
    """Exposed names, across the agent's runnable versions, of tools that take an
    API key on a private server (resolve.key_not_shareable)."""
    names = set()
    tools_repo = ToolRepository(session)
    for version in await repo.list_versions(agent_id):
        if _status(version) not in RUNNABLE_VERSION_STATUSES:
            continue
        found = await effective_versions(tools_repo, await repo.get_bindings(version.id))
        names.update(name for name, (_v, tool, server) in found.items() if key_not_shareable(tool, server))
    return sorted(names)


async def set_agent_visibility(
    session: AsyncSession, scope: CallerScope, agent_id: UUID, body: VisibilityUpdate
) -> VisibilityData:
    """Let every tenant find and run the agent once it has a published
    version, or stop that (see sharing.py). Other tenants' runs need an API key
    for each keyed tool, so no runnable version may bind a tool that takes a key
    on a private server that doesn't share it (409 TOOL_KEY_NOT_SHAREABLE)."""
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
        unshareable = await _keyed_private_tools(session, repo, agent.id)
        if unshareable:
            raise AppError(
                f"{label} can't be shared: {', '.join(unshareable)} need an API key and their server is private, "
                "so other institutions can't set theirs. Share the server or its key, or publish a version without them "
                "and retire the versions that use them.",
                code="TOOL_KEY_NOT_SHAREABLE",
                status_code=409,
            )
    await repo.set_agent_visibility(agent, body.visibility, scope.user_id)
    data = sharing.result(agent.id, body.visibility)
    await session.commit()
    return data
