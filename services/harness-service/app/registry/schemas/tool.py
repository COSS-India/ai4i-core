"""Tool registry schemas: tool servers and their keys, tools, their review and
test calls, and the tool-gateway discovery payload."""

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.json_schema import external_ref
from app.core.limits import (
    DESCRIPTION_MAX_BYTES,
    JSON_SCHEMA_MAX_BYTES,
    OPENAPI_DOC_MAX_BYTES,
    PYTHON_CODE_MAX_BYTES,
    REVIEW_COMMENT_MAX_CHARS,
    TEST_ARGUMENTS_MAX_BYTES,
    TOOL_MAX_OUTPUT_BYTES_MAX,
    TOOL_MAX_OUTPUT_BYTES_MIN,
    TOOL_TIMEOUT_MS_MAX,
    TOOL_TIMEOUT_MS_MIN,
)
from app.registry.schemas.common import MessageMeta, SuccessResponse, SuccessResponseWithMeta
from app.registry.schemas.sharing import CappedList, VisibilityValue

# Reverse-DNS, e.g. in.acme.crm: at least two dot-separated lowercase labels.
_SERVER_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_HEADER_NAME = r"^[A-Za-z0-9-]{1,100}$"

SourceType = Literal["mcp_remote", "openapi", "custom_python"]
ServerStatus = Literal["active", "suspended", "retired"]
ToolStatusValue = Literal["draft", "review_failed", "published", "disabled"]
SideEffect = Literal["read", "write"]
ReviewDecision = Literal["approve", "reject"]
# How the key is written in its header: as is (None), "Bearer <key>", or "Basic base64(<user:password>)".
AuthScheme = Literal["Bearer", "Basic"]


def _http_url(v: str) -> str:
    # Scheme and address policy (https-only, no private hosts) is enforced by
    # the tool gateway at discovery and on every call; this only checks the shape.
    parsed = urlparse(v)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("endpoint_url must be an http(s) URL")
    return v



def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")).encode("utf-8"))


def _bounded_code(v: Optional[str]) -> Optional[str]:
    if v is not None and len(v.encode("utf-8")) > PYTHON_CODE_MAX_BYTES:
        raise ValueError(
            f"python_code is {len(v.encode('utf-8'))} bytes; the limit is {PYTHON_CODE_MAX_BYTES} bytes"
        )
    return v


def _check_source(
    source_type: str,
    endpoint_url: Optional[str],
    openapi_doc: Optional[Dict[str, Any]],
    python_code: Optional[str],
    auth_header: Optional[str],
) -> None:
    """Which connection settings each source_type takes."""
    if source_type == "custom_python":
        if not python_code or not python_code.strip():
            raise ValueError("python_code is required for source_type 'custom_python'")
        if openapi_doc is not None:
            raise ValueError("openapi_doc is not allowed for source_type 'custom_python'")
        if auth_header is not None and endpoint_url is None:
            # The key is only ever added to the script's requests to this URL's host.
            raise ValueError("a custom_python server with an API key needs endpoint_url: the API the key is sent to")
        return
    if python_code is not None:
        raise ValueError("python_code is only allowed for source_type 'custom_python'")
    if not endpoint_url:
        raise ValueError(f"endpoint_url is required for source_type '{source_type}'")
    if source_type == "openapi" and not openapi_doc:
        raise ValueError("openapi_doc is required for source_type 'openapi'")
    if source_type == "mcp_remote" and openapi_doc is not None:
        raise ValueError("openapi_doc is only allowed for source_type 'openapi'")


# ── Server config (tool_servers.config), one shape per source_type ──────────


class ServerConfig(BaseModel):
    """What the gateway needs to reach the server, or for custom_python the
    script it runs. No secrets: the API key is stored per tenant in
    tool_credentials and sent in ``auth_header``."""

    model_config = ConfigDict(extra="forbid")

    endpoint_url: Optional[str] = Field(None, max_length=500)
    openapi_doc: Optional[Dict[str, Any]] = None
    python_code: Optional[str] = None
    # From the MCP initialize handshake.
    protocol_version: Optional[str] = Field(None, max_length=16)
    # Header that carries the API key; absent = the server needs no key.
    auth_header: Optional[str] = Field(None, pattern=_HEADER_NAME)
    auth_scheme: Optional[AuthScheme] = None

    @field_validator("endpoint_url")
    @classmethod
    def http_url(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else _http_url(v)


def server_config(source_type: str, raw: Dict[str, Any]) -> ServerConfig:
    """The stored config checked against its source_type's shape."""
    config = ServerConfig.model_validate(raw)
    if config.auth_scheme and not config.auth_header:
        raise ValueError("auth_scheme needs auth_header")
    _check_source(source_type, config.endpoint_url, config.openapi_doc, config.python_code, config.auth_header)
    return config


class _GlobalFlag(BaseModel):
    """``"global": true`` creates a platform-global row (ADMIN only)."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    is_global: bool = Field(False, alias="global", strict=True)


# ── Tool servers ────────────────────────────────────────────────────────────


class ToolServerCreate(_GlobalFlag):
    """Register a server and discover its tools; each becomes a draft tool.
    ``api_key`` is stored encrypted as the owner's key (for a global server,
    the default key) and never returned. For ``custom_python``,
    ``python_code`` is a script whose ``class Tools`` public methods are its
    tools; ``endpoint_url`` is optional and names the API the script calls: the
    key, when there is one, is added only to the script's requests to that host."""

    name: str = Field(..., max_length=128)
    source_type: SourceType
    endpoint_url: Optional[str] = Field(None, max_length=500)
    openapi_doc: Optional[Dict[str, Any]] = None
    python_code: Optional[str] = None
    auth_header: Optional[str] = Field(None, pattern=_HEADER_NAME)
    auth_scheme: Optional[AuthScheme] = None
    api_key: Optional[str] = Field(None, min_length=1, max_length=8192)
    visibility: VisibilityValue = "public"

    @field_validator("name")
    @classmethod
    def reverse_dns_name(cls, v: str) -> str:
        if not _SERVER_NAME_RE.match(v):
            raise ValueError("name must be reverse-DNS, lowercase, e.g. 'in.acme.crm'")
        return v

    @field_validator("endpoint_url")
    @classmethod
    def http_url(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else _http_url(v)

    @field_validator("python_code")
    @classmethod
    def bounded_code(cls, v: Optional[str]) -> Optional[str]:
        return _bounded_code(v)

    @field_validator("openapi_doc")
    @classmethod
    def bounded_doc(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if v is not None and _json_size(v) > OPENAPI_DOC_MAX_BYTES:
            raise ValueError(f"openapi_doc exceeds {OPENAPI_DOC_MAX_BYTES // 1024} KB")
        return v

    @model_validator(mode="after")
    def consistent(self):
        _check_source(self.source_type, self.endpoint_url, self.openapi_doc, self.python_code, self.auth_header)
        if self.api_key is not None and not self.auth_header:
            raise ValueError("auth_header is required with api_key")
        if self.auth_scheme is not None and not self.auth_header:
            raise ValueError("auth_header is required with auth_scheme")
        return self

    def config(self) -> ServerConfig:
        return ServerConfig(
            endpoint_url=self.endpoint_url,
            openapi_doc=self.openapi_doc,
            python_code=self.python_code,
            auth_header=self.auth_header,
            auth_scheme=self.auth_scheme,
        )


class ToolServerUpdate(BaseModel):
    """``status``, and/or how the key is sent: ``auth_header`` (null: the
    server needs no key, and no longer shares one) and ``auth_scheme``, set
    together."""

    model_config = ConfigDict(extra="forbid")

    status: Optional[ServerStatus] = None
    auth_header: Optional[str] = Field(None, pattern=_HEADER_NAME)
    auth_scheme: Optional[AuthScheme] = None

    @model_validator(mode="after")
    def require_a_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one of status, auth_header or auth_scheme is required")
        if "auth_scheme" in self.model_fields_set and "auth_header" not in self.model_fields_set:
            raise ValueError("auth_scheme is set together with auth_header")
        if self.auth_scheme is not None and not self.auth_header:
            raise ValueError("auth_header is required with auth_scheme")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class ToolServerShareKey(BaseModel):
    """``share_key``: other tenants' calls use the owner's stored key when
    they have none of their own."""

    model_config = ConfigDict(extra="forbid")

    share_key: bool = Field(..., strict=True)


class ToolCredentialSet(BaseModel):
    """The caller's own key for the server. ``default`` (ADMIN, global
    servers only) sets the key used by every tenant without its own."""

    model_config = ConfigDict(extra="forbid")

    api_key: str = Field(..., min_length=1, max_length=8192)
    default: bool = Field(False, strict=True)


class CredentialState(BaseModel):
    """Which keys exist for the caller: its own, the server's default, and the
    owner's when the owner shares it (``share_key``) with the caller."""

    own: bool
    default: bool
    owner: bool = False


class ToolServerItem(BaseModel):
    id: UUID
    tenant_id: Optional[int] = None
    name: str
    source_type: SourceType
    version: int
    # None for custom_python: its tools run in the platform, not at a URL.
    endpoint_url: Optional[str] = None
    protocol_version: Optional[str] = None
    auth_header: Optional[str] = None
    auth_scheme: Optional[AuthScheme] = None
    visibility: VisibilityValue
    status: ServerStatus
    share_key: bool = False
    owned: bool
    created_at: datetime
    updated_at: datetime


class ToolServerListItem(ToolServerItem):
    """A list row: the server plus how many of its tools are in each status."""

    tool_count: int
    published_count: int
    draft_count: int


class ToolItem(BaseModel):
    """A tool as listed on its server."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    upstream_name: str
    description: str
    side_effect: SideEffect
    status: ToolStatusValue
    has_output_schema: bool = False
    reviewed_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    # Set while the server no longer lists the tool: it is not called.
    removed_at: Optional[datetime] = None


class ToolServerDetail(ToolServerItem):
    openapi_doc: Optional[Dict[str, Any]] = None
    # The script of a custom_python server; for its owner (and ADMIN) only.
    python_code: Optional[str] = None
    credential: CredentialState
    tools: List[ToolItem]


class ToolServerRef(BaseModel):
    """The server a tool comes from, as another tenant may see it."""

    id: UUID
    name: str
    source_type: SourceType
    endpoint_url: Optional[str] = None
    auth_header: Optional[str] = None
    auth_scheme: Optional[AuthScheme] = None
    visibility: VisibilityValue
    # Only an active server's tools can be called, whatever their own status.
    status: ServerStatus
    # Other tenants' calls use the owner's key when they have none of their own.
    share_key: bool = False


class ToolDetail(BaseModel):
    """A tool with its definition and review."""

    id: UUID
    tenant_id: Optional[int] = None
    name: str
    owned: bool
    tool_server: ToolServerRef
    upstream_name: str
    description: str
    input_schema: Dict[str, Any]
    output_schema: Optional[Dict[str, Any]] = None
    http_binding: Optional[Dict[str, Any]] = None
    side_effect: SideEffect
    definition_hash: str
    timeout_ms: int
    max_output_bytes: int
    status: ToolStatusValue
    review_comment: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    published_by: Optional[str] = None
    # Set while the server no longer lists the tool: it is not called.
    removed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ToolCatalogItem(BaseModel):
    """GET /tools row: one tool with its server. Another tenant's tool
    (``owned`` False) is listed only once published on a public server."""

    id: UUID
    tenant_id: Optional[int] = None
    name: str
    status: ToolStatusValue
    owned: bool
    tool_server: ToolServerRef
    description: str
    side_effect: SideEffect
    input_schema: Dict[str, Any]
    has_output_schema: bool
    published_at: Optional[datetime] = None
    # Set while the server no longer lists the tool: it is not called.
    removed_at: Optional[datetime] = None


class ToolUpdate(BaseModel):
    """Owner edits. A new ``output_schema`` changes the definition, so a
    published or failed tool goes back to draft; limits don't."""

    model_config = ConfigDict(extra="forbid")

    output_schema: Optional[Dict[str, Any]] = None
    timeout_ms: Optional[int] = Field(None, ge=TOOL_TIMEOUT_MS_MIN, le=TOOL_TIMEOUT_MS_MAX)
    max_output_bytes: Optional[int] = Field(None, ge=TOOL_MAX_OUTPUT_BYTES_MIN, le=TOOL_MAX_OUTPUT_BYTES_MAX)

    @model_validator(mode="after")
    def require_a_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one of output_schema, timeout_ms or max_output_bytes is required")
        for name in ("timeout_ms", "max_output_bytes"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self

    @field_validator("output_schema")
    @classmethod
    def valid_schema(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if v is not None:
            check_json_schema(v, "output_schema")
        return v


def check_json_schema(schema: Dict[str, Any], label: str) -> None:
    """A Draft 2020-12 schema without remote references."""
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"{label} is not a valid JSON Schema: {exc.message}") from exc
    if ref := external_ref(schema):
        raise ValueError(f"{label} has an external $ref '{ref}': only local refs (#/...) are supported")
    if _json_size(schema) > JSON_SCHEMA_MAX_BYTES:
        raise ValueError(f"{label} exceeds {JSON_SCHEMA_MAX_BYTES // 1024} KB")


# ── Review and tests ────────────────────────────────────────────────────────


class ReviewBody(BaseModel):
    """``approve`` publishes (after a passing test); ``reject`` needs a comment."""

    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision
    comment: Optional[str] = Field(None, max_length=REVIEW_COMMENT_MAX_CHARS)

    @model_validator(mode="after")
    def comment_on_reject(self):
        if self.comment is not None:
            self.comment = self.comment.strip() or None
        if self.decision == "reject" and not self.comment:
            raise ValueError("comment is required to reject")
        return self


class ToolTestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arguments: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("arguments")
    @classmethod
    def small(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        if _json_size(v) > TEST_ARGUMENTS_MAX_BYTES:
            raise ValueError(f"arguments exceed {TEST_ARGUMENTS_MAX_BYTES} bytes")
        return v


class TestCallResult(BaseModel):
    """One test call: the gateway's answer plus the output-schema check."""

    status: Literal["ok", "error"]
    content: str
    truncated: bool = False
    error_code: Optional[str] = None
    latency_ms: int = 0
    # Where the output breaks the output schema; empty when it matches.
    output_errors: List[str] = Field(default_factory=list)


class ToolTestItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tool_id: UUID
    definition_hash: str
    # False when the tool's definition changed after this test.
    current: bool = True
    arguments: Dict[str, Any]
    passed: bool
    error_code: Optional[str] = None
    # The output: only in the answer to the test call, never stored.
    result: Optional[TestCallResult] = None
    tested_by: Optional[str] = None
    tested_at: datetime


# ── Refresh ─────────────────────────────────────────────────────────────────


class ChangedTool(BaseModel):
    """``added``: a new draft tool; ``changed``: its definition changed, so it is
    back in draft for a new review; ``removed``: gone upstream, so it is not
    called; ``restored``: listed again after it was removed."""

    tool_id: UUID
    name: str
    change: Literal["added", "changed", "removed", "restored"]


class StoppedAgentTool(BaseModel):
    """A tool the agent binds that it can't call after the refresh:
    ``changed`` until the tool is approved and published again, ``removed``
    until the server lists it again."""

    tool_id: UUID
    name: str
    change: Literal["changed", "removed"]


class StoppedAgent(BaseModel):
    """An active agent whose published version binds a changed or removed
    tool: its runs are refused until each of those tools can be called again."""

    agent_id: UUID
    name: str
    tools: List[StoppedAgentTool]


class RefreshData(BaseModel):
    server: ToolServerDetail
    changes: List[ChangedTool]
    # The caller's own agents (every agent for ADMIN) the refresh stopped.
    stopped_agents: List[StoppedAgent] = []
    # Other institutions' agents it stopped: counted, not named.
    other_stopped_agents: int = 0


# ── tool-gateway discovery ───────────────────────────────────────────────────


# A tool's definition: what the model and the gateway use. tools.definition_hash
# covers exactly these fields (services/hashing.py).
DEFINITION_FIELDS = ("upstream_name", "description", "input_schema", "output_schema", "http_binding", "side_effect")


class DiscoveredTool(BaseModel):
    upstream_name: str = Field(..., min_length=1, max_length=255)
    description: str = ""
    input_schema: Dict[str, Any]
    output_schema: Optional[Dict[str, Any]] = None
    http_binding: Optional[Dict[str, Any]] = None
    side_effect: SideEffect = "write"

    @field_validator("description", mode="before")
    @classmethod
    def description_size(cls, v: Any) -> Any:
        if v is None:
            return ""
        if isinstance(v, str) and len(v.encode("utf-8")) > DESCRIPTION_MAX_BYTES:
            raise ValueError(f"description exceeds {DESCRIPTION_MAX_BYTES} bytes")
        return v

    @field_validator("input_schema")
    @classmethod
    def object_root(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        if v.get("type") != "object":
            raise ValueError("input_schema root must have type 'object'")
        return v

    def definition(self) -> Dict[str, Any]:
        return self.model_dump(include=set(DEFINITION_FIELDS))


class DiscoverResult(BaseModel):
    protocol_version: Optional[str] = Field(None, max_length=16)
    tools: List[DiscoveredTool]


# ── Envelopes ────────────────────────────────────────────────────────────────


class ToolServerListData(CappedList):
    items: List[ToolServerListItem]


class ToolCatalogListData(CappedList):
    items: List[ToolCatalogItem]


class ToolTestListData(BaseModel):
    items: List[ToolTestItem]


class ListToolServerResponse(SuccessResponse[ToolServerListData]):
    pass


class GetToolServerResponse(SuccessResponse[ToolServerDetail]):
    pass


class CreateToolServerResponse(SuccessResponseWithMeta):
    data: ToolServerDetail
    meta: MessageMeta


class UpdateToolServerResponse(SuccessResponseWithMeta):
    data: ToolServerItem
    meta: MessageMeta


class CredentialResponse(SuccessResponseWithMeta):
    data: CredentialState
    meta: MessageMeta


class RefreshToolServerResponse(SuccessResponseWithMeta):
    data: RefreshData
    meta: MessageMeta


class ListToolCatalogResponse(SuccessResponse[ToolCatalogListData]):
    pass


class GetToolResponse(SuccessResponse[ToolDetail]):
    pass


class UpdateToolResponse(SuccessResponseWithMeta):
    data: ToolDetail
    meta: MessageMeta


class ToolTestResponse(SuccessResponseWithMeta):
    data: ToolTestItem
    meta: MessageMeta


class ListToolTestResponse(SuccessResponse[ToolTestListData]):
    pass
