# Implementation contract — agentic framework, Phase 1 E2E

The fixed interfaces between the four pieces. `design.md` is the behaviour spec. Where this file is more specific, this file wins.

## Ports and env

| Service | Port | Dir |
|---|---|---|
| auth-service | 8081 | `services/auth-service` |
| inference-service | 8090 | `services/inference-service` |
| platform-core-service | 8095 | `services/platform-core-service` |
| harness-service (new) | 8096 | `services/harness-service` |

Tool gateway (`/internal/v1/tool-calls`, and tool discovery) is not a separate service — it runs in-process inside harness-service (`services/harness-service/app/gateway/`), on the same port (8096). The agent registry runs in harness-service too (`services/harness-service/app/registry/`).

Shared secret for service-to-service internal calls: header `X-Internal-Service-Token`, compared with `secrets.compare_digest`. platform-core already reads it as `settings.internal_service_shared_secret`. New services read `INTERNAL_SERVICE_TOKEN`. auth-service adds the same setting (`INTERNAL_SERVICE_SHARED_SECRET`) for its new internal endpoints only.

## Identity headers (set by forward-auth from `/api/v1/auth/validate`)

`X-User-ID` (UUID), `X-Tenant-ID` / `X-Tenant-Id` (int), `X-Tenant-Name`, `X-Permission-IDS` (`[1,5]`), `X-Auth-Type` (`api_key`, `access`, … , `run`), `X-Application-ID` (int), `X-API-Key-ID` (int), `X-Tier-ID`. Run tokens add `X-Agent-ID`, `X-Agent-Name`, `X-Agent-Version-ID`, `X-Run-ID`.

Role checks parse `X-Permission-IDS`: the registry uses harness-service `app/core/identity.py` (`ROLE_ADMIN=1`, `ROLE_TENANT_ADMIN=5`); platform-core uses `app/core/permissions.py` (`ROLE_ADMIN=1`, `ROLE_MODERATOR=2`, `ROLE_TENANT_ADMIN=5`).

## 1. Agent registry (harness-service)

Public routes, under `/api/v1`:

| Method | Path | Who |
|---|---|---|
| POST/GET | `/tool-servers` | write: ADMIN or TENANT_ADMIN; read: any caller with `X-Tenant-ID` or ADMIN |
| GET/PATCH | `/tool-servers/{id}` | as above |
| POST | `/tool-servers/{id}/refresh` | write |
| GET | `/tools/{tool_id}/versions` | read |
| GET | `/tool-versions?status=` | read; own tenant + global versions with tool and server (binding picker) |
| POST | `/tools/{tool_id}/versions/{version}/publish` | write |
| POST | `/tools/{tool_id}/versions/{version}/deprecate`, `/retire` | write; `published→deprecated`, `deprecated→retired`, else 409 `INVALID_STATUS_TRANSITION` |
| POST | `/tool-credentials` | write |
| POST/GET | `/skills` | write / read |
| GET/PUT/DELETE | `/skills/{id}` | read / write / write. PUT adds a draft version; DELETE is a soft delete (`?force=true`, ADMIN only, overrides 409 `SKILL_IN_USE`) |
| POST | `/skills/{id}/versions/{version}/publish`, `/deprecate` | write; permission `tools.publish` |
| POST/GET | `/agents` | write / read |
| GET/PATCH | `/agents/{id}` | read / write (`status` only) |
| GET/PUT | `/agents/{id}/versions/{version}` | read / write (draft only) |
| POST | `/agents/{id}/versions` | write; body `{from_version}` → new draft copy |
| POST | `/agents/{id}/versions/{version}/publish` | write |
| POST | `/agents/{id}/versions/{version}/deprecate`, `/retire` | write; as for tool versions. A retired version can't be resolved for a run |
| PATCH | `/models/{model_id}/tool-capability` | platform-core (model management). ADMIN only; body `{supports_tools, supports_parallel_tool_calls, tool_call_parser}`; sets the one `mm_models` row of `model_id` (each model version has its own `model_id`) and drops its cached `GET /models` entries |

- `GET /tool-servers` items add `tool_count` and `blocked_count`. `GET /agents` items add `latest_published_version` (int|null; the version a run without `version` uses) and its `model_service_id`.
- `GET /models` and `GET /models/{model_id}` carry `supportsTools`, `supportsParallelToolCalls`, `toolCallParser`.
- A failed agent publish is 422 with `detail.code` = the first problem's code and `detail.details.errors` = `[{code, message, field?}]`, one per problem; `field` is `model_service_id`, `spec.<path>`, `bindings.<exposed_name>` or `bindings`.
- Tenant from `X-Tenant-ID`. Platform-global rows (`tenant_id NULL`) can be created only by ADMIN, by passing `"global": true`. Readers see their own tenant's rows plus global rows. A row from another tenant returns 404.
- Tool-server create and refresh run discovery through the in-process tool gateway (§3.2). The registry never calls a tool upstream itself.
- `tool_credentials.secret_enc`: AES-256-GCM, context `tool_credential`, key `HARNESS_CREDENTIALS_ENCRYPTION_KEY` (`app/core/crypto.py`).
- Publishing an agent version reads the model's capability from platform-core `GET /internal/model-services/{service_id}/capability` (`X-Internal-Service-Token`; `{service_id, published, supports_tools, supports_parallel_tool_calls}`, 404 for an unknown service) and stores `supports_tools` and `supports_parallel_tool_calls` on the version. Model management unreachable: 503 `UPSTREAM_ERROR`.

Agent create body:
```json
{ "name": "usage-helper", "model_service_id": "…", "spec": { …design.md §5.5… },
  "bindings": [ { "tool_version_id": "uuid", "exposed_name": "get_usage", "approval_mode": "never", "arg_constraints": {} } ] }
```
PUT on a draft version takes the same body minus `name`.

Agent create and draft PUT also take `"skills": [{"skill_id": "uuid", "version": 2}]` (`version` optional: the latest published version, pinned at publish). Agent version responses list `skills: [{skill_id, skill_version_id, name, version, pin_latest}]` without content.

Skill upload (`POST /skills`, `PUT /skills/{id}`): `multipart/form-data` with one `.md` file in part `file` (and optional `global`), or `application/json` `{"name", "description", "content", "global"?}`. A file starts with YAML front matter holding `name` (`^[a-z0-9-]{1,64}$`) and `description` (≤ 1024 chars), then the instructions. HTML comments are removed from the body and description (not from fenced code blocks), the description is folded to one line, and the instructions must fit `SKILL_CONTENT_MAX_BYTES` (default 20480) after that. Another content type is 415; a file far over the limit is 413. A bad upload is 422 listing every problem as `{code, message, field}` (`SKILL_NAME_REQUIRED`, `SKILL_NAME_INVALID`, `SKILL_DESCRIPTION_REQUIRED`, `SKILL_DESCRIPTION_TOO_LONG`, `SKILL_FRONT_MATTER_MISSING`, `SKILL_FRONT_MATTER_INVALID`, `SKILL_CONTENT_REQUIRED`, `SKILL_CONTENT_TOO_LARGE`, `SKILL_CONTENT_INVALID`, `SKILL_FILE_INVALID`, `SKILL_REQUEST_INVALID`).

In-process resolution (`app/registry/services/resolve.py`):

**`resolve_agent(session, agent_id, tenant_id, version)`**, for the run executor. Omitting `version` means the highest published version. Raises `EntityNotFoundError` when the agent isn't found, is another tenant's and not public, or no published version exists. `supports_parallel_tool_calls` is the version's capability snapshot. Skills its owner can no longer use (retired, or another tenant's no longer public) are left out. No secrets.
```json
{ "agent_id": "uuid", "tenant_id": 1, "name": "usage-helper", "status": "active",
  "agent_version_id": "uuid", "version": 3, "spec": { }, "spec_hash": "…",
  "model_service_id": "…", "supports_parallel_tool_calls": true,
  "tools": [ { "exposed_name": "get_usage", "description": "…", "input_schema": { }, "side_effect": "read" } ],
  "skills": [ { "name": "invoice-summary", "description": "…", "content": "…" } ] }
```
`skills` is the one place skill content leaves the registry. It lists the bound versions by name; a retired skill or version is left out. It is `[]` for an agent without skills.

**`resolve_bound_tool(session, agent_version_id, exposed_name, tenant_id)`**, for the tool gateway. Raises `EntityNotFoundError` if it isn't bound, or the agent is another tenant's and not public. Raises `AppError` `TOOL_NOT_SHARED` when it is bound but the tool is no longer visible to the agent's owner (another tenant's tool that isn't public), or its stored credential would be used for a tenant other than the tool's owner.
```json
{ "agent_id": "uuid", "agent_status": "active", "agent_version_status": "published",
  "tool_version_id": "uuid", "tool_id": "uuid", "tool_status": "active", "tool_version_status": "published",
  "upstream_name": "…", "input_schema": { }, "output_schema": null, "http_binding": null,
  "side_effect": "read", "timeout_ms": 30000, "max_output_bytes": 32768,
  "approval_mode": "never", "arg_constraints": { },
  "server": { "id": "uuid", "status": "active", "source_type": "mcp_remote", "endpoint_url": "https://…", "protocol_version": "2025-11-25" },
  "credential": null }
```
`credential`, when one is set, is `{ "kind": "api_key_header"|"bearer"|"basic", "header_name": "X-Api-Key"|null, "secret": "plaintext" }`.

Database `ai4iplatform_harness`, migrations in `infrastructure/databases/migrations/postgres/alembic/versions/ai4iplatform_harness/` (`./scripts/migrate.sh ai4iplatform_harness upgrade head`): `66c0340749b5` creates the registry tables (schema `public`), the runtime tables (schema `agent_runtime`), their enum types and the `registry_published_immutable()` / `registry_bindings_immutable()` triggers; `e6d1223973d8` adds visibility; `a7838b12edf8` adds the capability snapshot to `agent_versions`. The `mm_models` tool-capability columns are platform-core's. Settings: `SKILL_CONTENT_MAX_BYTES` (20480), `AGENT_MAX_SKILLS` (20), `REGISTRY_LIST_LIMIT` (1000), `TOOL_DRIFT_CHECK_INTERVAL_S` (21600). The skill upload needs `python-multipart`.

## 2. auth-service run tokens

**`POST /internal/run-tokens`** (gated by `X-Internal-Service-Token`)
```json
{ "tenant_id": 1, "user_id": "uuid|null", "application_id": 7, "api_key_id": 12, "tier_id": "…|null",
  "agent_id": "uuid", "agent_name": "usage-helper", "agent_version_id": "uuid", "run_id": "uuid",
  "run_created_at": "<iso>", "ttl_seconds": 360 }
```
→ `200 {"token": "<jwt>", "expires_at": "<iso>"}`. RS256, signed with the existing signing key/kid. Claims:
- `type: "run"`, `iss` as for access tokens, `sub: "agent:{agent_id}"`;
- `tenant_id`, `user_id`, `application_id`, `api_key_id`, `tier_id`, `agent_id`, `agent_name`, `agent_version_id`, `run_id`;
- `permission_ids: []`, `jti`, `iat`, `exp`.

`ttl_seconds` is capped at 900. `agent_name` follows the registry's agent-name rule.

inference-service adds `orch_agent={agent_name}`, `orch_agent_id={agent_id}` and `orch_run_id={run_id}` to a run-token request's `metadata_kv` span attribute, after the caller's own entries; the Logs dashboard shows and filters them as metadata.

**`POST /internal/runs/{run_id}/revoke`** sets Redis `run:revoked:{run_id}` (TTL 900 s).
**`POST /internal/agents/{agent_id}/revoke`** sets `agent:revoked:{agent_id}` (no TTL). **`DELETE /internal/agents/{agent_id}/revoke`** removes it.

`GET /api/v1/auth/validate` with `type == "run"`:
- Reject with 401 `TOKEN_REVOKED` if either revoke key exists.
- Allow only when `(X-Original-Method, X-Original-URI path)` matches the allowlist setting `RUN_TOKEN_ALLOWED_ROUTES`. Default: `POST /api/v1/chat/completions`, `POST /api/v1/inference/chat/completions`, `POST /internal/v1/tool-calls`. Anything else → 403 `INSUFFICIENT_PERMISSIONS`.
- When `api_key_id` is present, apply the same budget/quota checks the API-key path applies for that key/tenant, reusing existing helpers. With no `api_key_id`, apply what the JWT path applies.
- Response headers:
  - `X-User-ID` (if present), the tenant headers via `_set_tenant_headers`;
  - `X-Application-ID`, `X-API-Key-ID`, `X-Tier-ID` (if present);
  - `X-Auth-Type: run`, `X-Permission-IDS: []`;
  - `X-Agent-ID`, `X-Agent-Name`, `X-Agent-Version-ID`, `X-Run-ID`;
  - `X-Rate-Limit: {settings.run_rate_limit}` (default 120).

## 3. Tool gateway (in-process in harness-service)

The gateway lives in `services/harness-service/app/gateway/`. The run executor calls `run_tool_call` directly, with no HTTP hop and no gateway URL setting. The HTTP route `/internal/v1/tool-calls` remains on harness-service's port. Discovery is called in process by the registry. The gateway's settings are harness-service settings: `TOOL_CALL_RETRY_ATTEMPTS`, `TOOL_CALL_RETRY_BACKOFF_S`, `INTERNAL_HTTP_TIMEOUT_S`, `BINDING_CACHE_TTL_S`, `CACHE_MAX_ENTRIES`, `EGRESS_*`, `UPSTREAM_MAX_RESPONSE_BYTES`, `DISCOVERY_TIMEOUT_MS`.

### 3.1 `POST /internal/v1/tool-calls`
Header `Authorization: Bearer <run token>`. The gateway calls auth-service `GET {AUTH_SERVICE_URL}/api/v1/auth/validate` with `Authorization`, `X-Original-Method: POST` and `X-Original-URI: /internal/v1/tool-calls`, and reads `X-Tenant-ID`, `X-Agent-Version-ID`, `X-Run-ID`, `X-Agent-ID` from the response headers. Validation is not cached: every call is checked, so a revoked run or agent, or an exhausted budget or quota, stops the next tool call. A 429 from validate (budget or quota) passes through, and harness-service ends the run with `BUDGET_EXHAUSTED` or `QUOTA_EXCEEDED`.

Request: `{ "run_id": "uuid", "tool_call_id": "…", "exposed_name": "…", "arguments": { } }`. `run_id` must equal `X-Run-ID`, otherwise 403.

Response 200 (always, once auth passes):
```json
{ "status": "ok"|"error", "content": "string", "truncated": false, "error_code": null|"…", "latency_ms": 12 }
```
Auth failure → 401/403 passthrough. Registry lookup failure (harness database unreachable, a resolve error other than not-found or `TOOL_NOT_SHARED`, or a binding that doesn't match this contract) → 503 `{error_code: "REGISTRY_UNAVAILABLE", message}`; an unavailable auth-service → 503 `{detail: "Auth service unavailable"}`. Nothing is called upstream in either case. Harness-service retries both up to `TOOL_CALL_RETRY_ATTEMPTS` times (default 3) with exponential backoff starting at `TOOL_CALL_RETRY_BACKOFF_S` (default 0.5 s), then fails the run with `TOOL_GATEWAY_UNAVAILABLE`. A 401, 403 or 429 is not retried and ends the run.

### 3.2 Discovery (in process: `app/registry/services/discovery.py` → the gateway's discoverer)
Request: `{ "source_type": "mcp_remote"|"openapi", "endpoint_url": "…", "openapi_doc": {…}|null, "credential": {kind, header_name, secret}|null }`
Response:
```json
{ "protocol_version": "2025-11-25"|null,
  "tools": [ { "upstream_name": "…", "description": "…", "input_schema": {…}, "output_schema": {…}|null,
               "http_binding": {…}|null, "side_effect": "read"|"write" } ] }
```
- MCP: `side_effect = "read"` only when `annotations.readOnlyHint == true`.
- OpenAPI: `GET`/`HEAD` → `read`, anything else → `write`. `upstream_name` = `operationId`; operations without one are skipped.
- `http_binding` = `{ "method": "GET", "base_url": "…", "path": "/x/{id}", "params": { "id": "path", "q": "query" }, "body": true|false }`.
- `input_schema` merges the parameters, plus a `body` property for a JSON request body.

Errors: 422 `{error_code: "DISCOVERY_FAILED"|"EGRESS_DENIED", message}`.

### 3.3 Egress
Egress is blocked for loopback, RFC 1918, link-local/metadata, CGNAT, ULA and multicast. It checks the resolved IP that is actually connected to, and every redirect (max 3). `EGRESS_ALLOW_HOSTS` (comma list of `host` or `host:port`) bypasses the IP check; it exists for local tests only and defaults to empty. `EGRESS_PROXY_URL` is mandatory in deployed environments: startup fails when `ENVIRONMENT` is not `development`, `local` or `test` and it is unset, unless `EGRESS_PROXY_REQUIRED=false`. That interim opt-out, for environments with no proxy yet, requires `EGRESS_DENY_CIDRS` to list the cluster and VPC ranges (startup fails otherwise) and logs a warning. Only https is allowed unless the host is in `EGRESS_ALLOW_HOSTS`.

## 4. harness-service

Public (behind forward-auth; reads the identity headers):
- `GET /api/v1/runs?agent_id=&thread_id=&status=&limit=&cursor=`: the tenant's runs, newest first; `limit` 1–100 (default 20); `cursor` is the previous page's `next_cursor`. Response `{items: [{run_id, thread_id, agent_id, version, status, totals, error_code, created_at, ended_at}], next_cursor}`; no input or output text.
- `POST /api/v1/runs`, `GET /api/v1/runs/{id}`, `GET /api/v1/runs/{id}/events`, `POST /api/v1/runs/{id}/cancel`, `GET /api/v1/threads/{id}/messages`. Bodies and events per `design.md` §6.2.
- `GET /api/v1/a2a/{agent_id}/.well-known/agent-card.json`, `POST /api/v1/a2a/{agent_id}` (A2A JSON-RPC 1.0 and 0.3): per `a2a.md`.
- Visibility: an admin or tenant admin (`X-Permission-IDS` holds 1 or 5) sees every run and thread in the tenant. Any other caller sees only its own: an API-key caller the runs started with that key, a user the runs they started without a key. A thread is visible through its runs. Anything else is 404. An idempotency key already used by another caller returns 409 `IDEMPOTENCY_KEY_CONFLICT`.
- Run identity: the run token carries `run_created_at`; a user's logout, demotion or deactivation at or after it refuses every later re-mint (401 → run `failed` with `USER_SESSION_REVOKED`) and every call with an already minted token. Runs started with an API key are not affected by the key creator's logout; they follow the key (rotation is followed by key id, revocation ends the run), and are billed to the key's current tier.

Run flow:
- Resolve the agent in process (`resolve_agent`, §1).
- Mint a run token via auth-service `/internal/run-tokens`.
- LLM calls go to `POST {LLM_BASE_URL}/chat/completions` with the run token as Bearer and `model = model_service_id`. For an agent with skills the system message ends with an `<available_skills>` block (`- {name}: {description}` per skill, then one line telling the model to call `load_skill(name)` before answering) and `tools` gains one `load_skill` function with an enum of the skill names. A `load_skill` call is answered in-process with the skill's content as the `tool` message (`Skill not found` for an unknown name), counts as a read tool call toward the limits, and never reaches the gateway. See `design.md` §6.3.
- Tool calls run through the in-process gateway (`run_tool_call`, §3.1); there is no gateway URL to configure.
- On cancel, call auth-service `/internal/runs/{run_id}/revoke`.

DB: tables live in schema `agent_runtime` in the `ai4iplatform_harness` database (§1 migrations). The LangGraph checkpointer tables are created by `AsyncPostgresSaver.setup()` in the same schema (connection `search_path=agent_runtime`).

## Rules for all work
- Do not run `git commit`, `git push` or branch operations.
- Touch only your own directories plus the files named here.
- Follow each service's existing patterns: route layout, schemas, repositories, error responses, settings, logging, tests.
- Migration docstrings carry a one-line summary and the revision header only.
- No backward-compat shims, no placeholder stubs, no TODO-only code.
- Unit tests with pytest in the service's `tests/` directory. They must pass.
