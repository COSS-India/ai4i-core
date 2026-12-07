"""Every tool the OpenAI agent can call, in OpenAI's function-calling format.

  * admin API tools     -> tools/admin_apis_openai.py
  * execute_python      -> defined below, runs tools/python_exec.run_python
  * uploaded tools      -> tools/dynamic/openai_tools.py

Definitions are kept in the Responses-API shape (flat). The chat loop calls
/chat/completions, which wants the same fields nested under "function", so
`chat_completions_tools()` wraps them.
"""
import json
from typing import Any

from app.core.config import settings
from app.tools import admin_apis_openai
from app.tools.dynamic import openai_tools
from app.tools.python_exec import run_python

EXECUTE_PYTHON = {
    "type": "function",
    "name": "execute_python",
    "description": (
        "Run a short, self-contained Python 3 snippet and return what it prints. "
        "Use for calculations, aggregation or formatting over data you already have "
        "from other tools. Paste the data into the code as literals. Only the "
        "standard library is available, do not read files or use the network, and you "
        "must print() the result."
    ),
    "parameters": {
        "type": "object",
        "properties": {"code": {"type": "string", "description": "Python 3 source to run."}},
        "required": ["code"],
        "additionalProperties": False,
    },
    "strict": True,
}


def _builtin() -> list[dict[str, Any]]:
    return admin_apis_openai.TOOLS + ([EXECUTE_PYTHON] if settings.python_tool_enabled else [])


def definitions() -> list[dict[str, Any]]:
    """All tools, Responses-API shape: {"type", "name", "description", "parameters", "strict"}."""
    return _builtin() + openai_tools.definitions()


def origin(name: str) -> str:
    """"builtin" or the uploaded tool id the function came from."""
    return openai_tools.origin(name) or "builtin"


def chat_completions_tools() -> list[dict[str, Any]]:
    """The same tools in the /chat/completions shape: {"type": "function", "function": {...}}."""
    return [{"type": "function", "function": {k: v for k, v in d.items() if k != "type"}}
            for d in definitions()]


async def call_tool(name: str, arguments: str | dict[str, Any]) -> Any:
    """Run one tool call from the model. `arguments` is the JSON string the API returns."""
    if name in admin_apis_openai.HANDLERS:
        return await admin_apis_openai.call_tool(name, arguments)
    if name == "execute_python" and settings.python_tool_enabled:
        args = json.loads(arguments) if isinstance(arguments, str) else arguments
        return await run_python(args["code"])
    return await openai_tools.call_tool(name, arguments)  # raises on an unknown name
