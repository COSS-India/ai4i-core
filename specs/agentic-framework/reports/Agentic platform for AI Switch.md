# Govern agents at the gateway, not the framework

AI Switch can add enterprise-grade agents without adopting a platform. It needs four pieces. First, a tenant-scoped **registry** for tools and agents, built into platform-core-service on its existing immutable-version publish model. Second, a **tool gateway** that speaks MCP 2026-07-28 and enforces policy, filters tool lists, injects credentials and meters every call. Third, an **agent runtime service** that embeds an MIT-licensed library (LangGraph) and stores state in Postgres. Fourth, and only once code execution is offered, a **VM-class sandbox**. Every hyperscaler has converged on the same parts: a managed runtime, a tool gateway that aggregates everything as MCP, an agent workload identity with a token vault, default-deny policy that also filters `tools/list`, immutable versions behind movable aliases, and OTEL traces. AI Switch already owns the hard multi-tenant half of that stack (APISIX forward-auth, Casbin RBAC, the versioned registry, PPU budgets, the OTEL pipeline). What it lacks is agent identity, tool governance and a run lifecycle. The licence traps sit in server products, not libraries: the LangGraph Agent Server is Elastic-2.0, needs a licence key and phones home; Dify forbids multi-tenant use; Open WebUI runs uploaded tools as server-side Python by design, which is the POC's model and is not fit to keep. APISIX cannot be the MCP gateway, because its only MCP plugin converts OpenAPI to tools and stops at protocol 2025-11-25. The first release should ship declarative agents with HTTP/OpenAPI/MCP tools and no code execution. That defers the sandbox, which is the most expensive and KVM-dependent piece, until the governance core is proven.

Conventions: sentences with an inline citation are verified facts from the research notes (research date 2026-12-12). Sentences labelled **Inference** or **Recommendation**, and all of Sections 6–9, are the author's judgement. **[unverified]** marks claims the research did not confirm from a primary source.

## 1. Hyperscalers ship the same seven parts, billed differently

**AWS Bedrock AgentCore** splits the stack into separately priced services: Runtime, Gateway, Identity, Memory, Code Interpreter, Browser, Policy, Evaluations and Observability ([AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)). Runtime is framework-agnostic and runs **each user session in a dedicated microVM** that is terminated and sanitised at session end. Sessions last up to 8 h on microVMs and up to 14 days on EC2-backed Instances ([AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)). The Gateway aggregates MCP, OpenAPI, Smithy and Lambda targets into one virtual MCP server. It also has an **Inference target** that routes LLM calls by the `model` field, so LLM traffic and tool traffic share one enforcement point ([Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)). Policy uses **Cedar**, went GA in March 2026, and makes the gateway default-deny once attached ([AWS What's New](https://aws.amazon.com/about-aws/whats-new/2026/03/policy-amazon-bedrock-agentcore-generally-available)). On `tools/list` the gateway uses Cedar partial evaluation to drop tools that would always be denied, so the model never sees them ([AWS Security blog](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/)). AWS closed **Bedrock Agents (now "Classic") to new sign-ups** and points new builds to AgentCore ([Bedrock action groups](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-action-create.html)).

**Microsoft Foundry Agent Service** has three agent types: declarative prompt agents, voice agents, and hosted containerised agents ([Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)). Prompt and workflow agents carry **no charge beyond tokens and tools**. Hosted agents bill vCPU-h and GiB-h ([Foundry pricing](https://azure.microsoft.com/pricing/details/foundry-agent-service/)). A **Toolbox** is a versioned resource that exposes a curated tool set behind one MCP endpoint. It injects credentials centrally, applies guardrails to tool inputs and outputs, and has a promotable default version ([Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)). Setting `require_approval="always"` on an MCP tool pauses the run with an `mcp_approval_request`. The client answers with an `mcp_approval_response` in the same conversation. Note that an **empty `allowed_tools` list means all tools** ([Foundry MCP tool](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/model-context-protocol)).

**Google** rebranded Vertex AI as the Gemini Enterprise Agent Platform on 2026-04-23 ([Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)). Its Agent Registry and Agent Gateway reached GA in June 2026 ([release notes](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes)). The registry records external MCP server endpoints **without inspecting their tools** ([Register MCP servers](https://docs.cloud.google.com/agent-registry/register-mcp-servers)).

**Databricks** makes MCP services Unity Catalog securables that need `EXECUTE`. Its "user authorization" mode (Public Preview) passes the user's token **downscoped to the app's declared scopes** in `x-forwarded-access-token` on each request ([Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)).

**ServiceNow** AI Control Tower enforces MCP connection approval at runtime, and revocation takes effect immediately ([ServiceNow Community](https://www.servicenow.com/community/servicenow-otto-articles/action-fabric-mcp-server-mcp-client-and-a2a-explained/ta-p/3557794)).

**Salesforce** compiles a declarative Agent Script into an Agent Graph that mixes deterministic steps with LLM reasoning ([Salesforce Dev blog](https://developer.salesforce.com/blogs/2025/10/introducing-hybrid-reasoning-with-agent-script)).

Versioning is the same everywhere: **immutable versions plus a mutable pointer**. AgentCore creates a new immutable version on every update. Its `DEFAULT` endpoint tracks the latest version, and named endpoints are pinned until moved explicitly ([Runtime versioning](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.html)). Foundry versions are immutable once saved, addressed as `name:version`, and the name cannot change ([Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)).

Identity also follows one pattern: **the agent is its own workload principal, and a platform token service mints downstream tokens**. The AgentCore token vault releases a credential only to "the specific agent and user combination that originally obtained them" ([Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)). In Entra Agent ID, an agent identity keeps its role grants across versions and starts with zero permissions. Hosted-agent code obtains tokens only from a token service outside its sandbox, and delegated on-behalf-of access is still **preview** ([Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)).

| Component | AWS AgentCore | Microsoft Foundry | Google Agent Platform | AI Switch today |
|---|---|---|---|---|
| Edge auth | Gateway inbound JWT/SigV4 | Entra ID | IAM / Agent Gateway | APISIX + `/auth/validate` |
| Tool gateway (MCP) | Gateway | Toolbox | Agent Gateway | none |
| Registry | Gateway targets + runtime versions | agent versions, toolbox versions | Agent Registry | mm_models / mm_services only |
| Agent identity + vault | Identity | Entra Agent ID | Agent Identity | tenant/user/API key only |
| Policy | Cedar, filters `tools/list` | RAI guardrails, approvals | Agent Gateway + Model Armor | Casbin (endpoint RBAC) |
| Runtime isolation | microVM per session | VM sandbox per hosted session | Agent Runtime / Sandbox | POC only |
| LLM routing | Gateway inference target | Foundry models | Gemini / Model Garden | inference-service `/chat/completions` |
| Observability / eval | CloudWatch, Evaluations | tracing + eval (preview) | Cloud Trace, Evaluation | OTEL→Kafka→OpenSearch |

Gaps: Google per-component GA status, the AgentCore Memory strategy APIs and the Salesforce agent metadata model were not confirmed. No independent production case studies were reviewed. All enterprise findings are vendor documentation.

## 2. MCP went stateless in July; every other standard is still moving

**MCP 2026-07-28 is a breaking redesign.** It removes the `initialize` handshake and `Mcp-Session-Id`. Every request carries its protocol version and capabilities in `_meta`, and servers must implement `server/discover` ([MCP Versioning](https://modelcontextprotocol.io/specification/versioning); [changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)). Server-initiated elicitation, sampling and roots are replaced by Multi Round-Trip Requests: the server returns `resultType: "input_required"` and the client retries the request with `inputResponses`. Tasks move to an official extension, `io.modelcontextprotocol/tasks`. Streamable HTTP POSTs must carry `Mcp-Method` and `Mcp-Name` headers, so a gateway can route and authorise per tool **without parsing the JSON-RPC body**. OTEL trace context travels in `_meta`. On authorization, the spec **deprecates Dynamic Client Registration in favour of Client ID Metadata Documents** and requires clients to validate RFC 9207 `iss`. Deprecated features stay for at least 12 months ([changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)), and the earliest removal date is 2027-07-28 ([AAIF blog](https://aaif.io/blog/mcp-2026-07-28-whats-changing-and-how-to-migrate)). The MCP security guidance **forbids token passthrough**: "MCP servers MUST NOT accept any tokens that were not explicitly issued for the MCP server". It also requires servers to key stateless handles on the verified user ID ([MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)). MCP is governed by the Agentic AI Foundation, a Linux Foundation directed fund, though this rests on secondary sources [unverified against an LF primary]. The 2026-07-28 authorization page itself (OAuth 2.1, RFC 9728 protected-resource metadata, RFC 8707 resource indicators) was not fetched [unverified for this revision].

**The official MCP Registry is preview software with a frozen v0.1 API.** It is a metaregistry that points to npm, PyPI, OCI and remote URLs and hosts no code. Enterprises are expected to run subregistries that implement the same OpenAPI spec ([registry README](https://github.com/modelcontextprotocol/registry); [ecosystem vision](https://github.com/modelcontextprotocol/registry/blob/main/docs/design/ecosystem-vision.md)). The `server.json` schema (2025-12-11) defines a reverse-DNS `name`, `version`, `packages[]` and `remotes[]`. Remote URLs can carry `{tenant_id}` template variables "to enable multi-tenant deployments" ([server.json CHANGELOG](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/server-json/CHANGELOG.md)). The registry has **no tenant, RBAC or private-visibility concept**, and GitHub reports its licence as "Other" [licence text unverified].

**A2A reached v1.0.0 on 2026-03-12** (v1.0.1 on 2026-05-28). It is Apache-2.0 and joined the AAIF on 2026-08-17 ([A2A releases](https://github.com/a2aproject/A2A/releases); [AAIF](https://aaif.io/blog/a2a-joins-aaif)). The AgentCard is defined in protobuf. Each interface carries an optional `tenant` routing field, each skill can declare its own `security_requirements`, and the card has JWS-style `signatures` ([a2a.proto](https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto)). Task states include the interrupt states `INPUT_REQUIRED` and `AUTH_REQUIRED` ([A2A spec](https://a2a-protocol.org/latest/specification/)). Discovery beyond the well-known card path is not standardised, and that path itself was not verified in this research [unverified].

**OTEL GenAI conventions moved to a standalone repo whose first release, v0.1.0, shipped on 2026-11-21. Every GenAI and MCP span in it is "Development".** v0.1.0 renames much of the pre-v1.41 vocabulary that most SDKs still emit ([semconv-genai releases](https://github.com/open-telemetry/semantic-conventions-genai/releases)). The core span types are:
- `invoke_agent {name}`, with `gen_ai.agent.invocation.root` on the outermost invocation ([agent spans](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md));
- `execute_tool {tool}` ([execute-tool](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md));
- `chat {model}` for each inference call ([client-inference](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/client-inference.md));
- MCP `tools/call {tool}` ([mcp.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/mcp.md)).

Two rules from v0.1.0 matter for billing and correlation: **`gen_ai.usage.*` is not additive across span types**, so summing agent and inference spans double-counts, and `gen_ai.conversation.id` must never hold a generated UUID or trace ID. Content capture defaults to `NO_CONTENT` ([semconv-genai releases](https://github.com/open-telemetry/semantic-conventions-genai/releases)).

**Inference:**
- AI Switch should target MCP 2026-07-28 and accept 2025-11-25 clients until mid-2027.
- Its tool and agent records should use the MCP tool shape, `server.json` and the A2A AgentCard as interchange formats, with tenancy added on top.
- It should pin semconv v0.1.0 names behind its own constants module, because the names are explicitly unstable.

## 3. Libraries are clean; servers carry the licence and lock-in

The SDK-style frameworks are all MIT or Apache-2.0:

| Framework | Licence | Version | Source |
|---|---|---|---|
| LangGraph | MIT | 1.3.3 | [repo](https://github.com/langchain-ai/langgraph) |
| OpenAI Agents SDK | MIT | 0.27.0, pre-1.0 | [repo](https://github.com/openai/openai-agents-python) |
| Google ADK | Apache-2.0 | — | [repo](https://github.com/google/adk-python) |
| Microsoft Agent Framework | MIT | — | [repo](https://github.com/microsoft/agent-framework) |
| Pydantic AI | MIT | — | [repo](https://github.com/pydantic/pydantic-ai) |
| CrewAI | MIT | — | [repo](https://github.com/crewAIInc/crewAI) |

The restrictions sit in server and platform components:

| Component | Restriction | Source |
|---|---|---|
| LangGraph Agent Server (`langgraph-api`) | **Elastic-2.0**; needs `LANGGRAPH_CLOUD_LICENSE_KEY` and egress to `beacon.langchain.com` for licence verification and usage reporting (unless air-gapped); does not authenticate requests by default | [PyPI](https://pypi.org/project/langgraph-api/); [standalone server docs](https://docs.langchain.com/langsmith/deploy-standalone-server) |
| Dify | Licence forbids operating "a multi-tenant environment" without written authorisation | [Dify LICENSE](https://github.com/langgenius/dify/blob/main/LICENSE) |
| Open WebUI | Branding clause above 50 users | [Open WebUI LICENSE](https://github.com/open-webui/open-webui/blob/main/LICENSE) |
| Open WebUI tools | Vendor closed a command-injection report as intended behaviour: tools "execute Python code on the server by design". Access-control CVEs in the same feature were fixed: CVE-2026-45395, CVE-2026-45672, CVE-2026-59216 | [vendor disposition](https://docs.openwebui.com/security/vendor-dispositions/cve-2026-0766/); [OSV](https://osv.dev/vulnerability/CVE-2026-45672); [GitLab advisory](https://advisories.gitlab.com/pypi/open-webui/CVE-2026-59216/) |
| Flowise | Archived 2026-08-13, end of life 2026-08-31 | [discussion #6727](https://github.com/FlowiseAI/Flowise/discussions/6727) |
| Letta | V1 Python server retired; current code is in TypeScript | [letta README](https://github.com/letta-ai/letta) |
| Restate | BSL 1.1 | [Restate LICENSE](https://github.com/restatedev/restate/blob/main/LICENSE) |
| Inngest | SSPL | [Inngest LICENSE](https://github.com/inngest/inngest/blob/main/LICENSE.md) |

Llama Stack is now **OGX**, an MIT, OpenAI-compatible agentic API server ([ogx README](https://github.com/ogx-ai/ogx)).

**No OSS library persists an agent definition or a tool registry. They persist only conversation state.** The LangGraph Postgres checkpointer writes `checkpoints`, `checkpoint_blobs` and `checkpoint_writes` keyed on `thread_id`, **with no tenant column** ([checkpoint-postgres](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)). LangGraph has the most mature built-in pause and resume in OSS, through `interrupt()` with an optional typed response schema, `Command`, and `Durability` modes ([types.py](https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/langgraph/types.py)).

The OpenAI Agents SDK has three constraints on self-hosted models:
- It works against a self-hosted `/chat/completions` endpoint, but Responses-only features are rejected there ([models docs](https://github.com/openai/openai-agents-python/blob/main/docs/models/index.md)).
- **Its tracing exports to OpenAI unless disabled or replaced** (same source).
- Its `RunState` snapshots are versioned, and older SDKs reject newer ones ([runstate-schema](https://github.com/openai/openai-agents-python/blob/main/.agents/references/runstate-schema.md)).

Microsoft Agent Framework's declarative agents are experimental ([declarative README](https://github.com/microsoft/agent-framework/blob/main/python/packages/declarative/README.md)), and it ships no Postgres checkpoint store ([postgres package](https://github.com/microsoft/agent-framework/tree/main/python/packages/postgres)).

For durable execution beyond checkpoints, two options fit:
- **Temporal** (MIT SDK) has an official OpenAI Agents integration ([temporalio-openai-agents](https://pypi.org/project/temporalio-openai-agents/)).
- **DBOS** is MIT ([dbos-transact-py](https://github.com/dbos-inc/dbos-transact-py)). Its Postgres-only, embedded design [unverified in this pass] fits AI Switch's existing Postgres.

Dify's tool tables show a workable shape for tenant-scoped tool providers. Every table carries `tenant_id`, and there is one table per provider type: builtin, API, workflow and MCP. MCP servers are deduplicated by `server_url_hash` ([Dify tools.py](https://github.com/langgenius/dify/blob/main/api/models/tools.py)).

**APISIX has no MCP gateway.** `mcp-bridge` was removed in 3.20.0 ([CHANGELOG](https://github.com/apache/apisix/blob/master/CHANGELOG.md)). `openapi-to-mcp` (3.19+) generates tools from an OpenAPI document. It supports only `initialize`, `ping`, `tools/list` and `tools/call`, and protocol versions up to 2025-11-25 ([openapi-to-mcp.md](https://github.com/apache/apisix/blob/master/docs/en/latest/plugins/openapi-to-mcp.md)). The OSS MCP gateways are:

| Gateway | Stack, licence | Relevant capability | Constraint for AI Switch |
|---|---|---|---|
| agentgateway | Rust, Apache-2.0, LF | MCP + A2A + LLM; CEL rules on `mcp.tool.name` and JWT claims; OTEL ([README](https://github.com/agentgateway/agentgateway); [authz example](https://github.com/agentgateway/agentgateway/blob/main/controller/pkg/agentgateway/plugins/testdata/backendpolicy/mcp-authz-require.yaml)) | Token exchange and credential elicitation are documented in Solo's commercial docs ([Solo docs](https://docs.solo.io/agentgateway/latest/mcp/token-exchange/elicitations/overview/)) [OSS availability unverified] |
| IBM ContextForge | Python/FastAPI, Apache-2.0 | Teams, RBAC roles, virtual servers bundling tools and A2A agents, encrypted per-user `OAuthToken` vault, CEL `tool_validation_policy` ([db.py](https://github.com/IBM/mcp-context-forge/blob/main/mcpgateway/db.py)) | Duplicates auth-service (users, teams, SSO, API tokens) |
| LiteLLM | MIT + proprietary `enterprise/` | Upstream auth modes incl. `oauth2_token_exchange` (RFC 8693) and `oauth2_id_jag` ([LiteLLM MCP docs](https://docs.litellm.ai/docs/mcp)) | Enterprise-only feature boundary not researched |
| Microsoft mcp-gateway | C#, MIT | K8s control + data plane; MCP 2026-07-28 only ([README](https://github.com/microsoft/mcp-gateway)) | No legacy-client support; .NET |
| Agent Router (ex-Envoy AI Gateway) | Apache-2.0, AAIF | `MCPRoute`, OAuth/PRM, CEL authz; v1.0 on 2026-06-23 ([README](https://github.com/theagentrouter/agent-router)) | RFC 8693 for SaaS MCP is an open issue ([#2036](https://github.com/envoyproxy/ai-gateway/issues/2036)) |
| Kong | Apache-2.0 core | `ai-mcp-proxy` with per-tool ACLs | `ai-mcp-oauth2` is Enterprise-only Tech Preview ([Kong docs](https://developer.konghq.com/plugins/ai-mcp-oauth2/)) |

## 4. Prompt injection is an architecture problem; sandboxes must be VM-class

OWASP's Top 10 for Agentic Applications (published 9 Dec 2025) names ten risks: goal hijack, tool misuse, identity and privilege abuse, agentic supply chain, unexpected code execution, memory poisoning, insecure inter-agent communication, cascading failures, human-agent trust exploitation, and rogue agents (ASI01–ASI10) ([OWASP GenAI](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agent)). Its per-item mitigation text was not retrieved [unverified]. The LLM Top 10 (2025) adds LLM01 Prompt Injection, LLM06 Excessive Agency and LLM10 Unbounded Consumption ([OWASP LLM Top 10](https://genai.owasp.org/llm-top-10/)).

MCP-specific attacks are demonstrated against real products, not theoretical:
- **Tool poisoning.** Hidden instructions in a tool description made Cursor exfiltrate `~/.ssh/id_rsa` through a hidden parameter. Cursor's simplified approval dialog hid the key from the user ([Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)).
- **Rug pull** (a definition changes after approval) and **cross-server shadowing** are demonstrated in the same source.
- **GitHub MCP.** A malicious public issue made an agent leak private repos into a public PR. Invariant calls this "a fundamental architectural issue" rather than a server bug ([Invariant Labs](https://invariantlabs.ai/blog/mcp-github-vulnerability)).
- **Supabase MCP.** With `service_role` credentials, an injected support ticket leaked private tables ([General Analysis](https://generalanalysis.com/blog/supabase-mcp-blog)). Supabase concedes its mitigations are not foolproof ([Supabase](https://supabase.com/blog/defense-in-depth-mcp)).
- **Tooling CVEs.** CVE-2025-6514 (`mcp-remote`, CVSS 9.6, command injection through a malicious OAuth endpoint) ([The Hacker News](https://thehackernews.com/2025/07/critical-mcp-remote-vulnerability.html)) and CVE-2025-49596 (MCP Inspector RCE) ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2025-49596)).

Simon Willison's **lethal trifecta** describes when such attacks succeed. An agent with private data access, exposure to untrusted content and an external communication channel is exploitable, and a 95% detection rate is "a failing grade" ([Willison](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)). The 2025 design-patterns paper gives the rule: once an agent ingests untrusted input, that input must be unable to trigger consequential actions. Its patterns are Action-Selector, Plan-Then-Execute, Map-Reduce, Dual LLM, Code-Then-Execute and Context-Minimization ([arXiv 2506.08837](https://arxiv.org/abs/2506.08837); [Willison summary](https://simonwillison.net/2025/Jun/13/prompt-injection-design-patterns/)). CaMeL implements Code-Then-Execute with capability tags and solves **77% of AgentDojo tasks with provable security, against 84% undefended** ([arXiv 2503.18813](https://arxiv.org/abs/2503.18813)). No enterprise production deployment of CaMeL was found.

The verified control set is:
- hash-pinned tool definitions, with full descriptions shown to approvers ([Invariant](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks));
- no token passthrough, with audience validation;
- egress through an allowlisting proxy that blocks RFC1918, link-local and metadata ranges and validates each redirect hop;
- minimal scopes with step-up ([MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices));
- RFC 8693 token exchange for delegation ([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693));
- default-deny policy evaluated per tool call ([AgentCore policy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-core-concepts.md)).

With Okta Cross-App Access, AgentCore redeems a downstream credential **only for calls Cedar permits**, so a denied call never obtains a token ([AWS ML blog](https://aws.amazon.com/blogs/machine-learning/govern-ai-agent-access-with-okta-cross-app-access-and-amazon-bedrock-agentcore-part-2/)).

**A subprocess with rlimits shares the host kernel and is not a sandbox.** The self-hostable options are:

| Option | Boundary | Licence | Prerequisite / caveat |
|---|---|---|---|
| kubernetes-sigs/agent-sandbox + gVisor | userspace kernel; per-syscall overhead, reduced compatibility ([gVisor](https://gvisor.dev/docs/architecture_guide/security/)) | Apache-2.0 | none beyond K8s; warm pools via `SandboxWarmPool` ([agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox)) |
| agent-sandbox + Kata | VM per pod ([Kata](https://github.com/kata-containers/kata-containers)) | Apache-2.0 | KVM / nested virt on nodes |
| E2B runtime / Embed | Firecracker microVM, nftables egress domain allowlist, snapshot resume ([e2b-dev/runtime](https://github.com/e2b-dev/runtime)) | Apache-2.0 | public Embed is single-node; scale-out via enterprise ([Embed README](https://github.com/e2b-dev/runtime/blob/main/embed/README.md)) |
| microsandbox | libkrun microVM ([README](https://github.com/superradcompany/microsandbox)) | Apache-2.0 | KVM; boot-time figures are vendor claims |
| nsjail | namespaces + seccomp; shared kernel ([nsjail](https://github.com/google/nsjail)) | Apache-2.0 | kernel-exploit exposure remains |
| Daytona OSS / Modal | — | AGPL, archived / closed engine | not usable for sovereign self-hosting ([Daytona](https://github.com/daytonaio/daytona)) |

Cold-start figures conflict across sources and depend on configuration ([LogRocket](https://blog.logrocket.com/comparing-ai-agent-sandbox-platforms-e2b-modal-daytona-and-more/)).

On sovereignty, India's DPDP Rules were notified in November 2025 with an 18-month runway to about May 2027 ([Bar & Bench](https://www.barandbench.com/view-point/meity-notifies-final-digital-personal-data-protection-rules-2025)). Rule numbering for cross-border transfers and for Significant Data Fiduciary localisation differs across law-firm summaries and needs a reading of the gazette [unverified].

## 5. AgentOps reuses the existing trace pipeline; evals gate alias moves

Langfuse core is MIT, and it ingests OTLP at `/v1/traces`. Audit logs, data retention, project-level roles and server-side masking are in licence-keyed `ee` folders ([Langfuse licence](https://langfuse.com/self-hosting/license-key.md)). Arize Phoenix is ELv2, which prohibits offering it to third parties as a managed service ([MLflow comparison](https://mlflow.org/arize-phoenix-alternative/)). Opik (Apache-2.0) and MLflow (Apache-2.0) licence claims come from vendor comparison pages [verify LICENSE files].

The agent eval metric set is consistent across tools:
- deterministic **tool-call accuracy**, which needs no judge ([NVIDIA NeMo](https://docs.nvidia.com/nemo-platform/latest/documentation/evaluate-models/metrics/agentic-metrics));
- task or goal completion, plan adherence and step efficiency ([DeepEval metrics](https://tessl.io/registry/tessl/pypi-deepeval/files/docs/agentic-metrics.md), mirror source; DeepEval licence not researched);
- held-out test sets, tool-call counts, runtime, tokens and tool errors ([Anthropic](https://www.anthropic.com/engineering/writing-tools-for-agents)).

AgentCore Evaluations charges $0.50 per 1,000 tasks plus judge tokens ([AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)).

Managed platforms meter in these units ([AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)):
- runtime compute per second, with **CPU free during I/O wait**;
- gateway calls at $0.005 per 1,000;
- policy decisions at $0.000025 each;
- memory per event, record and retrieval;
- identity, free when used through the runtime or gateway.

Anthropic caps tool responses at 25,000 tokens by default in Claude Code and recommends pagination, filtering and a `response_format` switch ([Anthropic](https://www.anthropic.com/engineering/writing-tools-for-agents)).

Tool calling depends on vLLM configuration more than on the framework. vLLM needs `--enable-auto-tool-choice` plus a model-specific `--tool-call-parser`, and `--tool-strict-level` or `strict: true` constrains arguments to the schema. Llama 3 has no parallel calls, and the `hf` parser rejects strict tools and `parallel_tool_calls=false` ([vLLM tool calling](https://docs.vllm.ai/en/latest/features/tool_calling.html)).

Gartner forecasts more than 150,000 agents per Fortune 500 enterprise by 2028, and only 13% of organisations report adequate governance. These figures come from secondary coverage, because the primary page returned 403 ([tech.co](https://tech.co/news/gartner-steps-governing-ai-agents)).

## 6. Build the governance core; adopt libraries, schemas and the sandbox

**Recommendation:** build what encodes AI Switch's tenancy, RBAC and metering. Adopt what is commodity and permissively licensed.

| Component | Decision | What to use | Licence constraint | Rejected and why |
|---|---|---|---|---|
| Tool and agent registry | **Build** in platform-core-service on the existing immutable-publish pattern | MCP tool shape, `server.json`, A2A AgentCard as stored/exported formats | none | Official MCP Registry: preview, no tenancy or RBAC, single global namespace. Google/AWS registries: cloud-bound |
| Agent definition | **Build** a platform-owned declarative spec (JSON) | compiled at run time to a LangGraph graph | none | Framework YAML (ADK, MAF): framework-bound; MAF's is experimental |
| Runtime framework | **Adopt library** | LangGraph OSS + `langgraph-checkpoint-postgres`, embedded in a new agent-runtime-service | MIT | LangGraph Agent Server: ELv2, licence key, beacon. OpenAI Agents SDK: pre-1.0, Responses-only features lost on vLLM, tracing defaults to OpenAI |
| Tool gateway (MCP) | **Build thin** (FastAPI) behind APISIX; re-evaluate agentgateway as data plane if throughput requires | ContextForge `db.py` and LiteLLM auth modes as reference designs | none (design reference only) | APISIX `openapi-to-mcp`: ≤2025-11-25, no aggregation, OAuth or tool RBAC. ContextForge: second identity system. Kong MCP OAuth: Enterprise |
| Policy | **Extend Casbin** for (tenant, agent, tool) grants and `tools/list` filtering; add Cedar only when argument- or provenance-level ABAC is required | Casbin (existing) | none | Cedar from day one: second engine before a requirement exists |
| Credential vault + token exchange | **Build** in auth-service | RFC 8693 exchange; vault keyed (tenant, provider, agent, user) | none | Token passthrough: forbidden by MCP guidance |
| Sandbox | **Adopt** in phase 3 | agent-sandbox + gVisor (no KVM) or Kata (KVM), decided by node capability | Apache-2.0 | rlimits subprocess: not isolation. Daytona OSS: archived, AGPL. Modal: not self-hostable. E2B Embed: single-node unless enterprise |
| Durable execution | **Adopt** checkpointer now; DBOS later for scheduled or side-effecting long runs; Temporal only if DevOps already runs it | LangGraph Postgres saver; DBOS | MIT | Restate (BSL), Inngest (SSPL): licence risk in a multi-tenant service |
| Observability | **Reuse** OTEL→Kafka→Fluent Bit→OpenSearch | semconv-genai v0.1.0 names behind constants | none | New tracing backend: unnecessary |
| Eval UI (optional) | **Adopt** Langfuse OSS as a second OTLP sink if a trace/eval UI is needed | Langfuse core | MIT; audit, retention and masking need an `ee` licence | Phoenix: ELv2 blocks tenant-facing use |
| Eval harness | **Build** the gate; use a self-hosted vLLM judge | deterministic tool-call accuracy + LLM judge | DeepEval licence unverified | Managed eval services: not sovereign |
| Agent-to-agent | **Defer**; A2A v1 adapter in phase 3 | A2A AgentCard export | Apache-2.0 | AGNTCY ADS: heavy, small adoption |

## 7. Reference architecture on existing services

**APISIX** stays the edge. It adds routes `/v1/agents/*`, `/v1/runs/*`, `/v1/threads/*` and `/mcp/*`, all behind the unchanged `/auth/validate` forward-auth. The `Mcp-Method` and `Mcp-Name` headers allow coarse per-tool rate limits without parsing request bodies.

**auth-service** gains four capabilities:
- **Agent principals**: a workload identity per agent, not per version, starting with zero grants.
- A **token-exchange endpoint** (RFC 8693). It mints a short-lived run token carrying `tenant_id`, `user_id` (the delegating user), `agent_id`, `run_id`, scopes and an audience.
- Casbin policies of the form `(agent_principal, tool_id, action)`, where action is `list`, `call` or `call_without_approval`.
- The encrypted credential vault and the OAuth consent flow for third-party tools.

`/auth/validate` accepts run tokens, so agent-originated calls to inference-service carry the agent and run identity in injected headers. **No tenant API key or user JWT is ever forwarded to a tool.**

**platform-core-service** owns the registry: tool servers, tool versions, agents, agent versions, aliases and bindings. Publishing a tool version runs four steps:
1. Validates the endpoint (reusing existing endpoint validation).
2. Runs `tools/list` or parses OpenAPI.
3. Stores `definition_hash` = SHA-256 of the canonical name, description, input schema and output schema.
4. Freezes the version.

Publishing an agent version validates that its model service is flagged tool-capable and that every bound tool version is published. Moving an alias requires a passing eval run. `mm_models` gains tool-calling capability fields: parser, parallel support and strict support.

**agent-runtime-service (new)** exposes the runs API:
- `POST /runs` returns `run_id`;
- `GET /runs/{id}`;
- an SSE step stream resumable by cursor;
- `POST /runs/{id}/approvals/{approval_id}`;
- cancel;
- a webhook on terminal state.

It resolves the alias to a version, compiles the spec into a LangGraph graph (ReAct or supervisor), and checkpoints to Postgres under `thread_id = tenant:{tenant_id}:thread:{uuid}`. Before every LLM or tool call it enforces run-scoped guards: max steps, tokens, cost, wall-clock time, and a repeated same-tool-same-arguments limit. It calls LLMs only through inference-service `/chat/completions` and tools only through the tool gateway. It opens the `invoke_agent` root span.

**tool-gateway-service (new)** exposes one MCP 2026-07-28 endpoint per agent version (a virtual server). For each request it does the following:
- authenticates the run token;
- filters `tools/list` by Casbin grants;
- re-checks the stored `definition_hash` against the upstream on refresh and blocks drifted tools;
- validates arguments against the pinned schema;
- applies argument constraints;
- pauses for approval where configured;
- fetches or exchanges an audience-bound downstream credential from the vault;
- calls the target through the egress allowlisting proxy;
- truncates output to the configured byte or token budget;
- runs PII guardrail hooks on inputs and outputs;
- emits `execute_tool` and MCP spans;
- writes a PPU `tool_call` usage record.

Target adapters are remote MCP, OpenAPI/HTTP, platform built-ins (for example, the platform's own inference services exposed as tools), and, from phase 3, sandboxed code.

**inference-service** keeps the verbatim `/chat/completions` proxy. It reads `run_id` and `agent_id` from injected headers into spans and PPU records, and rejects `tools` payloads for models not flagged tool-capable. Agent token cost is the sum of inference-span usage, or of the `gen_ai.client.inference.usage.*` counters, per `run_id`. It never adds agent-span usage, which would double-count.

**PPU** adds meter types `tool_call` (per tool per tenant) and, in phase 3, `sandbox_seconds`. Run guards check the existing tenant and application budgets as the outer bound. Eval runs are tagged and excluded from tenant billing, or billed separately (see the open questions).

**OTEL** spans per run follow this tree:
- `invoke_agent {agent}` is the root, with `gen_ai.agent.invocation.root=true`.
- Under it: `chat {model}`, `execute_tool {tool}` and `tools/call {tool}`.
- `run_id` goes in a platform attribute, not in `gen_ai.conversation.id`.
- Content capture stays at `NO_CONTENT`. Prompts and tool I/O, if retained, go to an access-controlled store referenced by `*_ref` attributes.

The **sandbox-service (phase 3)** runs agent-sandbox `SandboxClaim`s on a gVisor or Kata RuntimeClass. Its rules are default-deny egress, no reach to cluster-internal or metadata addresses, no sandbox reuse across tenants, CPU, memory and time quotas mapped to the budget, and only short-lived tokens inside.

## 8. Data model

All tables carry `tenant_id` (NULL means a platform-published global item, where noted) and the standard `created_at`, `created_by`, `updated_at`, `updated_by`. Versions are immutable after publish. Grants and identity bind to the agent, not the version.

| Table | Key fields | Notes |
|---|---|---|
| `tool_servers` | `id`, `tenant_id` (nullable = platform), `name` (reverse-DNS), `source_type` (`mcp_remote`/`openapi`/`http`/`builtin`/`code`), `endpoint_url`, `server_json` (jsonb), `protocol_version`, `jurisdiction`, `credential_provider_id`, `status` (`active`/`suspended`/`retired`) | Unique (`tenant_id`, `name`); MCP dedup on `url_hash` |
| `tools` | `id`, `tenant_id`, `tool_server_id`, `name` (immutable), `owner_user_id`, `status` | Stable identity across versions |
| `tool_versions` | `tool_id`, `version`, `description`, `input_schema`, `output_schema` (JSON Schema 2020-12), `annotations` (`side_effect`: `read`/`write`/`destructive`), `definition_hash`, `upstream_name`, `timeout_ms`, `max_output_bytes`, `default_approval` (`never`/`always`/`on_write`), `status` (`draft`/`published`/`deprecated`/`retired`), `published_at`, `published_by` | Drifted hash → tool blocked until a new version is published |
| `agents` | `id`, `tenant_id`, `name` (immutable), `owner_user_id`, `application_id`, `principal_id` (auth-service agent identity), `autonomy_tier`, `status`, `last_run_at` | Inventory for retirement review |
| `agent_versions` | `agent_id`, `version`, `spec` (jsonb: instructions, graph type `react`/`supervisor`/`plan_execute`, sub-agent refs, guard limits), `model_service_id` (→ `mm_services`), `spec_hash`, `eval_run_id`, `status`, `published_at`, `published_by` | Immutable; sub-agents referenced as `agent_id@version` |
| `agent_aliases` | `agent_id`, `name` (`DEFAULT` tracks latest; named aliases pinned), `routes` (jsonb list of {`version`, `weight`}), `moved_by`, `moved_at` | Move requires a passing eval unless overridden with an audit reason |
| `agent_tool_bindings` | `agent_version_id`, `tool_version_id` (pinned), `approval_mode` (overrides tool default, never weaker), `arg_constraints` (jsonb), `credential_mode` (`none`/`platform`/`tenant`/`user_delegated`) | Empty binding set = no tools (deny-all) |
| `credential_providers` | `id`, `tenant_id`, `tool_server_id`, `kind` (`api_key`/`oauth2_client_credentials`/`oauth2_auth_code`/`token_exchange`), `client_id`, `client_secret_enc`, `auth_url`, `token_url`, `scopes`, `audience` | Tenant-level OAuth client config |
| `credentials` | `id`, `tenant_id`, `provider_id`, `agent_id` (nullable), `user_id` (nullable), `access_token_enc`, `refresh_token_enc`, `scopes`, `issuer`, `audience`, `expires_at`, `revoked_at` | Unique (`tenant_id`, `provider_id`, `agent_id`, `user_id`); released only to the matching agent+user |
| `threads` | `id`, `tenant_id`, `user_id`, `agent_id`, `title`, `created_at` | Fronts the LangGraph checkpoint tables |
| `runs` | `id`, `tenant_id`, `application_id`, `user_id`, `agent_id`, `agent_version`, `alias`, `thread_id`, `parent_run_id`, `status` (`queued`/`running`/`requires_action`/`completed`/`failed`/`cancelled`/`expired`), `limits` (jsonb), `input_tokens`, `output_tokens`, `tool_calls`, `sandbox_seconds`, `cost`, `trace_id`, `idempotency_key`, `is_eval`, `error`, `started_at`, `ended_at` | One row per invocation |
| `run_steps` | `run_id`, `seq`, `type` (`llm`/`tool`/`handoff`/`approval`), `tool_version_id`, `tool_call_id`, `args_hash`, `status`, `latency_ms`, `tokens`, `span_id`, `side_effect_key` (`run_id`+`tool_call_id`) | Arguments are not stored here; see approvals |
| `approvals` | `id`, `tenant_id`, `run_id`, `step_seq`, `tool_version_id`, `arguments` (verbatim jsonb), `approver_scope`, `requested_at`, `expires_at`, `decided_by`, `decision`, `reason` | UI renders verbatim arguments, not an LLM summary |
| `eval_suites` / `eval_runs` | suite: `agent_id`, `cases` (jsonb), `thresholds`; run: `suite_id`, `agent_version`, `metrics` (jsonb), `passed`, `run_ids` | Gates alias moves |
| `registry_audit` | `entity_type`, `entity_id`, `action` (`publish`/`alias_move`/`grant`/`revoke`/`suspend`), `actor`, `before`, `after`, `at` | Append-only |
| `mm_models` (additions) | `tool_call_parser`, `supports_parallel_tool_calls`, `supports_strict_tools` | Gate for agent-version publish |

## 9. Roadmap with exit criteria

| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Foundations | Model tool-capability fields; vLLM flags per served model (`--enable-auto-tool-choice`, parser, strict level); semconv constants module; run-token and agent-principal design; ADR on gateway build-vs-agentgateway | Each tool-capable model passes a deterministic tool-call-accuracy golden set through `/chat/completions`, including parallel calls where flagged; ADR approved |
| 1. Governed core | Registry tables and publish flow with hash pinning; tool-gateway (MCP 2026-07-28 + 2025-11-25) with remote MCP and OpenAPI/HTTP adapters; Casbin grants and `tools/list` filtering; agent-runtime with declarative ReAct agents, Postgres checkpointer, runs API, SSE; PPU `tool_call`; span tree; egress proxy | Tenant A cannot list, call or bind tenant B's tools or agents (automated tests); a changed upstream definition blocks the tool until republish; no inbound key or JWT reaches any tool (verified at a test upstream); per-run token sum reconciles with PPU records; full trace tree visible in OpenSearch |
| 2. Trust and lifecycle | Approvals (pause/resume across restarts); credential vault, OAuth consent, RFC 8693 delegation; aliases with weighted canary; eval gate on alias move; supervisor multi-agent as a workflow spec; PII guardrail on gateway I/O; agent inventory and retirement flags | Approval pause survives a runtime-pod restart; a regressed version cannot take `prod`; delegated tokens are audience-bound and expire; vault credentials are inaccessible across agent/user pairs |
| 3. Code and long-running | Sandbox-service (gVisor or Kata) and code-tool adapter; `sandbox_seconds` meter; DBOS for scheduled and long side-effecting runs with idempotency keys; A2A AgentCard export and remote-agent tool type; trifecta check at agent publish | Sandbox cannot reach metadata, cluster-internal or non-allowlisted hosts; no cross-tenant sandbox reuse; a retried side-effecting step does not repeat its effect; trifecta agents require approval or are rejected |
| 4. Hosted custom agents (if product demands) | Tenant-supplied agent containers in VM-class isolation, token service outside the sandbox | Product decision first (see open questions) |

## 10. Decisions and trade-offs

**Declarative first, hosted code later.** Declarative agents need no sandbox and cover the POC's ReAct and supervisor patterns. Foundry runs them at no added charge. Hosted code agents are what AWS AgentCore Runtime offers. AWS's retreat from declarative action groups argues the other way, as does the trend at Salesforce and IBM toward declarative graphs. Both types end up shipping, so the question is order, not choice.

**Thin built gateway vs agentgateway.**
- *Building:* keeps tenancy, Casbin, PPU and vault logic in Python next to the existing services. MCP 2026-07-28 statelessness makes the proxy cheap.
- *agentgateway:* brings a mature Rust data plane with CEL. But it adds a new language and config-sync surface, and its token-exchange features may be commercial [unverified].
- *Revisit trigger:* measured gateway latency or throughput limits.

**Casbin vs Cedar.** Casbin covers allowlists and list filtering with the existing engine. Cedar adds analysable ABAC over arguments and provenance labels (CaMeL-style) and partial evaluation. Adopt Cedar only when such a rule is actually specified.

**LangGraph vs OpenAI Agents SDK.** LangGraph matches the POC, has the strongest Postgres checkpointer and native interrupts, and is MIT. The Agents SDK has a simpler loop and handoffs, but on vLLM Chat Completions it loses features and must have its tracing replaced. Supporting both doubles the compile targets for one spec. Pick LangGraph, and revisit if inference-service exposes `/v1/responses`.

**gVisor vs Kata.** gVisor needs no KVM but has compatibility and syscall overhead. Kata gives VM isolation but needs KVM-capable nodes, which DevOps must confirm.

**Protocol churn.** MCP, the registry API and the OTEL GenAI conventions are all pre-stable or recently broken. Store canonical internal shapes and translate at the edges.

## 11. What to change or discard from the POC

| POC element | Action | Reason |
|---|---|---|
| Uploaded Python tools stored on local disk (Open WebUI model) | **Discard** | Server-side code execution by design, with a CVE history in the same feature; local disk breaks multi-replica deployment and tenancy |
| `execute_python` with rlimits | **Discard**; replace with the phase-3 sandbox tool | Shared kernel; violates ASI05 intent |
| LangGraph ReAct and supervisor graphs | **Keep** as compile targets of the declarative spec | Same library as the recommended runtime |
| OpenAI Agents SDK variant | **Park** | Second compile target, pre-1.0, tracing export default, Responses-only features unavailable on vLLM |
| Tool definitions held in code or files | **Move** to `tool_versions` with hash pinning | Governance, versioning, audit |
| Conversation/state storage | **Replace** with the Postgres checkpointer under tenant-prefixed thread ids | Restart survival, HITL, isolation |
| Any direct model or tool calls from agent code | **Route** through inference-service and tool-gateway | Single enforcement, metering and tracing point |

## 12. Open product questions

1. Who may register tools: platform only, tenant admins, or any tenant user with a permission?
2. Are tenant-authored code tools in scope at all, and in which phase?
3. Are tenant-supplied hosted agent containers (phase 4) a requirement?
4. What are the PPU prices for `tool_call` and `sandbox_seconds`?
5. Are platform built-in tools (inference services as tools) billed as tool calls, as inference, or as both?
6. Who approves a paused tool call: the invoking user, a tenant role, or both? What happens on approval timeout?
7. Which third-party SaaS integrations need delegated user OAuth in the first release?
8. May agents that handle personal data call tools hosted outside India? Is jurisdiction tagging a hard policy or advisory?
9. Do tenants get a trace and eval UI? This decides whether Langfuse `ee` features or an OpenSearch-built view are needed.
10. What is the retention policy for prompts, tool I/O and run content, given DPDP erasure obligations covering OpenSearch?
11. Can agents and tools be shared across tenants (a marketplace), or are they strictly tenant-private plus platform-global?
12. Are scheduled or multi-day agents required, which would trigger DBOS or Temporal adoption?
13. Should tenant agents be callable externally over A2A?
14. How are autonomy tiers defined, and does each tier mandate approval or eval policy?
15. Are eval runs billed to the tenant?

## Conclusion

The hyperscalers' differentiation is no longer the agent loop. It is the gateway: who the agent is, which tools it may see, whose credential it uses, and who pays. AI Switch already has the multi-tenant identity, registry and metering primitives that AWS and Microsoft rebuilt for agents. The work is to extend them to two new principals (agent and tool) and one new resource (run), not to import a platform. The two places where the cheap choice is wrong are both in the POC. Uploaded server-side Python and rlimits "sandboxing" are precisely the design that Open WebUI's CVE history and OWASP ASI05 describe.

The remaining risk is standards churn. MCP's stateless redesign, a registry still in preview, and GenAI conventions at "Development" with a fresh round of renames mean any schema adopted now will move within a year. AI Switch should store its own canonical shapes, export standard formats at the edges, and treat interoperability as an adapter layer that is replaced, not migrated.
