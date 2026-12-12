# Enterprise Tool & Agent Registries and Agent Runtimes (AWS, Azure, Google, Databricks, Salesforce, ServiceNow, IBM), as of Dec 2026

Scope note: research run on 2026-12-12. AWS and Microsoft sources are primary docs updated in late 2026. Google rebranded Vertex AI as "Gemini Enterprise Agent Platform" (April 2026). Coverage of Salesforce, ServiceNow and IBM is thinner: their primary dev docs either refused automated fetch (developer.salesforce.com returned 403) or were only seen as search fragments. Gaps say where.

---

## Q1. Architecture: what components does each platform ship?

### Takeaway
The hyperscalers have all moved to the same set of parts: a managed **runtime** (an isolated sandbox per session), a **tool gateway** that exposes everything as MCP, an **agent identity** service with a token vault, **memory** (short and long term), a **policy** layer, **evaluation**, and OTEL-style **observability**. AWS sells each of these as a separately billed service. Microsoft and Google bundle them into "Foundry" and "Agent Platform". Bedrock Agents Classic is in maintenance mode, and new AWS customers are sent to AgentCore.

### Cited Findings
**AWS Bedrock AgentCore**
- Runtime is "a secure, serverless and purpose-built hosting environment for deploying and running AI agents or tools". It is framework-agnostic (LangGraph, Strands, CrewAI, custom), works with any model, and speaks MCP and A2A — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- There are two compute types. **microVMs** are serverless sessions. **Instances** are AWS-managed EC2 in the customer's account and support multi-day sessions, GPUs, and several agents on one instance. Sessions last up to 8 h on microVMs and up to 14 days on Instances — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- Other Runtime features: 100 MB payloads, HTTP plus WebSocket bidirectional streaming, persistent filesystem across session stop/resume, and MCP/A2A/AG-UI server hosting. A "V2" platform version starts agents from a snapshot for fast cold starts — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- Gateway is "a single, secure access point for an agent to reach tools, other agents, and models". It has three target categories: **MCP** (aggregated into one virtual MCP server), **HTTP** (passthrough to agents/A2A), and **Inference** (LLM routing by the `model` field across Bedrock, OpenAI, Anthropic) — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)
- Other services, each priced separately: Identity, Memory (short and long term), Code Interpreter, Browser, Policy, Evaluations, and Observability (billed through CloudWatch) — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- Policy in AgentCore reached **GA in March 2026** — [AWS What's New](https://aws.amazon.com/about-aws/whats-new/2026/03/policy-amazon-bedrock-agentcore-generally-available)
- **Bedrock Agents is now "Bedrock Agents Classic"**: "You can no longer sign up for Amazon Bedrock Agents (now Amazon Bedrock Agents Classic)". Existing users can continue. New builds are pointed to AgentCore and the Strands Agents SDK — [Bedrock action groups](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-action-create.html)

**Microsoft Foundry Agent Service** (formerly Azure AI Foundry; Foundry Agent Service GA blog dated 2026-03-16 — [devblogs](https://devblogs.microsoft.com/foundry/foundry-agent-service-ga/))
- Three agent types. **Prompt-based** is declarative: model, instructions and tools. **Voice-based prompt** runs over a WebSocket with Voice Live. **Hosted** agents are containerised agents built in code on any framework and deployed and managed by Foundry — [Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)
- **Toolbox** is a managed resource that packages a curated set of tools behind **one MCP-compatible endpoint**. Its four pillars are Build, Discover, Consume and Govern. It handles centralized credential injection and token refresh, applies RAI guardrails to tool inputs and outputs, and is versioned with a promotable default. Any MCP client can consume a toolbox, including LangGraph, GitHub Copilot and custom code — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- Tool types a toolbox can hold: MCP, web search, Foundry IQ (AI Search), code interpreter, file search, OpenAPI, A2A, browser automation, Fabric IQ, Work IQ, tool search, skills and reminder. Function calling, Bing grounding, computer use, image generation, SharePoint and Azure Functions are available only as direct tools — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- Hosted-agent sessions each run in their own **VM-isolated sandbox**, which holds no blueprint credential — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)

**Google Gemini Enterprise Agent Platform** (the successor to Vertex AI, launched 2026-04-23)
- "All future Vertex AI services and roadmap updates will be delivered exclusively through Agent Platform" — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- **Build** pieces: Agent Studio (low-code, exports to ADK), the ADK (code-first, now graph-based for sub-agent networks), Workspaces (sandboxed bash and files), Agent Garden (prebuilt templates), and batch or event-driven agents triggered from BigQuery and Pub/Sub — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- **Scale** pieces: Agent Runtime with sub-second cold starts, long-running agents that run "for days while maintaining state", Agent Sandbox (for code and computer use), Memory Bank with Memory Profiles, and Sessions with custom session IDs mapped to CRM or database records — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- **Govern** pieces: Agent Identity, Agent Registry, Agent Gateway (enforces policy and applies Model Armor), Agent Anomaly Detection (statistics plus LLM-as-judge), Agent Threat Detection, and an Agent Security dashboard built on Security Command Center — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- **Optimize** pieces: Agent Simulation (synthetic users and virtualized tools), Agent Evaluation (multi-turn autoraters on live traffic), Observability, and Agent Optimizer (clusters failures and suggests instructions) — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- Agent Runtime docs list Sessions, Memory Bank, a Feedback service, Code Execution, Example Store and evaluation. Supported frameworks: custom, LangChain, LangGraph, LlamaIndex, ADK, AG2 and A2A. Traffic can be routed through Agent Gateway, and PSC-I gives VPC access. Per-service support for VPC-SC, CMEK, data residency and HIPAA is listed; Example Store lacks VPC-SC and CMEK — [Agent Runtime overview](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/agent-engine/overview)
- Agent Registry and Agent Gateway reached **GA in June 2026**. Agent Gateway can associate up to two registries (one global, one regional). A September 2026 note adds VPC-SC enforcement — [Agent Platform release notes](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes)

**Databricks**
- Tools come from three sources: Databricks-provided MCPs (Genie One, Databricks SQL, GitHub, Slack and others), external MCP servers registered through the MCPs UI, and custom MCP servers (including REST APIs wrapped via Databricks Apps templates). **Unity Gateway** "controls access, manages credentials, and monitors usage" — [Databricks agent tools](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-tool)
- Agents can run on **Databricks Apps** (MLflow AgentServer) or on **Model Serving** endpoints, and each has its own auth docs — [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)

**Salesforce Agentforce**
- **Agent Script** is a declarative language that compiles to an "Agent Graph" specification, which the **Atlas Reasoning Engine** consumes. It mixes deterministic logic with natural-language prompts — [Salesforce Dev blog, Agent Script](https://developer.salesforce.com/blogs/2025/10/introducing-hybrid-reasoning-with-agent-script); [Agent Script reference](https://developer.salesforce.com/docs/ai/agentforce/guide/ascript-reference.html)
- Atlas is described as a ReAct-style planner. Since April 2026 the docs call topics **"subagents"**, and the Topic Selector is now the **"Agent Router"** — [Salesforce legacy guide](https://www.salesforce.com/ap/agentforce/legacy-guide/); [Levels of determinism](https://www.salesforce.com/agentforce/levels-of-determinism/)
- The new Agentforce Builder has Canvas and Script views and Agent Previews for tracing reasoning — [Salesforce Admins blog](https://admin.salesforce.com/blog/2026/build-with-confidence-inside-the-new-agentforce-builder)

**ServiceNow**
- AI Control Tower and AI Agent Fabric launched at Knowledge 2025 (May 2025). Fabric is built on A2A and MCP — [ServiceNow press release](https://newsroom.servicenow.com/press-releases/details/2025/ServiceNow-Launches-AI-Control-Tower-a-Centralized-Command-Center-to-Govern-Manage-Secure-and-Realize-Value-From-Any-AI-Agent-Model-and-Workflow/default.aspx); [The New Stack](https://thenewstack.io/servicenow-launches-a-control-tower-for-agents/)
- Newer pages call this **Action Fabric**. It has three parts. The **MCP Server Console** exposes ServiceNow capabilities to external AI clients. The **MCP Client** lets ServiceNow agents reach external systems. **A2A** handles peer agents — [ServiceNow Action Fabric](https://www.servicenow.com/platform/action-fabric.html); [ServiceNow Community: Action Fabric explained](https://www.servicenow.com/community/servicenow-otto-articles/action-fabric-mcp-server-mcp-client-and-a2a-explained/ta-p/3557794)

**IBM watsonx Orchestrate**
- The ADK defines agents in YAML or JSON with name, kind, LLM, instructions, `tools: []` and `collaborators: []` (collaborators are sub-agents) — [watsonx Orchestrate ADK build agent](https://developer.watson-orchestrate.ibm.com/_releases/1.15.0/agents/build_agent); [Connect: onboard native agent](https://connect.watson-orchestrate.ibm.com/agent/onboard-native)
- Tools are Python functions, OpenAPI YAML, or agentic workflows — [ADK tools overview](https://developer.watson-orchestrate.ibm.com/tools/overview.md)
- The **Agent Catalog** is a governed marketplace of agents, collaborators and tools. Knowledge, Flows, Model Gateway, OpenAPI Tools and Langflow Tools cannot yet be onboarded to it for partner distribution — [Connect onboarding](https://connect.watson-orchestrate.ibm.com/agent/onboard); [IBM prebuilt catalog](https://www.ibm.com/products/watsonx-orchestrate/skills)
- Observability is provided through a Langfuse integration — [IBM Think tutorial](https://www.ibm.com/think/tutorials/ai-agent-observability-langfuse-watsonx-orchestrate)

### Inferences
- The hyperscaler stack maps directly onto AI Switch. Gateway (AgentCore Gateway / Foundry Toolbox / Google Agent Gateway) maps to APISIX plus a tool-proxy service. Identity maps to auth-service. Registry maps to the model+service registry. Inference target maps to the existing `/chat/completions` proxy. AgentCore Gateway's "Inference target" shows that routing LLM traffic through the same gateway as tools is the accepted pattern.
- SaaS vendors (Salesforce, ServiceNow, IBM) treat the agent as a configuration over their own platform's actions. Their agent model leans toward declarative graphs with deterministic steps (Agent Script, IBM YAML) more than containers.

### Gaps
- AgentCore Memory, Code Interpreter, Browser and Evaluations architecture pages were not fetched. Only their pricing units are confirmed. Memory "strategies" (semantic, summary, user-preference) are known from training data but not verified this session.
- Google GA/preview status per component (Runtime, Memory Bank, Sandbox, Simulation) was not confirmed. The launch blog doesn't state it.
- Databricks: Agent Bricks, the Mosaic AI Agent Framework's Model Serving deployment, and UC-registered model versions/aliases were not confirmed this session.
- I found no source on "Agent 365" as a registry. Microsoft docs reference the Entra admin center agent inventory instead (see Q3).

---

## Q2. What is the exact schema of a tool and an agent; how are versions, aliases and lifecycle handled?

### Takeaway
Every hyperscaler uses **immutable numbered versions plus a mutable pointer** (AWS "endpoint", Microsoft "default version"/application, Google registry resource). In AWS, any update to an agent runtime creates a new version. Tools are normalised to the **MCP tool shape** (name, description, input JSON schema). Registries hold *pointers* to tool servers, not tool code. Google explicitly does not introspect external MCP servers. AWS Gateway does synchronise them.

### Cited Findings
**AWS AgentCore Runtime versioning**
- "Each update to the AgentCore Runtime creates a new version with a complete, self-contained configuration". "Versions are immutable once created". V1 is created automatically — [Runtime versioning](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.html)
- The `DEFAULT` endpoint automatically tracks the latest version. Named endpoints (for example PROD) are pinned and must be updated explicitly with `update_agent_runtime_endpoint(agentRuntimeId, endpointName, agentRuntimeVersion)`. Protocol, container image and network changes each create a new version — [Runtime versioning](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.html)
- Endpoint states: `CREATING`, `CREATE_FAILED`, `READY`, `UPDATING`, `UPDATE_FAILED`. Version and endpoint listing APIs: `ListAgentRuntimeVersions`, `ListAgentRuntimeEndpoints` — [Runtime versioning](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.html)

**AWS Gateway tool model**
- MCP target types are Lambda, API Gateway REST APIs, **OpenAPI specs** (REST translated to MCP), **Smithy models**, remote **MCP servers** (tools required; prompts and resources optional), integration-provider templates, and built-in connectors — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)
- MCP targets support **capability synchronization** (the gateway discovers what the server advertises), **semantic tool search**, and target-level 3LO OAuth. HTTP targets support none of these — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)
- Gateway policies validate against a Cedar schema "automatically generated from the Gateway's MCP tool manifest" — [AgentCore policy schema constraints](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-schema-constraints.md)

**AWS Bedrock Agents Classic action groups (legacy)**
- An action group (for example `BookHotel`) groups actions (`CreateBooking`, `GetBooking`, `CancelBooking`). For each action you define the parameters to elicit from the user and how fulfilment is handled — [Bedrock action groups](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-action-create.html)

**Microsoft Foundry**
- Agents are referenced as `<agent_name>:<version>`. The name cannot be changed after creation — [Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)
- "Each version of an agent is immutable after you save it". Unsaved drafts are playground-only. Versions can be compared by setup, chat output and YAML definition. Requests can be directed to specific versions for rollback — [Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)
- A tool must be fully configured (auth and connection) before the agent version can be saved — [Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle)
- Toolbox versioning: "Create and test a new toolbox version, then promote it to default". Consuming agents pick up the promoted version without code changes. **Skills** (preview) are "versioned and immutable" and are attached to a toolbox by version — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- MCP tool fields seen in samples: `server_label`, `server_url`, `allowed_tools` (an empty list means *all* tools, not none), `require_approval` (for example `"always"`), and `project_connection_id` for credentials — [Foundry MCP tool](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/model-context-protocol)
- Publishing: earlier docs say publishing a version creates an **Agent Application** with a stable URL, and new versions get 100% of traffic. API keys are not supported for invocation; Entra ID is required — [Publish agent](https://learn.microsoft.com/en-my/Azure/foundry/agents/how-to/publish-agent); [Agent applications](https://learn.microsoft.com/azure/foundry/agents/how-to/agent-applications). The Dec 2026 identity doc calls Agent Applications **legacy** and points to a migration to "the new agent endpoint and publishing experience" — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity); [Migrate agent applications](https://learn.microsoft.com/en-gb/azure/foundry/agents/how-to/migrate-agent-applications). These sources conflict on whether Agent Applications are current.

**Google Agent Registry**
- It is "a centralized catalog for storing, discovering, and governing MCP servers, tools, standalone skills, and AI agents". Manually registered assets get a **writable resource** plus a **read-only discovery resource** — [Agent Registry data model](https://docs.cloud.google.com/agent-registry/data-model); [Key concepts](https://docs.cloud.google.com/agent-registry/concepts)
- Google Cloud MCP-enabled APIs and Cloud Run services deployed with the MCP flag register automatically. External MCP servers are registered with `gcloud agent-registry services create`, and the registry records the endpoint without inspecting the server's tools — [Register MCP servers](https://docs.cloud.google.com/agent-registry/register-mcp-servers)
- For A2A agents, skills are pulled automatically from the agent card (`agent-card.json`) — [Agent Registry data model](https://docs.cloud.google.com/agent-registry/data-model)
- **Apigee API hub** syncs MCP tool and server metadata into Agent Registry, on by default. Turning the sync off removes previously synced content — [Manage Agent Registry integration](https://docs.cloud.google.com/apigee/docs/apihub/manage-agent-registry-integration). Cloud API Registry, a separate product, uses API hub metadata to discover and *enable* MCP servers before agents can use them — [Cloud API Registry overview](https://docs.cloud.google.com/api-registry/docs/overview)

**Databricks**
- MCP Services (external servers and built-in `system.ai.*`) are **Unity Catalog securables**. UC functions exposed as tools require `EXECUTE`, and callers also need `USE CATALOG` and `USE SCHEMA` — [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)
- Agent resources (serving endpoints, Genie spaces, SQL warehouses, UC securables, Lakebase, MLflow experiments) are declared in `databricks.yml` or the UI. Adding one requires `Can Manage` on both the resource and the app — [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)

**Salesforce**
- Actions carry instructions plus typed inputs with natural-language descriptions. "Reasoning actions" are tools the LLM picks by description. Script actions run deterministic steps such as a flow or a transition to another subagent — [Agent Script reference](https://developer.salesforce.com/docs/ai/agentforce/guide/ascript-reference.html)

### Inferences
- The AWS model (every update is a new immutable version, `DEFAULT` tracks latest, named endpoints are pinned) is almost the same as AI Switch's "versioned immutable publish" for models and services. The cheapest design is to reuse that registry pattern for `agent` and `tool` entities and add a named alias/endpoint table.
- The Foundry `allowed_tools=[]`-means-all behaviour is a footgun worth *not* copying. Treat an empty allowlist as deny-all.
- Generating the authorization schema from the tool manifest (AgentCore Cedar) means every tool registration should store its input JSON schema in a canonical MCP shape. Policy and UI can then derive from it.

### Gaps
- Bedrock Agents Classic DRAFT/version/alias semantics and the `RETURN_CONTROL` executor were not verified this session (the page fetched only lists sub-topics).
- Salesforce metadata types (Bot, BotVersion, GenAiPlannerBundle, GenAiPlugin, GenAiFunction) and agent version activation could not be verified: developer.salesforce.com agent-dx returned 403.
- Google Agent Registry versioning fields were not seen. The data-model page was only seen as a search fragment.
- ServiceNow agent/tool record schema: no source found.

---

## Q3. How is "agent acts on behalf of user" implemented?

### Takeaway
Two patterns are now standard. (1) The agent has its **own workload identity** (AWS workload identity / IAM Agent identity; Entra Agent ID blueprint → identity; Google IAM agent identity). (2) A platform **token exchange / token vault** mints a downstream token, either app-only for the agent or **delegated** for the user. The vault stores tokens keyed to the agent+user pair. Agent code never holds the root credential.

### Cited Findings
**AWS AgentCore Identity**
- An **agent identity** is a workload identity with agent attributes. Agents "authenticate as themselves rather than impersonating users, supporting delegation-based access patterns". An **agent identity directory** is the governance unit per account/region — [Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)
- **Agent access token**: "An AWS-signed token that contains both workload identity and user identity information… created through the token exchange process" — [Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)
- **Token vault**: stores OAuth tokens and API keys. "Credentials can only be accessed by the specific agent and user combination that originally obtained them" — [Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)
- Grant types: **2LO** (client credentials, machine-to-machine) and **3LO** (authorization code with user consent). A **resource credential provider** handles the flows and refresh — [Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)
- A **consent portal** is AWS-hosted. It authenticates end users against an OIDC IdP, gathers consent before downstream access, attaches to a JWT-inbound Gateway, and keeps OAuth server-side — [Identity terminology](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/identity-terminology.html)
- Runtime inbound auth integrates with corporate IdPs (Okta, Entra ID, Cognito). Outbound auth reaches Slack, Zoom or GitHub "on behalf of users or autonomously (using either OAuth or API keys)" — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- Gateway inbound authorizer options: OAuth JWT, IAM SigV4, "authenticate only" (validate the token and leave authorization to the target), or none. Outbound: Lambda and Smithy targets use the gateway's execution role. OpenAPI and MCP targets use a credential provider (API key or OAuth), SigV4, or none — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)
- **IAM Agent and workload identity (Preview)** gives the gateway a verifiable identifier, built from a template, in a customer-owned namespace. It appears in role sessions as `aws:OriginIdentity/Subject`, `/Issuer`, `/SubjectType=workload` and `/WorkloadIdentityTemplateArn`, and CloudTrail records it — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html)

**Microsoft Entra Agent ID in Foundry**
- An **agent identity blueprint** is the parent template. An **agent identity** is "a special service principal" under the blueprint, and the blueprint is authorized to impersonate it — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- In the current model, creating an agent provisions its own blueprint plus a default-instance identity, and **new versions keep that identity**. Role grants therefore survive versioning. New identities start with zero permissions — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- The blueprint's federated credential trusts a Microsoft first-party app, so no client secret exists. "Foundry projects, agent code, and the project managed identity never hold the credential" — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- The runtime token exchange has four steps: (1) the service authenticates as the blueprint; (2) Entra issues an agent-identity token; (3) the service exchanges it for a token scoped to the downstream **audience**; (4) it passes the token to the MCP/A2A endpoint, which checks RBAC — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- Access is either **application-only** (the agent's own authority) or **delegated** (on behalf of the signed-in user, which needs both agent permission and user access). Delegated OBO via `AgentOnBehalfOfUser` is listed for Work IQ, Azure DevOps MCP, Databricks Genie MCP, Fabric IQ and others. "Agent identity acting on behalf of the user is in **preview**" — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- Hosted-agent code gets tokens only through a hosted-agent token service that runs outside the sandbox and identifies the calling session — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
- Toolbox does centralized auth "using Microsoft Entra ID and **OAuth identity passthrough**" — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- Agent identities appear in the tenant-wide inventory in the Entra admin center, alongside Copilot Studio agents. They support Conditional Access, Identity Protection, network access, and owner/sponsor/expiration governance. Entra sign-in logs record "on behalf of which user" for delegated calls — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)

**Google**
- Agent Identity gives "each agent a unique cryptographic ID" mapped to authorization policies — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- Agent Runtime access options: IAM agent identity, service accounts, API keys and OAuth clients. Sessions and Memory Bank access is controlled with **IAM Conditions** — [Agent Runtime overview](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/agent-engine/overview)

**Databricks**
- **App authorization** (the default) runs as a service principal, and all users share its permissions. **User authorization** (Public Preview, admin-enabled) runs as the user. The user's token is **downscoped** to the app's declared API scopes and delivered in the `x-forwarded-access-token` header per request. Code must call `get_user_workspace_client()` inside the invoke/stream handler. The two modes can be mixed per resource — [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)

**Salesforce / ServiceNow / IBM**
- No primary-source detail retrieved on the Agentforce "agent user" or OBO model (see Gaps).

### Inferences
- For AI Switch, the AWS model is the closest fit: auth-service issues a per-agent **workload identity**, plus an "agent access token" that carries both `agent_id` and `user_id`/`tenant_id`. A token-vault table keyed on `(tenant_id, agent_id, user_id, credential_provider)` holds third-party OAuth tokens. Agent code never sees the raw refresh token.
- The Databricks "downscope the user's token to the declared scopes and pass it per request" approach is the smallest workable OBO mechanism. It fits APISIX forward-auth (`/auth/validate`), which can inject a downscoped header.
- The Microsoft rule that "identity survives versions, starts with zero grants" fits immutable versioning. Bind grants to the agent, not to the agent version.

### Gaps
- Salesforce Agentforce running user / agent user permission sets: not found (search returned none, and the dev docs returned 403).
- ServiceNow and IBM credential handling for tools: not found.
- Google Agent Identity implementation (SPIFFE vs IAM principal format) is not stated in the sources fetched.

---

## Q4. How are tools governed: catalog, approval, allowlists, policy engines?

### Takeaway
Governance lives at the **gateway** and has three layers: (a) a registry or catalog of approved tools; (b) per-call authorization by a policy engine (AWS **Cedar**, GA March 2026), which also **filters `tools/list`**; (c) human-in-the-loop approval on risky tools (Foundry `require_approval`, ServiceNow AI Control Tower approval). Google and Microsoft also apply content guardrails (Model Armor, RAI) to tool inputs and outputs at the gateway or toolbox.

### Cited Findings
- **AgentCore Policy (Cedar)**: the Gateway validates the JWT first, then the Cedar engine checks the request. Policies attach to a **policy engine**, and every gateway associated with that engine is governed by them when the scope matches — [AgentCore Policy core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-core-concepts.md); [AWS ML blog: Policy and Lambda interceptors](https://aws.amazon.com/blogs/machine-learning/secure-ai-agents-with-policy-and-lambda-interceptors-in-amazon-bedrock-agentcore-gateway/)
- On `tools/list`, the gateway uses Cedar **partial evaluation** to drop actions that would always be denied. Agents never see forbidden tools — [AWS Security blog: why Cedar](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/)
- Policies can be authored in natural language and converted to Cedar — [AWS What's New (Policy GA)](https://aws.amazon.com/about-aws/whats-new/2026/03/policy-amazon-bedrock-agentcore-generally-available)
- Policies naming a specific gateway ARN need a two-phase deploy: gateway first, then policy — [Policy getting started](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-getting-started.md)
- AgentCore Gateway also supports Lambda **interceptors** for request/response inspection — [AWS ML blog](https://aws.amazon.com/blogs/machine-learning/secure-ai-agents-with-policy-and-lambda-interceptors-in-amazon-bedrock-agentcore-gateway/)
- **Foundry MCP approval**: `require_approval="always"` makes the run emit `mcp_approval_request` items. The client returns `mcp_approval_response(approval_request_id, approve)` in the same conversation to continue. Guidance: treat provider tool descriptions as untrusted, restrict with `allowed_tools`, require approval for write ops, and log approvals — [Foundry MCP tool](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/model-context-protocol)
- Foundry Toolbox: guardrails (RAI policies) on tool inputs and outputs at the toolbox level. **Tool search** hides tools behind two meta-tools, `tool_search` and `call_tool`, with pinning and auto-pinning — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- Google Agent Registry indexes agents, tools and skills "so only approved assets are available". Agent Gateway enforces security policies and Model Armor (prompt injection, data leakage) — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform)
- Databricks: tools are UC securables (GRANT `EXECUTE` and so on). Unity Gateway controls access and monitors usage — [Databricks agent tools](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-tool); [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)
- ServiceNow **AI Control Tower**: AI Stewards "discover, approve, monitor, and pause AI agent connections". The **Universal MCP Client always enforces Control Tower approval at runtime, and revocation is immediate**. The AI Agent Studio MCP client supports AI Gateway enforcement only when servers are managed in Control Tower, and this is "not on by default" — [ServiceNow Community: Action Fabric explained](https://www.servicenow.com/community/servicenow-otto-articles/action-fabric-mcp-server-mcp-client-and-a2a-explained/ta-p/3557794)
- Salesforce **Einstein Trust Layer**: CRM grounding, data masking, toxicity detection on outputs, audit trail, and zero-data-retention agreements with LLM providers — [Agentforce Trust Layer](https://developer.salesforce.com/docs/ai/agentforce/guide/trust.html); [Agentforce privacy FAQ](https://www.salesforce.com/en-us/wp-content/uploads/sites/4/documents/legal/Privacy/agentforce-privacy-FAQ.pdf). One Trailhead unit says **data masking is currently disabled for agents** — [Trailhead: Trust Layer](https://trailhead.salesforce.com/content/learn/modules/the-einstein-trust-layer/meet-the-einstein-trust-layer)
- IBM Agent Catalog is a "governed marketplace" for agents and tools — [Connect onboarding](https://connect.watson-orchestrate.ibm.com/agent/onboard)

### Inferences
- The pattern to copy is the **gateway as the single enforcement point**: authenticate, then policy-evaluate per `(principal, action=tool, resource, context)`, then filter `tools/list` by the same policy. AI Switch already has APISIX forward-auth plus Casbin in auth-service. A Casbin rule keyed on `(tenant, agent, tool)` gives allowlist and `tools/list` filtering without adopting Cedar. Cedar's partial evaluation is the differentiator if attribute-based conditions on tool arguments are needed.
- HITL approval should be a **protocol-level pause** (request item → response item in the same conversation/session), as in Foundry, not a side channel. This needs a durable session store.

### Gaps
- Exact Cedar entity schema for AgentCore (principal/action/resource types) was not fetched.
- Google Agent Gateway policy language: not found.
- Salesforce per-action permission gating: not found.

---

## Q5. Runtime model, memory, observability and evaluation

### Takeaway
Isolation is **one microVM/VM sandbox per session** (AWS and Microsoft explicitly), terminated and sanitised at session end. Long-running work is either hours-long sessions (AWS 8 h on microVMs) or multi-day agents (AWS Instances, 14 days; Google "days"). Memory splits into short-term (session events) and long-term (extracted records). Observability is trace-based (CloudWatch/OTEL, Application Insights, Cloud Trace). Evaluation is LLM-judge based and runs both offline and on live traffic.

### Cited Findings
- AWS: "each user session runs in a dedicated microVM with isolated CPU, memory, and filesystem… After session completion, the entire microVM is terminated and memory is sanitized" — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- AWS: CPU is not billed during I/O wait (for example, waiting on an LLM). In V2, idle memory is reclaimed after 120 s. Managed session storage is in **public preview** — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- AWS Runtime built-in tracing captures "reasoning steps, tool invocations, and model interactions". Observability is billed through CloudWatch — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html); [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- AWS Memory billing units show the model: short-term **events** (12–64 KB per event, TTL-based storage) and long-term **records** extracted by "built-in strategies" or self-managed — [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
- Microsoft: tracing (**preview**) and evaluation (**preview**) inspect tool inputs and outputs and latency. An agent optimizer auto-tunes instructions — [Development lifecycle](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/development-lifecycle). The Toolbox MCP endpoint supports long-running tools via **MCP tasks** (preview) — [Foundry MCP tool](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/model-context-protocol)
- Google: Sessions store history with custom session IDs. Memory Bank "generates and curates long-term memories", with Memory Profiles for low-latency recall. Evaluation uses multi-turn autoraters on live traffic. Simulation uses synthetic users and virtualized tools — [Google Cloud blog](https://cloud.google.com/blog/products/ai-machine-learning/introducing-gemini-enterprise-agent-platform). A Feedback service shows user feedback next to traces in Cloud Trace — [Agent Runtime overview](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/agent-engine/overview)
- Salesforce: Agent Previews in Builder trace reasoning — [Salesforce Admins blog](https://admin.salesforce.com/blog/2026/build-with-confidence-inside-the-new-agentforce-builder)
- IBM: Langfuse-based observability (tool calls, latency, errors) — [IBM Think tutorial](https://www.ibm.com/think/tutorials/ai-agent-observability-langfuse-watsonx-orchestrate)

### Inferences
- AI Switch already sends OTEL traces through Kafka to OpenSearch. Adding agent spans (`agent.invoke` → `llm.call` / `tool.call`, with `agent_id`, `agent_version`, `tool_id`, `session_id`) matches what every vendor exposes. No new observability backend is needed.
- A microVM per session is the hyperscaler standard for *running arbitrary customer agent code*. If AI Switch hosts only declarative (prompt-type) agents first, as Foundry's prompt agents and Salesforce Agent Script do, no sandbox is needed in phase 1. Sandboxing is needed only for hosted or code agents and a code-interpreter tool.

### Gaps
- Exact AgentCore Memory strategy types and APIs; Google Memory Bank scoping (by user_id/app). Not verified this session.
- Microsoft hosted-agent max session duration: not found.

---

## Q6. What do they meter and charge per?

### Takeaway
Units are **compute-seconds for runtime** (vCPU-h and GB-h, with I/O wait free on AWS), **per-call for gateway and identity**, **per-request for policy**, **per-event/record/retrieval for memory**, and **model tokens billed separately**. Microsoft charges nothing extra for prompt/workflow agents (tokens plus tools only). Hosted containers are billed as vCPU-h and GiB-h.

### Cited Findings
- **AWS AgentCore** (all from [AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)):
  - Runtime microVM v2 arm: $0.1276/vCPU-h and $0.0169/GB-h. x86: $0.1505 and $0.0199. Committed-baseline discounts are available.
  - Runtime Instances: EC2 rate plus a management fee (shown as 12% of On-Demand, 7.8% for G-series).
  - Browser and Code Interpreter: $0.0895/vCPU-h and $0.00945/GB-h, per second with a 1 s minimum. Idle and I/O wait are free.
  - Gateway: $0.005 per 1,000 invocations, $0.025 per 1,000 Search API calls, $0.02 per 100 indexed tools per month.
  - Identity: $0.010 per 1,000 token or API-key requests for non-AWS resources. Free when used through Runtime or Gateway.
  - Policy: $0.000025 per authorization request. Natural-language authoring costs $0.13 per 1,000 tokens.
  - Evaluations: $0.50 per 1,000 orchestration tasks, plus $0.20 per 1M input and $1.00 per 1M output tokens.
  - Memory: short-term ingestion $1.00/GB, retrieval $0.20/GB, storage $0.10/GB-month. Long-term $0.75 per 1,000 records per month (or $0.25 self-managed), retrieval $0.50 per 1,000.
  - Observability: CloudWatch rates.
- **Microsoft Foundry**: "no additional charge for creating or running Foundry-native agents using prompts and workflows". Model tokens, tools and Foundry IQ are billed separately. Hosted agents are billed as container vCPU-hours and GiB-hours, or on the customer's own AKS. Memory is billed separately for long-term, short-term and retrieval — [Foundry Agent Service pricing](https://azure.microsoft.com/pricing/details/foundry-agent-service/) (price values were not rendered in the fetched page)

### Inferences
- AI Switch already meters per use (tokens) with budgets. The minimal agent addition is three meter types: **tool_call** (count per tool per tenant), **agent_session_seconds** (only if hosting code agents), and **memory_records/retrievals**. The AWS "identity free when used via runtime/gateway" approach suggests not billing internal auth hops.

### Gaps
- Google Agent Platform pricing units: not retrieved.
- Salesforce Agentforce pricing (Flex Credits per action / per conversation): not retrieved this session.
- ServiceNow and IBM pricing units: not retrieved.

---

## Q7. Common patterns vs differentiators

### Takeaway
Shared patterns: an MCP-normalised tool gateway; immutable agent versions plus movable aliases; a first-class agent workload identity with a token exchange; policy and approval at the gateway; a microVM/VM per session; split short- and long-term memory; OTEL-style traces; LLM-judge evaluations. The vendors differ in policy language (Cedar), tool search, registry federation (Apigee → Agent Registry), data-governance-native tools (Unity Catalog), and deterministic agent scripting (Agentforce).

### Cited Findings
- **MCP is the universal tool wire format.** AWS Gateway aggregates targets into "a unified virtual MCP server" — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html). Foundry Toolbox is "a single MCP-compatible endpoint" — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview). The Google registry catalogs MCP servers — [Register MCP servers](https://docs.cloud.google.com/agent-registry/register-mcp-servers). Databricks tools are MCP servers — [Databricks agent tools](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-tool). ServiceNow Action Fabric is an MCP server plus client — [ServiceNow Action Fabric](https://www.servicenow.com/platform/action-fabric.html)
- **A2A for agent-to-agent**: AWS Runtime — [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html); Foundry A2A tool — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview); Google agent cards — [Agent Registry data model](https://docs.cloud.google.com/agent-registry/data-model); ServiceNow — [ServiceNow press release](https://newsroom.servicenow.com/press-releases/details/2025/ServiceNow-Launches-AI-Control-Tower-a-Centralized-Command-Center-to-Govern-Manage-Secure-and-Realize-Value-From-Any-AI-Agent-Model-and-Workflow/default.aspx)
- **Tool search for large catalogs**: AWS semantic tool search (billed per Search API call) — [Gateway core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-core-concepts.html); Foundry `tool_search`/`call_tool` meta-tools — [Toolbox overview](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/toolbox-overview)
- Differentiators:
  - AWS: Cedar with partial-evaluation filtering of `tools/list` — [AWS Security blog](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/)
  - Microsoft: the Entra tenant-wide agent inventory with Conditional Access — [Agent identity concepts](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity)
  - Google: Apigee API hub → Agent Registry sync, which turns the existing API catalog into the tool catalog — [Manage Agent Registry integration](https://docs.cloud.google.com/apigee/docs/apihub/manage-agent-registry-integration)
  - Databricks: tools as Unity Catalog securables, with user-token downscoping — [Databricks agent authentication](https://docs.databricks.com/aws/en/generative-ai/agent-framework/agent-authentication)
  - Salesforce: Agent Script compiled to an Agent Graph for hybrid deterministic and LLM reasoning — [Salesforce Dev blog](https://developer.salesforce.com/blogs/2025/10/introducing-hybrid-reasoning-with-agent-script)
  - ServiceNow: runtime-enforced approval and instant revocation of MCP connections in AI Control Tower — [ServiceNow Community](https://www.servicenow.com/community/servicenow-otto-articles/action-fabric-mcp-server-mcp-client-and-a2a-explained/ta-p/3557794)
- AWS deprecated its earlier action-group agent product (Bedrock Agents Classic, closed to new sign-ups) in favour of code-defined agents on AgentCore — [Bedrock action groups](https://docs.aws.amazon.com/bedrock/latest/userguide/agents-action-create.html)

### Inferences (for AI Switch design)
- **Registry**: add `tool` and `agent` kinds to the existing versioned registry. Copy these rules: an immutable version per publish, a named alias/endpoint pointer (`DEFAULT` = latest plus pinned named aliases), and identity and grants bound to the agent rather than the version.
- **Tool record (minimum fields, consistent across vendors)**: `tenant_id`, `name`, `description`, `input_schema` (JSON Schema, MCP shape), `source_type` (openapi | mcp_server | builtin | function), `endpoint`, `credential_provider_ref`, `auth_mode` (none | api_key | oauth_2lo | oauth_3lo_obo), `requires_approval`, `version`, `status`.
- **Gateway**: one MCP endpoint per tenant/agent that aggregates tool targets, enforces policy, and filters `tools/list` by policy. Route LLM calls through the existing `/chat/completions` proxy, the equivalent of AWS's "inference target".
- **Identity**: an agent workload identity in auth-service, a token vault keyed on `(tenant, agent, user, provider)`, and a token exchange that mints a short-lived token carrying both agent and user. Delegated (OBO) access stays opt-in per tool, since even Microsoft marks it preview.
- AWS's move from declarative action groups to code agents, against Salesforce and IBM's move *toward* declarative scripts, shows that both declarative and hosted-code agent types are needed. Foundry ships both (prompt vs hosted).

### Gaps
- No independent (non-vendor) benchmarks or production case studies were reviewed. All findings are vendor documentation or vendor blogs.
- Agent 365 (Microsoft) was not found in sources fetched this session.
