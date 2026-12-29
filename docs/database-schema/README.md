# Database Schema

The PostgreSQL schema behind the AI Switch services: 38 tables in two databases.

| Service | Database | Tables | Access |
|---------|----------|--------|--------|
| auth-service | `ai4iplatform_auth` | 12 | Owner |
| platform-core-service | `ai4iplatform_core` | 26 | Owner |
| inference-service | none | 0 | Uses Redis and the platform-core-service API |

The background workers use the same two databases. The full read and write map is in the
[overview](../architecture/00-overview.md#who-reads-and-writes-what).

The diagrams show the main columns of each table. Audit columns such as `created_at`, `created_by`,
`updated_at` and `updated_by` are left out. `PK` is a primary key, `FK` a foreign key and `UK` a unique
key.

## How the two databases fit together

![The two databases, their table groups, and the IDs that link them](../images/schema-overview.png)

<details>
<summary>Mermaid source (schema-overview.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
flowchart LR
    subgraph AUTHDB["ai4iplatform_auth: 12 tables, owned by auth-service"]
        direction TB
        A1["Users and roles<br/>users, user_credentials, roles,<br/>permissions, user_role, role_permission"]:::svc
        A2["Sessions<br/>refresh, token_verification"]:::svc
        A3["Institutions and keys<br/>tenants, tenant_plans,<br/>applications, api_key"]:::svc
    end
    subgraph COREDB["ai4iplatform_core: 26 tables, owned by platform-core-service"]
        direction TB
        C6["Platform<br/>configs, audit_logs"]:::store
        C1["Catalogue<br/>mm_models, mm_services"]:::store
        C2["Tiers and usage<br/>inference_types, tiers, tier_quotas,<br/>quota_usage, budget_usage,<br/>usage_events, daily_usage"]:::store
        C3["PII policies<br/>category, sub_category, policy,<br/>policy_type, audit_log"]:::store
        C4["Notifications<br/>configs_notification_alert,<br/>notification_alert_threshold,<br/>tenant_notification_subscription,<br/>ledger_notification_alert,<br/>notification_alert_failure_log"]:::store
        C5["Alert rules<br/>alert_definitions, alert_annotations,<br/>alert_history, notification_receivers,<br/>routing_rules"]:::store
    end
    A1 -. "performed_by" .- C6
    A3 -. "service_fallbacks" .- C1
    A3 -. "tier_id, tenant_id,<br/>application_id, api_key_id" .- C2
    A3 -. "policy_id" .- C3
    A3 -. "tenant_id" .- C4

    classDef svc   fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
```

</details>

A solid line inside the diagrams below is a real foreign key. PostgreSQL cannot enforce a foreign key
between two databases, so the links between them are IDs that the services check in code.

| Column | Points to |
|--------|-----------|
| `tenants.tier_id` (auth) | `tiers.id` (core) |
| `applications.policy_id` (auth, a list) | `policy.id` (core) |
| `applications.service_fallbacks` (auth, JSON) | `mm_services` (core) |
| `budget_usage.api_key_id` (core) | `api_key.id` (auth) |
| `quota_usage.tenant_id` (core) | `tenants.id` (auth) |
| `usage_events` and `daily_usage`: `tenant_id`, `application_id`, `api_key_id` (core) | `tenants.id`, `applications.id`, `api_key.id` (auth) |
| `tenant_notification_subscription`, `ledger_notification_alert` and `notification_alert_failure_log`: `tenant_id` (core) | `tenants.id` (auth) |
| `tenant_notification_subscription.recipients` (core, a list) | `users.id` (auth) |
| `audit_logs.performed_by` (core) | `users.id` (auth) |

Some links inside the core database are lists of IDs, which also cannot be foreign keys:
`mm_services.tier_ids`, `policy.policy_type_id` and `audit_log.policy_id`. The diagrams show them as
dotted lines or as a note on the column.

## ai4iplatform_auth

Users, roles, institutions, Applications and API keys. Owned by auth-service. An institution is called
a `tenant` in the schema.

![Entity diagram of the 12 tables in ai4iplatform_auth](../images/schema-auth.png)

<details>
<summary>Mermaid source (schema-auth.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
erDiagram
    tenants ||--o{ tenant_plans : "has"
    tenants ||--o{ applications : "owns"
    applications ||--o{ api_key : "issues"
    tenants ||--o{ users : "has"
    users ||--o| user_credentials : "signs in with"
    users ||--o| refresh : "holds"
    users ||--o{ user_role : "is given"
    roles ||--o{ user_role : "given to"
    roles ||--o{ role_permission : "grants"
    permissions ||--o{ role_permission : "granted by"

    tenants {
        int id PK
        varchar name
        varchar organisation
        text email "encrypted"
        text phone_number "encrypted"
        enum status
        uuid tier_id "core: tiers.id"
        numeric allocated_budget
        timestamptz budget_effective_from
        timestamptz budget_effective_to
    }
    tenant_plans {
        uuid id PK
        int tenant_id FK
        uuid plan_id
        varchar plan_name
        jsonb quota_config
        jsonb rate_limit_config
        jsonb allowed_services
    }
    applications {
        int id PK
        int tenant_id FK
        varchar name
        varchar domain
        enum status
        numeric allocated_percentage
        numeric allocated_budget
        int_array policy_id "core: policy.id"
        jsonb service_fallbacks "core: mm_services"
    }
    api_key {
        int id PK
        int application_id FK
        varchar key_name
        varchar api_key
        json permissions
        bool is_active
        timestamptz expires_at
        numeric allocated_budget
        varchar rotated_key
        timestamptz rotated_key_expires_at
    }
    users {
        uuid id PK
        int tenant_id FK
        text email "encrypted"
        varchar username
        varchar full_name
        text phone_number "encrypted"
        bool is_active
        bool is_delete
        enum creation_type
        timestamptz last_login
    }
    user_credentials {
        int id PK
        uuid user_id FK
        varchar password_hash
        varchar password_salt
    }
    refresh {
        int id PK
        uuid user_id FK
        varchar refresh_token
    }
    user_role {
        int id PK
        uuid user_id FK
        int role_id FK
    }
    roles {
        int id PK
        varchar name
        text description
    }
    role_permission {
        int id PK
        int role_id FK
        int permission_id FK
    }
    permissions {
        int id PK
        varchar name
        varchar resource
        varchar action
    }
    token_verification {
        int id PK
        text token
        bool is_active
        timestamptz expires_at
    }
```

</details>

| Table | What it holds |
|-------|---------------|
| `users` | User accounts. Email and phone number are encrypted |
| `user_credentials` | Password hash and salt, one row per user |
| `refresh` | The current refresh token of a user |
| `token_verification` | Email verification, setup and reset tokens |
| `roles` | The six roles |
| `permissions` | What can be allowed, as a resource and an action |
| `user_role` | Which roles a user has |
| `role_permission` | Which permissions a role has |
| `tenants` | Institutions: contact, status, tier, budget and its dates. Email and phone number are encrypted |
| `tenant_plans` | Plan details of an institution. Limits come from its tier in the core database |
| `applications` | Applications of an institution: budget share, PII policies and fallback services |
| `api_key` | API keys of an Application: permissions, expiry, budget share, and the old value during a rotation |

## ai4iplatform_core

Models, services, tiers, usage, policies, notifications and alerts. Owned by platform-core-service.

### Catalogue, tiers and usage

![Entity diagram of the model, service, tier, quota, budget and usage tables](../images/schema-core-catalogue-usage.png)

<details>
<summary>Mermaid source (schema-core-catalogue-usage.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
erDiagram
    mm_models ||--o{ mm_services : "is served by"
    mm_services ||--o{ usage_events : "used in"
    mm_services ||--o{ daily_usage : "used in"
    inference_types ||--o{ usage_events : "classifies"
    inference_types ||--o{ daily_usage : "classifies"
    tiers ||--o{ usage_events : "charged under"
    tiers ||--o{ daily_usage : "charged under"
    inference_types ||--o{ quota_usage : "counted for"
    tiers ||--o{ quota_usage : "counted under"
    inference_types ||--o{ tier_quotas : "limited by"
    tiers ||--o{ tier_quotas : "sets"

    mm_models {
        uuid id PK
        varchar model_id UK
        varchar version
        enum version_status
        varchar name
        jsonb task
        jsonb languages
        jsonb inference_endpoint
        jsonb submitter
    }
    mm_services {
        uuid id PK
        varchar service_id UK
        varchar name
        varchar model_id FK
        varchar model_version
        varchar endpoint
        varchar inference_server_type
        text llm_auth_token "encrypted"
        bool is_published
        varchar_array tier_ids "tiers.id"
        numeric cost_per_unit
    }
    inference_types {
        int id PK
        varchar name
        text_array endpoint_patterns
        varchar unit
        varchar pricing
    }
    tiers {
        uuid id PK
        varchar name
        enum status
        int rate_limit
        bool is_active
    }
    usage_events {
        varchar correlation_id PK
        timestamptz occurred_at PK
        int tenant_id "auth: tenants.id"
        int application_id "auth: applications.id"
        int api_key_id "auth: api_key.id"
        uuid tier_id FK
        varchar service_id FK
        int inference_type_id FK
        smallint status_code
        numeric total_units
        numeric total_cost
        int response_time_ms
    }
    daily_usage {
        bigint id PK
        date usage_date PK
        int tenant_id "auth: tenants.id"
        int application_id "auth: applications.id"
        int api_key_id "auth: api_key.id"
        uuid tier_id FK
        varchar service_id FK
        int inference_type_id FK
        bigint request_count
        numeric total_units
        numeric cost
    }
    quota_usage {
        uuid id PK
        varchar tenant_id "auth: tenants.id"
        varchar billing_month
        uuid tier_id FK
        int inference_type_id FK
        numeric monthly_quota_snap
        numeric monthly_quota_used
    }
    tier_quotas {
        uuid id PK
        uuid tier_id FK
        int inference_type_id FK
        numeric monthly_quota
        numeric pending_monthly_quota
    }
    budget_usage {
        uuid id PK
        int api_key_id "auth: api_key.id"
        numeric api_key_budget_snap
        numeric api_key_budget_used
    }
```

</details>

| Table | What it holds |
|-------|---------------|
| `mm_models` | Registered models and their versions |
| `mm_services` | Services that run a model version: endpoint, price, allowed tiers. The model server token is encrypted |
| `inference_types` | The kinds of inference, their endpoints and billing unit |
| `tiers` | Tiers and their rate limit |
| `tier_quotas` | Monthly quota of a tier for each inference type |
| `quota_usage` | Units an institution has used in a month, for each inference type |
| `budget_usage` | Money an API key has used of its budget |
| `usage_events` | One row per billed request. Partitioned by date and kept for a short time |
| `daily_usage` | Daily totals built from `usage_events`. Partitioned by date |

### PII policies and platform settings

![Entity diagram of the PII policy tables, the configuration table and the audit log](../images/schema-core-policies-platform.png)

<details>
<summary>Mermaid source (schema-core-policies-platform.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
erDiagram
    category ||--o{ sub_category : "contains"
    sub_category ||--o{ policy : "contains"
    policy_type }o..o{ policy : "defines the fields of"
    policy }o..o{ audit_log : "applied in"

    category {
        int id PK
        varchar name
        bool is_active
    }
    sub_category {
        int id PK
        int category_id FK
        varchar name
        bool is_active
    }
    policy {
        int id PK
        varchar policy_id UK
        varchar name
        int sub_category_id FK
        int_array policy_type_id "policy_type.id"
        enum guardrail_scope
        bool is_global
        bool is_active
    }
    policy_type {
        int id PK
        varchar policy_type
        jsonb policy_fields
    }
    audit_log {
        int id PK
        int_array policy_id "policy.id"
        varchar trace_id
        jsonb model_request
        jsonb response
        jsonb guardrail_info
        timestamptz created_at
    }
    configs {
        int id PK
        varchar type
        jsonb data
        bool is_default
    }
    audit_logs {
        bigint id PK
        varchar entity_name
        varchar entity_id
        varchar action
        jsonb previous_state
        jsonb new_state
        uuid performed_by "auth: users.id"
        timestamptz created_at
    }
```

</details>

| Table | What it holds |
|-------|---------------|
| `category` | Policy categories |
| `sub_category` | Policy sub-categories |
| `policy_type` | What to detect and how to treat it |
| `policy` | A policy: its types, its scope (prompt, reply or both), and whether it is global |
| `audit_log` | One row per PII check on a chat request |
| `configs` | Lists and settings used by the portal |
| `audit_logs` | Changes made by administrators, with the old and new values |

`audit_log` and `audit_logs` are two different tables: the first is about PII checks, the second about
administrator changes.

### Notifications

![Entity diagram of the notification tables](../images/schema-core-notifications.png)

<details>
<summary>Mermaid source (schema-core-notifications.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
erDiagram
    configs_notification_alert ||--o{ notification_alert_threshold : "has levels"
    configs_notification_alert ||--o{ tenant_notification_subscription : "subscribed through"
    configs_notification_alert ||--o{ ledger_notification_alert : "sent once through"
    configs_notification_alert ||--o{ notification_alert_failure_log : "failures of"

    configs_notification_alert {
        bigint id PK
        enum name
        enum type
        enum module
        enum_array channels
        enum scope
        jsonb recipient_roles
    }
    notification_alert_threshold {
        bigint id PK
        bigint notification_id FK
        numeric band_value
        enum unit
        enum severity
        bool active
    }
    tenant_notification_subscription {
        bigint id PK
        bigint notification_id FK
        varchar tenant_id "auth: tenants.id"
        bool subscribed
        varchar_array recipients "auth: users.id"
    }
    ledger_notification_alert {
        bigint id PK
        bigint notification_id FK
        varchar tenant_id "auth: tenants.id"
        jsonb subject
        numeric current_band
        bool triggered
        timestamptz triggered_at
    }
    notification_alert_failure_log {
        bigint id PK
        bigint notification_id FK
        varchar notification_name
        varchar tenant_id "auth: tenants.id"
        varchar producer
        enum stage
        varchar error_code
    }
```

</details>

| Table | What it holds |
|-------|---------------|
| `configs_notification_alert` | The notification catalogue |
| `notification_alert_threshold` | Levels at which a notification is sent, for example 80 percent of a budget |
| `tenant_notification_subscription` | What each institution receives, and who gets it |
| `ledger_notification_alert` | What has been sent, so an email goes out once for each crossing |
| `notification_alert_failure_log` | Notifications that could not be sent, and why |

### Alert rules

![Entity diagram of the alert rule tables](../images/schema-core-alerts.png)

<details>
<summary>Mermaid source (schema-core-alerts.mmd)</summary>

```mermaid
%%{init: {'theme':'base','fontFamily':'Arial, sans-serif','themeVariables':{'fontFamily':'Arial, sans-serif','fontSize':'14px','lineColor':'#64748b','primaryColor':'#e0f2fe','primaryBorderColor':'#0284c7','primaryTextColor':'#0f172a','clusterBkg':'#f8fafc','clusterBorder':'#cbd5e1','edgeLabelBackground':'#ffffff'}}}%%
erDiagram
    alert_definitions ||--o{ alert_annotations : "described by"
    notification_receivers ||--o{ routing_rules : "receives through"

    alert_definitions {
        int id PK
        varchar name
        text promql_expr
        varchar category
        varchar severity
        bool enabled
    }
    alert_annotations {
        int id PK
        int alert_definition_id FK
        varchar annotation_key
        text annotation_value
    }
    notification_receivers {
        int id PK
        varchar receiver_name
        varchar category
        varchar severity
        text_array email_to
        bool enabled
    }
    routing_rules {
        int id PK
        varchar rule_name
        int receiver_id FK
        varchar match_severity
        varchar match_category
        int priority
        bool enabled
    }
    alert_history {
        bigint id PK
        varchar alert_name
        varchar severity
        varchar status
        timestamptz triggered_at
        timestamptz resolved_at
        jsonb labels
    }
```

</details>

| Table | What it holds |
|-------|---------------|
| `alert_definitions` | Alert rules, written in PromQL |
| `alert_annotations` | Descriptions attached to a rule |
| `notification_receivers` | Who receives alerts |
| `routing_rules` | Which alerts go to which receiver |
| `alert_history` | Alerts that fired |

## Tables that are not in use

A database upgraded from an older version can also hold these. No service reads or writes them.

| Database | Tables |
|----------|--------|
| `ai4iplatform_auth` | `audit` |
| `ai4iplatform_core` | `quota_usage_premerge` |
| `ai4i_platform` | The whole database, from an earlier version of the policy feature |

Each database also has an `alembic_version` table, which records the last migration that ran.

## How the schema is managed

1. Each change is an Alembic migration in
   `infrastructure/databases/migrations/postgres/alembic/versions/`, with one folder per database.
2. `./scripts/migrate.sh` runs them. See [Migrations](../../infrastructure/databases/MIGRATIONS.md).
3. The models in the code are in `services/auth-service/app/models/` and
   `services/platform-core-service/app/models/`.
