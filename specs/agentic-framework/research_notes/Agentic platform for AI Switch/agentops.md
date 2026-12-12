# AgentOps: the operational layer of enterprise agent platforms (late 2026)

Research date: 2026-12-12. Primary sources fetched where possible. Anything not verified in this session is listed under Gaps.

## OpenTelemetry GenAI semantic conventions: spans, attributes, MCP, stability

### Takeaway
The GenAI conventions moved out of `open-telemetry/semantic-conventions` into a standalone repo, `open-telemetry/semantic-conventions-genai`. Its first release is v0.1.0 (2026-11-21) and it depends on core semconv v1.45.0. Every GenAI and MCP span, attribute and metric is still **Development** (experimental); only the borrowed core attributes (`error.type`, `server.*`) are Stable. v0.1.0 makes many breaking renames compared with v1.41.0 and earlier, the version most vendor SDKs and blog posts describe. AI Switch should pin v0.1.0 names and isolate them behind its own attribute constants.

### Cited Findings
**Repo move and release**
- The opentelemetry.io pages for gen-ai spans, agent spans and MCP now say "GenAI semantic conventions have moved to the OpenTelemetry GenAI semantic conventions repository" and are "no longer maintained" there. — [opentelemetry.io gen-ai-agent-spans](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-agent-spans/)
- Repo created 2026-05-05. First release v0.1.0 published 2026-11-21: "First standalone release … Lists changes since semantic-conventions v1.41.0 … Depends on semantic-conventions v1.45.0." — [semantic-conventions-genai releases](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- Status for the agent spans doc and the MCP doc: "**Status**: Development". Each span definition carries a Development badge. — [gen-ai-agent-spans.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md), [mcp.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/mcp.md)
- v0.1.0 removed the `OTEL_SEMCONV_STABILITY_OPT_IN` transition guidance for instrumentations on GenAI conventions v1.36.0 or earlier (#198). — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**Agent span types (all Development)**
- `create_agent` span: `gen_ai.operation.name` = `create_agent`, span kind CLIENT. Name is `{gen_ai.operation.name} {gen_ai.agent.name}`, falling back to `{gen_ai.operation.name}`. Required: `gen_ai.operation.name`, `gen_ai.provider.name`. Conditionally required: `gen_ai.agent.id`, `gen_ai.agent.name`, `gen_ai.agent.version`, `gen_ai.agent.description`, `gen_ai.request.model`, `error.type`. Opt-in: `gen_ai.system_instructions`. — [gen-ai-agent-spans.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md)
- Invoke agent has two span types:
  - `gen_ai.client.invoke_agent` (CLIENT) for out-of-process or remote agents.
  - `gen_ai.invoke_agent.internal` (INTERNAL) for in-process agents. Its `gen_ai.operation.name` is one of:
    - `invoke_agent`: the LLM drives control flow, as in OpenAI Agents `Agent`, LangChain `create_agent`, CrewAI `Agent`, ADK `LlmAgent` and Pydantic AI.
    - `invoke_workflow`: the application defines the control flow, as in LangGraph `StateGraph`, MAF `Workflow` and CrewAI `Crew`.
    - `invoke_{framework_entrypoint}`, for example `invoke_runner` for ADK or OpenAI Agents `Runner.run`.
  - Span name for both is `{gen_ai.operation.name} {gen_ai.agent.name}`. — [gen-ai-agent-spans.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md), [client-invoke-agent.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-invoke-agent.md)
- Attributes on the internal invoke_agent span:
  - `gen_ai.agent.invocation.root` (bool): conditionally required "if and only if the invocation is not nested".
  - `gen_ai.conversation.id`, `gen_ai.agent.name`, `gen_ai.data_source.id`, `gen_ai.output.type`.
  - `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens`: Recommended when the op is `invoke_agent`.
  - `gen_ai.tool.definitions` and `gen_ai.tool.definitions_ref`: Opt-In. — [gen-ai-agent-spans.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md)
- Breaking changes in v0.1.0 for agent spans:
  - The `invoke_workflow` span merged into `gen_ai.invoke_agent.internal`, and `gen_ai.workflow.name` became `gen_ai.agent.name`.
  - `gen_ai.agent.id` was removed from internal agent spans, and `gen_ai.provider.name` is no longer required there.
  - `gen_ai.agent.version` was removed from the internal span; it stays on `create_agent`.
  - Cache token attributes were removed from the internal invoke_agent span. Read them from inference spans or metrics instead. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- `plan` operation span type `gen_ai.plan.internal` for planning and task decomposition (Development). — [gen-ai-agent-spans.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md)

**execute_tool span**
- Name is `{gen_ai.operation.name} {gen_ai.tool.name}`, for example `execute_tool get_weather`. Kind INTERNAL.
- Required: `gen_ai.tool.name`.
- Conditionally required: `gen_ai.tool.call.id`, only when the model or provider supplied one.
- Recommended: `gen_ai.tool.description`, `gen_ai.tool.type` (`function`, `extension`, `datastore`).
- Opt-In: `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`.
- Refinements for Agent Skills: `load_skill`, `read_skill_resource`, `command` (records `process.*`) with `gen_ai.skill.*` attributes.
- `gen_ai.execute_tool.transfer` covers agent handoffs, with `gen_ai.transfer.mode` and `gen_ai.transfer.target.name`. — [execute-tool.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md), [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- The registry span type was renamed from `gen_ai.execute_tool.internal` to `gen_ai.execute_tool`. `gen_ai.conversation.id` is allowed on execute_tool spans. `tool.call.arguments` and `tool.call.result` are marked "unbounded in size". — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**Inference span (one per LLM call)**
- Span type `gen_ai.client.inference`, renamed from `gen_ai.inference.client`. Name is `{gen_ai.operation.name} {gen_ai.request.model}`, for example `chat qwen3-32b`. Kind CLIENT. — [client-inference.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-inference.md)
- Usage attributes:
  - `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` (Recommended) are totals across modalities. When billed and consumed counts differ, report the billed counts.
  - `gen_ai.usage.cache_read.input_tokens` and `gen_ai.usage.cache_write.input_tokens`. The latter was renamed from `cache_creation`.
  - `gen_ai.usage.reasoning.output_tokens`.
  - Per-modality `gen_ai.usage.{text,image,audio}.*`. — [client-inference.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-inference.md), [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- Other new attributes: `gen_ai.request.reasoning.level`, `gen_ai.conversation.compacted`, `gen_ai.prompt.version` and `gen_ai.prompt.variables`, `gen_ai.request.previous_response.id`, and the `*_ref` attributes (`gen_ai.input.messages_ref` etc.) that point to content held in external storage. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- "`gen_ai.usage.*` span attributes are not additive across spans of different types; token usage metrics should be used whenever possible" (#736). This matters for cost roll-up: summing inference spans plus agent spans double-counts. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- `gen_ai.conversation.id` should come only from a real conversation identifier. Instrumentations must not fill it with generated UUIDs, trace IDs or content hashes (#219). — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**Content capture**
- `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT` defaults to `NO_CONTENT`. Options are `SPAN_ONLY`, `EVENT_ONLY` and `SPAN_AND_EVENT`. External-storage upload is configured separately (#543).
- Structured values are required for JSON-schema attributes. The JSON-string fallback on spans was removed (#634).
- The `gen_ai.client.inference.operation.details` event is now Recommended, at DEBUG severity 5. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**Metrics (breaking)**
- `gen_ai.client.token.usage` and `gen_ai.token.type` are replaced by histograms `gen_ai.client.inference.operation.input_tokens` and `gen_ai.client.inference.operation.output_tokens`.
- New counters: `gen_ai.client.inference.usage.{input_tokens,output_tokens,cache_read.input_tokens,cache_write.input_tokens,reasoning.output_tokens}`. All except the reasoning counter require `gen_ai.token.modality`.
- `gen_ai.client.operation.duration` is split into:
  - `gen_ai.client.inference.duration`
  - `gen_ai.client.embeddings.duration`
  - `gen_ai.client.invoke_agent.duration`
  - `gen_ai.invoke_agent.duration`, whose buckets go up to 24 h
  - `gen_ai.execute_tool.duration`
  - `gen_ai.retrieval.duration`
- New `gen_ai.invoke_agent.inference_calls` and `gen_ai.invoke_agent.tool_calls` count LLM and tool calls per agent invocation. Each logical call counts once, regardless of retries.
- `time_to_first_chunk` and `time_per_output_chunk` were renamed under `gen_ai.client.inference.*`. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**Other new components**
- A2A client and server span conventions covering task, message, conversation, tenant and Agent Card attributes.
- Memory-operation spans.
- `gen_ai.retrieval` internal span.
- Realtime spans.
- `gen_ai.main_agent` entity and resource attributes. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

**MCP conventions (Development)**
- Client span is CLIENT and server span is SERVER. Name is `{mcp.method.name} {gen_ai.tool.name}`, falling back to `{mcp.method.name} {gen_ai.prompt.name}` and then the method alone. Examples: `"tools/call get-weather"`, `"initialize"`.
- Attributes:
  - `mcp.method.name` (Required)
  - `mcp.session.id`, `mcp.protocol.version`
  - `mcp.resource.uri`
  - `jsonrpc.request.id`, `jsonrpc.protocol.version`
  - `gen_ai.tool.name`, `gen_ai.prompt.name`
  - Opt-In `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`
- Metrics: `mcp.client.operation.duration`, `mcp.server.operation.duration`, `mcp.client.session.duration`, `mcp.server.session.duration`. — [mcp.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/mcp.md)
- Errors and trace context:
  - The JSON-RPC error code goes in `rpc.status_code`, replacing the deprecated `rpc.response.status_code`.
  - Server telemetry no longer reports client-side errors as failures.
  - Trace context crosses MCP through unprefixed `params._meta` keys `traceparent`, `tracestate` and `baggage`, per MCP SEP-414. — [release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

### Inferences
- Recommended AI Switch span tree for one run:
  - `invoke_agent <agent>`: root, with `invocation.root=true` and `conversation.id`.
  - Under it, one or more `chat <model>`, `execute_tool <tool>` and `tools/call <tool>` (MCP client) spans.
  - Optionally a `plan` span.
- This maps cleanly onto the existing Kafka→Fluent Bit→OpenSearch pipeline. The run ID belongs in a platform attribute or baggage, not in `gen_ai.conversation.id`.
- Cost attribution should come from summing inference-span usage, or better the `gen_ai.client.inference.usage.*` counters, per run. Do not add agent-span usage on top, per #736.
- Because everything is still Development and v0.1.0 has just renamed many names, OpenSearch index templates and dashboards should key on a mapping layer. Expect further churn.
- Keep content capture at `NO_CONTENT` by default for multi-tenant privacy. The `*_ref` attributes let prompts and outputs live in a separate access-controlled store.

### Gaps
- No public date or criteria was found for moving GenAI conventions to Stable.
- I did not check which SDKs have adopted v0.1.0 names: OpenLLMetry, OpenInference, Langfuse, Strands, ADK. Most likely still emit pre-v0.1.0 names such as `gen_ai.client.token.usage` and `gen_ai.system`.

## Self-hostable LLM/agent observability and eval platforms

### Takeaway
Langfuse (MIT core) and Opik (Apache-2.0) are the cleanest self-hostable licences with OTLP ingestion. Phoenix is ELv2: self-hosting is allowed, offering it as a managed service is not. AI Switch is a multi-tenant platform that may expose traces to tenants, so ELv2 needs legal review. MLflow 3 is Apache-2.0.

### Cited Findings
- Langfuse licensing:
  - Core is MIT.
  - Enterprise features sit in separately licensed `ee` folders and need a licence key when self-hosted. These include audit logs, data retention, project-level roles and server-side masking. — [Langfuse license key](https://langfuse.com/self-hosting/license-key.md), [Langfuse OSS observability](https://langfuse.com/resources/engineering/open-source-llm-observability)
- Langfuse OpenTelemetry ingestion:
  - Exposes an OTLP endpoint (`/v1/traces`) that accepts GenAI-semconv instrumentation.
  - Roughly 60% of Langfuse Cloud observations arrive through OTel.
  - Sessions group via `langfuse.session.id` and users via `langfuse.user.id` on the root span. — [Langfuse blog: simplify for scale](https://langfuse.com/blog/2026-03-10-simplify-langfuse-for-scale.md), [Railway Langfuse OTel template](https://railway.com/deploy/deploy-langfuse-opentelemetry-tracing.md)
- Langfuse versions: OTel tracing is supported on the v4 OSS line. v3 receives security patches through January 2027. — [Langfuse versioning](https://langfuse.com/self-hosting/upgrade/versioning)
- Arize Phoenix:
  - Elastic License 2.0, which prohibits "offering a substantial set of Phoenix functionality to third parties as a hosted or managed service".
  - Self-hosts on SQLite or PostgreSQL.
  - Built on OTel plus the OpenInference conventions. — [MLflow vs Phoenix (vendor)](https://mlflow.org/arize-phoenix-alternative/), [Langfuse Phoenix alternatives (vendor)](https://langfuse.com/resources/engineering/best-phoenix-arize-alternatives.md)
- Opik (Comet) is Apache-2.0 and offers a "free full-feature self-hosted deployment". — [Comet Phoenix vs Opik (vendor)](https://www.comet.com/site/products/opik/compare/phoenix-vs-opik/)
- MLflow is Apache-2.0. — [MLflow vs Phoenix](https://mlflow.org/arize-phoenix-alternative/)
- Helicone offers self-hosting. One comparison lists it as Apache-2.0. The same comparison wrongly says Phoenix's licence is unspecified, so treat it as unreliable. — [Helicone blog (vendor)](https://www.helicone.ai/blog/best-arize-alternatives), [openalternative](https://openalternative.co/compare/arize-phoenix/vs/helicone)

### Inferences
- AI Switch already ships OTLP spans to OpenSearch. An evaluation UI such as Langfuse can be added as a second OTLP exporter or a Fluent Bit output, with no re-instrumentation. Product-facing run views can still be built on OpenSearch.
- Every licensing source above except the Langfuse docs is a competitor comparison. Check each project's LICENSE file before deciding.

### Gaps
- I did not fetch first-party docs for these data models:
  - Langfuse: trace, observation (span, generation, event) and score.
  - Phoenix: projects, spans, annotations.
  - Opik: traces, spans, feedback scores, threads.
  - MLflow 3: Trace, Span, assessments.
  - Helicone: proxy-first, header-based.
  These descriptions are from background knowledge and should be confirmed.
- Whether each platform accepts OTLP natively in late 2026, and which GenAI-semconv version it parses, was not verified. Neither was OpenLLMetry/Traceloop licensing (believed Apache-2.0).

## Agent evaluation

### Takeaway
The standard metric set is:
- tool-call correctness: right tool, right arguments, deterministic
- trajectory or plan adherence
- task or goal completion, usually judged by an LLM
- efficiency: steps and tokens
- pass^k-style reliability over repeated trials

Gate releases in CI on a held-out golden set. Managed clouds now sell evals per task (AgentCore Evaluations).

### Cited Findings
- DeepEval agentic metrics: `ToolCorrectnessMetric`, `TaskCompletionMetric`, `ToolUseMetric`, `PlanQualityMetric`, `PlanAdherenceMetric`, `StepEfficiencyMetric`. Each returns a 0–1 score with a threshold and a reason. — [DeepEval agentic metrics (mirror)](https://tessl.io/registry/tessl/pypi-deepeval/files/docs/agentic-metrics.md)
- RAGAS-style agent metrics, as exposed by NVIDIA NeMo Evaluator: Tool Call Accuracy, Agent Goal Accuracy, Topic Adherence, Answer Accuracy.
  - Tool Call Accuracy checks for the correct tools with correct arguments and "does not require a judge LLM".
  - Agent Goal Accuracy measures task completion. — [NVIDIA NeMo agentic metrics](https://docs.nvidia.com/nemo-platform/latest/documentation/evaluate-models/metrics/agentic-metrics)
- AWS AgentCore Evaluations pricing:
  - $0.50 per 1,000 orchestration tasks.
  - Judge-model tokens at $0.20 per 1M input and $1.00 per 1M output.
  - "Failed or retried evaluations are not charged". Custom evaluators' model or Lambda cost is billed separately. — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- Anthropic's tool-evaluation guidance:
  - Use held-out test sets "to ensure we did not overfit".
  - Track accuracy, total tool-call count, "the total runtime of individual tool calls and tasks", "the total token consumption, and tool errors". — [Anthropic: Writing effective tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents)

### Inferences
- A pre-publish gate for AI Switch could be:
  1. Deterministic tool-call accuracy against a golden set, with no judge.
  2. LLM-judge task success, using a self-hosted vLLM judge so eval cost lands on PPU.
  3. Budget regressions: tokens, steps and latency per task against the previous version.
  4. N repeated trials to estimate consistency, pass^k style.
- Block publishing when any metric drops past a threshold versus the currently live alias.
- Eval runs should be traced and metered like production runs, but tagged, for example `eval=true`, so they are excluded from tenant billing or billed separately.

### Gaps
- Not fetched this session:
  - τ-bench and τ²-bench: pass^k metric; dual-control telecom domain in τ²-bench.
  - BFCL v4 categories (agentic web search, memory, format sensitivity) and its current leaderboard.
  - Inspect AI (UK AISI) agent eval features.
  - Google ADK eval (`adk eval`, trajectory and response-match scores).
  - AgentCore Evaluations' built-in evaluator list.
- Treat any specifics on these from background knowledge as unverified. Current BFCL rankings for open models had no source; check [BFCL leaderboard](https://gorilla.cs.berkeley.edu/leaderboard.html) directly.

## Cost control and metering

### Takeaway
Managed agent runtimes bill compute by the second on active CPU, plus memory, and add per-call fees for tool gateways, memory and policy. Tokens are billed separately by the model provider. For AI Switch, PPU should meter tokens per inference call, keyed by run, plus per tool call, with platform-side guards on steps, tokens and cost.

### Cited Findings
- AgentCore Runtime:
  - Arm: $0.1276 per vCPU-hour and $0.0169 per GB-hour on consumption. Committed baseline is $0.0997 and $0.0132.
  - x86: $0.1505 per vCPU-hour and $0.0199 per GB-hour.
  - "Billing: per second, with a 1-second minimum"; memory minimum is 128 MB.
  - "CPU scales to zero during I/O wait", so CPU is not billed while the agent waits on LLM or tool I/O.
  - Idle memory is reclaimed after 120 s in Runtime v2. — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- AgentCore Gateway:
  - $0.005 per 1,000 invocations (ListTools, InvokeTool, Ping).
  - Search $0.025 per 1,000.
  - Tool indexing $0.02 per 100 tools per month. — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- AgentCore Memory:
  - Short-term: $1.00 per GB ingested, $0.20 per GB retrieved, $0.10 per GB-month.
  - Long-term: $0.75 per 1,000 records per month built-in, and $0.50 per 1,000 retrievals.
- AgentCore Policy: $0.000025 per authorization request.
- AgentCore Identity: $0.010 per 1,000 token or API-key requests, free through Runtime or Gateway.
- AgentCore Observability: billed at CloudWatch rates.
- AgentCore Browser and Code Interpreter: $0.0895 per vCPU-hour and $0.00945 per GB-hour. — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- Token-efficient tool output (Anthropic):
  - Use "some combination of pagination, range selection, filtering, and/or truncation".
  - "For Claude Code, we restrict tool responses to 25,000 tokens by default".
  - A `response_format` enum (concise or detailed) cut tokens to about a third in their Slack example.
  - Resolve UUIDs to meaningful names to reduce hallucination.
  - Write actionable error messages that steer the agent toward filters or pagination. — [Anthropic: Writing effective tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents)
- Per-run call counts can be read from the semconv metrics `gen_ai.invoke_agent.inference_calls` and `gen_ai.invoke_agent.tool_calls`. Cache-read and cache-write token counters exist for cache-aware billing. — [semconv-genai release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

### Inferences
- Guards should be enforced in the agent loop, before each LLM or tool call, against a run-scoped counter: max steps, max tokens, max cost, max wall-clock. Use the existing tenant and application budget check as the outer bound.
- Loop detection can be a cheap heuristic: the same tool with the same argument hash N times in a window, or no new information for N steps. These were not sourced.
- Cache-read tokens should be priced lower in PPU if vLLM prefix caching is exposed. The semconv cache counters provide the hook.
- Since AI Switch self-hosts vLLM, a compute-second charge like AgentCore's applies only if AI Switch hosts the agent runtime. Otherwise tokens plus tool calls is the natural unit.

### Gaps
- Not fetched: Azure AI Foundry Agent Service pricing and Google Vertex AI Agent Engine pricing (believed vCPU-hour and GiB-hour plus sessions and memory).
- I found no authoritative source on mid-run budget enforcement patterns or loop-detection algorithms in managed platforms.
- Not fetched: OpenAI Agents SDK `max_turns` and Strands or LangGraph `recursion_limit` docs.

## Reliability: async runs, streaming, idempotency, HITL

### Takeaway
Long-running agent work is converging on background execution with a pollable ID plus webhook on completion (OpenAI Responses `background`), and on the A2A task lifecycle, which now has OTel conventions. Fetching a run and resuming a stream also have semconv support.

### Cited Findings
- OpenAI background mode:
  - Runs long Responses API tasks asynchronously; clients poll the response object.
  - Webhooks send `response.completed` when a background response finishes.
  - Background data is stored about 10 minutes for polling, which makes it not Zero Data Retention compatible. — [OpenAI background mode](https://developers.openai.com/api/docs/guides/background), [OpenAI webhooks](https://developers.openai.com/api/docs/guides/webhooks)
- Semconv `fetch_response` operation and `gen_ai.fetch_response.client` span cover fetching a prior response by ID. Includes `gen_ai.request.stream_cursor` for resuming a stream and `gen_ai.response.status` for lifecycle state. — [semconv-genai release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- A GenAI span "SHOULD cover the duration of the operation as observed by the caller, including any retries". Agent call-count metrics count each logical call once regardless of retries. — [semconv-genai release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)

### Inferences
- Run API shape for AI Switch:
  - `POST /runs` returns a `run_id` and status.
  - `GET /runs/{id}` for polling.
  - SSE stream of step events, resumable with a cursor.
  - Webhook on terminal state.
  - Tools that need approval (human in the loop) move the run to a `requires_action` or `paused` state.
- Side-effecting tools need idempotency keys derived from (run_id, tool_call_id) so a retried step does not repeat the effect.

### Gaps
- Not fetched:
  - A2A task states (submitted, working, input-required, completed, failed, canceled) and push-notification spec.
  - AgentCore Runtime session limits (8-hour max session is believed).
  - MCP long-running tasks and elicitation spec.
  - LangGraph checkpoint and interrupt docs for pause and resume.
  These remain unverified.

## Lifecycle governance and vLLM tool-calling compatibility

### Takeaway
Gartner frames agent sprawl as the governance problem: a forecast 150,000+ agents per Fortune 500 enterprise by 2028, and only 13% of organisations saying they have adequate governance. It prescribes an identity, permissions and lifecycle model with autonomy tiers. Microsoft Agent 365 is a cross-platform registry, but Gartner calls its control plane incomplete. On vLLM, tool calling needs `--enable-auto-tool-choice` plus a model-specific `--tool-call-parser`. Use `strict` or `--tool-strict-level` to get schema-constrained arguments.

### Cited Findings
- Gartner (secondary reporting of the 2026-04-28 press release; the primary page returned 403):
  - By 2028 the average Fortune 500 enterprise will have "over 150,000 agents in use, up from less than 15 in 2025".
  - Only 13% of organisations think they have the right agent governance.
  - Steps include defining agent identity, permissions and a lifecycle model to review and retire redundant agents, plus proportional governance by autonomy level. — [tech.co](https://tech.co/news/gartner-steps-governing-ai-agents), [Gartner press release (403)](https://gartner.com/en/newsroom/press-releases/2026-04-28-gartner-identifies-six-steps-to-manage-artificial-intelligence-agent-sprawl), [The Register](https://www.theregister.com/2026/04/30/good_ai_governance_is_good/)
- Microsoft Agent 365:
  - Centralised agent registry covering Microsoft agents and selected third-party platforms (Bedrock, Vertex AI, Agentforce, Databricks). — [Computerworld](https://www.computerworld.com/article/4092436/microsoft-unveils-agent-365-to-help-it-manage-ai-agent-sprawl.html)
  - A Gartner First Take abstract (Nov 2026) says its visibility "does not necessarily translate into a consistent and actionable multiplatform control plane".
  - A May 2026 note says reliance on SDKs leaves gaps for non-A365-enabled agents. — [Gartner document 8652497](https://www.gartner.com/en/documents/8652497)
- OTel versioning hooks: `gen_ai.agent.version` on `create_agent`, `gen_ai.prompt.version` for templates, and a `gen_ai.main_agent` entity and resource. — [semconv-genai release notes](https://github.com/open-telemetry/semantic-conventions-genai/releases)
- vLLM tool calling — flags: [vLLM tool calling docs](https://docs.vllm.ai/en/latest/features/tool_calling.html)
  - `--enable-auto-tool-choice` is required; the parser loads only when it is set, so named and required choices need it too.
  - `--tool-call-parser`, `--tool-parser-plugin`, `--chat-template`.
  - `--tool-strict-level {auto,function,parameter}`.
  - `--exclude-tools-when-tool-choice-none`.
- vLLM tool calling — `tool_choice` behaviour: [vLLM tool calling docs](https://docs.vllm.ai/en/latest/features/tool_calling.html)
  - `required` and named choices use structured outputs. Without a parser they return HTTP 400. Schema compilation adds latency on first use.
  - `auto` parses raw text unless a tool has `strict: true`.
  - Named and required calls are "guaranteed to be parseable, not high quality".
- vLLM tool calling — parsers: [vLLM tool calling docs](https://docs.vllm.ai/en/latest/features/tool_calling.html)

  | Parser | Models |
  |---|---|
  | `hermes` | Qwen2.5, QwQ, Hermes |
  | `qwen3_xml` | Qwen3-Coder |
  | `llama3_json` | Llama 3.1 / 3.2 / 4 |
  | `llama4_pythonic` | Llama 4, recommended |
  | `mistral` | Mistral |
  | `openai` | gpt-oss-20b, gpt-oss-120b |
  | `deepseek_v3`, `v31`, `v32`, `v4`, `v41` | DeepSeek, by version |
  | `kimi_k2`, `kimi_k3` | Kimi |
  | `glm45`, `glm47` | GLM |
  | `granite`, `granite4` | IBM Granite |
  | `xlam` | Salesforce xLAM |
  | `hf` | reads the checkpoint's `response_template` |

  Other parsers listed: `cohere_command3/4`, `olmo3`, `functiongemma`, `hunyuan_a13b`, `longcat`, `qwen4` and more.
- vLLM tool calling — caveats: [vLLM tool calling docs](https://docs.vllm.ai/en/latest/features/tool_calling.html)
  - Small Llama models often emit malformed calls.
  - Llama 3 has no parallel calls; Mistral 7B struggles with them.
  - Pythonic parsers can't mix text and tool calls.
  - Auto mode without strict tools "can leak malformed markup".
  - The `hf` parser rejects strict tools, required or named choice, and `parallel_tool_calls=false`.

### Inferences
- Agent lifecycle for AI Switch:
  - Use immutable numbered agent versions: prompt, tools, model, guard config.
  - Point mutable aliases (`prod`, `canary`) at versions, with weighted canary routing.
  - Require a passing eval gate before an alias can move.
  - Write audit records for create, publish and alias moves.
  - Keep a tenant-scoped agent inventory with owner, autonomy tier and last-run date, so stale agents can be flagged for retirement.
- Model compatibility for tool calling should be a per-model capability flag in the AI Switch model registry: parser name, parallel-calls support, strict support. Agents should only be bindable to models flagged tool-capable.
- Server-side `--tool-strict-level parameter`, or `strict: true` on tools, should be the default for agent traffic to avoid malformed tool calls.

### Gaps
- No primary Gartner text was available (403). The figures come from secondary coverage citing the press release.
- Forrester's public agent-governance material was not found.
- I did not fetch which open models rank highest on BFCL in late 2026. Rely on the BFCL leaderboard directly.
- Not fetched: managed-platform versioning and alias mechanics: Bedrock Agents aliases, Vertex Agent Engine, Azure Foundry agent versions.
