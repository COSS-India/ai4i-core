# auth-service

**Port:** `8081` · **Stack:** FastAPI, Python 3.11, SQLAlchemy (async) · **Database:** PostgreSQL
`ai4iplatform_auth` · **Cache:** Redis

auth-service decides who may use the platform. It signs users in, issues tokens and API keys,
manages institutions and their Applications, and answers the gateway's question on every request:
may this caller proceed?

## Capabilities

1. **Registration and sign-in.** Email and password with email verification, Google sign-in
   (optional), and a shared guest account for trials.
2. **Tokens.** RS256 access tokens (60 minutes) and refresh tokens (7 days). Signing out makes the
   access token unusable at once.
3. **Password lifecycle.** Set, change, forgot and reset. Reset links work once, for 30 minutes,
   and are limited to 3 requests per hour for each email.
4. **Users and roles.** Six roles: `ADMIN`, `MODERATOR`, `TENANT ADMIN`, `USER`, `USAGE VIEWER` and
   `GUEST`. See [Roles and permissions](./04-roles-and-permissions.md).
5. **Institutions.** Create, update, change status, assign a tier and a budget, and manage users.
   An institution is called a `tenant` in the code and the API.
6. **Applications.** Each institution has one or more Applications. An Application holds a share of
   the budget, its PII policies and its fallback services.
7. **API keys.** A key belongs to an Application. Keys can be limited to certain tasks, given a
   budget share and an expiry date, rotated with a grace period, and revoked.
8. **Request validation.** `/auth/validate` checks the caller, the permission, and for API keys the
   tier, budget and quota. See [access checks](./05-application-workflows.md#access-checks).
9. **Audit log.** Records institution status changes: who made the change, when, the reason, and the old
   and new status.

### Institution status

| From | Allowed next status |
|------|---------------------|
| `PENDING` | `ACTIVE` (when the contact admin sets a password), `DEACTIVATED` |
| `ACTIVE` | `SUSPENDED`, `DEACTIVATED` |
| `SUSPENDED` | `ACTIVE`, `DEACTIVATED` |
| `DEACTIVATED` | `ACTIVE` |

## Component layout

```mermaid
%%{init: {'theme':'base','themeVariables':{'fontFamily':'Inter, Segoe UI, Helvetica, Arial, sans-serif','fontSize':'15px','lineColor':'#94a3b8','clusterBkg':'#f8fafc','clusterBorder':'#e2e8f0','edgeLabelBackground':'#ffffff'}}}%%
flowchart LR
    R["routes<br/>API endpoints"] -- "calls" --> D["dependencies<br/>caller, role and<br/>institution checks"]
    R -- "calls" --> S["services<br/>business rules"]
    S -- "uses" --> C["core<br/>keys, hashing, config"]
    S -- "reads, writes" --> P["repositories<br/>data access"]
    P -- "SQL" --> PG[("🗄️ PostgreSQL")]
    S -- "keys, flags, cache" --> RD[("⚡ Redis")]
    S -- "events" --> K("📨 Kafka")
    S -- "account emails" --> M(["📧 SMTP mail server"])

    classDef svc     fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#075985;
    classDef store   fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#14532d;
    classDef backend fill:#f1f5f9,stroke:#475569,stroke-width:1.5px,color:#1e293b;
    classDef obs     fill:#ffedd5,stroke:#ea580c,stroke-width:1.5px,color:#7c2d12;
    class R,D,S,C,P svc
    class PG,RD store
    class K obs
    class M backend
```

| Layer | Modules |
|-------|---------|
| Routes | auth, oauth, user, role, permission, tenants, application, api_key, allocations, audit_logs, validation, internal, health |
| Services | auth, oauth, token, user, role, tenant, tenant_lifecycle, application, api_key, allocation, authorization, budget_usage, notification_events, and small caches for roles, tiers and names |
| Repositories | user, credentials, role, tenant, application, api_key, refresh_token, verification |

## API endpoints

All paths start with `/api/v1`. Source: `services/auth-service/app/routes/`.

### Registration, sign-in and passwords

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/auth/check-email` | Check whether an email is already registered |
| POST | `/auth/register` | Register and send a verification email |
| POST | `/auth/verify-email` | Confirm the email address |
| POST | `/auth/resend-verification` | Send the verification link again |
| POST | `/auth/login` | Email and password, returns the token pair |
| POST | `/auth/guest/login` | Sign in with the guest account |
| POST | `/auth/refresh` | New access token from a refresh token |
| POST | `/auth/logout` | Sign out |
| POST | `/auth/forgot-password` | Ask for a reset link |
| POST | `/auth/reset-password` | Set a new password with the reset link |
| POST | `/auth/change-password` | Change the password while signed in |
| GET | `/auth/set-password/status` | Check whether a setup link is still valid |
| POST | `/auth/set-password` | Set the first password from a setup link |
| POST | `/auth/resend-setup-link` | Ask for a new setup link |

### Google sign-in

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/auth/oauth2/providers` | List the configured providers |
| GET | `/auth/oauth2/{provider}/authorize` | Redirect to the provider |
| GET | `/auth/oauth2/{provider}/callback` | Return from the provider |
| POST | `/auth/oauth2/exchange` | Swap the one-time code for the token pair |

### Users, roles and permissions

| Method | Path | Purpose |
|--------|------|---------|
| GET, PUT | `/auth/me` | Read or update own profile |
| GET | `/auth/users` | List users |
| GET | `/auth/users/{user_id}` | User details |
| GET | `/auth/roles/list` | List roles |
| POST | `/auth/roles/assign` | Assign a role |
| POST | `/auth/roles/remove` | Remove a role |
| GET | `/auth/roles/user/{user_id}` | Roles of one user |
| POST | `/auth/roles/assign/guest/services` | Set the tasks the guest account may use |
| GET | `/auth/roles/list/guest/services` | List the tasks the guest account may use |
| GET | `/auth/permissions/` | List permissions |
| GET | `/auth/inference/permissions` | List the inference permissions |

### Institutions

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST | `/auth/tenants` | List or create institutions |
| GET | `/auth/tenants/tier/list` | List institutions by tier |
| GET, PATCH | `/auth/tenants/{tenant_id}` | Read or update an institution |
| PATCH | `/auth/tenants/{tenant_id}/status` | Change the status |
| PATCH, DELETE | `/auth/tenants/{tenant_id}/tier` | Assign or remove the tier |
| PATCH | `/auth/tenants/{tenant_id}/budget` | Set the budget and its dates |
| GET | `/auth/tenants/{tenant_id}/plan` | Plan details |
| GET, POST | `/auth/tenants/{tenant_id}/users` | List or add users |
| PATCH, DELETE | `/auth/tenants/{tenant_id}/users/{user_id}` | Update or delete a user |
| PATCH | `/auth/tenants/{tenant_id}/users/{user_id}/status` | Suspend or activate a user |
| POST | `/auth/tenants/{tenant_id}/users/{user_id}/resend-setup-link` | Send the setup link again |

### Applications, API keys and budget split

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST | `/auth/tenants/{tenant_id}/applications` | List or create Applications |
| GET, PATCH | `/auth/tenants/{tenant_id}/applications/{application_id}` | Read or update an Application |
| GET, POST | `/auth/api-keys` | List or create API keys |
| GET | `/auth/api-keys/all` | List API keys of all institutions |
| PATCH, DELETE | `/auth/api-keys/{key_id}` | Update or revoke a key |
| POST | `/auth/api-keys/{key_id}/rotate` | Issue a new value. The old one keeps working for the grace period |
| PATCH, DELETE | `/auth/api-keys/{key_id}/rotated-key` | Extend or end the grace period of the old value |
| PUT | `/auth/tenants/{tenant_id}/budget-allocation` | Split the institution's budget across Applications |
| PUT | `/auth/applications/{application_id}/budget-allocation` | Split an Application's budget across keys |
| PUT | `/auth/api-keys/{key_id}/budget-allocation` | Set the budget share of one key |

### Validation, audit and health

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/auth/validate` | Called by the gateway on every request |
| GET | `/audit-logs` | Read the audit log |
| GET | `/auth/health`, `/auth/ready` | Health and readiness |

### Internal endpoints

Called by other services on the private network. These paths have no `/api/v1` prefix, and the gateway
must not route them.

| Method | Path | Caller and purpose |
|--------|------|--------------------|
| GET | `/internal/tenant-plan/tenant-id/{tenant_id}` | Plan lookup |
| POST | `/internal/ppu/api-key/{api_key_id}/budget-exhausted` | payperuse consumer: a key has used its budget |
| POST | `/internal/ppu/tenant/{tenant_id}/budget-exhausted` | An institution has used its budget |
| POST | `/internal/ppu/tenant/{tenant_id}/quota-exhausted` | payperuse consumer: a monthly quota is used up |
| POST | `/internal/ppu/quota-reset` | Monthly rollover: clear the quota flags |
| POST | `/internal/ppu/tenant/{tenant_id}/quota-reset` | Clear the quota flags of one institution |
| POST | `/internal/ppu/tier/reactivated` | platform-core-service: a tier is active again |

## Data model

The 12 tables, their columns and links are in
[Database schema: ai4iplatform_auth](../database-schema/README.md#ai4iplatform_auth).

## Integration

1. **APISIX gateway** calls `/auth/validate` on every request. See the
   [request path](./00-overview.md#request-path-sequence).
2. **Core database.** auth-service reads tiers, policies and services from it, and writes budgets,
   audit log rows and notification records.
3. **payperuse consumer** and **platform-core-service** call the internal endpoints when a limit is
   reached, reset or restored.
4. **Kafka.** Tier, budget and key rotation changes are published to `notification.events`.
5. **Email.** Account emails (verification, setup, reset) are sent directly over SMTP.

## Key environment variables

| Group | Variables |
|-------|-----------|
| Auth database | `DATABASE_URL`, or `AUTH_DB_USER`, `AUTH_DB_PASSWORD`, `AUTH_DB_HOST`, `AUTH_DB_PORT` and `AUTH_SERVICE_DB_NAME`; `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` |
| Core database | `PLATFORM_CORE_DB_NAME`, `PLATFORM_CORE_DB_USER`, `PLATFORM_CORE_DB_PASSWORD`, `PLATFORM_CORE_DB_HOST`, `PLATFORM_CORE_DB_PORT` |
| Redis | `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_DB`, `REDIS_TIMEOUT` |
| Kafka | `KAFKA_ENABLED`, `KAFKA_SERVER`, `TOPIC_NOTIFICATION`, `NOTIFICATION_TIMEZONE` |
| Signing keys | `RS256_KEY_DIRECTORY`, `RS256_MIN_KEY_COUNT`, `RS256_ACTIVE_KEY_INDEX`, `JWT_ISSUER`, `JWT_AUDIENCE` |
| Expiry times | `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS`, `API_KEY_EXPIRE_DAYS`, `SETUP_TOKEN_EXPIRE_HOURS`, `RESET_TOKEN_EXPIRE_MINUTES`, `RESET_REQUEST_LIMIT_PER_HOUR` |
| Encryption and hashing | `PII_ENCRYPTION_KEY`, `ARGON2_TIME_COST`, `ARGON2_MEMORY_COST`, `ARGON2_PARALLELISM`, `PASSWORD_HASH_MAX_WORKERS` |
| Google sign-in | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OAUTH_REDIRECT_BASE_URL`, `OAUTH_ALLOWED_REDIRECT_URIS`, `OAUTH_STATE_TTL_SECONDS`, `OAUTH_EXCHANGE_CODE_TTL_SECONDS` |
| Email | `EMAIL_PROVIDER`, `EMAIL_FROM`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SETUP_LINK_BASE_URL`, `VERIFY_LINK_BASE_URL`, `RESET_LINK_BASE_URL` |
| Other | `GUEST_EMAIL`, `GUEST_PASSWORD`, `PLATFORM_CORE_URL`, `PLATFORM_NAME` |

`PII_ENCRYPTION_KEY` must be the same in every service that sends email. If it differs, stored
addresses cannot be decrypted and the emails are not sent.

> All settings: `services/auth-service/app/core/config.py`.

## Data Privacy & Security

### Password security

Passwords are hashed with **Argon2id** and a salt per user (`app/core/security.py`). The defaults are
time cost 3, memory 64 MB and parallelism 4, and all three can be changed by environment variable.
Plain passwords are never stored.

### Tokens and key management

Access tokens are signed with **RS256**. The service holds a pool of at least 10 key pairs, and
`RS256_ACTIVE_KEY_INDEX` picks the one used for signing. Older keys stay valid for checking, so a key
change does not sign users out. In production the key directory must be filled before start-up.

### API keys

A key is 32 random hexadecimal characters. The full value is shown when the key is created or
rotated, and lists show it masked. Revoking a key stops it at once. By default a key lasts 365 days.

### Personal data at rest

Emails and phone numbers in `users` and `tenants` are encrypted with AES-SIV. The key comes from
`PII_ENCRYPTION_KEY`. Views meant for platform-wide roles mask institution contact details.

### Institution isolation

Institutions share the same tables, and each row carries the institution ID. An Institution Admin
only reaches data of their own institution. A request for another institution's data is refused.

### Self-registered users

A user who registers by email or with Google can only hold the `USER` role.

### Secrets handling

Database passwords, SMTP details, OAuth client secrets, encryption keys and the signing key path are
passed in as environment variables and are not kept in source.

### Transport security

TLS ends at the APISIX gateway. Traffic between services, databases and Redis stays on the private
network.
