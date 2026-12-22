"""Tool-call error codes (design.md §12)."""

TOOL_NOT_BOUND = "TOOL_NOT_BOUND"
# The tool's owner no longer shares it with the run's tenant.
TOOL_NOT_SHARED = "TOOL_NOT_SHARED"
# The tool version is not published or deprecated, or its server no longer lists the tool.
TOOL_NOT_PUBLISHED = "TOOL_NOT_PUBLISHED"
# The server takes an API key and the caller's tenant has none (and no default is set).
TOOL_CREDENTIAL_MISSING = "TOOL_CREDENTIAL_MISSING"
# The output does not match the tool's output schema.
OUTPUT_SCHEMA_MISMATCH = "OUTPUT_SCHEMA_MISMATCH"
TOOL_SUSPENDED = "TOOL_SUSPENDED"
AGENT_SUSPENDED = "AGENT_SUSPENDED"
AGENT_VERSION_NOT_PUBLISHED = "AGENT_VERSION_NOT_PUBLISHED"
INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
UPSTREAM_ERROR = "UPSTREAM_ERROR"
EGRESS_DENIED = "EGRESS_DENIED"
TOOL_MISCONFIGURED = "TOOL_MISCONFIGURED"

DISCOVERY_FAILED = "DISCOVERY_FAILED"
