"""POC question 1: run Python code as a registered tool.

The LLM writes the code; we run it in an isolated process (see sandbox.py) and
return stdout/stderr. Typical use: arithmetic or aggregation over numbers
another tool returned ("what % of the budget is used across these tenants").
"""
from langchain_core.tools import tool

from app.core.config import settings
from app.tools.registry import registry
from app.tools.sandbox import run_isolated


async def run_python(code: str) -> str:
    max_chars = settings.python_tool_max_output_chars
    res = await run_isolated(["-c", code])
    if res.timed_out:
        return f"Timed out after {settings.python_tool_timeout_seconds}s"
    result = f"exit_code={res.returncode}\n"
    if res.stdout:
        result += "stdout:\n" + res.stdout[:max_chars]
    if res.stderr:
        result += "\nstderr:\n" + res.stderr[:max_chars]
    return result


@tool
async def execute_python(code: str) -> str:
    """Run a short, self-contained Python 3 snippet and return what it prints.
    Use for calculations, aggregation or formatting over data you already have
    from other tools. Paste the data into the code as literals. Only the
    standard library is available, do not read files or use the network, and you
    must print() the result."""
    return await run_python(code)


if settings.python_tool_enabled:
    registry.add(execute_python)
