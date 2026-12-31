"""Skill registry schemas: the JSON upload body, skill and version responses,
and the route response envelopes."""

from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.registry.schemas.sharing import CappedList, VisibilityValue
from app.registry.schemas.common import MessageMeta, SuccessResponse, SuccessResponseWithMeta

SkillStatusValue = Literal["active", "retired"]
SkillVersionStatusValue = Literal["draft", "review_failed", "published", "deprecated", "retired"]


class SkillJSONBody(BaseModel):
    """JSON form of POST /skills and PUT /skills/{id}. The fields are checked
    by the same rules as an uploaded file (skill_parser.build_skill)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Optional[str] = None
    description: Optional[str] = None
    content: Optional[str] = None
    # ``"global": true`` creates a platform-global skill (ADMIN only).
    is_global: bool = Field(False, alias="global", strict=True)
    # Other tenants see a public skill once a version is published. Ignored by PUT.
    visibility: VisibilityValue = "public"


# ── Responses ───────────────────────────────────────────────────────────────


class SkillItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: Optional[int] = None
    name: str
    status: SkillStatusValue
    visibility: VisibilityValue
    created_at: datetime
    updated_at: datetime


class SkillListItem(SkillItem):
    """A list row: the skill plus its newest version's description and the
    newest published version (the one an agent binds when it names none).
    For another tenant's public skill (``owned`` False) only published and
    deprecated versions count."""

    owned: bool
    description: Optional[str] = None
    latest_version: Optional[int] = None
    latest_published_version: Optional[int] = None


class SkillVersionSummary(BaseModel):
    """A version without its content (up to 20 KB each); GET /skills/{id}/versions/{n} has it."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    skill_id: UUID
    version: int
    description: str
    content_hash: str
    size_bytes: int
    status: SkillVersionStatusValue
    published_at: Optional[datetime] = None
    published_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class SkillVersionItem(SkillVersionSummary):
    content: str


class SkillDetail(SkillItem):
    """``versions`` lists only published and deprecated ones when not ``owned``."""

    owned: bool
    versions: List[SkillVersionSummary]


class SkillCreatedData(BaseModel):
    skill: SkillItem
    version: SkillVersionItem


class SkillListData(CappedList):
    items: List[SkillListItem]


class ListSkillResponse(SuccessResponse[SkillListData]):
    pass


class GetSkillResponse(SuccessResponse[SkillDetail]):
    pass


class GetSkillVersionResponse(SuccessResponse[SkillVersionItem]):
    pass


class CreateSkillResponse(SuccessResponseWithMeta):
    data: SkillCreatedData
    meta: MessageMeta


class SkillVersionResponse(SuccessResponseWithMeta):
    data: SkillVersionItem
    meta: MessageMeta


class DeleteSkillResponse(SuccessResponseWithMeta):
    data: SkillItem
    meta: MessageMeta
