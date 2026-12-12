"""Refresh planning: compares a server's discovered definitions with what is
stored and decides which tools/versions to create and which tools to block.

Rules:
- A discovered tool with no stored row becomes a new tool with a draft v1.
- A definition whose hash differs from the tool's latest version becomes a
  new draft version.
- A tool is blocked when the discovered hash differs from its latest
  published (or deprecated) version's hash, or when it is no longer
  discovered at all. Blocking applies to active tools only; a blocked tool
  is unblocked only by publishing a version.
- Retired tools are left alone.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from uuid import UUID

from app.core.exceptions import AppError
from app.schemas.agent_registry.tool import DiscoveredTool
from app.services.agent_registry.hashing import definition_hash

_INVALID_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


def tool_name(upstream_name: str) -> str:
    """tools.name (``^[a-zA-Z0-9_-]{1,64}$``) derived from the upstream name."""
    return _INVALID_NAME_CHARS.sub("_", upstream_name)[:64]


@dataclass(frozen=True)
class StoredTool:
    tool_id: UUID
    name: str
    status: str
    latest_version: int
    latest_hash: str
    latest_published_hash: Optional[str]


@dataclass(frozen=True)
class Discovered:
    name: str
    definition_hash: str
    tool: DiscoveredTool


@dataclass
class RefreshPlan:
    new_tools: List[Discovered] = field(default_factory=list)
    # (stored tool, next version number, definition)
    new_versions: List[tuple] = field(default_factory=list)
    # (stored tool, reason)
    blocks: List[tuple] = field(default_factory=list)


def index_discovered(tools: List[DiscoveredTool]) -> Dict[str, Discovered]:
    """Key discovered tools by their derived tools.name; two upstream names
    that map to the same name are rejected rather than merged."""
    indexed: Dict[str, Discovered] = {}
    for tool in tools:
        name = tool_name(tool.upstream_name)
        if name in indexed:
            raise AppError(
                f"Upstream tools '{indexed[name].tool.upstream_name}' and '{tool.upstream_name}' "
                f"both map to tool name '{name}'.",
                code="TOOL_NAME_COLLISION",
                status_code=422,
            )
        indexed[name] = Discovered(name=name, definition_hash=definition_hash(tool.definition()), tool=tool)
    return indexed


def plan_refresh(stored: List[StoredTool], discovered: Dict[str, Discovered]) -> RefreshPlan:
    plan = RefreshPlan()
    by_name = {s.name: s for s in stored}

    for name, d in discovered.items():
        s = by_name.get(name)
        if s is None:
            plan.new_tools.append(d)
            continue
        if s.status == "retired":
            continue
        if d.definition_hash != s.latest_hash:
            plan.new_versions.append((s, s.latest_version + 1, d))
        if (
            s.status == "active"
            and s.latest_published_hash is not None
            and d.definition_hash != s.latest_published_hash
        ):
            plan.blocks.append((s, "definition_changed"))

    for s in stored:
        if s.name not in discovered and s.status == "active":
            plan.blocks.append((s, "removed_upstream"))

    return plan
