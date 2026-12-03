"""Runs INSIDE the isolated child process, never imported by the service.

NOT USED while uploaded tools run in-process (see manager.py). Kept for the
isolated call path that is commented out there.

    python -I harness.py <script_path> <method>   (JSON kwargs on stdin)

Loads the uploaded script, calls Tools().<method>(**kwargs) and prints the
result as one JSON line after a marker, so the script's own print() output
cannot be mistaken for the result.
"""
import asyncio
import importlib.util
import inspect
import json
import sys

MARKER = "__AGENT_TOOL_RESULT__"


def main() -> None:
    path, method = sys.argv[1], sys.argv[2]
    kwargs = json.loads(sys.stdin.read() or "{}")
    spec = importlib.util.spec_from_file_location("uploaded_tool", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = getattr(module.Tools(), method)(**kwargs)
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    print(MARKER + json.dumps(result, default=str))


if __name__ == "__main__":
    main()
