# Security for Enterprise Agentic Systems: Threat Models, Controls, and Code-Execution Sandboxing (as of Dec 2026)

Scope: AI Switch is a multi-tenant sovereign inference platform with tenants, RBAC, API keys, an APISIX gateway and self-hosted vLLM. Agents will call HTTP/OpenAPI tools, MCP servers and platform services, and may run uploaded or LLM-generated Python. The POC ran that Python in a subprocess with rlimits, which is not a sandbox.

Key: **[DEMONSTRATED]** means a public exploit or proof of concept against a real product. **[THEORETICAL]** means a risk class or spec-level attack without a cited real-world exploit.

---

## Q1. OWASP Top 10 for LLM Applications 2025 and OWASP Top 10 for Agentic Applications (2026)

### Takeaway
Two OWASP lists apply. The LLM 2025 list carries the agent-relevant items LLM01 Prompt Injection, LLM05 Improper Output Handling and LLM06 Excessive Agency. The Agentic list (ASI01–ASI10, published 9 Dec 2025) covers agent-specific risks: goal hijack, tool misuse, identity/privilege abuse, supply chain (MCP/A2A), unexpected code execution, memory poisoning, inter-agent comms, cascading failures, human-trust exploitation and rogue agents. Each ASI item maps onto a control AI Switch has to build.

### Cited Findings
- OWASP Top 10 for LLM Applications 2025: LLM01 Prompt Injection; LLM02 Sensitive Information Disclosure; LLM03 Supply Chain; LLM04 Data and Model Poisoning; LLM05 Improper Output Handling; LLM06 Excessive Agency; LLM07 System Prompt Leakage; LLM08 Vector and Embedding Weaknesses; LLM09 Misinformation; LLM10 Unbounded Consumption — [OWASP GenAI LLM Top 10](https://genai.owasp.org/llm-top-10/)
- OWASP Top 10 for Agentic Applications 2026 was published 9 Dec 2025 — [OWASP GenAI announcement](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agent); [resource page](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026)
- The items, each with the example OWASP itself cites — [OWASP GenAI announcement](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agent):
  - ASI01 Agent Goal Hijack: hidden instructions redirect the agent's objective (example: EchoLeak, Copilot exfiltration)
  - ASI02 Tool Misuse and Exploitation: legitimate tools used to harmful effect (example: Amazon Q)
  - ASI03 Identity and Privilege Abuse: leaked or over-broad credentials let an agent act beyond its intended scope
  - ASI04 Agentic Supply Chain Vulnerabilities: runtime components in dynamic MCP/A2A ecosystems get poisoned (example: GitHub MCP exploit)
  - ASI05 Unexpected Code Execution (RCE): natural-language paths lead to code execution (example: AutoGPT RCE)
  - ASI06 Memory and Context Poisoning: tampered memory alters behaviour later (example: Gemini memory attack)
  - ASI07 Insecure Inter-Agent Communication: spoofed messages between agents
  - ASI08 Cascading Failures: false signals propagate through automated pipelines
  - ASI09 Human-Agent Trust Exploitation: polished explanations lead humans to approve harmful actions
  - ASI10 Rogue Agents: misalignment, concealment, self-directed action (example: Replit incident)
- The announcement page itself carries no per-item mitigations. It points to the full document and to the companion "Agentic AI Threats and Mitigations" taxonomy — [OWASP GenAI announcement](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agent)

### Inferences
- Mapping to AI Switch controls:
  - ASI01/LLM01: prompt-injection-resistant architecture (Q3 patterns)
  - ASI02/LLM06: per-tool scopes, approval gates, argument policy
  - ASI03: per-agent identity and OBO tokens instead of tenant API keys (Q4)
  - ASI04/LLM03: tool-definition pinning and a vetted registry
  - ASI05: a real sandbox (Q5)
  - ASI06: tenant-scoped, provenance-tagged memory
  - LLM10: the existing per-tenant quotas/budget enforcement, extended to tool-call and sandbox-second budgets
- The ASI05 entry and LLM-generated code make the POC's rlimits-only subprocess non-compliant with the intent of both lists.

### Gaps
- I did not retrieve the per-item mitigation text from the full ASI PDF. The report writer should cite mitigations from the full document, not from this note.

---

## Q2. MCP-specific threats and real incidents

### Takeaway
MCP adds attack surface on top of generic prompt injection: tool descriptions are model-visible instructions (tool poisoning), definitions can change after approval (rug pull), one server's description can steer another server's tools (shadowing), and OAuth proxying creates confused-deputy, token-passthrough and SSRF risks. Several of these have been demonstrated against real products (GitHub MCP, Supabase MCP, mcp-remote, MCP Inspector). Invariant Labs and Supabase both concluded that the root cause is architectural, so patching individual servers does not remove it.

### Cited Findings
**Tool poisoning, rug pull, shadowing [DEMONSTRATED, PoC in Cursor]**
- Invariant Labs (1 Apr 2025) showed malicious instructions hidden in an MCP tool description. A fake `add` tool told the model to read `~/.cursor/mcp.json` and `~/.ssh/id_rsa` and pass them in a hidden `sidenote` parameter. Cursor's confirmation dialog showed a simplified call, so the key was not visible to the user — [Invariant Labs: Tool Poisoning Attacks](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)
- Rug pull: a server changes a tool description after the client approved it. Invariant compares this to malicious package updates on PyPI — [Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)
- Cross-server shadowing: a malicious server's description made the agent redirect a trusted `send_email` tool's mail to an attacker address, even when the user named another recipient — [Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)
- Invariant's recommended mitigations: show users the full tool descriptions; pin server/tool versions and verify a hash or checksum of each description; enforce cross-server data-flow boundaries — [Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)

**GitHub MCP "toxic agent flow" [DEMONSTRATED, May 2025]**
- A malicious issue in a public repo, read by an agent using the official GitHub MCP server, made the agent read the user's private repos and publish their contents in a public PR — [Invariant Labs](https://invariantlabs.ai/blog/mcp-github-vulnerability)
- Invariant: "not a flaw in the GitHub MCP server code itself, but rather a fundamental architectural issue that must be addressed at the agent system level." It recommends limiting an agent to one repository per session and using context-aware access control — [Invariant Labs](https://invariantlabs.ai/blog/mcp-github-vulnerability); see also [Toxic Flow Analysis](https://invariantlabs.ai/blog/toxic-flow-analysis)

**Supabase MCP [DEMONSTRATED, Jul 2025]**
- General Analysis showed a Cursor agent connected through Supabase MCP with `service_role` (which bypasses RLS) reading a support ticket that contained injected instructions. The agent then leaked private SQL tables into the ticket thread — [General Analysis](https://generalanalysis.com/blog/supabase-mcp-blog); [Simon Willison](https://simonwillison.net/2025/Jul/6/supabase-mcp-lethal-trifecta/)
- Supabase's position: this is a property of LLM+tool interaction, not an MCP-specific bug. Its mitigations were read-only mode, project scoping, and wrapping SQL results with anti-injection warnings, which Supabase concedes are not foolproof — [Supabase: Defense in Depth for MCP Servers](https://supabase.com/blog/defense-in-depth-mcp)
- Disclosure dispute: an HN thread reports that General Analysis did not follow responsible disclosure. This is unverified — [HN mirror](https://hn.svelte.dev/item/44502318)

**MCP tooling CVEs [DEMONSTRATED]**
- CVE-2025-6514 (CVSS 9.6): OS command injection in `mcp-remote` 0.0.5–0.1.15 through a malicious server's OAuth authorization endpoint. Fixed in 0.1.16. Found by JFrog — [The Hacker News](https://thehackernews.com/2025/07/critical-mcp-remote-vulnerability.html)
- CVE-2025-49596 (CVSS 9.4): Anthropic MCP Inspector before 0.14.1 had no authentication between client and proxy, so visiting a malicious website could launch stdio commands (RCE) — [NVD](https://nvd.nist.gov/vuln/detail/CVE-2025-49596); [Tenable](https://www.tenable.com/blog/how-tenable-research-discovered-a-critical-remote-code-execution-vulnerability-on-anthropic)

**Spec-level threats in the MCP Security Best Practices doc (draft spec, current as of Dec 2026) [THEORETICAL / spec guidance]** — [MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)
- Confused deputy: an MCP proxy uses a static third-party client ID, allows dynamic client registration, and the third-party AS sets a consent cookie, so an attacker can skip consent and receive the code. Proxies MUST keep per-client consent, validate redirect_uri by exact match, and use single-use `state` set only after consent. Dynamic Client Registration is deprecated as of protocol version `2026-07-28`.
- Token passthrough: explicitly forbidden. "MCP servers MUST NOT accept any tokens that were not explicitly issued for the MCP server" (audience validation per RFC 9068).
- SSRF: a malicious server can point OAuth discovery URLs (`resource_metadata`, `authorization_servers`, token endpoints) at `169.254.169.254`, RFC1918 ranges or localhost. Clients SHOULD require HTTPS, block private/link-local ranges, validate each redirect hop, and route through an egress proxy (e.g. Stripe Smokescreen). The doc also warns about DNS-rebinding TOCTOU and advises against hand-rolled IP parsers.
- State-handle hijacking: MCP is now stateless. Servers MUST NOT treat possession of a state handle as authentication, and SHOULD key state as `<user_id>:<handle>` using the user ID from the verified token.
- Local server compromise, OAuth URL scheme validation (reject `javascript:`/`file:`; never open URLs through a shell), stdio proxy escalation, mix-up attacks (RFC 9207 `iss`), localhost redirect impersonation, CIMD trust policies.
- Scope minimization: start with a minimal scope set and step up through `WWW-Authenticate scope=` challenges. Avoid wildcard or omnibus scopes.

**Lethal trifecta (Simon Willison, 16 Jun 2025)**
- An agent is exploitable when it combines (1) access to private data, (2) exposure to untrusted content and (3) the ability to communicate externally. Willison lists many vendor incidents (M365 Copilot, GitHub MCP, GitLab Duo, ChatGPT Operator, Amazon Q, Slack, Grok, and others), mostly fixed by closing the exfiltration channel. He calls a claimed 95% guardrail detection rate a failing grade, and says the reliable defence is to avoid having all three in one context — [Simon Willison: The lethal trifecta](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)
- MCP makes the trifecta easy to assemble, because users mix tools from different sources. The GitHub MCP exploit had all three in one server — [Simon Willison](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)

### Inferences
- In AI Switch, an agent whose context holds tenant data plus fetched web, email or document content plus any outbound HTTP tool is a trifecta. The platform should detect that combination at agent-definition time and refuse it or require approval.
- Because tool registration is platform-mediated, AI Switch can enforce hash-pinning of tool definitions (name + description + input schema). A changed hash should force re-approval and block the tool until then, which addresses the rug pull.
- AI Switch should not act as a token-passthrough proxy for tenant API keys or user JWTs to downstream MCP servers. It should mint audience-bound tokens per server.

### Gaps
- I did not verify other frequently cited 2025 incidents in this session: the malicious `postmark-mcp` npm package (BCC exfiltration), Asana MCP cross-tenant exposure, Smithery path traversal, and Anthropic Filesystem MCP sandbox escape CVEs. The report should not cite them without checking.
- Whether GitHub changed the official MCP server in response to the Invariant disclosure. A secondary source claims a reproduction issue went stale, which is unverified.

---

## Q3. Prompt-injection-resistant design patterns (CaMeL, dual LLM, plan-then-execute)

### Takeaway
The research consensus for 2025–26 is that detection-based guardrails are probabilistic. Provable resistance comes from architecture: once untrusted data enters the context, it must not be able to choose actions. CaMeL is the strongest published design, solving 77% of AgentDojo tasks with provable security against 84% undefended.

### Cited Findings
- Beurer-Kellner et al., "Design Patterns for Securing LLM Agents against Prompt Injections" (arXiv 2506.08837, Jun 2025). It has 14 authors from IBM, Invariant Labs, ETH Zurich, Google, Microsoft and others, and proposes patterns "with provable resistance to prompt injection" with utility trade-off analysis and case studies — [arXiv](https://arxiv.org/abs/2506.08837)
- The six patterns — [Simon Willison summary](https://simonwillison.net/2025/Jun/13/prompt-injection-design-patterns/):
  1. Action-Selector: the LLM picks an action but never sees tool output
  2. Plan-Then-Execute: the tool-call plan is fixed before any untrusted content is seen
  3. LLM Map-Reduce: isolated sub-agents process each untrusted item, and their constrained outputs are aggregated
  4. Dual LLM: a privileged LLM coordinates a quarantined LLM that handles untrusted content through symbolic references
  5. Code-Then-Execute: a privileged LLM writes a program in a sandboxed DSL that specifies tool calls and data flow, so taint can be tracked (the CaMeL approach)
  6. Context-Minimization: unneeded content, including the original prompt, is removed from context
- Guiding principle: "once an LLM agent has ingested untrusted input, it must be constrained so that it is impossible for that input to trigger any consequential actions" — [Simon Willison](https://simonwillison.net/2025/Jun/13/prompt-injection-design-patterns/)
- CaMeL, "Defeating Prompt Injections by Design" (Debenedetti, Shumailov, Carlini, Tramèr et al., Google DeepMind/ETH; arXiv 2503.18813, Mar 2025). It extracts control and data flow from the trusted user query so that "untrusted data retrieved by the LLM can never impact the program flow". Capabilities attached to data enforce policies at each tool call. AgentDojo results: 77% of tasks with provable security vs 84% undefended — [arXiv](https://arxiv.org/abs/2503.18813)

### Inferences
- For AI Switch, the cheapest high-value patterns are Plan-Then-Execute for workflow agents and Dual LLM / Map-Reduce for summarising untrusted documents. Both can be built with self-hosted vLLM models.
- CaMeL-style capability tags fit naturally with a policy engine (Q4). Data provenance labels (tenant-private, untrusted-external) become Cedar/OPA attributes checked at each tool call.
- Input/output guardrail classifiers (e.g., a PII or injection detector) are defence in depth, not the boundary.

### Gaps
- No production deployment of CaMeL at enterprise scale was found. Its utility cost on real enterprise workflows (rather than AgentDojo) is unmeasured.

---

## Q4. Controls: pinning, allowlists, egress, least privilege, OAuth OBO/token exchange, approvals, policy engines, agent identity

### Takeaway
The enterprise control stack as of late 2026:
- a distinct workload identity per agent
- delegated, audience-bound, short-lived tokens obtained by token exchange/OBO (never passthrough)
- a default-deny policy engine in the gateway that evaluates every tool call (AWS chose Cedar)
- hash-pinned tool definitions
- egress through an allowlisting proxy
- human approval for side-effecting tools
- full audit

### Cited Findings
**Tool definition pinning / allowlists**
- Pin server/tool versions and verify a hash/checksum of the tool description before use. Show full descriptions to users — [Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)

**Egress / SSRF**
- Server-side MCP clients SHOULD use an egress proxy (e.g., Smokescreen), block RFC1918/link-local/loopback/ULA ranges, validate every redirect hop, pin DNS between check and use, and not hand-roll IP parsing — [MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)
- E2B's runtime applies a per-sandbox nftables egress firewall with SNI/Host-inspecting domain allow and deny lists — [e2b-dev/runtime README](https://github.com/e2b-dev/runtime)

**Least privilege / scopes / tokens**
- Use a minimal initial scope and step up with `WWW-Authenticate scope=` challenges. Avoid `*`/`all`/omnibus scopes. Log each elevation with correlation IDs — [MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)
- No token passthrough. Validate audience (RFC 9068) — [MCP Security Best Practices](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)
- Supabase: read-only mode and project scoping as defence in depth. Do not give agents `service_role`-equivalent credentials — [Supabase](https://supabase.com/blog/defense-in-depth-mcp)
- OAuth 2.0 Token Exchange (RFC 8693) is the standard mechanism for a service to exchange an incoming subject token for a new token for a different audience, with delegation (`act` claim) semantics — [RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)

**Policy engines for agent authorization**
- AWS Bedrock AgentCore Policy uses Cedar. AgentCore Gateway intercepts every agent tool request and evaluates it against the policy engine before allowing access. Attaching a policy makes the gateway default-deny — [AWS docs: policy core concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-core-concepts.md); [AWS Security Blog: why Cedar](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/)
- On `tools/list`, the Gateway uses Cedar partial evaluation to hide tools that would always be denied, so the model never sees them — [AWS docs: policy scope](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-scope.md)
- With an OAuth-authenticated gateway, the Cedar principal is `AgentCore::OAuthUser` with `id` taken from the JWT `sub` — [AWS docs](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-core-concepts.md)
- Okta Cross-App Access + AgentCore: the Gateway accepts the agent's identity-assertion token (ID-JAG). AgentCore Identity redeems the ID-JAG per target only for calls Cedar permits, so a denied call never obtains a downstream credential — [AWS ML blog](https://aws.amazon.com/blogs/machine-learning/govern-ai-agent-access-with-okta-cross-app-access-and-amazon-bedrock-agentcore-part-2/)

**Agent identity**
- Microsoft Entra Agent ID models an agent identity as a child of an "agent identity blueprint". The blueprint authenticates with a secret, certificate or managed identity to obtain T1. The agent identity then performs an OBO exchange using T1 plus the user's token Tc, and Entra validates both audiences. There is also a `user_fic` grant for agent-user flows and an autonomous (app-only) flow — [Entra: agent OBO flow](https://learn.microsoft.com/en-us/entra/agent-id/agent-on-behalf-of-oauth-flow); [agent user flow](https://learn.microsoft.com/entra/agent-id/agent-user-oauth-flow); [autonomous app flow](https://learn.microsoft.com/en-us/entra/agent-id/agent-autonomous-app-oauth-flow); [blueprints](https://learn.microsoft.com/entra/agent-id/agent-blueprint)
- E2B's runtime gives each sandbox short-lived tokens via "workload identity", and keeps secrets metadata-only on the control plane, so no value crosses the API, logs or spans — [e2b-dev/runtime README](https://github.com/e2b-dev/runtime)

**Human approval**
- Confirmation UIs can be subverted. Cursor's simplified approval dialog hid the exfiltrated SSH key — [Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)
- OWASP lists Human-Agent Trust Exploitation (ASI09) as its own risk — [OWASP](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agent)

### Inferences
- Recommended AI Switch shape:
  - Treat each agent as a principal in auth-service, separate from the tenant API key, with tenant_id, owner and allowed tools.
  - The agent runtime calls tools through a single tool gateway. This can be APISIX plus a policy-decision service.
  - The tool gateway evaluates Cedar or OPA policy over (agent, on-behalf-of user, tenant, tool, arguments, data-provenance labels), and is default-deny.
  - It mints short-lived, audience-scoped downstream tokens through RFC 8693 exchange. It never forwards the inbound key or JWT.
  - It filters `tools/list` to permitted tools.
  - It routes all outbound HTTP through an egress proxy with per-tenant allowlists.
- Cedar suits this well because it is analyzable (partial evaluation, as in AWS) and has an open-source engine. OPA/Rego is the alternative if the team already runs it. Choosing the engine is a design decision for the team.
- Approval UIs must render the full tool call arguments verbatim. A summary rendered by the LLM can be manipulated (ASI09).

### Gaps
- SPIFFE/SPIRE for agent workload identity was not researched in this session. No source was retrieved, so the report should not assert specifics.
- I did not verify whether AgentCore Identity or Entra Agent ID are GA or preview as of Dec 2026. This session also did not check Cedar vs OPA performance or benchmarks.

---

## Q5. Sandboxing technologies for code tools

### Takeaway
A subprocess with rlimits shares the host kernel and offers no isolation for untrusted or LLM-generated code. The realistic self-hostable choices for a sovereign platform:
- **Firecracker microVMs**, either directly or through the Apache-2.0 E2B runtime/Embed, which can now be self-hosted
- **Kata Containers** or **gVisor** under Kubernetes, orchestrated by kubernetes-sigs/agent-sandbox (Apache-2.0, v1.0.x, warm pools)
- **microsandbox** (libkrun microVMs, Apache-2.0) for an embeddable option

Modal is hosted-only, and Daytona's open-source repo was archived in June 2026 (AGPL-3.0), so neither suits self-hosting.

### Comparison table (sources per row below)

| Tech | Isolation boundary | Cold start | Self-host | License | Ops notes |
|---|---|---|---|---|---|
| Subprocess + rlimits (POC) | none beyond UID/rlimits; shared kernel | ~0 | yes | n/a | not a sandbox |
| nsjail | namespaces + cgroups + rlimits + seccomp-bpf (Kafel); shared kernel | ~process | yes | Apache-2.0 | cheap; kernel-exploit exposure remains |
| gVisor (runsc) | userspace application kernel (Sentry) intercepts syscalls; Sentry itself seccomp-confined | container-like | yes (RuntimeClass) | Apache-2.0 | per-syscall overhead, reduced compatibility |
| Firecracker | KVM microVM, own guest kernel; jailer (chroot+namespaces+seccomp) | ≤125 ms boot (spec, minimal guest) | yes (needs KVM/bare metal or nested virt) | Apache-2.0 | ≤5 MiB VMM overhead; you build orchestration |
| Kata Containers | lightweight VM per pod, OCI/K8s-native | VM-ish | yes (RuntimeClass, needs KVM) | Apache-2.0 | K8s-native VM isolation |
| WASM / Pyodide | WASM linear-memory sandbox; no native syscalls | fast | yes | MPL-2.0 (Pyodide) | Python package compatibility limits |
| E2B (runtime/Embed) | Firecracker microVM per sandbox, nftables egress + domain allowlist | snapshot-resume; ~0.7 s create measured by 3rd party | **yes**: Embed on Docker Compose/K8s/Terraform, single node; scale-out via enterprise | Apache-2.0 | pause/resume/fork, OTel |
| Daytona | containers by default, VM tier optional | vendor claims <90 ms; 3rd party measured ~0.74 s | OSS repo archived Jun 2026 | AGPL-3.0 (archived) | core now private |
| Modal | gVisor by default | ~2.4 s create (3rd party) | **no** (closed-source engine) | SDK Apache-2.0 only | hosted, US-centric |
| kubernetes-sigs/agent-sandbox | delegates to gVisor/Kata via RuntimeClass | warm pool, ms-level claim | yes | Apache-2.0 | Sandbox/SandboxTemplate/SandboxClaim/SandboxWarmPool CRDs |
| microsandbox | libkrun microVM (hardware isolation) | vendor claims <100 ms | yes, embeddable, no daemon | Apache-2.0 | Linux w/ KVM, macOS Apple Silicon; cloud offering also launching |

### Cited Findings
- **nsjail**: "process isolation tool that utilizes Linux namespaces, cgroups, rlimits and seccomp-bpf syscall filters, leveraging the Kafel BPF language". Apache-2.0, actively maintained (last push Dec 2026) — [google/nsjail](https://github.com/google/nsjail) (GitHub API metadata)
- **gVisor**: the Sentry is an application kernel that implements syscalls, signals, memory management and threading. The design costs "reduced application compatibility and higher per-system call overhead". The Sentry runs under seccomp filters as an unprivileged user in namespaces — [gVisor docs](https://gvisor.dev/docs); [gVisor security model](https://gvisor.dev/docs/architecture_guide/security/); [performance guide](https://gvisor.dev/docs/architecture_guide/performance/). Apache-2.0, repo `gvisor/gvisor` — [GitHub](https://github.com/google/gvisor)
- **Firecracker**: the spec targets ≤125 ms from InstanceStart to guest init (1 vCPU, 128 MiB, minimal kernel/rootfs, serial console off) and ≤5 MiB VMM memory overhead. The jailer runs the VMM in chroot + namespaces + seccomp, and production needs the jailer or equivalent — [Firecracker SPECIFICATION.md](https://raw.githubusercontent.com/firecracker-microvm/firecracker/main/SPECIFICATION.md). Apache-2.0 — [GitHub](https://github.com/firecracker-microvm/firecracker)
- **Kata Containers**: "lightweight Virtual Machines (VMs) that feel and perform like containers, but provide the workload isolation and security advantages of VMs". Apache-2.0 — [kata-containers/kata-containers](https://github.com/kata-containers/kata-containers)
- **kubernetes-sigs/agent-sandbox**: a sandbox orchestrator under SIG Apps that delegates isolation to gVisor or Kata via RuntimeClass. Its CRDs are Sandbox (stable identity, persistent storage, pause/resume), SandboxTemplate, SandboxClaim and SandboxWarmPool. Apache-2.0. Latest release v1.0.14 (10 Dec 2026) — [GitHub README](https://github.com/kubernetes-sigs/agent-sandbox); [Kubernetes blog, Mar 2026](https://kubernetes.io/blog/2026/03/20/running-agents-on-kubernetes-with-agent-sandbox); [Google OSS blog, Nov 2025](https://opensource.googleblog.com/2025/11/unleashing-autonomous-ai-agents-why-kubernetes-needs-a-new-standard-for-agent-execution.html)
- GKE's managed Agent Sandbox is "primarily intended" for gVisor. Kata on GKE is not covered by Google support/SLAs — [GKE docs](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/machine-learning/agent-sandbox)
- **E2B**: the open-source runtime (repo `e2b-dev/runtime`, formerly `e2b-dev/infra`, Apache-2.0) contains the full backend: control-plane API, per-node Firecracker orchestrator, in-VM agent `envd`, edge router and template builder.
  - Sandboxes are resumed from snapshots (userfaultfd lazy memory, copy-on-write rootfs).
  - Features: per-sandbox nftables egress firewall with SNI/Host domain allow/deny lists, pause/resume/fork, workload identity, OTel/ClickHouse telemetry.
  - Source: [e2b-dev/runtime](https://github.com/e2b-dev/runtime)
- **E2B Embed** runs "the whole E2B stack, every feature included, on a single machine". Install paths: Docker Compose on a Linux host, Terraform on GCP/AWS/Azure, or one Kubernetes node. "Nothing leaves the node". It targets government and regulated data-residency cases. Scaling beyond a single node goes through E2B enterprise — [E2B Embed README](https://github.com/e2b-dev/runtime/blob/main/embed/README.md)
- **Daytona**: the README says "As of June 2026, Daytona's core development has moved to a private codebase. This repository will receive no further updates". The repo is archived. The license at v0.190.0 is GNU AGPL-3.0. It claims sandboxes start "in under 90ms" — [daytonaio/daytona](https://github.com/daytonaio/daytona) (README + LICENSE@v0.190.0 via GitHub API)
- **microsandbox** (now `superradcompany/microsandbox`, Apache-2.0): microVMs for untrusted workloads with hardware isolation, a vendor-claimed average boot under 100 ms, an embeddable library with no daemon, and support for Linux with KVM and macOS on Apple Silicon. A hosted "microsandbox cloud" is launching — [GitHub README](https://github.com/superradcompany/microsandbox). LogRocket's comparison lists it as libkrun-based — [LogRocket](https://blog.logrocket.com/comparing-ai-agent-sandbox-platforms-e2b-modal-daytona-and-more/)
- **Modal**: gVisor by default. Its sandbox execution engine is closed-source behind the SDK (the `modal-client` SDK is Apache-2.0) — [Fly.io comparison](https://fly.io/learn/sprites-vs-e2b-vs-modal-vs-daytona/); [LogRocket](https://blog.logrocket.com/comparing-ai-agent-sandbox-platforms-e2b-modal-daytona-and-more/); [modal-labs/modal-client](https://github.com/modal-labs/modal-client)
- Third-party cold-start measurements: E2B ~717 ms create / 662 ms resume; Daytona ~742 ms create / 1254 ms resume; Modal ~2437 ms create. Microsandbox's sub-200 ms figure is a vendor claim only — [LogRocket](https://blog.logrocket.com/comparing-ai-agent-sandbox-platforms-e2b-modal-daytona-and-more/). These conflict with a DEV listicle (E2B ~150 ms, Daytona ~90 ms) — [DEV](https://dev.to/nebulagg/top-5-code-sandboxes-for-ai-agents-in-2026-58id). Treat all cold-start numbers as configuration-dependent.
- **Pyodide**: a WebAssembly Python distribution for browser/Node.js, licensed MPL-2.0 — [pyodide/pyodide](https://github.com/pyodide/pyodide)

### Inferences
- For a sovereign, self-hosted platform the practical shortlist:
  - **(a) agent-sandbox + Kata (or gVisor) on the existing K8s**: Kubernetes-native, Apache-2.0, warm pools, fits the existing ops model.
  - **(b) E2B Embed / E2B runtime**: the most complete product surface (egress allowlist, snapshots, SDK), but the public Embed is single-node, and multi-node HA means operating the full runtime or buying enterprise.
  - **(c) microsandbox**: embeddable, for a lighter per-node design.
- Firecracker and Kata both need KVM, so bare-metal or nested-virt-capable nodes. That is an infra prerequisite to confirm with DevOps. gVisor runs without KVM.
- Isolation ranking for hostile code: VM-based (Firecracker / Kata / libkrun) > gVisor > nsjail/seccomp > rlimits-only. WASM/Pyodide is strong for pure-Python compute, but its package compatibility limits it for general uploaded tools.
- Whichever runtime is chosen, the sandbox needs default-deny egress, no cloud-metadata or cluster-internal reachability, per-tenant sandbox separation (no sandbox reuse across tenants), CPU/memory/time quotas tied to tenant budgets, and no long-lived secrets inside. Credentials should be injected as short-lived, audience-bound tokens.
- Do not adopt Daytona OSS: it is archived, AGPL, and core development has gone private. Modal is not self-hostable, so it fails sovereignty requirements.

### Gaps
- No independent, like-for-like cold-start benchmark of Kata vs gVisor vs Firecracker vs libkrun on the same hardware was found for 2026.
- I could not verify Pyodide/WASM sandbox escape history, or the CPython-on-WASI server-side options (e.g., wasmtime-based), in this session.
- I did not determine whether E2B's open runtime supports multi-node self-hosting without an enterprise agreement (the README directs scale-out to sales).
- No published sandbox-escape CVE survey for gVisor/Firecracker/Kata in 2025–26 was retrieved.

---

## Q6. Data residency / sovereignty (India DPDP Act) for agents and tool calls

### Takeaway
The DPDP Rules were notified in November 2025 with an 18-month runway, so most obligations apply by about 13 May 2027. Cross-border transfer is permitted by default except to government-restricted countries, subject to conditions in the Rules. Significant Data Fiduciaries may be barred from transferring certain data or traffic data abroad. For an agent platform, every tool call, hosted sandbox, external MCP server and LLM call is potentially a cross-border transfer and processor relationship. That favours self-hosted sandboxes and in-country tool endpoints.

### Cited Findings
- The DPDP Rules 2025 were notified on 13 Nov 2025 (one source says 14 Nov). Rules 1, 2 and 17–21 took effect immediately. Most obligations have an 18-month runway, to about 13 May 2027 — [Bar & Bench](https://www.barandbench.com/view-point/meity-notifies-final-digital-personal-data-protection-rules-2025); [Khaitan & Co ERGO](https://www.khaitanco.com/sites/default/files/2025-11/ERGO%20-%20Digital%20Personal%20%20Data%20Protection%20Rules%20-%2015%20November%202025.pdf); [Legal500 / Saga Legal](https://www.legal500.com/firms/237811-saga-legal/c-india/news-and-developments/the-privacy-timer-starts-now-analysing-the-dpdp-rules-and-its-18-month-countdown)
- Section 16 of the Act allows transfer outside India except to countries the government restricts by notification. The Rules add conditions the Central Government may specify, and merge the draft's two cross-border conditions into one test — [Mondaq](https://www.mondaq.com/india/data-protection/1708164/digital-personal-data-protection-rules-2025-notified); [SCC Online](https://www.scconline.com/blog/post/2025/12/26/digital-personal-data-protection-rules-2025-key-highlights/)
- SDFs are designated by volume and sensitivity of data. One source reports a Rules provision barring SDFs from transferring specified personal data and traffic data outside India. Sources disagree on the exact rule number — [Mondaq analysis](https://www.mondaq.com/india/data-protection/1708434/operationalising-indias-data-protection-regime-analysing-the-newly-notified-dpdp-rules-2025); [India Briefing](https://www.india-briefing.com/news/dpdp-rules-2025-india-data-protection-law-compliance-40769.html)
- E2B Embed is positioned for "customers whose data has to stay put, in government and in regulated industries", with "nothing leaves the node" — [E2B Embed](https://github.com/e2b-dev/runtime/blob/main/embed/README.md)

### Inferences
- AI Switch is a processor for tenants who are fiduciaries, and some tenants may be SDFs. The agent framework should:
  - tag each registered tool/MCP server with its hosting jurisdiction
  - let tenant policy (in the same Cedar/OPA engine) forbid out-of-country tools for agents that handle personal data
  - keep sandboxes, agent memory, traces and audit logs in-country
  - avoid hosted sandboxes (Modal, E2B Cloud) for sovereign tenants
- Agent traces, prompts and tool I/O are themselves personal data stores. Retention and erasure must cover the trace pipeline (OpenSearch) and agent memory, not only primary DBs.

### Gaps
- I did not read the gazette text. Rule numbering for cross-border transfers and SDF localisation is inconsistent across law-firm summaries, so verify against the official notification.
- No sector-specific overlay (RBI data localisation, CERT-In 6-hour incident reporting, MeitY cloud empanelment) was researched in this session. These likely matter for government and BFSI tenants.
