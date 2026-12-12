"""OpenTelemetry tracer provider.

The SDK provider is always installed so `execute_tool` spans are real spans with
their own span id and parent: the tool-call usage record is built from them. OTLP
export is added only when OTEL_EXPORTER_OTLP_ENDPOINT is set.
"""

import logging

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from app.core.config import settings

logger = logging.getLogger(__name__)

tracer = trace.get_tracer(settings.service_name)


def setup_tracing() -> None:
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": settings.service_name, "service.version": settings.service_version}
        )
    )
    if settings.otel_exporter_otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint, insecure=True))
        )
        logger.info("OTLP span export configured")
    else:
        logger.info("OTEL_EXPORTER_OTLP_ENDPOINT not set; spans are not exported")
    trace.set_tracer_provider(provider)


def shutdown_tracing() -> None:
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()
