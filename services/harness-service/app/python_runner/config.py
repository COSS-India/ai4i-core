"""Python tool runner configuration (env vars, UPPER_SNAKE_CASE).

Read from the environment only, never a .env file: locally the runner starts
next to harness, whose .env holds the secrets this process must not have."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from app.core.egress_config import EgressSettings
from app.core.limits import PYTHON_CODE_MAX_BYTES


class RunnerSettings(EgressSettings):
    model_config = SettingsConfigDict(env_file=None, case_sensitive=False, extra="ignore")

    service_name: str = "python-tool-runner"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8097

    # Bearer token harness sends (harness's PYTHON_RUNNER_TOKEN). Required.
    python_runner_token: str = Field(min_length=32)
    # Largest request body: a script, a call's arguments and the API key headers.
    # Harness accepts tool-call arguments up to its MAX_REQUEST_BYTES (4 MiB by default).
    python_runner_max_request_bytes: int = Field(default=4 * 1024 * 1024, ge=2 * PYTHON_CODE_MAX_BYTES)
    # Heap limit of one call.
    python_tool_memory_mb: int = Field(default=256, ge=16)
    # Monty worker processes alive at once: calls past it wait (concurrency cap).
    python_tool_max_workers: int = Field(default=4, ge=1)
    # http_request calls one tool call may make.
    python_tool_max_http_calls: int = Field(default=20, ge=0)
