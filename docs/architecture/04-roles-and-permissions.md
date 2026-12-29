# Roles and Permissions

This page lists the user roles in AI Switch and the access each role is intended to have.

## Roles

| Role | Name in the portal | Who it is for |
|------|--------------------|---------------|
| `ADMIN` | Adopter Admin | Runs the platform: models, services, tiers, policies and all institutions |
| `MODERATOR` | Moderator | Manages models and services, and watches traffic |
| `TENANT ADMIN` | Institution Admin | Runs one institution: its users, Applications, API keys and usage |
| `USER` | User | Tries the models in the playground |
| `USAGE VIEWER` | Usage Viewer | Reads the usage dashboard for all institutions |
| `GUEST` | Guest | One shared account for trials without registering |

Client applications have no role. They use an API key, which belongs to an Application of an
institution and can be limited to certain inference tasks.

## How access is decided

1. **Permission.** Most protected endpoints are listed with their permission in
   `services/auth-service/api_permissions.json`. Some need only a valid sign-in. The gateway
   asks auth-service, which checks that the caller's role or API key holds it. Sign-in, token refresh,
   Google sign-in, health and public trial endpoints need no permission.
2. **Institution.** A role that works inside one institution only reaches that institution's data.
   Services also check the institution inside the endpoints that return institution data.
3. **Limits.** API keys also need an active tier, budget and quota. See
   [access checks](./05-application-workflows.md#access-checks).

A user can hold more than one role, and the permissions add up.

## Access matrix

**All** means every institution. **Own** means the caller's own institution. **Self** means the
caller's own account. A dash means no access.

### Accounts, users and roles

| Action | ADMIN | MODERATOR | TENANT ADMIN | USER | USAGE VIEWER | GUEST |
|--------|-------|-----------|--------------|------|--------------|-------|
| View own profile | Self | Self | Self | Self | Self | Self |
| Edit own profile, change password | Self | Self | Self | Self | Self | - |
| Delete own account | Self | - | Self | Self | Self | - |
| View users | All | - | Own | - | - | - |
| Add, update, suspend or delete users | All | - | Own | - | - | - |
| Assign or remove roles | All | - | Own | - | - | - |

### Institutions, Applications and API keys

| Action | ADMIN | MODERATOR | TENANT ADMIN | USER | USAGE VIEWER | GUEST |
|--------|-------|-----------|--------------|------|--------------|-------|
| View institutions | All | All, contact details masked | Own | - | All, contact details masked | - |
| Create institutions | All | - | - | - | - | - |
| Edit institution details | All | - | Own | - | - | - |
| Change status, tier or budget | All | - | - | - | - | - |
| View Applications and API keys | All | - | Own | - | - | - |
| Create or update Applications | All | - | Own | - | - | - |
| Split the budget across Applications and keys | All | - | Own | - | - | - |
| Create, update, rotate or revoke API keys | All | - | Own | - | - | - |

### Models, services and tiers

| Action | ADMIN | MODERATOR | TENANT ADMIN | USER | USAGE VIEWER | GUEST |
|--------|-------|-----------|--------------|------|--------------|-------|
| View models | Yes | Yes | Yes | - | - | - |
| Create, update or delete models | Yes | Yes | - | - | - | - |
| View services | Yes | Yes | Limited fields | Limited fields | - | Limited fields |
| Create, publish, update or delete services | Yes | Yes | - | - | - | - |
| View tiers | Yes | - | Own tier | - | Yes | - |
| Create or update tiers, change their status | Yes | - | - | - | - | - |

The list of published chat models is public.

### Inference and PII policies

| Action | ADMIN | MODERATOR | TENANT ADMIN | USER | USAGE VIEWER | GUEST |
|--------|-------|-----------|--------------|------|--------------|-------|
| Translation, speech to text, text to speech, chat | Yes | Yes | Yes | Yes | - | Only the tasks set by ADMIN |
| All other inference tasks | Yes | Yes | Yes | Yes | - | Only the tasks set by ADMIN |
| List PII policies | Yes | - | Yes | - | - | - |
| Create, update, delete or simulate PII policies | Yes | - | - | - | - | - |
| Choose the PII policies of an Application | All | - | Own | - | - | - |

### Usage, logs and alerts

| Action | ADMIN | MODERATOR | TENANT ADMIN | USER | USAGE VIEWER | GUEST |
|--------|-------|-----------|--------------|------|--------------|-------|
| Usage dashboard (cost, budget, quota) | All | - | Own | - | All | - |
| Metering (requests, units, trends) | All | All | Own | - | All | - |
| Trace search | All | All | Own | - | - | - |
| Audit log | All | - | - | - | - | - |
| Notification catalogue and monitoring alert levels | Yes | - | - | - | - | - |
| Notification choices of an institution | All | - | Own | - | - | - |
| Create alert rules, receivers and routing | Yes | - | - | - | - | - |
| View, update or delete alert rules, receivers and routing | Yes | Yes | - | - | - | - |
| Change platform configuration | Yes | - | - | - | - | - |

## Portal menu by role

| Role | Pages shown |
|------|-------------|
| `ADMIN` | Usage, Logs, Policies, Alerts & Notifications, Models, Services, Tiers, Institutions, API Keys, Playground |
| `TENANT ADMIN` | Usage, Logs, Policies, Alerts & Notifications, Models, Institution, API Keys, Playground |
| `MODERATOR` | Logs, Models, Services, Playground |
| `USAGE VIEWER` | Usage |
| `USER`, `GUEST` | Playground |
| Not signed in | Playground |

## Safeguards

1. The last `ADMIN` of the platform's default organisation cannot be removed, suspended or deleted.
2. The last Institution Admin of an institution cannot be deleted or changed to the User role.
3. An Institution Admin cannot deactivate their own account.
4. Users who register themselves, by email or with Google, can only hold the `USER` role.
5. Users can be added only to an institution that is `ACTIVE`.
6. Suspending an institution blocks its users and pauses its API keys. The same keys work again when it
   is active again.
7. Deactivating an institution blocks its users and revokes its API keys for good. New keys are needed
   if it is activated later.
