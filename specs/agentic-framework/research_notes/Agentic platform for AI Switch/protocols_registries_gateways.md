# Open protocols, registries and gateways for tools and agents (MCP, A2A, agent gateways): status as of Dec 2026

Research date: 2026-12-12. GitHub stats came from `gh api` on that date. Stars and latest releases are point-in-time.

## Q1. MCP spec: current version, authorization, elicitation, structured output, tasks, transport, governance

### Takeaway
The current MCP revision is **2026-07-28**. It is a breaking redesign: the core protocol is now **stateless**, with no `initialize` handshake and no `Mcp-Session-Id`. Version and capabilities travel in `_meta` on every request. The mandatory `server/discover` RPC replaces the handshake. Server-to-client requests (elicitation, sampling, roots) are replaced by a Multi Round-Trip Request (MRTR) pattern. Tasks moved out of core into an official extension. On auth, Dynamic Client Registration (DCR) is deprecated in favour of Client ID Metadata Documents (CIMD), and RFC 9207 issuer validation is added. MCP is governed by the Agentic AI Foundation (AAIF), a Linux Foundation directed fund. A gateway built today must target 2026-07-28 and keep 2025-11-25 compatibility for older clients.

### Cited Findings
- The current protocol version is **2026-07-28**. Versions are `YYYY-MM-DD` strings that change only on a breaking change. Each request declares its version in `_meta` key `io.modelcontextprotocol/protocolVersion`, and on Streamable HTTP also in the `MCP-Protocol-Version` header. On a mismatch the server returns `UnsupportedProtocolVersionError` listing the versions it supports. Revisions up to and including `2025-11-25` are the "handshake-based" ones. — [MCP Versioning](https://modelcontextprotocol.io/specification/versioning)
- Major changes in 2026-07-28, each with its SEP — [2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog):
  - Protocol-level sessions and the `Mcp-Session-Id` header are removed. `tools/list` and the other list results no longer vary per connection. Cross-call state uses server-minted handles passed as tool arguments (SEP-2567).
  - The `initialize`/`initialized` handshake is removed. `_meta` carries `protocolVersion` and `clientCapabilities`. Clients SHOULD send `clientInfo` and servers SHOULD send `serverInfo` (SEP-2575).
  - Servers MUST implement the new `server/discover` RPC (SEP-2575).
  - `subscriptions/listen` is a single long-lived POST stream for change notifications. It replaces both the GET endpoint and `resources/subscribe`.
  - `ping` and `logging/setLevel` are removed. Log level is set per request via `_meta`.
  - **Tasks** moved to an official extension, `io.modelcontextprotocol/tasks`. It uses polling via `tasks/get`, sends input via `tasks/update`, drops `tasks/list`, and lets servers return task handles without being asked (SEP-2663).
  - **MRTR** (SEP-2322): servers return `InputRequiredResult` (`resultType: "input_required"`) carrying `inputRequests`. The client retries the original request with `inputResponses`. This replaces server-initiated `elicitation/create`, `sampling/createMessage` and `roots/list`. Every result now carries `resultType`.
  - SSE resumability (`Last-Event-ID`) is removed. A broken stream means the client re-issues the request.
- Minor changes in 2026-07-28 — [changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog):
  - An `extensions` capability field is added.
  - **OpenTelemetry trace context** (`traceparent`, `tracestate`, `baggage`) is carried in `_meta` (SEP-414).
  - `Mcp-Method` and `Mcp-Name` headers are required on Streamable HTTP POSTs, so a gateway can route without parsing the body. `x-mcp-header` maps tool parameters to headers (SEP-2243).
  - `ttlMs` and `cacheScope` (public/private) are required on discover/list/read results (SEP-2549).
  - `inputSchema` and `outputSchema` accept any JSON Schema 2020-12 keyword, and `structuredContent` may be any JSON value (SEP-2106).
  - Authorization servers SHOULD send RFC 9207 `iss`, and clients MUST validate it (SEP-2468).
  - DCR clients must send `application_type` (SEP-837).
  - Client credentials are bound to the issuing authorization server (SEP-2352).
  - URL-mode elicitation's `elicitationId` and `notifications/elicitation/complete`, both introduced in 2025-11-25, are removed in favour of MRTR.
- Deprecated in 2026-07-28 (remaining for at least 12 months) — [changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog):
  - Roots, Sampling and Logging (SEP-2577). The suggested migration for Sampling is to call LLM provider APIs directly. For Logging it is stderr or OpenTelemetry.
  - The HTTP+SSE transport (SEP-2596).
  - **OAuth Dynamic Client Registration (RFC 7591)**, in favour of **Client ID Metadata Documents** (PR #2858).
- The AAIF migration post adds two extensions: **MCP Apps** (sandboxed-iframe UI) and **Tasks**, which has `tasks/get`, `tasks/update` and `tasks/cancel` with immutable terminal states. It also describes **Enterprise-Managed Authorization (EMA)**, which lets IT provision server access centrally, and incremental scope consent. Its key dates: RC in May 2026, final on 2026-07-28, and the earliest removal of deprecated features on 2027-07-28. The post was written at RC stage. — [AAIF blog](https://aaif.io/blog/mcp-2026-07-28-whats-changing-and-how-to-migrate)
- Governance:
  - Anthropic donated MCP to the AAIF, a Linux Foundation directed fund co-founded with Block and OpenAI, on 2025-12-09. This comes from secondary sources: a summary of [Wikipedia: MCP](https://en.wikipedia.org/wiki/Model_Context_Protocol) and [AAIF blog](https://aaif.io/blog/mcp-is-growing-up).
  - The spec uses a PR-based SEP process (SEP-1850) and a feature-lifecycle and deprecation policy (SEP-2596). — [changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)
- The spec repo `modelcontextprotocol/modelcontextprotocol` has about 9.9k stars and was active on 2026-12-11. — GitHub API (gh), [repo](https://github.com/modelcontextprotocol/modelcontextprotocol)

### Inferences
- **Statelessness:** an MCP gateway on 2026-07-28 can be a plain stateless HTTP proxy. Round-robin load balancing works, routing needs no session affinity, and `Mcp-Method`/`Mcp-Name` headers allow tool-level policy at the gateway without parsing JSON-RPC bodies. This lowers the cost of building on APISIX or FastAPI.
- **Elicitation and auth prompts:** MRTR means a gateway that needs user consent or third-party OAuth can return `input_required` instead of holding a server-to-client channel open.
- **OTEL:** `_meta` trace context propagation lines up with AI Switch's existing OTEL pipeline.
- **CIMD:** CIMD replacing DCR means an AI Switch authorization server should support CIMD. Clients identify themselves by an HTTPS URL that hosts their metadata, so no registration endpoint is needed.

### Gaps
- I did not fetch the 2026-07-28 authorization page itself. These items are therefore from memory of the 2025-06-18 and 2025-11-25 specs and were not re-verified for 2026-07-28:
  - the exact normative text on OAuth 2.1;
  - RFC 9728 Protected Resource Metadata;
  - RFC 8707 resource indicators;
  - the token-passthrough prohibition;
  - EMA (ID-JAG).
  - The changelog above confirms only the RFC 9207, CIMD, DCR and SEP-2352 items.
- I did not verify the date of the AAIF founding announcement against a primary LF press release.

## Q2. Official MCP Registry: server.json, namespaces and verification, sub-registries and private registries

### Takeaway
The official registry (`registry.modelcontextprotocol.io`, Go plus PostgreSQL) is a **metaregistry**: it points to npm, PyPI, OCI and remote URLs and hosts no code. It is still labelled **preview**. Its API is frozen at **v0.1**, and v1/GA has not happened. Namespaces are reverse-DNS and verified by GitHub OAuth or OIDC, DNS or HTTP. The model for enterprises is to run a **subregistry** that implements the same OpenAPI spec and ETLs or curates from the official one. The repo ships a Docker image (`ghcr.io/modelcontextprotocol/registry`) that can be self-hosted.

### Cited Findings
- **Status:** preview launch on 2025-09-08, with the warning "breaking changes or data resets may occur". The v0.1 API freeze began on 2025-10-24, and feedback will shape v1 for GA. — [registry README](https://github.com/modelcontextprotocol/registry)
- **Roadmap:** the roadmap note says the phase labels are out of date as of 2026-08-10. The backlog holds a UI and non-server entities such as clients. The following are explicitly out of scope: code hosting, quality rankings, curation, hosting servers, a commercial search engine, and tags/categories. — [docs/design/roadmap.md](https://github.com/modelcontextprotocol/registry/blob/main/docs/design/roadmap.md)
- **Repo activity:** releases are rapid. v1.8.24 to v1.8.26 all shipped on 2026-12-11. The repo has about 7.6k stars and is written in Go. GitHub reports the license as "Other" (NOASSERTION). — gh API, [releases](https://github.com/modelcontextprotocol/registry/releases)
- **Ecosystem vision:**
  - Two parts: (1) the **MCP registry spec**, an API that "allows anyone to implement a registry", and (2) the official hosted registry, which is the "authoritative repository for publicly-available MCP servers".
  - Registries are *metaregistries*. "Clients pull from subregistries", which add curation and metadata by ETL from the official registry. Smithery and PulseMCP are given as examples.
  - — [docs/design/ecosystem-vision.md](https://github.com/modelcontextprotocol/registry/blob/main/docs/design/ecosystem-vision.md)
- **API:** the OpenAPI spec is "MCP Server Registry API", version "2025-12-01". Paths are `/v0.1/servers`, `/v0.1/servers/{serverName}/versions`, `/v0.1/servers/{serverName}/versions/{version}`, `.../status` and `/v0.1/publish`. — [docs/reference/api/openapi.yaml](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/api/openapi.yaml)
- **server.json:**
  - The released schema is `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json`.
  - Top-level fields: `$schema`, `name` (reverse-DNS, e.g. `io.github.user/server`), `description`, `title`, `websiteUrl`, `repository{url,source,subfolder}`, `version`.
  - `packages[]` entries carry `registryType` (npm/pypi/oci…), `registryBaseUrl`, `identifier`, `version`, `transport{type}` and `environmentVariables[]` with `isRequired`/`isSecret`.
  - `remotes[]` entries carry `type` (`streamable-http`/`sse`) and `url`.
  - Custom metadata goes in `_meta` under the key `io.modelcontextprotocol.registry/publisher-provided`.
  - — [generic-server-json.md](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/server-json/generic-server-json.md)
- **Multi-tenant remote templates:** the 2025-12-11 schema added `{curly_brace}` URL template variables on remotes "to enable multi-tenant deployments", for example `https://{tenant_id}.api.example.com/mcp` with `variables.tenant_id.isRequired`. The draft schema also lets a URL start with a variable (`{baseUrl}/mcp`). — [server-json CHANGELOG](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/server-json/CHANGELOG.md)
- **Namespace verification:**
  - Methods: GitHub OAuth, GitHub OIDC (Actions), DNS verification (domain and subdomains) and HTTP verification. For example, `me.adamjones/...` requires proving control of `adamjones.me`.
  - Publishing goes through the `mcp-publisher` CLI, not by PR.
  - — [registry README](https://github.com/modelcontextprotocol/registry)
- **Self-hosting:** `make dev-compose` runs the registry with PostgreSQL. Images are on `ghcr.io/modelcontextprotocol/registry`, and you bring your own Postgres via `MCP_REGISTRY_DATABASE_URL`. Seeding can be a filtered subset of production or an offline file. — [registry README](https://github.com/modelcontextprotocol/registry)
- **Governance:** a Registry Working Group of four, with lead Rado Dimitrov (Stacklok) and members from PulseMCP, TeamSpark and Ravenmail. — [registry README](https://github.com/modelcontextprotocol/registry)
- **Consumers:**
  - Docker MCP profiles accept `https://registry.modelcontextprotocol.io/v0/servers/<id>` references. — [docker/mcp-gateway README](https://github.com/docker/mcp-gateway)
  - ContextForge supports federating MCP servers. — [ContextForge README](https://github.com/IBM/mcp-context-forge)

### Inferences
- For AI Switch: adopt the **server.json format and the v0.1 read API shape** for a tenant-scoped internal tool catalog, so standard MCP clients and tools can consume it. Build the tenancy and RBAC layer on top, because the official registry has no tenant, RBAC or private-visibility concept.
- Running the official Go binary as-is gives a single global namespace only. A per-tenant subregistry facade in the existing FastAPI registry service is probably a better fit than deploying it unmodified.

### Gaps
- I found no official doc on "private registry" auth (who can read) or per-tenant visibility. The ecosystem doc covers only public subregistries.
- License: GitHub reports "Other". I did not read the LICENSE file, which is probably MIT plus Apache for the spec but is unverified.

## Q3. A2A protocol and agent registries and discovery

### Takeaway
A2A reached **v1.0.0** on 2026-03-12, and v1.0.1 followed on 2026-05-28. It is Apache-2.0 and has about 26.9k stars. It moved from a standalone LF project into the **AAIF** (announced 2026-08-17), alongside MCP. The protobuf-defined AgentCard has the following:
- `supported_interfaces`, each with a URL, protocol binding (JSON-RPC, gRPC or HTTP+JSON), an optional **`tenant`** and a protocol version;
- skills with their own security requirements;
- five security scheme types;
- JWS-style signatures;
- an authenticated extended card.

Agent discovery beyond `/.well-known` is not standardised by A2A. AGNTCY's Directory (OASF records as OCI artifacts, an IETF draft) is the main OSS registry option, but it is small.

### Cited Findings
- **Versions:** latest is 1.0.0, with earlier 0.3.0, 0.2.6 and 0.1.0. The `A2A-Version` header carries Major.Minor, and an empty value means 0.3. An unsupported version returns `VersionNotSupportedError`. There are three bindings, JSON-RPC, gRPC and HTTP+JSON/REST, and custom bindings are allowed. Push-notification webhooks are plain HTTP+JSON. — [A2A spec](https://a2a-protocol.org/latest/specification/)
- **Releases:** v1.0.0 on 2026-03-12 and v1.0.1 on 2026-05-28. The repo `a2aproject/A2A` is Apache-2.0 with about 26.9k stars. — gh API, [releases](https://github.com/a2aproject/A2A/releases)
- **AgentCard** (from `specification/a2a.proto`) — [a2a.proto](https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto):
  - **Required fields:** `name`, `description`, `supported_interfaces[]`, `version`, `capabilities`, `default_input_modes`, `default_output_modes`, `skills[]`.
  - **Optional fields:** `provider{url,organization}`, `documentation_url`, `security_schemes` (map), `security_requirements`, `signatures[]`, `icon_url`.
  - **`AgentInterface`:** `url`, `protocol_binding` and `protocol_version` are required, and `tenant` is optional.
  - **`AgentCapabilities`:** `streaming`, `push_notifications`, `extensions[]{uri,description,required,params}` and `extended_agent_card`.
  - **`AgentSkill`:** `id`, `name`, `description` and `tags` are required. `examples`, `input_modes`, `output_modes` and **per-skill `security_requirements`** are optional.
  - **`AgentCardSignature`:** `protected` and `signature` are required, `header` is optional (JWS structure).
  - **`SecurityScheme`** is a oneof: APIKey, HTTPAuth, OAuth2, OpenIdConnect, MutualTls.
  - OAuth flows listed in the spec: AuthorizationCode, ClientCredentials, DeviceCode. — [A2A spec TOC](https://a2a-protocol.org/latest/specification/)
- **Tenancy:** `tenant` on requests is an opaque routing identifier. It must match the `tenant` of the selected AgentInterface. — [A2A spec](https://a2a-protocol.org/latest/specification/)
- **Extended Agent Card:** available when `capabilities.extendedAgentCard` is true. The client must authenticate with a scheme from the public card, and the extended card may list extra skills. — [A2A spec §3.1.11](https://a2a-protocol.org/latest/specification/)
- **Task states:** SUBMITTED and WORKING. Terminal states are COMPLETED, FAILED, CANCELED and REJECTED. Interrupted states are INPUT_REQUIRED and AUTH_REQUIRED. Terminal tasks accept no new messages. — [A2A spec](https://a2a-protocol.org/latest/specification/)
- **Governance:**
  - Google launched A2A in April 2025.
  - The LF launched the A2A project in June 2025 with AWS, Cisco, Google, Microsoft, Salesforce, SAP and ServiceNow. — [LF press release](https://linuxfoundation.org/press/linux-foundation-launches-the-agent2agent-protocol-project-to-enable-secure-intelligent-communication-between-ai-agents)
  - A2A joined the AAIF as a hosted project on 2026-08-17. — [AAIF blog: A2A joins AAIF](https://aaif.io/blog/a2a-joins-aaif); [Axios](https://axios.com/2026/08/17/a2a-agentic-ai-foundation-open-ai-standards)
- **AGNTCY Agent Directory Service (ADS):**
  - A distributed directory that stores agent records as **OASF records packaged as OCI artifacts**, with capability-based discovery. — [IETF draft-mp-agntcy-ads](https://datatracker.ietf.org/doc/draft-mp-agntcy-ads/); [AGNTCY dir v1 blog (2026-02-19)](https://blogs.agntcy.org/technical/2026/02/19/dir-v1.html); [arXiv 2509.18787](https://arxiv.org/abs/2509.18787v1)
  - Cisco Outshift runs a free multi-tenant SaaS version. — [Outshift blog](https://outshift.cisco.com/blog/agntcy-agent-directory-find-and-publish-ai-agents)
  - Repo sizes: `agntcy/dir` has about 213 stars and `agntcy/oasf` about 348, both Apache-2.0 and active in Dec 2026. — gh API
- **Registry survey:** an arXiv survey compares centralized, enterprise and distributed agent registries. — [arXiv 2508.03095](https://arxiv.org/html/2508.03095v3)
- **Agent cards in gateways:** ContextForge v1.1.2 and v1.1.3 added A2A Agent Card handling ("A2A Agent Card Refresh", 2026-12-09), and its DB has an `a2a_agents` table linked to virtual servers. — [ContextForge releases](https://github.com/IBM/mcp-context-forge/releases); [mcpgateway/db.py](https://github.com/IBM/mcp-context-forge/blob/main/mcpgateway/db.py)

### Inferences
- An AI Switch agent registry can store A2A AgentCards as the canonical agent descriptor:
  - Use `AgentInterface.tenant` for tenant routing.
  - Map per-skill `security_requirements` onto existing RBAC.
  - Sign cards with a platform JWS key for provenance.
- OASF/ADS is optional: it is heavyweight (OCI plus a distributed hash table) and has small adoption.

### Gaps
- I could not read spec §8.2 (Discovery), §8.4 (signing canonicalisation, which is believed to be RFC 8785 JCS plus JWS but unverified) or §14.3 (the well-known path). The page was truncated. The path is commonly `/.well-known/agent-card.json` but I did not verify it here.
- **Agent Name Service (ANS):** I found no reliable primary source in this pass.
- **Microsoft and Google agent registries** (Entra Agent ID, Vertex AI Agent Registry): not researched in this pass.

## Q4. Gateways: architecture, data model, auth, tenancy, filtering, RBAC, observability, license, maturity

### Takeaway
Overview of the options:

| Gateway | Fit for AI Switch |
|---|---|
| **agentgateway** (Rust, LF, Apache-2.0) | Technically strongest. Has MCP, A2A and LLM support, CEL RBAC down to `mcp.tool.name`, and OTEL. Token exchange and elicitation are documented mainly in Solo's enterprise docs. |
| **IBM ContextForge** (Python/FastAPI, Apache-2.0) | Closest in stack and data model: teams, visibility, RBAC roles, scoped API tokens, an encrypted per-user OAuth token vault, virtual servers bundling tools and A2A agents. |
| **LiteLLM** (MIT core plus a proprietary `enterprise/` folder) | Richest set of upstream-auth modes, including RFC 8693 OBO and ID-JAG, with key/team/org scoping. |
| **Microsoft mcp-gateway** (C#, MIT) | A Kubernetes control and data plane, already 2026-07-28-only. |
| **Docker MCP Gateway** (Go, MIT) | A developer and desktop tool with container-isolated servers. Not multi-tenant. |
| **Envoy AI Gateway** (now **Agent Router**, an AAIF project) | v1.x stable, with MCPRoute, OAuth/PRM and CEL authorization. |
| **Kong** | MCP plugins are Enterprise and partly tech preview. |
| **APISIX** | Has only `openapi-to-mcp` (3.19+). `mcp-bridge` was removed in 3.20. No MCP proxy or aggregation, no MCP OAuth, no tool RBAC. |
| **kagent** (Go, Apache-2.0, K8s) | An agent runtime framework, not a gateway. |

### Cited Findings

#### agentgateway (github.com/agentgateway/agentgateway)
- **Repo facts:** Rust, Apache-2.0, about 6.8k stars. Latest release v1.8.1 on 2026-12-01. The README states "Agentgateway is a Linux Foundation project". — gh API; [README](https://github.com/agentgateway/agentgateway)
- **Features (from the README):**
  - LLM gateway with OpenAI-compatible API, budget and spend controls, failover.
  - MCP gateway with tool federation, stdio/HTTP/SSE/Streamable HTTP, OpenAPI-to-MCP and OAuth.
  - A2A gateway.
  - Inference routing via the K8s Inference Gateway extensions (GPU, KV cache, LoRA aware).
  - Guardrails: regex, OpenAI moderation, Bedrock, Model Armor, webhooks.
  - Auth: JWT, API keys, OAuth.
  - "Fine-grained RBAC with CEL policy engine", rate limiting, OTEL metrics, logs and tracing.
  - Two deploy modes: standalone YAML or a K8s controller using Gateway API.
  - The README says "currently in active development".
- **MCP authorization:**
  - Policy CRD `AgentgatewayPolicy` (`agentgateway.dev/v1alpha1`) with `backend.mcp.authorization` CEL rules, for example `mcp.tool.name == "echo"` and `jwt.sub == "test-user" && mcp.tool.name == "add"`. — [testdata mcp-authz-require.yaml](https://github.com/agentgateway/agentgateway/blob/main/controller/pkg/agentgateway/plugins/testdata/backendpolicy/mcp-authz-require.yaml)
  - The RBAC resource types in `crates/agentgateway/src/mcp/rbac.rs` are tool, prompt, resource and task. — [rbac.rs](https://github.com/agentgateway/agentgateway/blob/main/crates/agentgateway/src/mcp/rbac.rs)
- **MCP authentication example:** agentgateway acts as the resource server. It validates against the authorization server's issuer, JWKS and audience and serves `/.well-known/oauth-protected-resource/...`. The example notes that "the current MCP Authorization spec primarily covers authentication and protected resource metadata". — [examples/mcp-authentication/README.md](https://github.com/agentgateway/agentgateway/blob/main/examples/mcp-authentication/README.md)
- **Token exchange and credential injection:** Solo's docs describe gateway-side "elicitation" built on token-exchange infrastructure. It obtains and stores a user's third-party credentials and injects them into the `Authorization` header. The docs also cover Virtual MCP, impersonation/delegation token exchange and Entra ID. These pages are in Solo's (commercial) agentgateway docs, so OSS vs enterprise availability is not confirmed. — [Solo docs: elicitations](https://docs.solo.io/agentgateway/latest/mcp/token-exchange/elicitations/overview/); [Solo docs 2.2.x security](https://docs.solo.io/agentgateway/2.2.x/security/)
- **Tenancy pattern:** an AAIF blog shows multi-tenancy by mapping a JWT claim to a tenant-prefixed target and backend, with MCP authorization attached at the MCP backend level in standalone mode. — [AAIF: governed MCP platform with agentgateway](https://aaif.io/blog/building-a-governed-mcp-platform-with-agentgateway)

#### IBM ContextForge (github.com/IBM/mcp-context-forge)
- **Repo facts:** Python, Apache-2.0, about 5.0k stars. Releases v1.1.2 (2026-11-25: "MCP Subscriptions, A2A Agent Cards, AWS SigV4, and Security Hardening") and v1.1.3 (2026-12-09: "A2A Agent Card Refresh, RBAC Hardening, and Gateway Ownership Controls"). — gh API, [releases](https://github.com/IBM/mcp-context-forge/releases)
- **Features (from the README):**
  - A "registry and proxy that federates MCP, A2A, and REST/gRPC APIs".
  - Tools Gateway with REST and gRPC-to-MCP translation.
  - Agent Gateway (A2A, plus OpenAI- and Anthropic-style agent routing).
  - Rate limiting, retries, 40+ plugins.
  - OTEL to Phoenix, Jaeger or Zipkin.
  - Redis-backed multi-cluster federation, Admin UI (HTMX), airgapped support.
  - "user-scoped OAuth tokens and unconditional X-Upstream-Authorization header support".
  - Selectable MCP protocol version, for example `2025-11-25`.
- **Data model** (`mcpgateway/db.py`, 7,254 lines of SQLAlchemy) — [db.py](https://github.com/IBM/mcp-context-forge/blob/main/mcpgateway/db.py):
  - **RBAC:** `Role` has `scope`, a `permissions` JSON list, `inherits_from` and `is_system_role`. Related tables: `UserRole`, `PermissionAuditLog`.
  - **Tenancy:** `EmailTeam` (with `visibility` private/public), `EmailTeamMember`, invitations and join requests. Most resources carry `team_id`, `owner_email` and `visibility`.
  - **`Tool`:**
    - Identity and schema: `original_name`, `custom_name`, `url`, `integration_type`, `request_type`, `input_schema`/`output_schema`, `annotations`.
    - Policy: `tool_validation_policy` (a CEL expression), `jsonpath_filter`, `allowlist`, `timeout_ms`.
    - Upstream auth: `auth_type`/`auth_value`.
    - Audit: `created_by`/`created_from_ip`/`created_via`/`modified_*`, `version`, `federation_source`.
  - **`Server`** (the virtual server): `team_id`, `owner_email`, `visibility`, `oauth_enabled`/`oauth_config`. It has many-to-many links to tools, resources, prompts and `a2a_agents`.
  - **`Gateway`** (an upstream MCP server): `transport`, `capabilities`, health and lifecycle fields, `passthrough_headers`, `add_headers`/`remove_headers`, mTLS `client_cert`/`client_key`, `auth_type`/`auth_value`.
  - **Token vault:** `OAuthToken` stores per-user upstream tokens keyed by `gateway_id`, `user_id` and `app_user_email`. `access_token` and `refresh_token` are `EncryptedText`, alongside `scopes`, `expires_at`, `learned_aud` and `learned_iss`. Related tables: `OAuthState`, `RegisteredOAuthClient`.
  - **API tokens:** `EmailApiToken` has `team_id`, `jti`, `token_hash`, `server_id`, `resource_scopes`, `ip_restrictions`, `time_restrictions`, `usage_limits` and `expires_at`. Related tables: `TokenUsageLog`, `TokenRevocation`.
  - **Other tables:** `SSOProvider`, `AuditTrail`, `SecurityEvent`, `LLMProvider`/`LLMModel`, `ToolPluginBinding`, plus per-entity metrics and hourly rollups.

#### LiteLLM (github.com/BerriAI/litellm)
- **Repo facts:** about 65k stars, release v1.113.3 on 2026-12-12 (near-daily releases). License: MIT, except `litellm/enterprise/`, which has its own license. — gh API; [LICENSE](https://github.com/BerriAI/litellm/blob/main/LICENSE)
- **MCP gateway** — [LiteLLM MCP docs](https://docs.litellm.ai/docs/mcp):
  - **Registration:** servers are registered in `config.yaml` (`mcp_servers`) or in the UI/DB (`STORE_MODEL_IN_DB`).
  - **Transports:** Streamable HTTP and SSE. stdio is off by default (`LITELLM_ENABLE_MCP_STDIO`).
  - **Access:** permissions per key, team and organization; `allow_all_keys`; access groups; per-end-user budgets via `x-litellm-end-user-id`.
  - **Upstream `auth_type` values:** none, api_key, bearer_token, basic, authorization, token, oauth2 (PKCE or client_credentials), **`oauth2_token_exchange` (RFC 8693 OBO)**, `oauth2_id_jag`, `true_passthrough`, `oauth_delegate`, `aws_sigv4`.
  - **Per-user credential injection:** server variables scoped Instance or Per-user, `extra_headers`, and `x-mcp-{alias}-{header}` request headers.
  - Server names must comply with SEP-986.
  - The docs link a separate "Agent Identity & Gateway" (`/docs/a2a`) page, which I did not read.

#### Docker MCP Gateway (github.com/docker/mcp-gateway)
- **Repo facts:** Go, MIT, about 1.7k stars. The latest tags are pre-releases (v0.44.3, 2026-10-26). — gh API
- **What it is:** the `docker mcp` CLI plugin behind Docker Desktop's MCP Toolkit.
- **Features:** every server runs in an isolated container, secrets come from Docker Desktop, OAuth flows, profiles that group servers and can be pushed and pulled as OCI artifacts, and catalogs (`catalog://mcp/docker-mcp-catalog/...`). Sources can be OCI images, MCP Registry URLs or local files.
- Logging and call tracing are listed. No multi-tenancy or RBAC is described.
- — [README](https://github.com/docker/mcp-gateway)

#### Microsoft MCP Gateway (github.com/microsoft/mcp-gateway)
- **Repo facts:** C#, MIT, about 940 stars, v1.0.1 on 2026-11-16. — gh API
- **Protocol stance:** "requires MCP `2026-07-28` clients and adapters. It does not provide legacy initialization, transport sessions, or protocol downgrade."
- **Architecture:**
  - Data plane: `/adapters/{name}/mcp`, plus a Tool Gateway Router at `/mcp` that routes stateless per-request.
  - Control plane: `/adapters` and `/tools` CRUD, plus a Deployment Manager that deploys MCP servers as Kubernetes pods.
  - A metadata store.
  - Bearer token and RBAC on both planes.
- **Preview:** opt-in Agents and Sessions resources.
- — [README](https://github.com/microsoft/mcp-gateway)

#### Envoy AI Gateway, now "Agent Router" (github.com/theagentrouter/agent-router)
- **Rename:** the repo moved from `envoyproxy/ai-gateway`. "Envoy AI Gateway is now Agent Router, an Agentic AI Foundation project. Same code, same maintainers... Apache 2.0." CRDs (`AIGatewayRoute`, `AIServiceBackend`, `BackendSecurityPolicy`), the CLI `aigw` and images are unchanged. — [README](https://github.com/theagentrouter/agent-router)
- **Repo facts:** about 2.5k stars, v1.3.0 on 2026-11-18. — gh API
- **MCP history** — [v1.0 announcement](https://aigateway.envoyproxy.io/blog/v1.0-release-announcement/); [MCP docs](https://aigateway.envoyproxy.io/docs/capabilities/mcp/); [release notes v0.5](https://aigateway.envoyproxy.io/release-notes/v0.5/):
  - v0.4 introduced `MCPRoute`, OAuth with JWKS and Protected Resource Metadata, multiplexing, and tool filtering by exact or regex match with collision detection.
  - v0.5 (2026-01-23) added fine-grained MCP authorization.
  - v1.0 (2026-06-23) was the first stable release: OAuth, JWT claim forwarding, CEL authorization and per-tool observability.
- **Open gap:** issue #2036 asks for RFC 8693 token exchange for third-party SaaS MCP servers. I could not confirm it shipped. — [issue #2036](https://github.com/envoyproxy/ai-gateway/issues/2036)

#### Kong
- `ai-mcp-proxy`:
  - minimum Kong Gateway 3.12;
  - turns Kong services into MCP tools (conversion mode) or passes through existing MCP servers;
  - per-tool ACLs by consumer and consumer group;
  - aggregation across multiple proxies.
  — [ai-mcp-proxy](https://developer.konghq.com/plugins/ai-mcp-proxy/); [ACL example](https://developer.konghq.com/plugins/ai-mcp-proxy/examples/conversion-listener-acl/)
- `ai-mcp-oauth2`:
  - labelled **Tech Preview** and **AI Gateway Enterprise only**;
  - the docs say minimum 3.12 but the changelog says it was introduced in 3.15.0.3 (sources conflict);
  - consumer mapping requires 3.14+.
  — [ai-mcp-oauth2](https://developer.konghq.com/plugins/ai-mcp-oauth2/); [changelog](https://developer.konghq.com/plugins/ai-mcp-oauth2/changelog/)
- Kong core is Apache-2.0 with about 44k stars (gh API), but the MCP plugins are Enterprise.

#### Apache APISIX (what AI Switch runs)
- **Release status:** latest release 3.21.0 on 2026-11-19, Apache-2.0, about 17.4k stars. — gh API
- **`mcp-bridge` history:**
  - added in 3.13.0 (stdio-to-SSE bridge, PR #12151);
  - deprecated in 3.18.0;
  - **removed in 3.20.0** (PR #14019): "`openapi-to-mcp` is the MCP plugin going forward".
  — [APISIX CHANGELOG](https://github.com/apache/apisix/blob/master/CHANGELOG.md)
- **`openapi-to-mcp`**, added in 3.19.0 (PR #13942) — [openapi-to-mcp.md](https://github.com/apache/apisix/blob/master/docs/en/latest/plugins/openapi-to-mcp.md):
  - Fetches an OpenAPI 3.x document and generates one MCP tool per operation. The MCP server runs inside APISIX.
  - Transports: Streamable HTTP (stateless) and HTTP+SSE.
  - Protocol versions **up to 2025-11-25** (no 2026-07-28), negotiated via `initialize`.
  - Methods: only `initialize`, `ping`, `tools/list` and `tools/call`.
  - Attributes include `openapi_url`, `base_url`, `headers` (which support variables such as `Bearer ${http_x_api_token}`) and `max_response_body_size`.
  - 3.20 hardening (PR #13959): tool arguments are filtered to declared parameters, `allowed_ref_hosts` and `allowed_origins` added, and an SSE session is bound to its Route and Consumer.
- **AI plugins on master:**
  - `ai-proxy`, `ai-proxy-multi`, `ai-rate-limiting`, `ai-cache`, `ai-rag`;
  - `ai-prompt-guard`, `ai-prompt-template`, `ai-prompt-decorator`, `ai-request-rewrite`;
  - `ai-lakera-guard`, `ai-aws-content-moderation`, `ai-aliyun-content-moderation`.
  - No MCP proxy, aggregation, OAuth or A2A plugin exists. — [plugins dir](https://github.com/apache/apisix/tree/master/docs/en/latest/plugins)

#### kagent (github.com/kagent-dev/kagent)
- **Repo facts:** Go, Apache-2.0, about 4.7k stars. v1.0.2 on 2026-12-11 and v1.1.0-beta1 on the same day. — gh API
- **What it is:** a Kubernetes-native agent framework built from CRDs:
  - `Agent`, `AgentTemplate` and Harness (Go/Python ADK, Codex, Claude or custom runtimes);
  - LLM provider configs;
  - `RemoteMCPServer` resources shared across agents.
- **Architecture:** the controller exposes gRPC, A2A and MCP APIs. PostgreSQL stores sessions and tasks. "Substrate" handles agent lifecycle (suspend, resume, snapshot). OTEL tracing is supported.
- — [README](https://github.com/kagent-dev/kagent)

### Inferences
- **Do not expect APISIX to be the MCP gateway.** Its MCP support is OpenAPI-to-tool conversion only, and it stops at 2025-11-25. APISIX can stay the edge, doing forward-auth and rate limits for `/mcp` routes, with an MCP-aware gateway behind it. The new `Mcp-Method`/`Mcp-Name` headers let APISIX apply coarse per-tool limits without body parsing.
- **Adopt vs build:**
  - ContextForge is the closest reference model because it is Python/FastAPI with teams, RBAC, a token vault and virtual servers. But it duplicates AI Switch's auth-service (users, teams, SSO, API tokens). Adopting it means either running two identity systems or invasive integration.
  - agentgateway is a better fit as a stateless data plane: CEL policies keyed on JWT claims that the existing auth-service issues, plus OTEL. But per-user OAuth vault and token exchange appear to be Solo-enterprise territory.
  - A likely split: **build** the tenant-scoped tool and agent registry on AI Switch's own auth, tenancy and metering (with server.json/AgentCard-compatible schemas). Then **adopt or borrow** either agentgateway as the data plane, or ContextForge's data model and token-vault design as reference.
- **LiteLLM** is the reference for upstream-credential modes (OBO via RFC 8693, ID-JAG, per-user headers) that AI Switch's tool gateway will need.

### Gaps
- I did not verify these:
  - agentgateway's exact governance: whether it is a standalone LF project or moved under AAIF;
  - kgateway's CNCF status;
  - which agentgateway features are OSS and which are Solo Enterprise.
- I did not verify kagent's CNCF sandbox status from a primary source in this pass. It was accepted as CNCF sandbox in 2025 per prior knowledge, which is unverified here.
- Not researched in this pass:
  - LiteLLM's per-tool allow/deny fields;
  - which MCP features are Enterprise-only in LiteLLM;
  - LiteLLM's A2A gateway details.
- Not researched: Solo Enterprise for agentgateway pricing and features, the Docker MCP Catalog size, and Kuadrant mcp-gateway (Red Hat, Envoy-based), which appeared in search ([Kuadrant/mcp-gateway](https://github.com/Kuadrant/mcp-gateway); [Red Hat article](https://developers.redhat.com/articles/2025/12/12/advanced-authentication-authorization-mcp-gateway)).
- Rate limits, audit and OTEL claims for each gateway come from READMEs. I did not check them in code, except for ContextForge's DB tables.
