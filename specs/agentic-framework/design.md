# Agentic framework — Phase 0–1 design

Scope: tool and agent registry, tool gateway, agent runtime with a runs API, run identity, metering and tracing. Approvals, the credential vault, delegated OAuth, aliases with canary, eval gating and code execution belong to Phase 2–3 and appear here only where Phase 1 reserves a field or path for them.

Background research: `reports/Agentic platform for AI Switch.md`.

## 1. Goals

1. A tenant registers a tool (remote MCP server or OpenAPI/HTTP endpoint). The platform pins each published definition by hash.
2. A tenant defines an agent declaratively: instructions, model service, bound tool versions and limits. Agent versions are immutable once published.
3. A caller starts a run through APISIX with a user JWT or an API key. It receives a run id and an SSE step stream.
4. Every LLM call goes through inference-service `/chat/completions`. Every tool call goes through the tool gateway. There is no other egress path.
5. Each run produces one trace tree and PPU usage records that reconcile with the run's totals.
6. No tenant can list, bind, call or read another tenant's tools, agents, runs or threads.

## 2. Non-goals (Phase 1)

- Code tools and any execution of tenant-supplied code.
- Human approval pauses. Write tools are blocked unless the binding sets `approval_mode=never` (§6.4).
- Per-user OAuth to third-party SaaS. Phase 1 credentials are tenant-level static secrets only.
- Calling external agents over A2A, scheduled runs and multi-day runs. Published agents are served over A2A: `a2a.md`.
- A UI. Phase 1 is API-only.

## 3. Phase 0 results

| Check | Result |
|---|---|
| Tool calling on dev `google/gemma-4-31B-it/20` via `https://dev.ai4inclusion.org/api/v1/chat/completions` | 15/15 cases × 3 repeats pass (`model-tool-test/results/google_gemma-4-31B-it_20.json`) |
| Cases covered | single call, enum mapping, no-arg tool, no-tool turns, parallel calls, two-step dependency, date normalisation, ask for a missing argument, write tool only when asked, Hindi prompt, injected instruction in tool output |
| Latency per LLM call | 0.4–1.5 s |
| Proxy behaviour | inference-service forwards `tools`, `tool_choice` and `tool_calls` verbatim |
| Gateway rate limit for `access_token` callers | 10 requests per window. `X-Rate-Limit` comes from the caller's tier (`auth-service/app/routes/validation.py:272`) |
| IBM ContextForge 1.1.3 as the registry and gateway | Rejected. It needs its own user records with valid emails. Plugin-authenticated users see public tools only, and team-scoped tools are invisible to them, so tenant scoping does not work through our auth |

Harness: `model-tool-test/run.py`. It must pass on each model before that model is flagged tool-capable (§5.6).

## 4. Components

```
client ──► APISIX ──forward-auth──► auth-service /api/v1/auth/validate
             │
             ├─ /api/v1/agents/*, /api/v1/tools/*  ──► platform-core-service (registry)
             ├─ /api/v1/runs/*, /api/v1/threads/*  ──► harness-service (new)
             │                                            │  run token
             │                                            ├──► inference-service /chat/completions (via APISIX)
             │                                            └──► tool gateway (in-process, app/gateway/) ──► egress proxy ──► tool upstreams
             └─ /mcp/{agent_id}/{version}           ──► harness-service (external MCP clients, Phase 2)
```

| Service | Owns | New or existing |
|---|---|---|
| auth-service | run-token minting and validation; agent and tool permissions | existing |
| platform-core-service | registry tables, publish flow, tool-capability flags on `mm_models` | existing |
| harness-service | runs, threads, steps, LangGraph execution, Postgres checkpointer; in-process tool gateway (binding check, schema validation, upstream call, output cap, `tool_call` usage record) | new |
| inference-service | `/chat/completions`; reads run headers into spans and usage events | existing |

The tool gateway runs inside the harness-service process, so there is no separate gateway pod to network-isolate. Calls to tenant-registered URLs leave from the pod that holds the Postgres credentials and the internal service token. Containing that egress therefore rests on the in-process egress check plus a mandatory egress proxy in deployed environments (§8).

## 5. Registry (platform-core-service)

### 5.1 Conventions

- `tenant_id` is `Integer`, matching `usage_events.tenant_id` and auth-service `tenants.id`. `NULL` marks a platform-global item, which only platform admins can create.
- User ids are UUIDs (JWT `sub`).
- Every table carries `created_at`, `created_by`, `updated_at` and `updated_by`.
- Published versions are immutable. Updates to a published row are rejected at the repository layer, and a DB trigger rejects updates where `status='published'` except for the `status` transitions `published→deprecated→retired`.

### 5.2 Tables

**`tool_servers`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | |
| `name` | varchar(128) | reverse-DNS, e.g. `in.acme.crm`. Unique (`tenant_id`, `name`) |
| `source_type` | enum `mcp_remote`, `openapi` | Phase 1 |
| `endpoint_url` | varchar(500) | https only; resolved IPs must be public (§8) |
| `openapi_doc` | jsonb NULL | required for `openapi` |
| `protocol_version` | varchar(16) NULL | negotiated MCP version |
| `credential_id` | UUID NULL → `tool_credentials` | |
| `status` | enum `active`, `suspended`, `retired` | `suspended` blocks every call immediately |

**`tool_credentials`** (Phase 1: tenant-level static secrets)

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int | |
| `kind` | enum `api_key_header`, `bearer`, `basic` | |
| `header_name` | varchar(100) NULL | for `api_key_header` |
| `secret_enc` | text | AES-GCM (`app/core/service_credentials_crypto.py`, `TOOL_CREDENTIAL_CONTEXT`) with a key held only by platform-core-service; decrypted plaintext is sent to the gateway only as part of a binding lookup response, never returned by any public API |
| `rotated_at` | timestamptz | |

**`tools`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | equals the server's `tenant_id` |
| `tool_server_id` | UUID FK | |
| `name` | varchar(64) | `^[a-zA-Z0-9_-]{1,64}$`. Unique (`tool_server_id`, `name`) |
| `status` | enum `active`, `blocked`, `retired` | `blocked` is set by drift detection (§5.4) |

**`tool_versions`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tool_id` | UUID FK | |
| `version` | int | per-tool sequence. Unique (`tool_id`, `version`) |
| `upstream_name` | varchar(255) | MCP tool name or OpenAPI `operationId` |
| `description` | text | max 4 KB |
| `input_schema` | jsonb | JSON Schema 2020-12, root `type: object` |
| `output_schema` | jsonb NULL | |
| `http_binding` | jsonb NULL | for `openapi`: method, path template, parameter locations |
| `side_effect` | enum `read`, `write` | default `write` when the upstream omits `readOnlyHint=true` |
| `definition_hash` | char(64) | SHA-256 of the canonical JSON of (`upstream_name`, `description`, `input_schema`, `output_schema`, `http_binding`, `side_effect`) |
| `timeout_ms` | int | default 30000, max 120000 |
| `max_output_bytes` | int | default 32768, max 262144 |
| `status` | enum `draft`, `published`, `deprecated`, `retired` | |
| `published_at`, `published_by` | | |

**`agents`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | used as the agent principal id in run tokens |
| `tenant_id` | int | |
| `name` | varchar(64) | Unique (`tenant_id`, `name`) |
| `status` | enum `active`, `suspended`, `retired` | `suspended` rejects new runs and fails in-flight runs at their next step |

**`agent_versions`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `agent_id` | UUID FK | |
| `version` | int | Unique (`agent_id`, `version`) |
| `spec` | jsonb | §5.5 |
| `model_service_id` | varchar(255) | `mm_services.service_id`. The service must be published and its model flagged tool-capable |
| `spec_hash` | char(64) | SHA-256 of canonical `spec` + `model_service_id` + sorted binding rows. When the version has skills, the sorted skill binding rows (`name`, `skill_version_id`, `content_hash`) are included too; an agent without skills keeps the hash it always had |
| `status` | enum `draft`, `published`, `deprecated`, `retired` | |
| `published_at`, `published_by` | | |

**`agent_tool_bindings`**

| Column | Type | Notes |
|---|---|---|
| `agent_version_id` | UUID FK | |
| `tool_version_id` | UUID FK | pinned version. Same tenant as the agent, or platform-global |
| `exposed_name` | varchar(64) | the name the model sees. Unique per agent version |
| `approval_mode` | enum `never`, `always` | Phase 1 accepts only `never`. A write tool needs an explicit `never` (§6.4) |
| `arg_constraints` | jsonb NULL | fixed values merged over model arguments (e.g. force `tenant_id`). The model cannot override them |

There is no binding row for "all tools". An empty binding set means the agent has no tools.

**`skills`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | NULL = platform-global (ADMIN only) |
| `name` | varchar(64) | `^[a-z0-9-]{1,64}$` (DB check). Unique (`tenant_id`, `name`, NULLs equal). Never changes |
| `status` | enum `active`, `retired` | `retired` is the soft delete |

**`skill_versions`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `skill_id` | UUID FK | |
| `version` | int | Unique (`skill_id`, `version`) |
| `description` | varchar(1024) | one line: HTML comments removed, whitespace folded |
| `content` | text | the instructions without the front matter, HTML comments removed (outside fenced code). At most `SKILL_CONTENT_MAX_BYTES` (default 20 KiB) |
| `content_hash` | char(64) | SHA-256 of `content` |
| `status` | enum `draft`, `published`, `deprecated`, `retired` | the `registry_version_status` type of tool and agent versions |
| `published_at`, `published_by` | | |

A published skill version is immutable: the same `registry_published_immutable` trigger as `tool_versions` allows only the status steps `published → deprecated → retired` and refuses deletes.

**`agent_skill_bindings`**

| Column | Type | Notes |
|---|---|---|
| `agent_version_id` | UUID FK | |
| `skill_version_id` | UUID FK | PK (`agent_version_id`, `skill_version_id`) |
| `skill_name` | varchar(64) | `skills.name`, copied so the database keeps names unique within one agent version (Unique (`agent_version_id`, `skill_name`)) |
| `pin_latest` | bool | true while the draft named no version; publish re-points the binding at the skill's latest published version and clears it |

The `registry_bindings_immutable` trigger of `agent_tool_bindings` also guards this table: bindings change only while the agent version is a `draft`.

**`registry_audit`** (append-only): `entity_type` (`tool_version`, `agent`, `agent_version`, `skill`, `skill_version`, …), `entity_id`, `tenant_id`, `action` (`create`, `publish`, `deprecate`, `retire`, `suspend`, `block`, `unblock`), `actor`, `before`, `after`, `at`.

**`mm_models` additions:** `supports_tools` bool default false, `supports_parallel_tool_calls` bool default false, `tool_call_parser` varchar(32) NULL. Only platform admins set them, after the model passes the §3 harness.

### 5.3 Registry API

All routes are under `/api/v1`. Tenant scope comes from `X-Tenant-ID`. A tenant-scoped id from another tenant returns `404`, never `403`.

| Method | Path | Permission | Behaviour |
|---|---|---|---|
| POST | `/tool-servers` | `tools.write` | create. For `mcp_remote`, the server's tools are discovered via `tools/list`; for `openapi`, from `openapi_doc`. Each discovered tool creates a `tools` row plus a `draft` version |
| POST | `/tool-servers/{id}/refresh` | `tools.write` | re-discover; new or changed definitions become new `draft` versions; drift is evaluated (§5.4) |
| PATCH | `/tool-servers/{id}` | `tools.write` | `status`, `credential_id` only |
| GET | `/tool-servers`, `/tool-servers/{id}` | `tools.read` | own tenant + platform-global |
| GET | `/tools/{id}/versions` | `tools.read` | |
| POST | `/tools/{id}/versions/{v}/publish` | `tools.publish` | `draft → published`. The response shows the full description and schema that are being frozen |
| POST | `/tools/{id}/versions/{v}/deprecate`, `/retire` | `tools.publish` | `published → deprecated → retired`, one step per call |
| GET | `/tool-versions` | `tools.read` | tool versions the tenant can bind, with tool and server; `?status=` filter |
| POST | `/tool-credentials` | `tools.write` | write-only secret. platform-core-service encrypts and writes the row itself |
| POST | `/agents` | `agents.write` | create agent + version 1 `draft` |
| PUT | `/agents/{id}/versions/{v}` | `agents.write` | edit a `draft` only |
| POST | `/agents/{id}/versions` | `agents.write` | new `draft` copied from a given version |
| POST | `/agents/{id}/versions/{v}/publish` | `agents.publish` | validates §5.6, sets `spec_hash` and freezes the version |
| POST | `/agents/{id}/versions/{v}/deprecate`, `/retire` | `agents.publish` | `published → deprecated → retired`, one step per call; a retired version does not run |
| PATCH | `/agents/{id}` | `agents.write` | `status` |
| GET | `/agents`, `/agents/{id}`, `/agents/{id}/versions/{v}` | `agents.read` | |
| POST | `/skills` | `tools.write` | create a skill and its version 1 `draft` from one uploaded `.md` file (multipart, part `file`) or JSON `{name, description, content}`; `"global": true` (ADMIN) creates a platform-global skill. 409 if the name is taken in the tenant |
| GET | `/skills?status=`, `/skills/{id}` | `tools.read` | own tenant + platform-global. The list carries no content; the detail carries every version with its content |
| PUT | `/skills/{id}` | `tools.write` | upload again (file or JSON): a new `draft` version. A published version is never edited. The name must stay the same (422 `SKILL_NAME_MISMATCH`); 409 `SKILL_RETIRED` for a retired skill |
| POST | `/skills/{id}/versions/{v}/publish`, `/deprecate` | `tools.publish` | `draft → published`, `published → deprecated` |
| DELETE | `/skills/{id}` | `tools.write` | soft delete (`status=retired`). 409 `SKILL_IN_USE` while a published or deprecated agent version is bound to it, unless an ADMIN passes `?force=true` (403 for anyone else) |

These permissions are rows in `permissions` (ids 150–155; resource `tools`/`agents`, actions `read`, `write`, `publish`) mapped to endpoints in auth-service `api_permissions.json`. The skills routes reuse `tools.read`, `tools.write` and `tools.publish`, so whoever manages tools manages skills; no permission rows were added. `agents.run` (156) gates the runs and threads routes (§6.2). `PATCH /models/{id}/tool-capability` requires `model.update` (56) at the edge and ADMIN in platform-core; USAGE VIEWER, which holds the admin sentinel (1) but not 56, is refused. Grants: ADMIN and TENANT ADMIN hold all seven; MODERATOR and USER hold `tools.read`, `agents.read` and `agents.run`; GUEST and USAGE VIEWER hold none. An API key starts runs only if it carries `agents.run`, which the API-key create catalog (`GET /api/v1/auth/inference/permissions`) offers alongside the inference permissions. Access tokens pick up new grants at their next refresh, which re-reads role permissions (access-token lifetime 60 min); no re-login is needed.

### 5.4 Drift

Drift is checked on `refresh` and every 6 h by a scheduled job per active server. If a discovered definition's hash differs from the latest published version's hash:
- the tool is set to `blocked` and a `block` audit row is written;
- calls to every published version of that tool fail with `TOOL_BLOCKED`;
- the new definition is stored as a `draft`.

The scheduled job is a platform-core lifespan loop (`TOOL_DRIFT_CHECK_INTERVAL_S`, default 21600); the pod holding the Redis lock runs `refresh` for each active server as actor `system:tool-drift-check`. A server whose discovery fails is logged and skipped, and none of its tools is blocked.

A tool is unblocked only by publishing a version. Existing agent versions stay pinned to the old version and remain blocked until a new agent version binds the new tool version. A definition removed upstream also blocks the tool.

### 5.5 Agent spec (`agent_versions.spec`)

```json
{
  "instructions": "string, max 32 KB",
  "graph": "react",
  "llm": { "temperature": 0.2, "max_tokens": 2048, "parallel_tool_calls": true },
  "limits": {
    "max_steps": 20,
    "max_tool_calls": 30,
    "max_input_tokens": 200000,
    "max_output_tokens": 20000,
    "max_wall_clock_s": 300,
    "max_same_call_repeats": 2
  },
  "output": { "json_schema": null }
}
```

- Phase 1 has only `graph: "react"`. `supervisor` is Phase 2; the POC's supervisor graph is its reference.
- Limits have platform maxima: 50 steps, 100 tool calls, 1,000,000 input tokens, 600 s. Publishing rejects values above them.
- `parallel_tool_calls: true` requires `mm_models.supports_parallel_tool_calls`.

### 5.6 Agent publish validation

1. `model_service_id` exists and is published; its model has `supports_tools=true`.
2. Every bound tool version is `published` and its tool is `active`.
3. Every bound tool belongs to the agent's tenant or is platform-global.
4. `exposed_name` values are unique.
5. Every `write` tool binding has `approval_mode=never` set explicitly (§6.4).
6. The spec validates against the spec JSON Schema, and limits are within platform maxima.
7. Every bound skill version is `published` and its skill `active`, and the skill belongs to the agent's tenant or is global. A skill of another tenant is reported as `SKILL_VERSION_NOT_FOUND`. Skill names are unique in the version (`DUPLICATE_SKILL_NAME`), there are at most `AGENT_MAX_SKILLS` (default 20, `TOO_MANY_SKILLS`), and no tool is exposed as `load_skill` (`RESERVED_TOOL_NAME`). A skill bound without a version is pinned to its latest published version first.

A draft names its skills in the agent body, next to `bindings`: `"skills": [{"skill_id": "uuid", "version": 2}]`. `version` is optional; omitted, the binding follows the skill's latest published version until publish pins it (`pin_latest`). Editing a draft replaces its skills; a new draft copies them.

## 6. Runs (harness-service)

### 6.1 Tables (runtime DB schema)

**`threads`**: `id` UUID, `tenant_id`, `user_id` UUID NULL, `application_id` int NULL, `agent_id`, `created_at`. The LangGraph `thread_id` is `t{tenant_id}:{threads.id}`.

**`runs`**:

| Column | Notes |
|---|---|
| `id` UUID | |
| `tenant_id`, `application_id`, `api_key_id`, `user_id` | copied from the validated request headers |
| `agent_id`, `agent_version_id`, `thread_id` | |
| `status` | `queued`, `running`, `completed`, `failed`, `cancelled`, `expired` (`requires_action` reserved for Phase 2) |
| `limits` | effective limits snapshot |
| `input_tokens`, `output_tokens`, `tool_calls`, `steps` | running totals |
| `trace_id` | root span trace id |
| `idempotency_key` | Unique (`tenant_id`, `idempotency_key`) when set |
| `error` | jsonb `{code, message}` |
| `created_at`, `started_at`, `ended_at` | |

**`run_steps`**: `run_id`, `seq`, `type` (`llm`, `tool`), `tool_version_id` NULL, `tool_call_id` NULL, `args_hash` NULL, `status`, `error_code`, `latency_ms`, `input_tokens`, `output_tokens`, `span_id`, `created_at`. Arguments and outputs are not stored here (§10).

Checkpointer tables (`langgraph-checkpoint-postgres`) live in the same schema. They have no tenant column; isolation comes from the `thread_id` prefix plus an ownership check on `threads` before any checkpoint read.

### 6.2 Runs API

| Method | Path | Behaviour |
|---|---|---|
| POST | `/api/v1/runs` | body `{agent_id, version?, thread_id?, input: {messages:[...]}, idempotency_key?, stream?: bool}`. `version` omitted = latest published. Returns `202 {run_id, thread_id, status}`. With `stream=true` it returns an SSE response instead |
| GET | `/api/v1/runs` | the tenant's runs, newest first, keyset-paged; filters `agent_id`, `thread_id`, `status`; summaries without input or output |
| GET | `/api/v1/runs/{id}` | status, totals, final output, error |
| GET | `/api/v1/runs/{id}/events` | SSE; `Last-Event-ID` resumes from `seq` |
| POST | `/api/v1/runs/{id}/cancel` | effective at the next step boundary |
| GET | `/api/v1/threads/{id}/messages` | message history from the latest checkpoint |

SSE events: `run.started`, `step.llm.completed`, `step.tool.started`, `step.tool.completed`, `message.delta`, `run.completed`, `run.failed`, `run.cancelled`. Tool events carry `tool_call_id`, `exposed_name`, `status` and `latency_ms`, never arguments or outputs.

Only one run per thread is `running` at a time; a second `POST` on a busy thread returns `409 THREAD_BUSY`.

### 6.3 Execution

1. Validate the agent and version against the tenant; `agent.status=active`.
2. Insert the `runs` row as `queued`; enqueue it on a Redis stream consumed by runtime workers. The HTTP handler does not execute the graph.
3. The worker mints a run token (§7), compiles the spec into a LangGraph ReAct graph, and sets `running`.
4. Before every LLM call and tool call, the guard checks: limits, `runs.status` (cancel), `agents.status`, and wall clock. Any breach ends the run as `failed` with code `LIMIT_<name>` or `expired`.
5. LLM call: `POST {APISIX}/api/v1/chat/completions` with the run token, `model={model_service_id}`, the bound tools as `tools[]` under their `exposed_name`. When the agent has skills, the system message is the instructions followed by an `<available_skills>` block, one `- {name}: {description}` line per skill plus one line telling the model to call `load_skill(name)` before answering when a task matches; and `tools[]` gets one more function, `load_skill`, whose `name` parameter is an enum of the bound skill names. Skills are not separate `tools[]` entries and their content is not in the request. An agent without skills gets neither.
6. Tool call: the in-process tool gateway's `run_tool_call` (§6.4), the same logic as `POST /internal/v1/tool-calls`, with no network hop. `load_skill` is answered by the harness itself: the skill's `content` becomes the `role: tool` message (an unknown name returns `Skill not found`, step error `SKILL_NOT_FOUND`); nothing goes to the gateway. It is a `read` tool call for every guard: it counts toward `max_tool_calls` and the repeat guard, and the LLM turn it causes counts toward `max_steps`. Each load is logged (`Run {id} loaded skill {name}`) and its `step.tool.completed` event carries `skill` (the name, or null when unknown).
7. Repeated identical calls (same `exposed_name` and `args_hash`) beyond `max_same_call_repeats` are returned to the model as an error result rather than executed.
8. Terminal: write totals, close the root span, emit the final SSE event.

Worker crash: a run whose worker heartbeat is older than 60 s is resumed from its last checkpoint by another worker. A tool step that was started but has no recorded result is not re-executed for `write` tools; the model receives `TOOL_RESULT_UNKNOWN`. `read` tools are retried once.

### 6.4 Tool gateway contract

`POST /internal/v1/tool-calls` (cluster-internal; not routed by APISIX)

```json
{ "run_id": "…", "tool_call_id": "…", "exposed_name": "get_tenant_usage", "arguments": { } }
```

Header `Authorization: Bearer <run token>`.

The gateway:
1. Verifies the run token (signature, `aud=tool-gateway`, `exp`) and reads `tenant_id`, `agent_version_id` and `run_id` from it, never from the body.
2. Resolves the binding (`agent_version_id`, `exposed_name`). If none: `TOOL_NOT_BOUND`. If its owner no longer shares the tool with the run's tenant: `TOOL_NOT_SHARED` (discovery.md §6.1).
3. Checks `tool_servers.status=active`, `tools.status=active`, `tool_versions.status` ∈ {`published`, `deprecated`}.
4. Merges `arg_constraints` over the arguments, then validates them against `input_schema`. Failure returns `INVALID_ARGUMENTS` with the validator message, which the runtime passes back to the model as the tool result.
5. Injects the server's credential. The run token, user JWT and API key are never forwarded.
6. Calls the upstream through the egress proxy with `timeout_ms`. MCP: `tools/call` with `upstream_name`. OpenAPI: request built from `http_binding`.
7. Truncates output above `max_output_bytes` and marks it `truncated: true`.
8. Writes a `tool_call` usage event and emits `execute_tool` spans.

Response: `{status: "ok"|"error", content, truncated, error_code?}`. Upstream errors are returned as tool results, not as HTTP errors, so the model can react.

**Write tools in Phase 1.** Approval pauses do not exist until Phase 2. A `write` tool is callable only if its binding sets `approval_mode=never`, which the publisher sets explicitly at agent publish and which is audited. This makes "an agent changes data without a human" a recorded decision per binding.

## 7. Run identity (auth-service)

A run token is an RS256 JWT signed with the existing key set (`kid` rotation unchanged):

| Claim | Value |
|---|---|
| `iss` | `auth-service` |
| `sub` | `agent:{agent_id}` |
| `typ` | `run` |
| `aud` | `["inference", "tool-gateway"]` |
| `tenant_id`, `application_id`, `api_key_id`, `user_id` | from the run's originating request |
| `agent_id`, `agent_version_id`, `run_id` | |
| `exp` | run start + `max_wall_clock_s` + 60 s |
| `jti` | unique |

- Minting: `POST /api/v1/auth/run-tokens`, callable only by harness-service with its service credential. It checks that the agent belongs to `tenant_id`.
- `/api/v1/auth/validate` accepts `typ=run` and injects the usual headers plus `X-Agent-ID`, `X-Run-ID` and `X-Auth-Type: run`. Budget and quota checks apply as for the originating principal.
- Revocation: cancelling a run sets Redis key `run:revoked:{run_id}`; suspending an agent sets `agent:revoked:{agent_id}`. Validate and the gateway reject run tokens matching either key. TTL equals the token's remaining lifetime.
- Permission: a run token carries no `permission_ids`. Its only accepted routes are `/api/v1/chat/completions` (APISIX) and the gateway's internal endpoint.
- Rate limit: validate returns `X-Rate-Limit` from a run rate class, keyed per `run_id`, separate from the caller's tier limit. Agent runs therefore do not consume the caller's 10-request window, and a looping run hits its own limit and `max_steps`.

## 8. Egress

- `endpoint_url` must be `https`. At registration and on every call, the resolved IPs must not be loopback, RFC 1918, link-local (169.254.0.0/16 incl. metadata), CGNAT, ULA or cluster CIDRs. The check runs on the resolved address that is actually connected to (DNS-rebinding safe), and every redirect hop is checked again; max 3 redirects.
- The in-process check above runs in a pod that also holds the Postgres credentials and the internal service token, so it must not be the only barrier. In every deployed environment `EGRESS_PROXY_URL` is mandatory: all tool and discovery traffic goes through an allowlisting proxy that blocks RFC 1918, link-local/metadata and cluster ranges and re-validates each redirect hop. harness-service refuses to start when `ENVIRONMENT` is not a local one and `EGRESS_PROXY_URL` is unset, unless `EGRESS_PROXY_REQUIRED=false`, an interim opt-out for environments that have no proxy yet. The opt-out requires `EGRESS_DENY_CIDRS` to list the cluster and VPC ranges, because some deployments use public address space that the in-process check would otherwise allow; startup fails without it and logs a warning with it. `EGRESS_ALLOW_HOSTS` stays empty outside local tests.
- The harness-service pods have a NetworkPolicy that allows egress to the egress proxy, Postgres, Redis, auth-service, platform-core, the APISIX base used for `LLM_BASE_URL`, Kafka and the OTEL collector, and nothing else. A direct route to a tenant URL, a cluster CIDR or the metadata address is therefore dropped even if the in-process check is bypassed. This replaces the earlier per-gateway-pod policy. Under the `EGRESS_PROXY_REQUIRED=false` opt-out there is no proxy to route through, so the interim policy instead allows TCP 443 to any address except the cluster, VPC, RFC 1918, link-local/metadata and CGNAT ranges (plus the internal services above); that keeps a second barrier until the proxy exists.
- Request body to upstream max 1 MB.

## 9. Metering and rate limits

Usage reaches `usage_events` through spans on Kafka topic `kafka-topic-otel-trace`, which `payperuse_consumer` prices and writes.

- **LLM tokens**: inference-service puts `ai4i.run_id`, `gen_ai.agent.id` and `ai4i.agent_version_id` on its `request`, `model` and `ai-inference` spans when `X-Auth-Type` is `run`. The consumer bills a run's LLM calls as the originating principal: runs carrying an `api_key_id` are billed like API-key traffic, and runs started by a JWT user are not billed, like that user's own requests. The row's `metadata` holds `{run_id, agent_id, agent_version_id}`; a run's token cost is the sum of its rows.
- **Tool calls**: tool-gateway emits one `tool-call` record per call that reached the upstream (`ok`, `UPSTREAM_ERROR`, `UPSTREAM_TIMEOUT`). Calls rejected before the upstream (`TOOL_NOT_BOUND`, `TOOL_NOT_SHARED`, `TOOL_BLOCKED`, `TOOL_SUSPENDED`, `TOOL_MISCONFIGURED`, `AGENT_SUSPENDED`, `AGENT_VERSION_NOT_PUBLISHED`, `INVALID_ARGUMENTS`, `EGRESS_DENIED`, auth failures, 503) are not billed. The row has inference type `tool_call` (unit `call`, seeded by migration `0ae54619e7b5`), `total_units=1` and `service_id` NULL, since `service_id` references `mm_services`. `metadata` holds `{run_id, agent_id, agent_version_id, tool_id, tool_version_id, exposed_name, status, error_code}`. The price per call is the consumer setting `TOOL_CALL_UNIT_RATE` (default 0; product question Q3). A zero-priced call is still recorded and counted against quota.
- **Quota**: the `tool_call` inference type maps to `/internal/v1/tool-calls`, so validate enforces a tier's `tool_call` quota on gateway calls. A tier with no `tool_call` quota does not limit tool calls.
- **Budgets**: the existing tenant, application and key budgets gate every LLM and tool call through validate. A run that hits `BUDGET_EXHAUSTED` ends `failed` with that code.
- **Emission failures**: the gateway sends records fire-and-forget; a Kafka failure is logged (`ppu.tool_call.publish_failed`) and never fails the tool call.

## 10. Tracing and data retention

Span tree per run (semconv-genai v0.1.0 names, held in one constants module):
- `invoke_agent {agent name}` root, `gen_ai.agent.invocation.root=true`, attributes `ai4i.run_id`, `ai4i.tenant_id`, `gen_ai.agent.id`, `gen_ai.agent.version`;
- children `chat {model}` (inference-service, via propagated `traceparent`) and `execute_tool {exposed_name}` (gateway).
- Token usage is summed from `chat` spans only.
- Content capture: off. Prompts, arguments and outputs are not written to spans, `run_steps` or logs. Message history exists only in checkpoints; their retention is product question Q10.

## 11. Isolation test suite (Phase 1 exit)

1. Tenant A cannot `GET`, bind, publish or call tenant B's tool servers, tools, agents, versions, runs or threads (404 on each).
2. An agent version cannot bind a tool version from another tenant (publish fails).
3. A run token for tenant A with a forged `agent_version_id` from tenant B is rejected by the gateway.
4. A tool upstream (test echo server) receives no `Authorization` header except the registered credential, and no `X-Tenant-ID`, JWT or API key.
5. A changed upstream definition blocks the tool; calls return `TOOL_BLOCKED` until republish and rebind.
6. A registered URL resolving to 169.254.169.254, 10.0.0.0/8 or a cluster service is rejected at registration and at call time, including via redirect and DNS rebinding.
7. `max_steps`, `max_tool_calls`, wall clock and repeat limits each end a run with the matching code.
8. Run token totals reconcile with `usage_events` for the same `run_id`.
9. One trace tree per run is visible in OpenSearch `traces-*`.
10. A worker killed mid-run resumes from checkpoint; a started `write` tool step is not repeated.

## 12. Error codes

`AGENT_NOT_FOUND`, `AGENT_SUSPENDED`, `AGENT_VERSION_NOT_PUBLISHED`, `THREAD_BUSY`, `TOOL_NOT_BOUND`, `TOOL_NOT_SHARED`, `SKILL_NOT_FOUND`, `TOOL_BLOCKED`, `TOOL_SUSPENDED`, `INVALID_ARGUMENTS`, `UPSTREAM_TIMEOUT`, `UPSTREAM_ERROR`, `EGRESS_DENIED`, `TOOL_RESULT_UNKNOWN`, `LIMIT_MAX_STEPS`, `LIMIT_MAX_TOOL_CALLS`, `LIMIT_TOKENS`, `LIMIT_REPEAT`, `RUN_EXPIRED`, `BUDGET_EXHAUSTED`, `MODEL_NOT_TOOL_CAPABLE`, `REGISTRY_UNAVAILABLE` (gateway HTTP 503), `TOOL_GATEWAY_UNAVAILABLE` (run failure after retries).

## 13. Delivery slices

| Slice | Content | Depends on |
|---|---|---|
| A. Registry | §5 tables, migrations, API, drift job, `mm_models` flags | — |
| B. Run identity | §7 run tokens, validate changes, run rate class | — |
| C. Tool gateway | §6.4, §8 | A, B |
| D. Agent runtime | §6.1–6.3, workers, SSE, checkpointer | A, B, C |
| E. Metering + traces | §9, §10, `tool_call` inference type | C, D |
| F. Isolation suite | §11 in CI | A–E |

## 14. Open product questions

1. Is a run started with a user JWT (no API key) billed to an application? If yes, does `POST /runs` require `application_id` for JWT callers?
2. Is the Phase 1 "write tool needs explicit `approval_mode=never`" rule acceptable until approvals ship, or are write tools excluded from Phase 1 entirely?
3. What is the PPU price of one `tool_call` (`TOOL_CALL_UNIT_RATE`)?
4. What is the per-run rate class (requests per window)?
5. What retention applies to thread checkpoints (message history), given DPDP erasure?
6. What is the first production use case and its tools? It decides which upstream type (MCP or OpenAPI) is built first.
