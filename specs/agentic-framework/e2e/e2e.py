"""End-to-end scenarios for the agentic framework, through the edge (forward-auth).

Needs: edge_proxy.py on :8088 (or the API gateway), auth, platform-core, inference,
harness-service (registry, tool gateway and runtime, :8096), mcp_server.py on :8098,
openapi_server.py on :8100, the billing consumer, OpenSearch, an OpenAI-compatible model
service, and the Python tool runner (runner_main.py on :8097,
EGRESS_ALLOW_HOSTS=localhost:8100; harness with PYTHON_RUNNER_URL and PYTHON_RUNNER_TOKEN).
Env: TOKEN_A, TOKEN_B (tenant admins of two tenants), TOKEN_ADMIN, TOKEN_USER_A, TOKEN_VIEWER,
     INTERNAL_TOKEN, MODEL_ID, SERVICE_ID,
     MCP_URL (default http://localhost:8098/mcp), SCRIPTED=1 when the model is mock_llm.py.
     The billing scenario reads E2E_UI_EMAIL/E2E_UI_PASSWORD/E2E_API_KEY/E2E_API_KEY_ID from
     .local-test.env. The process scenarios (scripted only) need RUNTIME_START, a shell command
     that execs one agent-runtime in the foreground (PORT selects its port), RUNTIME_LOG_DIR and
     REDIS_URL (the runtime's Redis); REPLICA_PORT (default 8196) is the second replica's port.
     PSQL is the psql command for the platform database (default: the local scratch container).
"""
import base64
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
# The tool gateway runs in harness-service (app/gateway/), on the runtime's port.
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
RUNTIME_PORT = httpx.URL(GATEWAY).port or 80
REPLICA_PORT = int(os.getenv("REPLICA_PORT", "8196"))


def tenant_of(token: str) -> int:
    """The token's tenant_id claim (read, not verified: auth-service verifies it)."""
    payload = token.split(".")[1]
    return int(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["tenant_id"])


TENANT_A, TENANT_B = tenant_of(TA), tenant_of(TB)
c = httpx.Client(timeout=120)
RESULTS: list[tuple[str, bool, str]] = []
SUFFIX = uuid.uuid4().hex[:6]


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


def profile(tok):
    """GET /auth/me as the gateway calls it: the token validated, then the identity headers."""
    v = c.get(f"{AUTH}/api/v1/auth/validate",
              headers={**h(tok), "X-Original-URI": "/api/v1/agents", "X-Original-Method": "GET"})
    ids = {k: val for k, val in v.headers.items() if k.lower() in ("x-user-id", "x-tenant-id")}
    return data(c.get(f"{AUTH}/api/v1/auth/me", headers=ids))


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


# A real model is told both steps, so it looks the id up instead of guessing one.
CHAIN_QUESTION = (
    "usage of Key Rotation Test Institute" if SCRIPTED
    else "Find the tenant id of Key Rotation Test Institute with find_tenant, then get its usage for 2026-11."
)


def mcp_calls():
    return c.get(f"{MCP_BASE}/_calls").json()


def mcp_starts(tag):
    return [x for x in mcp_calls() if x["arguments"].get("tag") == tag and x["phase"] == "start"]


def mint_run_token(run_id, agent_id, agent_version_id, tenant_id=TENANT_A, ttl=60):
    r = c.post(f"{AUTH}/internal/run-tokens", headers={"X-Internal-Service-Token": os.environ["INTERNAL_TOKEN"]},
               json={"tenant_id": tenant_id, "user_id": str(uuid.uuid4()), "application_id": None, "api_key_id": None, "tier_id": None,
                     "agent_id": agent_id, "agent_name": "e2e-agent", "agent_version_id": agent_version_id, "run_id": run_id,
                     "run_created_at": datetime.now(timezone.utc).isoformat(), "ttl_seconds": ttl})
    return r.json()["token"]


ANY_OBJECT = {"type": "object"}
# Output schemas of the test servers' tools that don't return an object.
OUTPUT_SCHEMAS = {"list_tiers": {"type": "array", "items": {"type": "object", "required": ["tier"]}}}


def example_args(schema):
    """Arguments a review test can send: each required property with its first
    enum value or an empty value of its type."""
    props, out = schema.get("properties") or {}, {}
    for name in schema.get("required") or []:
        p = props.get(name) or {}
        if p.get("enum"):
            out[name] = p["enum"][0]
        else:
            out[name] = {"string": "e2e", "integer": 1, "number": 1, "boolean": False,
                         "object": {}, "array": []}.get(p.get("type"), "e2e")
    return out


def register(name, url, tok=TA, key=None, visibility="public", **extra):
    """Register a tool server; ``key`` is sent in X-Api-Key and stored as the tenant's."""
    body = {"name": name, "source_type": extra.pop("source_type", "mcp_remote"), "endpoint_url": url,
            "visibility": visibility, **extra}
    if key:
        body.update(auth_header="X-Api-Key", api_key=key)
    return c.post(f"{EDGE}/tool-servers", headers=h(tok), json=body)


def review_tool(tool_id, tok=TA, args=None, schema=None):
    """Output schema (kept when discovered, else ``schema`` or any object), a passing test, an approving review."""
    tool = data(c.get(f"{EDGE}/tools/{tool_id}", headers=h(tok)))
    if schema is not None or tool["output_schema"] is None:
        schema = schema or OUTPUT_SCHEMAS.get(tool["name"], ANY_OBJECT)
        r = c.patch(f"{EDGE}/tools/{tool_id}", headers=h(tok), json={"output_schema": schema})
        assert r.status_code == 200, r.text
    args = example_args(tool["input_schema"]) if args is None else args
    r = c.post(f"{EDGE}/tools/{tool_id}/tests", headers=h(tok), json={"arguments": args})
    assert r.status_code == 201 and data(r)["passed"], r.text
    r = c.post(f"{EDGE}/tools/{tool_id}/review", headers=h(tok), json={"decision": "approve"})
    assert r.status_code == 200, r.text
    return data(r)


def publish_all(server, tok=TA, args=None, schemas=None, only=None):
    """Review and publish the server's draft tools (``only``: these names); returns them by name."""
    out = {}
    for t in server["tools"]:
        if only and t["name"] not in only:
            continue
        out[t["name"]] = review_tool(t["id"], tok, (args or {}).get(t["name"]), (schemas or {}).get(t["name"]))
    return out


def bound(tools, *names, **renamed):
    """Agent bindings to ``tools`` (by name), each exposed under its own name or the one given."""
    pairs = [(n, n) for n in names] + [(t, n) for n, t in renamed.items()]
    return [{"tool_id": tools[t]["id"], "exposed_name": n} for t, n in pairs]


def test_and_approve(agent_id, version=1, tok=TA, arguments=None):
    r = c.post(f"{EDGE}/agents/{agent_id}/versions/{version}/tests", headers=h(tok), json={"arguments": arguments or {}})
    assert r.status_code == 201 and data(r)["passed"], r.text
    r = c.post(f"{EDGE}/agents/{agent_id}/versions/{version}/review", headers=h(tok), json={"decision": "approve"})
    assert r.status_code == 200, r.text
    return data(r)


def make_agent(name, service_id, bindings, tok=TA, agent_spec=None, visibility="private"):
    r = c.post(f"{EDGE}/agents", headers=h(tok), json={"name": name, "model_service_id": service_id, "visibility": visibility,
                                                       "spec": agent_spec or spec(), "bindings": bindings})
    assert r.status_code in (200, 201), r.text
    agent = data(r)["agent"]
    # Another institution's tool is tested with this institution's own arguments: its owner's are never reused.
    foreign = {}
    for b in bindings:
        tool = data(c.get(f"{EDGE}/tools/{b['tool_id']}", headers=h(tok)))
        if not tool["owned"]:
            foreign[b["exposed_name"]] = example_args(tool["input_schema"])
    test_and_approve(agent["id"], tok=tok, arguments=foreign)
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
    """Ids a registry list returns for one owner filter."""
    return {item["id"] for item in data(c.get(f"{EDGE}/{path}", headers=h(tok), params={"owner": owner}))["items"]}


def _call_tool(tenant_id, agent_id, agent_version_id, exposed_name, arguments):
    rid = str(uuid.uuid4())
    token = mint_run_token(rid, agent_id, agent_version_id, tenant_id=tenant_id)
    r = c.post(f"{GATEWAY}/internal/v1/tool-calls", headers=h(token),
               json={"run_id": rid, "tool_call_id": "s1", "exposed_name": exposed_name, "arguments": arguments})
    return r.json()


def _visibility(kind, item_id, tok, visibility, confirm=False):
    return c.patch(f"{EDGE}/{kind}/{item_id}/visibility", headers=h(tok),
                   json={"visibility": visibility, "confirm": confirm})


def scenario_sharing(service_id):
    """Tenant A (TA) shares a tool server and an agent; tenant B (TB) finds and uses them."""
    tenant_b = TENANT_B
    open_url = f"{MCP_BASE}/open/mcp"
    r = register(f"in.e2e.share{SUFFIX}", open_url)
    assert r.status_code in (200, 201), r.text
    server = data(r)
    tools = {t["name"]: t for t in server["tools"]}
    tiers = tools["list_tiers"]

    # A new server is shared, but others see its tools only once they are reviewed and published.
    check("sharing: a new server is shared by default", server["visibility"] == "public", server["visibility"])
    check("sharing: B does not list A's draft tools", tiers["id"] not in _shared_ids("tools", TB))
    check("sharing: B cannot open A's draft tool", c.get(f"{EDGE}/tools/{tiers['id']}", headers=h(TB)).status_code == 404)

    # The gateway checks the endpoint permissions (api_permissions.json) before the registry does.
    check("sharing: the tool catalog needs tools.read", c.get(f"{EDGE}/tools", headers=h(TVIEWER)).status_code == 403)
    check("sharing: changing visibility needs tools.publish",
          _visibility("tool-servers", server["id"], TVIEWER, "private").status_code == 403)
    r = _visibility("tool-servers", server["id"], TUSER, "private")
    check("sharing: a non-admin of A cannot change A's server", r.status_code == 403, f"{r.status_code} {r.text[:200]}")

    published = publish_all(server, only={"list_tiers", "find_tenant"})
    listed = data(c.get(f"{EDGE}/tools", headers=h(TB), params={"owner": "shared"}))
    row = next((t for t in listed["items"] if t["id"] == tiers["id"]), None)
    check("sharing: B lists A's published tool with its server type and endpoint",
          row is not None and row["owned"] is False and row["status"] == "published"
          and row["tool_server"]["source_type"] == "mcp_remote" and row["tool_server"]["endpoint_url"] == open_url,
          json.dumps(row)[:300])
    detail = c.get(f"{EDGE}/tool-servers/{server['id']}", headers=h(TB))
    shown = sorted(t["name"] for t in data(detail)["tools"]) if detail.status_code == 200 else []
    check("sharing: B opens A's shared server and sees its published tools only",
          detail.status_code == 200 and shown == ["find_tenant", "list_tiers"] and data(detail)["owned"] is False,
          f"{detail.status_code} {shown}")
    r = _visibility("tool-servers", server["id"], TB, "private", confirm=True)
    check("sharing: B cannot change A's shared server", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/tools/{tiers['id']}/review", headers=h(TB), json={"decision": "reject", "comment": "no"})
    check("sharing: B cannot review A's tool", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/tools/{tiers['id']}/tests", headers=h(TB), json={"arguments": {}})
    check("sharing: B cannot test A's tool", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.get(f"{EDGE}/tools/{tiers['id']}/tests", headers=h(TB))
    check("sharing: B cannot read A's test calls of the tool", r.status_code == 404, f"{r.status_code} {r.text[:200]}")

    # B binds and calls it without registering it.
    binding = bound(published, "list_tiers")
    used = make_agent(f"b-uses-{SUFFIX}", service_id, binding, tok=TB)
    unused = make_agent(f"b-later-{SUFFIX}", service_id, binding, tok=TB)
    used_v = data(c.get(f"{EDGE}/agents/{used['id']}/versions/1", headers=h(TB)))
    unused_v = data(c.get(f"{EDGE}/agents/{unused['id']}/versions/1", headers=h(TB)))
    out = _call_tool(tenant_b, used["id"], used_v["id"], "list_tiers", {})
    check("sharing: B's agent calls A's shared tool", out.get("status") == "ok", json.dumps(out)[:300])

    # A is warned first; then B's calls and runs are refused with a clear error.
    r = _visibility("tool-servers", server["id"], TA, "private")
    check("sharing: making the server private warns with what still uses it",
          r.status_code == 409 and "CONFIRMATION_REQUIRED" in r.text and "1 other institution" in r.text,
          f"{r.status_code} {r.text[:300]}")
    r = _visibility("tool-servers", server["id"], TA, "private", confirm=True)
    check("sharing: A makes it private after confirming", r.status_code == 200, r.text[:200])
    out = _call_tool(tenant_b, unused["id"], unused_v["id"], "list_tiers", {})
    check("sharing: B's call is refused with TOOL_NOT_SHARED",
          out.get("status") == "error" and out.get("error_code") == "TOOL_NOT_SHARED", json.dumps(out)[:300])
    r = c.post(f"{EDGE}/runs", headers=h(TB), json={"agent_id": used["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("sharing: B's agent no longer starts (AGENT_TOOL_UNAVAILABLE)",
          r.status_code == 409 and "AGENT_TOOL_UNAVAILABLE" in r.text and "no longer shared" in r.text, f"{r.status_code} {r.text[:300]}")
    check("sharing: B no longer lists it", tiers["id"] not in _shared_ids("tools", TB))
    _visibility("tool-servers", server["id"], TA, "public")

    # A shared server that takes a key: B must store its own; A's key is never used for B.
    r = register(f"in.e2e.keyed{SUFFIX}", MCP_URL, key="e2e-tool-secret")
    keyed = data(r)
    k_tools = publish_all(keyed, only={"find_tenant"})
    r = c.post(f"{EDGE}/agents", headers=h(TB), json={"name": f"b-keyed-{SUFFIX}", "model_service_id": service_id,
                                                      "spec": spec(), "visibility": "private",
                                                      "bindings": bound(k_tools, "find_tenant")})
    b_agent = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{b_agent['id']}/versions/1/tests", headers=h(TB), json={"arguments": {}})
    result = data(r)["results"][0] if r.status_code == 201 else {}
    check("keys: B's agent test fails without B's own key (A's key is never used for B)",
          result.get("error_code") == "TOOL_CREDENTIAL_MISSING" and data(r)["passed"] is False, r.text[:300])
    r = c.put(f"{EDGE}/tool-servers/{keyed['id']}/credential", headers=h(TB), json={"api_key": "e2e-tool-secret"})
    check("keys: B stores its own key for A's shared server",
          r.status_code == 200 and data(r) == {"own": True, "default": False, "owner": False} and "e2e-tool-secret" not in r.text, r.text[:200])
    seen_before = len(c.get(f"{MCP_BASE}/_seen").json())
    test_and_approve(b_agent["id"], tok=TB, arguments={"find_tenant": {"name": "x"}})
    b_version = data(c.get(f"{EDGE}/agents/{b_agent['id']}/versions/1", headers=h(TB)))
    out = _call_tool(tenant_b, b_agent["id"], b_version["id"], "find_tenant", {"name": "x"})
    seen = c.get(f"{MCP_BASE}/_seen").json()[seen_before:]
    check("keys: B's agent is tested and calls the tool with B's own key",
          out.get("status") == "ok" and len(seen) == 2 and all(x.get("x-api-key") == "e2e-tool-secret" for x in seen),
          json.dumps(out)[:200])
    r = c.delete(f"{EDGE}/tool-servers/{keyed['id']}/credential", headers=h(TB))
    check("keys: B removes its key", r.status_code == 200 and data(r)["own"] is False, r.text[:200])
    r = c.post(f"{EDGE}/runs", headers=h(TB), json={"agent_id": b_agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("keys: without a key B's agent is refused at run start", r.status_code == 409 and "API key" in r.text,
          f"{r.status_code} {r.text[:300]}")
    c.put(f"{EDGE}/tool-servers/{keyed['id']}/credential", headers=h(TB), json={"api_key": "e2e-tool-secret"})
    _visibility("tool-servers", keyed["id"], TA, "private", confirm=True)
    r = c.delete(f"{EDGE}/tool-servers/{keyed['id']}/credential", headers=h(TB))
    check("keys: B removes its key even after A made the server private",
          r.status_code == 200 and data(r)["own"] is False, f"{r.status_code} {r.text[:200]}")
    # A shared agent can't use a keyed tool on a private server: other institutions couldn't set a key.
    keyed_agent = make_agent(f"a-keyed-{SUFFIX}", service_id, bound(k_tools, "find_tenant"))
    r = _visibility("agents", keyed_agent["id"], TA, "public")
    check("keys: sharing an agent that uses a keyed tool on a private server is refused",
          r.status_code == 409 and "TOOL_KEY_NOT_SHAREABLE" in r.text, f"{r.status_code} {r.text[:300]}")
    # A lets other institutions use its key: the agent can be shared, and B's calls use A's key.
    r = c.patch(f"{EDGE}/tool-servers/{keyed['id']}/share-key", headers=h(TA), json={"share_key": True})
    check("shared key: A lets other institutions use its key", r.status_code == 200 and data(r)["share_key"] is True,
          r.text[:200])
    r = _visibility("agents", keyed_agent["id"], TA, "public")
    check("shared key: the agent with a keyed tool on the private server can be shared now", r.status_code == 200,
          f"{r.status_code} {r.text[:300]}")
    kv = data(c.get(f"{EDGE}/agents/{keyed_agent['id']}/versions/1", headers=h(TA)))
    seen_before = len(c.get(f"{MCP_BASE}/_seen").json())
    out = _call_tool(tenant_b, keyed_agent["id"], kv["id"], "find_tenant", {"name": "x"})
    seen = c.get(f"{MCP_BASE}/_seen").json()[seen_before:]
    check("shared key: B, with no key of its own, calls the tool with A's key",
          out.get("status") == "ok" and len(seen) == 1 and seen[0].get("x-api-key") == "e2e-tool-secret",
          json.dumps(out)[:200])
    r = c.patch(f"{EDGE}/tool-servers/{keyed['id']}/share-key", headers=h(TA), json={"share_key": False})
    check("shared key: unsharing it is refused while A's shared agent needs it (TOOL_KEY_NOT_SHAREABLE)",
          r.status_code == 409 and "TOOL_KEY_NOT_SHAREABLE" in r.text, f"{r.status_code} {r.text[:300]}")
    _visibility("agents", keyed_agent["id"], TA, "private", confirm=True)
    r = c.patch(f"{EDGE}/tool-servers/{keyed['id']}/share-key", headers=h(TA), json={"share_key": False})
    check("shared key: unshared once the agent is private", r.status_code == 200 and data(r)["share_key"] is False,
          r.text[:200])
    r = c.patch(f"{EDGE}/tool-servers/{keyed['id']}/share-key", headers=h(TUSER), json={"share_key": True})
    check("shared key: sharing a key needs tools.publish", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    r = c.put(f"{EDGE}/tool-servers/{keyed['id']}/credential", headers=h(TUSER), json={"api_key": "x"})
    check("keys: storing a key needs tools.write", r.status_code == 403, f"{r.status_code} {r.text[:200]}")

    # Agents: A shares an agent; B finds and runs it once published, can't change it.
    agent = make_agent(f"a-shared-{SUFFIX}", service_id, bound(published, "find_tenant"))
    check("sharing: B does not list A's private agent", agent["id"] not in _shared_ids("agents", TB))
    r = _visibility("agents", agent["id"], TA, "public")
    check("sharing: A shares its agent", r.status_code == 200, r.text[:200])
    check("sharing: B lists A's shared agent", agent["id"] in _shared_ids("agents", TB))
    check("sharing: B's 'my agents' leaves it out", agent["id"] not in _shared_ids("agents", TB, owner="mine"))
    version = data(c.get(f"{EDGE}/agents/{agent['id']}/versions/1", headers=h(TB)))
    check("sharing: B sees A's agent without its instructions or tool ids",
          version["spec"] is None and version["bindings"][0]["tool_id"] is None, json.dumps(version)[:200])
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
    every = data(c.get(f"{EDGE}/agents", headers=h(TADMIN), params={"owner": "every", "tenant_id": tenant_b}))
    row = next((a for a in every["items"] if a["id"] == unused["id"]), None)
    check("admin view: the admin lists B's private agent",
          row is not None and row["visibility"] == "private" and row["owned"] is False, json.dumps(every)[:300])
    check("admin view: the tenant filter returns that institution only",
          all(a["tenant_id"] == tenant_b for a in every["items"]))
    version = data(c.get(f"{EDGE}/agents/{unused['id']}/versions/1", headers=h(TADMIN)))
    check("admin view: the admin opens it in full", version["spec"] is not None and version["bindings"][0]["tool_id"])
    r = _visibility("agents", unused["id"], TADMIN, "public")
    check("admin view: the admin cannot change it", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/runs", headers=h(TADMIN), json={"agent_id": unused["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("admin view: the admin cannot run it", r.status_code == 404, f"{r.status_code} {r.text[:200]}")


# ── 1. OpenAPI tools ──

def scenario_openapi(service_id):
    doc = c.get(f"{OPENAPI_URL}/_doc").json()
    r = register(f"in.e2e.http{SUFFIX}", OPENAPI_URL, key="e2e-openapi-secret", visibility="private",
                 source_type="openapi", openapi_doc=doc)
    check("register OpenAPI tool server from openapi_doc", r.status_code in (200, 201), r.text[:300])
    server = data(r)
    names = sorted(t["name"] for t in server["tools"])
    check("OpenAPI discovery: one tool per operationId, operation without one skipped",
          names == ["addTenantNote", "getTenantUsage", "listPlans"], str(names))
    seen_review = len(c.get(f"{OPENAPI_URL}/_seen").json())
    tv = publish_all(
        server,
        args={"getTenantUsage": {"tenant_id": "t-514", "month": "2026-11"}, "listPlans": {"limit": 1},
              "addTenantNote": {"tenant_id": "t-514", "body": {"text": "review"}}},
        # Discovered from the document when it declares one (getTenantUsage); the others need one.
        schemas={"listPlans": {"type": "array"}, "addTenantNote": {"type": "object", "required": ["saved"]}},
    )
    check("OpenAPI review tests reach the upstream with the key, and its discovered output schema is kept",
          len(c.get(f"{OPENAPI_URL}/_seen").json()) - seen_review == 3
          and tv["getTenantUsage"]["output_schema"]["properties"]["requests"] == {"type": "integer"},
          json.dumps(tv["getTenantUsage"]["output_schema"])[:200])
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

    agent = make_agent(f"http-{SUFFIX}", service_id, bound(tv, "getTenantUsage", "listPlans", "addTenantNote"))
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


# ── custom Python tools (custom-python-tools.md): the script runs in the Python tool runner ──

PYTHON_SCRIPT = f'''
class Tools:
    async def active_plans(self, limit: int = 2) -> dict:
        """Active plans from the plans API.

        :param limit: How many plans at most.
        """
        r = await http_request("GET", "{OPENAPI_URL}/plans", params={{"active": "true", "limit": limit}})
        plans = r["json"] or []
        return {{"status": r["status"], "count": len(plans), "names": [p["plan"] for p in plans]}}

    def environment(self) -> str:
        """What the script can read of its process."""
        out = []
        try:
            import os
            out.append("env:" + str(len(os.environ)))
        except Exception as e:
            out.append("env:" + type(e).__name__)
        for path in ("/proc/self/environ", "/proc/1/environ", "/etc/passwd"):
            try:
                out.append(path + ":" + open(path).read()[:20])
            except Exception as e:
                out.append(path + ":" + type(e).__name__)
        return ";".join(out)

    async def internal(self) -> str:
        """Tries the database, the cloud metadata address and auth-service."""
        out = []
        for url in ("http://127.0.0.1:5432/", "http://169.254.169.254/latest/meta-data/", "http://localhost:8081/health"):
            try:
                await http_request("GET", url)
                out.append("reached " + url)
            except Exception as e:
                out.append(type(e).__name__)
        return ",".join(out)
'''


def _tool_test(tool_id, arguments=None, tok=TA):
    r = c.post(f"{EDGE}/tools/{tool_id}/tests", headers=h(tok), json={"arguments": arguments or {}})
    return (data(r).get("result") or {}) if r.status_code == 201 else {"status": r.status_code, "content": r.text}


def scenario_python(service_id):
    r = register(f"in.e2e.python{SUFFIX}", OPENAPI_URL, key="e2e-openapi-secret", visibility="private",
                 source_type="custom_python", python_code=PYTHON_SCRIPT)
    check("register a custom_python tool server (the runner loads the script)", r.status_code == 201, r.text[:300])
    server = data(r)
    tools = {t["name"]: t for t in server["tools"]}
    check("custom_python: each public method is a draft tool",
          sorted(tools) == ["active_plans", "environment", "internal"]
          and all(t["status"] == "draft" for t in tools.values()), str(sorted(tools)))

    env_out = _tool_test(tools["environment"]["id"])
    content = env_out.get("content", "")
    check("custom_python: the script reads no environment, /proc or files",
          env_out.get("status") == "ok" and "env:0" not in content and "env:" in content
          and content.count("PermissionError") == 3 and "e2e-openapi-secret" not in content, content[:300])
    internal_out = _tool_test(tools["internal"]["id"])
    check("custom_python: http_request to Postgres, cloud metadata and auth-service is refused",
          internal_out.get("status") == "ok" and internal_out.get("content") == "PermissionError,PermissionError,PermissionError",
          json.dumps(internal_out)[:300])

    before = len(c.get(f"{OPENAPI_URL}/_seen").json())
    tv = publish_all(server, only=["active_plans"], args={"active_plans": {"limit": 1}})
    seen = c.get(f"{OPENAPI_URL}/_seen").json()[before:]
    check("custom_python: the review test calls the API with the stored key, which the script never sees",
          len(seen) == 1 and seen[0]["headers"].get("x-api-key") == "e2e-openapi-secret", json.dumps(seen)[:300])

    agent = make_agent(f"python-{SUFFIX}", service_id, bound(tv, "active_plans"))
    before = len(c.get(f"{OPENAPI_URL}/_seen").json())
    q = ("python tools" if SCRIPTED else
         "Use the active_plans tool to list at most 2 active plans. Report how many there are and their names.")
    res = run(agent["id"], q)
    seen = c.get(f"{OPENAPI_URL}/_seen").json()[before:]
    check("custom_python: an agent run calls the Python tool through the runner",
          res["status"] == "completed" and res["totals"]["tool_calls"] == 1 and len(seen) == 1,
          f"{res['status']} {res['totals']} seen={len(seen)} {json.dumps(res.get('error'))}")
    bad = [k for x in seen for k in leaked_identity(x["headers"], [TA[-24:]])]
    check("custom_python: no caller/run token or identity header reached the API", not bad, str(bad))
    out = json.dumps(res.get("output"))
    check("custom_python: the answer uses the tool's result", "BASIC" in out, out[:300])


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
    res = poll(lambda: data(c.get(f"{EDGE}/runs/{rid}", headers=h(TA))), lambda r: r["status"] != "running", timeout=30)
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
    me = profile(tok)
    check("the profile lists the user's permissions (the UI gates on them)",
          {"tools.read", "tools.write", "agents.read", "agents.run"} <= set(me.get("permissions") or []),
          str(me.get("permissions")))
    r = register(f"in.e2e.bill{SUFFIX}", MCP_URL, tok=tok, key="e2e-tool-secret", visibility="private")
    tv = publish_all(data(r), tok, only={"find_tenant", "get_tenant_usage"})
    agent = make_agent(f"bill-{SUFFIX}", service_id, bound(tv, "find_tenant", "get_tenant_usage"), tok=tok)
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
    msgs = data(c.get(f"{EDGE}/threads/{res['thread_id']}/messages", headers=h(key)))["messages"]
    check("an API key reads its run's thread history", any(m.get("role") == "user" for m in msgs), str(len(msgs)))
    check("a login cannot call A2A (API keys only)",
          c.get(f"{EDGE}/a2a/{agent['id']}/.well-known/agent-card.json", headers=h(tok)).status_code == 401)
    check("an API key gets the A2A agent card",
          c.get(f"{EDGE}/a2a/{agent['id']}/.well-known/agent-card.json", headers=h(key)).status_code == 200)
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
    check("usage_events: tool_call rows name the exposed tool and the tool",
          sorted(x["metadata"]["exposed_name"] for x in tools) == sorted(e["exposed_name"] for e in billable)
          and all(x["metadata"]["tool_id"] in {tv[n]["id"] for n in tv} and "tool_version_id" not in x["metadata"]
                  and x["service_id"] is None for x in tools),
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
    proc, ok = spawn_runtime(REPLICA_PORT, "runtime-replica.log")
    check(f"second runtime replica starts on :{REPLICA_PORT}", ok)
    time.sleep(3)
    main_pid = listener_pid(RUNTIME_PORT)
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
    check("second replica stops cleanly", proc.poll() is not None and listener_pid(REPLICA_PORT) is None)


# ── 4. crash recovery ──

def scenario_crash(slow_agent):
    main_pid = listener_pid(RUNTIME_PORT)
    tr, tw = f"crashr{SUFFIX}", f"crashw{SUFFIX}"
    rr = start_run(slow_agent["id"], f"slow read {tr} 8")
    rw = start_run(slow_agent["id"], f"slow write {tw} 8")
    poll(lambda: mcp_starts(tr) and mcp_starts(tw), bool, timeout=60, every=0.3)
    os.kill(main_pid, signal.SIGKILL)
    proc, ok = spawn_runtime(RUNTIME_PORT, "runtime.log")
    check("runtime killed with SIGKILL mid tool call and restarted", ok and listener_pid(RUNTIME_PORT) == proc.pid,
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
    r = register(f"in.e2e.slow{SUFFIX}", MCP_BASE + "/slow/mcp", key="e2e-tool-secret", visibility="private")
    quick = {"tag": f"review{SUFFIX}", "seconds": 0}
    tv = publish_all(data(r), args={"slow_read": quick, "slow_write": quick})
    slow_spec = spec()
    slow_spec["limits"]["max_wall_clock_s"] = 400
    return make_agent(f"slow-{SUFFIX}", service_id, bound(tv, "slow_read", "slow_write"), agent_spec=slow_spec)


def main():
    model_id, service_id = os.environ["MODEL_ID"], os.environ["SERVICE_ID"]

    # ── registry ──
    r = c.patch(f"{EDGE}/models/{model_id}/tool-capability", headers=h(TA),
                json={"supports_tools": True, "supports_parallel_tool_calls": True})
    check("tenant admin cannot set model tool capability", r.status_code == 403, r.text[:200])
    r = c.patch(f"{EDGE}/models/{model_id}/tool-capability", headers=h(TADMIN),
                json={"supports_tools": True, "supports_parallel_tool_calls": True})
    check("admin sets model tool capability", r.status_code == 200, r.text[:200])

    r = register(f"in.e2e.tools{SUFFIX}", MCP_URL, key="e2e-tool-secret", visibility="private")
    check("register MCP tool server with its API key (discovery via gateway)", r.status_code in (200, 201), r.text[:300])
    check("registration response has no API key", "e2e-tool-secret" not in r.text)
    server = data(r)
    tools = {t["name"]: t for t in server["tools"]}
    check("discovered 5 tools, every one a draft",
          len(tools) == 5 and all(t["status"] == "draft" for t in tools.values()), str({n: t["status"] for n, t in tools.items()}))
    check("the server holds the tenant's key, sent in X-Api-Key",
          server["auth_header"] == "X-Api-Key" and server["credential"] == {"own": True, "default": False, "owner": False},
          json.dumps(server["credential"]))
    check("set_tenant_status discovered as write, get_tenant_usage as read",
          tools["set_tenant_status"]["side_effect"] == "write" and tools["get_tenant_usage"]["side_effect"] == "read")

    # ── tool review ──
    usage_id = tools["get_tenant_usage"]["id"]
    review = lambda tool_id, body, tok=TA: c.post(f"{EDGE}/tools/{tool_id}/review", headers=h(tok), json=body)
    test_call = lambda tool_id, args, tok=TA: c.post(f"{EDGE}/tools/{tool_id}/tests", headers=h(tok), json={"arguments": args})
    usage_args = {"tenant_id": "t-514", "month": "2026-11"}
    r = review(usage_id, {"decision": "approve"})
    check("review: approving a tool without an output schema is 409 OUTPUT_SCHEMA_REQUIRED",
          r.status_code == 409 and "OUTPUT_SCHEMA_REQUIRED" in r.text, f"{r.status_code} {r.text[:200]}")
    c.patch(f"{EDGE}/tools/{usage_id}", headers=h(TA), json={"output_schema": {"type": "object", "required": ["not_there"]}})
    r = review(usage_id, {"decision": "approve"})
    check("review: approving without a test is 409 TEST_REQUIRED", r.status_code == 409 and "TEST_REQUIRED" in r.text, r.text[:200])
    r = test_call(usage_id, usage_args)
    t = data(r) if r.status_code == 201 else {}
    check("review: a test whose output breaks the output schema fails, with where it breaks",
          r.status_code == 201 and t["passed"] is False and t["result"]["error_code"] == "OUTPUT_SCHEMA_MISMATCH"
          and t["result"]["output_errors"] == ["'not_there' is a required property"] and t["arguments"] == usage_args,
          r.text[:400])
    r = review(usage_id, {"decision": "approve"})
    check("review: approving after a failed test is 409 TEST_FAILED", r.status_code == 409 and "TEST_FAILED" in r.text, r.text[:200])
    r = review(usage_id, {"decision": "reject"})
    check("review: rejecting needs a comment (422)", r.status_code == 422, f"{r.status_code} {r.text[:200]}")
    r = review(usage_id, {"decision": "reject", "comment": "Output lacks the field agents need."})
    check("review: reject sets review_failed with the comment and the reviewer",
          r.status_code == 200 and data(r)["status"] == "review_failed"
          and data(r)["review_comment"] == "Output lacks the field agents need." and data(r)["reviewed_by"], r.text[:300])
    r = review(usage_id, {"decision": "approve"}, tok=TUSER)
    check("review: a USER cannot review a tool (tools.publish)", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    r = test_call(usage_id, usage_args, tok=TUSER)
    check("review: a USER cannot test a tool (tools.write)", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    tests = data(c.get(f"{EDGE}/tools/{usage_id}/tests", headers=h(TA)))["items"]
    check("review: every test is kept with its arguments and result", len(tests) == 1 and tests[0]["passed"] is False,
          json.dumps(tests)[:300])
    tv = {"get_tenant_usage": review_tool(usage_id, args=usage_args, schema={
        "type": "object", "properties": {"requests": {"type": "integer"}}, "required": ["requests"]})}
    check("review: fixed, tested and approved, the tool is published",
          tv["get_tenant_usage"]["status"] == "published" and tv["get_tenant_usage"]["published_by"], json.dumps(tv)[:300])
    check("review: the failed review's comment is cleared on publish", tv["get_tenant_usage"]["review_comment"] is None)

    # ── agent review ──
    r = c.post(f"{EDGE}/agents", headers=h(TA), json={"name": f"ops-draft-{SUFFIX}", "model_service_id": service_id,
                                                      "spec": spec(), "visibility": "private",
                                                      "bindings": bound(tools, "list_tiers")})
    check("an agent can bind its own draft tool", r.status_code in (200, 201), r.text[:200])
    draft_agent = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{draft_agent['id']}/versions/1/tests", headers=h(TA), json={"arguments": {"list_tiers": {}}})
    res_t = data(r) if r.status_code == 201 else {}
    check("agent review: a draft tool fails the agent test without a call (TOOL_NOT_PUBLISHED)",
          r.status_code == 201 and res_t["passed"] is False and res_t["results"][0]["error_code"] == "TOOL_NOT_PUBLISHED",
          r.text[:300])
    r = c.post(f"{EDGE}/agents/{draft_agent['id']}/versions/1/review", headers=h(TA), json={"decision": "approve"})
    check("agent review: approving after a failed test is 409 TEST_FAILED", r.status_code == 409 and "TEST_FAILED" in r.text, r.text[:200])
    r = c.post(f"{EDGE}/agents/{draft_agent['id']}/versions/1/review", headers=h(TA),
               json={"decision": "reject", "comment": "list_tiers is not published yet."})
    check("agent review: reject sets review_failed", r.status_code == 200 and data(r)["status"] == "review_failed", r.text[:200])
    r = c.put(f"{EDGE}/agents/{draft_agent['id']}/versions/1", headers=h(TA),
              json={"model_service_id": service_id, "spec": spec(), "bindings": bound(tools, "list_tiers")})
    check("agent review: editing a failed version makes it a draft again",
          r.status_code == 200 and data(r)["status"] == "draft" and data(r)["review_comment"] is None, r.text[:200])

    tv.update(publish_all(server, only={"find_tenant", "list_tiers", "set_tenant_status", "translate_text"}))
    check("every tool published after review", all(v["status"] == "published" for v in tv.values()), str(list(tv)))
    r = c.post(f"{EDGE}/agents", headers=h(TA), json={"name": f"ops-{SUFFIX}", "model_service_id": service_id, "spec": spec(),
                                                      "visibility": "private",
                                                      "bindings": bound(tv, "get_tenant_usage", "find_tenant", "list_tiers", "set_tenant_status")})
    check("create agent", r.status_code in (200, 201), r.text[:300])
    agent = data(r)["agent"]
    r = c.post(f"{EDGE}/agents/{agent['id']}/versions/1/review", headers=h(TA), json={"decision": "approve"})
    check("agent review: approving without a test is 409 TEST_REQUIRED", r.status_code == 409 and "TEST_REQUIRED" in r.text, r.text[:200])
    r = c.post(f"{EDGE}/agents/{agent['id']}/versions/1/tests", headers=h(TA), json={"arguments": {}})
    res_t = data(r) if r.status_code == 201 else {}
    check("agent review: the test calls every tool with its own review arguments, and passes",
          r.status_code == 201 and res_t["passed"] and len(res_t["results"]) == 4
          and next(x for x in res_t["results"] if x["exposed_name"] == "get_tenant_usage")["arguments"] == usage_args,
          r.text[:400])
    r = c.post(f"{EDGE}/agents/{agent['id']}/versions/1/review", headers=h(TA), json={"decision": "approve"}, )
    check("agent review: approved, version 1 is published",
          r.status_code == 200 and data(r)["status"] == "published" and data(r)["reviewed_by"], r.text[:300])
    r = c.put(f"{EDGE}/agents/{agent['id']}/versions/1", headers=h(TA), json={"model_service_id": service_id, "spec": spec(3), "bindings": []})
    check("published agent version is immutable", r.status_code == 409, r.text[:200])

    # ── runs ──
    seen_before = len(c.get(f"{MCP_BASE}/_seen").json())
    calls_before = len(mcp_calls())
    res = run(agent["id"], CHAIN_QUESTION)
    check("two-step chain run completes", res["status"] == "completed", json.dumps(res)[:400])
    out = json.dumps(res.get("output"))
    check("answer uses tool result (12840)", "12840" in out or "12,840" in out, out[:300])
    check("totals: 2 tool calls, tokens counted", res["totals"]["tool_calls"] >= 2 and res["totals"]["input_tokens"] > 0, str(res["totals"]))
    # The tools answer the same whatever the arguments, so the answer alone doesn't prove the chain:
    # tenant_id 514 is only known from find_tenant's result.
    chained = [x["arguments"] for x in mcp_calls()[calls_before:] if x["name"] == "get_tenant_usage"]
    check("chain: get_tenant_usage was called with the tenant_id find_tenant returned",
          any(str(a.get("tenant_id")) == "514" for a in chained), str(chained)[:200])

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

        looper = make_agent(f"looper-{SUFFIX}", service_id,
                            bound(tv, "get_tenant_usage", "find_tenant", "list_tiers", "set_tenant_status"),
                            agent_spec=spec(max_steps=5))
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
    runs = [x for x in data(c.get(f"{EDGE}/runs", headers=h(TA), params={"agent_id": agent["id"]}))["items"]
            if x["thread_id"] == first["thread_id"]]
    check("thread keeps its runs together", len(runs) == 2, str(len(runs)))
    check("a login cannot read thread history (API keys only)",
          c.get(f"{EDGE}/threads/{first['thread_id']}/messages", headers=h(TA)).status_code == 401)

    # ── idempotency ──
    key = "idem-" + SUFFIX
    r1 = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "idempotency_key": key, "input": {"messages": [{"role": "user", "content": "Hello"}]}})
    r2 = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "idempotency_key": key, "input": {"messages": [{"role": "user", "content": "Hello"}]}})
    check("idempotency key returns the same run", r1.json()["run_id"] == r2.json()["run_id"])

    # ── permissions (edge) ──
    check("USER can start a run", c.post(f"{EDGE}/runs", headers=h(TUSER), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "Hello"}]}}).status_code == 202)
    check("USER can list agents", c.get(f"{EDGE}/agents", headers=h(TUSER)).status_code == 200)
    tool_limits = c.get(f"{EDGE}/tools/limits", headers=h(TUSER))
    check("registry limits are published on the tools path too (tools.read)",
          tool_limits.status_code == 200 and "tool" in data(tool_limits), f"{tool_limits.status_code} {tool_limits.text[:200]}")
    limits = c.get(f"{EDGE}/agents/limits", headers=h(TUSER))
    check("registry limits are published to any reader", limits.status_code == 200
          and data(limits)["agent"]["spec_limits"]["max_steps"]["max"] >= data(limits)["agent"]["spec_limits"]["max_steps"]["default"],
          f"{limits.status_code} {limits.text[:200]}")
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
    r = c.post(f"{EDGE}/agents", headers=h(TB), json={"name": f"thief-{SUFFIX}", "model_service_id": service_id, "spec": spec(),
                                                      "bindings": [{"tool_id": tv["get_tenant_usage"]["id"], "exposed_name": "steal"}]})
    check("tenant B cannot bind a tool on tenant A's private server", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    check("tenant B cannot open a tool on tenant A's private server",
          c.get(f"{EDGE}/tools/{tv['get_tenant_usage']['id']}", headers=h(TB)).status_code == 404)

    # ── run token scope ──
    rid = str(uuid.uuid4())
    mint = {"tenant_id": TENANT_A, "user_id": str(uuid.uuid4()), "application_id": None, "api_key_id": None, "tier_id": None,
            "agent_id": agent["id"], "agent_name": agent["name"], "agent_version_id": str(uuid.uuid4()), "run_id": rid,
            "run_created_at": datetime.now(timezone.utc).isoformat(), "ttl_seconds": 60}
    mint_url = f"{AUTH}/internal/run-tokens"
    internal = {"X-Internal-Service-Token": os.environ["INTERNAL_TOKEN"]}
    check("a run token needs a user or an API key",
          c.post(mint_url, headers=internal, json={**mint, "user_id": None}).status_code == 422)
    r = c.post(mint_url, headers=internal, json=mint)
    rt = r.json()["token"]
    chat = {"model": service_id, "messages": [{"role": "user", "content": "Hello"}]}
    check("run token can call chat completions", c.post(f"{EDGE}/chat/completions", headers=h(rt), json=chat).status_code == 200)
    check("run token cannot call the registry", c.get(f"{EDGE}/agents", headers=h(rt)).status_code == 403)
    check("run token cannot start runs", c.post(f"{EDGE}/runs", headers=h(rt), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "x"}]}}).status_code == 403)
    r = c.post(f"{GATEWAY}/internal/v1/tool-calls", headers=h(rt),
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
    scenario_sharing(service_id)

    # ── OpenAPI tools, billing + tracing ──
    scenario_openapi(service_id)
    scenario_python(service_id)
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

    # ── drift: a changed tool goes back to review, and its agents stop until it is published again ──
    c.post(f"{MCP_BASE}/_mutate")
    r = c.post(f"{EDGE}/tool-servers/{server['id']}/refresh", headers=h(TA))
    changes = {x["name"]: x["change"] for x in data(r).get("changes", [])} if r.status_code == 200 else {}
    check("refresh: a changed upstream definition sends the tool back to draft",
          changes.get("get_tenant_usage") == "changed"
          and data(c.get(f"{EDGE}/tools/{usage_id}", headers=h(TA)))["status"] == "draft", r.text[:300])
    check("refresh: the server's version goes up", data(r)["server"]["version"] > server["version"], r.text[:200])
    check("refresh: the owner's output schema is kept",
          data(c.get(f"{EDGE}/tools/{usage_id}", headers=h(TA)))["output_schema"] == tv["get_tenant_usage"]["output_schema"])
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("an agent whose tool is back in review is refused at run start (AGENT_TOOL_UNAVAILABLE)",
          r.status_code == 409 and "AGENT_TOOL_UNAVAILABLE" in r.text and "get_tenant_usage" in r.text, f"{r.status_code} {r.text[:300]}")
    review_tool(usage_id, args=usage_args)
    time.sleep(31)  # gateway binding cache TTL
    res = run(agent["id"], CHAIN_QUESTION)
    check("re-reviewed and published, the tool runs again for the agent",
          res["status"] == "completed" and any(v in json.dumps(res.get("output")) for v in ("12840", "12,840")),
          json.dumps(res)[:300])

    r = c.post(f"{EDGE}/tools/{usage_id}/disable", headers=h(TA))
    check("disable: a published tool is disabled", r.status_code == 200 and data(r)["status"] == "disabled", r.text[:200])
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("disable: its agents are refused at run start", r.status_code == 409 and "is disabled" in r.text, f"{r.status_code} {r.text[:200]}")
    r = c.post(f"{EDGE}/tools/{usage_id}/enable", headers=h(TA))
    check("enable: a disabled tool returns to draft for a new review", r.status_code == 200 and data(r)["status"] == "draft", r.text[:200])
    review_tool(usage_id, args=usage_args)

    # ── a tool the server stops listing isn't called; it runs again once listed again ──
    c.post(f"{MCP_BASE}/_hide", params={"name": "get_tenant_usage"})
    r = c.post(f"{EDGE}/tool-servers/{server['id']}/refresh", headers=h(TA))
    changes = {x["name"]: x["change"] for x in data(r).get("changes", [])} if r.status_code == 200 else {}
    usage = data(c.get(f"{EDGE}/tools/{usage_id}", headers=h(TA)))
    check("removed upstream: the tool is marked removed and stays published",
          changes.get("get_tenant_usage") == "removed" and usage["removed_at"]
          and usage["status"] == "published", r.text[:300])
    r = c.post(f"{EDGE}/runs", headers=h(TA), json={"agent_id": agent["id"], "input": {"messages": [{"role": "user", "content": "hi"}]}})
    check("removed upstream: its agents are refused at run start (AGENT_TOOL_UNAVAILABLE)",
          r.status_code == 409 and "no longer on its server" in r.text, f"{r.status_code} {r.text[:300]}")
    c.post(f"{MCP_BASE}/_show", params={"name": "get_tenant_usage"})
    r = c.post(f"{EDGE}/tool-servers/{server['id']}/refresh", headers=h(TA))
    changes = {x["name"]: x["change"] for x in data(r).get("changes", [])} if r.status_code == 200 else {}
    check("listed again: the tool is restored", changes.get("get_tenant_usage") == "restored"
          and data(c.get(f"{EDGE}/tools/{usage_id}", headers=h(TA)))["removed_at"] is None, r.text[:300])
    time.sleep(31)  # gateway binding cache TTL
    res = run(agent["id"], CHAIN_QUESTION)
    check("listed again: its agents run again",
          res["status"] == "completed" and any(v in json.dumps(res.get("output")) for v in ("12840", "12,840")),
          json.dumps(res)[:300])

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
