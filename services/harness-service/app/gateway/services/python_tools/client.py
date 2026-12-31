"""Harness's client for the Python tool runner (app/python_runner/).

Custom Python tools never run in harness: the script, the method, its
arguments and the tool server's API key (if any) go to the runner, a separate
deployment that holds none of harness's secrets. When the runner can't be
reached the call fails; it is never run here instead.
"""

import logging
from typing import Any, Optional

import httpx
from pydantic import ValidationError

from app.gateway.services.python_tools.wire import CallRequest, CheckRequest, Credential, RunResult

logger = logging.getLogger(__name__)

# The runner waits up to a call's timeout for a free worker, then runs it for up to
# its timeout; this is how much longer harness waits for the answer before it
# treats the call as timed out itself.
RESPONSE_GRACE_S = 5.0


class PythonRunnerUnavailable(Exception):
    """The runner could not be reached or did not answer. Nothing is retried."""


class PythonRunnerClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
            # The token and the institution's key go to the runner only, never through an env proxy.
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def call(
        self,
        code: str,
        method: str,
        arguments: dict[str, Any],
        timeout_s: float,
        *,
        credential: Optional[Credential] = None,
    ) -> RunResult:
        """Call ``method``. The runner adds ``credential``'s headers to
        http_request calls to its endpoint_url's origin only."""
        body = CallRequest(code=code, method=method, arguments=arguments, timeout_s=timeout_s, credential=credential)
        return await self._post("/v1/call", body, timeout_s)

    async def check(self, code: str, timeout_s: float) -> RunResult:
        """Load the script and create ``Tools()`` in the runner without calling a method."""
        return await self._post("/v1/check", CheckRequest(code=code, timeout_s=timeout_s), timeout_s)

    async def _post(self, path: str, body: CheckRequest, timeout_s: float) -> RunResult:
        try:
            response = await self._client.post(
                path, content=body.model_dump_json(), headers={"Content-Type": "application/json"},
                timeout=2 * timeout_s + RESPONSE_GRACE_S,
            )
        except httpx.TimeoutException:
            return RunResult(ok=False, output=f"The tool did not finish within {timeout_s:g} s.", timed_out=True)
        except httpx.HTTPError as exc:
            logger.warning("Python tool runner unreachable: %s", type(exc).__name__)
            raise PythonRunnerUnavailable("The Python tool runner is unavailable.") from exc
        if response.status_code != 200:
            # The body is the runner's own error, never the script's; keep it out of tool output.
            logger.warning("Python tool runner answered %s on %s", response.status_code, path)
            raise PythonRunnerUnavailable("The Python tool runner is unavailable.")
        try:
            return RunResult.model_validate_json(response.content)
        except ValidationError as exc:
            logger.warning("Python tool runner sent an invalid result on %s", path)
            raise PythonRunnerUnavailable("The Python tool runner is unavailable.") from exc
