"""Error codes (design §12) and the exceptions that carry them."""

from ai4i_core.exceptions import AppError

AGENT_NOT_FOUND = "AGENT_NOT_FOUND"
AGENT_SUSPENDED = "AGENT_SUSPENDED"
AGENT_VERSION_NOT_PUBLISHED = "AGENT_VERSION_NOT_PUBLISHED"
# A bound tool is not published, not shared, on an inactive server or without an API key.
AGENT_TOOL_UNAVAILABLE = "AGENT_TOOL_UNAVAILABLE"
THREAD_BUSY = "THREAD_BUSY"
TOOL_NOT_BOUND = "TOOL_NOT_BOUND"
SKILL_NOT_FOUND = "SKILL_NOT_FOUND"
INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
UPSTREAM_ERROR = "UPSTREAM_ERROR"
TOOL_RESULT_UNKNOWN = "TOOL_RESULT_UNKNOWN"
LIMIT_MAX_STEPS = "LIMIT_MAX_STEPS"
LIMIT_MAX_TOOL_CALLS = "LIMIT_MAX_TOOL_CALLS"
LIMIT_TOKENS = "LIMIT_TOKENS"
LIMIT_REPEAT = "LIMIT_REPEAT"
RUN_EXPIRED = "RUN_EXPIRED"
BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
OUTPUT_SCHEMA = "OUTPUT_SCHEMA"
RUN_NOT_ACTIVE = "RUN_NOT_ACTIVE"
THREAD_AGENT_MISMATCH = "THREAD_AGENT_MISMATCH"
IDEMPOTENCY_KEY_CONFLICT = "IDEMPOTENCY_KEY_CONFLICT"
USER_SESSION_REVOKED = "USER_SESSION_REVOKED"
INVALID_CURSOR = "INVALID_CURSOR"
INTERNAL_ERROR = "INTERNAL_ERROR"
# A dependency (database, auth-service, registry) is unreachable; retry later.
SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
# The tool gateway could not read the tool registry.
REGISTRY_UNAVAILABLE = "REGISTRY_UNAVAILABLE"
TOOL_GATEWAY_UNAVAILABLE = "TOOL_GATEWAY_UNAVAILABLE"

# Tool-call codes (the gateway and the registry).
# The tool's owner no longer shares it with the run's tenant.
TOOL_NOT_SHARED = "TOOL_NOT_SHARED"
# The tool is not published, or its server no longer lists it.
TOOL_NOT_PUBLISHED = "TOOL_NOT_PUBLISHED"
# The server takes an API key and the caller's tenant has none (and no default is set).
TOOL_CREDENTIAL_MISSING = "TOOL_CREDENTIAL_MISSING"
# The output does not match the tool's output schema.
OUTPUT_SCHEMA_MISMATCH = "OUTPUT_SCHEMA_MISMATCH"
TOOL_SUSPENDED = "TOOL_SUSPENDED"
UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
# No connection to the tool's server, directly or through the egress proxy.
UPSTREAM_UNREACHABLE = "UPSTREAM_UNREACHABLE"
EGRESS_DENIED = "EGRESS_DENIED"
TOOL_MISCONFIGURED = "TOOL_MISCONFIGURED"
DISCOVERY_FAILED = "DISCOVERY_FAILED"
# A server lists more tools than TOOL_SERVER_MAX_TOOLS.
TOO_MANY_SERVER_TOOLS = "TOO_MANY_SERVER_TOOLS"
# A custom_python script that is not a valid tool script or fails to load.
INVALID_PYTHON_TOOL = "INVALID_PYTHON_TOOL"
# The Python tool runner could not be reached or did not answer: the script did not run.
TOOL_RUNNER_UNAVAILABLE = "TOOL_RUNNER_UNAVAILABLE"


class NotFound(AppError):
    def __init__(self, what: str, code: str = "NOT_FOUND"):
        super().__init__(message=f"{what} not found.", code=code, status_code=404)


class InvalidParameter(AppError):
    def __init__(self, message: str, code: str):
        super().__init__(message=message, code=code, status_code=422)


class Conflict(AppError):
    def __init__(self, message: str, code: str):
        super().__init__(message=message, code=code, status_code=409)


class UpstreamUnavailable(AppError):
    def __init__(self, message: str):
        super().__init__(message=message, code=SERVICE_UNAVAILABLE, status_code=503)


class ThreadIdTaken(Exception):
    """A thread with the requested id already exists."""


class RunTerminated(Exception):
    """Raised inside the graph to end a run with a terminal status and code."""

    def __init__(self, status: str, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class RunCancelled(Exception):
    """runs.status was set to cancelled by the API; the terminal event is already written."""


class LeaseLost(Exception):
    """Another worker owns the run; stop without writing anything."""


class TransientError(Exception):
    """A dependency is unreachable; leave the stream entry pending for redelivery."""
