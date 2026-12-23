"""Skill registry endpoints (agentic framework).

A skill is a Markdown file of instructions an agent can load: YAML front
matter with ``name`` and ``description``, then the instructions. Upload it as
multipart (one ``file`` part) or as JSON ``{name, description, content}``.

Tenant scope comes from X-Tenant-ID: callers see their own tenant's skills,
platform-global ones and other tenants' public ones; another tenant's private
skill is 404. Reads need
X-Tenant-ID or ADMIN; writes need ADMIN or TENANT ADMIN, and global skills
(``global: true``) are ADMIN only. Only a draft version can be published, and
a published version never changes: uploading again adds a new draft version.
"""

from typing import Literal, Optional, Tuple
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from ai4i_core.bootstrap.database import get_db
from ai4i_core.exceptions import AppError, ValidationError
from app.registry.schemas.skill import (
    CreateSkillResponse,
    DeleteSkillResponse,
    GetSkillResponse,
    GetSkillVersionResponse,
    ListSkillResponse,
    SkillJSONBody,
    SkillVersionResponse,
)
from app.registry.repositories.visibility import ListQuery
from app.registry.schemas.sharing import UpdateVisibilityResponse, VisibilityUpdate
from app.registry.schemas.common import MessageMeta, error_responses
from app.registry.services import skill_service
from app.registry.services.listing import list_params
from app.registry.services.scope import caller_scope
from app.registry.services.skill_parser import ParsedSkill, build_skill, parse_skill_markdown

router = APIRouter(prefix="/skills", tags=["Skill Registry"])

_VERSION = Path(..., gt=0, le=2_147_483_647)

# Front matter and HTML comments are removed from an upload, so the file may be
# larger than the instructions it carries; anything past this is not read.
_UPLOAD_FACTOR = 4
_MAX_FORM_FIELDS = 4
_UPLOAD_ENVELOPE_BYTES = 64 * 1024

_UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "One .md file: YAML front matter with name and description, "
                            "then the instructions.",
                        },
                        "global": {
                            "type": "boolean",
                            "default": False,
                            "description": "Create a platform-global skill (ADMIN only). Ignored by PUT.",
                        },
                        "visibility": {
                            "type": "string",
                            "enum": ["private", "public"],
                            "default": "public",
                            "description": "Other institutions see a public skill once a version is "
                            "published. Ignored by PUT.",
                        },
                    },
                }
            },
            "application/json": {"schema": SkillJSONBody.model_json_schema(by_alias=True)},
        },
    }
}


async def _read_body(request: Request, limit: int) -> bytes:
    """The request body, refused (413) past ``limit`` bytes whether or not Content-Length is sent."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise AppError(f"The request is larger than {limit} bytes.", code="PAYLOAD_TOO_LARGE", status_code=413)
    return bytes(body)


async def _read_skill_request(request: Request) -> Tuple[ParsedSkill, bool, str]:
    """The skill in the request body, its ``global`` flag and its visibility.
    Multipart takes one .md file; JSON takes name, description and content."""
    max_bytes = settings.skill_content_max_bytes
    upload_limit = max_bytes * _UPLOAD_FACTOR
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()

    if content_type == "multipart/form-data":
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > upload_limit + _UPLOAD_ENVELOPE_BYTES:
            raise AppError(
                f"The upload is larger than {upload_limit} bytes.", code="PAYLOAD_TOO_LARGE", status_code=413
            )
        try:
            form = await request.form(max_files=1, max_fields=_MAX_FORM_FIELDS)
        except StarletteHTTPException:
            # More parts than a skill upload has, or a malformed body.
            raise ValidationError(message="Upload exactly one .md file in the 'file' field.", code="SKILL_FILE_INVALID")
        try:
            files = form.getlist("file")
            if len(files) != 1 or not isinstance(files[0], UploadFile):
                raise ValidationError(
                    message="Upload exactly one .md file in the 'file' field.", code="SKILL_FILE_INVALID"
                )
            upload = files[0]
            if not (upload.filename or "").lower().endswith(".md"):
                raise ValidationError(message="The file must be a Markdown (.md) file.", code="SKILL_FILE_INVALID")
            raw = await upload.read(upload_limit + 1)
            is_global = str(form.get("global", "")).strip().lower() in ("true", "1", "yes")
            visibility = str(form.get("visibility") or "public").strip().lower()
        finally:
            # Closes the spooled upload file.
            await form.close()
        if len(raw) > upload_limit:
            raise ValidationError(message=f"The file is larger than {upload_limit} bytes.", code="SKILL_CONTENT_TOO_LARGE")
        if visibility not in ("private", "public"):
            raise ValidationError(message="visibility must be 'private' or 'public'.", code="SKILL_REQUEST_INVALID")
        return parse_skill_markdown(raw, max_content_bytes=max_bytes), is_global, visibility

    if content_type == "application/json":
        raw_body = await _read_body(request, upload_limit + _UPLOAD_ENVELOPE_BYTES)
        try:
            body = SkillJSONBody.model_validate_json(raw_body)
        except ValueError:
            raise ValidationError(
                message="The body must be a JSON object with name, description and content.",
                code="SKILL_REQUEST_INVALID",
            )
        parsed = build_skill(body.name, body.description, body.content, max_content_bytes=max_bytes)
        return parsed, body.is_global, body.visibility

    raise AppError(
        "Send multipart/form-data with a .md file, or application/json.",
        code="UNSUPPORTED_MEDIA_TYPE",
        status_code=415,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 409, 413, 415),
    openapi_extra=_UPLOAD_BODY,
)
async def create_skill(request: Request, session: AsyncSession = Depends(get_db)) -> CreateSkillResponse:
    """Create a skill and its version 1 as a draft from an uploaded .md file
    or a JSON body. 422 lists every problem found (missing or bad name or
    description, no instructions, instructions over SKILL_CONTENT_MAX_BYTES);
    409 if the name is taken in the tenant."""
    parsed, is_global, visibility = await _read_skill_request(request)
    data = await skill_service.create_skill(session, caller_scope(request), parsed, is_global, visibility)
    return CreateSkillResponse(
        success=True, data=data, meta=MessageMeta(message=f"Skill '{data.skill.name}' created.")
    )


@router.get("", responses=error_responses(403))
async def list_skills(
    request: Request,
    skill_status: Optional[Literal["active", "retired"]] = Query(
        None, alias="status", description="Only skills in this status."
    ),
    query: ListQuery = Depends(list_params),
    session: AsyncSession = Depends(get_db),
) -> ListSkillResponse:
    """Skills by name, without content: the caller's tenant's,
    platform-global ones and other tenants' public ones (``owner`` narrows
    it; ``every`` is every tenant's, for ADMIN). At most REGISTRY_LIST_LIMIT rows."""
    data = await skill_service.list_skills(session, caller_scope(request), skill_status, query)
    return ListSkillResponse(success=True, data=data)


@router.get("/{skill_id}", responses=error_responses(403, 404))
async def get_skill(skill_id: UUID, request: Request, session: AsyncSession = Depends(get_db)) -> GetSkillResponse:
    """The skill with all its versions, without their content (see
    GET /skills/{skill_id}/versions/{version})."""
    data = await skill_service.get_skill(session, caller_scope(request), skill_id)
    return GetSkillResponse(success=True, data=data)


@router.get(
    "/{skill_id}/versions/{version}", responses=error_responses(403, 404)
)
async def get_skill_version(
    skill_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> GetSkillVersionResponse:
    """One version of the skill, with its content."""
    data = await skill_service.get_skill_version(session, caller_scope(request), skill_id, version)
    return GetSkillVersionResponse(success=True, data=data)


@router.put(
    "/{skill_id}",
    responses=error_responses(403, 404, 409, 413, 415),
    openapi_extra=_UPLOAD_BODY,
)
async def update_skill(
    skill_id: UUID, request: Request, session: AsyncSession = Depends(get_db)
) -> SkillVersionResponse:
    """Upload a new version of the skill (a .md file or JSON, as for POST).
    It becomes a new draft version; a published version is never edited. 422
    if the name differs from the skill's; 409 if the skill is retired."""
    parsed, _global, _visibility = await _read_skill_request(request)
    item = await skill_service.add_skill_version(session, caller_scope(request), skill_id, parsed)
    return SkillVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Skill version {item.version} created.")
    )


@router.post(
    "/{skill_id}/versions/{version}/publish",
    responses=error_responses(403, 404, 409),
)
async def publish_skill_version(
    skill_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> SkillVersionResponse:
    """draft → published. The version is frozen: its content never changes."""
    item = await skill_service.publish_skill_version(session, caller_scope(request), skill_id, version)
    return SkillVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Skill version {version} published.")
    )


@router.post(
    "/{skill_id}/versions/{version}/deprecate",
    responses=error_responses(403, 404, 409),
)
async def deprecate_skill_version(
    skill_id: UUID, request: Request, version: int = _VERSION, session: AsyncSession = Depends(get_db)
) -> SkillVersionResponse:
    """published → deprecated. Agent versions already bound to it keep it; a
    new agent version can't be published with it. 409 for any other status."""
    item = await skill_service.deprecate_skill_version(session, caller_scope(request), skill_id, version)
    return SkillVersionResponse(
        success=True, data=item, meta=MessageMeta(message=f"Skill version {version} deprecated.")
    )


@router.delete("/{skill_id}", responses=error_responses(403, 404, 409))
async def delete_skill(
    skill_id: UUID,
    request: Request,
    force: bool = Query(
        False, description="Retire the skill even though published agent versions use it (ADMIN only)."
    ),
    session: AsyncSession = Depends(get_db),
) -> DeleteSkillResponse:
    """Soft delete: the skill becomes retired and is left out of what agents
    resolve. 409 while a published or deprecated agent version is bound to
    it, unless an ADMIN passes ``?force=true``."""
    item = await skill_service.delete_skill(session, caller_scope(request), skill_id, force)
    return DeleteSkillResponse(
        success=True, data=item, meta=MessageMeta(message=f"Skill '{item.name}' is retired.")
    )


@router.patch("/{skill_id}/visibility", responses=error_responses(403, 404, 409))
async def update_skill_visibility(
    skill_id: UUID, payload: VisibilityUpdate, request: Request, session: AsyncSession = Depends(get_db)
) -> UpdateVisibilityResponse:
    """``public`` lets every tenant find and bind the skill's published
    versions. Back to ``private`` needs ``confirm: true`` (409
    CONFIRMATION_REQUIRED first, saying what still binds it)."""
    data = await skill_service.set_skill_visibility(session, caller_scope(request), skill_id, payload)
    return UpdateVisibilityResponse(
        success=True, data=data, meta=MessageMeta(message=f"Skill is {data.visibility}.")
    )
