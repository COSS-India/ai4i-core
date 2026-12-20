"""Agent registry schemas: the agent spec (agent_versions.spec), agent and
version bodies, and the internal resolution payloads."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.agent_registry.sharing import VisibilityValue
from app.schemas.common import MessageMeta, SuccessResponse, SuccessResponseWithMeta

INSTRUCTIONS_MAX_BYTES = 32 * 1024
_NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"
_EXPOSED_NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,64}$"

AgentStatusValue = Literal["active", "suspended", "retired"]

# Platform maxima; publish rejects a spec above any of them.
PLATFORM_LIMIT_MAXIMA = {
    "max_steps": 50,
    "max_tool_calls": 100,
    "max_input_tokens": 1_000_000,
    "max_wall_clock_s": 600,
}


# ── Agent spec ──────────────────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentLLMConfig(_Strict):
    temperature: float = Field(..., ge=0, le=2)
    max_tokens: int = Field(..., gt=0)
    parallel_tool_calls: bool = Field(..., strict=True)


class AgentLimits(_Strict):
    max_steps: int = Field(..., gt=0)
    max_tool_calls: int = Field(..., ge=0)
    max_input_tokens: int = Field(..., gt=0)
    max_output_tokens: int = Field(..., gt=0)
    max_wall_clock_s: int = Field(..., gt=0)
    max_same_call_repeats: int = Field(..., ge=0)


class AgentOutputConfig(_Strict):
    json_schema: Optional[Dict[str, Any]] = None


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
    tool_version_id: UUID
    exposed_name: str = Field(..., pattern=_EXPOSED_NAME_PATTERN)
    # 'never' lets the agent call this tool without human approval; a write
    # tool needs it set explicitly (checked at publish).
    approval_mode: Optional[Literal["never"]] = None
    arg_constraints: Optional[Dict[str, Any]] = None


class SkillBindingIn(_Strict):
    skill_id: UUID
    # Omitted: the binding follows the skill's latest published version and is
    # pinned to it when the agent version is published.
    version: Optional[int] = Field(None, gt=0, le=2_147_483_647)


class AgentVersionBody(_Strict):
    """PUT /agents/{id}/versions/{v}: replaces a draft's content."""

    model_service_id: str = Field(..., min_length=1, max_length=255)
    spec: AgentSpec
    bindings: List[BindingIn] = Field(default_factory=list)
    skills: List[SkillBindingIn] = Field(default_factory=list)

    @field_validator("skills")
    @classmethod
    def unique_skill_ids(cls, v: List[SkillBindingIn]) -> List[SkillBindingIn]:
        ids = [str(b.skill_id) for b in v]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"a skill can be bound once; duplicated: {', '.join(dupes)}")
        return v

    @field_validator("bindings")
    @classmethod
    def unique_exposed_names(cls, v: List[BindingIn]) -> List[BindingIn]:
        names = [b.exposed_name for b in v]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"exposed_name must be unique; duplicated: {', '.join(dupes)}")
        return v


class AgentCreate(AgentVersionBody):
    name: str = Field(..., pattern=_NAME_PATTERN)


class AgentVersionCreate(_Strict):
    from_version: int = Field(..., gt=0, le=2_147_483_647)


class AgentStatusUpdate(_Strict):
    status: AgentStatusValue


# ── Responses ───────────────────────────────────────────────────────────────


class BindingItem(BaseModel):
    """``tool_version_id`` and ``arg_constraints`` are None for another
    tenant's public agent: they name and configure the owner's tools."""

    model_config = ConfigDict(from_attributes=True)

    tool_version_id: Optional[UUID] = None
    exposed_name: str
    approval_mode: Optional[Literal["never"]] = None
    arg_constraints: Optional[Dict[str, Any]] = None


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


class AgentListData(BaseModel):
    items: List[AgentListItem]
    next_cursor: Optional[str] = None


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


# ── Internal resolution (agent-runtime, tool-gateway) ───────────────────────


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
    """GET /internal/agents/{agent_id}/resolved."""

    agent_id: UUID
    tenant_id: int
    name: str
    status: AgentStatusValue
    agent_version_id: UUID
    version: int
    spec: Dict[str, Any]
    spec_hash: str
    model_service_id: str
    supports_parallel_tool_calls: bool
    tools: List[ResolvedTool]
    skills: List[ResolvedSkill] = Field(default_factory=list)


class ResolvedServer(BaseModel):
    id: UUID
    status: Literal["active", "suspended", "retired"]
    source_type: Literal["mcp_remote", "openapi"]
    endpoint_url: str
    protocol_version: Optional[str] = None


class ResolvedCredential(BaseModel):
    kind: Literal["api_key_header", "bearer", "basic"]
    header_name: Optional[str] = None
    secret: str


class ResolvedToolBinding(BaseModel):
    """GET /internal/agent-versions/{agent_version_id}/tools/{exposed_name}."""

    agent_id: UUID
    agent_status: AgentStatusValue
    agent_version_status: str
    tool_version_id: UUID
    tool_id: UUID
    tool_status: Literal["active", "blocked", "retired"]
    tool_version_status: str
    upstream_name: str
    input_schema: Dict[str, Any]
    output_schema: Optional[Dict[str, Any]] = None
    http_binding: Optional[Dict[str, Any]] = None
    side_effect: Literal["read", "write"]
    timeout_ms: int
    max_output_bytes: int
    approval_mode: Optional[Literal["never"]] = None
    # No default (Sonar S8396): a resolver that leaves it out must fail, not run the tool without its pinned arguments.
    arg_constraints: Optional[Dict[str, Any]]  # NOSONAR
    server: ResolvedServer
    credential: Optional[ResolvedCredential] = None
