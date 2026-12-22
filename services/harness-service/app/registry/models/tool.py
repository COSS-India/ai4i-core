"""ORM models for the tool registry: tool_servers, tool_credentials, tools,
tool_versions.

``tenant_id`` NULL marks a platform-global row (ADMIN only). Published
tool_versions are immutable: the service layer refuses the edit and the
``registry_published_immutable`` trigger rejects any update other than the
status steps published → deprecated → retired.
"""

import enum
import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from app.registry.models.base import Base


def _enum(enum_cls, name: str) -> Enum:
    return Enum(enum_cls, name=name, values_callable=lambda x: [e.value for e in x])


class ToolSourceType(str, enum.Enum):
    MCP_REMOTE = "mcp_remote"
    OPENAPI = "openapi"


class ToolServerStatus(str, enum.Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"


class ToolCredentialKind(str, enum.Enum):
    API_KEY_HEADER = "api_key_header"
    BEARER = "bearer"
    BASIC = "basic"


class ToolStatus(str, enum.Enum):
    ACTIVE = "active"
    BLOCKED = "blocked"
    RETIRED = "retired"


class RegistryVersionStatus(str, enum.Enum):
    """Shared by tool_versions and agent_versions."""

    DRAFT = "draft"
    PUBLISHED = "published"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class ToolSideEffect(str, enum.Enum):
    READ = "read"
    WRITE = "write"


class Visibility(str, enum.Enum):
    """Shared by tools, agents and skills. ``public`` items are visible to
    every tenant once they have a published version."""

    PRIVATE = "private"
    PUBLIC = "public"


# Partial index for listing public rows by name; CHECK keeps platform-global
# rows (tenant_id NULL, visible to every tenant anyway) private.
def _visibility_args(table: str, *, tenant_scoped_check: bool) -> tuple:
    args = (
        Index(f"ix_{table}_public_name", "name", "id", postgresql_where=text("visibility = 'public'")),
    )
    if tenant_scoped_check:
        args += (
            CheckConstraint(
                "tenant_id IS NOT NULL OR visibility = 'private'", name=f"ck_{table}_visibility_tenant"
            ),
        )
    return args


def visibility_column() -> Column:
    return Column(
        _enum(Visibility, "registry_visibility"),
        nullable=False,
        server_default=Visibility.PRIVATE.value,
    )


class _Audited:
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    updated_by = Column(String(255), nullable=True)


class ToolCredential(_Audited, Base):
    __tablename__ = "tool_credentials"
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=True, index=True)
    kind = Column(_enum(ToolCredentialKind, "tool_credential_kind"), nullable=False)
    header_name = Column(String(100), nullable=True)
    # service_credentials_crypto ciphertext (TOOL_CREDENTIAL_CONTEXT). Never
    # returned by a public API.
    secret_enc = Column(Text, nullable=False)
    rotated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ToolServer(_Audited, Base):
    __tablename__ = "tool_servers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "name", name="uq_tool_servers_tenant_name", postgresql_nulls_not_distinct=True
        ),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=True, index=True)
    name = Column(String(128), nullable=False)
    source_type = Column(_enum(ToolSourceType, "tool_source_type"), nullable=False)
    endpoint_url = Column(String(500), nullable=False)
    openapi_doc = Column(JSONB, nullable=True)
    protocol_version = Column(String(16), nullable=True)
    credential_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tool_credentials.id", name="fk_tool_servers_credential_id", ondelete="RESTRICT"),
        nullable=True,
    )
    status = Column(
        _enum(ToolServerStatus, "tool_server_status"),
        nullable=False,
        server_default=ToolServerStatus.ACTIVE.value,
    )


class Tool(_Audited, Base):
    __tablename__ = "tools"
    __table_args__ = (
        UniqueConstraint("tool_server_id", "name", name="uq_tools_server_name"),
        *_visibility_args("tools", tenant_scoped_check=True),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=True, index=True)
    tool_server_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tool_servers.id", name="fk_tools_tool_server_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name = Column(String(64), nullable=False)
    status = Column(
        _enum(ToolStatus, "tool_status"), nullable=False, server_default=ToolStatus.ACTIVE.value
    )
    visibility = visibility_column()


class ToolVersion(_Audited, Base):
    __tablename__ = "tool_versions"
    __table_args__ = (
        UniqueConstraint("tool_id", "version", name="uq_tool_versions_tool_version"),
        Index("ix_tool_versions_tool_id_status", "tool_id", "status"),
        CheckConstraint("timeout_ms BETWEEN 1 AND 120000", name="ck_tool_versions_timeout_ms"),
        CheckConstraint(
            "max_output_bytes BETWEEN 1 AND 262144", name="ck_tool_versions_max_output_bytes"
        ),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tool_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tools.id", name="fk_tool_versions_tool_id", ondelete="RESTRICT"),
        nullable=False,
    )
    version = Column(Integer, nullable=False)
    upstream_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    input_schema = Column(JSONB, nullable=False)
    output_schema = Column(JSONB, nullable=True)
    http_binding = Column(JSONB, nullable=True)
    side_effect = Column(
        _enum(ToolSideEffect, "tool_side_effect"),
        nullable=False,
        server_default=ToolSideEffect.WRITE.value,
    )
    definition_hash = Column(String(64), nullable=False)
    timeout_ms = Column(Integer, nullable=False, server_default=text("30000"))
    max_output_bytes = Column(Integer, nullable=False, server_default=text("32768"))
    status = Column(
        _enum(RegistryVersionStatus, "registry_version_status"),
        nullable=False,
        server_default=RegistryVersionStatus.DRAFT.value,
    )
    published_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(String(255), nullable=True)
