"""Process-wide clients and caches, built once in the lifespan."""

from dataclasses import dataclass
from typing import Any, Optional

import httpx
from fastapi import Request

from app.core.config import Settings
from app.gateway.services.auth_client import RunTokenValidator
from app.gateway.services.discovery import Discoverer
from app.gateway.services.egress import (
    EgressPolicy,
    EgressSession,
    Resolver,
    TransportFactory,
    default_transport_factory,
    system_resolver,
)
from app.gateway.services.executor import ToolExecutor
from app.gateway.services.python_tools.runner import PythonRunner
from app.gateway.services.registry_client import BindingLookup, BindingResolver, lookup_binding
from app.gateway.services.usage import UsageEmitter

# design.md §8: request body to an upstream is capped at 1 MB.
MAX_UPSTREAM_REQUEST_BYTES = 1024 * 1024


@dataclass
class GatewayState:
    settings: Settings
    internal_client: httpx.AsyncClient
    validator: RunTokenValidator
    executor: ToolExecutor
    discoverer: Discoverer
    usage: UsageEmitter
    python_runner: Optional[PythonRunner] = None

    async def aclose(self) -> None:
        await self.usage.flush()
        await self.internal_client.aclose()
        if self.python_runner is not None:
            await self.python_runner.aclose()


def build_state(
    settings: Settings,
    internal_transport: Optional[httpx.AsyncBaseTransport] = None,
    upstream_transport_factory: Optional[TransportFactory] = None,
    resolver: Resolver = system_resolver,
    usage_producer: Optional[Any] = None,
    binding_lookup: Optional[BindingLookup] = None,
) -> GatewayState:
    """usage_producer: a kafka-python producer; None uses the process producer
    when KAFKA_ENABLED (ai4i_core.kafka.init_kafka_producer in the lifespan).
    binding_lookup: reads a binding; None reads the registry in the harness database."""
    internal_client = httpx.AsyncClient(
        transport=internal_transport, timeout=settings.internal_http_timeout_s
    )
    policy = EgressPolicy(
        allow_hosts=settings.egress_allow_host_set,
        deny_cidrs=settings.egress_deny_cidr_list,
        resolver=resolver,
    )
    transport_factory = upstream_transport_factory or default_transport_factory(settings.egress_proxy_url)

    def egress_factory(timeout_s: float) -> EgressSession:
        return EgressSession(policy, transport_factory, timeout_s, MAX_UPSTREAM_REQUEST_BYTES)

    binding_resolver = BindingResolver(
        binding_lookup or lookup_binding, settings.binding_cache_ttl_s, settings.cache_max_entries
    )
    python_runner = PythonRunner(
        egress_factory=egress_factory,
        memory_mb=settings.python_tool_memory_mb,
        max_output_bytes=settings.upstream_max_response_bytes,
        max_workers=settings.python_tool_max_workers,
        max_http_calls=settings.python_tool_max_http_calls,
    )
    return GatewayState(
        settings=settings,
        internal_client=internal_client,
        validator=RunTokenValidator(internal_client, settings.auth_service_url),
        executor=ToolExecutor(
            binding_resolver, egress_factory, settings.upstream_max_response_bytes, python_runner
        ),
        discoverer=Discoverer(
            policy,
            egress_factory,
            settings.upstream_max_response_bytes,
            settings.discovery_timeout_ms,
            python_runner,
        ),
        usage=_usage_emitter(settings, usage_producer),
        python_runner=python_runner,
    )


def _usage_emitter(settings: Settings, producer: Optional[Any]) -> UsageEmitter:
    """The given producer, else the process producer (ai4i_core.kafka.init_kafka_producer
    in the lifespan) when KAFKA_ENABLED, re-initialised if it failed at startup."""
    if producer is not None or not settings.kafka_enabled:
        return UsageEmitter(producer, settings.kafka_topic_otel_trace)
    from ai4i_core.kafka import get_kafka_producer_client, init_kafka_producer

    def process_producer() -> Optional[Any]:
        try:
            return get_kafka_producer_client()
        except RuntimeError:
            return None

    def connect() -> Optional[Any]:
        init_kafka_producer(settings.kafka_server, settings.kafka_topic_otel_trace, enabled=True)
        return process_producer()

    return UsageEmitter(process_producer(), settings.kafka_topic_otel_trace, connect=connect)


def get_state(request: Request) -> GatewayState:
    return request.app.state.gateway
