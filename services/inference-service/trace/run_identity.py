"""Agent-run identity for spans (agentic framework design §9, §10).

auth-service /validate injects X-Run-ID, X-Agent-ID, X-Agent-Name and
X-Agent-Version-ID with X-Auth-Type: run when the bearer is a run token; APISIX strips inbound
X-* headers, so they are trusted only together with that auth type.
RunIdentityMiddleware stores them for the request, and get_context_attributes()
copies them onto every span, from where the billing consumer writes them into
usage_events.metadata. The agent name and run id are also added to the request's
metadata (`orch_agent`, `orch_agent_id`, `orch_run_id`), so the Logs dashboard
shows and filters agent calls by them.
"""

import contextvars
from typing import Dict, Optional

from opentelemetry import propagate
from opentelemetry.context import Context
from starlette.datastructures import Headers

from trace.request_tags import RESERVED_KEY_PREFIX, metadata_kv_entry

RUN_AUTH_TYPE = "run"

# Span attribute names, shared with the agent runtime and the tool gateway.
ATTR_RUN_ID = "ai4i.run_id"
ATTR_AGENT_ID = "gen_ai.agent.id"
ATTR_AGENT_NAME = "gen_ai.agent.name"
ATTR_AGENT_VERSION_ID = "ai4i.agent_version_id"

_HEADER_ATTRS = (
    ("x-run-id", ATTR_RUN_ID),
    ("x-agent-id", ATTR_AGENT_ID),
    ("x-agent-name", ATTR_AGENT_NAME),
    ("x-agent-version-id", ATTR_AGENT_VERSION_ID),
)

_run_attrs_var: contextvars.ContextVar[Optional[Dict[str, str]]] = contextvars.ContextVar(
    "run_identity_attrs", default=None
)
_run_parent_var: contextvars.ContextVar[Optional[Context]] = contextvars.ContextVar(
    "run_parent_context", default=None
)


def run_attributes_from_headers(headers) -> Optional[Dict[str, str]]:
    """Span attributes for a run-token request; None for any other auth type."""
    if (headers.get("x-auth-type") or "").strip() != RUN_AUTH_TYPE:
        return None
    attrs = {}
    for header, attr in _HEADER_ATTRS:
        value = (headers.get(header) or "").strip()
        if value:
            attrs[attr] = value
    return attrs or None


def run_parent_from_headers(headers) -> Optional[Context]:
    """The agent runtime's span context from `traceparent`, for a run-token request
    only: the root span then joins the run's trace as a child of its `chat` span."""
    if (headers.get("x-auth-type") or "").strip() != RUN_AUTH_TYPE or not headers.get("traceparent"):
        return None
    return propagate.extract({"traceparent": headers.get("traceparent")})


def get_run_parent_context() -> Optional[Context]:
    """Parent context for the request's root span; None outside a run-token request."""
    return _run_parent_var.get()


def get_run_identity_attributes() -> Dict[str, str]:
    """The current request's run attributes; {} outside a run-token request."""
    return dict(_run_attrs_var.get() or {})


# Platform metadata keys use the prefix callers may not (request_tags.py).
_METADATA_KEYS = (
    (ATTR_AGENT_NAME, f"{RESERVED_KEY_PREFIX}agent"),
    (ATTR_AGENT_ID, f"{RESERVED_KEY_PREFIX}agent_id"),
    (ATTR_RUN_ID, f"{RESERVED_KEY_PREFIX}run_id"),
)


def run_metadata_entries(run_attrs: Dict[str, str]) -> list[str]:
    """`metadata_kv` entries naming the agent (name, id) and run; [] outside a run-token request."""
    return [metadata_kv_entry(key, run_attrs[attr]) for attr, key in _METADATA_KEYS if run_attrs.get(attr)]


class RunIdentityMiddleware:
    """Pure ASGI, so the value is set in the request's own task and context."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        token = _run_attrs_var.set(run_attributes_from_headers(headers))
        parent_token = _run_parent_var.set(run_parent_from_headers(headers))
        try:
            await self.app(scope, receive, send)
        finally:
            _run_parent_var.reset(parent_token)
            _run_attrs_var.reset(token)
