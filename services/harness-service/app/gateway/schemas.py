"""Request/response and upstream-record models (impl-contract.md §1, §3)."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Credential(BaseModel):
    """The API key for one call: sent in ``header_name``, written per ``scheme``
    (as is, ``Bearer <secret>``, or ``Basic base64(<secret>)`` for ``user:password``)."""

    model_config = ConfigDict(extra="ignore")

    header_name: str
    scheme: Optional[Literal["Bearer", "Basic"]] = None
    secret: str


# ── POST /internal/v1/tool-calls ──


class ToolCallRequest(BaseModel):
    run_id: str = Field(min_length=1, max_length=64)
    tool_call_id: str = Field(min_length=1, max_length=128)
    exposed_name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolCallResponse(BaseModel):
    status: Literal["ok", "error"]
    content: str
    truncated: bool = False
    error_code: Optional[str] = None
    latency_ms: int = 0


# ── What a tool call needs (registry resolve.py) ──


class BindingServer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    status: str
    source_type: Literal["mcp_remote", "openapi", "custom_python"]
    # None for custom_python: its tools run in the platform, not at a URL.
    endpoint_url: Optional[str] = None
    # The script, for custom_python only.
    python_code: Optional[str] = None
    protocol_version: Optional[str] = None
    # Header the server takes its API key in; None = no key.
    auth_header: Optional[str] = None


class CallTarget(BaseModel):
    """One tool as the gateway calls it, with the key for the caller's tenant."""

    # hide_input_in_errors: a validation error may be logged, and the input holds the credential.
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    tool_id: str
    tool_status: str
    # The server no longer lists the tool.
    tool_removed: bool = False
    upstream_name: str
    input_schema: dict[str, Any]
    output_schema: Optional[dict[str, Any]] = None
    http_binding: Optional[dict[str, Any]] = None
    side_effect: Literal["read", "write"]
    timeout_ms: int
    max_output_bytes: int
    server: BindingServer
    credential: Optional[Credential] = None


class Binding(CallTarget):
    """A tool bound to an agent version, as a run calls it."""

    agent_id: str
    agent_status: str
    agent_version_status: str


# ── Tool discovery (registry registration and refresh) ──


class DiscoverRequest(BaseModel):
    source_type: Literal["mcp_remote", "openapi", "custom_python"]
    endpoint_url: Optional[str] = Field(None, min_length=1, max_length=500)
    openapi_doc: Optional[dict[str, Any]] = None
    python_code: Optional[str] = None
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
