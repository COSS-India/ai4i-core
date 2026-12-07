"""Upload -> parse -> load -> register; call -> in-process, like Open WebUI.

Flow for POST /api/v1/agent/tools:
  1. parse_tools() reads the schema from the AST.
  2. _load() executes the script in the service process and creates one
     Tools() instance (Open WebUI: plugin.py load_tool_module_by_id). A script
     that fails to load gets a 422 and is not saved.
  3. The script is saved to the store.
  4. Each method is added to the registry as `<tool_id>_<method>`; its
     coroutine calls the bound method directly (Open WebUI: tools.py
     get_async_tool_function_and_apply_extra_params).
  5. registry.version bumps, so the next chat rebuilds the graph and the LLM
     sees the new tools. No restart.

WARNING: uploaded code runs INSIDE the service process, with its env vars
(LLM_API_KEY ...), memory and event loop. A bad script can read secrets, hang
or crash the service. Only trusted admins should be able to upload.
The previous isolated-process call path is kept, commented out, below.
"""
import asyncio
import inspect
import logging
import types
from typing import Any, Callable

from app.tools.dynamic.store import langchain_store as store
from app.tools.dynamic.parser import MethodSpec, ScriptError, parse_tools
from app.tools.registry import registry

logger = logging.getLogger(__name__)


def _load(tool_id: str, source: str, path: Any = None) -> Any:
    """Run the script in a fresh module namespace and return its Tools() instance.
    `path` is only the module's __file__ (tracebacks); defaults to this store's file."""
    module = types.ModuleType(f"agent_tool_{tool_id}")
    module.__file__ = str(path or store.path_for(tool_id))
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
        return module.Tools()
    except Exception as exc:
        raise ScriptError(f"script failed to load: {type(exc).__name__}: {exc}") from exc


def _caller(fn: Callable[..., Any]):
    """Wrap a bound Tools() method as the tool's coroutine."""
    async def call(**kwargs: Any) -> Any:
        if inspect.iscoroutinefunction(fn):
            return await fn(**kwargs)
        # Sync method: run it in a worker thread so it doesn't block the event loop.
        return await asyncio.to_thread(fn, **kwargs)

    return call


# ── Isolated-process call path (disabled) ──
# Each call ran harness.py in a fresh, resource-limited child process with an
# empty env, so uploaded code never ran inside the service. To restore it:
# uncomment this, call _isolated_caller(script_path, s.method) in _register
# instead of _caller(getattr(tools, s.method)), and drop _load().
#
# import json
# from pathlib import Path
# from app.core.config import settings
# from app.tools.dynamic.harness import MARKER
# from app.tools.sandbox import run_isolated
#
# HARNESS = str(Path(__file__).with_name("harness.py"))
#
#
# def _isolated_caller(script: Path, method: str):
#     async def call(**kwargs: Any) -> Any:
#         res = await run_isolated([HARNESS, str(script), method], json.dumps(kwargs).encode())
#         if res.timed_out:
#             raise RuntimeError(f"timed out after {settings.python_tool_timeout_seconds}s")
#         for line in reversed(res.stdout.splitlines()):
#             if line.startswith(MARKER):
#                 return json.loads(line[len(MARKER):])
#         tail = res.stderr.strip().splitlines()[-1:] or ["no result"]
#         raise RuntimeError(tail[0][: settings.python_tool_max_output_chars])
#
#     return call


def _register(tool_id: str, tools: Any, specs: list[MethodSpec]) -> list[str]:
    registry.remove_dynamic(tool_id)  # replace on re-upload
    names = []
    for s in specs:
        name = f"{tool_id}_{s.method}"
        registry.add_dynamic(tool_id=tool_id, name=name, description=s.description,
                             parameters=s.parameters, call=_caller(getattr(tools, s.method)))
        names.append(name)
    return names


def install(tool_id: str, source: str) -> list[str]:
    store.path_for(tool_id)       # validate the id before anything else
    specs = parse_tools(source)   # raises ScriptError, nothing saved
    tools = _load(tool_id, source)  # raises ScriptError, nothing saved
    store.save(tool_id, source)
    return _register(tool_id, tools, specs)


def uninstall(tool_id: str) -> list[str]:
    store.delete(tool_id)
    return registry.remove_dynamic(tool_id)


def load_all() -> dict[str, list[str]]:
    """Re-register every stored script at startup."""
    loaded = {}
    for tool_id in store.all_ids():
        try:
            source = store.path_for(tool_id).read_text()
            loaded[tool_id] = _register(tool_id, _load(tool_id, source), parse_tools(source))
        except Exception:  # one bad script must not stop the service
            logger.exception("skipping dynamic tool %s", tool_id)
    return loaded
