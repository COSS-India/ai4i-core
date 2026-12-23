# A2A endpoints for published agents

Every published AI Switch agent is reachable over the A2A protocol, so A2A clients (LiteLLM, other agent platforms, the `a2a-sdk` client) can register and call it without the AI Switch runs API. An A2A task is an AI Switch run; an A2A context is a thread.

## 1. Endpoints

| Method | Path | Permission |
|---|---|---|
| GET | `/api/v1/a2a/{agent_id}/.well-known/agent-card.json` | `agents.run` (156) |
| POST | `/api/v1/a2a/{agent_id}` (JSON-RPC 2.0) | `agents.run` (156) |

- Served by harness-service, behind the same forward-auth as `/api/v1/runs`. The caller's tenant, user, application and API key come from the forward-auth headers.
- API key only: both paths return 401 without `X-API-Key-ID`, so a user's login cannot call A2A. Every A2A run is checked against the key's tier, budget and quota and billed to its application.
- Another tenant's agent that isn't public (discovery.md), or an agent with no published version, returns 404 on both paths.
- Clients register the base URL `https://<host>/api/v1/a2a/{agent_id}` with header `Authorization: Bearer <AI Switch API key>`.

## 2. Protocol versions and binding

- Server library: `a2a-sdk` (official), JSON-RPC binding.
- A2A 1.0 and 0.3 are served on the same endpoint (`enable_v0_3_compat`). LiteLLM's chat bridge sends 0.3 `message/send` and `message/stream`; the `a2a-sdk` 1.x client sends 1.0 `SendMessage`.
- The agent card carries both the 1.0 fields (`supportedInterfaces`) and the 0.3 fields (`url`, `protocolVersion`, `preferredTransport`).
- Top-level request members other than `jsonrpc`, `id`, `method` and `params` are dropped before dispatch. LiteLLM's `message/stream` request carries `"stream": true` there, which the SDK otherwise rejects as an invalid request.
- The SDK's own OpenTelemetry spans are off (`OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=false`); each call is traced as its run.

## 3. Agent card

| Field | Value |
|---|---|
| `name` | agent name |
| `description` | `AI Switch agent <name>.` |
| `version` | latest published version number |
| `supportedInterfaces` | one JSON-RPC interface at the agent's base URL |
| `capabilities` | `streaming: true`, `pushNotifications: false` |
| `securitySchemes` | `bearer`: HTTP bearer (AI Switch API key or access token) |
| `defaultInputModes` / `defaultOutputModes` | `text/plain`, `application/json` / `text/plain` |
| `skills` | one per bound tool: exposed name, published description, tag `read` or `write` |

The agent's instructions are not in the card. The base URL comes from `A2A_PUBLIC_BASE_URL`; when unset, from the request (`X-Forwarded-Proto`/`X-Forwarded-Host`, else the request URL).

## 4. Methods

| A2A (1.0 / 0.3) | AI Switch |
|---|---|
| `SendMessage` / `message/send` | start a run on the latest published version; wait until it ends unless `returnImmediately` (0.3: `blocking: false`) |
| `SendStreamingMessage` / `message/stream` | start a run; stream task updates until it ends |
| `GetTask` / `tasks/get` | the run |
| `ListTasks` | the caller's runs of this agent, newest first; status filter `FAILED` matches failed runs, not expired ones |
| `CancelTask` / `tasks/cancel` | cancel the run |
| `SubscribeToTask` / `tasks/resubscribe` | stream updates of an existing run |
| push-notification config methods | `PushNotificationNotSupportedError` |
| `GetExtendedAgentCard` | `ExtendedAgentCardNotConfiguredError` |

A task that belongs to another agent, or that the caller cannot see under the runs visibility rules, is `TaskNotFoundError`.

### 4.1 Message input

- `text` parts become the user message, joined by newlines. `data` parts are added as compact JSON text.
- `raw` and `url` (file) parts: `ContentTypeNotSupportedError`. A message with no text or data: `InvalidParamsError`.
- `contextId` continues the caller's thread with that id. An unused one starts a new thread with that id: LiteLLM sends its trace id as `contextId` on every `message/send`, also on the first. Absent: a new thread with a generated id.
- A `contextId` that is not a UUID maps to a stable UUID per tenant, caller and agent. The response carries that UUID; either value continues the thread.
- A `contextId` in use by another tenant or caller, or by another agent, is `InvalidParamsError`.
- `taskId` on a new message: `UnsupportedOperationError`. Runs do not accept input after they start; a follow-up is a new task in the same context.

### 4.2 Task

| Task field | From the run |
|---|---|
| `id` | `run_id` |
| `contextId` | `thread_id` |
| `status.state` | queued → `SUBMITTED`, running → `WORKING`, completed → `COMPLETED`, failed and expired → `FAILED`, cancelled → `CANCELED` |
| `status.message` | failed runs only: agent message `<error code>: <error message>` |
| `status.timestamp` | `ended_at`, else `started_at`, else `created_at` |
| `artifacts` | completed runs: one artifact `answer` — a `text` part for a text answer, a `data` part for a structured answer |
| `history` | `SendMessage` responses: the request message |
| `metadata` | `agent_version`, `steps`, `tool_calls`, `input_tokens`, `output_tokens` |

### 4.3 Stream

1. `Task` in its current state.
2. `TaskStatusUpdateEvent` `WORKING` when the run starts, and on each tool step, with `metadata.event` (`step.tool.started`, `step.tool.completed`) and `metadata.tool`. No status message, so clients that print status messages print nothing.
3. On completion: `TaskArtifactUpdateEvent` (`answer`, `lastChunk: true`), then `TaskStatusUpdateEvent` `COMPLETED`.
4. On failure or cancel: `TaskStatusUpdateEvent` `FAILED` (with the error message) or `CANCELED`.

### 4.4 Errors

| AI Switch | A2A |
|---|---|
| agent not found, version not published | HTTP 404 (before JSON-RPC dispatch) |
| agent suspended or retired, thread of another agent, `contextId` in use by another caller | `InvalidParamsError`, `data.code` = AI Switch error code |
| run queue or registry unavailable | `InternalError` |
| run already ended (cancel) | `TaskNotCancelableError` |

## 5. Billing, limits and tracing

An A2A call starts an ordinary run: the same run token, PPU usage records against the caller's application, budget and quota checks, PII policy, tool-gateway checks, limits and trace as `POST /api/v1/runs`.

## 6. Deployment

- `api_permissions.json`: the two endpoints, permission 156.
- APISIX: route `/api/v1/a2a/*` to harness-service with the forward-auth plugin, as `/api/v1/runs/*`.
- `A2A_PUBLIC_BASE_URL`: the public origin, e.g. `https://dev.ai4inclusion.org`.

## 7. Not supported

- Push notifications, the HTTP+JSON and gRPC bindings, the extended agent card, signed agent cards.
- Calling external A2A agents from AI Switch agents.
