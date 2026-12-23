"""Process-wide clients and caches, built once in the lifespan."""

from dataclasses import dataclass
from typing import Any, Optional

import httpx
from fastapi import Request

from app.core.config import Settings
from app.gateway.services.auth_client import RunTokenValidator
from app.gateway.services.discovery import Discoverer
from app.gateway.services.egress import Resolver, TransportFactory, build_egress, system_resolver
from app.gateway.services.executor import ToolExecutor
from app.gateway.services.python_tools.client import PythonRunnerClient
from app.gateway.services.registry_client import BindingLookup, BindingResolver, lookup_binding
from app.gateway.services.usage import UsageEmitter


@dataclass
class GatewayState:
    settings: Settings
    internal_client: httpx.AsyncClient
    validator: RunTokenValidator
    executor: ToolExecutor
    discoverer: Discoverer
    usage: UsageEmitter
    python_runner: Optional[PythonRunnerClient] = None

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
    python_runner_transport: Optional[httpx.AsyncBaseTransport] = None,
) -> GatewayState:
    """usage_producer: a kafka-python producer; None uses the process producer
    when KAFKA_ENABLED (ai4i_core.kafka.init_kafka_producer in the lifespan).
    binding_lookup: reads a binding; None reads the registry in the harness database.
    python_runner_transport: tests reach the runner app in-process."""
    internal_client = httpx.AsyncClient(
        transport=internal_transport, timeout=settings.internal_http_timeout_s
    )
    policy, egress_factory = build_egress(settings, upstream_transport_factory, resolver)

    binding_resolver = BindingResolver(
        binding_lookup or lookup_binding, settings.binding_cache_ttl_s, settings.cache_max_entries
    )
    python_runner = _python_runner(settings, python_runner_transport)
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


def _python_runner(
    settings: Settings, transport: Optional[httpx.AsyncBaseTransport]
) -> Optional[PythonRunnerClient]:
    """The client for the Python tool runner; None when PYTHON_RUNNER_URL is unset."""
    if not settings.python_runner_url:
        return None
    if not settings.python_runner_token:
        raise RuntimeError("PYTHON_RUNNER_TOKEN is required when PYTHON_RUNNER_URL is set")
    return PythonRunnerClient(settings.python_runner_url, settings.python_runner_token, transport=transport)
