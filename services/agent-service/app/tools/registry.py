"""Tool registry: the one list of tools the agent can call.

Tools are plain LangChain tools; the registry only collects them.
  * Built-in tools use LangChain's `@tool` (schema from type hints, description
    from the docstring) and are added with `@registry.add`:

        @registry.add
        @tool
        async def list_tiers(...) -> dict:
            \"\"\"...\"\"\"

  * Uploaded tools are added with `registry.add_dynamic(...)`. There is no
    in-process function to decorate: the schema is parsed from the script
    (tools/dynamic/parser.py) and the call runs it in an isolated process.

Tracing is not done here: graph/trace.py's callback handler records every
tool run. Errors are turned into messages for the LLM by ToolNode.
`version` bumps on every change so the graph knows to rebuild.
"""
from typing import Any, Awaitable, Callable

from langchain_core.tools import BaseTool, StructuredTool


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._origin: dict[str, str] = {}  # tool name -> "builtin" | uploaded tool id
        self.version = 0

    def add(self, tool: BaseTool, origin: str = "builtin") -> BaseTool:
        """Register a tool. Returns it, so it can be stacked on `@tool`."""
        if self._origin.get(tool.name, origin) != origin:
            raise ValueError(f"tool name {tool.name!r} is already taken by {self._origin[tool.name]}")
        self._tools[tool.name] = tool
        self._origin[tool.name] = origin
        self.version += 1
        return tool

    def add_dynamic(self, *, tool_id: str, name: str, description: str,
                    parameters: dict[str, Any], call: Callable[..., Awaitable[Any]]) -> None:
        self.add(StructuredTool.from_function(
            coroutine=call,
            name=name,
            description=description,
            args_schema=parameters,  # plain JSON schema, no pydantic model
        ), origin=tool_id)

    def remove_dynamic(self, tool_id: str) -> list[str]:
        names = [n for n, origin in self._origin.items() if origin == tool_id]
        for n in names:
            del self._tools[n]
            del self._origin[n]
        if names:
            self.version += 1
        return names

    def all(self) -> list[BaseTool]:
        return list(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools)

    def origin(self, name: str) -> str:
        return self._origin[name]


registry = ToolRegistry()
