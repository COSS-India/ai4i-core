"""SQLAlchemy ORM models for the tool and agent registry (agentic framework),
in ai4iplatform_core, schema public.

tool_servers → tools describe registered tools, with tool_credentials (one key
per server and tenant) and tool_tests (review test calls). agents →
agent_versions → agent_tools bind an agent version to tools, and
agent_version_tests record its review tests; skills → skill_versions →
agent_skills do the same for skills.
"""

from app.registry.models.agent import Agent, AgentStatus, AgentTool, AgentVersion, AgentVersionTest
from app.registry.models.skill import AgentSkill, Skill, SkillStatus, SkillVersion
from app.registry.models.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolServer,
    ToolServerStatus,
    ToolSideEffect,
    ToolSourceType,
    ToolVersion,
    ToolTest,
    Visibility,
)

__all__ = [
    "Agent",
    "AgentSkill",
    "AgentStatus",
    "AgentTool",
    "AgentVersion",
    "AgentVersionTest",
    "RegistryVersionStatus",
    "Skill",
    "SkillStatus",
    "SkillVersion",
    "Tool",
    "ToolCredential",
    "ToolServer",
    "ToolServerStatus",
    "ToolSideEffect",
    "ToolSourceType",
    "ToolVersion",
    "ToolTest",
    "Visibility",
]
