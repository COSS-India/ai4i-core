"""Registry and run limits that callers can hit, defined once.

The schemas, publish validation, the runtime and the ORM CHECK constraints read
them from here, and GET /api/v1/agents/limits publishes them (with the
per-environment ones from Settings) so the UI never keeps its own copy.
"""

# Version numbers are int4 columns.
VERSION_NUMBER_MAX = 2_147_483_647

# ── Agent spec ──
INSTRUCTIONS_MAX_BYTES = 32 * 1024
TEMPERATURE_MIN = 0.0
TEMPERATURE_MAX = 2.0

# Used when a published spec leaves a limit out (design §5.5).
SPEC_LIMIT_DEFAULTS = {
    "max_steps": 20,
    "max_tool_calls": 30,
    "max_input_tokens": 200_000,
    "max_output_tokens": 20_000,
    "max_wall_clock_s": 300,
    "max_same_call_repeats": 2,
}
SPEC_LIMIT_MINIMA = {
    "max_steps": 1,
    "max_tool_calls": 0,
    "max_input_tokens": 1,
    "max_output_tokens": 1,
    "max_wall_clock_s": 1,
    "max_same_call_repeats": 0,
}
# Publish rejects a spec above any of them; the runtime caps at them too.
SPEC_LIMIT_MAXIMA = {
    "max_steps": 50,
    "max_tool_calls": 100,
    "max_input_tokens": 1_000_000,
    "max_output_tokens": 1_000_000,
    "max_wall_clock_s": 600,
    "max_same_call_repeats": 100,
}

# ── Tools ──
# Tools one server may list; discovery of a larger server is refused.
TOOL_SERVER_MAX_TOOLS = 500
DESCRIPTION_MAX_BYTES = 4096
OPENAPI_DOC_MAX_BYTES = 1024 * 1024
# A custom_python tool server's script.
PYTHON_CODE_MAX_BYTES = 256 * 1024
# Test arguments are stored with the test record; keep them small.
TEST_ARGUMENTS_MAX_BYTES = 64 * 1024
# A JSON Schema an institution writes (a tool's output schema, an agent's output json_schema).
JSON_SCHEMA_MAX_BYTES = 64 * 1024
# Time one JSON Schema validation of a value may take; past it the value fails the check.
SCHEMA_VALIDATION_BUDGET_S = 1.0
# Nesting of a schema or value past which it isn't checked (and fails): deeper
# structures exhaust the recursion of jsonschema and its Rust dependencies.
SCHEMA_MAX_DEPTH = 100
# One reported schema error: jsonschema's messages quote the whole failing value.
SCHEMA_ERROR_MAX_CHARS = 300
TOOL_TIMEOUT_MS_MIN = 1
TOOL_TIMEOUT_MS_DEFAULT = 30_000
TOOL_TIMEOUT_MS_MAX = 120_000
TOOL_MAX_OUTPUT_BYTES_MIN = 1
TOOL_MAX_OUTPUT_BYTES_DEFAULT = 32 * 1024
TOOL_MAX_OUTPUT_BYTES_MAX = 256 * 1024
# design.md §8: the request body the gateway sends to an upstream.
UPSTREAM_REQUEST_MAX_BYTES = 1024 * 1024

# ── Review ──
REVIEW_COMMENT_MAX_CHARS = 2000
# Test records kept and listed per tool or agent version, newest first.
TEST_LIST_LIMIT = 50

# ── Skills ──
# The harness's built-in skill loader tool: an agent with skills can't expose a tool under this name.
LOAD_SKILL_TOOL_NAME = "load_skill"
SKILL_DESCRIPTION_MAX_CHARS = 1024
# Front matter and HTML comments are removed from an upload, so the file may be
# larger than the instructions it carries: up to this many times SKILL_CONTENT_MAX_BYTES.
SKILL_UPLOAD_FACTOR = 4


def skill_file_max_bytes(content_max_bytes: int) -> int:
    """Largest skill .md upload read, for a SKILL_CONTENT_MAX_BYTES of ``content_max_bytes``."""
    return content_max_bytes * SKILL_UPLOAD_FACTOR
