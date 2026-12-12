"""OpenTelemetry tracer provider; spans go to Kafka (→ Fluent Bit → OpenSearch traces-*).

The message shape matches inference-service's KafkaSpanExporter so both
services' spans land in the same index layout. No content is ever set on a
span by this service (design §10).
"""

import json
import logging

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

from app.core.config import Settings
from app.core.semconv import ATTR_CORRELATION_ID

logger = logging.getLogger(__name__)


class KafkaSpanExporter(SpanExporter):
    def __init__(self, settings: Settings):
        from kafka import KafkaProducer

        self.topic = settings.kafka_topic_otel_trace
        self.service_name = settings.service_name
        self.producer = KafkaProducer(
            bootstrap_servers=settings.kafka_server,
            value_serializer=lambda v: json.dumps(v, default=str).encode("utf-8"),
            acks="all",
            retries=3,
            max_block_ms=5000,
        )

    def export(self, spans):
        for span in spans:
            ctx = span.get_span_context()
            attrs = dict(span.attributes or {})
            correlation_id = attrs.get(ATTR_CORRELATION_ID)
            if not correlation_id or ctx.span_id == 0:
                continue
            self.producer.send(
                self.topic,
                value={
                    "name": span.name,
                    "context": {
                        "trace_id": correlation_id,
                        "otel_trace_id": f"0x{ctx.trace_id:032x}",
                        "span_id": f"0x{ctx.span_id:016x}",
                        "parent_span_id": f"0x{span.parent.span_id:016x}" if span.parent else None,
                        "trace_state": str(ctx.trace_state or ""),
                    },
                    "kind": str(span.kind),
                    "start_time": span.start_time,
                    "end_time": span.end_time,
                    "attributes": attrs,
                    "status": {
                        "status_code": str(span.status.status_code),
                        "description": span.status.description,
                    },
                    "service_name": self.service_name,
                },
            )
        self.producer.flush(timeout=5)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        self.producer.flush(timeout=10)
        self.producer.close()


def setup_tracing(settings: Settings) -> None:
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": settings.service_name, "service.version": settings.service_version}
        )
    )
    if settings.kafka_enabled:
        provider.add_span_processor(BatchSpanProcessor(KafkaSpanExporter(settings)))
        logger.info("Span export to Kafka topic %s enabled", settings.kafka_topic_otel_trace)
    else:
        logger.info("Span export disabled (KAFKA_ENABLED=false); traceparent is still propagated")
    trace.set_tracer_provider(provider)


def shutdown_tracing() -> None:
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.shutdown()
