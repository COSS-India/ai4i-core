"""The Python tool runner's API (POST /v1/call, POST /v1/check): the request
harness sends (client.py) and the runner validates (app/python_runner/), and
the result both read."""

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.limits import TOOL_TIMEOUT_MS_MAX
from app.gateway.services.python_tools.parser import METHOD_NAME_PATTERN


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credential(_Body):
    """The tool server's stored API key: ``headers`` are added only to
    http_request calls to ``endpoint_url``'s origin. The script never sees them."""

    endpoint_url: str = Field(min_length=1)
    headers: dict[str, str] = Field(min_length=1)


class CheckRequest(_Body):
    """Load the script and create ``Tools()`` without calling a method."""

    # The registry caps the script (PYTHON_CODE_MAX_BYTES); the runner's request
    # body cap (PYTHON_RUNNER_MAX_REQUEST_BYTES) bounds what reaches this model.
    code: str = Field(min_length=1)
    timeout_s: float = Field(gt=0, le=TOOL_TIMEOUT_MS_MAX / 1000)


class CallRequest(CheckRequest):
    method: str = Field(pattern=METHOD_NAME_PATTERN)
    arguments: dict[str, Any] = Field(default_factory=dict)
    credential: Optional[Credential] = None


class RunResult(_Body):
    ok: bool
    # The method's result (ok) or the error with the script's traceback (not ok).
    output: str
    # The script's print() output, capped.
    logs: str = ""
    timed_out: bool = False
    # The result is over the runner's output cap.
    too_large: bool = False
