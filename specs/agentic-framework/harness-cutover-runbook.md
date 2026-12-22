# Harness cutover runbook

Moves the agent registry and agent runtime from `ai4iplatform_core` to `ai4iplatform_harness` in one environment. Design: `harness-decoupling.md` §8.

## Before the window
- platform-core with `GET /internal/model-services/{service_id}/capability` deployed.
- `ai4iplatform_harness` created and migrated to head: `./scripts/migrate.sh ai4iplatform_harness upgrade head` (head `a7838b12edf8`).
- A new 32-byte key for `HARNESS_CREDENTIALS_ENCRYPTION_KEY` in the secret store:
  `python -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"`.
- The new harness release built and ready, configured with:

| Setting | Value |
|---|---|
| `HARNESS_DB_NAME` | `ai4iplatform_harness` |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` | the harness database user (rights on `ai4iplatform_harness` only) |
| `HARNESS_CREDENTIALS_ENCRYPTION_KEY` | the new key |
| `PLATFORM_CORE_URL` | platform-core's internal URL (capability call at publish) |
| `INTERNAL_SERVICE_TOKEN` | unchanged |

## Routes
The APISIX routes for these paths move from platform-core to harness-service (same forward-auth): `/api/v1/tool-servers*`, `/api/v1/tool-credentials*`, `/api/v1/tool-versions*`, `/api/v1/tools*`, `/api/v1/agents*`, `/api/v1/skills*`. `/api/v1/models/{id}/tool-capability` stays on platform-core. The UI's own API proxy (`frontend/simple-ui/src/pages/api/v1/[...proxy].ts`, used where the UI calls the services directly) routes the same segments to harness-service from this release.

## Steps

| Step | Action | Check |
|---|---|---|
| 1. Freeze | APISIX answers 503 on `POST`, `PUT`, `PATCH` and `DELETE` of the registry paths above, on `POST /api/v1/runs` and on `POST /api/v1/a2a/{agent_id}` | A write and a new run return 503 |
| 2. Drain | Wait until no run is queued or running (at most 600 s) | `SELECT count(*) FROM agent_runtime.runs WHERE status IN ('queued','running')` on `ai4iplatform_core` is 0 |
| 3. Copy | In a container of the new harness image (it has the script and its dependencies), with `SOURCE_DATABASE_URL` (`ai4iplatform_core`, read), `TARGET_DATABASE_URL` (`ai4iplatform_harness`, table owner), `SERVICE_CREDENTIALS_ENCRYPTION_KEY` and `HARNESS_CREDENTIALS_ENCRYPTION_KEY` set: `python scripts/copy_from_platform_core.py` | Prints `Committed.`; every table `ok`; credentials `all`; then marks schema `agent_runtime` in the source as moved (or prints the `COMMENT ON SCHEMA` for its owner to run). Exit 2 = refused (reason printed), exit 1 = verification failed, nothing committed |
| 4. Deploy and smoke | Deploy the new harness release. Freeze stays on; call the harness directly | List and open a tool, agent and skill; publish a version; run an agent with a tool call; continue an existing thread |
| 5. Open | Switch the routes above to harness-service; deploy the UI release; lift the freeze | The same smoke through APISIX |

Re-check a copy at any time with `python scripts/copy_from_platform_core.py --verify`.

## Rollback
- Up to step 4: deploy the previous harness release (it reads `ai4iplatform_core`), clear the moved marker with `COMMENT ON SCHEMA agent_runtime IS NULL` on `ai4iplatform_core`, lift the freeze. The data in `ai4iplatform_core` is unchanged; without the marker, the revision that drops the old tables refuses to run. Empty `ai4iplatform_harness` before a retry: `./scripts/migrate.sh ai4iplatform_harness downgrade base` then `upgrade head`.
- After step 5: writes made through the harness exist only in `ai4iplatform_harness`.

## After the window
The old tables and code are removed in the next release (design §10, PR 5), once the environment has run on the harness database. Its `ai4iplatform_core` revision drops them only when they are empty or marked as moved by the copy; otherwise it stops with an error pointing here.
