"""Request/response and upstream-record models (impl-contract.md §1, §3)."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Credential(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["api_key_header", "bearer", "basic"]
    header_name: Optional[str] = None
    secret: str


# ── POST /internal/v1/tool-calls ──


class ToolCallRequest(BaseModel):
    run_id: str = Field(min_length=1, max_length=64)
    tool_call_id: str = Field(min_length=1, max_length=256)
    exposed_name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolCallResponse(BaseModel):
    status: Literal["ok", "error"]
    content: str
    truncated: bool = False
    error_code: Optional[str] = None
    latency_ms: int = 0


# ── Binding (platform-core GET /internal/agent-versions/{id}/tools/{exposed_name}) ──


class BindingServer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    status: str
    source_type: Literal["mcp_remote", "openapi"]
    endpoint_url: str
    protocol_version: Optional[str] = None


class Binding(BaseModel):
    # hide_input_in_errors: a validation error may be logged, and the input holds the credential.
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    agent_id: str
    agent_status: str
    agent_version_status: str
    tool_version_id: str
    tool_id: str
    tool_status: str
    tool_version_status: str
    upstream_name: str
    input_schema: dict[str, Any]
    output_schema: Optional[dict[str, Any]] = None
    http_binding: Optional[dict[str, Any]] = None
    side_effect: Literal["read", "write"]
    timeout_ms: int
    max_output_bytes: int
    approval_mode: Optional[Literal["never"]] = None
    arg_constraints: Optional[dict[str, Any]] = None
    server: BindingServer
    credential: Optional[Credential] = None


# ── Tool discovery (registry registration and refresh) ──


class DiscoverRequest(BaseModel):
    source_type: Literal["mcp_remote", "openapi"]
    endpoint_url: str = Field(min_length=1, max_length=500)
    openapi_doc: Optional[dict[str, Any]] = None
    credential: Optional[Credential] = None


class DiscoveredTool(BaseModel):
    upstream_name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: Optional[dict[str, Any]] = None
    http_binding: Optional[dict[str, Any]] = None
    side_effect: Literal["read", "write"]


class DiscoverResponse(BaseModel):
    protocol_version: Optional[str] = None
    tools: list[DiscoveredTool]
