"""Agent runtime service configuration (env vars, UPPER_SNAKE_CASE)."""

from typing import Optional
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Service identity ──
    service_name: str = "agent-runtime-service"
    service_version: str = "0.1.0"
    environment: str = "development"
    log_level: str = "INFO"
    debug: bool = False

    # ── Server ──
    host: str = "0.0.0.0"
    port: int = 8096
    workers: int = 1

    # ── PostgreSQL (ai4iplatform_core; tables in schema agent_runtime) ──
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
    platform_core_url: str = "http://localhost:8095"
    tool_gateway_url: str = "http://localhost:8097"
    tool_gateway_attempts: int = 3
    tool_gateway_backoff_s: float = 0.5
    # inference-service mounts its router under API_PREFIX=/api/v1; the chat
    # route is POST {API_PREFIX}/chat/completions.
    # The API gateway's /api/v1 (APISIX forward-auth), never inference-service
    # directly: the run token must pass /auth/validate on every LLM call for
    # revocation, budget/quota and billing headers. Required, no default.
    llm_base_url: str
    internal_service_token: str
    http_timeout_s: float = 120.0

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

    # ── A2A ──
    # Public origin put in agent cards (e.g. https://dev.ai4inclusion.org). Unset: taken
    # from X-Forwarded-Proto/X-Forwarded-Host, else the request URL.
    a2a_public_base_url: Optional[str] = None

    # ── Tracing (spans → Kafka → OpenSearch traces-*) ──
    kafka_enabled: bool = False
    kafka_server: str = "localhost:9092"
    kafka_topic_otel_trace: str = "kafka-topic-otel-trace"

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
