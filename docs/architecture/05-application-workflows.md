# Application Workflows

The main flows of AI Switch, from sign-in to billing. The components are described in the
[overview](./00-overview.md), and who may do what is in
[Roles and permissions](./04-roles-and-permissions.md).

## Setting up an institution

![Setup flow: the Adopter Admin sets up models, services, tiers and the institution, the Institution Admin sets up users, Applications and API keys, and the client application calls the APIs](../images/workflow-admin-setup.svg)

1. The Adopter Admin registers a model, then creates a service that runs it. The endpoint is tested
   before the service is saved. Publishing the service makes it available.
2. The Adopter Admin creates a tier with a monthly quota for each inference type and a rate limit.
3. The Adopter Admin creates the institution and gives it a tier and a budget. The contact person gets
   a setup link by email, valid for 48 hours.
4. The contact person sets a password. The institution becomes `ACTIVE`, and they become its
   Institution Admin.
5. The Institution Admin adds users, creates an Application, picks its PII policies and fallback
   services, and creates an API key with a share of the budget.
6. The client application calls the inference APIs with the key.

## Signing in to the portal

![Sequence of a portal sign-in, and of the check made on every request after it](../images/workflow-sign-in.svg)

Other ways to get an account or a session:

| Way | How it works |
|-----|--------------|
| Self-registration | Register with an email, then confirm it with a link valid for 48 hours. The account gets the `USER` role |
| Added by an administrator | The user gets a setup link by email, valid for 48 hours, and sets a password |
| Guest | One shared account with a short list of tasks |
| Forgotten password | A reset link by email, valid for 30 minutes and for one use |

When the access token expires, the portal uses the refresh token to get a new one. Signing out stops
both.

## Access checks

The gateway calls `/auth/validate` before it forwards a request. The checks run in this order, and
the first one that fails decides the answer.

| Order | Check | Applies to | If it fails |
|-------|-------|------------|-------------|
| 1 | The token or API key is valid and not revoked | Everyone | 401 |
| 2 | The role or the key holds the permission for this endpoint | Everyone | 403 `INSUFFICIENT_PERMISSIONS` |
| 3 | The institution has a tier | API keys | 403 `NO_ACTIVE_TIER` |
| 4 | The tier is active | API keys | 403 `TIER_DEACTIVATED` |
| 5 | The budget period has not ended | API keys | 403 `BUDGET_EXPIRED` |
| 6 | The budget is not used up | API keys | 429 `BUDGET_EXHAUSTED` |
| 7 | The monthly quota for this inference type is not used up | API keys | 429 `QUOTA_EXCEEDED` |
| 8 | The rate limit is not reached (checked by the gateway) | Signed-in users and API keys, on inference requests | 429 |
| 9 | The service is published, and the tier may use it (checked by inference-service) | Inference requests | 403 or 404 |

Checks 3 to 7 apply only to API keys, and so does the tier part of check 9. A service with no tier set
is open to every tier.

When the checks pass, auth-service returns identity headers. They carry the user or API key, the
Application, the institution, the tier and the rate limit. The target service reads who the caller is
from these headers.

### Where each limit is set

| Limit | Set on | Resets |
|-------|--------|--------|
| Permissions | Role, or the API key | No |
| Allowed services | Tier | No |
| Budget (INR) | Institution, split across Applications, then across keys | No. It ends on its end date, or when it is raised |
| Monthly quota | Tier, for each inference type | On the 1st of each month |
| Rate limit | Tier, requests per minute. The gateway default applies when there is no tier limit. One count covers all inference requests of the same caller | Every minute |

Portal users are checked by role and by the gateway's default rate limit. Their playground requests are
not billed.

## An inference request

![Sequence of one inference request from the client, through the gateway and the services, to the model server and back](../images/workflow-api-request.svg)

1. The gateway checks the API key and the limits, then forwards the request with identity headers.
2. inference-service finds the service named in the request. The record comes from its memory, or from
   platform-core-service if it is older than 5 minutes.
3. It checks that the service is published and that the tier may use it.
4. For chat, if the Application or the platform has a PII policy, personal data in the prompt is found
   and masked. If the check cannot run, the request is refused with a 503.
5. The model server runs the request. On a timeout, a failed connection or a server error, the next
   fallback service of the Application is tried. If all of them fail, the caller gets a 503.
6. For chat with a PII policy, the reply is restored or masked as the policy says.
7. The caller gets the reply. The usage and trace spans are sent to Kafka after that, so billing adds
   no waiting time.

## Billing and limits

![Sequence of billing: a usage span becomes a charge, a limit flag when a budget or quota is used up, and an email when an alert level is crossed](../images/workflow-billing.svg)

1. The payperuse consumer reads the span and prices the units with the price of the service that
   answered.
2. It adds the cost to the budget of the key, the units to the monthly quota, and one usage row.
   If a service has no price, or the cost is zero, budget and quota do not change. The request is still
   recorded with zero units and zero cost.
3. When a budget or quota is used up, auth-service sets a flag on the affected keys. The next request
   is refused with a 429.
4. When usage crosses an alert level, an email goes to the recipients the institution chose.

Charging runs after the reply, so a few requests already in progress can pass a limit before the flag
is set.

## Notifications

All emails below go through the `notification.events` topic and the notifications consumer. Each one
is sent once for each crossing.

| Raised by | Notifications |
|-----------|---------------|
| auth-service | Tier assigned, tier changed, budget assigned, budget updated, API key rotated |
| platform-core-service | Quota limit updated, 4xx error rate, 5xx error rate, latency P50, latency P95, latency P99 |
| payperuse consumer | Budget level reached, budget used up, quota level reached, quota used up |
| Scheduled jobs | API key about to expire, grace period of a rotated key about to end |

## Scheduled jobs

| Job | When | What it does |
|-----|------|--------------|
| Daily usage roll-up | Every night | Adds the day's usage rows into daily totals, removes old usage rows, and sends key expiry reminders |
| Partition rollover | 1st of each month | Creates the next monthly partitions of the daily totals table |
| Quota rollover | 1st of each month | Starts a new quota month and clears the quota flags |
| Usage report | Once for each report period | Emails the usage report to every Usage Viewer |
