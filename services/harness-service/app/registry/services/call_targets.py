"""What the gateway needs to call a tool: the tool, its server's connection
settings and the API key for the caller's tenant."""

from typing import Any, Optional

from app.gateway.schemas import CallTarget
from app.registry.models.tool import Tool, ToolCredential, ToolServer
from app.registry.schemas.tool import ServerConfig, server_config
from app.registry.services.credentials import credential_payload


def _value(v: Any) -> Any:
    return getattr(v, "value", v)


def server_config_of(server: ToolServer) -> ServerConfig:
    return server_config(_value(server.source_type), server.config)


def call_target(tool: Tool, server: ToolServer, credential: Optional[ToolCredential]) -> CallTarget:
    """``tool`` as the gateway calls it with ``credential``."""
    config = server_config_of(server)
    return CallTarget.model_validate(
        {
            "tool_id": str(tool.id),
            "tool_status": _value(tool.status),
            "upstream_name": tool.upstream_name,
            "input_schema": tool.input_schema,
            "output_schema": tool.output_schema,
            "http_binding": tool.http_binding,
            "side_effect": _value(tool.side_effect),
            "timeout_ms": tool.timeout_ms,
            "max_output_bytes": tool.max_output_bytes,
            "server": {
                "id": str(server.id),
                "status": _value(server.status),
                "source_type": _value(server.source_type),
                "endpoint_url": config.endpoint_url,
                "protocol_version": config.protocol_version,
                "auth_header": config.auth_header,
            },
            "credential": credential_payload(credential, config),
        }
    )
