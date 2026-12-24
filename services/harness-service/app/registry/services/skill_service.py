"""Skill registry: skills, their versions (new draft, publish, deprecate),
visibility and soft delete.

Every read and write goes through ``scope``: a skill of another tenant is
404 unless it is public, which reads see with its published and deprecated
versions only; every write is the owner's. A global skill is readable by
every tenant and changed by ADMIN only.
A skill's name never changes. A new upload of a skill is a new draft
version; a published version is never edited. Each function owns its
transaction and commits once.
"""

from typing import Optional
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai4i_core.exceptions import AppError, DuplicateEntityError, EntityNotFoundError, InsufficientPermissionsError
from app.registry.models.skill import Skill, SkillStatus, SkillVersion
from app.registry.models.tool import RegistryVersionStatus, Visibility, enum_value
from app.registry.repositories.skill_repository import SkillRepository
from app.registry.repositories.version_status import step_version_status
from app.registry.repositories.visibility import RUNNABLE_VERSION_STATUSES, ListQuery
from app.registry.schemas.sharing import VisibilityData, VisibilityUpdate
from app.registry.schemas.skill import (
    SkillCreatedData,
    SkillDetail,
    SkillItem,
    SkillListData,
    SkillListItem,
    SkillVersionItem,
    SkillVersionSummary,
)
from app.registry.services import sharing
from app.registry.services.scope import (
    CallerScope,
    ensure_visible,
    ensure_writable,
    is_owned,
    is_public,
    owning_tenant,
    require_list_access,
    require_read,
    require_write,
)
from app.registry.services.skill_parser import ParsedSkill


def version_summary(row: SkillVersion, size_bytes: int, *, owner_view: bool = True) -> SkillVersionSummary:
    """Never reads ``row.content``: the list query leaves it unloaded. Another
    institution (``owner_view`` False) doesn't see who published it."""
    return SkillVersionSummary(
        id=row.id,
        skill_id=row.skill_id,
        version=row.version,
        description=row.description,
        content_hash=row.content_hash,
        size_bytes=size_bytes,
        status=enum_value(row.status),
        published_at=row.published_at,
        published_by=row.published_by if owner_view else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def version_item(row: SkillVersion, *, owner_view: bool = True) -> SkillVersionItem:
    size = len(row.content.encode("utf-8"))
    return SkillVersionItem(**version_summary(row, size, owner_view=owner_view).model_dump(), content=row.content)


def _sees_all_versions(scope: CallerScope, skill: Skill) -> bool:
    """Own and global skills show every version, and so does every skill to
    ADMIN; another tenant's public skill shows its published and deprecated ones."""
    return skill.tenant_id is None or is_owned(scope, skill.tenant_id) or scope.is_admin


def _owner_view(scope: CallerScope, skill: Skill) -> bool:
    """Who published a version is the owner's (and ADMIN's) to see, as for tools."""
    return is_owned(scope, skill.tenant_id) or scope.is_admin


async def _visible_skill(
    repo: SkillRepository, scope: CallerScope, skill_id: UUID, *, for_update=False, shared=False
) -> Skill:
    """The skill if the caller may see it. ``shared`` (reads only) also admits
    any skill for ADMIN, and another tenant's active public skill that has a
    published or deprecated version, as the lists do."""
    skill = await repo.get_skill(skill_id, for_update=for_update)
    if skill is None:
        raise EntityNotFoundError(f"Skill {skill_id}")
    visible_shared = shared and (
        scope.is_admin
        or (
            is_public(skill.visibility)
            and skill.status == SkillStatus.ACTIVE.value
            and await repo.has_runnable_version(skill.id)
        )
    )
    ensure_visible(scope, skill.tenant_id, f"Skill {skill_id}", shared=visible_shared)
    return skill


async def _writable_skill(repo: SkillRepository, scope: CallerScope, skill_id: UUID, *, for_update=False) -> Skill:
    skill = await _visible_skill(repo, scope, skill_id, for_update=for_update)
    ensure_writable(scope, skill.tenant_id, f"Skill {skill_id}")
    return skill


def _not_retired(skill: Skill) -> None:
    if skill.status == SkillStatus.RETIRED.value:
        raise AppError(f"Skill {skill.id} is retired.", code="SKILL_RETIRED", status_code=409)


def _new_version(skill_id: UUID, version: int, parsed: ParsedSkill, actor: Optional[str]) -> SkillVersion:
    return SkillVersion(
        skill_id=skill_id,
        version=version,
        description=parsed.description,
        content=parsed.content,
        content_hash=parsed.content_hash,
        status=RegistryVersionStatus.DRAFT.value,
        created_by=actor,
        updated_by=actor,
    )


# ── skills ──


async def list_skills(
    session: AsyncSession, scope: CallerScope, status: Optional[str], query: ListQuery
) -> SkillListData:
    """The skills the caller can see, by name: its tenant's, global ones and
    other tenants' public ones (``query.owner`` narrows it; ``every`` is every
    tenant's, for ADMIN), optionally of one status."""
    require_read(scope)
    require_list_access(scope, query.owner.value)
    repo = SkillRepository(session)
    skills, truncated = query.cut(await repo.list_skills(scope.tenant_id, query, status))
    summaries = await repo.version_summaries([s.id for s in skills])
    items = []
    for skill in skills:
        versions = summaries.get(skill.id, [])
        if not _sees_all_versions(scope, skill):
            versions = [v for v in versions if v[1] in RUNNABLE_VERSION_STATUSES]
        published = [v for v, st, _d in versions if st == RegistryVersionStatus.PUBLISHED.value]
        items.append(
            SkillListItem(
                **SkillItem.model_validate(skill).model_dump(),
                owned=is_owned(scope, skill.tenant_id),
                description=versions[-1][2] if versions else None,
                latest_version=versions[-1][0] if versions else None,
                latest_published_version=max(published) if published else None,
            )
        )
    return SkillListData(items=items, truncated=truncated)


async def get_skill(session: AsyncSession, scope: CallerScope, skill_id: UUID) -> SkillDetail:
    require_read(scope)
    repo = SkillRepository(session)
    skill = await _visible_skill(repo, scope, skill_id, shared=True)
    rows = await repo.list_version_rows(skill_id)
    if not _sees_all_versions(scope, skill):
        rows = [(row, size) for row, size in rows if enum_value(row.status) in RUNNABLE_VERSION_STATUSES]
    return SkillDetail(
        **SkillItem.model_validate(skill).model_dump(),
        owned=is_owned(scope, skill.tenant_id),
        versions=[version_summary(row, size, owner_view=_owner_view(scope, skill)) for row, size in rows],
    )


async def get_skill_version(
    session: AsyncSession, scope: CallerScope, skill_id: UUID, version: int
) -> SkillVersionItem:
    """One version with its content."""
    require_read(scope)
    repo = SkillRepository(session)
    skill = await _visible_skill(repo, scope, skill_id, shared=True)
    row = await repo.get_version(skill_id, version)
    if row is None or not (_sees_all_versions(scope, skill) or enum_value(row.status) in RUNNABLE_VERSION_STATUSES):
        raise EntityNotFoundError(f"Skill {skill_id} version {version}")
    return version_item(row, owner_view=_owner_view(scope, skill))


async def create_skill(
    session: AsyncSession, scope: CallerScope, parsed: ParsedSkill, is_global: bool, visibility: str = "public"
) -> SkillCreatedData:
    """The skill plus its version 1 as a draft. A global skill is visible to
    every tenant already, so it is stored private."""
    require_write(scope)
    tenant_id = owning_tenant(scope, is_global)
    repo = SkillRepository(session)
    if await repo.get_skill_by_name(tenant_id, parsed.name) is not None:
        raise DuplicateEntityError(f"Skill '{parsed.name}'", "name")

    actor = scope.user_id
    skill = Skill(
        tenant_id=tenant_id,
        name=parsed.name,
        status=SkillStatus.ACTIVE.value,
        visibility=Visibility.PRIVATE.value if tenant_id is None else visibility,
        created_by=actor,
        updated_by=actor,
    )
    try:
        await repo.add(skill)
        version = _new_version(skill.id, 1, parsed, actor)
        await repo.add(version)
        data = SkillCreatedData(skill=SkillItem.model_validate(skill), version=version_item(version))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if "uq_skills_tenant_name_active" in str(exc.orig):
            raise DuplicateEntityError(f"Skill '{parsed.name}'", "name")
        raise
    return data


async def add_skill_version(
    session: AsyncSession, scope: CallerScope, skill_id: UUID, parsed: ParsedSkill
) -> SkillVersionItem:
    """A new draft version (latest + 1). The name must be the skill's own."""
    require_write(scope)
    repo = SkillRepository(session)
    # The skill row lock serialises version numbering.
    skill = await _writable_skill(repo, scope, skill_id, for_update=True)
    _not_retired(skill)
    if parsed.name != skill.name:
        raise AppError(
            f"The skill is named '{skill.name}'; the upload is named '{parsed.name}'. "
            "A skill's name cannot change.",
            code="SKILL_NAME_MISMATCH",
            status_code=422,
        )
    actor = scope.user_id
    row = _new_version(skill_id, await repo.latest_version_number(skill_id) + 1, parsed, actor)
    await repo.add(row)
    item = version_item(row)
    await session.commit()
    return item


async def publish_skill_version(
    session: AsyncSession, scope: CallerScope, skill_id: UUID, version: int
) -> SkillVersionItem:
    """draft → published; the version is frozen from here on."""
    require_write(scope)
    repo = SkillRepository(session)
    # Locked: a concurrent delete (FOR UPDATE) can't retire the skill between the check and the publish.
    skill = await _writable_skill(repo, scope, skill_id, for_update=True)
    _not_retired(skill)
    row = await repo.get_version(skill_id, version, for_update=True)
    if row is None:
        raise EntityNotFoundError(f"Skill {skill_id} version {version}")
    actor = scope.user_id
    await repo.publish_version(row, actor)
    item = version_item(row)
    await session.commit()
    return item


async def deprecate_skill_version(
    session: AsyncSession, scope: CallerScope, skill_id: UUID, version: int
) -> SkillVersionItem:
    """published → deprecated. Agent versions already bound to it keep it; a
    new agent version can't be published with it."""
    require_write(scope)
    repo = SkillRepository(session)
    await _writable_skill(repo, scope, skill_id)
    row = await repo.get_version(skill_id, version, for_update=True)
    if row is None:
        raise EntityNotFoundError(f"Skill {skill_id} version {version}")
    await step_version_status(session, "Skill version", row, RegistryVersionStatus.DEPRECATED.value, scope.user_id)
    item = version_item(row)
    await session.commit()
    return item


async def delete_skill(session: AsyncSession, scope: CallerScope, skill_id: UUID, force: bool) -> SkillItem:
    """Soft delete: status → retired. 409 while a published or deprecated
    agent version is bound to it; ADMIN can retire it anyway with ``force``.
    A retired skill is left out of what agents resolve.

    A public skill that other tenants' published agent versions use must be
    made private first (409 SKILL_SHARED): that step warns them. Otherwise only
    the owner's own agent versions count, since the owner can retire those and
    no others."""
    require_write(scope)
    if force and not scope.is_admin:
        raise InsufficientPermissionsError()
    repo = SkillRepository(session)
    skill = await _writable_skill(repo, scope, skill_id, for_update=True)
    before = enum_value(skill.status)
    if before != SkillStatus.RETIRED.value:
        # A global skill is the platform's: every tenant's agents count.
        in_use = await repo.count_live_agent_bindings(skill_id, skill.tenant_id)
        if skill.tenant_id is not None and is_public(skill.visibility) and not force:
            others = await repo.count_live_agent_bindings(skill_id) - in_use
            if others:
                raise AppError(
                    f"Skill '{skill.name}' is used by {others} published agent version(s) of other institutions. "
                    "Make it private first, which warns them, then retire it.",
                    code="SKILL_SHARED",
                    status_code=409,
                )
        if in_use and not force:
            raise AppError(
                f"Skill {skill_id} is bound to {in_use} published agent version(s). "
                "Retire those agent versions first, or ask an admin to force the delete.",
                code="SKILL_IN_USE",
                status_code=409,
            )
        await repo.set_skill_status(skill, SkillStatus.RETIRED.value, scope.user_id)
    item = SkillItem.model_validate(skill)
    await session.commit()
    return item


async def set_skill_visibility(
    session: AsyncSession, scope: CallerScope, skill_id: UUID, body: VisibilityUpdate
) -> VisibilityData:
    """Let every tenant find and bind the skill, or stop that (see sharing.py)."""
    require_write(scope)
    repo = SkillRepository(session)
    skill = await _writable_skill(repo, scope, skill_id, for_update=True)
    label = f"Skill '{skill.name}'"
    sharing.ensure_tenant_scoped(skill.tenant_id, label)
    before = sharing.current_visibility(skill)
    if body.visibility == before:
        return sharing.result(skill.id, before)

    if sharing.is_making_private(body):
        sharing.require_confirmation(body, label, await repo.count_external_bindings(skill.id, skill.tenant_id))
    else:
        _not_retired(skill)

    await repo.set_skill_visibility(skill, body.visibility, scope.user_id)
    data = sharing.result(skill.id, body.visibility)
    await session.commit()
    return data
