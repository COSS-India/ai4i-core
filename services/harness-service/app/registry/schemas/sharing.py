"""Visibility and list-filter schemas shared by tools, agents and skills."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.registry.schemas.common import MessageMeta, SuccessResponseWithMeta

VisibilityValue = Literal["private", "public"]
OwnerFilter = Literal["mine", "shared", "all", "every"]


class VisibilityUpdate(BaseModel):
    """``confirm`` is required to make a public item private (the first call
    answers 409 CONFIRMATION_REQUIRED with what still uses it)."""

    model_config = ConfigDict(extra="forbid")

    visibility: VisibilityValue
    confirm: bool = Field(False, strict=True)


class VisibilityData(BaseModel):
    id: UUID
    visibility: VisibilityValue


class UpdateVisibilityResponse(SuccessResponseWithMeta):
    data: VisibilityData
    meta: MessageMeta


class CappedList(BaseModel):
    """A registry list: ``truncated`` when it stopped at REGISTRY_LIST_LIMIT rows."""

    truncated: bool = False
