"""Run a custom Python tool in an isolated child process.

Each call starts ``python -I child.py <script>`` in a fresh temporary
directory with:
  * an empty environment (no service secrets: database, encryption key, LLM keys),
    plus HTTP(S)_PROXY when EGRESS_PROXY_URL is set, so well-behaved HTTP
    clients go through the egress proxy;
  * OS limits: address space (PYTHON_TOOL_MEMORY_MB), CPU seconds, open files,
    file size, no core dumps;
  * its own session, killed as a group when the call ends, so a process the
    script starts does not outlive it;
  * the call's timeout, and a cap on the bytes read back.

The service never imports or executes the script itself.

NOT a complete sandbox: the child runs as the service's user and can open
network connections and read files that user can read. Running it in a
separate container with no network and a read-only root (gVisor, Firecracker)
is the next step before fully untrusted code.
"""

import asyncio
import json
import logging
import math
import os
import signal
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.gateway.services.python_tools.child import MARKER

logger = logging.getLogger(__name__)

CHILD = str(Path(__file__).with_name("child.py"))
_STDERR_MAX_BYTES = 16 * 1024
_READ_CHUNK = 64 * 1024
_OPEN_FILES = 64
_FILE_SIZE_BYTES = 8 * 1024 * 1024


@dataclass
class RunResult:
    ok: bool
    # The method's result (ok) or the error with the script's traceback (not ok).
    output: str
    logs: str = ""
    timed_out: bool = False
    # The child wrote more than max_output_bytes; it was stopped.
    too_large: bool = False


class _TooLarge(Exception):
    pass


async def _read_capped(stream: asyncio.StreamReader, cap: int, *, strict: bool) -> bytes:
    """Up to ``cap`` bytes of ``stream``; past that raises _TooLarge (strict) or keeps draining."""
    data = bytearray()
    while chunk := await stream.read(_READ_CHUNK):
        if len(data) + len(chunk) > cap:
            if strict:
                raise _TooLarge()
            data.extend(chunk[: cap - len(data)])
        else:
            data.extend(chunk)
    return bytes(data)


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class PythonRunner:
    def __init__(
        self,
        *,
        memory_mb: int = 512,
        max_output_bytes: int = 2 * 1024 * 1024,
        proxy_url: Optional[str] = None,
        python: str = sys.executable,
    ):
        self._memory_bytes = memory_mb * 1024 * 1024
        self._max_output_bytes = max_output_bytes
        self._python = python
        self._env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"}
        if proxy_url:
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                self._env[key] = proxy_url

    async def call(self, code: str, method: str, arguments: dict[str, Any], timeout_s: float) -> RunResult:
        return await self._run(code, {"mode": "call", "method": method, "arguments": arguments}, timeout_s)

    async def check(self, code: str, methods: list[str], timeout_s: float) -> RunResult:
        """Load the script and create Tools() without calling a method: catches
        import errors and a failing __init__ before the tools are registered."""
        return await self._run(code, {"mode": "check", "methods": methods}, timeout_s)

    def _limits(self, timeout_s: float):
        cpu = max(1, math.ceil(timeout_s)) + 1
        memory = self._memory_bytes

        def apply() -> None:  # runs in the child between fork and exec
            import resource

            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
            resource.setrlimit(resource.RLIMIT_NOFILE, (_OPEN_FILES, _OPEN_FILES))
            resource.setrlimit(resource.RLIMIT_FSIZE, (_FILE_SIZE_BYTES, _FILE_SIZE_BYTES))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        return apply

    async def _run(self, code: str, request: dict[str, Any], timeout_s: float) -> RunResult:
        with tempfile.TemporaryDirectory(prefix="pytool-") as workdir:
            script = Path(workdir) / "tool.py"
            script.write_text(code, encoding="utf-8")
            proc = await asyncio.create_subprocess_exec(
                self._python,
                "-I",
                CHILD,
                str(script),
                cwd=workdir,
                env={**self._env, "HOME": workdir, "TMPDIR": workdir},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                preexec_fn=self._limits(timeout_s),
                start_new_session=True,
            )
            try:
                async with asyncio.timeout(timeout_s):
                    proc.stdin.write(json.dumps(request, default=str).encode("utf-8"))
                    await proc.stdin.drain()
                    proc.stdin.close()
                    # The result line carries JSON-escaped output and the logs: leave room for both.
                    out, err = await asyncio.gather(
                        _read_capped(proc.stdout, self._max_output_bytes * 2 + 64 * 1024, strict=True),
                        _read_capped(proc.stderr, _STDERR_MAX_BYTES, strict=False),
                    )
                    await proc.wait()
            except TimeoutError:
                return RunResult(False, f"The tool did not finish within {timeout_s:g} s.", timed_out=True)
            except _TooLarge:
                return RunResult(
                    False, f"The tool's output exceeds {self._max_output_bytes} bytes.", too_large=True
                )
            except (BrokenPipeError, ConnectionResetError):
                out, err = b"", b""  # the child exited before reading its request
                await proc.wait()
            finally:
                _kill_group(proc)
                if proc.returncode is None:
                    await proc.wait()
        return _result(out, err, proc.returncode, self._max_output_bytes)


def _result(out: bytes, err: bytes, returncode: Optional[int], max_output_bytes: int) -> RunResult:
    text = out.decode("utf-8", errors="replace")
    line = next((ln for ln in reversed(text.splitlines()) if ln.startswith(MARKER)), None)
    if line is None:
        # Killed (memory or CPU limit) or crashed before it could answer.
        tail = err.decode("utf-8", errors="replace").strip().splitlines()[-5:]
        reason = _exit_reason(returncode)
        detail = ("\n" + "\n".join(tail)) if tail else ""
        return RunResult(False, f"The tool process {reason}.{detail}")
    try:
        payload = json.loads(line[len(MARKER) :])
    except json.JSONDecodeError:
        return RunResult(False, "The tool process returned an unreadable result.")
    logs = payload.get("logs") or ""
    if payload.get("ok"):
        result = payload.get("result")
        output = result if isinstance(result, str) else json.dumps(result)
        if len(output.encode("utf-8")) > max_output_bytes:
            return RunResult(False, f"The tool's output exceeds {max_output_bytes} bytes.", logs, too_large=True)
        return RunResult(True, output, logs)
    # The traceback (the script's frames) ends with the exception line itself.
    trace = (payload.get("traceback") or "").strip()
    return RunResult(False, trace or payload.get("error") or "The tool failed.", logs)


def _exit_reason(returncode: Optional[int]) -> str:
    if returncode is not None and returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = str(-returncode)
        if name == "SIGXCPU":
            return "used up its CPU time limit"
        if name == "SIGKILL":
            return "was killed (it may have run out of memory)"
        return f"was stopped by {name}"
    return f"exited with code {returncode} without a result"
