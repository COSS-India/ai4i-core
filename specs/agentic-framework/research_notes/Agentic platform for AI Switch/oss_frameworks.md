# Open-source agent frameworks and agent platforms: source-grounded comparison (as of 2026-12-12)

Method: GitHub API metadata (license, latest release, push date), direct reads of source files and migrations in each repo, PyPI metadata, and the official docs. The repo facts were collected on 2026-12-12. Where a claim relies on earlier knowledge and was not re-checked in this pass, it is listed under Inferences or Gaps, not under Cited Findings.

## Landscape snapshot: maturity, license, and 2026 status changes

### Takeaway
Three things changed in 2026, and an older comparison would miss all of them. Llama Stack was renamed **OGX** (ogx-ai/ogx), an OpenAI-compatible agentic API server. **Flowise was archived** on 2026-08-13 and reached EOL on 2026-08-31. **Letta's V1 Python API server was retired** in favour of `letta-ai/letta-code` (TypeScript). The SDK-style frameworks (LangGraph, OpenAI Agents SDK, ADK, MAF, Pydantic AI, CrewAI) are MIT or Apache-2.0. The licence restrictions sit in server and platform components: the LangGraph Agent Server is Elastic-2.0 and needs a licence key, Dify uses a modified Apache licence that forbids multi-tenant use, Open WebUI has a branding clause, Restate is BSL, and Inngest is SSPL.

### Cited Findings
- LangGraph: MIT, ~46.2k stars, latest release 1.3.3 (2026-12-12) — [repo](https://github.com/langchain-ai/langgraph)
- `langgraph-api` (the Agent Server runtime) is published on PyPI as **Elastic-2.0**, version 0.20.2. `langgraph-cli` is MIT — [PyPI langgraph-api](https://pypi.org/project/langgraph-api/), [PyPI langgraph-cli](https://pypi.org/project/langgraph-cli/)
- OpenAI Agents SDK: MIT, ~31.2k stars, v0.27.0 (2026-12-09), still pre-1.0 — [repo](https://github.com/openai/openai-agents-python)
- Google ADK: Apache-2.0, ~22.6k stars, v2.16.1 (2026-12-09) — [repo](https://github.com/google/adk-python)
- Microsoft Agent Framework (MAF): MIT, python-1.27.0 (2026-12-08). It covers Python and .NET, with Go in a separate repo (`microsoft/agent-framework-go`). The repo has ~2.7k forks. The GitHub API reported only 300 stars, which looks inconsistent with that fork count, so the star figure is unreliable — [repo README](https://github.com/microsoft/agent-framework)
- CrewAI: MIT, ~61.8k stars, 1.15.52 (2026-12-11) — [repo](https://github.com/crewAIInc/crewAI)
- Llama Stack is now **OGX**: "Llama Stack is now OGX. The name changed, and so did the mission — model-agnostic, multi-SDK, production-grade." The repo describes it as an "Open-source agentic API server … OpenAI-compatible. Any model, any infrastructure". MIT, v2.0.0 (2026-11-26). `github.com/meta-llama/llama-stack` and `llamastack/llama-stack` both redirect to `ogx-ai/ogx` — [ogx README](https://github.com/ogx-ai/ogx), [announcement](https://ogx-ai.github.io/blog/from-llama-stack-to-ogx)
- Letta: "The current source code lives in `letta-ai/letta-code`". "The `archive` branch contains the retired Letta V1 API server … active projects should use the current source". The last release of `letta-ai/letta` was 0.16.8 (2026-05-14). `letta-code` is Apache-2.0 TypeScript with ~4k stars — [letta README](https://github.com/letta-ai/letta), [letta-code](https://github.com/letta-ai/letta-code)
- Pydantic AI: MIT, ~21.7k stars, v2.81.0 (2026-12-11) — [repo](https://github.com/pydantic/pydantic-ai)
- Dify: ~163k stars, 1.21.0 (2026-12-11). The licence is a "modified version of the Apache License 2.0". It says: "you may not use the Dify source code to operate a multi-tenant environment" without written authorisation, where "one tenant corresponds to one workspace". It also forbids removing the logo from the frontend, and it lets the producer "adjust the open-source agreement to be more strict" — [Dify LICENSE](https://github.com/langgenius/dify/blob/main/LICENSE)
- Open WebUI: ~161k stars, v0.14.0 (2026-12-07). It uses a custom BSD-style "Open WebUI License". That licence forbids altering or removing "Open WebUI" branding unless the deployment has 50 or fewer end users in a rolling 30 days, has written permission, or holds an enterprise licence. Contributors sign a CLA — [Open WebUI LICENSE](https://github.com/open-webui/open-webui/blob/main/LICENSE)
- Flowise: archived. The announcement reads: "July 29, 2026 — Announcement & Code Freeze … August 13, 2026 — Repository Archival … August 31, 2026 — End of Life". It names the reason as a shift toward coding agents, saying "the typical rigid workflow low-code approach quickly hits the limit". The code is Apache-2.0 except `packages/server/src/enterprise` — [Future of Flowise discussion #6727](https://github.com/FlowiseAI/Flowise/discussions/6727), [Flowise LICENSE](https://github.com/FlowiseAI/Flowise/blob/main/LICENSE.md)
- Langflow: MIT, ~157k stars, v1.14.0 (2026-12-08) — [repo](https://github.com/langflow-ai/langflow)
- kagent: Apache-2.0, v1.0.2 (2026-12-11), Kubernetes-native — [repo](https://github.com/kagent-dev/kagent)
- Temporal Python SDK: MIT, 1.38.0. DBOS Transact (Python): MIT, 3.7.0 — [temporalio/sdk-python](https://github.com/temporalio/sdk-python), [dbos-transact-py](https://github.com/dbos-inc/dbos-transact-py)
- Restate server: **Business Source License 1.1**. It forbids a "Public Restate Platform Service", meaning a managed service that lets third parties register their own deployments. Internal platforms and production use that invokes your own services are explicitly allowed — [Restate LICENSE](https://github.com/restatedev/restate/blob/main/LICENSE)
- Inngest server: **Server Side Public License v1** with an "Apache 2.0 Future License" — [Inngest LICENSE](https://github.com/inngest/inngest/blob/main/LICENSE.md)

### Inferences
- For a multi-tenant sovereign platform, **embedding Dify is licence-blocked**. AI Switch runs multiple tenants, which is the exact case Dify's licence forbids without a commercial licence.
- Do not adopt Flowise: it is archived. Treat Letta V1 as a dead Python server API. Anything new from Letta comes from a TypeScript codebase, which does not fit a Python/FastAPI stack.
- Restate's BSL probably permits AI Switch's internal use, because tenants do not register their own Restate service deployments. This needs a legal read if tenants could ever submit their own code. Inngest's SSPL is a risk if AI Switch offers Inngest functionality as a service.

### Gaps
- I did not obtain a reliable MAF star count; the API returned 300.
- Whether ADK and CrewAI declare a licence in their PyPI metadata: the PyPI licence field was empty for crewai, agent-framework and google-adk. The repos declare MIT, MIT and Apache-2.0 respectively.

## Which can run fully self-hosted with OpenAI-compatible vLLM and parallel tool calls?

### Takeaway
All the SDK-style frameworks can target a self-hosted OpenAI-compatible `/chat/completions` endpoint. The OpenAI Agents SDK supports it directly through `OpenAIChatCompletionsModel(openai_client=AsyncOpenAI(base_url=...))`. Two caveats apply to it: hosted-tool and Responses-only features are unavailable on Chat Completions, and tracing must be redirected because it otherwise exports to OpenAI. The LangGraph *library* is fully self-hostable. The LangGraph *Agent Server* is not truly sovereign: it needs a licence key and phones home to `beacon.langchain.com` unless you run it air-gapped.

### Cited Findings
- **OpenAI Agents SDK:**
  - For providers with an OpenAI-compatible endpoint, use `set_default_openai_client` or `OpenAIChatCompletionsModel(model=..., openai_client=AsyncOpenAI(base_url=...))` — [docs/models/index.md](https://github.com/openai/openai-agents-python/blob/main/docs/models/index.md)
  - The docs use Chat Completions in these examples "because many LLM providers still do not support the Responses API" — same source.
  - Without a platform.openai.com key, the docs "recommend disabling tracing via `set_tracing_disabled()`, or setting up a different tracing processor" — same source.
  - Some features "are rejected on Chat Completions models and on non-Responses backends", including deferred-loading tool search and programmatic tool calling. The docs advise "a single model shape for each workflow" — same source.
  - The repo ships LiteLLM and any-llm adapters in `src/agents/extensions/models/` — [repo tree](https://github.com/openai/openai-agents-python/tree/main/src/agents/extensions/models)
- **LangGraph Agent Server (standalone):**
  - Requires `LANGGRAPH_CLOUD_LICENSE_KEY` ("LangSmith license key … used to authenticate ONCE at server start up") and `LANGSMITH_API_KEY`.
  - Requires egress to `https://beacon.langchain.com`, which is "required for license verification and usage reporting", unless you run air-gapped.
  - Postgres and Redis are both required.
  - "The server doesn't authenticate requests by default."
  - Source: [LangChain docs: standalone server](https://docs.langchain.com/langsmith/deploy-standalone-server)
- Self-hosted LangSmith is "an add-on to the Enterprise plan" — [LangChain docs: self-hosted](https://docs.langchain.com/langsmith/self-hosted)
- **MAF** ships provider packages for `openai`, `ollama`, `nvidia`, `mistral`, `gemini`, `bedrock`, `anthropic` and `foundry_local`, alongside the Azure and Foundry packages — [python/packages tree](https://github.com/microsoft/agent-framework/tree/main/python/packages)
- **OGX** is positioned as "a drop-in replacement for the OpenAI API that you can run anywhere", with pluggable inference providers. It has inline Responses and Conversations implementations under `src/ogx/providers/inline/responses/` and `src/ogx/core/conversations/` — [ogx README](https://github.com/ogx-ai/ogx), [ogx tree](https://github.com/ogx-ai/ogx/tree/main/src/ogx)

### Inferences
- **Parallel tool calls** are a property of the model plus vLLM's tool parser, not of the framework. The frameworks only differ in whether they execute the returned `tool_calls[]` concurrently.
  - Earlier knowledge, not re-verified in this pass: the OpenAI Agents SDK exposes `ModelSettings(parallel_tool_calls=...)` and runs function tools concurrently. The LangGraph `ToolNode` runs multiple tool calls concurrently. Pydantic AI and ADK also execute parallel calls.
  - AI Switch should still verify vLLM's `--tool-call-parser` for its chosen model, because that is the usual failure point.
- The OpenAI Agents SDK with vLLM Chat Completions is a viable POC path, but it loses Responses-only features. If AI Switch's proxy later exposes `/v1/responses` (vLLM and OGX both implement it), more SDK features open up.
- The LangGraph Agent Server's licence-key and beacon requirement conflicts with a "sovereign" positioning. The OSS library plus a platform-owned API layer avoids it.

### Gaps
- I did not confirm in this pass the exact current `parallel_tool_calls` handling in each framework's Chat Completions adapter.
- I did not confirm whether a free or dev tier of the standalone Agent Server allows production self-hosting; the docs pages do not state tiers.

## Execution model, multi-agent, HITL, durable execution and checkpointing per framework

### Takeaway
- **LangGraph** has the most mature built-in durable checkpointing in OSS: a Postgres saver with versioned SQL migrations, `interrupt()`/`Command` HITL, and a `Durability` mode.
- **OpenAI Agents SDK** persists conversation history in Sessions and persists pause/resume as a versioned JSON `RunState`. It relies on Temporal for real durability.
- **MAF** has graph workflows with a `CheckpointStorage` protocol and stable declarative YAML *workflows*; its declarative *agents* are experimental.
- **Pydantic AI** delegates durability to Temporal, DBOS, Prefect or Hatchet.
- **ADK** persists sessions and events via SQLAlchemy and has a YAML `AgentConfig` JSON schema.

### Cited Findings
- **LangGraph:**
  - `types.py` defines `Durability = Literal["sync", "async", "exit"]`, `RetryPolicy`, `CachePolicy`, `Interrupt`, `Send` (for map-reduce fan-out) and `Command`.
  - `interrupt(value, *, response_schema=...)` provides HITL with an optional typed response schema.
  - Source: [libs/langgraph/langgraph/types.py](https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/types.py)
- **OpenAI Agents SDK:**
  - "`RunState` is the durable SDK pause/resume boundary". It serialises a versioned JSON (`CURRENT_SCHEMA_VERSION`, `SUPPORTED_SCHEMA_VERSIONS`) that includes approvals, interruptions, tool outputs, sandbox state and trace state.
  - "Older SDKs intentionally reject newer or unsupported versions" — [.agents/references/runstate-schema.md](https://github.com/openai/openai-agents-python/blob/main/.agents/references/runstate-schema.md)
  - Session backends include SQLAlchemy, SQLite, advanced SQLite, Redis, MongoDB, Dapr and an encrypting wrapper — [src/agents/extensions/memory](https://github.com/openai/openai-agents-python/tree/main/src/agents/extensions/memory)
  - The SDK also ships sandbox integrations (E2B, Modal, Daytona, Cloudflare, Vercel, Blaxel) — [src/agents/extensions/sandbox](https://github.com/openai/openai-agents-python/tree/main/src/agents/extensions/sandbox)
- **OpenAI Agents SDK + Temporal:** "The OpenAI Agents integration has moved to the independently versioned" package `temporalio-openai-agents` (import `from temporalio.openai_agents import OpenAIAgentsPlugin`). That package is MIT, v2.0.0, and lives in `temporalio/ai-integrations` — [migration README](https://github.com/temporalio/sdk-python/blob/main/temporalio/contrib/openai_agents/README.md), [PyPI temporalio-openai-agents](https://pypi.org/project/temporalio-openai-agents/), [docs](https://docs.temporal.io/develop/python/integrations/openai-agents)
- **MAF:**
  - The workflow engine defines `WorkflowCheckpoint` and a `CheckpointStorage` protocol (`save`, `load`, `list_checkpoints`, `list_checkpoint_ids`), with `InMemoryCheckpointStorage` and `FileCheckpointStorage` implementations — [_checkpoint.py](https://github.com/microsoft/agent-framework/blob/main/python/packages/core/agent_framework/_workflows/_checkpoint.py)
  - Cosmos DB checkpoint storage exists. The `postgres` package contains only a vector store, so there is no Postgres checkpoint store — [azure-cosmos _checkpoint_storage.py](https://github.com/microsoft/agent-framework/blob/main/python/packages/azure-cosmos/agent_framework_azure_cosmos/_checkpoint_storage.py), [postgres package](https://github.com/microsoft/agent-framework/tree/main/python/packages/postgres)
  - The samples cover checkpoint plus HITL, resume, sub-workflow checkpointing and workflow-as-agent — [samples/03-workflows/checkpoint](https://github.com/microsoft/agent-framework/tree/main/python/samples/03-workflows/checkpoint)
  - The README lists sequential, concurrent, handoff and group-collaboration graph patterns, with durability and HITL — [README](https://github.com/microsoft/agent-framework)
  - Packages exist for `orchestrations`, `hosting-a2a`, `hosting-mcp`, `hosting-responses`, `a2a`, `ag-ui`, `redis`, `mem0` and `devui` — [packages tree](https://github.com/microsoft/agent-framework/tree/main/python/packages)
- **MAF declarative:**
  - "Declarative workflows (`WorkflowFactory`, …) are **stable**." "Declarative agents (`AgentFactory` and the YAML agent loading/parsing path …) are **experimental** and may change or be removed".
  - Power Fx expressions do not work on Python 3.14 and 3.15.
  - Source: [declarative README](https://github.com/microsoft/agent-framework/blob/main/python/packages/declarative/README.md)
- **Pydantic AI:** durable-execution backends exist for `temporal`, `dbos`, `prefect` and `hatchet` — [durable_exec](https://github.com/pydantic/pydantic-ai/tree/main/pydantic_ai_slim/pydantic_ai/durable_exec)
- **Google ADK:**
  - YAML agent config is validated by a generated JSON schema, `src/google/adk/agents/config_schemas/AgentConfig.json`. The sample YAML uses `name`, `agent_class`, `description` and custom fields — [AgentConfig.json](https://github.com/google/adk-python/blob/main/src/google/adk/agents/config_schemas/AgentConfig.json), [sample root_agent.yaml](https://github.com/google/adk-python/blob/main/contributing/samples/config/core_custom_agent_config/root_agent.yaml)
  - ADK has first-class A2A: `a2a/agent/_remote_a2a_agent.py`, an `a2a/executor/a2a_agent_executor.py`, and an `agent_card_builder.py` — [src/google/adk/a2a](https://github.com/google/adk-python/tree/main/src/google/adk/a2a)
  - Session services: in-memory, SQLite, Database (SQLAlchemy) and Vertex AI, plus a migration runner — [src/google/adk/sessions](https://github.com/google/adk-python/tree/main/src/google/adk/sessions)
- **kagent** defines Kubernetes CRDs in `go/api/v1alpha3/`: `Agent`, `AgentTemplate`, `ModelConfig`, `ModelProviderConfig`, `RemoteMCPServer`, `Runtime`, `Harness`, `SandboxTemplate`, `Workspace` and `EgressPolicy` — [go/api/v1alpha3](https://github.com/kagent-dev/kagent/tree/main/go/api/v1alpha3)

### Inferences
- When you need a **checkpointer**: graph state must survive restarts and resume at a node, typically for HITL pauses of minutes to days. LangGraph's Postgres saver covers that, and so does MAF with a custom `CheckpointStorage` against Postgres.
- When you need a **durable-execution engine** (Temporal, DBOS):
  - long multi-step runs with non-idempotent side-effecting tools;
  - retries with exactly-once activity semantics;
  - timers and scheduled runs;
  - cross-service sagas.
- DBOS is Postgres-only and library-embedded, with no extra server. It fits AI Switch's existing Postgres better than Temporal, which needs a cluster. This rests on DBOS's known design and was not re-fetched here.
- MAF would need AI Switch to write its own Postgres `CheckpointStorage`.
- The following facts come from earlier knowledge and were not re-verified in this pass:
  - OpenAI Agents SDK: input/output guardrails and tripwires; handoffs; `Agent.as_tool()`; MCP (stdio, SSE, streamable HTTP).
  - LangGraph: supervisor and swarm libraries (`langgraph-supervisor`, `langgraph-swarm`).
  - CrewAI: Crews (role-based) plus Flows (event-driven), with YAML `agents.yaml`/`tasks.yaml`.
  - ADK: `adk eval`.

### Gaps
- CrewAI and Letta internals (CrewAI memory storage, Letta tool sandbox and `.af` agent-file format) were not inspected. Letta's Python server is archived, so its V1 schema is of historical value only.
- OGX's agent/Responses persistence schema (kvstore/sqlstore tables) and whether the old Llama Stack "Agents API" with tool groups still exists in OGX 2.0: only `providers/remote/agents` and the inline Responses provider were seen.
- Restate and Inngest agent-specific integrations were not inspected beyond their licences.

## What is each one's persisted data model for agent/assistant/tool/thread/run?

### Takeaway
- None of the OSS *libraries* persists an "agent definition" or a "tool registry". They persist conversation/state only:
  - LangGraph checkpoints: `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`.
  - OpenAI Agents SDK: `agent_sessions` and `agent_messages`.
  - ADK: `sessions`, `events`, `app_states`, `user_states`.
- The assistants/threads/runs model exists only in the **Elastic-licensed LangGraph Agent Server**, and in platforms such as Dify, whose tables are tenant-scoped.
- This supports a **platform-owned registry** (agents, tools, versions, tenant scoping) on top of an embedded library runtime.

### Cited Findings
- **LangGraph Postgres checkpointer:**
  - The migrations are an in-code list (`MIGRATIONS`, position = version) tracked in a `checkpoint_migrations(v)` table.
  - `checkpoints(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint JSONB, metadata JSONB)`, PK `(thread_id, checkpoint_ns, checkpoint_id)`.
  - `checkpoint_blobs(thread_id, checkpoint_ns, channel, version, type, blob BYTEA)`.
  - `checkpoint_writes(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, blob)`.
  - There is no tenant column; isolation is via `thread_id` and the metadata.
  - Source: [checkpoint-postgres base.py](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)
- **LangGraph Agent Server:** Postgres stores "assistants, threads, runs, persist thread state and long term memory, and … the state of the background task queue". Redis is "a pub-sub broker to enable streaming real time output from background runs" — [standalone server docs](https://docs.langchain.com/langsmith/deploy-standalone-server)
- **OpenAI Agents SDK SQLAlchemySession:**
  - `agent_sessions(session_id PK, created_at, updated_at)`.
  - `agent_messages(id autoincrement, session_id FK ON DELETE CASCADE, message_data TEXT, created_at)`, indexed on `session_id`.
  - Both table names are overridable.
  - Source: [sqlalchemy_session.py](https://github.com/openai/openai-agents-python/blob/main/src/agents/extensions/memory/sqlalchemy_session.py)
- **ADK DatabaseSessionService (schema v1):**
  - `sessions(app_name, user_id, id, state JSON, create_time, update_time)`.
  - `events(id, app_name, user_id, session_id, invocation_id, timestamp, event_data JSON)`.
  - `app_states(app_name, state)`, `user_states(app_name, user_id, state)`, and `adk_internal_metadata(key, value)`.
  - Source: [sessions/schemas/v1.py](https://github.com/google/adk-python/blob/main/src/google/adk/sessions/schemas/v1.py)
- **MAF:** the persisted unit is `WorkflowCheckpoint`, listed per `workflow_name` through the `CheckpointStorage` protocol — [_checkpoint.py](https://github.com/microsoft/agent-framework/blob/main/python/packages/core/agent_framework/_workflows/_checkpoint.py)
- **Dify:**
  - Every tool table carries `tenant_id` with tenant-scoped unique constraints: `tool_builtin_providers` (unique tenant_id, provider, name), `tool_api_providers` (unique name, tenant_id), `tool_workflow_providers` (unique tenant_id, app_id), and `tool_mcp_providers` (unique tenant_id + server_url_hash, + name, + server_identifier).
  - Other tool tables: `tool_oauth_system_clients`, `tool_oauth_tenant_clients`, `tool_label_bindings`, `tool_model_invokes`, `tool_conversation_variables`, `tool_files`.
  - Source: [api/models/tools.py](https://github.com/langgenius/dify/blob/main/api/models/tools.py)
- **Dify app/runtime tables:** `apps`, `app_model_configs`, `conversations`, `messages`, `message_agent_thoughts`, `message_chains`, `end_users`, `app_mcp_servers`, `api_tokens` and `sites`. Workflow tables: `workflows`, `workflow_runs`, `workflow_node_executions`, `workflow_conversation_variables` and `workflow_draft_variables` — [api/models/model.py](https://github.com/langgenius/dify/blob/main/api/models/model.py), [api/models/workflow.py](https://github.com/langgenius/dify/blob/main/api/models/workflow.py)
- **kagent** persists agents, models, MCP servers and sandboxes as Kubernetes CRDs (see above), not as SQL tables — [go/api/v1alpha3](https://github.com/kagent-dev/kagent/tree/main/go/api/v1alpha3)

### Inferences
- The Dify tool model is a good reference design for AI Switch's tool registry:
  - separate provider types (builtin, OpenAPI, workflow-as-tool, MCP), each tenant-scoped;
  - tenant-level OAuth client config;
  - MCP dedup by `server_url_hash`.
  - Copy the *shape*, not the code, because of the licence.
- The LangGraph checkpoint tables have no tenant column. AI Switch must encode the tenant in `thread_id` (for example `tenant:{id}:thread:{uuid}`) or put a platform `threads` table with `tenant_id` in front of them. The same applies to OpenAI Agents SDK `session_id` and ADK `app_name` / `user_id`.
- The ADK `app_states` and `user_states` split maps naturally onto tenant- and user-scoped memory.

### Gaps
- I did not inspect the Agent Server's `assistants`/`threads`/`runs`/`crons`/`store` table definitions: the code is in the closed-source or ELv2 `langgraph-api` package, not the OSS repo.
- I did not inspect the Open WebUI `tool`/`function` tables or Langflow `flow` tables.
- I did not inspect the OGX sqlstore schema for responses and conversations.

## Which is best as an embedded runtime under a platform-owned registry, and which lock you in?

### Takeaway
- **Best embedded runtimes:**
  - **LangGraph OSS library** with `checkpoint-postgres`: MIT, the strongest checkpointer and HITL, and graph patterns that match the existing POC.
  - **OpenAI Agents SDK** with SQLAlchemy sessions, plus `temporalio-openai-agents` or DBOS when durability matters: MIT, the simplest agent loop, handoffs and guardrails.
  - Pydantic AI is a strong typed alternative with pluggable durable engines.
- **Lock-in or licence risk:**
  - LangGraph Agent Server: ELv2, licence key and beacon.
  - Dify: multi-tenant ban.
  - Open WebUI: branding clause, plus server-side Python tools by design.
  - Restate (BSL) and Inngest (SSPL).
  - Flowise: archived.
  - Letta: the server moved to TypeScript.
  - MAF declarative agents (experimental) and MAF's Azure-leaning storage backends.

### Cited Findings
- The Agent Server needs a licence key, beacon egress and an Enterprise context for self-hosting — [standalone docs](https://docs.langchain.com/langsmith/deploy-standalone-server), [self-hosted docs](https://docs.langchain.com/langsmith/self-hosted); `langgraph-api` is Elastic-2.0 — [PyPI](https://pypi.org/project/langgraph-api/)
- **Open WebUI tools are server-side Python by design.** For CVE-2026-0766 (ZDI-26-032, command injection via `load_tool_module_by_id`), the vendor closed reports involving Tools and Functions as intended behaviour: tools "execute Python code on the server by design", and admins granting `workspace.tools` should review the security docs. CVE-2026-0765 (frontmatter pip install of dependencies) was likewise rejected as documented behaviour — [Open WebUI vendor disposition CVE-2026-0766](https://docs.openwebui.com/security/vendor-dispositions/cve-2026-0766/), [ZDI-26-032](https://zerodayinitiative.com/advisories/ZDI-26-032)
- Real access-control bugs were fixed in Open WebUI around these features:
  - CVE-2026-45395 (a denied user could replace tool Python content; fixed in 0.9.5) — [Tenable](https://www.tenable.com/cve/CVE-2026-45395)
  - CVE-2026-45672 (`/api/v1/utils/code/execute` ran code even with `ENABLE_CODE_EXECUTION=false`; fixed in 0.8.12) — [OSV](https://osv.dev/vulnerability/CVE-2026-45672)
  - CVE-2026-59216 (cross-user tool and code-interpreter execution via an unvalidated Socket.IO `session_id`) — [GitLab advisory](https://advisories.gitlab.com/pypi/open-webui/CVE-2026-59216/)
  - CVE-2025-64496 (Direct Connections chain to RCE; fixed in 0.6.35) — [TechRadar](https://www.techradar.com/pro/security/this-webui-vulnerability-allows-remote-code-execution-heres-how-to-stay-safe)
- The OpenAI Agents SDK's tracing defaults to OpenAI export, so it must be disabled or replaced for sovereign deployments — [docs/models/index.md](https://github.com/openai/openai-agents-python/blob/main/docs/models/index.md)
- The OpenAI Agents SDK's `RunState` JSON is versioned, and older SDKs reject newer snapshots. Rolling deploys must route resumes to compatible workers — [runstate-schema.md](https://github.com/openai/openai-agents-python/blob/main/.agents/references/runstate-schema.md)
- The MAF declarative-agent YAML path is experimental, while declarative workflows are stable — [declarative README](https://github.com/microsoft/agent-framework/blob/main/python/packages/declarative/README.md)

### Inferences
- **Recommended pattern for AI Switch:**
  - A platform-owned Postgres registry of agents, versions, tools (with Dify-like provider types including MCP), threads, runs, `tenant_id` and RBAC.
  - A declarative agent spec owned by AI Switch, not a framework's YAML. ADK `AgentConfig` and MAF declarative are useful prior art, but both are framework-specific, and MAF's is experimental.
  - The spec compiles at run time into an embedded framework object: a LangGraph graph, or an OpenAI Agents SDK `Agent`.
  - Persist runtime state with the library's own store (LangGraph `checkpoints*` tables, or Agents SDK sessions plus `RunState` JSON), keyed by platform thread ids that carry the tenant.
  - Stream over AI Switch's own SSE, and export spans to its own OTEL collector.
- **Don't implement the "assistants/threads/runs API" by adopting the LangGraph Agent Server.** It is ELv2, licence-keyed and beacon-dependent. Build that API surface on the platform instead; the LangGraph SDK's API shape is a good contract reference.
- **Durability:** start with the checkpointer, LangGraph Postgres. Add DBOS, which is Postgres-only and embedded, or Temporal only for long-running, side-effecting, scheduled agent runs. Restate and Inngest add licence risk for a multi-tenant service.
- **Never let tenants upload arbitrary Python tools** the Open WebUI way. Tools should be OpenAPI or MCP endpoints, or sandboxed code, for example via the OpenAI Agents SDK sandbox extensions or a platform sandbox.
- **Lock-in ranking**, lowest to highest: LangGraph OSS library ≈ Pydantic AI ≈ OpenAI Agents SDK, with Chat Completions mode losing some features; then ADK, which is Gemini/Vertex-leaning but Apache-2.0 and model-agnostic via LiteLLM (earlier knowledge, not re-verified); then MAF, whose storage backends are Azure-leaning; then CrewAI, opinionated; then the LangGraph Agent Server (ELv2), Dify (licence) and Open WebUI (licence plus security model).

### Gaps
- I did not benchmark any framework against vLLM in this pass.
- I did not verify the current status of A2A support in LangGraph, the OpenAI Agents SDK or Pydantic AI. Only ADK's (and MAF's `a2a`/`hosting-a2a` packages) were confirmed in source.
- CrewAI's enterprise/AMP server licensing, Langflow's multi-tenancy model, and kagent's multi-tenancy (namespace-based?) were not inspected.
