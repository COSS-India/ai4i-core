"""Run Python in a separate, resource-limited process.

Used by execute_python. Uploaded (dynamic) tools run in-process; their
isolated path through this module is commented out in tools/dynamic/manager.py.

NOT a security boundary: the child still has network and file-system access as
the service user. TODO(design): move this behind a real sandbox (a sidecar
container with no network and a read-only root, gVisor, Firecracker) before
untrusted code runs here.
"""
import asyncio
import resource
import sys
import tempfile
from dataclasses import dataclass
from typing import Optional

from app.core.config import settings


@dataclass
class RunResult:
    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool = False


def _limit_child() -> None:
    cpu = settings.python_tool_timeout_seconds
    mem = settings.python_tool_memory_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))  # no forking
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))


async def run_isolated(args: list[str], stdin: bytes = b"") -> RunResult:
    """Run `python -I <args>` in a temp dir with an empty env and limits."""
    with tempfile.TemporaryDirectory() as workdir:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", *args,
            cwd=workdir,
            env={},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            preexec_fn=_limit_child,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), settings.python_tool_timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return RunResult(None, "", "", timed_out=True)
    return RunResult(proc.returncode, out.decode(errors="replace"), err.decode(errors="replace"))
