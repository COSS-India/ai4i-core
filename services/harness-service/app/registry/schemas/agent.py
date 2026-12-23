"""Agent registry schemas: the agent spec (agent_versions.spec), agent and
version bodies, and the internal resolution payloads."""

from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.registry.schemas.common import MessageMeta, SuccessResponse, SuccessResponseWithMeta
from app.registry.schemas.sharing import CappedList, VisibilityValue
from app.core.limits import (
    INSTRUCTIONS_MAX_BYTES,
    SPEC_LIMIT_MINIMA,
    TEMPERATURE_MAX,
    TEMPERATURE_MIN,
    TEST_ARGUMENTS_MAX_BYTES,
)
from app.registry.schemas.tool import TestCallResult, _json_size, check_json_schema

_NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"
_EXPOSED_NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,64}$"

AgentStatusValue = Literal["active", "suspended", "retired"]


# ── Agent spec ──────────────────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentLLMConfig(_Strict):
    temperature: float = Field(..., ge=TEMPERATURE_MIN, le=TEMPERATURE_MAX)
    max_tokens: int = Field(..., gt=0)
    parallel_tool_calls: bool = Field(..., strict=True)


class AgentLimits(_Strict):
    max_steps: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_steps"])
    max_tool_calls: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_tool_calls"])
    max_input_tokens: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_input_tokens"])
    max_output_tokens: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_output_tokens"])
    max_wall_clock_s: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_wall_clock_s"])
    max_same_call_repeats: int = Field(..., ge=SPEC_LIMIT_MINIMA["max_same_call_repeats"])


class AgentOutputConfig(_Strict):
    json_schema: Optional[Dict[str, Any]] = None

    @field_validator("json_schema")
    @classmethod
    def valid_schema(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if v is not None:
            check_json_schema(v, "output.json_schema")
        return v


class AgentSpec(_Strict):
    instructions: str = Field(..., min_length=1)
    graph: Literal["react"]
    llm: AgentLLMConfig
    limits: AgentLimits
    output: AgentOutputConfig = AgentOutputConfig()

    @field_validator("instructions")
    @classmethod
    def instructions_size(cls, v: str) -> str:
        if len(v.encode("utf-8")) > INSTRUCTIONS_MAX_BYTES:
            raise ValueError(f"instructions exceed {INSTRUCTIONS_MAX_BYTES} bytes")
        return v


# ── Bodies ──────────────────────────────────────────────────────────────────


class BindingIn(_Strict):
    tool_id: UUID
    # Omitted: the binding follows the tool's latest published version and is
    # pinned to it when the agent version is published.
    version: Optional[int] = Field(None, gt=0, le=2_147_483_647)
    exposed_name: str = Field(..., pattern=_EXPOSED_NAME_PATTERN)


class SkillBindingIn(_Strict):
    skill_id: UUID
    # Omitted: the binding follows the skill's latest published version and is
    # pinned to it when the agent version is published.
    version: Optional[int] = Field(None, gt=0, le=2_147_483_647)


def _duplicates(values) -> List[str]:
    return sorted(value for value, n in Counter(values).items() if n > 1)


class AgentVersionBody(_Strict):
    """PUT /agents/{id}/versions/{v}: replaces a draft's content."""

    model_service_id: str = Field(..., min_length=1, max_length=255)
    spec: AgentSpec
    bindings: List[BindingIn] = Field(default_factory=list)
    skills: List[SkillBindingIn] = Field(default_factory=list)

    @field_validator("skills")
    @classmethod
    def unique_skill_ids(cls, v: List[SkillBindingIn]) -> List[SkillBindingIn]:
        dupes = _duplicates(str(b.skill_id) for b in v)
        if dupes:
            raise ValueError(f"a skill can be bound once; duplicated: {', '.join(dupes)}")
        return v

    @field_validator("bindings")
    @classmethod
    def unique_exposed_names(cls, v: List[BindingIn]) -> List[BindingIn]:
        dupes = _duplicates(b.exposed_name for b in v)
        if dupes:
            raise ValueError(f"exposed_name must be unique; duplicated: {', '.join(dupes)}")
        return v


class AgentCreate(AgentVersionBody):
    name: str = Field(..., pattern=_NAME_PATTERN)
    # Other tenants see a public agent once a version of it is published.
    visibility: VisibilityValue = "public"


class AgentVersionCreate(_Strict):
    from_version: int = Field(..., gt=0, le=2_147_483_647)


class AgentStatusUpdate(_Strict):
    status: AgentStatusValue


# ── Responses ───────────────────────────────────────────────────────────────


class BindingItem(BaseModel):
    """A bound tool version. For another tenant's public agent only
    ``exposed_name`` is set: the rest identifies the owner's tools."""

    exposed_name: str
    tool_id: Optional[UUID] = None
    tool_name: Optional[str] = None
    tool_version_id: Optional[UUID] = None
    version: Optional[int] = None
    # The version's status.
    status: Optional[str] = None
    # True while the binding follows the tool's latest published version;
    # publish pins it.
    pin_latest: bool = False


class SkillBindingItem(BaseModel):
    """The ids are None for another tenant's public agent."""

    skill_id: Optional[UUID] = None
    skill_version_id: Optional[UUID] = None
    name: str
    version: int
    # True while the binding follows the skill's latest published version;
    # publish pins it.
    pin_latest: bool


class AgentVersionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: int
    status: str
    spec_hash: Optional[str] = None
    published_at: Optional[datetime] = None
    review_comment: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None


class AgentVersionItem(AgentVersionSummary):
    agent_id: UUID
    # None for another tenant's public agent: its instructions stay with the owner.
    spec: Optional[Dict[str, Any]] = None
    model_service_id: str
    published_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    bindings: List[BindingItem]
    skills: List[SkillBindingItem] = Field(default_factory=list)


class AgentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: int
    name: str
    status: AgentStatusValue
    visibility: VisibilityValue
    created_at: datetime
    updated_at: datetime


class AgentListItem(AgentItem):
    """A list row: the agent plus its highest published version (what a run
    without ``version`` uses) and that version's model service. ``owned`` is
    False for another tenant's public agent."""

    owned: bool
    latest_published_version: Optional[int] = None
    model_service_id: Optional[str] = None


class AgentDetail(AgentItem):
    """``versions`` lists only published and deprecated ones when not ``owned``."""

    owned: bool
    versions: List[AgentVersionSummary]


class AgentCreatedData(BaseModel):
    agent: AgentItem
    version: AgentVersionItem


class AgentListData(CappedList):
    items: List[AgentListItem]


class ListAgentResponse(SuccessResponse[AgentListData]):
    pass


class GetAgentResponse(SuccessResponse[AgentDetail]):
    pass


class CreateAgentResponse(SuccessResponseWithMeta):
    data: AgentCreatedData
    meta: MessageMeta


class UpdateAgentResponse(SuccessResponseWithMeta):
    data: AgentItem
    meta: MessageMeta


class GetAgentVersionResponse(SuccessResponse[AgentVersionItem]):
    pass


class AgentVersionResponse(SuccessResponseWithMeta):
    data: AgentVersionItem
    meta: MessageMeta


# ── Review tests ─────────────────────────────────────────────────────────────


class AgentTestBody(_Strict):
    """Arguments per exposed tool name. A tool left out is called with the
    arguments of its newest passing review test."""

    arguments: Dict[str, Dict[str, Any]] = Field(default_factory=dict)

    @field_validator("arguments")
    @classmethod
    def small(cls, v: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        if _json_size(v) > TEST_ARGUMENTS_MAX_BYTES:
            raise ValueError(f"arguments exceed {TEST_ARGUMENTS_MAX_BYTES} bytes")
        return v


class AgentToolTestResult(BaseModel):
    exposed_name: str
    tool_id: UUID
    version: int
    passed: bool
    # Set when the tool was called.
    arguments: Optional[Dict[str, Any]] = None
    # The output: only in the answer to the test call, never stored.
    result: Optional[TestCallResult] = None
    # Why it failed, or why the tool wasn't called.
    error_code: Optional[str] = None
    message: Optional[str] = None


class AgentVersionTestItem(BaseModel):
    id: UUID
    agent_version_id: UUID
    spec_hash: str
    # False once the version or one of its tools changed after this test.
    current: bool = True
    passed: bool
    results: List[AgentToolTestResult]
    tested_by: Optional[str] = None
    tested_at: datetime


class AgentVersionTestListData(BaseModel):
    items: List[AgentVersionTestItem]


class AgentVersionTestResponse(SuccessResponseWithMeta):
    data: AgentVersionTestItem
    meta: MessageMeta


class ListAgentVersionTestResponse(SuccessResponse[AgentVersionTestListData]):
    pass


# ── Internal resolution (run start) ──────────────────────────────────────────


class ResolvedTool(BaseModel):
    exposed_name: str
    description: str
    input_schema: Dict[str, Any]
    side_effect: Literal["read", "write"]


class ResolvedSkill(BaseModel):
    """A bound skill with its content: the one place content leaves the
    registry for an agent run."""

    name: str
    description: str
    content: str


class ResolvedAgent(BaseModel):
    """The version a run executes (resolve.resolve_agent)."""

    agent_id: UUID
    tenant_id: int
    name: str
    status: AgentStatusValue
    agent_version_id: UUID
    version: int
    spec: Dict[str, Any]
    model_service_id: str
    supports_parallel_tool_calls: bool
    tools: List[ResolvedTool]
    # Bound tools a run can't call now, each with the reason ("'x' is draft").
    unavailable_tools: List[str] = Field(default_factory=list)
    skills: List[ResolvedSkill] = Field(default_factory=list)
