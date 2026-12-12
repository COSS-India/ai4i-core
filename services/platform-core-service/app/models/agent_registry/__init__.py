"""
SQLAlchemy ORM models for the tool and agent registry (agentic framework).

tool_servers → tools → tool_versions describe registered tools;
agents → agent_versions → agent_tool_bindings pin an agent version to
specific tool versions. registry_audit is append-only.
"""

from app.models.agent_registry.agent import (
    Agent,
    AgentStatus,
    AgentToolBinding,
    AgentVersion,
    ApprovalMode,
    RegistryAudit,
    RegistryAuditAction,
)
from app.models.agent_registry.tool import (
    RegistryVersionStatus,
    Tool,
    ToolCredential,
    ToolCredentialKind,
    ToolServer,
    ToolServerStatus,
    ToolSideEffect,
    ToolSourceType,
    ToolStatus,
    ToolVersion,
)

__all__ = [
    "Agent",
    "AgentStatus",
    "AgentToolBinding",
    "AgentVersion",
    "ApprovalMode",
    "RegistryAudit",
    "RegistryAuditAction",
    "RegistryVersionStatus",
    "Tool",
    "ToolCredential",
    "ToolCredentialKind",
    "ToolServer",
    "ToolServerStatus",
    "ToolSideEffect",
    "ToolSourceType",
    "ToolStatus",
    "ToolVersion",
]
