# Implementation contract — agentic framework, Phase 1 E2E

The fixed interfaces between the four pieces. `design.md` is the behaviour spec. Where this file is more specific, this file wins.

## Ports and env

| Service | Port | Dir |
|---|---|---|
| auth-service | 8081 | `services/auth-service` |
| inference-service | 8090 | `services/inference-service` |
| platform-core-service | 8095 | `services/platform-core-service` |
| harness-service (new) | 8096 | `services/harness-service` |

The registry (tool servers, tools, keys, agents, skills, review and test records) and the tool gateway (`/internal/v1/tool-calls`, `/internal/v1/discover`) run in-process inside harness-service (`services/harness-service/app/registry/`, `app/gateway/`), on port 8096. Platform-core keeps model management.

Shared secret for service-to-service internal calls: header `X-Internal-Service-Token`, compared with `secrets.compare_digest`. platform-core already reads it as `settings.internal_service_shared_secret`. New services read `INTERNAL_SERVICE_TOKEN`. auth-service adds the same setting (`INTERNAL_SERVICE_SHARED_SECRET`) for its new internal endpoints only.

## Identity headers (set by forward-auth from `/api/v1/auth/validate`)

`X-User-ID` (UUID), `X-Tenant-ID` / `X-Tenant-Id` (int), `X-Tenant-Name`, `X-Permission-IDS` (`[1,5]`), `X-Auth-Type` (`api_key`, `access`, … , `run`), `X-Application-ID` (int), `X-API-Key-ID` (int), `X-Tier-ID`. Run tokens add `X-Agent-ID`, `X-Agent-Name`, `X-Agent-Version-ID`, `X-Run-ID`.

Role checks parse `X-Permission-IDS` (`ROLE_ADMIN=1`, `ROLE_MODERATOR=2`, `ROLE_TENANT_ADMIN=5`): platform-core `app/core/permissions.py`, harness `app/core/identity.py`.

The UI gates the Tools, Skills and Agents pages on the permission names in `GET /api/v1/auth/me` (`data.permissions`: `tools.read`, `tools.write`, `tools.publish`, `agents.read`, `agents.write`, `agents.publish`, `agents.run`), never on role names, so changing which roles hold them needs no UI change.

## 1. Registry (harness-service)

Public routes, under `/api/v1`. Writes need ADMIN or TENANT_ADMIN; reads any caller with `X-Tenant-ID`, or ADMIN.

| Method | Path | Who |
|---|---|---|
| POST/GET | `/tool-servers` | write / read |
| GET/PATCH | `/tool-servers/{id}` | read / write (`status`, `auth_header`, `auth_scheme`) |
| PATCH | `/tool-servers/{id}/share-key` | publish (`share_key`) |
| PUT/DELETE | `/tool-servers/{id}/credential` | write; the caller's own key, body `{api_key, default?}` |
| PATCH | `/tool-servers/{id}/visibility` | write; permission `tools.publish` |
| POST | `/tool-servers/{id}/refresh` | write |
| GET | `/tools?owner=&tenant_id=&status=` | read; the catalog and the binding picker |
| GET | `/tools/{id}` | read; the tool and its versions, newest first |
| POST | `/tools/{id}/versions` | write; body `{from_version}`: a new draft copy |
| PATCH | `/tools/{id}/versions/{version}` | write; a draft or failed version's `output_schema`, `timeout_ms`, `max_output_bytes` |
| POST/GET | `/tools/{id}/versions/{version}/tests` | write / read; body `{arguments}` |
| POST | `/tools/{id}/versions/{version}/review` | write; permission `tools.publish`; body `{decision: approve\|reject, comment?}` |
| POST | `/tools/{id}/versions/{version}/status` | write; permission `tools.publish`; body `{status: deprecated\|retired}` |
| POST/GET | `/skills` | write / read |
| GET/PUT/DELETE | `/skills/{id}` | read / write / write. PUT adds a draft version; DELETE is a soft delete (`?force=true`, ADMIN only, overrides 409 `SKILL_IN_USE`) |
| POST | `/skills/{id}/versions/{version}/publish`, `/deprecate` | write; permission `tools.publish` |
| GET | `/agents/limits` | read (`agents.read`): the registry limits with this environment's settings; matched before `/agents/{id}` |
| POST/GET | `/agents` | write / read |
| GET/PATCH | `/agents/{id}` | read / write (`status` only) |
| GET/PUT | `/agents/{id}/versions/{version}` | read / write (draft or review_failed) |
| POST | `/agents/{id}/versions` | write; body `{from_version}` → new draft copy |
| POST/GET | `/agents/{id}/versions/{version}/tests` | write / read; body `{arguments: {exposed_name: {...}}}` |
| POST | `/agents/{id}/versions/{version}/review` | write; permission `agents.publish`; body as for tools |
| POST | `/agents/{id}/versions/{version}/deprecate`, `/retire` | write; `published→deprecated`, `deprecated→retired`, else 409 `INVALID_STATUS_TRANSITION`. A retired version can't be resolved for a run |

Platform-core (model management): `PATCH /models/{model_id}/tool-capability`, ADMIN only; body `{supports_tools, supports_parallel_tool_calls}`; sets the one `mm_models` row of `model_id` and drops its cached `GET /models` entries. `GET /models` and `GET /models/{model_id}` carry `supportsTools`, `supportsParallelToolCalls`.

- `GET /tool-servers` items add `tool_count`, `published_count`, `draft_count`. `GET /agents` items add `latest_published_version` (int|null; the version a run without `version` uses) and its `model_service_id`.
- A tool review answers 409 `OUTPUT_SCHEMA_REQUIRED`, `TEST_REQUIRED`, `TEST_FAILED` or `INVALID_STATUS_TRANSITION`; a reject without a comment is 422. An agent review answers 409 `TEST_REQUIRED` or `TEST_FAILED`, and a failed publish check is 422 with `detail.code` = the first problem's code and `detail.details.errors` = `[{code, message, field?}]`, one per problem; `field` is `model_service_id`, `spec.<path>`, `bindings.<exposed_name>`, `bindings` or `skills.<name>`.
- Tenant from `X-Tenant-ID`. Platform-global rows (`tenant_id NULL`) can be created only by ADMIN, by passing `"global": true`. A row from another tenant returns 404 unless it is shared (discovery.md).
- Tool-server create and refresh discover through the in-process gateway (§3.2). Review tests call through the gateway's executor, with the same egress checks.
- `tool_credentials.api_key` is encrypted with `app/core/crypto.py` (AES-GCM, context `tool_credential`, key `SERVICE_CREDENTIALS_ENCRYPTION_KEY`, the same value platform-core uses).

Tool-server create body:
```json
{ "name": "in.acme.crm", "source_type": "mcp_remote"|"openapi", "endpoint_url": "https://…",
  "openapi_doc": { }|null, "auth_header": "X-Api-Key"|null, "auth_scheme": "Bearer"|"Basic"|null, "api_key": "…"|null,
  "visibility": "public"|"private", "global": false }
```

Agent create body:
```json
{ "name": "usage-helper", "model_service_id": "…", "visibility": "public"|"private", "spec": { …design.md §5.5… },
  "bindings": [ { "tool_id": "uuid", "version": 2, "exposed_name": "get_usage" } ] }
```
`version` is optional: omitted, the binding follows the tool's latest published version and publishing the agent pins it. PUT on a draft version takes the same body minus `name` and `visibility`.

Agent create and draft PUT also take `"skills": [{"skill_id": "uuid", "version": 2}]` (`version` optional: the latest published version, pinned at publish). Agent version responses list `skills: [{skill_id, skill_version_id, name, version, pin_latest}]` without content.

Skill upload (`POST /skills`, `PUT /skills/{id}`): `multipart/form-data` with one `.md` file in part `file` (and optional `global`, `visibility`), or `application/json` `{"name", "description", "content", "global"?, "visibility"?}`. A file starts with YAML front matter holding `name` (`^[a-z0-9-]{1,64}$`) and `description` (≤ 1024 chars), then the instructions. HTML comments are removed from the body and description (not from fenced code blocks), the description is folded to one line, and the instructions must fit `SKILL_CONTENT_MAX_BYTES` (default 20480) after that. Another content type is 415; a file far over the limit is 413. A bad upload is 422 listing every problem as `{code, message, field}`.

In-process resolution (`app/registry/services/resolve.py`):

**`resolve_agent(agent_id, tenant_id, version)`**, for run start and the agent refresh. Omitting `version` means the highest published version. Not found when the agent isn't found, is another tenant's and not public, or no published version exists. `unavailable_tools` names each bound tool a run can't call now, with the reason; run start refuses the run (409 `AGENT_TOOL_UNAVAILABLE`). No secrets.
```json
{ "agent_id": "uuid", "tenant_id": 1, "name": "usage-helper", "status": "active",
  "agent_version_id": "uuid", "version": 3, "spec": { }, "spec_hash": "…",
  "model_service_id": "…", "supports_parallel_tool_calls": true,
  "tools": [ { "exposed_name": "get_usage", "description": "…", "input_schema": { }, "side_effect": "read" } ],
  "unavailable_tools": [],
  "skills": [ { "name": "invoice-summary", "description": "…", "content": "…" } ] }
```

**`resolve_bound_tool(agent_version_id, exposed_name, tenant_id)`**, for the tool gateway. Not found if it isn't bound, or the agent is another tenant's and not public. 403 `TOOL_NOT_SHARED` when it is bound but the tool is no longer usable by the agent's owner. The key is the run's tenant's, else the server's default, else the owner's when the server has `share_key`. The tool fields are the bound version's; `tool_status` is its status.
```json
{ "agent_id": "uuid", "agent_status": "active", "agent_version_status": "published",
  "tool_id": "uuid", "tool_status": "published",
  "upstream_name": "…", "input_schema": { }, "output_schema": { }, "http_binding": null,
  "side_effect": "read", "timeout_ms": 30000, "max_output_bytes": 32768,
  "server": { "id": "uuid", "status": "active", "source_type": "mcp_remote", "endpoint_url": "https://…",
              "protocol_version": "2025-11-25", "auth_header": "X-Api-Key" },
  "credential": { "header_name": "X-Api-Key", "scheme": null, "secret": "plaintext" } }
```

Migrations in `infrastructure/databases/migrations/postgres/alembic/versions/ai4iplatform_core/`: `a9e1c0d2b3f4` (registry), `d7a3c9e5b1f8` (skills), `f3b8a1c6d2e7` (visibility), `daa7fb3057c7` (review: tools carry their definition, per-tenant keys, `tool_tests`, `agent_version_tests`, `agent_tools`, `agent_skills`). A bearer or basic credential keeps its scheme in `config.auth_scheme`; a published or deprecated agent version that had fixed tool arguments goes to `review_failed` with a comment, since fixed arguments no longer exist. `008d815b36c9`: test records keep the arguments and verdict, not the tool output. `80e52382ec8c`: `tool_servers.share_key`. `cd32564e1034`: tool versions; each tool's definition becomes its version 1 (a disabled tool's is retired), tests and agent bindings point at it, stored agent test results name version 1, and a draft agent version's bindings follow the latest published version. `8d61e2530c8c`: `tools.removed_at`. Settings: `MAX_REQUEST_BYTES` (4194304, every route: a larger body is 413 `PAYLOAD_TOO_LARGE` as it arrives), `SKILL_CONTENT_MAX_BYTES` (20480), `AGENT_MAX_SKILLS` (20), `AGENT_MAX_TOOLS` (32), `REGISTRY_LIST_LIMIT` (1000), `TOOL_DRIFT_CHECK_INTERVAL_S` (21600).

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
- Allow only when `(X-Original-Method, X-Original-URI path)` matches the allowlist setting `RUN_TOKEN_ALLOWED_ROUTES`. Default: `POST /api/v1/chat/completions`, `POST /internal/v1/tool-calls`. Anything else → 403 `INSUFFICIENT_PERMISSIONS`.
- When `api_key_id` is present, apply the same budget/quota checks the API-key path applies for that key/tenant, reusing existing helpers. With no `api_key_id`, apply what the JWT path applies.
- Response headers:
  - `X-User-ID` (if present), the tenant headers via `_set_tenant_headers`;
  - `X-Application-ID`, `X-API-Key-ID`, `X-Tier-ID` (if present);
  - `X-Auth-Type: run`, `X-Permission-IDS: []`;
  - `X-Agent-ID`, `X-Agent-Name`, `X-Agent-Version-ID`, `X-Run-ID`;
  - `X-Rate-Limit: {settings.run_rate_limit}` (default 120).

## 3. Tool gateway (in-process in harness-service)

The gateway lives in `services/harness-service/app/gateway/`. The run executor calls `run_tool_call` directly, and the registry calls the discoverer and the executor directly, with no HTTP hop and no gateway URL setting. The HTTP routes `/internal/v1/tool-calls` and `/internal/v1/discover` remain on harness-service's port. The gateway's settings are harness-service settings: `TOOL_CALL_RETRY_ATTEMPTS`, `TOOL_CALL_RETRY_BACKOFF_S`, `INTERNAL_HTTP_TIMEOUT_S`, `BINDING_CACHE_TTL_S`, `CACHE_MAX_ENTRIES`, `EGRESS_*`, `UPSTREAM_MAX_RESPONSE_BYTES`, `DISCOVERY_TIMEOUT_MS`.

### 3.1 `POST /internal/v1/tool-calls`
Header `Authorization: Bearer <run token>`. The gateway calls auth-service `GET {AUTH_SERVICE_URL}/api/v1/auth/validate` with `Authorization`, `X-Original-Method: POST` and `X-Original-URI: /internal/v1/tool-calls`, and reads `X-Tenant-ID`, `X-Agent-Version-ID`, `X-Run-ID`, `X-Agent-ID` from the response headers. Validation is not cached: every call is checked, so a revoked run or agent, or an exhausted budget or quota, stops the next tool call. A 429 from validate (budget or quota) passes through, and harness-service ends the run with `BUDGET_EXHAUSTED` or `QUOTA_EXCEEDED`.

Request: `{ "run_id": "uuid", "tool_call_id": "…", "exposed_name": "…", "arguments": { } }`. `run_id` must equal `X-Run-ID`, otherwise 403.

Response 200 (always, once auth passes):
```json
{ "status": "ok"|"error", "content": "string", "truncated": false, "error_code": null|"…", "latency_ms": 12 }
```
Auth failure → 401/403 passthrough. Registry lookup failure (database unavailable, or a binding that doesn't match this contract) → 503 `{error_code: "REGISTRY_UNAVAILABLE", message}`; an unavailable auth-service → 503 `{detail: "Auth service unavailable"}`. Nothing is called upstream in either case. Harness-service retries both up to `TOOL_CALL_RETRY_ATTEMPTS` times (default 3) with exponential backoff starting at `TOOL_CALL_RETRY_BACKOFF_S` (default 0.5 s), then fails the run with `TOOL_GATEWAY_UNAVAILABLE`. A 401, 403 or 429 is not retried and ends the run.

### 3.2 `POST /internal/v1/discover` (gated by `X-Internal-Service-Token`)
Request: `{ "source_type": "mcp_remote"|"openapi", "endpoint_url": "…", "openapi_doc": {…}|null, "credential": {header_name, secret}|null }`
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
Egress is blocked for loopback, RFC 1918, link-local/metadata, CGNAT, ULA and multicast. It checks the resolved IP that is actually connected to, and every redirect (max 3). `EGRESS_ALLOW_HOSTS` (comma list of `host` or `host:port`) bypasses the IP check and defaults to empty. Outside a local `ENVIRONMENT` every entry must be `host:port` (startup fails otherwise), for in-cluster tool servers such as a ClusterIP MCP service; the list is logged as a warning at startup. `ENVIRONMENT` is required. `EGRESS_PROXY_URL` is mandatory in deployed environments: startup fails when `ENVIRONMENT` is not `development`, `local` or `test` and it is unset, unless `EGRESS_PROXY_REQUIRED=false`. That interim opt-out, for environments with no proxy yet, requires `EGRESS_DENY_CIDRS` to list the cluster and VPC ranges (startup fails otherwise) and logs a warning. Only https is allowed unless the host is in `EGRESS_ALLOW_HOSTS`.

## 4. harness-service

Public (behind forward-auth; reads the identity headers):
- `GET /api/v1/runs?agent_id=&thread_id=&status=&limit=&cursor=`: the tenant's runs, newest first; `limit` 1–100 (default 20); `cursor` is the previous page's `next_cursor`. Response `{items: [{run_id, thread_id, agent_id, version, status, totals, error_code, created_at, ended_at}], next_cursor}`; no input or output text.
- `POST /api/v1/runs`, `GET /api/v1/runs/{id}`, `GET /api/v1/runs/{id}/events`, `POST /api/v1/runs/{id}/cancel`, `GET /api/v1/threads/{id}/messages`. Bodies and events per `design.md` §6.2. `POST /api/v1/runs` takes a user (the Playground) or an API key; thread history and both A2A paths take an API key only (401 otherwise).
- `GET /api/v1/a2a/{agent_id}/.well-known/agent-card.json`, `POST /api/v1/a2a/{agent_id}` (A2A JSON-RPC 1.0 and 0.3): per `a2a.md`.
- Visibility: an admin or tenant admin (`X-Permission-IDS` holds 1 or 5) sees every run and thread in the tenant. Any other caller sees only its own: an API-key caller the runs started with that key, a user the runs they started without a key. A thread is visible through its runs. Anything else is 404. An idempotency key already used by another caller returns 409 `IDEMPOTENCY_KEY_CONFLICT`.
- Run identity: the run token carries `run_created_at`; a user's logout, demotion or deactivation at or after it refuses every later re-mint (401 → run `failed` with `USER_SESSION_REVOKED`) and every call with an already minted token. Runs started with an API key are not affected by the key creator's logout; they follow the key (rotation is followed by key id, revocation ends the run), and are billed to the key's current tier.

Run flow:
- Resolve the agent in-process (§1, `resolve_agent`); refuse the run (409 `AGENT_TOOL_UNAVAILABLE`) when a bound tool can't be called now.
- Mint a run token via auth-service `/internal/run-tokens`.
- LLM calls go to `POST {LLM_BASE_URL}/chat/completions` with the run token as Bearer and `model = model_service_id`. For an agent with skills the system message ends with an `<available_skills>` block (`- {name}: {description}` per skill, then one line telling the model to call `load_skill(name)` before answering) and `tools` gains one `load_skill` function with an enum of the skill names. A `load_skill` call is answered in-process with the skill's content as the `tool` message (`Skill not found` for an unknown name), counts as a read tool call toward the limits, and never reaches the gateway. See `design.md` §6.3.
- Tool calls run through the in-process gateway (`run_tool_call`, §3.1); there is no gateway URL to configure.
- On cancel, call auth-service `/internal/runs/{run_id}/revoke`.

DB: runtime tables live in schema `agent_runtime` in the `ai4iplatform_core` database, next to the registry tables (schema `public`). Migration revision `b8f2d1e3c4a5`, `down_revision = 'a9e1c0d2b3f4'`, in the same versions folder. The LangGraph checkpointer tables are created by `AsyncPostgresSaver.setup()` in the same schema (connection `search_path=agent_runtime`).

## Rules for all work
- Do not run `git commit`, `git push` or branch operations.
- Touch only your own directories plus the files named here.
- Follow each service's existing patterns: route layout, schemas, repositories, error responses, settings, logging, tests.
- Migration docstrings carry a one-line summary and the revision header only.
- No backward-compat shims, no placeholder stubs, no TODO-only code.
- Unit tests with pytest in the service's `tests/` directory. They must pass.
