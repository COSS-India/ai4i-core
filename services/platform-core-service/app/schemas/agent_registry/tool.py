"""Tool registry schemas: tool servers, credentials, tools, tool versions,
the tool-gateway discovery payload and the model tool-capability flags."""

import re
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.agent_registry.sharing import CappedList, VisibilityValue
from app.schemas.common import MessageMeta, SuccessResponse, SuccessResponseWithMeta

# Reverse-DNS, e.g. in.acme.crm: at least two dot-separated lowercase labels.
_SERVER_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
DESCRIPTION_MAX_BYTES = 4096

SourceType = Literal["mcp_remote", "openapi"]
ServerStatus = Literal["active", "suspended", "retired"]
CredentialKind = Literal["api_key_header", "bearer", "basic"]
SideEffect = Literal["read", "write"]


class _GlobalFlag(BaseModel):
    """``"global": true`` creates a platform-global row (ADMIN only)."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    is_global: bool = Field(False, alias="global", strict=True)


# ── Credentials ─────────────────────────────────────────────────────────────


class ToolCredentialCreate(_GlobalFlag):
    """Write-only: the secret is stored encrypted and never returned."""

    kind: CredentialKind
    header_name: Optional[str] = Field(None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9-]+$")
    secret: str = Field(..., min_length=1, max_length=8192)

    @model_validator(mode="after")
    def header_name_matches_kind(self):
        if self.kind == "api_key_header" and not self.header_name:
            raise ValueError("header_name is required for kind 'api_key_header'")
        if self.kind != "api_key_header" and self.header_name is not None:
            raise ValueError("header_name is only allowed for kind 'api_key_header'")
        return self


class ToolCredentialItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: Optional[int] = None
    kind: CredentialKind
    header_name: Optional[str] = None
    rotated_at: datetime
    created_at: datetime


# ── Tool servers ────────────────────────────────────────────────────────────


class ToolServerCreate(_GlobalFlag):
    name: str = Field(..., max_length=128)
    source_type: SourceType
    endpoint_url: str = Field(..., max_length=500)
    openapi_doc: Optional[Dict[str, Any]] = None
    credential_id: Optional[UUID] = None

    @field_validator("name")
    @classmethod
    def reverse_dns_name(cls, v: str) -> str:
        if not _SERVER_NAME_RE.match(v):
            raise ValueError("name must be reverse-DNS, lowercase, e.g. 'in.acme.crm'")
        return v

    @field_validator("endpoint_url")
    @classmethod
    def http_url(cls, v: str) -> str:
        # Scheme and address policy (https-only, no private hosts) is enforced by
        # tool-gateway at discovery and on every call; this only checks the shape.
        parsed = urlparse(v)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("endpoint_url must be an http(s) URL")
        return v

    @model_validator(mode="after")
    def openapi_doc_matches_source(self):
        if self.source_type == "openapi" and not self.openapi_doc:
            raise ValueError("openapi_doc is required for source_type 'openapi'")
        if self.source_type == "mcp_remote" and self.openapi_doc is not None:
            raise ValueError("openapi_doc is only allowed for source_type 'openapi'")
        return self


class ToolServerUpdate(BaseModel):
    """Only status and credential_id change; ``credential_id: null`` detaches it."""

    model_config = ConfigDict(extra="forbid")

    status: Optional[ServerStatus] = None
    credential_id: Optional[UUID] = None

    @model_validator(mode="after")
    def require_a_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one of status or credential_id is required")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class ToolItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: Optional[int] = None
    tool_server_id: UUID
    name: str
    status: str
    visibility: VisibilityValue
    latest_published_version: Optional[int] = None


class ToolServerItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: Optional[int] = None
    name: str
    source_type: SourceType
    endpoint_url: str
    protocol_version: Optional[str] = None
    credential_id: Optional[UUID] = None
    status: ServerStatus
    created_at: datetime
    updated_at: datetime


class ToolServerListItem(ToolServerItem):
    """A list row: the server plus how many of its tools exist and are blocked."""

    tool_count: int
    blocked_count: int


class ToolServerDetail(ToolServerItem):
    # False for another institution's server an ADMIN opens: readable, not writable.
    owned: bool
    openapi_doc: Optional[Dict[str, Any]] = None
    tools: List[ToolItem]


class ToolVersionItem(BaseModel):
    """A tool version as it is (or will be) frozen on publish."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tool_id: UUID
    version: int
    upstream_name: str
    description: str
    input_schema: Dict[str, Any]
    output_schema: Optional[Dict[str, Any]] = None
    http_binding: Optional[Dict[str, Any]] = None
    side_effect: SideEffect
    definition_hash: str
    timeout_ms: int
    max_output_bytes: int
    status: str
    published_at: Optional[datetime] = None
    published_by: Optional[str] = None
    created_at: datetime


class ToolServerRef(BaseModel):
    """The server a tool comes from, as another tenant may see it."""

    id: UUID
    name: str
    source_type: SourceType
    endpoint_url: str


class ToolCatalogItem(BaseModel):
    """GET /tools row: one tool with its server. Version fields come from the
    newest version the caller may see: any for its own and global tools,
    published or deprecated for another tenant's public tool (``owned``
    False). ``credential_attached`` is set for the caller's own tools only."""

    id: UUID
    tenant_id: Optional[int] = None
    name: str
    status: str
    visibility: VisibilityValue
    owned: bool
    tool_server: ToolServerRef
    latest_version: Optional[int] = None
    latest_published_version: Optional[int] = None
    description: Optional[str] = None
    side_effect: Optional[SideEffect] = None
    credential_attached: Optional[bool] = None


class BindableToolVersion(BaseModel):
    """GET /tool-versions row: a tool version with its tool and server, as
    the agent binding picker needs it."""

    id: UUID
    tool_id: UUID
    tool_name: str
    tool_status: str
    tool_server_id: UUID
    tool_server_name: str
    tenant_id: Optional[int] = None
    visibility: VisibilityValue
    owned: bool
    version: int
    status: str
    upstream_name: str
    side_effect: SideEffect
    description: str
    input_schema: Dict[str, Any]


class BlockedTool(BaseModel):
    tool_id: UUID
    name: str
    reason: Literal["definition_changed", "removed_upstream"]


class NewToolVersion(BaseModel):
    tool_id: UUID
    name: str
    version: int


class RefreshData(BaseModel):
    server: ToolServerDetail
    new_versions: List[NewToolVersion]
    blocked: List[BlockedTool]


# ── tool-gateway POST /internal/v1/discover ─────────────────────────────────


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
        return self.model_dump(include={"upstream_name", "description", "input_schema", "output_schema", "http_binding", "side_effect"})


class DiscoverResult(BaseModel):
    protocol_version: Optional[str] = Field(None, max_length=16)
    tools: List[DiscoveredTool]


# ── mm_models tool capability ───────────────────────────────────────────────


class ToolCapabilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supports_tools: bool = Field(..., strict=True)
    supports_parallel_tool_calls: bool = Field(..., strict=True)
    tool_call_parser: Optional[str] = Field(None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def parallel_needs_tools(self):
        if self.supports_parallel_tool_calls and not self.supports_tools:
            raise ValueError("supports_parallel_tool_calls requires supports_tools")
        return self


class ToolCapabilityData(BaseModel):
    model_id: str
    supports_tools: bool
    supports_parallel_tool_calls: bool
    tool_call_parser: Optional[str] = None


# ── Route response envelopes ────────────────────────────────────────────────


class ToolServerListData(BaseModel):
    items: List[ToolServerListItem]


class ToolVersionListData(BaseModel):
    items: List[ToolVersionItem]


class BindableToolVersionListData(CappedList):
    items: List[BindableToolVersion]


class ToolCatalogListData(CappedList):
    items: List[ToolCatalogItem]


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


class RefreshToolServerResponse(SuccessResponseWithMeta):
    data: RefreshData
    meta: MessageMeta


class ListToolVersionResponse(SuccessResponse[ToolVersionListData]):
    pass


class ListBindableToolVersionResponse(SuccessResponse[BindableToolVersionListData]):
    pass


class ListToolCatalogResponse(SuccessResponse[ToolCatalogListData]):
    pass


class PublishToolVersionResponse(SuccessResponseWithMeta):
    data: ToolVersionItem
    meta: MessageMeta


class ToolVersionStatusResponse(SuccessResponseWithMeta):
    data: ToolVersionItem
    meta: MessageMeta


class CreateToolCredentialResponse(SuccessResponseWithMeta):
    data: ToolCredentialItem
    meta: MessageMeta


class UpdateToolCapabilityResponse(SuccessResponseWithMeta):
    data: ToolCapabilityData
    meta: MessageMeta
