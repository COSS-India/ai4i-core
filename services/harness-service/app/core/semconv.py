"""Span names and attribute keys (OTel GenAI semconv v0.1.0 + ai4i extensions)."""

TRACER_NAME = "harness-service"

SPAN_INVOKE_AGENT = "invoke_agent {agent_name}"
SPAN_CHAT = "chat {model}"
SPAN_EXECUTE_TOOL = "execute_tool"

ATTR_OPERATION_NAME = "gen_ai.operation.name"
ATTR_AGENT_INVOCATION_ROOT = "gen_ai.agent.invocation.root"
ATTR_AGENT_ID = "gen_ai.agent.id"
ATTR_AGENT_NAME = "gen_ai.agent.name"
ATTR_AGENT_VERSION = "gen_ai.agent.version"
ATTR_REQUEST_MODEL = "gen_ai.request.model"
ATTR_REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
ATTR_REQUEST_TEMPERATURE = "gen_ai.request.temperature"
ATTR_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
ATTR_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
ATTR_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
ATTR_TOOL_NAME = "gen_ai.tool.name"
ATTR_TOOL_CALL_ID = "gen_ai.tool.call.id"
ATTR_ERROR_TYPE = "error.type"

ATTR_RUN_ID = "ai4i.run_id"
ATTR_TENANT_ID = "ai4i.tenant_id"
ATTR_TOOL_ID = "ai4i.tool_id"
ATTR_AGENT_VERSION_ID = "ai4i.agent_version_id"
# The platform's own span attributes (inference-service, the tool gateway): the Logs
# dashboard reads the institution and application of a trace from these.
ATTR_PLATFORM_TENANT_ID = "tenantId"
ATTR_PLATFORM_APP_ID = "app_id"
ATTR_RUN_RESUMED = "ai4i.run.resumed"
ATTR_RUN_STATUS = "ai4i.run.status"
ATTR_ERROR_CODE = "error.code"
# Read by the Kafka span exporter: the key traces-* is indexed under.
ATTR_CORRELATION_ID = "correlation_id"

OP_INVOKE_AGENT = "invoke_agent"
OP_CHAT = "chat"
