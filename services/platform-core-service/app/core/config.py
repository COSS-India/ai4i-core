"""
Core Service configuration.

Consolidates settings from previously separate services (model-management,
and future feature domains) into a single enterprise-grade settings model.

All env vars use UPPER_SNAKE_CASE; pydantic-settings is case-insensitive so
both .env and OS-level vars are accepted.
"""

import re
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class CoreSettings(BaseSettings):
    """Core-service configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Service identity ──
    service_name: str
    service_version: str
    api_version: str
    debug: bool = False
    environment: str = "unknown"

    # ── Server ──
    host: str = "0.0.0.0"
    port: int = 8095
    workers: int = 1

    # ── Database (single primary DB) ──
    database_url: Optional[str] = None
    postgres_user: Optional[str] = None
    postgres_password: Optional[str] = None
    postgres_host: Optional[str] = None
    postgres_port: Optional[int] = None
    postgres_db: Optional[str] = None

    # Backwards-compatible aliases (model-management-service used APP_DB_*)
    app_db_user: Optional[str] = None
    app_db_password: Optional[str] = None
    app_db_host: Optional[str] = None
    app_db_port: Optional[int] = None
    app_db_name: Optional[str] = None
    core_db_name: Optional[str] = None

    db_pool_size: int = 20
    db_max_overflow: int = 10

    # ── Secondary auth DB (read-only — used by alert feature for RBAC/tenant lookups) ──
    # All optional; if auth_db_name is None we skip init_auth_database() entirely and the
    # alert feature cannot resolve role/tenant emails. Falls back to primary postgres
    # credentials when the auth_db_* overrides are unset.
    auth_db_url: Optional[str] = None
    auth_db_user: Optional[str] = None
    auth_db_password: Optional[str] = None
    auth_db_host: Optional[str] = None
    auth_db_port: Optional[int] = None
    auth_db_name: Optional[str] = None

    # ── Kafka (notification producer) ──
    kafka_enabled: bool = False
    kafka_server: str = "localhost:9092"
    topic_notification: str = "notification.events"

    # ── Alert config sync (background reconciliation against Prometheus / Alertmanager) ──
    # All optional; alert_sync_enabled defaults to False so the merged service can run
    # without alerting wired up. Step 8 (lifespan) gates the background task on this flag.
    alert_sync_enabled: bool = False
    sync_interval: int = 60
    default_receiver_emails: Optional[str] = None
    prometheus_url: Optional[str] = None
    prometheus_timeout: float = 10.0
    # Scrape job label for the vLLM fleet queried by the Service List's
    # Availability column (routes/service.py list_services,
    # app/utils/service_availability.py). Deployment-specific — not one of the
    # jobs in docker-compose/config/prometheus/prometheus.yml's local stack —
    # so each environment with a vLLM fleet sets this to its own Prometheus
    # job_name. None/unset → Availability always reports unknown (null)
    # rather than guessing a job name that doesn't match anything.
    prometheus_vllm_job_name: Optional[str] = None
    # ── Monitoring alerts evaluator (ERROR_RATE_* / LATENCY_*) ──
    # One tick per interval; only the pod that wins the evaluator lock runs it.
    monitoring_eval_enabled: bool = True
    monitoring_eval_interval_s: int = 60
    # Services with fewer requests than this in the window are left out.
    monitoring_min_requests: int = 20
    monitoring_window: str = "5m"
    # ── Daily notification cleanup (failure log retention, past quota ledger rows) ──
    notification_cleanup_interval_s: int = 86400
    # Label carrying the HTTP path on telemetry_obsv_requests_total (and related
    # metrics). Scraped via a K8s Prometheus Operator ServiceMonitor, the target's
    # own "endpoint" label collides with the ServiceMonitor's port-name label of
    # the same name, so Prometheus relabels the original to "exported_endpoint".
    # Local docker-compose Prometheus uses plain static_configs (no ServiceMonitor,
    # no collision), so the metric keeps its literal "endpoint" label there —
    # override PROMETHEUS_API_PATH_LABEL=endpoint in local .env to match.
    prometheus_api_path_label: str = "exported_endpoint"
    alertmanager_url: Optional[str] = None
    prometheus_application_alerts_path: Optional[str] = None
    prometheus_infrastructure_alerts_path: Optional[str] = None
    alertmanager_config_path: Optional[str] = None
    # Where Alertmanager forwards every alert for audit logging — typically the
    # merged service's own endpoint. None → no webhook receiver is generated.
    alert_history_webhook_url: Optional[str] = None

    # ── SMTP / SES (Alertmanager email delivery) ──
    # Written into the `global` block of the generated alertmanager.yml. Read from
    # settings (NOT os.getenv) so they load from .env like everything else.
    smtp_smarthost: Optional[str] = None
    smtp_from: Optional[str] = None
    smtp_auth_username: Optional[str] = None
    smtp_auth_password: Optional[str] = None

    # ── Redis ──
    redis_host: str
    redis_port: int
    redis_password: Optional[str] = None
    redis_db: int = 0
    redis_timeout: int = 10
    # Cache TTLs
    model_cache_ttl_seconds: int = 3600
    service_cache_ttl_seconds: int = 300
    policy_cache_ttl_seconds: int = 3600
    metering_cache_ttl_seconds: int = 60
    # /overview's metering-source first_request_at, cached per tenant scope on
    # its own key: it's a full-retention subquery, and it only moves when a
    # tenant sends its first request.
    metering_first_usage_cache_ttl_seconds: int = 3600
    ppu_tier_cache_ttl_seconds: int = 600
    # Auto-refresh interval exposed to the dashboard (METERING_REFRESH_INTERVAL_SECONDS).
    metering_refresh_interval_seconds: int = 60
    # FALLBACK only: how many days of history the deployment's Prometheus
    # retains, used when Prometheus doesn't report it itself. The metering
    # code reads the real value from /api/v1/status/runtimeinfo
    # (storageRetention; see app/utils/metering_retention.py) and uses it for
    # the custom-range clamp, the vs-previous guard, the first-usage lookback
    # and model_usage_growth_pct's 60-day guard. This setting applies when
    # that endpoint is missing (a Thanos/Mimir proxy), the retention is
    # size-only, or the read fails; set it to the real retention there.
    # Defaults to 15, Prometheus's own default retention. Above the real
    # retention, custom ranges read pruned data (each series' whole
    # cumulative counter counted as usage); below it, days with data read
    # zero.
    prometheus_retention_days: int = 15

    # Closed days of usage_events pyjob's daily_usage_consolidation keeps
    # before dropping them (its USAGE_EVENTS_RETENTION, unset there defaults
    # to EVENT_USAGE_ROLLUP + 1 = 3). Spend Activity's previous-period
    # comparison uses this to tell whether a past day it would otherwise read
    # from usage_events has already been dropped, and reads daily_usage for
    # it instead. Must match the pyjob deployment's actual retention.
    usage_events_retention_days: int = 3

    # ── Model management business rules ──
    max_active_versions_per_model: int = 5
    allow_deprecated_model_changes: bool = True

    # ── Policy type size caps (the only limits on a stored policy type) ──
    max_custom_fields: int = 100
    max_regex_len: int = 1000

    # ── Endpoint validation ──
    run_inference_test: bool = True
    endpoint_validation_timeout_seconds: float = 15.0
    # Both "lenient" and "strict" accept any non-5xx response (threshold < 500).
    # "strict" (originally < 400) was too aggressive — inference servers
    # legitimately return 400/422 for probe payloads even when healthy.
    # The setting is retained for backwards compatibility; both values behave
    # identically. See endpoint_validator._VALIDATION_MODE_THRESHOLDS.
    endpoint_validation_mode: str = "lenient"
    endpoint_validation_skip_tls_verify: bool = False
    # Trusted-network escape hatch. Deployments whose model fleet lives entirely
    # on private infrastructure cannot register any endpoint, because the SSRF
    # guard rejects private addresses by class before it ever attempts a
    # connection.
    # When true, private/reserved addresses are accepted as endpoint hosts.
    # Cloud metadata, loopback, link-local, unspecified, multicast and
    # cluster-internal hostnames stay blocked either way (see
    # security.is_always_blocked_ip). Leave this false on any deployment where
    # service creation is not restricted to trusted admins: enabling it lets
    # anyone who can reach the create-service form probe internal hosts.
    endpoint_validation_allow_private_hosts: bool = False
    # Cap on PATCH /services bulk endpoint-update array size. Each item runs
    # a live probe with endpoint_validation_timeout_seconds, so an unbounded
    # array can outlast a proxy timeout even with concurrent probing.
    bulk_endpoint_update_max_items: int = 50
    # Async (poll-until-done) probes cap both attempts and total wall-clock
    # time so a slow/stuck partner endpoint can't hang a create/update
    # request indefinitely — ULCA's reference implementation polls in an
    # unbounded `while (true)` loop, which we deliberately do not copy.
    endpoint_validation_max_poll_attempts: int = 10
    endpoint_validation_max_poll_wait_seconds: float = 60.0

    # ── Service credential encryption ──
    # Encrypts mm_services.llm_auth_token at rest — see
    # app/core/service_credentials_crypto.py.
    service_credentials_encryption_key: Optional[str] = None
    # Shared secret inference-service presents on GET /internal/services/{id}
    # to receive credentials unmasked. Must match inference-service's
    # MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN.
    internal_service_shared_secret: Optional[str] = None

    # ── External services ──
    auth_service_url: str = ""
    # harness-service's in-process tool gateway: tool-server create/refresh
    # call its POST /internal/v1/discover with internal_service_shared_secret.
    tool_gateway_url: str = "http://localhost:8096"
    tool_gateway_timeout_seconds: float = 30.0
    # Scheduled tool drift check (re-discover every active tool server); one
    # tick per interval, only the pod that wins the lock runs it.
    # Floor of 60 s: 0 or less would re-discover every tool server in a tight loop.
    tool_drift_check_interval_s: int = Field(default=21600, ge=60)
    # Skills (agent registry): largest skill body after front matter and HTML
    # comments are removed, and the most skills one agent version can bind.
    skill_content_max_bytes: int = Field(default=20 * 1024, ge=1)
    agent_max_skills: int = Field(default=20, ge=1)
    # Most rows one tool, agent or skill list returns (ordered by name).
    registry_list_limit: int = Field(default=1000, ge=1)
    model_management_url: str = ""
    # Adopter-facing portal URL, linked from notification/alert emails
    # ("Log in to the <PLATFORM_NAME> Portal ..."). None → link renders as
    # plain text instead of an <a href>.
    portal_url: Optional[str] = None
    # Usage Viewer report branding (AI4IDS-3278). Each blank value falls back to
    # one derived from PLATFORM_NAME (see the get_usage_report_* methods), so no
    # product name is baked into code.
    # Name signed above the team name. None → team name only.
    usage_report_sender_name: Optional[str] = None
    # Email subject: "<prefix> – Monthly programme report – September 2026".
    usage_report_subject_prefix: Optional[str] = None
    # Report title: "Please find attached the <title> for …", and the PDF heading.
    usage_report_title: Optional[str] = None
    # Signature line under "Regards,".
    usage_report_team_name: Optional[str] = None
    # Attachment file name: "<prefix>_<period>.pdf".
    usage_report_filename_prefix: Optional[str] = None
    # Scheduled Usage Viewer report (POST /internal/usage-report/run, triggered
    # daily by the pyjob `usage_report` CronJob). Its frequency is set only on
    # that job (USAGE_REPORT_FREQUENCY). Allows frequencies under a day (30m,
    # 2h …) — test environments only, so a config slip can't email officials
    # every half hour.
    usage_report_allow_subdaily: bool = False
    # Platform Health availability: the share of the period in
    # which every one of these Deployments had at least one Ready pod, from
    # kube-state-metrics' kube_pod_status_ready. Comma-separated Deployment
    # names, in USAGE_REPORT_AVAILABILITY_NAMESPACE (required: environments
    # can share a cluster). Only the inference service for now; vLLM and the
    # API gateway can be added here.
    usage_report_availability_deployments: str = "inference-service"
    usage_report_availability_namespace: Optional[str] = None
    # Next release (retry + send log): sends tried per recipient per period
    # (one per daily run) before giving up.
    # usage_report_max_attempts: int = Field(default=3, ge=1)

    # ── Branding (same PLATFORM_NAME / ADOPTER_LOGO_URL pair as auth-service
    # and kafka-consumers — AI4IDS-3043), copied from the root .env by
    # ./scripts/setup-env.sh. Product name in every notification/alert email;
    # independent of the SMTP From display name (EMAIL_FROM_NAME, read by
    # ai4i_core EmailSettings) — see resolve_smtp_from_name.
    # Required, no in-code default: a missing/blank PLATFORM_NAME fails startup
    # instead of silently sending emails under a baked-in name.
    platform_name: str
    # Absolute http(s) logo URL for email headers. Relative paths are ignored
    # (email clients cannot resolve same-origin paths). Empty ⇒ text brand mark.
    adopter_logo_url: Optional[str] = None

    # ── Logging / Observability ──
    log_level: str = "INFO"
    telemetry_enabled: bool = True

    # ── OpenSearch (traces) ──
    opensearch_url: Optional[str] = Field(
        default=None, description="OpenSearch URL (e.g., http://localhost:9204)"
    )
    opensearch_username: Optional[str] = Field(
        default=None, description="OpenSearch username"
    )
    opensearch_password: Optional[str] = Field(
        default=None, description="OpenSearch password"
    )
    opensearch_index: str = Field(
        default="traces-*", description="OpenSearch traces index pattern"
    )
    # Same cluster/credentials as opensearch_url/username/password above, a
    # different index pattern — request-completion log lines (RequestMiddleware),
    # not OTel trace spans.
    opensearch_logs_index: str = Field(
        default="logs-*", description="OpenSearch request-log index pattern"
    )

    # Which store serves the Usage Dashboard's metering tabs (Overview, Model
    # consumption). "usage_events" (default): usage_events / daily_usage, no
    # Prometheus. "prometheus" / "opensearch": the earlier sources; "dual"
    # computes from both of those and serves Prometheus's numbers.
    metering_data_source: str = Field(
        default="usage_events",
        description='Metering source: "usage_events" | "prometheus" | "dual" | "opensearch"',
    )

    # SAME value auth-service's own PII_ENCRYPTION_KEY uses — needed here to
    # decrypt users.email when resolving a notification's recipients
    # (ai4i_core.kafka.recipients), since auth-service is the only writer of
    # that column but every producer of a notification now decrypts it.
    pii_encryption_key: Optional[str] = Field(default=None, description="Must match auth-service's PII_ENCRYPTION_KEY.")

    # ── Derived helpers ──

    def get_database_url(self) -> str:
        """Build a postgres+asyncpg URL from individual fields if no full URL provided."""
        if self.database_url:
            return self.database_url
        user = self.app_db_user or self.postgres_user
        password = self.app_db_password or self.postgres_password
        host = self.app_db_host or self.postgres_host
        port = self.app_db_port or self.postgres_port
        db = self.core_db_name or self.app_db_name or self.postgres_db
        return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"

    def get_auth_db_url(self) -> Optional[str]:
        """Build a postgres+asyncpg URL for the secondary auth_db engine.

        Returns None if auth_db is not configured (alert feature unavailable).
        Each auth_db_* override falls back to the primary postgres value when unset.
        """
        if self.auth_db_url:
            return self.auth_db_url
        db = self.auth_db_name
        if not db:
            return None
        user = self.auth_db_user or self.app_db_user or self.postgres_user
        password = (
            self.auth_db_password or self.app_db_password or self.postgres_password
        )
        host = self.auth_db_host or self.app_db_host or self.postgres_host
        port = self.auth_db_port or self.app_db_port or self.postgres_port
        return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"

    def get_redis_url(self) -> str:
        if self.redis_password:
            return f"redis://:{self.redis_password}@{self.redis_host}:{self.redis_port}/{self.redis_db}"
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"

    def get_opensearch_url(self) -> str:
        """Get OpenSearch URL from configuration."""
        return self.opensearch_url

    def get_platform_name(self) -> str:
        """Product name for email copy (PLATFORM_NAME, validated non-blank)."""
        return self.platform_name

    def get_adopter_logo_url(self) -> Optional[str]:
        """Absolute http(s) logo for email headers; None when unset/invalid."""
        raw = (self.adopter_logo_url or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
        return None

    def resolve_smtp_from_name(self, email_from_name: str) -> str:
        """SMTP From display name: explicit EMAIL_FROM_NAME, else platform name.

        The provider is built from ai4i_core EmailSettings, so
        dependencies/services.py passes that value in and applies this result
        when constructing the client."""
        return (email_from_name or "").strip() or self.get_platform_name()

    def _usage_report_text(self, value: Optional[str], default: str) -> str:
        return (value or "").strip() or default

    def get_usage_report_subject_prefix(self) -> str:
        return self._usage_report_text(self.usage_report_subject_prefix, self.get_platform_name())

    def get_usage_report_title(self) -> str:
        return self._usage_report_text(self.usage_report_title, f"{self.get_platform_name()} Adoption report")

    def get_usage_report_team_name(self) -> str:
        return self._usage_report_text(self.usage_report_team_name, f"{self.get_platform_name()} Support Team")

    def get_usage_report_filename_prefix(self) -> str:
        """Safe in any file system: spaces become "-", anything but letters,
        digits, ".", "_" and "-" is dropped."""
        raw = self._usage_report_text(
            self.usage_report_filename_prefix, f"{self.get_platform_name()}_Programme-Report"
        )
        safe = re.sub(r"[^A-Za-z0-9._-]", "", re.sub(r"\s+", "-", raw)).strip("._-")
        return safe or "Usage-Report"

    @field_validator(
        "usage_report_sender_name", "usage_report_subject_prefix",
        "usage_report_title", "usage_report_team_name",
    )
    @classmethod
    def validate_usage_report_text(cls, v: Optional[str]) -> Optional[str]:
        # The subject goes into an email header; a line break would let the
        # value inject headers (and EmailMessage would reject every send).
        if v is not None and ("\r" in v or "\n" in v):
            raise ValueError("must not contain line breaks")
        return v

    @field_validator("platform_name")
    @classmethod
    def validate_platform_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("PLATFORM_NAME must be set to the product name used in emails")
        return v


settings = CoreSettings()
