"""ORM models for the agent registry: agents, agent_versions,
agent_tool_bindings, and the append-only registry_audit.

Published agent_versions are immutable (service layer + the
``registry_published_immutable`` trigger), and so are their bindings
(``registry_bindings_immutable`` trigger: bindings change only while the
version is a draft).
"""

import enum
import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from app.registry.models.base import Base
from app.registry.models.tool import (
    RegistryVersionStatus,
    _Audited,
    _enum,
    _visibility_args,
    visibility_column,
)


class AgentStatus(str, enum.Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"


class ApprovalMode(str, enum.Enum):
    NEVER = "never"


class RegistryAuditAction(str, enum.Enum):
    CREATE = "create"
    UPDATE = "update"
    PUBLISH = "publish"
    DEPRECATE = "deprecate"
    RETIRE = "retire"
    SUSPEND = "suspend"
    ACTIVATE = "activate"
    BLOCK = "block"
    UNBLOCK = "unblock"


class Agent(_Audited, Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_agents_tenant_name"),
        # Agents are never platform-global, so no tenant CHECK.
        *_visibility_args("agents", tenant_scoped_check=False),
    )
    __mapper_args__ = {"eager_defaults": True}

    # Also the agent principal id carried in run tokens.
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=False, index=True)
    name = Column(String(64), nullable=False)
    status = Column(
        _enum(AgentStatus, "agent_status"), nullable=False, server_default=AgentStatus.ACTIVE.value
    )
    visibility = visibility_column()


class AgentVersion(_Audited, Base):
    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("agent_id", "version", name="uq_agent_versions_agent_version"),
        Index("ix_agent_versions_agent_id_status", "agent_id", "status"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(
        UUID(as_uuid=True),
        ForeignKey("agents.id", name="fk_agent_versions_agent_id", ondelete="RESTRICT"),
        nullable=False,
    )
    version = Column(Integer, nullable=False)
    spec = Column(JSONB, nullable=False)
    # mm_services.service_id; checked at publish (published + tool-capable model).
    model_service_id = Column(String(255), nullable=False)
    spec_hash = Column(String(64), nullable=True)
    status = Column(
        _enum(RegistryVersionStatus, "registry_version_status"),
        nullable=False,
        server_default=RegistryVersionStatus.DRAFT.value,
    )
    published_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(String(255), nullable=True)
    # The model's tool capability when the version was published (model management, platform-core).
    supports_tools = Column(Boolean, nullable=False, server_default=text("false"))
    supports_parallel_tool_calls = Column(Boolean, nullable=False, server_default=text("false"))


class AgentToolBinding(_Audited, Base):
    __tablename__ = "agent_tool_bindings"
    __table_args__ = (Index("ix_agent_tool_bindings_tool_version_id", "tool_version_id"),)
    __mapper_args__ = {"eager_defaults": True}

    agent_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "agent_versions.id", name="fk_agent_tool_bindings_agent_version_id", ondelete="RESTRICT"
        ),
        primary_key=True,
    )
    # The name the model sees; the primary key makes it unique per agent version.
    exposed_name = Column(String(64), primary_key=True)
    tool_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "tool_versions.id", name="fk_agent_tool_bindings_tool_version_id", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    # NULL = not set. Publish requires an explicit 'never' on every write tool.
    approval_mode = Column(_enum(ApprovalMode, "approval_mode"), nullable=True)
    arg_constraints = Column(JSONB, nullable=True)


class RegistryAudit(Base):
    __tablename__ = "registry_audit"
    __table_args__ = (Index("ix_registry_audit_entity", "entity_type", "entity_id"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_type = Column(String(32), nullable=False)
    entity_id = Column(UUID(as_uuid=True), nullable=False)
    tenant_id = Column(Integer, nullable=True, index=True)
    action = Column(_enum(RegistryAuditAction, "registry_audit_action"), nullable=False)
    actor = Column(String(255), nullable=True)
    before = Column(JSONB, nullable=True)
    after = Column(JSONB, nullable=True)
    at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
