"""ORM models for the agent registry: agents, agent_versions, agent_tools and
agent_version_tests.

A version is edited while it is a draft (or review_failed, which an edit
returns to draft); it is published by an approving review after a passing
test. Published versions are immutable (service layer + the
``registry_published_immutable`` trigger), and so are their tools
(``registry_bindings_immutable`` trigger: they change only while the version
is a draft).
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
    _Reviewed,
    _visibility_args,
    visibility_column,
)


class AgentStatus(str, enum.Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"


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


class AgentVersion(_Audited, _Reviewed, Base):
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


class AgentTool(_Audited, Base):
    __tablename__ = "agent_tools"
    __table_args__ = (Index("ix_agent_tools_tool_version_id", "tool_version_id"),)
    __mapper_args__ = {"eager_defaults": True}

    agent_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("agent_versions.id", name="fk_agent_tools_agent_version_id", ondelete="RESTRICT"),
        primary_key=True,
    )
    # The name the model sees; the primary key makes it unique per agent version.
    exposed_name = Column(String(64), primary_key=True)
    tool_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("tool_versions.id", name="fk_agent_tools_tool_version_id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Bound without a version: a draft follows the tool's latest published
    # version and publishing the agent pins it (as agent_skills.pin_latest).
    pin_latest = Column(Boolean, nullable=False, server_default=text("false"))


class AgentVersionTest(Base):
    """One test of an agent version for its review: each of its tools called
    once. ``spec_hash`` is the version's hash when tested, so a later edit
    needs a new test."""

    __tablename__ = "agent_version_tests"
    __table_args__ = (
        Index("ix_agent_version_tests_agent_version_id_tested_at", "agent_version_id", "tested_at"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey("agent_versions.id", name="fk_agent_version_tests_agent_version_id", ondelete="RESTRICT"),
        nullable=False,
    )
    spec_hash = Column(String(64), nullable=False)
    passed = Column(Boolean, nullable=False)
    # One entry per tool: exposed_name, tool_id, arguments, passed and the result.
    results = Column(JSONB, nullable=False)
    tested_by = Column(String(255), nullable=True)
    tested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
