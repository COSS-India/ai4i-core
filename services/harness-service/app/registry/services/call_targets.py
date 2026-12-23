"""What the gateway needs to call a tool: one of its versions, its server's
connection settings and the API key for the caller's tenant."""

from typing import Optional

from app.gateway.schemas import CallTarget
from app.registry.models.tool import Tool, ToolCredential, ToolServer, ToolVersion, enum_value
from app.registry.schemas.tool import ServerConfig, server_config
from app.registry.services.credentials import credential_payload


def server_config_of(server: ToolServer) -> ServerConfig:
    return server_config(enum_value(server.source_type), server.config)


def call_target(
    tool: Tool, version: ToolVersion, server: ToolServer, credential: Optional[ToolCredential]
) -> CallTarget:
    """``version`` of ``tool`` as the gateway calls it with ``credential``."""
    config = server_config_of(server)
    return CallTarget.model_validate(
        {
            "tool_id": str(tool.id),
            "tool_status": enum_value(version.status),
            "tool_removed": tool.removed_at is not None,
            "upstream_name": version.upstream_name,
            "input_schema": version.input_schema,
            "output_schema": version.output_schema,
            "http_binding": version.http_binding,
            "side_effect": enum_value(version.side_effect),
            "timeout_ms": version.timeout_ms,
            "max_output_bytes": version.max_output_bytes,
            "server": {
                "id": str(server.id),
                "status": enum_value(server.status),
                "source_type": enum_value(server.source_type),
                "endpoint_url": config.endpoint_url,
                "python_code": config.python_code,
                "protocol_version": config.protocol_version,
                "auth_header": config.auth_header,
            },
            "credential": credential_payload(credential, config),
        }
    )
