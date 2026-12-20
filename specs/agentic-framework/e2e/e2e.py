"""End-to-end scenarios for the agentic framework, through the edge (forward-auth).

Needs: edge on :8088, auth, platform-core, inference, tool-gateway, agent-runtime,
mcp_server.py on :8098, openapi_server.py on :8100, the billing consumer, OpenSearch,
and an OpenAI-compatible model service.
Env: TOKEN_A, TOKEN_B (tenant admins of two tenants), TOKEN_ADMIN, TOKEN_USER_A, TOKEN_VIEWER,
     INTERNAL_TOKEN, MODEL_ID, SERVICE_ID,
     MCP_URL (default http://localhost:8098/mcp), SCRIPTED=1 when the model is mock_llm.py.
     The billing scenario reads E2E_UI_EMAIL/E2E_UI_PASSWORD/E2E_API_KEY/E2E_API_KEY_ID from
     .local-test.env. The process scenarios (scripted only) need RUNTIME_START, a shell command
     that execs one agent-runtime in the foreground (PORT selects its port), RUNTIME_LOG_DIR and
     REDIS_URL (the runtime's Redis).
"""
import json
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

EDGE = os.getenv("EDGE_URL", "http://localhost:8088") + "/api/v1"
AUTH = os.getenv("AUTH_URL", "http://localhost:8081")
# The tool gateway is in-process inside harness-service now (app/gateway/), same port.
GATEWAY = os.getenv("GATEWAY_URL", "http://localhost:8096")
MCP_URL = os.getenv("MCP_URL", "http://localhost:8098/mcp")
MCP_BASE = MCP_URL.rsplit("/", 1)[0]
OPENAPI_URL = os.getenv("OPENAPI_URL", "http://localhost:8100")
OPENSEARCH = os.getenv("OPENSEARCH_URL", "http://localhost:9204")
PSQL = os.getenv("PSQL", "docker exec ai4v-postgres psql -U ai4i_user -d ai4iplatform_core_registry_scratch")
RUNTIME_START = os.getenv("RUNTIME_START")
RUNTIME_LOG_DIR = Path(os.getenv("RUNTIME_LOG_DIR", "/tmp"))
REDIS_URL = os.getenv("REDIS_URL")
RUN_STREAM, RUN_GROUP = "agent-runs", "agent-runtime"
SCRIPTED = os.getenv("SCRIPTED") == "1"
TA, TB, TADMIN = os.environ["TOKEN_A"], os.environ["TOKEN_B"], os.environ["TOKEN_ADMIN"]
TUSER, TVIEWER = os.environ["TOKEN_USER_A"], os.environ["TOKEN_VIEWER"]
c = httpx.Client(timeout=120)
RESULTS: list[tuple[str, bool, str]] = []
SUFFIX = uuid.uuid4().hex[:6]


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def data(r):
    body = r.json()
    return body.get("data", body) if isinstance(body, dict) else body


def wait_run(run_id, tok=TA, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        r = c.get(f"{EDGE}/runs/{run_id}", headers=h(tok)).json()
        if r["status"] in ("completed", "failed", "cancelled", "expired"):
            return r
        time.sleep(0.5)
    raise TimeoutError(run_id)


def start_run(agent_id, text, tok=TA, **kw):
    r = c.post(f"{EDGE}/runs", headers=h(tok), json={"agent_id": agent_id, "input": {"messages": [{"role": "user", "content": text}]}, **kw})
    assert r.status_code == 202, r.text
    return r.json()["run_id"]


def run(agent_id, text, tok=TA, **kw):
    return wait_run(start_run(agent_id, text, tok, **kw), tok)


def events(run_id, tok=TA, after=None):
    out = []
    headers = {**h(tok), **({"Last-Event-ID": str(after)} if after is not None else {})}
    with c.stream("GET", f"{EDGE}/runs/{run_id}/events", headers=headers) as s:
        ev = {}
        for line in s.iter_lines():
            if line.startswith("id:"):
                ev["id"] = int(line[3:])
            elif line.startswith("event:"):
                ev["type"] = line[6:].strip()
            elif line.startswith("data:"):
                ev["data"] = json.loads(line[5:])
            elif line == "" and ev:
                out.append(ev)
                ev = {}
    return out


def spec(max_steps=8):
    return {
        "instructions": "You are an AI Switch operations assistant. Use the tools to answer. "
                        "Only change a tenant's status when the user explicitly asks.",
        "graph": "react",
        "llm": {"temperature": 0, "max_tokens": 512, "parallel_tool_calls": True},
        "limits": {"max_steps": max_steps, "max_tool_calls": 10, "max_input_tokens": 100000,
                   "max_output_tokens": 10000, "max_wall_clock_s": 120, "max_same_call_repeats": 1},
    }

# ── shared helpers for the scenarios below ──

def local_env():
    p = Path(__file__).with_name(".local-test.env")
    if not p.exists():
        return {}
    return dict(l.split("=", 1) for l in p.read_text().splitlines() if "=" in l and not l.startswith("#"))


def sql_json(query):
    """Rows of `query` as dicts, read from the scratch DB with psql."""
    out = subprocess.run(PSQL.split() + ["-At", "-c", f"select coalesce(json_agg(q), '[]') from ({query}) q"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def trace_spans(trace_id):
    r = c.post(f"{OPENSEARCH}/traces-*/_search",
               json={"size": 1000, "query": {"term": {"context.trace_id.keyword": trace_id}}})
    return [hit["_source"] for hit in r.json()["hits"]["hits"]]


def poll(fn, done, timeout=90, every=2.0):
    """fn() until done(value) or timeout; returns the last value."""
    end = time.time() + timeout
    value = fn()
    while not done(value) and time.time() < end:
        time.sleep(every)
        value = fn()
    return value


def mcp_calls():
    return c.get(f"{MCP_BASE}/_calls").json()


def mcp_starts(tag):
    return [x for x in mcp_calls() if x["arguments"].get("tag") == tag and x["phase"] == "start"]


def mint_run_token(run_id, agent_id, agent_version_id, tenant_id=1, ttl=60):
    r = c.post(f"{AUTH}/internal/run-tokens", headers={"X-Internal-Service-Token": os.environ["INTERNAL_TOKEN"]},
               json={"tenant_id": tenant_id, "user_id": None, "application_id": None, "api_key_id": None, "tier_id": None,
                     "agent_id": agent_id, "agent_name": "e2e-agent", "agent_version_id": agent_version_id, "run_id": run_id,
                     "run_created_at": datetime.now(timezone.utc).isoformat(), "ttl_seconds": ttl})
    return r.json()["token"]


def publish_all(server, tok=TA):
    tv = {}
    for t in server["tools"]:
        vs = data(c.get(f"{EDGE}/tools/{t['id']}/versions", headers=h(tok)))
        v = vs[0] if isinstance(vs, list) else vs["items"][0]
        r = c.post(f"{EDGE}/tools/{t['id']}/versions/{v['version']}/publish", headers=h(tok))
        assert r.status_code == 200, r.text
        tv[t["name"]] = data(r)
    return tv


def make_agent(name, service_id, bindings, tok=TA, agent_spec=None):
    r = c.post(f"{EDGE}/agents", headers=h(tok), json={"name": name, "model_service_id": service_id,
                                                       "spec": agent_spec or spec(), "bindings": bindings})
    assert r.status_code in (200, 201), r.text
    agent = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{agent['id']}/versions/1/publish", headers=h(tok))
    assert r.status_code == 200, r.text
    return agent


def leaked_identity(headers: dict, secrets: list[str]) -> list[str]:
    """Header names that carry caller/run identity or a caller secret."""
    bad = {"authorization", "cookie", "x-tenant-id", "x-user-id", "x-run-id", "x-api-key-id", "x-agent-id", "x-agent-name",
           "x-agent-version-id", "x-auth-type", "x-permission-ids", "x-application-id"}
    return [k for k, v in headers.items() if k in bad or "eyJ" in v or any(sec and sec in v for sec in secrets)]


def listener_pid(port):
    out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def spawn_runtime(port, log_name):
    """Start one agent-runtime process (detached, so it outlives this script) on `port`."""
    log = open(RUNTIME_LOG_DIR / log_name, "ab")
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PORT": str(port)}
    proc = subprocess.Popen(["/bin/bash", "-c", f"exec {RUNTIME_START}"], env=env, stdout=log, stderr=log,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    ok = poll(lambda: _healthy(port), bool, timeout=60, every=1)
    return proc, ok


def _healthy(port):
    try:
        return httpx.get(f"http://localhost:{port}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def consumer_pid(consumer):
    """Run-stream consumer names are {hostname}-{pid}-{suffix}."""
    return int(consumer.rsplit("-", 2)[1])


# ── 7. sharing between tenants (discovery.md) ──

def _shared_ids(path, tok, owner="shared"):
    """Ids on every page of a registry list."""
    ids, cursor = set(), None
    while True:
        params = {"owner": owner, "limit": 200, **({"cursor": cursor} if cursor else {})}
        page = data(c.get(f"{EDGE}/{path}", headers=h(tok), params=params))
        ids |= {item["id"] for item in page["items"]}
        cursor = page["next_cursor"]
        if not cursor:
            return ids


def _call_tool(tenant_id, agent_id, agent_version_id, exposed_name, arguments):
    rid = str(uuid.uuid4())
    token = mint_run_token(rid, agent_id, agent_version_id, tenant_id=tenant_id)
    r = c.post(f"{GATEWAY}/internal/v1/tool-calls", headers=h(token),
               json={"run_id": rid, "tool_call_id": "s1", "exposed_name": exposed_name, "arguments": arguments})
    return r.json()


def _visibility(kind, item_id, tok, visibility, confirm=False):
    return c.patch(f"{EDGE}/{kind}/{item_id}/visibility", headers=h(tok),
                   json={"visibility": visibility, "confirm": confirm})


def scenario_sharing(service_id, credentialed_tool_id, credentialed_agent_id):
    """Tenant A (TA) shares a tool and an agent; tenant B (TB) finds and uses them."""
    tenant_b = 514
    open_url = f"{MCP_BASE}/open/mcp"
    r = c.post(f"{EDGE}/tool-servers", headers=h(TA), json={"name": f"in.e2e.share{SUFFIX}", "source_type": "mcp_remote",
                                                             "endpoint_url": open_url})
    assert r.status_code in (200, 201), r.text
    server = data(r)
    tools = {t["name"]: t for t in server["tools"]}
    tv = publish_all(server)
    tiers = tools["list_tiers"]

    # AC-1: private by default, for lists, search and a direct link
    check("sharing: a published tool is private by default", tiers["visibility"] == "private")
    check("sharing: B does not list A's private tool", tiers["id"] not in _shared_ids("tools", TB))
    check("sharing: B cannot open A's private tool",
          c.get(f"{EDGE}/tools/{tiers['id']}/versions", headers=h(TB)).status_code == 404)

    # The gateway checks the endpoint permissions (api_permissions.json) before the registry does.
    check("sharing: the tool catalog needs tools.read",
          c.get(f"{EDGE}/tools", headers=h(TVIEWER)).status_code == 403)
    check("sharing: changing visibility needs tools.publish",
          _visibility("tools", tiers["id"], TVIEWER, "public").status_code == 403)

    # AC-6: only A's admins change it
    r = _visibility("tools", tiers["id"], TUSER, "public")
    check("sharing: a non-admin of A cannot share A's tool", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    r = _visibility("tools", credentialed_tool_id, TA, "public")
    check("sharing: a tool with a stored credential cannot be shared",
          r.status_code == 409 and "CREDENTIAL_NOT_SHAREABLE" in r.text, f"{r.status_code} {r.text[:200]}")
    r = _visibility("tools", tiers["id"], TA, "public")
    check("sharing: A shares its tool", r.status_code == 200 and data(r)["visibility"] == "public", r.text[:200])
    r = _visibility("tools", tiers["id"], TB, "private", confirm=True)
    check("sharing: B cannot change A's shared tool", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/tools/{tiers['id']}/versions/1/deprecate", headers=h(TB))
    check("sharing: B cannot change A's shared tool's versions", r.status_code == 404, f"{r.status_code} {r.text[:200]}")

    # AC-2: B lists it with its type and endpoint, without opening a server
    page = data(c.get(f"{EDGE}/tools", headers=h(TB), params={"owner": "shared", "q": "list_tiers", "limit": 200}))
    row = next((t for t in page["items"] if t["id"] == tiers["id"]), None)
    check("sharing: B lists A's shared tool with type and endpoint",
          row is not None and row["owned"] is False and row["tool_server"]["source_type"] == "mcp_remote"
          and row["tool_server"]["endpoint_url"] == open_url, json.dumps(row)[:300])
    check("sharing: B still cannot open A's tool server",
          c.get(f"{EDGE}/tool-servers/{server['id']}", headers=h(TB)).status_code == 404)

    # AC-4: B binds and calls it without registering it; A's server holds no credential
    binding = [{"tool_version_id": tv["list_tiers"]["id"], "exposed_name": "list_tiers"}]
    used = make_agent(f"b-uses-{SUFFIX}", service_id, binding, tok=TB)
    unused = make_agent(f"b-later-{SUFFIX}", service_id, binding, tok=TB)
    used_v = data(c.get(f"{EDGE}/agents/{used['id']}/versions/1", headers=h(TB)))
    unused_v = data(c.get(f"{EDGE}/agents/{unused['id']}/versions/1", headers=h(TB)))
    out = _call_tool(tenant_b, used["id"], used_v["id"], "list_tiers", {})
    check("sharing: B's agent calls A's shared tool", out.get("status") == "ok", json.dumps(out)[:300])

    # AC-5: A is warned first; then B's calls are refused with a clear error
    r = _visibility("tools", tiers["id"], TA, "private")
    check("sharing: making it private warns with what still uses it",
          r.status_code == 409 and "CONFIRMATION_REQUIRED" in r.text and "1 other tenant" in r.text,
          f"{r.status_code} {r.text[:300]}")
    r = _visibility("tools", tiers["id"], TA, "private", confirm=True)
    check("sharing: A makes it private after confirming", r.status_code == 200, r.text[:200])
    out = _call_tool(tenant_b, unused["id"], unused_v["id"], "list_tiers", {})
    check("sharing: B's call is refused with TOOL_NOT_SHARED",
          out.get("status") == "error" and out.get("error_code") == "TOOL_NOT_SHARED", json.dumps(out)[:300])
    check("sharing: B no longer lists it", tiers["id"] not in _shared_ids("tools", TB))

    # AC-3 / AC-4 for agents: A shares an agent; B finds and runs it, can't change it
    agent = make_agent(f"a-shared-{SUFFIX}", service_id,
                       [{"tool_version_id": tv["find_tenant"]["id"], "exposed_name": "find_tenant"}])
    r = _visibility("agents", credentialed_agent_id, TA, "public")
    check("sharing: an agent calling a credentialed tool cannot be shared",
          r.status_code == 409 and "CREDENTIAL_NOT_SHAREABLE" in r.text, f"{r.status_code} {r.text[:200]}")
    check("sharing: B does not list A's private agent", agent["id"] not in _shared_ids("agents", TB))
    r = _visibility("agents", agent["id"], TA, "public")
    check("sharing: A shares its agent", r.status_code == 200, r.text[:200])
    check("sharing: B lists A's shared agent", agent["id"] in _shared_ids("agents", TB))
    check("sharing: B's 'my agents' leaves it out", agent["id"] not in _shared_ids("agents", TB, owner="mine"))
    version = data(c.get(f"{EDGE}/agents/{agent['id']}/versions/1", headers=h(TB)))
    check("sharing: B sees A's agent without its instructions", version["spec"] is None, json.dumps(version)[:200])
    r = c.patch(f"{EDGE}/agents/{agent['id']}", headers=h(TB), json={"status": "suspended"})
    check("sharing: B cannot change A's shared agent", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    res = run(agent["id"], "Hello", tok=TB)
    check("sharing: B runs A's shared agent", res["status"] == "completed", json.dumps(res)[:300])
    check("sharing: the run is B's, not A's",
          c.get(f"{EDGE}/runs/{res['run_id']}", headers=h(TA)).status_code == 404
          and c.get(f"{EDGE}/runs/{res['run_id']}", headers=h(TB)).status_code == 200)
    r = _visibility("agents", agent["id"], TA, "private")
    check("sharing: making the agent private asks to confirm", r.status_code == 409 and "CONFIRMATION_REQUIRED" in r.text)
    _visibility("agents", agent["id"], TA, "private", confirm=True)
    r = c.post(f"{EDGE}/runs", headers=h(TB), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("sharing: B can no longer run it", r.status_code == 404 and "AGENT_NOT_FOUND" in r.text, f"{r.status_code} {r.text[:200]}")

    # Adopter admin: every institution's items, private ones included, read-only.
    r = c.get(f"{EDGE}/agents", headers=h(TA), params={"owner": "every"})
    check("admin view: a tenant admin cannot list every institution", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    every = data(c.get(f"{EDGE}/agents", headers=h(TADMIN), params={"owner": "every", "tenant_id": tenant_b, "limit": 200}))
    row = next((a for a in every["items"] if a["id"] == unused["id"]), None)
    check("admin view: the admin lists B's private agent",
          row is not None and row["visibility"] == "private" and row["owned"] is False, json.dumps(every)[:300])
    check("admin view: the tenant filter returns that institution only",
          all(a["tenant_id"] == tenant_b for a in every["items"]))
    version = data(c.get(f"{EDGE}/agents/{unused['id']}/versions/1", headers=h(TADMIN)))
    check("admin view: the admin opens it in full", version["spec"] is not None and version["bindings"][0]["tool_version_id"])
    r = _visibility("agents", unused["id"], TADMIN, "public")
    check("admin view: the admin cannot change it", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/runs", headers=h(TADMIN), json={"agent_id": unused["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("admin view: the admin cannot run it", r.status_code == 404, f"{r.status_code} {r.text[:200]}")


# ── 1. OpenAPI tools ──

def scenario_openapi(service_id):
    doc = c.get(f"{OPENAPI_URL}/_doc").json()
    r = c.post(f"{EDGE}/tool-credentials", headers=h(TA),
               json={"kind": "api_key_header", "header_name": "X-Api-Key", "secret": "e2e-openapi-secret"})
    cred = data(r)
    r = c.post(f"{EDGE}/tool-servers", headers=h(TA), json={"name": f"in.e2e.http{SUFFIX}", "source_type": "openapi",
                                                             "endpoint_url": OPENAPI_URL, "openapi_doc": doc,
                                                             "credential_id": cred["id"]})
    check("register OpenAPI tool server from openapi_doc", r.status_code in (200, 201), r.text[:300])
    server = data(r)
    names = sorted(t["name"] for t in server["tools"])
    check("OpenAPI discovery: one tool per operationId, operation without one skipped",
          names == ["addTenantNote", "getTenantUsage", "listPlans"], str(names))
    tv = publish_all(server)
    check("OpenAPI GET operations discovered as read, POST as write",
          [tv[n]["side_effect"] for n in ("getTenantUsage", "listPlans", "addTenantNote")] == ["read", "read", "write"],
          str({n: v["side_effect"] for n, v in tv.items()}))
    usage, note = tv["getTenantUsage"], tv["addTenantNote"]
    check("OpenAPI http_binding maps path-level and operation params to path/query",
          usage["http_binding"] == {"method": "GET", "base_url": OPENAPI_URL, "path": "/tenants/{tenant_id}/usage",
                                    "params": {"tenant_id": "path", "month": "query"}, "body": False}
          and sorted(usage["input_schema"]["required"]) == ["month", "tenant_id"]
          and usage["output_schema"]["properties"]["requests"] == {"type": "integer"},
          json.dumps(usage["http_binding"]))
    check("OpenAPI write op takes its JSON request body as a required `body` argument",
          note["http_binding"]["body"] is True and "body" in note["input_schema"]["required"]
          and note["input_schema"]["properties"]["body"]["required"] == ["text"], json.dumps(note["input_schema"]))

    bindings = [{"tool_version_id": tv[n]["id"], "exposed_name": n} for n in ("getTenantUsage", "listPlans")]
    bindings.append({"tool_version_id": note["id"], "exposed_name": "addTenantNote", "approval_mode": "never"})
    agent = make_agent(f"http-{SUFFIX}", service_id, bindings)
    before = len(c.get(f"{OPENAPI_URL}/_seen").json())
    q = ("openapi" if SCRIPTED else
         "Get the usage of tenant t-514 for month 2026-11 and list at most 2 active plans. "
         "Then add the note 'e2e note' to tenant t-514. Report the request count and plan names.")
    res = run(agent["id"], q)
    seen = c.get(f"{OPENAPI_URL}/_seen").json()[before:]
    check("OpenAPI run completes with three upstream calls",
          res["status"] == "completed" and res["totals"]["tool_calls"] == 3 and len(seen) == 3,
          f"{res['status']} {res['totals']} seen={len(seen)} {json.dumps(res.get('error'))}")
    by_op = {(x["method"], x["path"]): x for x in seen}
    u = by_op.get(("GET", "/tenants/t-514/usage"))
    check("OpenAPI path argument lands in the URL path, query argument in the query string",
          u is not None and u["query"] == {"month": "2026-11"}, json.dumps(seen)[:400])
    p = by_op.get(("GET", "/plans"))
    check("OpenAPI boolean/integer query arguments are serialised as true/2",
          p is not None and p["query"].get("active") == "true" and p["query"].get("limit") in ("2", None),
          json.dumps(p)[:300])
    n = by_op.get(("POST", "/tenants/t-514/notes"))
    check("OpenAPI write op sends the body argument as the JSON request body",
          n is not None and n["body"] == {"text": "e2e note"}
          and n["headers"].get("content-type", "").startswith("application/json"), json.dumps(n)[:300])
    check("OpenAPI upstream received the registered credential on every call",
          seen and all(x["headers"].get("x-api-key") == "e2e-openapi-secret" for x in seen))
    bad = [k for x in seen for k in leaked_identity(x["headers"], [TA[-24:]])]
    check("no caller/run token or identity header reached the OpenAPI upstream", not bad, str(bad))
    out = json.dumps(res.get("output"))
    check("answer uses the OpenAPI results", ("7731" in out or "7,731" in out) and "BASIC" in out, out[:300])


# ── 2. cancel ──

def scenario_cancel(slow_agent):
    tag = f"cancel{SUFFIX}"
    rid = start_run(slow_agent["id"], f"slow chain {tag} 6")
    poll(lambda: mcp_starts(tag), bool, timeout=60, every=0.3)
    r = c.post(f"{EDGE}/runs/{rid}/cancel", headers=h(TA))
    check("cancel a running run mid tool call", r.status_code == 202 and r.json()["status"] == "cancelled", r.text[:200])
    r = c.post(f"{EDGE}/runs/{rid}/cancel", headers=h(TA))
    check("cancelling a cancelled run is 409 RUN_NOT_ACTIVE", r.status_code == 409 and "RUN_NOT_ACTIVE" in r.text, r.text[:200])

    # Revocation is keyed by run_id: any token of the cancelled run is refused from now on,
    # while an identical token for another run id is accepted.
    version_id = data(c.get(f"{EDGE}/runs/{rid}", headers=h(TA)))["agent_version_id"]
    chat = {"model": os.environ["SERVICE_ID"], "messages": [{"role": "user", "content": "hi"}]}
    call = lambda run: {"run_id": run, "tool_call_id": "x", "exposed_name": "slow_read", "arguments": {"tag": tag + "-x", "seconds": 0}}
    rt = mint_run_token(rid, slow_agent["id"], version_id)
    fresh_id = str(uuid.uuid4())
    fresh = mint_run_token(fresh_id, slow_agent["id"], version_id)
    edge_revoked = c.post(f"{EDGE}/chat/completions", headers=h(rt), json=chat).status_code
    edge_fresh = c.post(f"{EDGE}/chat/completions", headers=h(fresh), json=chat).status_code
    check("cancelled run's token is refused at the edge (401); a token for another run is not",
          edge_revoked == 401 and edge_fresh == 200, f"revoked={edge_revoked} fresh={edge_fresh}")
    gw_revoked = c.post(f"{GATEWAY}/internal/v1/tool-calls", headers=h(rt), json=call(rid)).status_code
    gw_fresh = c.post(f"{GATEWAY}/internal/v1/tool-calls", headers=h(fresh), json=call(fresh_id)).status_code
    check("cancelled run's token is refused by the tool gateway (401); a token for another run is not",
          gw_revoked == 401 and gw_fresh == 200, f"revoked={gw_revoked} fresh={gw_fresh}")

    # The in-flight call finishes upstream; the run must stop at the next step boundary.
    poll(lambda: [x for x in mcp_calls() if x["arguments"].get("tag") == tag and x["phase"] == "end"], bool, timeout=30)
    time.sleep(4)
    res = data(c.get(f"{EDGE}/runs/{rid}", headers=h(TA)))
    ev = events(rid)
    types = [e["type"] for e in ev]
    after = events(rid, after=ev[-1]["id"]) if ev else []
    check("cancelled run stays cancelled and its stream ends with run.cancelled",
          res["status"] == "cancelled" and types and types[-1] == "run.cancelled", f"{res['status']} {types}")
    check("no tool call after cancel (second chained call never reaches the upstream)",
          not mcp_starts(tag + "-2") and res["totals"]["tool_calls"] == 1, json.dumps(res["totals"]))
    check("no step events after run.cancelled", not after, str([e["type"] for e in after]))


# ── 3. billing + tracing for an API-key run ──

def scenario_billing_tracing(service_id):
    env = local_env()
    if not env.get("E2E_API_KEY"):
        check("billing/tracing scenario has .local-test.env", False, "E2E_API_KEY missing")
        return
    tenant, key, key_id = int(env["E2E_TENANT_ID"]), env["E2E_API_KEY"], int(env["E2E_API_KEY_ID"])
    r = c.post(f"{AUTH}/api/v1/auth/login", json={"email": env["E2E_UI_EMAIL"], "password": env["E2E_UI_PASSWORD"]})
    tok = r.json()["access_token"]
    cred = data(c.post(f"{EDGE}/tool-credentials", headers=h(tok),
                       json={"kind": "api_key_header", "header_name": "X-Api-Key", "secret": "e2e-tool-secret"}))
    r = c.post(f"{EDGE}/tool-servers", headers=h(tok), json={"name": f"in.e2e.bill{SUFFIX}", "source_type": "mcp_remote",
                                                              "endpoint_url": MCP_URL, "credential_id": cred["id"]})
    tv = publish_all(data(r), tok)
    agent = make_agent(f"bill-{SUFFIX}", service_id,
                       [{"tool_version_id": tv[n]["id"], "exposed_name": n} for n in ("find_tenant", "get_tenant_usage")],
                       tok=tok)
    # The scratch DB has no tiers: a billed API-key call with no tier marks the tenant's quota
    # exhausted (payperuse_consumer), so clear the flags left by earlier runs first.
    reset = lambda: c.post(f"{AUTH}/internal/ppu/tenant/{tenant}/quota-reset",
                           headers={"X-Internal-Service-Token": os.environ["INTERNAL_TOKEN"]})
    reset()
    q = "usage of Key Rotation Test Institute" if SCRIPTED else "What is the usage of Key Rotation Test Institute for 2026-11?"
    res = run(agent["id"], q, tok=key)
    check("API-key run (Bearer key with agents.run) completes", res["status"] == "completed", json.dumps(res)[:300])
    rid, totals = res["run_id"], res["totals"]
    if res["status"] != "completed":
        return
    tool_events = [e["data"] for e in events(rid, tok=key) if e["type"] == "step.tool.completed"]
    billable = [e for e in tool_events if e.get("error_code") in (None, "UPSTREAM_ERROR", "UPSTREAM_TIMEOUT")]

    q_rows = (f"select task_type, total_units::float, output_units::float, status_code, tenant_id, api_key_id, "
              f"service_id, metadata from usage_events where metadata->>'run_id' = '{rid}'")
    usage_rows = lambda rows: [x for x in rows if x["task_type"] == "llm" and x["status_code"] is None]
    tool_rows = lambda rows: [x for x in rows if x["task_type"] == "tool_call"]
    rows = poll(lambda: sql_json(q_rows),
                lambda rows: len(usage_rows(rows)) >= totals["steps"] and len(tool_rows(rows)) >= len(billable), timeout=120)
    llm = usage_rows(rows)
    check("usage_events: one billed llm row per LLM call of the run", len(llm) == totals["steps"],
          f"{len(llm)} rows vs {totals['steps']} steps")
    check("usage_events: llm token sums reconcile with run totals",
          sum(x["total_units"] - x["output_units"] for x in llm) == totals["input_tokens"]
          and sum(x["output_units"] for x in llm) == totals["output_tokens"],
          f"rows={[(x['total_units'], x['output_units']) for x in llm]} totals={totals}")
    tools = tool_rows(rows)
    check("usage_events: one tool_call row per billable tool call",
          len(tools) == len(billable) == totals["tool_calls"] and all(x["total_units"] == 1 for x in tools),
          f"{len(tools)} rows, {len(billable)} billable, totals={totals['tool_calls']}")
    check("usage_events: tool_call rows name the exposed tool and its version",
          sorted(x["metadata"]["exposed_name"] for x in tools) == sorted(e["exposed_name"] for e in billable)
          and all(x["metadata"]["tool_version_id"] in {tv[n]["id"] for n in tv} and x["service_id"] is None for x in tools),
          json.dumps([x["metadata"] for x in tools])[:300])
    check("usage_events: every row is the API key's, in its tenant, with run/agent/version metadata",
          rows and all(x["tenant_id"] == tenant and x["api_key_id"] == key_id
                       and x["metadata"]["agent_id"] == agent["id"]
                       and x["metadata"]["agent_version_id"] == res["agent_version_id"] for x in rows),
          json.dumps(rows[:2])[:300])

    # root, chat+request+model+ai-inference per LLM call, execute_tool + its tool-call usage record per tool call
    expected = 1 + 4 * totals["steps"] + 2 * totals["tool_calls"]
    spans = poll(lambda: trace_spans(res["trace_id"]), lambda s: len(s) >= expected, timeout=90)
    ids = [x["context"]["span_id"] for x in spans]
    parent = lambda x: x["context"]["parent_span_id"]
    roots = [x for x in spans if parent(x) is None]
    check("trace: every span of the run is in traces-* with a unique span id",
          len(spans) == expected and len(ids) == len(set(ids)), f"{len(spans)} spans (expected {expected}), {len(set(ids))} unique")
    root = roots[0] if len(roots) == 1 else None
    check("trace: a single root, invoke_agent, marked as the invocation root",
          root is not None and root["name"].startswith("invoke_agent ")
          and root["attributes"].get("gen_ai.agent.invocation.root") is True
          and root["attributes"].get("ai4i.run_id") == rid, str([x["name"] for x in roots]))
    rid_root = root["context"]["span_id"] if root else None
    chats = [x for x in spans if x["name"].startswith("chat ")]
    kids = defaultdict(list)
    for x in spans:
        kids[parent(x)].append(x)
    check("trace: chat spans are children of the root, one per LLM call",
          len(chats) == totals["steps"] and all(parent(x) == rid_root for x in chats))
    requests = [x for x in spans if x["name"] == "request"]
    check("trace: each inference request span names the agent and run in metadata (Logs dashboard)",
          len(requests) == totals["steps"]
          and all(x["attributes"].get("metadata_kv") == [f"orch_agent={agent['name']}", f"orch_agent_id={agent['id']}",
                                                         f"orch_run_id={rid}"]
                  for x in requests),
          str([x["attributes"].get("metadata_kv") for x in requests])[:300])
    check("trace: inference request → model → ai-inference chain under each chat span",
          all([k["name"] for k in kids[ch["context"]["span_id"]]] == ["request"]
              and [k["name"] for k in kids[kids[ch["context"]["span_id"]][0]["context"]["span_id"]]] == ["model"]
              and [k["name"] for k in kids[kids[kids[ch["context"]["span_id"]][0]["context"]["span_id"]][0]["context"]["span_id"]]]
              == ["ai-inference"] for ch in chats),
          str({ch["context"]["span_id"]: [k["name"] for k in kids[ch["context"]["span_id"]]] for ch in chats}))
    inf = [x for x in spans if x["name"] in ("request", "model", "ai-inference")]
    check("trace: inference spans carry the run identity",
          inf and all(x["attributes"].get("ai4i.run_id") == rid and x["attributes"].get("authType") == "run" for x in inf))
    execs = {x["attributes"].get("gen_ai.tool.call.id"): x for x in spans if x["name"].startswith("execute_tool ")}
    check("trace: one execute_tool span per tool call, child of the root",
          len(execs) == totals["tool_calls"] and all(parent(x) == rid_root for x in execs.values())
          and sorted(execs) == sorted(e["tool_call_id"] for e in tool_events),
          str([(k, parent(x)) for k, x in execs.items()]))
    tcs = [x for x in spans if x["name"] == "tool-call"]
    check("trace: one tool-call usage record per tool call, child of its execute_tool span",
          len(tcs) == totals["tool_calls"]
          and all(parent(x) == execs.get(x["attributes"].get("gen_ai.tool.call.id"), {}).get("context", {}).get("span_id")
                  for x in tcs),
          str([(x["attributes"].get("gen_ai.tool.call.id"), parent(x)) for x in tcs]))
    check("trace: token usage summed from chat spans equals run totals",
          sum(x["attributes"].get("gen_ai.usage.input_tokens", 0) for x in chats) == totals["input_tokens"]
          and sum(x["attributes"].get("gen_ai.usage.output_tokens", 0) for x in chats) == totals["output_tokens"])


# ── 6. concurrency ──

def scenario_concurrency(agent):
    n = 20
    names = [f"Tenant-c{SUFFIX}-{i}" for i in range(n)]
    before = len(mcp_calls())
    with ThreadPoolExecutor(n) as ex:
        posted = list(ex.map(lambda nm: c.post(f"{EDGE}/runs", headers=h(TA), json={
            "agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": f"usage of {nm}"}]}}), names))
    check(f"{n} concurrent runs on new threads are all accepted (no THREAD_BUSY)",
          all(r.status_code == 202 for r in posted), str([r.status_code for r in posted if r.status_code != 202]))
    ids = [r.json()["run_id"] for r in posted if r.status_code == 202]
    res = [wait_run(i, timeout=300) for i in ids]
    check(f"{n} concurrent runs all complete with both tool calls",
          all(x["status"] == "completed" and x["totals"]["tool_calls"] == 2 for x in res),
          str(Counter(x["status"] for x in res)))
    calls = [x for x in mcp_calls()[before:] if x["endpoint"] == "mcp"]
    finds = Counter(x["arguments"].get("name") for x in calls if x["name"] == "find_tenant")
    check("concurrent runs: every tool call executed exactly once",
          all(finds[nm] == 1 for nm in names) and sum(1 for x in calls if x["name"] == "get_tenant_usage") == n,
          str({k: v for k, v in finds.items() if v != 1}))
    def secs(x):
        return (datetime.fromisoformat(x["ended_at"]) - datetime.fromisoformat(x["created_at"])).total_seconds()
    lat = sorted(secs(x) for x in res if x.get("ended_at"))
    p95 = lat[max(0, int(round(0.95 * len(lat))) - 1)] if lat else None
    print(f"     latency over {len(lat)} runs: p50={statistics.median(lat):.2f}s p95={p95:.2f}s max={lat[-1]:.2f}s")
    check(f"concurrent runs: latency recorded for all {n} (p95 {p95:.2f}s)", len(lat) == n)


# ── 5. two runtime replicas ──

def scenario_replicas(slow_agent):
    import redis
    rds = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    proc, ok = spawn_runtime(8196, "runtime-replica.log")
    check("second runtime replica starts on :8196", ok)
    time.sleep(3)
    main_pid = listener_pid(8096)
    tags = [f"rep{SUFFIX}x{i}" for i in range(8)]
    ids = {start_run(slow_agent["id"], f"slow read {t} 4"): t for t in tags}
    owners = defaultdict(set)
    end = time.time() + 90
    while time.time() < end:
        pending = {m["message_id"]: m["consumer"] for m in rds.xpending_range(RUN_STREAM, RUN_GROUP, "-", "+", 500)}
        for mid, fields in rds.xrange(RUN_STREAM):
            if mid in pending and fields.get("run_id") in ids:
                owners[fields["run_id"]].add(consumer_pid(pending[mid]))
        statuses = [data(c.get(f"{EDGE}/runs/{i}", headers=h(TA)))["status"] for i in ids]
        if all(s in ("completed", "failed", "cancelled", "expired") for s in statuses):
            break
        time.sleep(0.3)
    res = [wait_run(i) for i in ids]
    pids = set().union(*owners.values()) if owners else set()
    check("two replicas: both consume runs from the shared stream",
          pids == {main_pid, proc.pid}, f"owners={dict(owners)} main={main_pid} replica={proc.pid}")
    check("two replicas: every run was held by exactly one worker", len(owners) == len(ids) and all(len(v) == 1 for v in owners.values()),
          str({k[:8]: v for k, v in owners.items()}))
    check("two replicas: all runs complete, each tool call executed once, no LLM step repeated",
          all(x["status"] == "completed" and x["totals"]["steps"] == 2 for x in res)
          and all(len(mcp_starts(t)) == 1 for t in tags), str([(x["status"], x["totals"]) for x in res])[:300])
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(30)
    except subprocess.TimeoutExpired:
        proc.kill()
    check("second replica stops cleanly", proc.poll() is not None and listener_pid(8196) is None)


# ── 4. crash recovery ──

def scenario_crash(slow_agent):
    main_pid = listener_pid(8096)
    tr, tw = f"crashr{SUFFIX}", f"crashw{SUFFIX}"
    rr = start_run(slow_agent["id"], f"slow read {tr} 8")
    rw = start_run(slow_agent["id"], f"slow write {tw} 8")
    poll(lambda: mcp_starts(tr) and mcp_starts(tw), bool, timeout=60, every=0.3)
    os.kill(main_pid, signal.SIGKILL)
    proc, ok = spawn_runtime(8096, "runtime.log")
    check("runtime killed with SIGKILL mid tool call and restarted", ok and listener_pid(8096) == proc.pid,
          f"old={main_pid} new={proc.pid}")
    print(f"     agent-runtime now pid {proc.pid}")
    res_r, res_w = wait_run(rr, timeout=300), wait_run(rw, timeout=300)
    check("crash: read run resumes from checkpoint and completes; the read tool is retried once",
          res_r["status"] == "completed" and len(mcp_starts(tr)) == 2 and tr in json.dumps(res_r.get("output")),
          f"{res_r['status']} starts={len(mcp_starts(tr))} {json.dumps(res_r.get('output'))[:200]}")
    out_w = json.dumps(res_w.get("output"))
    check("crash: write run completes; the started write is not repeated and the model gets TOOL_RESULT_UNKNOWN",
          res_w["status"] == "completed" and len(mcp_starts(tw)) == 1 and "TOOL_RESULT_UNKNOWN" in out_w,
          f"{res_w['status']} starts={len(mcp_starts(tw))} {out_w[:200]}")
    codes = [e["data"].get("error_code") for e in events(rw) if e["type"] == "step.tool.completed"]
    check("crash: write run's events record the unknown result", codes == ["TOOL_RESULT_UNKNOWN"], str(codes))
    llm_steps = [e for e in events(rr) if e["type"] == "step.llm.completed"]
    check("crash: no LLM step of the read run is repeated", res_r["totals"]["steps"] == 2 and len(llm_steps) == 2,
          f"steps={res_r['totals']['steps']} events={len(llm_steps)}")
    # The killed attempt's root span never ends, so it is never exported; the resumed
    # attempt's invoke_agent span is parented to the root span id recorded on the run.
    root_span_id = sql_json(f"select root_span_id from agent_runtime.runs where id = '{rr}'")[0]["root_span_id"]
    spans = poll(lambda: trace_spans(res_r["trace_id"]),
                 lambda s: any(x["attributes"].get("ai4i.run.resumed") is True for x in s), timeout=60)
    resumed = [x for x in spans if x["name"].startswith("invoke_agent") and x["attributes"].get("ai4i.run.resumed") is True]
    check("crash: the resumed attempt continues the run's trace under the first attempt's root span id",
          len(resumed) == 1 and resumed[0]["context"]["parent_span_id"] == f"0x{root_span_id}"
          and resumed[0]["attributes"].get("gen_ai.agent.invocation.root") is False,
          str([(x["name"], x["context"]["parent_span_id"]) for x in spans]) + f" root={root_span_id}")


def scenario_slow_agent(service_id):
    cred = data(c.post(f"{EDGE}/tool-credentials", headers=h(TA),
                       json={"kind": "api_key_header", "header_name": "X-Api-Key", "secret": "e2e-tool-secret"}))
    r = c.post(f"{EDGE}/tool-servers", headers=h(TA), json={"name": f"in.e2e.slow{SUFFIX}", "source_type": "mcp_remote",
                                                             "endpoint_url": MCP_BASE + "/slow/mcp", "credential_id": cred["id"]})
    tv = publish_all(data(r))
    slow_spec = spec()
    slow_spec["limits"]["max_wall_clock_s"] = 400
    return make_agent(f"slow-{SUFFIX}", service_id,
                      [{"tool_version_id": tv["slow_read"]["id"], "exposed_name": "slow_read"},
                       {"tool_version_id": tv["slow_write"]["id"], "exposed_name": "slow_write", "approval_mode": "never"}],
                      agent_spec=slow_spec)


def main():
    model_id, service_id = os.environ["MODEL_ID"], os.environ["SERVICE_ID"]

    # ── registry ──
    r = c.patch(f"{EDGE}/models/{model_id}/tool-capability", headers=h(TA),
                json={"supports_tools": True, "supports_parallel_tool_calls": True, "tool_call_parser": "hermes"})
    check("tenant admin cannot set model tool capability", r.status_code == 403, r.text[:200])
    r = c.patch(f"{EDGE}/models/{model_id}/tool-capability", headers=h(TADMIN),
                json={"supports_tools": True, "supports_parallel_tool_calls": True, "tool_call_parser": "hermes"})
    check("admin sets model tool capability", r.status_code == 200, r.text[:200])

    r = c.post(f"{EDGE}/tool-credentials", headers=h(TA), json={"kind": "api_key_header", "header_name": "X-Api-Key", "secret": "e2e-tool-secret"})
    check("create tool credential", r.status_code in (200, 201), r.text[:200])
    cred = data(r)
    check("credential response has no secret", "e2e-tool-secret" not in r.text)

    r = c.post(f"{EDGE}/tool-servers", headers=h(TA), json={"name": f"in.e2e.tools{SUFFIX}", "source_type": "mcp_remote",
                                                             "endpoint_url": MCP_URL, "credential_id": cred["id"]})
    check("register MCP tool server (discovery via gateway)", r.status_code in (200, 201), r.text[:300])
    server = data(r)
    tools = {t["name"]: t for t in server["tools"]}
    check("discovered 5 tools", len(tools) == 5, str(list(tools)))

    tv = {}
    for name, t in tools.items():
        vs = data(c.get(f"{EDGE}/tools/{t['id']}/versions", headers=h(TA)))
        v = vs[0] if isinstance(vs, list) else vs["items"][0]
        r = c.post(f"{EDGE}/tools/{t['id']}/versions/{v['version']}/publish", headers=h(TA))
        check(f"publish tool {name}", r.status_code == 200, r.text[:200])
        tv[name] = data(r)
    check("set_tenant_status discovered as write", tv["set_tenant_status"]["side_effect"] == "write")
    check("get_tenant_usage discovered as read", tv["get_tenant_usage"]["side_effect"] == "read")

    def bindings(write_never=True):
        b = [{"tool_version_id": tv[n]["id"], "exposed_name": n} for n in ("get_tenant_usage", "find_tenant", "list_tiers")]
        w = {"tool_version_id": tv["set_tenant_status"]["id"], "exposed_name": "set_tenant_status"}
        if write_never:
            w["approval_mode"] = "never"
        return b + [w]

    r = c.post(f"{EDGE}/agents", headers=h(TA), json={"name": f"ops-nowrite-{SUFFIX}", "model_service_id": service_id,
                                                      "spec": spec(), "bindings": bindings(write_never=False)})
    a0 = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{a0['id']}/versions/1/publish", headers=h(TA))
    check("publish rejects write tool without explicit approval_mode=never", r.status_code in (409, 422), r.text[:200])

    r = c.post(f"{EDGE}/agents", headers=h(TA), json={"name": f"ops-{SUFFIX}", "model_service_id": service_id,
                                                      "spec": spec(), "bindings": bindings()})
    check("create agent", r.status_code in (200, 201), r.text[:300])
    agent = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{agent['id']}/versions/1/publish", headers=h(TA))
    check("publish agent v1", r.status_code == 200, r.text[:300])
    r = c.put(f"{EDGE}/agents/{agent['id']}/versions/1", headers=h(TA), json={"model_service_id": service_id, "spec": spec(3), "bindings": []})
    check("published agent version is immutable", r.status_code == 409, r.text[:200])

    # ── runs ──
    seen_before = len(c.get(f"{MCP_BASE}/_seen").json())
    q = "What is the usage of Key Rotation Test Institute for 2026-11?" if not SCRIPTED else "usage of Key Rotation Test Institute"
    res = run(agent["id"], q)
    check("two-step chain run completes", res["status"] == "completed", json.dumps(res)[:400])
    out = json.dumps(res.get("output"))
    check("answer uses tool result (12840)", "12840" in out or "12,840" in out, out[:300])
    check("totals: 2 tool calls, tokens counted", res["totals"]["tool_calls"] >= 2 and res["totals"]["input_tokens"] > 0, str(res["totals"]))

    ev = events(res["run_id"])
    types = [e["type"] for e in ev]
    check("SSE has run.started → step.tool.completed → run.completed",
          types[0] == "run.started" and "step.tool.completed" in types and types[-1] == "run.completed", str(types))
    leaked = [e for e in ev if e["type"].startswith("step.tool") and ({"arguments", "content", "result"} & set(e["data"]))]
    check("tool events carry no arguments or content", not leaked, str(leaked)[:200])
    ev2 = c.get(f"{EDGE}/runs/{res['run_id']}/events", headers={**h(TA), "Last-Event-ID": "2"}).text
    check("SSE resumes after Last-Event-ID", "id: 1\n" not in ev2 and "id: 3\n" in ev2)

    seen = c.get(f"{MCP_BASE}/_seen").json()[seen_before:]
    check("tool upstream received the registered credential", seen and all(s.get("x-api-key") == "e2e-tool-secret" for s in seen))
    bad = [k for s in seen for k in s if k in ("authorization", "x-tenant-id", "x-user-id", "x-run-id", "x-api-key-id", "cookie")]
    check("no user/run token or identity header reached the tool", not bad, str(bad))

    q = "Show the tiers and usage of tenant 514 for 2026-11" if not SCRIPTED else "tiers and usage"
    res = run(agent["id"], q)
    llm_steps = res["totals"]["steps"]
    out = json.dumps(res.get("output"))
    check("parallel tool calls in one turn", res["status"] == "completed" and res["totals"]["tool_calls"] >= 2 and llm_steps <= 3,
          json.dumps(res["totals"]))
    check("parallel answer uses both tool results", ("12840" in out or "12,840" in out) and "PRO" in out.upper(), out[:300])

    if SCRIPTED:
        res = run(agent["id"], "badargs")
        out = json.dumps(res.get("output"))
        check("schema-invalid arguments are rejected by the gateway and returned to the model",
              res["status"] == "completed" and ("INVALID_ARGUMENTS" in out or "is not one of" in out), out[:300])

        r = c.post(f"{EDGE}/agents", headers=h(TA), json={"name": f"looper-{SUFFIX}", "model_service_id": service_id,
                                                          "spec": spec(max_steps=5), "bindings": bindings()})
        looper = data(r)["agent"]
        c.post(f"{EDGE}/agents/{looper['id']}/versions/1/publish", headers=h(TA))
        res = run(looper["id"], "loop")
        check("looping agent is stopped by a guard", res["status"] == "failed" and res["error"]["code"].startswith("LIMIT_"),
              json.dumps(res.get("error")))

    res = run(agent["id"], "Hello" if SCRIPTED else "What does API stand for? Answer in one line.")
    check("no-tool question answered without tools", res["status"] == "completed" and res["totals"]["tool_calls"] == 0, json.dumps(res["totals"]))

    # ── thread continuity ──
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "Hello"}]}})
    first = wait_run(r.json()["run_id"])
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "thread_id": first["thread_id"],
                                                    "input": {"messages": [{"role": "user", "content": "Hello again"}]}})
    wait_run(r.json()["run_id"])
    msgs = data(c.get(f"{EDGE}/threads/{first['thread_id']}/messages", headers=h(TA)))["messages"]
    check("thread keeps history across runs", sum(1 for m in msgs if m.get("role") in ("user", "human")) == 2, str(len(msgs)))

    # ── idempotency ──
    key = "idem-" + SUFFIX
    r1 = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "idempotency_key": key, "input": {"messages": [{"role": "user", "content": "Hello"}]}})
    r2 = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "idempotency_key": key, "input": {"messages": [{"role": "user", "content": "Hello"}]}})
    check("idempotency key returns the same run", r1.json()["run_id"] == r2.json()["run_id"])

    # ── permissions (edge) ──
    check("USER can start a run", c.post(f"{EDGE}/runs", headers=h(TUSER), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "Hello"}]}}).status_code == 202)
    check("USER can list agents", c.get(f"{EDGE}/agents", headers=h(TUSER)).status_code == 200)
    check("USER cannot create agents", c.post(f"{EDGE}/agents", headers=h(TUSER), json={}).status_code == 403)
    check("USER cannot register tool servers", c.post(f"{EDGE}/tool-servers", headers=h(TUSER), json={}).status_code == 403)
    check("USAGE VIEWER (admin sentinel only) cannot set tool capability",
          c.patch(f"{EDGE}/models/{model_id}/tool-capability", headers=h(TVIEWER), json={"supports_tools": False}).status_code == 403)
    check("USAGE VIEWER cannot start runs", c.post(f"{EDGE}/runs", headers=h(TVIEWER), json={}).status_code == 403)

    # ── tenant isolation ──
    check("tenant B cannot read tenant A's agent", c.get(f"{EDGE}/agents/{agent['id']}", headers=h(TB)).status_code == 404)
    check("tenant B cannot read tenant A's tool server", c.get(f"{EDGE}/tool-servers/{server['id']}", headers=h(TB)).status_code == 404)
    check("tenant B does not list tenant A's tool servers",
          server["id"] not in json.dumps(data(c.get(f"{EDGE}/tool-servers", headers=h(TB)))))
    check("tenant B cannot run tenant A's agent",
          c.post(f"{EDGE}/runs", headers=h(TB), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}}).status_code == 404)
    check("tenant B cannot read tenant A's run", c.get(f"{EDGE}/runs/{res['run_id']}", headers=h(TB)).status_code == 404)
    check("tenant B cannot read tenant A's thread", c.get(f"{EDGE}/threads/{res['thread_id']}/messages", headers=h(TB)).status_code == 404)
    r = c.post(f"{EDGE}/agents", headers=h(TB), json={"name": f"thief-{SUFFIX}", "model_service_id": service_id, "spec": spec(),
                                                      "bindings": [{"tool_version_id": tv["get_tenant_usage"]["id"], "exposed_name": "steal"}]})
    if r.status_code in (200, 201):
        r = c.post(f"{EDGE}/agents/{data(r)['agent']['id']}/versions/1/publish", headers=h(TB))
    check("tenant B cannot bind tenant A's tool", r.status_code in (404, 409, 422), f"{r.status_code} {r.text[:200]}")

    # ── run token scope ──
    rid = str(uuid.uuid4())
    r = c.post(os.getenv("AUTH_URL", "http://localhost:8081") + "/internal/run-tokens",
               headers={"X-Internal-Service-Token": os.environ["INTERNAL_TOKEN"]},
               json={"tenant_id": 1, "user_id": None, "application_id": None, "api_key_id": None, "tier_id": None,
                     "agent_id": agent["id"], "agent_name": agent["name"], "agent_version_id": str(uuid.uuid4()), "run_id": rid,
                     "run_created_at": datetime.now(timezone.utc).isoformat(), "ttl_seconds": 60})
    rt = r.json()["token"]
    chat = {"model": service_id, "messages": [{"role": "user", "content": "Hello"}]}
    check("run token can call chat completions", c.post(f"{EDGE}/chat/completions", headers=h(rt), json=chat).status_code == 200)
    check("run token cannot call the registry", c.get(f"{EDGE}/agents", headers=h(rt)).status_code == 403)
    check("run token cannot start runs", c.post(f"{EDGE}/runs", headers=h(rt), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "x"}]}}).status_code == 403)
    r = c.post(os.getenv("GATEWAY_URL", "http://localhost:8096") + "/internal/v1/tool-calls", headers=h(rt),
               json={"run_id": rid, "tool_call_id": "x", "exposed_name": "get_tenant_usage", "arguments": {"tenant_id": "1", "month": "2026-11"}})
    check("run token with a forged agent version cannot call tools", r.status_code != 200 or r.json().get("status") == "error", r.text[:200])

    # ── egress ──
    for url in ("https://169.254.169.254/mcp", "http://127.0.0.1:8098/mcp", "https://10.0.0.5/mcp"):
        r = c.post(f"{EDGE}/tool-servers", headers=h(TA), json={"name": f"in.e2e.bad{uuid.uuid4().hex[:6]}", "source_type": "mcp_remote", "endpoint_url": url})
        check(f"egress denied for {url}", r.status_code == 422 and "EGRESS_DENIED" in r.text, f"{r.status_code} {r.text[:200]}")

    # ── suspend / reactivate ──
    r = c.patch(f"{EDGE}/agents/{agent['id']}", headers=h(TA), json={"status": "suspended"})
    check("suspend agent", r.status_code == 200, r.text[:200])
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("suspended agent rejects new runs", r.status_code == 409 and "AGENT_SUSPENDED" in r.text, f"{r.status_code} {r.text[:200]}")
    c.patch(f"{EDGE}/agents/{agent['id']}", headers=h(TA), json={"status": "active"})
    time.sleep(1)
    res = run(agent["id"], "Hello")
    check("reactivated agent runs again", res["status"] == "completed", json.dumps(res.get("error")))

    # ── sharing between tenants ──
    scenario_sharing(service_id, tools["get_tenant_usage"]["id"], agent["id"])

    # ── OpenAPI tools, billing + tracing ──
    scenario_openapi(service_id)
    scenario_billing_tracing(service_id)

    # ── process scenarios (scripted model: they need the slow test tools) ──
    if SCRIPTED:
        slow_agent = scenario_slow_agent(service_id)
        scenario_cancel(slow_agent)
        scenario_concurrency(agent)
        if RUNTIME_START and REDIS_URL:
            scenario_replicas(slow_agent)
            scenario_crash(slow_agent)
        else:
            check("process scenarios configured (RUNTIME_START, REDIS_URL)", False, "not set")

    # ── drift ──
    c.post(f"{MCP_BASE}/_mutate")
    r = c.post(f"{EDGE}/tool-servers/{server['id']}/refresh", headers=h(TA))
    blocked = [b["name"] for b in data(r).get("blocked", [])]
    check("changed upstream definition blocks the tool", "get_tenant_usage" in blocked, r.text[:300])
    time.sleep(31)  # gateway binding cache TTL
    q = "What is the usage of Key Rotation Test Institute for 2026-11?" if not SCRIPTED else "usage of Key Rotation Test Institute"
    res = run(agent["id"], q)
    codes = [e["data"].get("error_code") for e in events(res["run_id"]) if e["type"] == "step.tool.completed"]
    check("blocked tool is not executed (gateway returns TOOL_BLOCKED)",
          "TOOL_BLOCKED" in codes and "12840" not in json.dumps(res.get("output")), str(codes))

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
