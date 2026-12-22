"""Refresh planning: compares a server's discovered definitions with its
stored tools.

- A discovered tool with no stored row becomes a new draft tool.
- A stored tool whose discovered definition differs is updated in place; the
  caller sends it back to draft for a new review (a disabled tool stays
  disabled).
- A stored tool no longer discovered is disabled.
- An output schema the owner set is kept when the upstream gives none, so
  a refresh never undoes it.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ai4i_core.exceptions import AppError

from app.registry.schemas.tool import DiscoveredTool
from app.registry.services.hashing import definition_hash

_INVALID_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


def tool_name(upstream_name: str) -> str:
    """tools.name (``^[a-zA-Z0-9_-]{1,64}$``) derived from the upstream name."""
    return _INVALID_NAME_CHARS.sub("_", upstream_name)[:64]


@dataclass(frozen=True)
class Discovered:
    name: str
    definition_hash: str
    tool: DiscoveredTool


@dataclass
class RefreshPlan:
    new_tools: List[Discovered] = field(default_factory=list)
    # (stored tool, its new definition)
    changed: List[tuple] = field(default_factory=list)
    removed: List = field(default_factory=list)


def _discovered(name: str, tool: DiscoveredTool) -> Discovered:
    return Discovered(name=name, definition_hash=definition_hash(tool.definition()), tool=tool)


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
        indexed[name] = _discovered(name, tool)
    return indexed


def keep_output_schema(d: Discovered, stored_output_schema: Optional[dict]) -> Discovered:
    """``d`` with the stored output schema when the upstream gives none."""
    if d.tool.output_schema is not None or stored_output_schema is None:
        return d
    return _discovered(d.name, d.tool.model_copy(update={"output_schema": stored_output_schema}))


def plan_refresh(stored: List, discovered: Dict[str, Discovered]) -> RefreshPlan:
    """``stored``: the server's Tool rows."""
    plan = RefreshPlan()
    by_name = {t.name: t for t in stored}
    for name, d in discovered.items():
        tool = by_name.get(name)
        if tool is None:
            plan.new_tools.append(d)
            continue
        effective = keep_output_schema(d, tool.output_schema)
        if effective.definition_hash != tool.definition_hash:
            plan.changed.append((tool, effective))
    for tool in stored:
        if tool.name not in discovered and getattr(tool.status, "value", tool.status) != "disabled":
            plan.removed.append(tool)
    return plan
