"""Agent runtime service configuration (env vars, UPPER_SNAKE_CASE)."""

from typing import Optional
from urllib.parse import quote_plus

from pydantic import Field, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

from app.core.egress_config import EgressSettings


class Settings(EgressSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Service identity ──
    service_name: str = "harness-service"
    service_version: str = "0.1.0"
    log_level: str = "INFO"

    # ── Server ──
    host: str = "0.0.0.0"
    port: int = 8096
    workers: int = 1
    # Largest request body any route reads (an openapi_doc is up to 1 MB as compact JSON).
    max_request_bytes: int = Field(default=4 * 1024 * 1024, ge=1024)

    # ── PostgreSQL (ai4iplatform_core: registry in schema public, runtime in agent_runtime) ──
    database_url: Optional[str] = None
    postgres_user: Optional[str] = None
    postgres_password: Optional[str] = None
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    core_db_name: str = "ai4iplatform_core"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    checkpoint_pool_size: int = 10

    # ── Redis ──
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: Optional[str] = None
    redis_db: int = 0
    redis_timeout: int = 10

    # ── Upstream services ──
    auth_service_url: str = "http://localhost:8081"
    # inference-service mounts its router under API_PREFIX=/api/v1; the chat
    # route is POST {API_PREFIX}/chat/completions.
    # The API gateway's /api/v1 (APISIX forward-auth), never inference-service
    # directly: the run token must pass /auth/validate on every LLM call for
    # revocation, budget/quota and billing headers. Required, no default.
    llm_base_url: str
    internal_service_token: str = Field(min_length=1)
    http_timeout_s: float = 120.0

    # ── Tool gateway (in-process, app/gateway/) ──
    # A RegistryUnavailable (registry database unreachable) or an unavailable
    # auth-service means the call never reached the tool, so both are retried.
    tool_call_retry_attempts: int = Field(default=3, ge=1)
    tool_call_retry_backoff_s: float = 0.5
    # Timeout for calls to auth-service (run-token validation, mint and revoke):
    # tighter than http_timeout_s above, which is sized for LLM calls.
    internal_http_timeout_s: float = Field(default=5.0, gt=0)
    binding_cache_ttl_s: int = 30
    cache_max_entries: int = 10000
    # EGRESS_* and UPSTREAM_MAX_RESPONSE_BYTES: app/core/egress_config.py.
    discovery_timeout_ms: int = 30000

    # ── Custom Python tools (source_type custom_python) ──
    # They run in the Python tool runner (app/python_runner/), a separate
    # deployment that holds none of this service's secrets. Unset: custom_python
    # tool servers can't be registered and their tools are not called.
    python_runner_url: Optional[str] = None
    # Bearer token the runner requires (its PYTHON_RUNNER_TOKEN).
    python_runner_token: Optional[str] = None

    # ── Worker ──
    worker_concurrency: int = 4
    run_stream: str = "agent-runs"
    run_consumer_group: str = "agent-runtime"
    heartbeat_interval_s: float = 10.0
    heartbeat_stale_s: float = 60.0
    reaper_interval_s: float = 15.0
    agent_status_refresh_s: float = 30.0
    run_token_ttl_grace_s: int = 60

    # ── SSE ──
    sse_wait_s: float = 1.0
    sse_keepalive_s: float = 15.0

    # ── Agent registry ──
    # Base64 32-byte AES-256-GCM key for stored tool credentials; required at startup.
    service_credentials_encryption_key: Optional[str] = None
    registry_list_limit: int = Field(default=1000, ge=1)
    agent_max_skills: int = Field(default=20, ge=1)
    agent_max_tools: int = Field(default=32, ge=1)
    skill_content_max_bytes: int = Field(default=20 * 1024, ge=1)
    tool_drift_check_interval_s: int = Field(default=21600, ge=60)

    # ── A2A ──
    # Public origin put in agent cards (e.g. https://dev.ai4inclusion.org). Unset: taken
    # from X-Forwarded-Proto/X-Forwarded-Host, else the request URL.
    a2a_public_base_url: Optional[str] = None

    # ── Tracing (spans → Kafka → OpenSearch traces-*) ──
    kafka_enabled: bool = False
    kafka_server: str = "localhost:9092"
    kafka_topic_otel_trace: str = "kafka-topic-otel-trace"

    @field_validator("auth_service_url", "llm_base_url", "python_runner_url", "a2a_public_base_url")
    @classmethod
    def no_trailing_slash(cls, v: Optional[str]) -> Optional[str]:
        """Paths are appended to these; a trailing slash would give ``//``."""
        return v.rstrip("/") if v else v

    @model_validator(mode="after")
    def heartbeat_renews_before_the_lease_expires(self):
        # The lease lives heartbeat_stale_s and is renewed every heartbeat_interval_s;
        # otherwise the reaper hands a running run to a second worker.
        if self.heartbeat_interval_s >= self.heartbeat_stale_s:
            raise ValueError("HEARTBEAT_INTERVAL_S must be less than HEARTBEAT_STALE_S")
        return self

    def get_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return (
            f"postgresql+asyncpg://{quote_plus(self.postgres_user or '')}:"
            f"{quote_plus(self.postgres_password or '')}@{self.postgres_host}:"
            f"{self.postgres_port}/{self.core_db_name}"
        )

    def get_checkpoint_conninfo(self) -> str:
        """libpq URL for the psycopg pool used by the LangGraph checkpointer."""
        return self.get_database_url().replace("postgresql+asyncpg://", "postgresql://", 1)

    def get_redis_url(self) -> str:
        auth = f":{quote_plus(self.redis_password)}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"


settings = Settings()
