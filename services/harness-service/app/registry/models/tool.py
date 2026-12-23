"""ORM models for the tool registry: tool_servers, tool_credentials, tools,
tool_versions and tool_tests (ai4iplatform_core, schema public).

``tenant_id`` NULL marks a platform-global row (ADMIN only). A tool is a name
on its server; each of its versions carries a definition and goes
draft → published → deprecated → retired (or draft → review_failed), never
back to draft. A changed definition is a new version. ``tool_servers.version``
counts the server's changes.
"""

import enum
import uuid
from typing import Any

from sqlalchemy import (
    Boolean,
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

from app.core.limits import (
    TOOL_MAX_OUTPUT_BYTES_DEFAULT,
    TOOL_MAX_OUTPUT_BYTES_MAX,
    TOOL_MAX_OUTPUT_BYTES_MIN,
    TOOL_TIMEOUT_MS_DEFAULT,
    TOOL_TIMEOUT_MS_MAX,
    TOOL_TIMEOUT_MS_MIN,
)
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


def enum_value(v: Any) -> Any:
    """A column value as stored: the enum's value, or ``v`` itself when it is already plain."""
    return getattr(v, "value", v)


class RegistryVersionStatus(str, enum.Enum):
    """Shared by tool_versions, agent_versions and skill_versions."""

    DRAFT = "draft"
    REVIEW_FAILED = "review_failed"
    PUBLISHED = "published"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class ToolSideEffect(str, enum.Enum):
    READ = "read"
    WRITE = "write"


class Visibility(str, enum.Enum):
    """Shared by tool servers, agents and skills. A ``public`` item is visible
    to every tenant once it has something published."""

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
        server_default=Visibility.PUBLIC.value,
    )


class _Audited:
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    updated_by = Column(String(255), nullable=True)


class _Reviewed:
    review_comment = Column(Text, nullable=True)
    reviewed_by = Column(String(255), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(String(255), nullable=True)


class ToolServer(_Audited, Base):
    __tablename__ = "tool_servers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "name", name="uq_tool_servers_tenant_name", postgresql_nulls_not_distinct=True
        ),
        *_visibility_args("tool_servers", tenant_scoped_check=True),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=True, index=True)
    name = Column(String(128), nullable=False)
    source_type = Column(_enum(ToolSourceType, "tool_source_type"), nullable=False)
    # +1 whenever the server's settings or any of its tools' definitions change.
    version = Column(Integer, nullable=False, server_default=text("1"))
    # Connection settings, one shape per source_type (schemas/tool.py ServerConfig):
    # endpoint_url, openapi_doc, protocol_version, auth_header, auth_scheme. No secrets.
    config = Column(JSONB, nullable=False)
    visibility = visibility_column()
    status = Column(
        _enum(ToolServerStatus, "tool_server_status"),
        nullable=False,
        server_default=ToolServerStatus.ACTIVE.value,
    )
    # A tenant's keyed server: other tenants' calls use the owner's key when
    # they have none of their own.
    share_key = Column(Boolean, nullable=False, server_default=text("false"))


class ToolCredential(_Audited, Base):
    """The API key a tenant uses for one server; ``tenant_id`` NULL is the
    server's default key, used by a tenant that has none of its own."""

    __tablename__ = "tool_credentials"
    __table_args__ = (
        UniqueConstraint(
            "tool_server_id",
            "tenant_id",
            name="uq_tool_credentials_server_tenant",
            postgresql_nulls_not_distinct=True,
        ),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tool_server_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tool_servers.id", name="fk_tool_credentials_tool_server_id", ondelete="RESTRICT"),
        nullable=False,
    )
    tenant_id = Column(Integer, nullable=True)
    # The value sent in the server's auth_header, encrypted (core/crypto.py,
    # TOOL_CREDENTIAL_CONTEXT). Never returned by an API.
    api_key = Column(Text, nullable=False)
    rotated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Tool(_Audited, Base):
    """A tool of a server, by name; its definitions are its versions."""

    __tablename__ = "tools"
    __table_args__ = (UniqueConstraint("tool_server_id", "name", name="uq_tools_server_name"),)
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
    # Set while the server no longer lists the tool: no version of it is called.
    removed_at = Column(DateTime(timezone=True), nullable=True)


class ToolVersion(_Audited, _Reviewed, Base):
    """One definition of a tool. draft/review_failed versions are editable
    (output schema, limits); a published one only steps to deprecated, then
    retired (trigger registry_published_immutable). At most one draft or
    review_failed version per tool."""

    __tablename__ = "tool_versions"
    __table_args__ = (
        UniqueConstraint("tool_id", "version", name="uq_tool_versions_tool_version"),
        CheckConstraint(
            f"timeout_ms BETWEEN {TOOL_TIMEOUT_MS_MIN} AND {TOOL_TIMEOUT_MS_MAX}", name="ck_tool_versions_timeout_ms"
        ),
        CheckConstraint(
            f"max_output_bytes BETWEEN {TOOL_MAX_OUTPUT_BYTES_MIN} AND {TOOL_MAX_OUTPUT_BYTES_MAX}",
            name="ck_tool_versions_max_output_bytes",
        ),
        Index("ix_tool_versions_tool_id_status", "tool_id", "status"),
        Index(
            "uq_tool_versions_one_open",
            "tool_id",
            unique=True,
            postgresql_where=text("status IN ('draft', 'review_failed')"),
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
    # Required to publish: every result of the tool is checked against it.
    output_schema = Column(JSONB, nullable=True)
    http_binding = Column(JSONB, nullable=True)
    side_effect = Column(
        _enum(ToolSideEffect, "tool_side_effect"),
        nullable=False,
        server_default=ToolSideEffect.WRITE.value,
    )
    definition_hash = Column(String(64), nullable=False)
    timeout_ms = Column(Integer, nullable=False, server_default=text(str(TOOL_TIMEOUT_MS_DEFAULT)))
    max_output_bytes = Column(Integer, nullable=False, server_default=text(str(TOOL_MAX_OUTPUT_BYTES_DEFAULT)))
    status = Column(
        _enum(RegistryVersionStatus, "registry_version_status"),
        nullable=False,
        server_default=RegistryVersionStatus.DRAFT.value,
    )


class ToolTest(Base):
    """One test call of a tool version made for its review: the arguments,
    whether it passed (call succeeded and the output matches the output
    schema) and, if not, why. The output is returned to the tester and not
    stored. The newest test of the version's current definition decides
    whether it can be published."""

    __tablename__ = "tool_tests"
    __table_args__ = (Index("ix_tool_tests_tool_version_id_tested_at", "tool_version_id", "tested_at"),)
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tool_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tool_versions.id", name="fk_tool_tests_tool_version_id", ondelete="RESTRICT"),
        nullable=False,
    )
    # The tenant whose key the call used (NULL: the server's default key).
    tenant_id = Column(Integer, nullable=True)
    definition_hash = Column(String(64), nullable=False)
    arguments = Column(JSONB, nullable=False)
    passed = Column(Boolean, nullable=False)
    # Why it failed (the gateway's error code, or OUTPUT_SCHEMA_MISMATCH).
    error_code = Column(String(64), nullable=True)
    tested_by = Column(String(255), nullable=True)
    tested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
