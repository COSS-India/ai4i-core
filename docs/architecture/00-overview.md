# Overall Architecture

AI Switch (`ai4i-core`) is a multi-tenant AI inference platform. Institutions call language,
speech, vision and chat models through one set of APIs. The platform checks who is calling,
applies their limits, runs the model, and records what was used.

It has a web portal, three FastAPI services, a set of background workers, and shared data stores.

Related pages:

1. [auth-service](./01-auth-service.md)
2. [platform-core-service](./02-platform-core-service.md)
3. [inference-service](./03-inference-service.md)
4. [Roles and permissions](./04-roles-and-permissions.md)
5. [Application workflows](./05-application-workflows.md)
6. [Database schema](../database-schema/README.md)

## System diagram

![System architecture: portal and client applications, the APISIX gateway, three services, background workers, and the data stores](../images/architecture.png)

<details>
<summary>Mermaid source (architecture.mmd)</summary>

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
flowchart TB
    Portal(["🖥️ Portal · Next.js · :3000"]):::client
    App(["💻 Client applications"]):::client
    GW{{"🚪 APISIX Gateway<br/><i>TLS, routing, rate limit</i>"}}:::gw

    subgraph Services["Application Services · FastAPI"]
        AUTH("🔐 auth-service · :8081<br/>users, institutions, API keys"):::svc
        CORE("🧩 platform-core-service · :8095<br/>catalogue, tiers, policies, usage"):::svc
        INF("⚙️ inference-service · :8090<br/>runs the model calls"):::svc
    end

    IDP(["🔑 Google sign-in<br/>(external, optional)"]):::backend
    BK(["🤖 Model servers (external)<br/>Triton, OpenAI-compatible"]):::backend

    KAFKA("📨 Kafka<br/>usage spans, notification events"):::obs

    subgraph Workers["Background Workers"]
        JOB("⏰ scheduled jobs<br/>usage roll-up, reminders, report"):::obs
        PPU("💳 payperuse consumer<br/>bills each request"):::obs
        NTF("🔔 notifications consumer<br/>sends notification emails"):::obs
    end

    subgraph Data["Data Plane"]
        direction LR
        RD[("⚡ Redis<br/>keys, limits, cache")]:::store
        PG[("🗄️ PostgreSQL<br/>auth and core databases")]:::store
    end
    MAIL(["📧 SMTP mail server<br/>(external)"]):::backend

    Portal -- "1. signed token (JWT)" --> GW
    App -- "1. API key" --> GW
    GW -- "2. may this caller proceed?" --> AUTH
    GW -- "3. portal requests" --> CORE
    GW -- "3. inference requests" --> INF
    INF -- "4. find the service" --> CORE
    INF -- "5. run the model" --> BK
    INF -- "6. usage spans" --> KAFKA
    AUTH -- "sign-in" --> IDP
    Services -. "limits and cache" .-> RD
    AUTH -- "read, write" --> PG
    CORE -- "read, write" --> PG
    KAFKA -- "7. spans" --> PPU
    KAFKA -- "7. events" --> NTF
    PPU -- "8. charges, usage" --> PG
    JOB -- "read, write" --> PG
    NTF -- "9. email" --> MAIL

    classDef client  fill:#ede9fe,stroke:#7c3aed,stroke-width:1.5px,color:#4c1d95;
    classDef gw      fill:#e0e7ff,stroke:#4f46e5,stroke-width:1.5px,color:#312e81;
    classDef svc     fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store   fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef backend fill:#f1f5f9,stroke:#475569,stroke-width:1.5px,color:#1e293b;
    classDef obs     fill:#ffedd5,stroke:#ea580c,stroke-width:1.5px,color:#7c2d12;
```

</details>

The numbers show the order of one inference request. The dotted line is Redis, which every
service uses for limits and cached values.

### Components

| Component | What it does |
|-----------|--------------|
| Portal (`frontend/simple-ui`) | Next.js web app for administrators, institutions and trial users |
| APISIX gateway | The public entry point. Ends TLS, routes requests, asks auth-service whether a caller may proceed, and applies the rate limit |
| auth-service | Sign-in, users, roles, institutions, Applications, API keys and budgets |
| platform-core-service | Model and service catalogue, tiers, PII policies, usage reports, alerts and notification settings |
| inference-service | Runs the model calls, with PII masking for chat and fallback services |
| payperuse consumer | Reads usage spans from Kafka, prices them, and updates budgets, quotas and usage rows |
| notifications consumer | Reads notification events from Kafka and sends the emails |
| Scheduled jobs (`services/pyjob`) | Daily usage roll-up, monthly partitions, API key expiry reminders, and the periodic usage report |
| Shared library (`libs/ai4i_core`) | Logging, metrics, tracing, email, encryption and audit helpers used by all services |

### What Kafka carries

| Topic | Written by | Read by |
|-------|------------|---------|
| `kafka-topic-otel-trace` | inference-service | payperuse consumer (billing) and Fluent Bit (trace storage) |
| `notification.events` | auth-service, platform-core-service, payperuse consumer, scheduled jobs | notifications consumer |

Usage spans are the source of billing data, so Kafka is part of the business flow and not only
of monitoring.

## Request path (sequence)

Every external request is checked at the gateway. The gateway calls auth-service
`/auth/validate`, which returns identity headers that the target service trusts.

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#075985','actorLineColor':'#94a3b8','signalColor':'#94a3b8','signalTextColor':'#333333','noteBkgColor':'#ffedd5','noteBorderColor':'#ea580c','noteTextColor':'#7c2d12','sequenceNumberColor':'#ffffff','labelBoxBkgColor':'#f1f5f9','labelBoxBorderColor':'#475569','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
sequenceDiagram
    autonumber
    participant C as 🖥️ Portal or client application
    participant GW as 🚪 APISIX gateway
    participant A as 🔐 auth-service
    participant S as 🧩 platform-core-service<br/>or ⚙️ inference-service

    C->>GW: Request with a JWT or an API key
    GW->>A: GET /auth/validate
    note right of A: Identify the caller,<br/>check permission and limits
    A-->>GW: 200 and identity headers
    GW->>S: Request with identity headers
    S-->>GW: Response
    GW-->>C: Response
```

Permissions are defined in one place, `services/auth-service/api_permissions.json`, which maps a
method and path to a permission. auth-service and platform-core-service also check the caller's
role and institution inside the endpoints that need it, for example to keep an Institution Admin
inside their own institution.

The full flows (sign-in, access checks, inference, billing, admin setup) are in
[Application workflows](./05-application-workflows.md).

> **Local development has no APISIX.** The portal's Next.js proxy
> (`frontend/simple-ui/src/pages/api/v1/[...proxy].ts`) does the same check against
> `/auth/validate`.

## Trust boundaries

| Boundary | How it is protected |
|----------|---------------------|
| Internet to gateway | TLS. Callers present a signed token (JWT) or an API key |
| Gateway to services | Services trust the identity headers, so they must be reachable only through the gateway. The gateway must drop identity headers sent by a caller |
| Service to service | Direct HTTP on the private network under `/internal`. The gateway must not route `/internal`. Calls that return credentials also need a shared token (`X-Internal-Service-Token`) |
| Services to data stores | Private network, with a username and password per store |
| Platform to outside | Model servers, the SMTP mail server, and Google sign-in when it is turned on |

## Infrastructure inventory

Defined in [`docker-compose/docker-compose.yml`](../../docker-compose/docker-compose.yml), on the
network `ai4i-network`. The application services and the portal run **natively** on the host in
local development, not as Compose containers. See
[`docker-compose/SETUP-GUIDE.md`](../../docker-compose/SETUP-GUIDE.md).

| Component | Container | Host port | Role | Profile |
|-----------|-----------|-----------|------|---------|
| PostgreSQL 18 | `ai4i-postgres` | 5432 | Main relational store (SCRAM-SHA-256) | core |
| Redis 8 | `ai4i-redis` | 6379 | API key records, limit flags, cached policies and services, sign-in state | core |
| Kafka 4.3 (KRaft) | `ai4i-kafka` | 9092 | Usage spans and notification events | core |
| Prometheus | `ai4i-prometheus` | 9090 | Collects and stores metrics | `monitoring` |
| Alertmanager | `ai4i-alertmanager` | 9095 | Routes alerts | `monitoring` |
| Grafana | `ai4i-grafana` | 3001 | Dashboards | `monitoring` |
| Node Exporter | `ai4i-node-exporter` | 9100 | Host metrics | `monitoring` |
| Kafka Exporter | `ai4i-kafka-exporter` | 9308 | Kafka metrics | `monitoring` |
| OpenSearch | `ai4i-opensearch` | 9200 | Stores logs (`logs-*`) and traces (`traces-*`) | `logging` |
| OpenSearch Dashboards | `ai4i-opensearch-dashboards` | 5601 | Search logs and traces | `logging` |
| Fluent Bit | `ai4i-fluent-bit` | none | Ships logs and spans to OpenSearch | `logging` |

Database migrations run from the host with `./scripts/migrate.sh`.

| Application | Port |
|-------------|------|
| Portal | 3000 |
| auth-service | 8081 |
| inference-service | 8090 |
| platform-core-service | 8095 |

## Databases

| Store | Owner | What it holds |
|-------|-------|---------------|
| `ai4iplatform_auth` (PostgreSQL) | auth-service | Users, credentials, roles, permissions, institutions, Applications, API keys, tokens |
| `ai4iplatform_core` (PostgreSQL) | platform-core-service | Models, services, tiers, usage, PII policies, notification settings, alert rules, audit logs |
| Redis | shared | API key records and limit flags, cached policies and service access, rate limits, sign-in state |
| OpenSearch | shared | Logs and traces |

inference-service has no database. Tables, columns and links between the two databases are in
[Database schema](../database-schema/README.md).

### Who reads and writes what

| Component | auth database | core database | Redis | Kafka | OpenSearch |
|-----------|---------------|---------------|-------|-------|------------|
| auth-service | read, write | read; write budgets, audit log and notification records | read, write | write events | none |
| platform-core-service | read | read, write | read, write | write events | read traces |
| inference-service | none | none | read; write cached policies | write spans | none |
| payperuse consumer | read | read, write | read, write | read spans, write events | none |
| notifications consumer | none | write failures | read, write | read events | none |
| Scheduled jobs | read | read, write | read, write | write events | none |
| Fluent Bit | none | none | none | read spans | write |

## A note on observability scope

![Observability pipeline: logs and spans go through Fluent Bit to OpenSearch, and metrics go to Prometheus](../images/observability.png)

<details>
<summary>Mermaid source (observability.mmd)</summary>

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
flowchart LR
    ALL("🔐 auth-service<br/>🧩 platform-core-service<br/>⏰ consumers and jobs"):::svc
    INF("⚙️ inference-service"):::svc

    K("📨 Kafka<br/>kafka-topic-otel-trace"):::obs
    FB("🔀 Fluent Bit"):::obs
    PROM[("📈 Prometheus")]:::store
    OSL[("🔎 OpenSearch<br/>logs-*")]:::store
    OST[("🔎 OpenSearch<br/>traces-*")]:::store
    AM("🔔 Alertmanager"):::ui
    GRAF("📊 Grafana<br/>:3001"):::ui
    DASH("📊 OpenSearch Dashboards<br/>:5601"):::ui
    CORE("🧩 platform-core-service<br/>trace search,<br/>monitoring alerts"):::svc

    ALL -- "logs" --> FB
    INF -- "logs" --> FB
    INF == "spans" ==> K
    K == "spans" ==> FB
    INF -. "metrics" .-> PROM

    FB -- "logs" --> OSL
    FB == "spans" ==> OST
    PROM -. "charts" .-> GRAF
    PROM -. "firing alerts" .-> AM
    OSL -- "search" --> DASH
    OST -- "search" --> DASH
    OST == "trace search" ==> CORE
    PROM -. "error rate, latency" .-> CORE

    classDef svc   fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef obs   fill:#ffedd5,stroke:#ea580c,stroke-width:1.5px,color:#7c2d12;
    classDef ui    fill:#ede9fe,stroke:#7c3aed,stroke-width:1.5px,color:#4c1d95;
```

</details>

1. **Logs:** every service writes structured logs. Fluent Bit ships them to OpenSearch `logs-*`.
2. **Traces:** only inference-service creates spans. They go to Kafka, then Fluent Bit, then
   OpenSearch `traces-*`. platform-core-service searches them through `/telemetry/traces/search`.
3. **Metrics:** only inference-service exposes a Prometheus endpoint (`/enterprise/metrics`).
   Prometheus feeds Grafana and Alertmanager, and platform-core-service reads it to raise error
   rate and latency alerts.
4. **Correlation ID:** each request carries an `X-Correlation-ID`, which appears in the logs, the
   spans and the usage row, so one request can be followed across services.

## Dependency license audit

| Dependency | Package or image | License |
|---|---|---|
| **Triton Inference Server client** | `tritonclient[http]` | BSD-3-Clause |
| **PostgreSQL** | `postgres:18.6-alpine`, `asyncpg`, `psycopg2-binary` | PostgreSQL License; Apache 2.0 (`asyncpg`); LGPL (`psycopg2`) |
| **Redis** | `redis:8.10.3`, `redis` client | RSALv2, SSPLv1 or AGPLv3 (server); MIT (client) |
| **Kafka** | `apache/kafka:4.3.1`, `kafka-python`, `aiokafka` | Apache 2.0 |
| **OpenSearch** | `opensearchproject/opensearch:2.11.0`, `opensearch-py` | Apache 2.0 |
| **OpenTelemetry** | `opentelemetry-*` packages | Apache 2.0 |
| **FastAPI, Uvicorn** | `fastapi`, `uvicorn[standard]` | MIT; BSD-3-Clause |
| **Prometheus, Alertmanager, exporters** | `quay.io/prometheus/prometheus`, `quay.io/prometheus/alertmanager`, `prom/node-exporter`, `danielqsj/kafka-exporter` | Apache 2.0 |
| **Grafana** | `grafana/grafana` | AGPLv3 |
| **Fluent Bit** | `fluent/fluent-bit` | Apache 2.0 |

The full list of packages is in [Third-party licenses](../THIRD_PARTY_LICENSES.md).

## Regulatory Compliance & Privacy

This is a **self-hosted, open-source** platform. The organisation that deploys it is the data
controller and is responsible for meeting the regulations that apply to it. The platform provides
these controls:

| Control | How it works |
|---------|--------------|
| Password security | Argon2id hashing with a salt per user (`services/auth-service/app/core/security.py`) |
| Token signing | RS256 tokens, with a pool of at least 10 keys |
| Contact details | Emails and phone numbers of users and institutions are encrypted in the database |
| Model access tokens | Encrypted in the database |
| Data isolation | Institutions share tables. Rows carry the institution ID, and access is limited by role and institution |
| PII handling | PII policies detect and mask personal data in chat requests and replies |
| Secrets | Passed in as environment variables, never kept in source |
| Transport security | TLS ends at the gateway; the services sit on a private network |
| Audit trail | Structured logs, trace spans, an audit log for institution status changes, and an audit row for each PII check |

### Applicable regulations

Operators deploying this platform in India should assess compliance with:

1. **Digital Personal Data Protection Act, 2023 (DPDPA):** data minimisation, purpose limitation
   and grievance redressal. PII masking and institution isolation support these duties. A Data
   Protection Impact Assessment remains the operator's responsibility.
2. **IT Act, 2000 and SPDI Rules, 2011:** requirements for sensitive personal data such as
   passwords. Argon2id hashing, encrypted contact details and TLS address storage and
   transmission.
3. **GDPR**, if EU data subjects are involved: the operator must provide erasure and portability.

See also the [privacy policy](../legal/privacy-policy.md), the
[PII data inventory](../compliance/PII_DATA_INVENTORY.md), and
[auth-service: Data Privacy & Security](./01-auth-service.md#data-privacy--security).
