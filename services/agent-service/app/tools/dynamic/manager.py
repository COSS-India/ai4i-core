"""Upload -> parse -> register; call -> isolated run.

Flow for POST /api/v1/agent/tools:
  1. parse_tools() reads the schema from the AST (no code runs).
  2. The script is saved to the store.
  3. Each method is added to the registry as `<tool_id>_<method>`.
  4. registry.version bumps, so the next chat rebuilds the graph and the LLM
     sees the new tools. No restart.

Each call runs harness.py in a fresh isolated process: the uploaded code never
runs inside the service process.
"""
import json
import logging
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.tools.dynamic import store
from app.tools.dynamic.harness import MARKER
from app.tools.dynamic.parser import MethodSpec, parse_tools
from app.tools.registry import registry
from app.tools.sandbox import run_isolated

logger = logging.getLogger(__name__)
HARNESS = str(Path(__file__).with_name("harness.py"))


def _caller(script: Path, method: str):
    async def call(**kwargs: Any) -> Any:
        res = await run_isolated([HARNESS, str(script), method], json.dumps(kwargs).encode())
        if res.timed_out:
            raise RuntimeError(f"timed out after {settings.python_tool_timeout_seconds}s")
        for line in reversed(res.stdout.splitlines()):
            if line.startswith(MARKER):
                return json.loads(line[len(MARKER):])
        tail = res.stderr.strip().splitlines()[-1:] or ["no result"]
        raise RuntimeError(tail[0][: settings.python_tool_max_output_chars])

    return call


def _register(tool_id: str, script: Path, specs: list[MethodSpec]) -> list[str]:
    registry.remove_dynamic(tool_id)  # replace on re-upload
    names = []
    for s in specs:
        name = f"{tool_id}_{s.method}"
        registry.add_dynamic(tool_id=tool_id, name=name, description=s.description,
                             parameters=s.parameters, call=_caller(script, s.method))
        names.append(name)
    return names


def install(tool_id: str, source: str) -> list[str]:
    store.path_for(tool_id)       # validate the id before anything else
    specs = parse_tools(source)   # raises ScriptError, nothing saved
    return _register(tool_id, store.save(tool_id, source), specs)


def uninstall(tool_id: str) -> list[str]:
    store.delete(tool_id)
    return registry.remove_dynamic(tool_id)


def load_all() -> dict[str, list[str]]:
    """Re-register every stored script at startup."""
    loaded = {}
    for tool_id in store.all_ids():
        path = store.path_for(tool_id)
        try:
            loaded[tool_id] = _register(tool_id, path, parse_tools(path.read_text()))
        except Exception:  # one bad script must not stop the service
            logger.exception("skipping dynamic tool %s", tool_id)
    return loaded
