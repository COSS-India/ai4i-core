# Harness decoupling from platform-core

The harness owns everything about agents: the registry (tool servers, tools, credentials, agents, skills, bindings, audit) and the runtime (threads, runs, steps, events, checkpoints), in its own database, behind its own API. Running an agent needs only auth (identity, run tokens) and inference (metered model calls). Platform-core keeps model management, including which models can call tools.

Jira: AI4IDS-4001 (story AI4IDS-3943).

## 1. Dependencies removed

| Dependency | Where | Replaced by |
|---|---|---|
| `GET /internal/agents/{id}/resolved` on every run start and status re-check | harness `clients.py` → platform-core `routes/internal.py` | In-process call to `registry/services/resolve.py` |
| `GET /internal/agent-versions/{id}/tools/{name}` on every tool call (30 s cache); the response carries the credential secret in plain text | harness `gateway/services/registry_client.py` | In-process read through `registry/repositories` |
| Tool discovery: platform-core calls `POST {TOOL_GATEWAY_URL}/internal/v1/discover` | platform-core `services/agent_registry/tool_gateway_client.py` | In-process call to `gateway/services/discovery.py` |
| Registry tables in `ai4iplatform_core` (11 tables) | platform-core `models/agent_registry/` and Alembic `versions/ai4iplatform_core/` | Harness database, Alembic `versions/ai4iplatform_harness/` |
| Runtime tables `threads`, `runs`, `run_steps`, `run_events` created by platform-core's Alembic (`b8f2d1e3c4a5_create_agent_runtime_schema`) | `ai4iplatform_core`, schema `agent_runtime` | Harness database, Alembic `versions/ai4iplatform_harness/` |
| Tool credentials encrypted with `SERVICE_CREDENTIALS_ENCRYPTION_KEY`, the key that also decrypts LLM service tokens | platform-core `core/service_credentials_crypto.py` | Harness key `HARNESS_CREDENTIALS_ENCRYPTION_KEY`; credentials re-encrypted during the copy |
| Model tool capability read from platform-core's `mm_models` / `mm_services` tables at publish and run start | `publish_validation.py`, `agent_service.py`, `internal_service.py` | Platform-core internal API at publish; snapshot stored on the agent version (§4.2) |

The registry has no foreign key to any other platform-core table, and no platform-core feature outside the registry reads registry tables.

## 2. Dependencies kept

| Service | Used for | When |
|---|---|---|
| auth-service | Run-token mint and revoke; token validation in the tool gateway; agent revoke and unblock (`/internal/agents/{id}/revoke`), so a suspended or retired agent's run tokens stop validating | Run start, cancel, each tool call, agent suspend / retire / reactivate |
| inference (through the edge) | Chat completions; metering and billing happen there | Each LLM step |
| platform-core | Model capability (`supports_tools`, `supports_parallel_tool_calls`) | Agent version publish only; never on the run path |
| Redis, Kafka | Run queue and events; tool-call usage records | Runtime |

## 3. Ownership

| Data / API | Owner |
|---|---|
| Registry tables (11) and runtime tables (4) and LangGraph checkpoint tables | harness |
| `/api/v1/tool-servers`, `/tools`, `/tool-versions`, `/tool-credentials`, `/agents`, `/skills` (33 endpoints) | harness |
| `PATCH /api/v1/models/{id}/tool-capability` and the `supports_tools` / `supports_parallel_tool_calls` columns | platform-core (model management) |
| Permission entries in `api_permissions.json` | auth-service (paths unchanged) |

Registry tables: `tool_credentials`, `tool_servers`, `tools`, `tool_versions`, `agents`, `agent_versions`, `agent_tool_bindings`, `skills`, `skill_versions`, `agent_skill_bindings`, `registry_audit`.

## 4. Interfaces

### 4.1 Public API
Paths, request and response bodies, error codes and permissions stay the same. APISIX routes for the 33 endpoints point at the harness instead of platform-core, and so does the UI's own API proxy (`frontend/simple-ui/src/pages/api/v1/[...proxy].ts`). The UI pages do not change.

### 4.2 Model capability
- Platform-core adds `GET /internal/model-services/{service_id}/capability` → `{service_id, published, supports_tools, supports_parallel_tool_calls}`, service-token authenticated. The existing `GET /internal/services/{service_id}` is not used: it returns the unmasked service record, LLM credentials included, for inference-service.
- The harness calls it when an agent version is published and rejects the publish with the existing codes: `MODEL_SERVICE_NOT_FOUND`, `MODEL_SERVICE_NOT_PUBLISHED`, `MODEL_NOT_TOOL_CAPABLE`, `MODEL_NOT_PARALLEL_TOOL_CAPABLE`.
- `agent_versions` gains `supports_tools` and `supports_parallel_tool_calls`, written at publish. Run start reads them from the version (published or deprecated); no call to platform-core.
- A capability change in model management applies to an agent at its next published version.
- Platform-core unavailable: publish fails with `UPSTREAM_ERROR`; runs are unaffected.

### 4.3 Internal endpoints
- Removed from platform-core: `/internal/agents/{id}/resolved`, `/internal/agent-versions/{id}/tools/{name}` and the registry part of `routes/internal.py`.
- The harness calls only internal endpoints that require the service token (`X-Internal-Service-Token`): auth-service run tokens and agent revoke / unblock, and the platform-core capability endpoint.

## 5. Security
- Each service has its own database user with rights on its own database only. The harness user cannot read `ai4iplatform_core` or `ai4iplatform_auth`.
- Tool credentials: AES-256-GCM with context `tool_credential`, key `HARNESS_CREDENTIALS_ENCRYPTION_KEY` (32 bytes, base64). The harness never holds `SERVICE_CREDENTIALS_ENCRYPTION_KEY`.
- A tool credential's secret is decrypted inside the harness at call time and never crosses the network.
- The data copy (§8) runs as an operations user with read on `ai4iplatform_core` and write on `ai4iplatform_harness`; neither service's runtime user holds both.
- Sharing rules are unchanged (`discovery.md`, PR #2003): private by default, owner-only writes, no credential used for another institution.

## 6. Code layout (harness-service)

```
services/harness-service/
├── app/
│   ├── main.py                   startup: database, checkpointer, worker, routers
│   ├── core/                     config, errors, identity, tracing, crypto (harness key)
│   ├── registry/                 from platform-core agent_registry
│   │   ├── routes/               tools.py  agents.py  skills.py
│   │   ├── services/             tool_service  agent_service  skill_service  resolve
│   │   │                         publish_validation  scope  sharing  listing
│   │   │                         drift  drift_check  hashing  skill_parser  model_capability
│   │   │                         auth_client (agent revoke / unblock)
│   │   ├── repositories/         tool  agent  skill  audit  visibility  version_status  errors
│   │   ├── models/               tool  agent  skill
│   │   └── schemas/              tool  agent  skill  sharing
│   ├── agent/                    LangGraph graph, state, context, routing, nodes, prompts
│   ├── runtime/                  worker, executor, run_ops, limits, sse
│   ├── gateway/                  tool-call execution, MCP and OpenAPI clients, egress, usage
│   ├── a2a/                      agent card and A2A endpoint
│   ├── repositories/runs.py      threads, runs, steps, events
│   ├── routes/                   runs, threads, health
│   └── clients.py                auth (run tokens), inference (chat), platform-core (capability, publish only)
└── tests/
    ├── registry/                 from platform-core registry tests
    ├── gateway/
    └── test_*.py
```

Deleted from platform-core: `routes/{agent,tool,skill}_registry.py` (except the tool-capability endpoint, which moves to model management), `{models,schemas,services,repositories}/agent_registry/`, the registry part of `routes/internal.py`. Deleted from the harness: `gateway/services/registry_client.py`, `clients.resolve_agent`, `CORE_DB_NAME`. `PLATFORM_CORE_URL` remains, used only by the capability call at publish.

## 7. Database
- New database `ai4iplatform_harness` (setting `HARNESS_DB_NAME`; `HARNESS_DB_USER`, `HARNESS_DB_PASSWORD`, `HARNESS_DB_HOST`, `HARNESS_DB_PORT`, each falling back to `POSTGRES_*`). Registry tables in schema `public`, runtime and checkpoint tables in schema `agent_runtime`, as in `ai4iplatform_core`.
- Migrations live in `infrastructure/databases/migrations/postgres/alembic/versions/ai4iplatform_harness/` and run through `scripts/migrate.sh`, which gets `ai4iplatform_harness` added to its database list next to `ai4iplatform_auth` and `ai4iplatform_core`.
- The first revision (`66c0340749b5`) creates the 15 tables, their enum types, the two immutability trigger functions and the five triggers exactly as the registry and runtime revisions of `ai4iplatform_core` leave them (`a9e1c0d2b3f4`, `b8f2d1e3c4a5`, `d7a3c9e5b1f8`, `54d7fcf3a374`). None of them seeds data. Later changes are new revisions: registry visibility (`f3b8a1c6d2e7`, PR #2003) is the next harness revision once #2003 merges.
- `a9e1c0d2b3f4` also adds `supports_tools`, `supports_parallel_tool_calls` and `tool_call_parser` to `mm_models`; those columns are model management's and stay in `ai4iplatform_core`.
- LangGraph checkpoint tables are created by `AsyncPostgresSaver.setup()` in the harness database.

## 8. Cutover
One release, one maintenance window. The new harness version starts only after the copy, so no run ever reads an empty registry. Platform-core's data is left untouched until the contract step.

| Step | Action | Check |
|---|---|---|
| 1. Prepare | Empty `ai4iplatform_harness` created and migrated; platform-core with the capability endpoint deployed. The running harness and all routes are unchanged | Migrations at head; capability endpoint answers |
| 2. Freeze | APISIX answers 503 on registry writes, `POST /api/v1/runs` and `POST /api/v1/a2a/{agent_id}`; wait for queued and running runs to finish (at most `max_wall_clock_s`, 600 s) | `runs` has no `queued`/`running` rows |
| 3. Copy | Copy the 15 tables and the checkpoint tables from `ai4iplatform_core` to `ai4iplatform_harness`; re-encrypt `tool_credentials.secret_enc` with the harness key; fill the capability snapshot on published and deprecated agent versions | Row counts equal per table; id sets equal; every credential decrypts with the harness key; every runnable version has its snapshot |
| 4. Deploy and smoke | New harness version on `ai4iplatform_harness` with the in-process registry; calls go to the harness directly, the freeze stays on | List and open a tool, agent and skill; publish a version; run an agent with a tool call; continue an existing thread |
| 5. Open | APISIX routes for the 33 endpoints → harness (locally, `specs/agentic-framework/e2e/edge_proxy.py`); freeze lifted | The same smoke through APISIX |
| 6. Contract (next release) | A new `ai4iplatform_core` revision (`10b2c584ae92`) drops the registry tables and schema `agent_runtime`, only when they are empty or marked as moved by the copy; the platform-core code and settings are deleted | Fresh install and upgrade both pass |

Rollback up to step 4: previous harness version on `ai4iplatform_core`, freeze lifted; platform-core's data is unchanged. After step 5, writes made through the harness are not carried back to platform-core.

## 9. Done when
- A fresh install and an upgrade of an existing database both work on local, dev and staging, with no data lost (row counts and ids match).
- The harness starts and runs agents with platform-core stopped.
- The harness database user has no rights on `ai4iplatform_core` or `ai4iplatform_auth`.
- Registry, harness, API e2e and UI e2e suites pass against the harness-served API.
- Crash-resume e2e passes (read retried once, write not repeated).
- `CORE_DB_NAME` and `SERVICE_CREDENTIALS_ENCRYPTION_KEY` are absent from the harness configuration; `PLATFORM_CORE_URL` is read only by the capability call.

## 10. Work breakdown

| PR | Content |
|---|---|
| 1 | Platform-core: capability endpoint (§4.2) |
| 2 | Database: `ai4iplatform_harness` in the migration registry, `migrate.sh`, `alembic.ini`, the Postgres init script and local setup; its first revision |
| 3 | Harness: database settings and harness key, registry module (code and tests moved, test database fixtures for the harness database), capability snapshot, in-process resolve, discovery and binding reads; the UI API proxy's routes |
| 4 | Ops: copy and re-encrypt script with verification, APISIX route change, runbook |
| 5 | Contract: new `ai4iplatform_core` revision dropping the old tables; old code and settings removed |

PR 3 starts after the open registry and harness PRs (#1985, #2003, #2004) merge.

## 11. Out of scope
- Data retention for runs, events and checkpoints.
- Service-token check on auth-service's pay-per-use and tenant-plan `/internal` endpoints (not called by the harness).
- Platform-core reading auth tables (tenant and application decoupling).

## 12. Decisions to confirm
1. The registry API moves with the tables (§3).
2. Skills, tool credentials and the audit log move with tools and agents (§3).
3. The harness gets its own database `ai4iplatform_harness` (§7).
4. Running an agent depends only on auth and inference; platform-core only at publish (§2).
5. Model capability is a snapshot taken at publish (§4.2). The current code reads the model's `supports_parallel_tool_calls` at each run start, so a capability change reaches running agents only at their next published version.
6. Cutover with a short write and run freeze, not a zero-downtime copy (§8).
7. `PLATFORM_CORE_URL` stays in the harness for the publish-time capability call (§4.2).
