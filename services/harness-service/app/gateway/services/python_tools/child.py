"""Entry point of the isolated child process; never imported by the service.

    python -I child.py <script_path>      (request JSON on stdin)

Request: {"mode": "call", "method": "...", "arguments": {...}}
      or {"mode": "check", "methods": ["...", ...]}  (load the script, create
         Tools() and confirm each method is callable, without calling one).

Prints one line, MARKER + JSON, on the real stdout:
    {"ok": true, "result": "<text>", "logs": "..."}
    {"ok": false, "error": "ValueError: ...", "traceback": "...", "logs": "..."}
The script's own print() output goes to "logs" (capped), so it can't be
mistaken for the result. A str result is returned as is; anything else as JSON.

Standard library only: -I keeps this file's directory off sys.path.
"""

import asyncio
import contextlib
import importlib.util
import inspect
import io
import json
import os
import sys
import traceback

MARKER = "__AI4I_PYTHON_TOOL_RESULT__"
LOGS_MAX_CHARS = 8192
TRACEBACK_MAX_CHARS = 4000


class _CappedLog(io.TextIOBase):
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        room = LOGS_MAX_CHARS - self.size
        if room > 0:
            self.parts.append(s[:room])
            self.size += min(len(s), room)
        return len(s)

    def text(self) -> str:
        return "".join(self.parts)


def _emit(payload: dict) -> None:
    out = sys.__stdout__
    out.write("\n" + MARKER + json.dumps(payload, default=str, ensure_ascii=False) + "\n")
    out.flush()


def _script_traceback(exc: BaseException, script: str) -> str:
    """The traceback's frames that are in the script, with the file shown by its base name."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == script]
    for f in frames:
        f.filename = os.path.basename(script)
    lines = traceback.format_list(frames) + traceback.format_exception_only(type(exc), exc)
    return "".join(lines)[-TRACEBACK_MAX_CHARS:]


def _run(script: str, request: dict):
    spec = importlib.util.spec_from_file_location("tool", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tools_cls = getattr(module, "Tools", None)
    if not isinstance(tools_cls, type):
        raise TypeError("the script must define `class Tools:`")
    tools = tools_cls()
    if request.get("mode") == "check":
        missing = [m for m in request.get("methods", []) if not callable(getattr(tools, m, None))]
        if missing:
            raise AttributeError(f"Tools() has no callable method(s): {', '.join(missing)}")
        return None
    method = getattr(tools, request["method"])
    result = method(**(request.get("arguments") or {}))
    if inspect.isawaitable(result):
        awaitable = result

        async def wait():
            return await awaitable

        result = asyncio.run(wait())
    return result


def main() -> None:
    script = os.path.abspath(sys.argv[1])
    logs = _CappedLog()
    try:
        request = json.loads(sys.stdin.read() or "{}")
        with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
            result = _run(script, request)
        text = result if isinstance(result, str) else json.dumps(result, default=str, ensure_ascii=False)
        _emit({"ok": True, "result": text, "logs": logs.text()})
    except BaseException as exc:  # SystemExit and KeyboardInterrupt from the script too
        _emit(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                "traceback": _script_traceback(exc, script),
                "logs": logs.text(),
            }
        )


if __name__ == "__main__":
    main()
