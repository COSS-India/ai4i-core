# Database Schema

The PostgreSQL schema behind the AI Switch services: 38 tables in use, in two databases.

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

![The two databases, their table groups, and the IDs that link them](../images/schema-overview.svg)

In the table diagrams below, an arrow goes from a column to the table it points to. `n` means that many
rows can point to the same row, and `0..1` means at most one.

A solid arrow is a real foreign key. PostgreSQL cannot enforce a foreign key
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
dashed arrows or as a note on the column.

## ai4iplatform_auth

Users, roles, institutions, Applications and API keys. Owned by auth-service. An institution is called
a `tenant` in the schema.

![Entity diagram of the 12 tables in ai4iplatform_auth](../images/schema-auth.svg)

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
`audit_logs` is written and read by auth-service only.

### Catalogue, tiers and usage

![Entity diagram of the model, service, tier, quota, budget and usage tables](../images/schema-core-catalogue-usage.svg)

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

![Entity diagram of the PII policy tables, the configuration table and the audit log](../images/schema-core-policies-platform.svg)

| Table | What it holds |
|-------|---------------|
| `category` | Policy categories |
| `sub_category` | Policy sub-categories |
| `policy_type` | What to detect and how to treat it |
| `policy` | A policy: its types, its scope (prompt, reply or both), and whether it is global |
| `audit_log` | One row per PII check on a chat request |
| `configs` | Lists and settings used by the portal |
| `audit_logs` | Changes made by administrators, with the old and new values. Written and read by auth-service only |

`audit_log` and `audit_logs` are two different tables: the first is about PII checks, the second about
administrator changes.

### Notifications

![Entity diagram of the notification tables](../images/schema-core-notifications.svg)

| Table | What it holds |
|-------|---------------|
| `configs_notification_alert` | The notification catalogue |
| `notification_alert_threshold` | Levels at which a notification is sent, for example 80 percent of a budget |
| `tenant_notification_subscription` | What each institution receives, and who gets it |
| `ledger_notification_alert` | What has been sent, so an email goes out once for each crossing |
| `notification_alert_failure_log` | Notifications that could not be sent, and why |

### Alert rules

![Entity diagram of the alert rule tables](../images/schema-core-alerts.svg)

| Table | What it holds |
|-------|---------------|
| `alert_definitions` | Alert rules, written in PromQL |
| `alert_annotations` | Descriptions attached to a rule |
| `notification_receivers` | Who receives alerts |
| `routing_rules` | Which alerts go to which receiver |
| `alert_history` | Alerts that fired |

## Tables that are not in use

The migrations also create these. No service reads or writes them.

| Database | Tables |
|----------|--------|
| `ai4iplatform_auth` | `audit` |
| `ai4iplatform_core` | `quota_usage_premerge` |
| `ai4i_platform_db` | The whole database, from an earlier version of the policy feature |

Each database also has an `alembic_version` table, which records the last migration that ran.

## How the schema is managed

1. Each change is an Alembic migration in
   `infrastructure/databases/migrations/postgres/alembic/versions/`, with one folder per database.
2. `./scripts/migrate.sh` runs them. See [Migrations](../../infrastructure/databases/MIGRATIONS.md).
3. The models in the code are in `services/auth-service/app/models/` and
   `services/platform-core-service/app/models/`.
