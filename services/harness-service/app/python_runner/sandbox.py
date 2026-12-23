"""Run a custom Python tool in the Monty sandbox (pydantic-monty).

This module runs only in the Python tool runner (app/python_runner/), a
separate deployment that holds none of harness's secrets and reaches no
platform service: if a script ever escaped Monty, that is all it would find.

Monty is a Python interpreter written in Rust that runs a subset of Python in
``monty`` worker subprocesses. The script never runs in the runner's
interpreter, and Monty gives it:
  * no file system, environment variables, subprocesses or sockets: ``os``
    is restricted, ``open('/proc/1/environ')`` is refused, and ``subprocess``,
    ``socket`` and ``__import__`` do not exist;
  * the network only through ``await http_request(...)``, a host function
    that sends the request through the egress guard (allow list, private
    address block, pinned DNS, redirect checks), with a cap on the number of
    calls and on each response;
  * an API key it never sees: the server's stored key is added by this
    module, only to requests to the server's ``endpoint_url`` host, and is
    dropped if a redirect leaves that host;
  * limits on run time, heap memory and recursion inside the worker;
  * a fresh worker process per call (``max_checkouts_per_worker=1``), so no
    state is left from one call, or one tenant, to the next. The worker does
    not inherit this service's environment;
  * a pool of at most ``max_workers`` workers: calls past it wait, which caps
    concurrent tool runs.

The registration check (``check``) also runs in Monty: it loads the script and
creates ``Tools()`` there, so a script that Monty can't run is rejected when it
is registered.
"""

import ast
import asyncio
import json
import logging
from typing import Any, Optional

import httpx
from pydantic_monty import AsyncMonty, MontyCrashedError, MontyError, MontyRuntimeError

from app.gateway.services.egress import (
    EgressDenied,
    EgressSession,
    EgressSessionFactory,
    RequestTooLarge,
    read_capped,
)
from app.gateway.services.python_tools.wire import RunResult

logger = logging.getLogger(__name__)

SCRIPT_NAME = "tool.py"
LOGS_MAX_CHARS = 8192
TRACEBACK_MAX_CHARS = 4000
# Methods an http_request accepts; anything else is refused before it is sent.
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


class _Logs:
    """print() output of the script, capped."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0

    def __call__(self, _stream: str, text: str) -> None:
        room = LOGS_MAX_CHARS - self.size
        if room > 0:
            self.parts.append(text[:room])
            self.size += min(len(text), room)

    def text(self) -> str:
        return "".join(self.parts)


def _async_methods(code: str) -> frozenset[str]:
    """Names of the ``async def`` methods of ``class Tools``; the call awaits those."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return frozenset()
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Tools"), None)
    if cls is None:
        return frozenset()
    return frozenset(n.name for n in cls.body if isinstance(n, ast.AsyncFunctionDef))


def _display(exc: MontyRuntimeError, fmt: str) -> str:
    try:
        return exc.display(fmt)
    except Exception:  # pragma: no cover - display() is documented; keep the error anyway
        return str(exc)


def _script_traceback(exc: MontyRuntimeError, script_lines: int) -> str:
    """The traceback's frames that are in the script (not the call this module
    appends after it), shown as ``tool.py``, then the exception line."""
    lines = []
    try:
        frames = exc.traceback()
    except Exception:  # pragma: no cover
        frames = []
    for frame in frames:
        if frame.line > script_lines:
            continue
        where = f", in {frame.function_name}" if frame.function_name else ""
        lines.append(f'  File "{SCRIPT_NAME}", line {frame.line}{where}')
        if frame.source_line:
            lines.append(f"    {frame.source_line.strip()}")
    head = ["Traceback (most recent call last):", *lines] if lines else []
    return "\n".join([*head, _display(exc, "type-msg")])[-TRACEBACK_MAX_CHARS:]


class MontySandbox:
    def __init__(
        self,
        *,
        egress_factory: Optional[EgressSessionFactory] = None,
        memory_mb: int = 256,
        max_output_bytes: int = 2 * 1024 * 1024,
        max_workers: int = 4,
        max_http_calls: int = 20,
    ):
        self._egress_factory = egress_factory
        self._memory_bytes = memory_mb * 1024 * 1024
        self._max_output_bytes = max_output_bytes
        self._max_workers = max_workers
        self._max_http_calls = max_http_calls
        self._pool: Optional[AsyncMonty] = None
        self._pool_lock = asyncio.Lock()

    async def _get_pool(self) -> AsyncMonty:
        if self._pool is None:
            async with self._pool_lock:
                if self._pool is None:
                    pool = AsyncMonty(
                        min_processes=0,
                        max_processes=self._max_workers,
                        # Every session in a fresh worker: nothing carries over between calls.
                        max_checkouts_per_worker=1,
                    )
                    await pool.__aenter__()
                    self._pool = pool
        return self._pool

    async def aclose(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.__aexit__(None, None, None)

    async def call(
        self,
        code: str,
        method: str,
        arguments: dict[str, Any],
        timeout_s: float,
        *,
        credential: Optional[tuple[Optional[str], dict[str, str]]] = None,
    ) -> RunResult:
        """Call ``method``. ``credential`` is (endpoint_url, headers): the headers
        are added to http_request calls to endpoint_url's origin only."""
        # The method name comes from the parser (a plain identifier); arguments go in as data.
        call = f"__tool__.{method}(**__arguments__)"
        if method in _async_methods(code):
            call = f"await {call}"
        program = f"{code}\n\n__tool__ = Tools()\n__result__ = {call}\n__result__\n"
        return await self._run(
            program, _line_count(code), {"__arguments__": arguments}, timeout_s, http=True, credential=credential
        )

    async def check(self, code: str, timeout_s: float) -> RunResult:
        """Load the script and create Tools() in Monty without calling a method:
        reports what Monty can't run (syntax, imports, a failing __init__) at registration."""
        return await self._run(f"{code}\n\nTools()\nNone\n", _line_count(code), {}, timeout_s, http=False)

    async def _run(
        self,
        program: str,
        script_lines: int,
        inputs: dict[str, Any],
        timeout_s: float,
        *,
        http: bool,
        credential: Optional[tuple[Optional[str], dict[str, str]]] = None,
    ) -> RunResult:
        logs = _Logs()
        too_slow = f"The tool did not finish within {timeout_s:g} s."
        egress: Optional[EgressSession] = None
        external: dict[str, Any] = {}
        if http:
            if self._egress_factory is not None:
                egress = self._egress_factory(timeout_s)
            external["http_request"] = self._http_request(egress, credential)
        limits = {
            # The sandbox's own run time; time spent waiting on the host (http_request)
            # is not counted here, the asyncio timeout below covers the whole call.
            "max_feed_duration_secs": timeout_s,
            "max_memory": self._memory_bytes,
            "max_suspensions": self._max_http_calls,
        }
        try:
            pool = await self._get_pool()
            async with asyncio.timeout(timeout_s):
                async with pool.checkout(script_name=SCRIPT_NAME, limits=limits) as session:
                    if egress is None:
                        result = await session.feed_run(
                            program, inputs=inputs, external_lookup=external, print_callback=logs
                        )
                    else:
                        async with egress:
                            result = await session.feed_run(
                                program, inputs=inputs, external_lookup=external, print_callback=logs
                            )
        except TimeoutError:
            return RunResult(ok=False, output=too_slow, logs=logs.text(), timed_out=True)
        except MontyRuntimeError as exc:
            if _display(exc, "type-msg").startswith("TimeoutError"):
                return RunResult(ok=False, output=too_slow, logs=logs.text(), timed_out=True)
            return RunResult(ok=False, output=_script_traceback(exc, script_lines), logs=logs.text())
        except MontyCrashedError as exc:
            if exc.timed_out:
                return RunResult(ok=False, output=too_slow, logs=logs.text(), timed_out=True)
            logger.warning("Python tool worker crashed: %s", exc)
            return RunResult(ok=False, output="The tool's sandbox stopped unexpectedly.", logs=logs.text())
        except MontyError as exc:
            return RunResult(ok=False, output=str(exc)[-TRACEBACK_MAX_CHARS:], logs=logs.text())
        return self._result(result, logs.text())

    def _result(self, result: Any, logs: str) -> RunResult:
        output = result if isinstance(result, str) else _json_dumps(result)
        if len(output.encode("utf-8")) > self._max_output_bytes:
            return RunResult(
                ok=False, output=f"The tool's output exceeds {self._max_output_bytes} bytes.", logs=logs, too_large=True
            )
        return RunResult(ok=True, output=output, logs=logs)

    def _http_request(
        self, egress: Optional[EgressSession], credential: Optional[tuple[Optional[str], dict[str, str]]] = None
    ):
        cap = self._max_output_bytes
        key_origin: Optional[tuple[str, str, int]] = None
        key_headers: dict[str, str] = {}
        if credential is not None and credential[0] and credential[1]:
            key_origin = _origin(httpx.URL(credential[0]))
            key_headers = credential[1]

        async def http_request(
            method: str,
            url: str,
            params: Optional[dict] = None,
            headers: Optional[dict] = None,
            json: Any = None,  # the name the script uses, as in Open WebUI
            data: Any = None,
        ) -> dict:
            """The script's only way to the network, sent through the egress guard.
            Returns {"status", "headers", "text", "json"}; json is None when the body is not JSON."""
            if egress is None:
                raise RuntimeError("http_request is not available here")
            verb = str(method).upper()
            if verb not in _HTTP_METHODS:
                raise ValueError(f"http_request: unsupported method {method!r}")
            target = httpx.URL(str(url), params=params or None)
            send_headers = {str(k): str(v) for k, v in (headers or {}).items()}
            content: Optional[bytes] = None
            if json is not None:
                content = _json_dumps(json).encode("utf-8")
                send_headers.setdefault("Content-Type", "application/json")
            elif data is not None:
                if isinstance(data, dict):
                    content = str(httpx.QueryParams(data)).encode("utf-8")
                    send_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
                else:
                    content = str(data).encode("utf-8")
            sends_key = key_origin is not None and _origin(target) == key_origin
            if sends_key:
                # The stored key replaces any header of the same name the script set.
                send_headers = {k: v for k, v in send_headers.items() if k.lower() not in {h.lower() for h in key_headers}}
                send_headers.update(key_headers)
            try:
                async with egress.stream(
                    verb,
                    str(target),
                    headers=send_headers,
                    content=content,
                    credential_headers=key_headers.keys() if sends_key else (),
                ) as response:
                    body, exceeded = await read_capped(response, cap)
                    if exceeded:
                        raise ValueError(f"http_request: the response is larger than {cap} bytes")
                    text = body.decode(response.encoding or "utf-8", errors="replace")
                    return {
                        "status": response.status_code,
                        "headers": dict(response.headers),
                        "text": text,
                        "json": _json_or_none(text),
                    }
            except EgressDenied as exc:
                raise PermissionError(f"http_request: {exc}") from None
            except RequestTooLarge as exc:
                raise ValueError(f"http_request: {exc}") from None
            except httpx.TimeoutException:
                raise TimeoutError(f"http_request: {verb} {target.host} timed out") from None
            except httpx.HTTPError as exc:
                raise ConnectionError(f"http_request: {verb} {target.host} failed ({type(exc).__name__})") from None

        return http_request


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    port = url.port or (443 if url.scheme == "https" else 80)
    return (url.scheme, (url.host or "").lower(), port)


def _line_count(code: str) -> int:
    return len(code.splitlines())


def _json_dumps(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None
