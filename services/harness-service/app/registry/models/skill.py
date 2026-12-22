"""ORM models for skills: skills, skill_versions and agent_skill_bindings.

``tenant_id`` NULL marks a platform-global skill (ADMIN only). skill_versions
share ``registry_version_status`` and the ``registry_published_immutable``
trigger with tool_versions: once published, a version's content never changes.
agent_skill_bindings change only while their agent version is a draft
(``registry_bindings_immutable`` trigger, shared with agent_tool_bindings).
"""

import enum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from app.registry.models.base import Base
from app.registry.models.tool import (
    RegistryVersionStatus,
    _Audited,
    _enum,
    _visibility_args,
    visibility_column,
)

SKILL_NAME_PATTERN = r"^[a-z0-9-]{1,64}$"
SKILL_DESCRIPTION_MAX_CHARS = 1024


class SkillStatus(str, enum.Enum):
    ACTIVE = "active"
    RETIRED = "retired"


class Skill(_Audited, Base):
    __tablename__ = "skills"
    __table_args__ = (
        Index(
            "uq_skills_tenant_name_active",
            "tenant_id",
            "name",
            unique=True,
            postgresql_where=text("status = 'active'"),
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(f"name ~ '{SKILL_NAME_PATTERN}'", name="ck_skills_name"),
        *_visibility_args("skills", tenant_scoped_check=True),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(Integer, nullable=True, index=True)
    name = Column(String(64), nullable=False)
    status = Column(_enum(SkillStatus, "skill_status"), nullable=False, server_default=SkillStatus.ACTIVE.value)
    visibility = visibility_column()


class SkillVersion(_Audited, Base):
    __tablename__ = "skill_versions"
    __table_args__ = (
        UniqueConstraint("skill_id", "version", name="uq_skill_versions_skill_version"),
        Index("ix_skill_versions_skill_id_status", "skill_id", "status"),
    )
    __mapper_args__ = {"eager_defaults": True}

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    skill_id = Column(
        UUID(as_uuid=True),
        ForeignKey("skills.id", name="fk_skill_versions_skill_id", ondelete="RESTRICT"),
        nullable=False,
    )
    version = Column(Integer, nullable=False)
    description = Column(String(SKILL_DESCRIPTION_MAX_CHARS), nullable=False)
    content = Column(Text, nullable=False)
    content_hash = Column(String(64), nullable=False)
    status = Column(
        _enum(RegistryVersionStatus, "registry_version_status"),
        nullable=False,
        server_default=RegistryVersionStatus.DRAFT.value,
    )
    published_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(String(255), nullable=True)


class AgentSkillBinding(_Audited, Base):
    __tablename__ = "agent_skill_bindings"
    __table_args__ = (
        UniqueConstraint("agent_version_id", "skill_name", name="uq_agent_skill_bindings_name"),
        Index("ix_agent_skill_bindings_skill_version_id", "skill_version_id"),
    )
    __mapper_args__ = {"eager_defaults": True}

    agent_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "agent_versions.id", name="fk_agent_skill_bindings_agent_version_id", ondelete="RESTRICT"
        ),
        primary_key=True,
    )
    skill_version_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "skill_versions.id", name="fk_agent_skill_bindings_skill_version_id", ondelete="RESTRICT"
        ),
        primary_key=True,
    )
    # skills.name, copied so the database keeps names unique within one agent
    # version. A skill's name never changes.
    skill_name = Column(String(64), nullable=False)
    # True when the draft named no version; publish re-points the binding at
    # the skill's latest published version.
    pin_latest = Column(Boolean, nullable=False, server_default=text("false"))
