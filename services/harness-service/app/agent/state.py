"""Graph state: the conversation, and the task each tool call runs as."""

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


# Node names are stored in every checkpoint (pending tasks name their node):
# renaming one breaks resuming runs and continuing threads.
LLM_NODE = "llm"
TOOL_NODE = "tool"


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


class ToolTask(TypedDict):
    """One tool call of an LLM turn, run as its own task (``Send``)."""

    call: dict
    invalid: bool
