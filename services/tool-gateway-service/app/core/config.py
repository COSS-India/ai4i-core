"""Tool gateway configuration (env vars, UPPER_SNAKE_CASE, case-insensitive)."""

from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Service identity ──
    service_name: str = "tool-gateway-service"
    service_version: str = "1.0.0"
    environment: str = "unknown"
    log_level: str = "INFO"

    # ── Server ──
    host: str = "0.0.0.0"
    port: int = 8097
    workers: int = 1

    # ── Internal services ──
    auth_service_url: str = "http://localhost:8081"
    platform_core_service_url: str = "http://localhost:8095"
    # Shared secret: sent to platform-core, and required on POST /internal/v1/discover.
    # Empty rejects every discover call with 403.
    internal_service_token: str = ""
    internal_http_timeout_s: float = 5.0

    # ── Caches (seconds / entries) ──
    binding_cache_ttl_s: int = 30
    cache_max_entries: int = 10000

    # ── Egress ──
    # Comma list of `host` or `host:port` that skip the IP check and may use
    # http. Local tests only; empty in every deployed environment.
    egress_allow_hosts: str = ""
    # Extra comma list of CIDRs to deny (cluster pod/service ranges).
    egress_deny_cidrs: str = ""
    # Optional forward proxy for all upstream traffic.
    egress_proxy_url: Optional[str] = None
    # Hard cap on bytes read from an upstream response, before max_output_bytes.
    upstream_max_response_bytes: int = 2 * 1024 * 1024
    discovery_timeout_ms: int = 30000

    # ── Tracing ──
    otel_exporter_otlp_endpoint: Optional[str] = None

    # ── Pay-per-use: one tool_call usage event per billable call (design.md §9) ──
    kafka_enabled: bool = False
    kafka_server: str = "localhost:9092"
    # The topic payperuse_consumer reads (its TOPIC_PAY_PER_USE).
    kafka_topic_otel_trace: str = "kafka-topic-otel-trace"

    @property
    def egress_allow_host_set(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.egress_allow_hosts.split(",") if h.strip())

    @property
    def egress_deny_cidr_list(self) -> list[str]:
        return [c.strip() for c in self.egress_deny_cidrs.split(",") if c.strip()]


settings = GatewaySettings()
