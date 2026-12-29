# platform-core-service

**Port:** `8095` · **Stack:** FastAPI, Python 3.11, SQLAlchemy (async) · **Database:** PostgreSQL
`ai4iplatform_core`, with read access to `ai4iplatform_auth` · **Cache:** Redis

platform-core-service is where the platform is set up and reported on. It owns the model and service
catalogue, tiers and quotas, PII policies, usage reports, alert rules, notification settings and
shared configuration.

## Capabilities by domain

### Model and service catalogue

1. Register models with versions. A version is `ACTIVE` or `DEPRECATED`, and a model can have up to
   5 active versions by default.
2. Create services that run a model version. A service holds the endpoint, the type of model server,
   the price and the tiers that may use it.
3. Test the endpoint before a service is saved. Private network addresses are refused unless the
   operator allows them.
4. Publish and unpublish services. A published service must be unpublished before it can be deleted.
5. The access token for a model server is encrypted in the database, and only the internal API
   returns it.

### Tiers, usage and metering

1. A tier sets a monthly quota for each inference type and a rate limit for each minute.
2. Usage views show units, cost and remaining budget and quota for each institution, Application and
   API key.
3. Metering views show requests, units and trends by institution, service and model.

### PII policies

1. Policies are grouped by category and sub-category, and built from policy types. A type names what
   to detect and how to treat it.
2. A policy applies to the prompt, the reply, or both. A global policy applies to all chat traffic.
   Other policies apply to the Applications that select them.
3. inference-service reads the policies and does the masking. platform-core-service stores one audit
   row for each check.

### Alerts and notifications

1. **Notifications** are emails about budget, quota, tier and API key events. Administrators manage
   the catalogue, and each institution chooses what it receives.
2. **Monitoring alerts** (error rate and latency) are checked every minute against Prometheus.
3. **Alert rules** are PromQL rules with receivers and routing. They are written to the Prometheus and
   Alertmanager configuration files when `ALERT_SYNC_ENABLED` is on.

### Telemetry and configuration

1. Trace search reads the OpenSearch `traces-*` index. Institution Admins see their own institution
   only.
2. `/config` stores the lists used across the portal. See
   [Config management](../CONFIG_MANAGEMENT.md).

## Component layout

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
flowchart LR
    R["routes<br/>API endpoints"] -- "calls" --> S["services<br/>catalogue, policies, usage,<br/>alerts, notifications"]
    S -- "reads, writes" --> P["repositories<br/>data access"]
    P -- "SQL" --> PG[("🗄️ core database")]
    P -- "SQL, read only" --> AD[("🗄️ auth database")]
    S -- "cache" --> RD[("⚡ Redis")]
    S -- "search traces" --> OS[("🔎 OpenSearch")]
    S -- "read metrics,<br/>write alert rules" --> PR["📈 Prometheus,<br/>Alertmanager"]
    S -- "events" --> K("📨 Kafka")

    classDef svc     fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store   fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef backend fill:#f1f5f9,stroke:#475569,stroke-width:1.5px,color:#1e293b;
    classDef obs     fill:#ffedd5,stroke:#ea580c,stroke-width:1.5px,color:#7c2d12;
    class R,S,P svc
    class PG,AD,RD,OS,PR store
    class K obs
```

| Layer | Modules |
|-------|---------|
| Routes | model, models_openai, service, inference_types, pay_per_use, usage, application_usage, metering, policy, alert, alert_catalog, monitoring_catalog, notification, notification_subscription, config, telemetry, internal, health |
| Services | model-management, pay_per_use, policy_management, alert-management, notification_management, config_management, usage_report, metering, telemetry, cache |
| Background tasks | Alert rule sync, monitoring alert check (every 60 seconds, on one instance), daily clean-up of notification records |

## API endpoints

All paths start with `/api/v1`. Source: `services/platform-core-service/app/routes/`.

### Models, services and inference types

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/models` | Models in the OpenAI list format |
| GET, POST, PATCH | `/models/list` | List, create or update models |
| GET, DELETE | `/models/list/{model_id}` | Read or delete a model version |
| GET, POST, PATCH | `/services` | List, create, update or publish services |
| GET, DELETE | `/services/{service_id}` | Read or delete a service |
| GET | `/services/try-it-service-list` | Services offered for public trial. Open through a public gateway route with a rate limit |
| GET, POST | `/inference-types` | List or create inference types |
| GET, PUT, DELETE | `/inference-types/{name}` | Read, update or delete an inference type |

### Tiers, usage and metering

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/pay-per-use/tiers` | List tiers |
| GET, POST, PATCH | `/pay-per-use/tier` | Read, create or update a tier |
| PATCH | `/pay-per-use/tier/{tier_id}/status` | Activate or deactivate a tier |
| GET | `/pay-per-use/usage-summary` | Totals for all institutions |
| GET | `/pay-per-use/usage-tenants` | Usage by institution |
| GET | `/pay-per-use/usage-tenant` | Usage of one institution |
| GET | `/pay-per-use/usage-applications-summary` | Totals for the Applications of an institution |
| GET | `/pay-per-use/usage-applications` | Usage by Application |
| GET | `/pay-per-use/usage-application` | Usage of one Application |
| GET | `/metering/overview` | Request totals and trends |
| GET | `/metering/tenant-consumption` | Consumption by institution |
| GET | `/metering/service-consumption` | Consumption by service |
| GET | `/metering/model-consumption` | Consumption by model |

### PII policies

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST, PUT | `/policies` | List, create or update policies |
| GET, DELETE | `/policies/{id}` | Read or delete a policy |
| GET, POST | `/policies/categories` | List or create categories |
| PATCH, DELETE | `/policies/categories/{category_id}` | Update or delete a category |
| PATCH | `/policies/categories/{category_id}/status` | Turn a category on or off |
| GET, POST | `/policies/sub-categories` | List or create sub-categories |
| PATCH, DELETE | `/policies/sub-categories/{sub_category_id}` | Update or delete a sub-category |
| PATCH | `/policies/sub-categories/{sub_category_id}/status` | Turn a sub-category on or off |
| GET, POST, PUT | `/policies/policy-types` | List, create or update policy types |
| GET, DELETE | `/policies/policy-types/{policy_type_id}` | Read or delete a policy type |

### Alerts and notifications

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST | `/alerts/definitions` | List or create alert rules |
| GET, PUT, DELETE | `/alerts/definitions/{alert_id}` | Read, update or delete an alert rule |
| PATCH | `/alerts/definitions/{alert_id}/enabled` | Turn an alert rule on or off |
| GET, POST | `/alerts/receivers` | List or create receivers |
| GET, PUT, DELETE | `/alerts/receivers/{receiver_id}` | Read, update or delete a receiver |
| GET, POST | `/alerts/routing-rules` | List or create routing rules |
| GET, PUT, DELETE | `/alerts/routing-rules/{rule_id}` | Read, update or delete a routing rule |
| PATCH | `/alerts/routing-rules/timing` | Change grouping and repeat times |
| GET | `/alerts/history` | Alerts that fired |
| POST | `/alerts/history/webhook` | Called by Alertmanager when an alert fires |
| GET | `/notification-alerts/catalog` | List the notifications |
| PATCH | `/notification-alerts/catalog/{name}` | Change a notification's levels and default recipients |
| PATCH | `/notification-alerts/monitoring-catalog/{name}` | Change a monitoring alert's levels |
| GET | `/notification-alerts/subscriptions` | An institution's notification choices |
| PUT, PATCH | `/notification-alerts/subscriptions/{notification_id}` | Change a choice or its recipients |

### Configuration, telemetry and health

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST | `/config` | List or create configuration entries |
| GET, PUT, DELETE | `/config/{config_id}` | Read, update or delete an entry |
| GET | `/telemetry/traces/search` | Search traces |
| GET | `/telemetry/traces/{trace_id}` | Read one trace |
| GET | `/platform-core/health` | Health |

### Internal endpoints

Called by other services on the private network. These paths have no `/api/v1` prefix, and the gateway
must not route them.

| Method | Path | Caller and purpose |
|--------|------|--------------------|
| GET | `/internal/services/{service_id}` | inference-service: endpoint and settings of a service |
| GET | `/internal/policies/{policy_id}` | inference-service: one PII policy |
| GET | `/internal/policies/global` | inference-service: the global PII policies |
| POST | `/internal/policy-audit-logs` | inference-service: store the audit row of a PII check |
| POST | `/internal/ppu/billing-cycle-reset` | Monthly rollover: start a new quota month |
| POST | `/internal/usage-report/run` | Scheduled job: build and send the usage report |

## Data model

The 26 tables, their columns and links are in
[Database schema: ai4iplatform_core](../database-schema/README.md#ai4iplatform_core).

## Integration

1. **APISIX gateway** checks the caller first. platform-core-service trusts the identity headers and
   also checks the role and institution where needed.
2. **inference-service** reads services and policies through the internal endpoints.
3. **auth-service** owns the auth database, which platform-core-service only reads. It is also told
   when a tier becomes active again.
4. **Prometheus and Alertmanager.** Alert rules go out, fired alerts come back by webhook, and metrics
   are read for monitoring alerts.
5. **OpenSearch** is read for trace search.
6. **Kafka.** Monitoring alerts and quota changes are published to `notification.events`.
7. **SMTP.** The usage report is emailed as a file.

## Key environment variables

| Group | Variables |
|-------|-----------|
| Core database | `DATABASE_URL`, or `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` and `CORE_DB_NAME`; `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` |
| Auth database (read) | `AUTH_DB_NAME`, `AUTH_DB_USER`, `AUTH_DB_PASSWORD`, `AUTH_DB_HOST`, `AUTH_DB_PORT` |
| Redis and cache times | `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_DB`, `REDIS_TIMEOUT`, `MODEL_CACHE_TTL_SECONDS`, `SERVICE_CACHE_TTL_SECONDS`, `POLICY_CACHE_TTL_SECONDS`, `PPU_TIER_CACHE_TTL_SECONDS` |
| Kafka | `KAFKA_ENABLED`, `KAFKA_SERVER`, `TOPIC_NOTIFICATION` |
| Encryption and internal calls | `PII_ENCRYPTION_KEY`, `SERVICE_CREDENTIALS_ENCRYPTION_KEY`, `INTERNAL_SERVICE_SHARED_SECRET`, `AUTH_SERVICE_URL` |
| Catalogue rules | `MAX_ACTIVE_VERSIONS_PER_MODEL`, `RUN_INFERENCE_TEST`, `ENDPOINT_VALIDATION_MODE`, `ENDPOINT_VALIDATION_TIMEOUT_SECONDS`, `ENDPOINT_VALIDATION_SKIP_TLS_VERIFY`, `ENDPOINT_VALIDATION_ALLOW_PRIVATE_HOSTS` |
| Metering and usage report | `METERING_DATA_SOURCE`, `METERING_CACHE_TTL_SECONDS`, `USAGE_EVENTS_RETENTION_DAYS`, `USAGE_REPORT_*`, `PORTAL_URL`, `PLATFORM_NAME` |
| Alert rules | `ALERT_SYNC_ENABLED`, `SYNC_INTERVAL`, `PROMETHEUS_APPLICATION_ALERTS_PATH`, `PROMETHEUS_INFRASTRUCTURE_ALERTS_PATH`, `ALERTMANAGER_URL`, `ALERTMANAGER_CONFIG_PATH`, `ALERT_HISTORY_WEBHOOK_URL`, `SMTP_*` |
| Monitoring alerts | `MONITORING_EVAL_ENABLED`, `MONITORING_EVAL_INTERVAL_S`, `MONITORING_MIN_REQUESTS`, `MONITORING_WINDOW`, `PROMETHEUS_URL`, `PROMETHEUS_TIMEOUT` |
| OpenSearch | `OPENSEARCH_URL`, `OPENSEARCH_USERNAME`, `OPENSEARCH_PASSWORD`, `OPENSEARCH_INDEX`, `OPENSEARCH_LOGS_INDEX` |

> All settings: `services/platform-core-service/app/core/config.py`.
