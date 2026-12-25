"""The A2A agent card of a published agent."""

from typing import Optional

from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from starlette.requests import Request

from app.clients import ResolvedAgent

A2A_PATH = "/api/v1/a2a/{agent_id}"
BEARER = "bearer"


def public_base_url(request: Request, configured: Optional[str]) -> str:
    """Origin clients reach AI Switch at: configured, else the forwarded or request origin."""
    if configured:
        return configured.rstrip("/")
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if proto and host:
        return f"{proto}://{host}"
    return str(request.base_url).rstrip("/")


def agent_url(base_url: str, agent_id: str) -> str:
    return base_url + A2A_PATH.format(agent_id=agent_id)


def build_card(agent: ResolvedAgent, url: str) -> AgentCard:
    """Bound tools are listed as skills; the agent's instructions stay private."""
    return AgentCard(
        name=agent.name,
        description=f"AI Switch agent {agent.name}.",
        version=str(agent.version),
        # One JSON-RPC endpoint serves A2A 1.0 and 0.3; listing both lets 0.3 clients read the card.
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0"),
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="0.3"),
        ],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        security_schemes={
            BEARER: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="bearer", description="AI Switch API key or access token."
                )
            )
        },
        security_requirements=[SecurityRequirement(schemes={BEARER: StringList()})],
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id=tool.exposed_name,
                name=tool.exposed_name,
                description=tool.description or tool.exposed_name,
                tags=[tool.side_effect],
            )
            for tool in agent.tools
        ],
    )


def card_dict(agent: ResolvedAgent, url: str) -> dict:
    """The card as JSON, with the A2A 0.3 fields alongside the 1.0 ones."""
    return agent_card_to_dict(build_card(agent, url))
