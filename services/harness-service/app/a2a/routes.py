"""A2A endpoints: the agent card and the JSON-RPC endpoint of each published agent."""

import json
import uuid

from a2a.server.context import ServerCallContext
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import Message

from app.a2a.card import agent_url, card_dict, public_base_url
from app.a2a.handler import SCOPE_KEY, A2AScope, RunsRequestHandler
from app.clients import ResolvedAgent
from app.core import errors
from app.core.errors import NotFound, TransientError, UpstreamUnavailable
from app.core.identity import get_api_key_identity
from app.dependencies import Runtime, get_runtime
from app.repositories.runs import Identity

router = APIRouter(prefix="/a2a", tags=["a2a"])


class _ContextBuilder(DefaultServerCallContextBuilder):
    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state[SCOPE_KEY] = request.state.a2a_scope
        return context


_dispatcher = JsonRpcDispatcher(
    request_handler=RunsRequestHandler(),
    context_builder=_ContextBuilder(),
    enable_v0_3_compat=True,
)


async def _published_agent(rt: Runtime, identity: Identity, agent_id: uuid.UUID) -> ResolvedAgent:
    try:
        agent = await rt.clients.resolve_agent(str(agent_id), identity.tenant_id, None)
    except TransientError as exc:
        raise UpstreamUnavailable("Agent registry is unavailable.") from exc
    if agent is None:
        raise NotFound("Agent", errors.AGENT_NOT_FOUND)
    return agent


@router.get("/{agent_id}/.well-known/agent-card.json")
async def agent_card(
    agent_id: uuid.UUID,
    request: Request,
    identity: Identity = Depends(get_api_key_identity),
    rt: Runtime = Depends(get_runtime),
) -> JSONResponse:
    """The agent card of the agent's latest published version."""
    agent = await _published_agent(rt, identity, agent_id)
    url = agent_url(public_base_url(request, rt.settings.a2a_public_base_url), agent.agent_id)
    return JSONResponse(card_dict(agent, url))


_JSONRPC_MEMBERS = frozenset({"jsonrpc", "id", "method", "params"})


async def _without_extra_members(request: Request) -> Request:
    """The request with top-level members other than the JSON-RPC 2.0 ones dropped.
    LiteLLM's A2A stream request carries "stream": true there, which the SDK rejects."""
    body = await request.body()
    try:
        payload = json.loads(body)
    except ValueError:
        return request  # the dispatcher answers with a parse error
    if not isinstance(payload, dict) or payload.keys() <= _JSONRPC_MEMBERS:
        return request
    cleaned = json.dumps({k: v for k, v in payload.items() if k in _JSONRPC_MEMBERS}).encode()
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": cleaned, "more_body": False}
        return await request.receive()  # disconnects, for streaming responses

    return Request(request.scope, receive)


@router.post("/{agent_id}")
async def jsonrpc(
    agent_id: uuid.UUID,
    request: Request,
    identity: Identity = Depends(get_api_key_identity),
    rt: Runtime = Depends(get_runtime),
) -> Response:
    """A2A JSON-RPC 2.0 (1.0 and 0.3 methods). Tasks are runs of this agent."""
    request.state.a2a_scope = A2AScope(rt, identity, await _published_agent(rt, identity, agent_id))
    return await _dispatcher.handle_requests(await _without_extra_members(request))
