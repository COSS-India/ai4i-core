"""Refresh planning: compares a server's discovered definitions with its
stored tools and their versions.

- A discovered tool with no stored row becomes a new tool with a draft
  version 1.
- A changed definition updates the tool's draft or review_failed version, or
  else becomes a new draft version; published versions are never changed.
- A stored tool no longer discovered is marked removed: no version of it is
  called or offered to new agents, and agents bound to it keep their binding.
  Its versions are unchanged, so it works again once discovered again.
- A tool whose versions are all retired gets a new draft version when it is
  discovered again.
- An output schema the owner set is kept when the upstream gives none, so
  a refresh never undoes it.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ai4i_core.exceptions import AppError

from app.registry.models.tool import RegistryVersionStatus, enum_value
from app.registry.repositories.visibility import OPEN_VERSION_STATUSES
from app.registry.schemas.tool import DiscoveredTool
from app.registry.services.hashing import definition_hash

_INVALID_NAME_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


MAX_TOOLS_PER_SERVER = 500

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
    # (tool, its open version to update or None for a new version, the version
    # the definition is compared with and copied from, the new definition)
    changed: List[tuple] = field(default_factory=list)
    # Tools no longer discovered, and removed ones discovered again.
    removed: List = field(default_factory=list)
    restored: List = field(default_factory=list)


def _discovered(name: str, tool: DiscoveredTool) -> Discovered:
    return Discovered(name=name, definition_hash=definition_hash(tool.definition()), tool=tool)


def index_discovered(tools: List[DiscoveredTool]) -> Dict[str, Discovered]:
    """Key discovered tools by their derived tools.name; two upstream names
    that map to the same name are rejected rather than merged."""
    if len(tools) > MAX_TOOLS_PER_SERVER:
        raise AppError(
            f"The server lists {len(tools)} tools; at most {MAX_TOOLS_PER_SERVER} are supported.",
            code="TOO_MANY_TOOLS",
            status_code=422,
        )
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


def plan_refresh(stored: List[tuple], discovered: Dict[str, Discovered]) -> RefreshPlan:
    """``stored``: (Tool, its versions newest first) for each of the server's tools."""
    plan = RefreshPlan()
    by_name = {tool.name: (tool, versions) for tool, versions in stored}
    for name, d in discovered.items():
        found = by_name.get(name)
        if found is None:
            plan.new_tools.append(d)
            continue
        tool, versions = found
        if tool.removed_at is not None:
            plan.restored.append(tool)
        open_version = next((v for v in versions if enum_value(v.status) in OPEN_VERSION_STATUSES), None)
        base = open_version or versions[0]
        effective = keep_output_schema(d, base.output_schema)
        all_retired = all(enum_value(v.status) == RegistryVersionStatus.RETIRED.value for v in versions)
        if effective.definition_hash != base.definition_hash or all_retired:
            plan.changed.append((tool, open_version, base, effective))
    plan.removed = [tool for tool, _versions in stored if tool.name not in discovered and tool.removed_at is None]
    return plan
