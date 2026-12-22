# Discovery and sharing of tools, agents and skills

An institution (tenant) sees its own tools, agents and skills, the platform-wide ones, and what other institutions share that is published. Items are shared by default; the owner can keep them private. The adopter admin (ADMIN) also sees every institution's items, private ones included, read-only.

## 1. Visibility

| Value | Who can see and use the item |
|---|---|
| `public` (default) | Every institution, once something of it is published |
| `private` | The owning institution only |

- Set on `tool_servers`, `agents` and `skills`. Tools are shared per server: every institution sees and can bind the tools of a public, active server that have a published version, and sees their published and deprecated versions. Versions in review and retired ones stay with the owner.
- Another institution sees only published and deprecated versions of a public agent or skill. Drafts, failed and retired versions and the agent's instructions stay with the owner.
- Platform-wide items (`tenant_id` NULL) are visible to every institution and have no visibility to change (409 `VISIBILITY_NOT_APPLICABLE`; a database CHECK keeps them `private`).

## 2. API keys

A tool server that takes an API key names its header (`config.auth_header`). Each institution that uses the server stores its own key for it (`tool_credentials`, one per server and institution); a platform-wide server can also carry a default key, set by ADMIN, for institutions without their own.

- A call for an institution uses that institution's key, else the server's default key, else the owner's key when the owner shares it (`share_key`, set with `PATCH /tool-servers/{id}/share-key`, which needs `tools.publish`). No other institution's key is used.
- `PUT /tool-servers/{id}/credential` stores the caller's institution's key for a server it can use: its own, a platform-wide one, or another institution's public one. `DELETE` removes it, also after the server stops being shared. Keys are write-only.
- A public agent can't bind a tool that takes a key on a private server unless the owner shares its key: other institutions could not store theirs (`TOOL_KEY_NOT_SHAREABLE` at review, and 409 when making the agent public). The same 409 refuses making such a server private, or making a private server take a key, while the owner's public agents use its tools.
- Without a key, a call answers `TOOL_CREDENTIAL_MISSING`, and an agent that binds the tool is refused at run start (`AGENT_TOOL_UNAVAILABLE`, "needs an API key your institution has not set").
- A shared server's detail and catalog rows show its URL without userinfo, query or fragment, which may hold a key; the owner sees it in full.

## 3. Access rules (harness `app/registry/services/scope.py`)

| Check | Rule |
|---|---|
| `ensure_visible` | Own institution's or platform-wide row; another institution's row only when the read opts in (`shared`) and the row is shared and usable (a published tool on a public active server; a public, active agent or skill with a published or deprecated version) |
| `ensure_writable` | Own institution's row; a platform-wide row needs ADMIN. No opt-in for shared rows |

- Every write (edit, test, review, refresh, status, visibility, new version, publish, deprecate, retire, delete) is the owner's. Another institution's shared item answers 404 on a write, the same as a private one. The one exception is the caller's own API key for a server it can use (section 2).
- ADMIN reads every institution's rows: tool servers, tools (with their tests), agents (with every version, the spec and the tools in full) and skills. Keys are never returned. ADMIN's writes follow the same rule as everyone's: its own institution's rows, and platform-wide ones.
- A private item of another institution answers 404 on every read and write, except reads by ADMIN.

## 4. API

| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/v1/tools?owner=&status=` | Tool catalog: each tool with its server's name, type, endpoint and visibility |
| GET | `/api/v1/tool-servers/{id}` | The owner's server; another institution's public server with its published tools only |
| GET | `/api/v1/agents` | Own agents and other institutions' public ones |
| GET | `/api/v1/skills` | Own, platform-wide and other institutions' public skills |
| PATCH | `/api/v1/tool-servers/{id}/visibility` | `{"visibility": "public" \| "private", "confirm": false}` |
| PATCH | `/api/v1/agents/{id}/visibility` | same body |
| PATCH | `/api/v1/skills/{id}/visibility` | same body |
| PUT, DELETE | `/api/v1/tool-servers/{id}/credential` | the caller's institution's key (section 2) |

| Endpoint | Permission (`api_permissions.json`) |
|---|---|
| `GET /api/v1/tools`, `GET /api/v1/tool-servers/{id}` | `tools.read` (150) |
| `PUT`, `DELETE /api/v1/tool-servers/{id}/credential` | `tools.write` (151) |
| `PATCH /api/v1/tool-servers/{id}/visibility`, `PATCH /api/v1/skills/{id}/visibility` | `tools.publish` (152) |
| `PATCH /api/v1/agents/{id}/visibility` | `agents.publish` (155) |

The registry routes are served by harness-service; each needs its APISIX route (forward-auth to `/api/v1/auth/validate`, upstream harness-service).

### 4.1 Lists

| Parameter | Values |
|---|---|
| `owner` | `mine` (own institution), `shared` (platform-wide and other institutions' shared items), `all` (default), `every` (ADMIN only, 403 otherwise: every institution's items, private ones included) |
| `tenant_id` | With `owner=every`: one institution's items (422 with any other `owner`) |

- Lists are ordered by name and return at most `REGISTRY_LIST_LIMIT` rows (harness setting, default 1,000).
- A list that stops at that limit answers `truncated: true` (otherwise `false`), the harness logs a warning, and the UI says only the first rows are listed.
- One query per list: the visibility rule is its WHERE clause. The partial index `ix_<table>_public_name` serves the other institutions' public rows.
- Every item carries `owned` (true for the caller's institution); tool items carry their server's `visibility`.

### 4.2 Making an item public

- Needs ADMIN or TENANT_ADMIN of the owning institution: another institution gets 404, a user without a write role 403.
- An item can be made public at any time, before or after review: other institutions see only what of it is published. A retired agent or skill can't be made public (409).

### 4.3 Making an item private

- Without `confirm: true` the call answers 409 `CONFIRMATION_REQUIRED` and changes nothing. For tool servers and skills the message counts the other institutions' agent versions that bind it, e.g. "1 agent version of 1 other institution uses it and will be refused when calling it." Messages are written for the person changing it, and the UI shows them as they are.
- With `confirm: true` the item is private at once.
- Setting the current value again changes nothing.

## 5. Using another institution's item

| Action | Behaviour |
|---|---|
| Bind A's published shared tool, or A's public skill, in B's agent | Allowed in drafts and at review |
| Run A's public agent (runs API, A2A, playground) | Allowed with B's API key or session; the run, its thread and its usage are B's |
| Change A's item | 404 |

- A public agent is a service its owner offers: it runs with its owner's tools and skills, whichever institution runs it, and with the running institution's API keys. A bound tool must be usable by the agent's owner: its own, platform-wide or on a public server.
- A run starts only when every bound tool can be called now: published, on an active server, still shared, and with a key when its server takes one. Otherwise it is refused (409 `AGENT_TOOL_UNAVAILABLE`, naming the tools and why), so a reviewed agent never runs with part of its tools.
- Another institution sees a public agent's version without its spec, and its tools and skills by name only (no tool or skill ids).
- Billing follows the run: LLM usage and `tool-call` usage are billed to the run's institution.

### 5.1 After the owner makes an item private

| Item | Other institutions |
|---|---|
| Tool server | Calls answer `TOOL_NOT_SHARED` ("Tool '<name>' is no longer shared with your institution by its owner."), returned to the model like any tool error and not billed; new runs of agents that bind its tools are refused (`AGENT_TOOL_UNAVAILABLE`). A binding cached by the gateway allows calls for up to `BINDING_CACHE_TTL_S` (30 s). |
| Skill | Left out of the agent's skills, as a retired skill is |
| Agent | New runs: 404 `AGENT_NOT_FOUND`. A running run fails with `AGENT_NOT_FOUND` at its next agent refresh. |

- Their agent versions that bind the item stay published; a new version with that binding fails review (`TOOL_NOT_FOUND`).
- A public skill that other institutions' published or deprecated agent versions use can't be retired (409 `SKILL_SHARED`): the owner makes it private first, which warns them. Otherwise retirement is blocked (409 `SKILL_IN_USE`) only by the owner's own published or deprecated agent versions; a platform admin's `force` overrides both.

## 6. UI

| Page | Behaviour |
|---|---|
| Tools | Tabs: **Tools** (catalog: name, type, server, endpoint, effect, status, published, owner, server visibility; filter All / Mine / Platform and shared) and **Servers** (registration and server detail). A row opens the tool: definition, output schema, limits, tests and review for the owner; read-only for others. |
| Tool server | The owner's visibility switch, and the API key: the caller's own key set or not, or the platform default, with set and remove |
| Agents | Owner and visibility columns; filter All agents / My agents / Shared with us. A shared agent opens read-only (no instructions), with Runs and Playground. The owner's page has a visibility switch and a test-and-review drawer per version. |
| Skills | Owner and visibility columns; filter All / My skills / Platform and shared. The skill drawer has a visibility switch for the owner. |
| Agent builder | Bindable tools are published ones, other institutions' labelled `shared` |

- Making an item private shows the platform's `CONFIRMATION_REQUIRED` message in a confirm dialog; confirming repeats the call with `confirm: true`.
- The adopter admin's filter has a fourth option, **All institutions**, and then an institution picker (names from the tenant directory). Rows of other institutions show the institution's name as owner and their visibility. Another institution's agent opens read-only; a private one has no Runs or Playground, since only its institution can run it.
- List views load the list once, then search and page in the browser.

## 7. Out of scope

- Owner institution names in institutions' lists (shown as `Shared`; the admin view shows them).
- Usage reports for the owner of a public item.
- Review of a shared tool by the platform before other institutions can use it (product question, design.md §14).
