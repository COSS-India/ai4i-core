"""OpenTelemetry GenAI semantic-convention names used by this service.

Held in one module so a semconv rename is a one-file change.
"""

SPAN_EXECUTE_TOOL = "execute_tool"

GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
ERROR_TYPE = "error.type"

AI4I_RUN_ID = "ai4i.run_id"
AI4I_TENANT_ID = "ai4i.tenant_id"
AI4I_TOOL_VERSION_ID = "ai4i.tool_version_id"
AI4I_TOOL_ID = "ai4i.tool_id"
AI4I_AGENT_VERSION_ID = "ai4i.agent_version_id"

# Platform attributes read by the Kafka span exporter and the Logs dashboard.
CORRELATION_ID = "correlation_id"
PLATFORM_TENANT_ID = "tenantId"
PLATFORM_APP_ID = "app_id"
