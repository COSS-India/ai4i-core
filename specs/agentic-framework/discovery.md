# Discovery and sharing of tools, agents and skills

An institution (tenant) sees its own tools, agents and skills, the platform-wide ones, and the ones other institutions have made public. The owner decides what is public; everything is private by default. The adopter admin (ADMIN) also sees every institution's items, private ones included, read-only.

## 1. Visibility

| Value | Who can see and use the item |
|---|---|
| `private` (default) | The owning institution only |
| `public` | Every institution, once the item has a published version |

- Set on `tools`, `agents` and `skills`; not on versions, tool servers or credentials. A tool server can hold read and write tools; the owner shares tool by tool.
- Another institution sees only published and deprecated versions of a public item. Drafts, retired versions and the agent's instructions stay with the owner.
- Other institutions' lists show public items that are active and have a published or deprecated version.
- Platform-wide items (`tenant_id` NULL) are visible to every institution and have no visibility to change (409 `VISIBILITY_NOT_APPLICABLE`; a database CHECK keeps them `private`).

## 2. Stored credentials

A stored credential is never used for an institution other than the tool's owner. A platform-wide tool's credential is the platform's and serves every institution; the rules below don't apply to it.

- A tool can be made public only while its server has no stored credential (409 `CREDENTIAL_NOT_SHAREABLE`).
- A credential can't be attached to a server while any of its tools is public (409 `PUBLIC_TOOLS_ON_SERVER`).
- An agent can be made public only when none of its published or deprecated versions binds a tool whose server holds a stored credential (409 `CREDENTIAL_NOT_SHAREABLE`). Publishing a version of a public agent applies the same check (`CREDENTIAL_NOT_SHAREABLE` in the publish errors).
- At call time, a binding that would use a stored credential for another institution is refused with `TOOL_NOT_SHARED`.

## 3. Data model

Migration `f3b8a1c6d2e7` (parent `d7a3c9e5b1f8`):

```sql
SET LOCAL lock_timeout = '5s';
CREATE TYPE registry_visibility AS ENUM ('private', 'public');
ALTER TABLE tools  ADD COLUMN visibility registry_visibility NOT NULL DEFAULT 'private';
ALTER TABLE agents ADD COLUMN visibility registry_visibility NOT NULL DEFAULT 'private';
ALTER TABLE skills ADD COLUMN visibility registry_visibility NOT NULL DEFAULT 'private';
CREATE INDEX ix_tools_public_name  ON tools  (name, id) WHERE visibility = 'public';
CREATE INDEX ix_agents_public_name ON agents (name, id) WHERE visibility = 'public';
CREATE INDEX ix_skills_public_name ON skills (name, id) WHERE visibility = 'public';
ALTER TABLE tools  ADD CONSTRAINT ck_tools_visibility_tenant  CHECK (tenant_id IS NOT NULL OR visibility = 'private');
ALTER TABLE skills ADD CONSTRAINT ck_skills_visibility_tenant CHECK (tenant_id IS NOT NULL OR visibility = 'private');
```

- Adding a NOT NULL column with a constant default changes table metadata only; existing rows read `private`.
- `lock_timeout` makes the migration fail fast instead of queueing registry reads behind its brief exclusive locks.
- Downgrade drops the indexes, constraints, columns and type; every item becomes private.

## 4. Access rules (harness-service `app/registry/services/scope.py`)

| Check | Rule |
|---|---|
| `ensure_visible` | Own institution's or platform-wide row; another institution's row only when the read opts in (`shared`) and the row is public, active, and has a published or deprecated version (the same rule as the lists) |
| `ensure_writable` | Own institution's row; a platform-wide row needs ADMIN. No opt-in for shared rows |

- Every write (update, new version, publish, deprecate, retire, delete, refresh, credential change, visibility change) is the owner's. Another institution's public item answers 404 on a write, the same as a private one.
- ADMIN reads every institution's rows (the read paths admit them for ADMIN): tools, tool servers, agents and skills, with every version, the agent's spec and its bindings in full. Stored credentials are never returned. ADMIN's writes follow the same rule as everyone's: its own institution's rows, and platform-wide ones.
- A private item of another institution answers 404 on every read and write, except reads by ADMIN.

## 5. API

| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/v1/tools` | Tool catalog: each tool with its server's name, type and endpoint |
| GET | `/api/v1/tool-versions` | Bindable tool versions: own, platform-wide, and published or deprecated versions of other institutions' public tools |
| GET | `/api/v1/agents` | Own agents and other institutions' public ones |
| GET | `/api/v1/skills` | Own, platform-wide and other institutions' public skills |
| PATCH | `/api/v1/tools/{id}/visibility` | `{"visibility": "public" \| "private", "confirm": false}` |
| PATCH | `/api/v1/agents/{id}/visibility` | same body |
| PATCH | `/api/v1/skills/{id}/visibility` | same body |

| Endpoint | Permission (`api_permissions.json`) |
|---|---|
| `GET /api/v1/tools` | `tools.read` (150) |
| `PATCH /api/v1/tools/{id}/visibility`, `PATCH /api/v1/skills/{id}/visibility` | `tools.publish` (152) |
| `PATCH /api/v1/agents/{id}/visibility` | `agents.publish` (155) |

Each of the four endpoints needs its own APISIX route (forward-auth to `/api/v1/auth/validate`, upstream harness-service), like the other registry routes.

`GET /api/v1/tool-servers` and the credential endpoints are owner-only. `GET /api/v1/tool-servers/{id}` is the owner's, and ADMIN reads it too; its `owned` is false for another institution's server.

### 5.1 Lists

| Parameter | Values |
|---|---|
| `owner` | `mine` (own institution), `shared` (platform-wide and other institutions' public items), `all` (default), `every` (ADMIN only, 403 otherwise: every institution's items, private ones included) |
| `tenant_id` | With `owner=every`: one institution's items (422 with any other `owner`). `GET /tool-versions` refuses `owner=every` (422): another institution's private versions can't be bound |

- Lists are ordered by name and return at most `REGISTRY_LIST_LIMIT` rows (harness-service setting, default 1,000); `GET /tool-versions` keeps its order by server name, tool name, newest version first.
- A list that stops at that limit answers `truncated: true` (otherwise `false`), harness-service logs a warning, and the UI says only the first rows are listed.
- One query per list: the visibility rule is its WHERE clause. The partial index `ix_<table>_public_name` serves the other institutions' public rows.
- Every item carries `visibility` and `owned` (true for the caller's institution). Tool items carry `credential_attached` for the caller's own tools only.

### 5.2 Making an item public

- Needs ADMIN or TENANT_ADMIN of the owning institution: another institution gets 404, a user without a write role 403.
- The item needs a published version (409 `NOT_PUBLISHED`; deprecated versions don't count) and must not be retired (409).
- Tools and agents: the stored-credential rules of section 2.

### 5.3 Making an item private

- Without `confirm: true` the call answers 409 `CONFIRMATION_REQUIRED` and changes nothing. For tools and skills the message counts the other institutions' agent versions that bind it, e.g. "1 agent version of 1 other institution uses it and will be refused when calling it." Messages are written for the person changing it, and the UI shows them as they are.
- With `confirm: true` the item is private at once.
- Setting the current value again changes nothing.
- Locks: making a tool public takes its server FOR SHARE, then the tool FOR UPDATE, the order refresh and credential changes use. Publishing an agent version takes the agent FOR SHARE, so a concurrent make-public checks the new version too.
- Each change writes one `registry_audit` row: action `update`, `before`/`after` `{"visibility": ...}`.

## 6. Using another institution's item

| Action | Behaviour |
|---|---|
| Bind A's public tool or skill in B's agent | Allowed in drafts and at publish, for published (tools) or published and deprecated (skills) versions |
| Run A's public agent (runs API, A2A, playground) | Allowed with B's API key or session; the run, its thread and its usage are B's |
| Change A's item | 404 |

- A public agent is a service its owner offers: it runs with its owner's tools and skills, whichever institution runs it. A bound tool or skill must be visible to the agent's owner: its own, platform-wide or public.
- A run is offered only the tools it can call: a bound tool that is no longer visible to the agent's owner, or that would use another institution's stored credential, is left out of the run's tools, and a call to it is refused (`TOOL_NOT_SHARED`).
- Another institution sees a public agent's version without its spec, and its bindings and skills by name only (no tool or skill ids, no `arg_constraints`).
- Billing follows the run: LLM usage and `tool-call` usage are billed to the run's institution.

### 6.1 After the owner makes an item private

| Item | Other institutions |
|---|---|
| Tool | Calls answer `TOOL_NOT_SHARED` ("Tool '<name>' is no longer shared with your institution by its owner."), returned to the model like any tool error and not billed. A binding cached by the gateway allows calls for up to `BINDING_CACHE_TTL_S` (30 s). |
| Skill | Left out of the agent's skills, as a retired skill is |
| Agent | New runs: 404 `AGENT_NOT_FOUND`. A running run fails with `AGENT_NOT_FOUND` ("Agent no longer exists or is no longer shared with this tenant.") at its next agent refresh. |

- Their agent versions that bind the item stay published; publishing a new version with that binding fails (`TOOL_VERSION_NOT_FOUND` / 404).
- A public skill can't be retired (409 `SKILL_SHARED`): the owner makes it private first, which warns about other institutions' agents. A private skill's retirement is then blocked (409 `SKILL_IN_USE`) only by the owner's own published or deprecated agent versions; a platform admin's `force` overrides both.
- The binding lookup (`resolve_bound_tool`) raises `TOOL_NOT_SHARED` when the binding exists and the tool is no longer visible to the agent's owner or would lend a credential; the binding's existence shows the caller already knew the tool. The gateway does not cache that answer.

## 7. UI

| Page | Behaviour |
|---|---|
| Tools | Tabs: **Tools** (catalog: name, type, endpoint, effect, status, published version, owner, visibility; filter All / Mine / Platform and shared) and **Servers** (registration and server detail). A row opens the tool's versions. |
| Tool server | A visibility switch per tool; disabled with a reason while the server holds a stored credential |
| Agents | Owner and visibility columns; filter All agents / My agents / Shared with us. A shared agent opens read-only (no instructions), with Runs and Playground. The owner's page has a visibility switch. |
| Skills | Owner and visibility columns; filter All / My skills / Platform and shared. The skill drawer has a visibility switch for the owner. |
| Agent builder | Bindable tools include other institutions' public ones, labelled `shared` |

- Making an item private shows the platform's `CONFIRMATION_REQUIRED` message in a confirm dialog; confirming repeats the call with `confirm: true`.
- The adopter admin's filter has a fourth option, **All institutions**, and then an institution picker (names from the tenant directory). Rows of other institutions show the institution's name as owner and their visibility. Another institution's agent opens read-only; a private one has no Runs or Playground, since only its institution can run it. Another institution's tool server opens read-only: no refresh, status, sharing or publish controls.
- List views load the list once, then search and page in the browser.

## 8. Out of scope

- Owner institution names in institutions' lists (shown as `Shared`; the admin view shows them).
- Usage reports for the owner of a public item.
- Other institutions attaching their own credential to a shared tool definition.
