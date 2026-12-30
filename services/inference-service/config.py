"""
Configuration for inference service.
Loads settings from environment variables and defaults.
"""

from typing import Optional
from pydantic_settings import BaseSettings
from pydantic import Field, model_validator
from dotenv import load_dotenv


# Load .env file
load_dotenv()


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Service configuration
    SERVICE_NAME: str = Field("inference-service", description="Service name")
    SERVICE_VERSION: str = Field("release-2.6", description="Service version reported in traces")
    HOST: str = Field("0.0.0.0", description="Host to bind to")
    # Default matches the Dockerfile EXPOSE/HEALTHCHECK port — a container
    # started without PORT set must still pass its health check.
    PORT: int = Field(8090, description="Port to bind to")
    # Scale via k8s replicas rather than in-pod workers; >1 also requires
    # prometheus_client multiprocess mode for consistent /metrics.
    WORKERS: int = Field(1, description="Number of worker processes")
    LOG_LEVEL: str = Field("INFO", description="Logging level")
    DEBUG: bool = Field(False, description="Debug mode")
    ENABLE_DOCS: bool = Field(
        True, description="Expose /docs and /openapi.json (disable in production)"
    )
    CORS_ALLOW_ORIGINS: str = Field(
        "*", description="Comma-separated list of allowed CORS origins"
    )

    # API configuration
    API_PREFIX: str = Field("/api/v1", description="API prefix for routes")

    # Resolver cache
    CACHE_TTL_SECONDS: int = Field(
        300, description="In-memory service-resolution cache TTL in seconds"
    )

    # Redis — read-only, and only for the inference-type catalogue
    # (core:inference_type:*, written by platform-core). Must point at the same
    # host AND logical DB as platform-core or the keys will not be found; both
    # default to DB 0. The catalogue falls back to platform-core over HTTP and
    # then to a stale snapshot, so an unset or unreachable Redis degrades the
    # billing-unit label rather than breaking inference.
    REDIS_HOST: str = Field("localhost", description="Redis host")
    REDIS_PORT: int = Field(6379, description="Redis port")
    REDIS_PASSWORD: Optional[str] = Field(None, description="Redis password")
    REDIS_DB: int = Field(0, description="Redis logical DB; must match platform-core")
    REDIS_TIMEOUT: int = Field(10, description="Redis socket timeout in seconds")
    # OpenAI Responses API: how long the owner and serving service of a
    # response are kept, so GET / cancel / DELETE /responses/{id} can reach it
    # (30 days, OpenAI's own retention). The model server decides how long it
    # keeps the response itself.
    RESPONSES_STORE_TTL_SECONDS: int = Field(
        2592000, gt=0, description="Seconds a /responses response id stays retrievable through this service"
    )
    # How often the billing worker fetches the background responses nobody
    # has fetched finished, so each is billed once it ends. 0 turns it off.
    RESPONSES_BILLING_POLL_SECONDS: int = Field(
        30, ge=0, description="Seconds between the billing worker's polls of unfinished background responses"
    )

    # Model Management Service
    MODEL_MANAGEMENT_SERVICE_URL: Optional[str] = Field(
        None, description="Model management service URL"
    )
    MODEL_MANAGEMENT_SERVICE_TIMEOUT: int = Field(
        30, description="Model management service timeout in seconds"
    )
    # Sent as X-Internal-Service-Token when resolving a service — must match
    # platform-core-service's INTERNAL_SERVICE_SHARED_SECRET. Never log this.
    MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN: Optional[str] = Field(
        None, description="Shared secret for the internal service-resolution call"
    )

    # Triton configuration
    DEFAULT_TRITON_TIMEOUT: int = Field(300, description="Triton inference HTTP timeout in seconds")

    # OpenAI-compatible LLM proxy configuration
    # Endpoint resolution is handled via MMS (model management service) using
    # the serviceId from the request payload — no static endpoint config needed.
    # Limit on connecting to any OpenAI-compatible upstream, and the chat
    # response timeout when TIMEOUT_CHAT_COMPLETIONS_API is not set.
    TIMEOUT_LLM_INFERENCE: int = Field(600, description="LLM upstream HTTP timeout in seconds")
    TIMEOUT_CHAT_COMPLETIONS_API: Optional[int] = Field(
        None, gt=0,
        description="/chat/completions and /chat upstream HTTP timeout in seconds (default: TIMEOUT_LLM_INFERENCE)",
    )

    # OpenAI-compatible audio routes, one timeout per endpoint. Separate from
    # TIMEOUT_LLM_INFERENCE, so long audio can be allowed without also making
    # chat wait longer on a hung model.
    TIMEOUT_AUDIO_TRANSCRIPTIONS_API: int = Field(
        600, gt=0, description="/audio/transcriptions upstream HTTP timeout in seconds"
    )
    TIMEOUT_AUDIO_TRANSLATIONS_API: int = Field(
        600, gt=0, description="/audio/translations upstream HTTP timeout in seconds"
    )
    TIMEOUT_AUDIO_SPEECH_API: int = Field(
        600, gt=0, description="/audio/speech upstream HTTP timeout in seconds"
    )
    # /audio/speech takes text, so it has no upload limit.
    MAX_UPLOAD_MB_AUDIO_TRANSCRIPTIONS_API: int = Field(
        500, gt=0, description="Largest audio file /audio/transcriptions accepts, in MB"
    )
    MAX_UPLOAD_MB_AUDIO_TRANSLATIONS_API: int = Field(
        500, gt=0, description="Largest audio file /audio/translations accepts, in MB"
    )

    # Telemetry/Observability
    OTEL_EXPORTER_OTLP_ENDPOINT: Optional[str] = Field(
        None, description="OpenTelemetry OTLP exporter endpoint"
    )
    # Off by default — only the logging/streaming compose profiles bring Kafka
    # up. When false, traces are not exported (spans never written to stdout).
    # Never imports kafka-python when false, avoiding the bootstrap retry storm
    # on services without a broker. Flip to true in services/inference-service/.env
    # when running `--profile logging` or `--profile streaming`.
    KAFKA_ENABLED: bool = Field(False, description="Ship OTel trace spans to Kafka")
    KAFKA_SERVER: str = Field(
        "localhost:9092", description="Kafka bootstrap servers for trace export"
    )
    KAFKA_TOPIC_OTEL_TRACE: str = Field(
        "kafka-topic-otel-trace", description="Kafka topic for OTel trace spans"
    )

    # PII — Presidio spaCy model names (must match models baked into the image)
    PII_SPACY_EN_MODEL: str = Field("en_core_web_lg", description="spaCy model for English PII detection")
    PII_SPACY_MULTILINGUAL_MODEL: str = Field("xx_ent_wiki_sm", description="spaCy model for non-English PII detection")

    # Platform-core — used by the guardrail to re-cache expired policies and write audit logs.
    # Falls back to MODEL_MANAGEMENT_SERVICE_URL/TOKEN when unset (both point at platform-core).
    PLATFORM_CORE_URL: Optional[str] = Field(None, description="Internal URL of platform-core-service")
    PLATFORM_CORE_INTERNAL_TOKEN: Optional[str] = Field(None, description="Shared secret for platform-core internal calls")

    @model_validator(mode="after")
    def _set_platform_core_defaults(self) -> "Settings":
        if not self.PLATFORM_CORE_URL:
            self.PLATFORM_CORE_URL = self.MODEL_MANAGEMENT_SERVICE_URL
        if not self.PLATFORM_CORE_INTERNAL_TOKEN:
            self.PLATFORM_CORE_INTERNAL_TOKEN = self.MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN
        return self

    # Security — user-supplied audio/image URI downloads (SSRF guard)
    ALLOW_PRIVATE_DOWNLOAD_HOSTS: bool = Field(
        False,
        description="Allow audio/image URI downloads from private/loopback addresses "
        "(enable only for local development)",
    )

    class Config:
        """Pydantic config for loading from .env file."""
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True
        # Allow other libs (e.g. ai4i_core.observability with OBSERVE_UTIL_*)
        # to read their own vars from the same .env without tripping validation.
        extra = "ignore"


# Global settings instance
settings = Settings()
