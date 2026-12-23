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
- Human approval pauses per call. A tool, write tools included, is callable once a reviewer has tested and approved it (§5.7).
- Per-user OAuth to third-party SaaS. Phase 1 credentials are static API keys, one per server and tenant.
- Calling external agents over A2A, scheduled runs and multi-day runs. Published agents are served over A2A: `a2a.md`.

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
             ├─ /api/v1/agents/*, /tools/*, /tool-servers/*, /skills/*  ──► harness-service (registry)
             ├─ /api/v1/runs/*, /api/v1/threads/*  ──► harness-service (runtime)
             │                                            │  run token
             │                                            ├──► inference-service /chat/completions (via APISIX)
             │                                            └──► tool gateway (in-process, app/gateway/) ──► egress proxy ──► tool upstreams
             └─ /mcp/{agent_id}/{version}           ──► harness-service (external MCP clients, Phase 2)
```

| Service | Owns | New or existing |
|---|---|---|
| auth-service | run-token minting and validation; agent and tool permissions | existing |
| platform-core-service | model management, including the tool-capability flags on `mm_models` (`PATCH /models/{id}/tool-capability`) | existing |
| harness-service | the registry (tool servers, tools, keys, agents, skills, review and test records); runs, threads, steps, LangGraph execution, Postgres checkpointer; in-process tool gateway (binding check, input and output schema validation, upstream call, output cap, `tool_call` usage record) | new |

The registry and runtime tables are in `ai4iplatform_core` (registry in schema `public`, runtime in `agent_runtime`); their migrations are revisions of that database. The harness reads model management's `mm_services` and `mm_models` there for model capability; no registry table has a foreign key to them.
| inference-service | `/chat/completions`; reads run headers into spans and usage events | existing |

The tool gateway runs inside the harness-service process, so there is no separate gateway pod to network-isolate. Calls to tenant-registered URLs leave from the pod that holds the Postgres credentials and the internal service token. Containing that egress therefore rests on the in-process egress check plus a mandatory egress proxy in deployed environments (§8).

## 5. Registry (harness-service)

### 5.1 Conventions

- `tenant_id` is `Integer`, matching `usage_events.tenant_id` and auth-service `tenants.id`. `NULL` marks a platform-global item, which only platform admins can create.
- User ids are UUIDs (JWT `sub`).
- Every table carries `created_at`, `created_by`, `updated_at` and `updated_by`.
- A tool is a name on its server; each of its versions carries a definition. A version goes `draft → published → deprecated → retired` (or `draft → review_failed`) and never back to `draft`: a changed definition is a new version (§5.4, §5.7). A tool has at most one version in review. `tool_servers.version` counts the changes of a server and its tools.
- Published tool, agent and skill versions are immutable. The `registry_published_immutable` trigger rejects any update of a version that is not `draft` or `review_failed`, except the status steps `published→deprecated→retired`.
- `visibility` is `public` by default (tool servers, agents, skills). Another tenant sees a public item only once something of it is published. A platform-global row is `private` (DB check) and visible to every tenant anyway.

### 5.2 Tables

**`tool_servers`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | |
| `name` | varchar(128) | reverse-DNS, e.g. `in.acme.crm`. Unique (`tenant_id`, `name`, NULLs equal) |
| `source_type` | enum `mcp_remote`, `openapi` | |
| `version` | int | starts at 1; +1 when the server's settings or one of its tools' definitions change |
| `config` | jsonb | one shape per `source_type`, checked in the service: `endpoint_url` (https; resolved IPs must be public, §8), `openapi_doc` (`openapi` only; shown to the owner and ADMIN only), `protocol_version` (from the MCP handshake), `auth_header` (header that carries the API key; absent = no key), `auth_scheme` (`Bearer`: sent as `Bearer <key>`; `Basic`: the key is `user:password`, sent base64-encoded; absent: as stored). No secrets |
| `visibility` | enum `private`, `public` | sharing is per server: other tenants see and bind its tools that have a published version |
| `status` | enum `active`, `suspended`, `retired` | `suspended` blocks every call immediately |
| `share_key` | bool | default false; a tenant's keyed server only: other tenants' calls use the owner's key when they have none of their own |

**`tool_credentials`**: one API key per server and tenant

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tool_server_id` | UUID FK | Unique (`tool_server_id`, `tenant_id`, NULLs equal) |
| `tenant_id` | int NULL | the tenant whose calls use it; NULL is the server's default key (platform-global servers, ADMIN only) |
| `api_key` | text | the value sent in `auth_header`, AES-GCM (`app/core/crypto.py`, `TOOL_CREDENTIAL_CONTEXT`, key `SERVICE_CREDENTIALS_ENCRYPTION_KEY`); decrypted only in the harness at call time, never returned by an API |
| `rotated_at` | timestamptz | |

A call for tenant T uses T's own key, else the server's default key, else the owner's key when the server has `share_key`. No other tenant's key is used. A tenant can always remove its own key, also after the server stops being shared with it.

**`tools`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | equals the server's `tenant_id` |
| `tool_server_id` | UUID FK | |
| `name` | varchar(64) | `^[a-zA-Z0-9_-]{1,64}$`. Unique (`tool_server_id`, `name`) |
| `removed_at` | timestamptz NULL | set while the server no longer lists the tool: no version of it is called (`TOOL_NOT_PUBLISHED`) or offered to new agents |

**`tool_versions`**: one definition of a tool

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tool_id` | UUID FK | |
| `version` | int | Unique (`tool_id`, `version`) |
| `upstream_name` | varchar(255) | MCP tool name or OpenAPI `operationId` |
| `description` | text | max 4 KB |
| `input_schema` | jsonb | JSON Schema 2020-12, root `type: object` |
| `output_schema` | jsonb NULL | required to publish; every result is checked against it (§6.4). Taken from the upstream when it gives one, else set by the owner; a refresh keeps the owner's when the upstream gives none |
| `http_binding` | jsonb NULL | for `openapi`: method, base URL, path template, parameter locations |
| `side_effect` | enum `read`, `write` | default `write` when the upstream omits `readOnlyHint=true` |
| `definition_hash` | char(64) | SHA-256 of the canonical JSON of (`upstream_name`, `description`, `input_schema`, `output_schema`, `http_binding`, `side_effect`) |
| `timeout_ms` | int | default 30000, max 120000 |
| `max_output_bytes` | int | default 32768, max 262144 |
| `status` | enum `draft`, `review_failed`, `published`, `deprecated`, `retired` | §5.7; the `registry_published_immutable` trigger. At most one `draft` or `review_failed` version per tool (partial unique index) |
| `review_comment`, `reviewed_by`, `reviewed_at` | | the last review; the comment is required to reject |
| `published_at`, `published_by` | | |

**`tool_tests`**: every review test call of a tool version

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tool_version_id` | UUID FK | |
| `tenant_id` | int NULL | whose key the call used |
| `definition_hash` | char(64) | the definition tested; a test counts for the review only while it matches the version's |
| `arguments` | jsonb | as given by the tester |
| `passed` | bool | the call succeeded and the output matches the output schema |
| `error_code` | varchar(64) | why it failed (the gateway's code, or `OUTPUT_SCHEMA_MISMATCH`); NULL when it passed. The output is returned to the tester and not stored |
| `tested_by`, `tested_at` | | |

**`agents`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | used as the agent principal id in run tokens |
| `tenant_id` | int | |
| `name` | varchar(64) | Unique (`tenant_id`, `name`) |
| `visibility` | enum `private`, `public` | |
| `status` | enum `active`, `suspended`, `retired` | `suspended` rejects new runs and fails in-flight runs at their next step |

**`agent_versions`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `agent_id` | UUID FK | |
| `version` | int | Unique (`agent_id`, `version`) |
| `spec` | jsonb | §5.5 |
| `model_service_id` | varchar(255) | `mm_services.service_id` (logical reference). The service must be published and its model flagged tool-capable |
| `spec_hash` | char(64) | set at publish: SHA-256 of canonical `spec` + `model_service_id` + sorted tool rows (`exposed_name`, `tool_version_id`) + sorted skill rows (`name`, `skill_version_id`, `content_hash`) when there are skills |
| `status` | enum `draft`, `review_failed`, `published`, `deprecated`, `retired` | editing a `review_failed` version makes it `draft` |
| `review_comment`, `reviewed_by`, `reviewed_at` | | |
| `published_at`, `published_by` | | |

**`agent_tools`**

| Column | Type | Notes |
|---|---|---|
| `agent_version_id` | UUID FK | PK (`agent_version_id`, `exposed_name`) |
| `exposed_name` | varchar(64) | the name the model sees |
| `tool_version_id` | UUID FK | a version of the tenant's own tool, a global one, or one on another tenant's public server |
| `pin_latest` | bool | true while the draft named no version: the binding follows the tool's latest published version, and publish pins it and clears the flag |

There is no row for "all tools". An empty set means the agent has no tools. The `registry_bindings_immutable` trigger allows changes only while the agent version is a `draft`.

**`agent_version_tests`**: every review test of an agent version

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `agent_version_id` | UUID FK | |
| `spec_hash` | char(64) | the version as tested: `spec_hash` over its tool rows with each bound tool version's `definition_hash`, so a change to the agent version, a newly published tool version it follows, or an edit to a draft tool version needs a new test |
| `passed` | bool | every tool passed |
| `results` | jsonb | one entry per tool: `exposed_name`, `tool_id`, `version`, `passed`, `arguments` when called, `error_code` when it failed or wasn't called, and `message` when it wasn't. Outputs are returned to the tester and not stored |
| `tested_by`, `tested_at` | | |

**`skills`**

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | int NULL | NULL = platform-global (ADMIN only) |
| `name` | varchar(64) | `^[a-z0-9-]{1,64}$` (DB check). Unique (`tenant_id`, `name`, NULLs equal) among active skills. Never changes |
| `visibility` | enum `private`, `public` | |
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
| `status` | enum `draft`, `published`, `deprecated`, `retired` | the `registry_version_status` type of agent versions |
| `published_at`, `published_by` | | |

**`agent_skills`**

| Column | Type | Notes |
|---|---|---|
| `agent_version_id` | UUID FK | |
| `skill_version_id` | UUID FK | PK (`agent_version_id`, `skill_version_id`) |
| `skill_name` | varchar(64) | `skills.name`, copied so the database keeps names unique within one agent version |
| `pin_latest` | bool | true while the draft named no version; publish re-points the row at the skill's latest published version and clears it |

**`mm_models` (model management):** `supports_tools` bool default false, `supports_parallel_tool_calls` bool default false. Only platform admins set them, after the model passes the §3 harness.

### 5.3 Registry API

All routes are under `/api/v1`, served by harness-service. Tenant scope comes from `X-Tenant-ID`. A tenant-scoped id from another tenant returns `404`, never `403`.

| Method | Path | Permission | Behaviour |
|---|---|---|---|
| POST | `/tool-servers` | `tools.write` | create with `endpoint_url`, `openapi_doc` (at most 1 MB; its local `$ref`s are inlined, each shared schema once, and a tool whose input or output schema expands past 20,000 nodes fails discovery), `auth_header` + `api_key` (stored as the caller's key), `visibility`. For `mcp_remote` the tools are discovered via `tools/list` (with the key); for `openapi` from `openapi_doc`. Each becomes a tool with a `draft` version 1; a server with more than 500 tools is refused (422 `TOO_MANY_TOOLS`) |
| POST | `/tool-servers/{id}/refresh` | `tools.write` | re-discover (§5.4) |
| PATCH | `/tool-servers/{id}` | `tools.write` | `status`, `auth_header`; clearing `auth_header` also clears `share_key` |
| PATCH | `/tool-servers/{id}/share-key` | `tools.publish` | `share_key`: needs the owner's key stored (422 `SHARE_KEY_NOT_ALLOWED`); turning it off, or removing the owner's key while shared, is refused (409 `TOOL_KEY_NOT_SHAREABLE`) on a private server the owner's public agents use. Removing the owner's key turns it off |
| PUT, DELETE | `/tool-servers/{id}/credential` | `tools.write` | the caller's own key for a server it can use (own, global, or another tenant's public one); `default: true` (ADMIN, global servers) sets the default key. Write-only |
| PATCH | `/tool-servers/{id}/visibility` | `tools.publish` | share the server's published tool versions; back to private needs `confirm: true` |
| GET | `/tool-servers`, `/tool-servers/{id}` | `tools.read` | own tenant + platform-global; a shared server's detail lists its published tools only, with its URL without userinfo or query; `openapi_doc` for the owner and ADMIN only |
| GET | `/tools?owner=&status=` | `tools.read` | own and global tools, other tenants' tools with a published version on public active servers; each row has its newest version and status and the newest published version; `status`: tools with a version in that status |
| GET | `/tools/{id}` | `tools.read` | the tool and its versions, newest first; another tenant sees the published and deprecated ones |
| POST | `/tools/{id}/versions` | `tools.write` | a new `draft` copied from `from_version`; 409 `VERSION_IN_REVIEW` while the tool has a version in review |
| PATCH | `/tools/{id}/versions/{v}` | `tools.write` | a `draft` or `review_failed` version's `output_schema` (a change makes a failed version `draft`), `timeout_ms`, `max_output_bytes`; 409 `VERSION_NOT_EDITABLE` otherwise |
| POST, GET | `/tools/{id}/versions/{v}/tests` | `tools.write`, `tools.read` | one test call with `arguments`, stored (§5.7); the newest 50, owner and ADMIN only (a platform-global tool's: ADMIN only) |
| POST | `/tools/{id}/versions/{v}/review` | `tools.publish` | `approve` or `reject` with `comment` (§5.7) |
| POST | `/tools/{id}/versions/{v}/status` | `tools.publish` | `{"status": "deprecated"}` (from `published`) or `"retired"` (from `deprecated`; 409 `TOOL_VERSION_IN_USE` while a published or deprecated agent version is pinned to it) |
| POST | `/agents` | `agents.write` | create agent (`visibility`) + version 1 `draft` |
| PUT | `/agents/{id}/versions/{v}` | `agents.write` | edit a `draft` or `review_failed` version (the latter becomes `draft`) |
| POST | `/agents/{id}/versions` | `agents.write` | new `draft` copied from a given version |
| POST, GET | `/agents/{id}/versions/{v}/tests` | `agents.write`, `agents.read` | call every bound tool once (§5.7) |
| POST | `/agents/{id}/versions/{v}/review` | `agents.publish` | `approve` (validates §5.6, sets `spec_hash`, publishes) or `reject` with `comment` |
| POST | `/agents/{id}/versions/{v}/deprecate`, `/retire` | `agents.publish` | `published → deprecated → retired`, one step per call; a retired version does not run |
| PATCH | `/agents/{id}`, `/agents/{id}/visibility` | `agents.write`, `agents.publish` | `status`; sharing |
| GET | `/agents`, `/agents/{id}`, `/agents/{id}/versions/{v}` | `agents.read` | |
| GET | `/agents/limits` | `agents.read` | the limits tool, agent and skill requests are checked against, with this environment's settings (`SKILL_CONTENT_MAX_BYTES`, `AGENT_MAX_TOOLS`, `AGENT_MAX_SKILLS`, `MAX_REQUEST_BYTES`) applied. Defined once in `app/core/limits.py`; the UI reads them here and keeps no copy |
| POST | `/skills` | `tools.write` | create a skill and its version 1 `draft` from one uploaded `.md` file (multipart, part `file`) or JSON `{name, description, content}`; `visibility`; `"global": true` (ADMIN) creates a platform-global skill. 409 if the name is taken in the tenant |
| GET | `/skills?status=`, `/skills/{id}` | `tools.read` | own tenant + platform-global + other tenants' public ones. The list carries no content |
| PUT | `/skills/{id}` | `tools.write` | upload again: a new `draft` version. The name must stay the same (422 `SKILL_NAME_MISMATCH`); 409 `SKILL_RETIRED` for a retired skill |
| POST | `/skills/{id}/versions/{v}/publish`, `/deprecate` | `tools.publish` | `draft → published`, `published → deprecated` |
| DELETE | `/skills/{id}` | `tools.write` | soft delete (`status=retired`). 409 `SKILL_IN_USE` while a published or deprecated agent version is bound to it, unless an ADMIN passes `?force=true` |

These permissions are rows in `permissions` (ids 150–155; resource `tools`/`agents`, actions `read`, `write`, `publish`) mapped to endpoints in auth-service `api_permissions.json`. Testing needs `write`; the review, which decides what agents may call, needs `publish`. The skills routes reuse `tools.read`, `tools.write` and `tools.publish`. `agents.run` (156) gates the runs and threads routes (§6.2). `PATCH /models/{id}/tool-capability` (platform-core) requires `model.update` (56) at the edge and ADMIN in platform-core. Grants: ADMIN and TENANT ADMIN hold all seven; MODERATOR and USER hold `tools.read`, `agents.read` and `agents.run`; GUEST and USAGE VIEWER hold none.

### 5.4 Refresh and drift

A refresh re-discovers a server's tools, on `POST /tool-servers/{id}/refresh` and every `TOOL_DRIFT_CHECK_INTERVAL_S` (default 21600) for each active server, run by the harness pod holding the Redis lock as actor `system:tool-drift-check`:
- a new tool is added with a `draft` version 1;
- a changed definition updates the tool's `draft` or `review_failed` version (which becomes `draft`, its review cleared), or else becomes a new `draft` version. Published versions don't change: agents pinned to them keep running;
- a tool the server no longer has gets `removed_at`: its agents keep their binding, but runs report it unavailable and calls return `TOOL_NOT_PUBLISHED`. Its versions don't change, and the next refresh that finds it clears `removed_at` (change `restored`);
- a tool whose versions are all retired gets a new `draft` version when it is discovered again;
- the server's `version` goes up when anything changed.

A server whose discovery fails is logged and skipped; nothing of it changes. The scheduled check also skips a server that lists no tools at all (`DISCOVERY_EMPTY`), as it may be starting up; a refresh by hand applies it.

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
- Limits have platform maxima: 50 steps, 100 tool calls, 1,000,000 input tokens, 1,000,000 output tokens, 600 s, 100 same-call repeats. Publishing rejects values above them, and the runtime caps every limit at them. A limit the spec leaves out takes its default (20 steps, 30 tool calls, 200,000 input tokens, 20,000 output tokens, 300 s, 2 same-call repeats). `GET /agents/limits` returns each limit's minimum, maximum and default. `output.json_schema` must be a valid Draft 2020-12 schema of at most 64 KB; saving a draft checks it.
- `parallel_tool_calls: true` requires `mm_models.supports_parallel_tool_calls`.

### 5.6 Agent publish validation

Run by the approving review (§5.7):

1. `model_service_id` exists and is published; its model has `supports_tools=true`.
2. Every bound tool version is `published`, its server `active`, and the tool still listed by its server (no `removed_at`). A tool bound without a version is pinned to its latest published version first.
3. Every bound tool belongs to the agent's tenant, is platform-global, or is on another tenant's public server. Any other is reported as `TOOL_NOT_FOUND`. A public agent binds no tool that takes an API key on a private server (`TOOL_KEY_NOT_SHAREABLE`): other tenants could not store a key for it. A server with `share_key` is exempt: other tenants use the owner's key. Making an agent public applies the same check to its runnable versions (409), and so do making a keyed server private, making a private server take a key, and turning `share_key` off on a private server, while the owner's public agents use its tools.
4. `exposed_name` values are unique (`exposed_name must be unique` when the draft is saved; the binding key holds it).
5. The spec validates against the spec JSON Schema, and limits are within platform maxima.
6. Every bound skill version is `published` and its skill `active`, and the skill belongs to the agent's tenant, is global, or is another tenant's public skill. Skill names are unique in the version (`DUPLICATE_SKILL_NAME` when the draft is saved), there are at most `AGENT_MAX_SKILLS` (default 20, `TOO_MANY_SKILLS`), and no tool is exposed as `load_skill` (`RESERVED_TOOL_NAME`). A skill bound without a version is pinned to its latest published version first.

A draft names its tools in `bindings`: `[{"tool_id": "uuid", "version": 2, "exposed_name": "..."}]`, at most `AGENT_MAX_TOOLS` (default 32, 422 `TOO_MANY_TOOLS`); `version` is optional, and omitted the binding follows the tool's latest published version (for the tenant's own or a global tool without one, its newest version) until publish pins it (`pin_latest`). It names its skills next to them: `"skills": [{"skill_id": "uuid", "version": 2}]`. `version` is optional; omitted, the binding follows the skill's latest published version until publish pins it (`pin_latest`). Editing a draft replaces its skills; a new draft copies them.


### 5.7 Review

**Tools.** Every tool starts with a `draft` version 1. For a version in review, its owner (ADMIN for global tools):
1. sets an output schema when the upstream gave none;
2. tests it: `POST /tools/{id}/versions/{v}/tests` with arguments calls the version once through the gateway (egress checks, input schema, the caller's key) and stores the arguments and the verdict in `tool_tests`; the output is in the answer only. It passes when the call succeeds and the output matches the output schema;
3. reviews it: `approve` needs an output schema and a passing newest test of the current definition (409 `OUTPUT_SCHEMA_REQUIRED`, `TEST_REQUIRED`, `TEST_FAILED`) and publishes it; `reject` needs a comment and sets `review_failed`.

A `review_failed` version is fixed (output schema, or upstream), tested again and approved. A published version is never edited: `POST /tools/{id}/versions` copies it into a new draft. `deprecated` keeps a version running for agents pinned to it while new agents can't pick it; `retired` stops it. Test calls are not metered.

**Agent versions.** A draft is tested with `POST /agents/{id}/versions/{v}/tests`: each bound tool version (for `pin_latest`, the latest published) is called once with the owner's keys, with the arguments given for it or else those of that version's newest passing review test the agent's own tenant ran (another tenant's test arguments are never reused, so a shared tool needs arguments given). A tool version that isn't published or deprecated, isn't shared, is on an inactive server or has no key fails without a call (`TOOL_NOT_PUBLISHED`, `TOOL_NOT_SHARED`, `TOOL_SUSPENDED`, `TOOL_CREDENTIAL_MISSING`); a tool with no arguments to use fails with `TEST_INPUT_MISSING`. Any failing tool fails the test. `approve` needs a passing newest test of the version as it is now, its tool versions' definitions included, and the §5.6 checks, and pins each tool binding to the version it was tested with; `reject` needs a comment and sets `review_failed`.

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
| POST | `/api/v1/runs` | body `{agent_id, version?, thread_id?, input: {messages:[...]}, idempotency_key?, stream?: bool}`. `version` omitted = latest published. Returns `202 {run_id, thread_id, status}`. With `stream=true` it returns an SSE response instead. The caller must be a user or an API key (`X-User-ID` or `X-API-Key-ID`), else 401: the run token is minted for one of them. A user's login is how the Playground runs agents; every other caller uses an API key |
| GET | `/api/v1/runs` | the tenant's runs, newest first, keyset-paged; filters `agent_id`, `thread_id`, `status`; summaries without input or output |
| GET | `/api/v1/runs/{id}` | status, totals, final output, error |
| GET | `/api/v1/runs/{id}/events` | SSE; `Last-Event-ID` resumes from `seq` |
| POST | `/api/v1/runs/{id}/cancel` | effective at the next step boundary |
| GET | `/api/v1/threads/{id}/messages` | message history from the latest checkpoint. API key only (`X-API-Key-ID`), else 401 |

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
3. Checks `tool_servers.status=active` (`TOOL_SUSPENDED`), that the bound tool version is `published` or `deprecated` (`TOOL_NOT_PUBLISHED`), and the agent and its version.
4. Takes the API key of the run's tenant, else the server's default, else the owner's when the server has `share_key`; a server with an `auth_header` and no key answers `TOOL_CREDENTIAL_MISSING`.
5. Validates the arguments against `input_schema`. Failure returns `INVALID_ARGUMENTS` with the validator message, which the runtime passes back to the model as the tool result.
6. Calls the upstream through the egress proxy with `timeout_ms`, sending the key in `auth_header`. MCP: `tools/call` with `upstream_name`. OpenAPI: request built from `http_binding`. The run token, user JWT and API key are never forwarded.
7. Checks a successful output against `output_schema`: the output parsed as JSON, or the text itself when it isn't JSON. A mismatch returns `OUTPUT_SCHEMA_MISMATCH` with where it breaks.
8. Truncates output above `max_output_bytes` and marks it `truncated: true`.
9. Writes a `tool_call` usage event and emits `execute_tool` spans.

Response: `{status: "ok"|"error", content, truncated, error_code?}`. Upstream errors are returned as tool results, not as HTTP errors, so the model can react.

**Write tools in Phase 1.** Approval pauses per call do not exist until Phase 2. A `write` tool, like any tool, is callable once the review approved its version (§5.7), and an agent runs it only after the agent version's own review; the reviews are the recorded human decisions.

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
- The in-process check above runs in a pod that also holds the Postgres credentials and the internal service token, so it must not be the only barrier. In every deployed environment `EGRESS_PROXY_URL` is mandatory: all tool and discovery traffic goes through an allowlisting proxy that blocks RFC 1918, link-local/metadata and cluster ranges and re-validates each redirect hop. harness-service refuses to start when `ENVIRONMENT` is not a local one and `EGRESS_PROXY_URL` is unset, unless `EGRESS_PROXY_REQUIRED=false`, an interim opt-out for environments that have no proxy yet. The opt-out requires `EGRESS_DENY_CIDRS` to list the cluster and VPC ranges, because some deployments use public address space that the in-process check would otherwise allow; startup fails without it and logs a warning with it. `EGRESS_ALLOW_HOSTS` names in-cluster tool servers that bypass the IP check; outside a local `ENVIRONMENT` each entry must be `host:port`, so it opens one service and not every port on a host, and startup logs the list as a warning. `ENVIRONMENT` has no default, so an unset value never counts as local.
- The harness-service pods have a NetworkPolicy that allows egress to the egress proxy, Postgres, Redis, auth-service, platform-core, the APISIX base used for `LLM_BASE_URL`, Kafka and the OTEL collector, and nothing else. A direct route to a tenant URL, a cluster CIDR or the metadata address is therefore dropped even if the in-process check is bypassed. This replaces the earlier per-gateway-pod policy. Under the `EGRESS_PROXY_REQUIRED=false` opt-out there is no proxy to route through, so the interim policy instead allows TCP 443 to any address except the cluster, VPC, RFC 1918, link-local/metadata and CGNAT ranges (plus the internal services above); that keeps a second barrier until the proxy exists.
- Request body to upstream max 1 MB.

## 9. Metering and rate limits

Usage reaches `usage_events` through spans on Kafka topic `kafka-topic-otel-trace`, which `payperuse_consumer` prices and writes.

- **LLM tokens**: inference-service puts `ai4i.run_id`, `gen_ai.agent.id` and `ai4i.agent_version_id` on its `request`, `model` and `ai-inference` spans when `X-Auth-Type` is `run`. The consumer bills a run's LLM calls as the originating principal: runs carrying an `api_key_id` are billed like API-key traffic, and runs started by a JWT user are not billed, like that user's own requests. The row's `metadata` holds `{run_id, agent_id, agent_version_id}`; a run's token cost is the sum of its rows.
- **Tool calls**: tool-gateway emits one `tool-call` record per call that reached the upstream (`ok`, `UPSTREAM_ERROR`, `UPSTREAM_TIMEOUT`). An output that breaks the output schema (`OUTPUT_SCHEMA_MISMATCH`) reached the upstream and is billed. Calls rejected before the upstream (`TOOL_NOT_BOUND`, `TOOL_NOT_SHARED`, `TOOL_NOT_PUBLISHED`, `TOOL_CREDENTIAL_MISSING`, `TOOL_SUSPENDED`, `TOOL_MISCONFIGURED`, `AGENT_SUSPENDED`, `AGENT_VERSION_NOT_PUBLISHED`, `INVALID_ARGUMENTS`, `EGRESS_DENIED`, auth failures, 503) and review test calls are not billed. The row has inference type `tool_call` (unit `call`, seeded by migration `0ae54619e7b5`), `total_units=1` and `service_id` NULL, since `service_id` references `mm_services`. `metadata` holds `{run_id, agent_id, agent_version_id, tool_id, exposed_name, status, error_code}`. The price per call is the consumer setting `TOOL_CALL_UNIT_RATE` (default 0; product question Q3). A zero-priced call is still recorded and counted against quota.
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
2. An agent version cannot bind another tenant's tool unless it is published on a public server (404).
3. A run token for tenant A with a forged `agent_version_id` from tenant B is rejected by the gateway.
4. A tool upstream (test echo server) receives no header except the registered key of the calling tenant, and no `X-Tenant-ID`, JWT or API key. Another tenant's key is never used.
5. A changed upstream definition becomes a new draft version; agents pinned to the published version keep running it. A tool the server no longer lists has its agents refused at run start (`AGENT_TOOL_UNAVAILABLE`) and calls return `TOOL_NOT_PUBLISHED` until a refresh finds it again.
6. A registered URL resolving to 169.254.169.254, 10.0.0.0/8 or a cluster service is rejected at registration and at call time, including via redirect and DNS rebinding.
7. `max_steps`, `max_tool_calls`, wall clock and repeat limits each end a run with the matching code.
8. Run token totals reconcile with `usage_events` for the same `run_id`.
9. One trace tree per run is visible in OpenSearch `traces-*`.
10. A worker killed mid-run resumes from checkpoint; a started `write` tool step is not repeated.

## 12. Error codes

`AGENT_NOT_FOUND`, `AGENT_SUSPENDED`, `AGENT_VERSION_NOT_PUBLISHED`, `AGENT_TOOL_UNAVAILABLE`, `THREAD_BUSY`, `TOOL_NOT_BOUND`, `TOOL_NOT_SHARED`, `SKILL_NOT_FOUND`, `TOOL_NOT_PUBLISHED`, `TOOL_CREDENTIAL_MISSING`, `OUTPUT_SCHEMA_MISMATCH`, `TOOL_SUSPENDED`, `INVALID_ARGUMENTS`, `UPSTREAM_TIMEOUT`, `UPSTREAM_ERROR`, `EGRESS_DENIED`, `TOOL_RESULT_UNKNOWN`, `LIMIT_MAX_STEPS`, `LIMIT_MAX_TOOL_CALLS`, `LIMIT_TOKENS`, `LIMIT_REPEAT`, `RUN_EXPIRED`, `BUDGET_EXHAUSTED`, `MODEL_NOT_TOOL_CAPABLE`, `REGISTRY_UNAVAILABLE` (gateway HTTP 503), `TOOL_GATEWAY_UNAVAILABLE` (run failure after retries).

## 13. Delivery slices

| Slice | Content | Depends on |
|---|---|---|
| A. Registry | §5 tables, migrations, API, review, drift job, `mm_models` flags | — |
| B. Run identity | §7 run tokens, validate changes, run rate class | — |
| C. Tool gateway | §6.4, §8 | A, B |
| D. Agent runtime | §6.1–6.3, workers, SSE, checkpointer | A, B, C |
| E. Metering + traces | §9, §10, `tool_call` inference type | C, D |
| F. Isolation suite | §11 in CI | A–E |

## 14. Open product questions

1. Is a run started with a user JWT (no API key) billed to an application? If yes, does `POST /runs` require `application_id` for JWT callers?
2. Who reviews a public tool: its owner institution's tenant admin (as built), or the platform admin before other institutions can use it?
3. What is the PPU price of one `tool_call` (`TOOL_CALL_UNIT_RATE`)?
4. What is the per-run rate class (requests per window)?
5. What retention applies to thread checkpoints (message history), given DPDP erasure?
6. What is the first production use case and its tools? It decides which upstream type (MCP or OpenAPI) is built first.
