# Agent Service (tool-calling POC)

A LangGraph agent that answers admin questions about AI Switch: API and model
usage, budget, quota, tiers, tenants and tenant audit logs (including the
reason given for a status change). The LLM runs through AI Switch's
OpenAI-compatible `/chat/completions`.

The POC answers these questions with something runnable:

1. **Python code execution registered as a tool.** How do we do it in AI Switch?
2. **Multiple tool calls.** How does the agent decide which tools to run, and
   in what order?
3. **Uploaded tools, Open WebUI style.** An admin uploads a script and its
   tools work from the next chat, with no restart.

> Scaffolding only. The tool set, sandboxing and deployment are still open,
> and are marked `TODO(design)` in the code.

## Layout

```
app/
  core/config.py         env settings
  core/context.py        per-request auth header + tool trace (contextvars)
  tools/registry.py      the one list of tools (built-in @tool + uploaded)
  tools/sandbox.py       isolated process shared by execute_python and uploaded tools
  tools/python_exec.py   execute_python tool                     (question 1)
  tools/dynamic/         upload: parser, store, manager, harness (question 3)
  tools/admin_apis.py    platform-core + auth-service admin tools
  graph/builder.py       LangGraph ReAct loop                    (question 2)
  graph/trace.py         decisions (what the LLM asked) + callback handler timing what ran
  graph/cache.py         rebuilds the graph when the tool set changes
  routes/agent.py        POST /api/v1/agent/chat
  routes/tools.py        GET / POST /api/v1/agent/tools, DELETE /api/v1/agent/tools/{id}
demo/prompts.json        one prompt per behaviour to show
demo/run_demo.py         runs the prompts and prints the traces
demo/tools/              example uploadable script; demo/upload_tool.py uploads it
tests/                   includes a scripted-LLM test of call ordering
```

## 1. Python execution as a tool

Built-in tools are standard LangChain `@tool` functions, added to the registry
with `@registry.add`. The name, the argument schema (from type hints) and the
description (from the docstring) are sent to the LLM.

`execute_python(code)` runs the code in a separate `python -I` process with an
empty env, a temp working dir, a timeout and CPU, memory, process and file-size
limits. It returns the exit code, stdout and stderr. Errors go back to the LLM
as text, so it can fix the code and try again.

**This is not a sandbox.** The child process can still use the network and
read files the service user can read. Before this goes past a demo it needs real
isolation, for example a sidecar container with no network and a read-only
root, or gVisor or Firecracker.

## 2. How tools are chosen and ordered

```
START -> agent --(tool calls?)--> tools -> agent -> ... -> END
```

- **Which tools:** the LLM decides. On every turn it gets the conversation and
  every tool's schema and description. It answers either with text or with one
  or more tool calls. Our code does no routing. The only levers are the
  descriptions and the system prompt (`graph/prompts.py`).
- **Order:**
  - Calls returned in the **same turn** run **concurrently** (`ToolNode`), so
    there is no order between them.
  - A call that needs an earlier result comes in a **later turn**, after the
    model has seen that result. This is the only sequencing there is.
- **Stop:** the model answers without calling a tool, or the run reaches
  `AGENT_MAX_STEPS`.

The `/chat` response shows both:

```json
{
  "answer": "...",
  "decisions":  [{"llm_turn": 1, "tool_calls": [{"tool": "get_usage_summary"}, {"tool": "list_tiers"}]}, ...],
  "executions": [{"tool": "get_usage_summary", "start_ms": 412, "end_ms": 690}, ...]
}
```

`tests/test_graph_order.py` proves this without an LLM. A scripted model asks
for two calls in turn 1 and one in turn 2. The test asserts that the first two
overlap and that the third starts only after both have finished.

## 3. Uploaded tools

The script format follows Open WebUI. Every public method of `class Tools`
becomes one tool, and needs a docstring and type hints:

```python
class Tools:
    def format_inr(self, amount: float) -> str:
        """Format an amount as Indian Rupees with lakh/crore grouping."""
        ...
```

| Step | What happens |
|---|---|
| `POST /api/v1/agent/tools` (form-data: `id`, `file`) | The script is **parsed as an AST, not run**. Names, types, defaults and docstrings become a JSON schema. A bad script gets a 422 and is not saved. |
| Register | The script is saved (`DYNAMIC_TOOLS_DIR`). Each method is registered as `<id>_<method>`. `registry.version` goes up. |
| Next chat | `graph/cache.py` sees the new version and rebuilds the graph, so the LLM is offered the new tools. No restart. |
| Call | `harness.py` loads the script in a **fresh isolated process**, calls the method with JSON arguments from stdin, and returns the JSON result. The uploaded code never runs inside the service. |
| Startup | Stored scripts are re-registered. A broken script is skipped and logged. |

**How this differs from Open WebUI:** Open WebUI `exec`s uploaded code inside
its own server process. Here the code runs only in the child process. Open
WebUI's `__user__`-style injected arguments are left out of the schema.
Valves (per-tool settings) and `requirements:` frontmatter are not supported
yet.

```bash
python demo/upload_tool.py budget_forecast demo/tools/budget_forecast.py
# or with curl:
curl -X POST localhost:8099/api/v1/agent/tools -F "id=budget_forecast" -F "file=@demo/tools/budget_forecast.py"
python demo/run_demo.py --token "Bearer <admin JWT>" --only dynamic-tool
```

## Run

```bash
cp env.template .env        # set LLM_* (the model must support tool calling) and service URLs
pip install -r requirements.txt
python main.py              # :8099

curl localhost:8099/api/v1/agent/tools
python demo/run_demo.py --token "Bearer <admin JWT>"        # all demo prompts (via gateway)
python demo/run_demo.py --token "Bearer <admin JWT>" --only parallel
```

Auth works as in the rest of the platform. The client sends `Authorization` to
the gateway, which validates it and adds `X-User-ID`, `X-Tenant-ID`,
`X-Tenant-Name`, `X-Permission-IDs` and `X-User-Plan`. The agent forwards those
headers (and `Authorization`) to platform-core and auth-service, so the tools
see only what the caller is allowed to see. When calling the agent directly
(no gateway), set the `X-*` headers yourself. A gateway route for
`/api/v1/agent/` in `infrastructure/nginx/nginx.conf` is still TODO.

## Tests

```bash
docker run --rm -v "$PWD":/src:ro python:3.11-slim sh -c \
  "cp -r /src /app && cd /app && pip install -q -r requirements.txt && pytest -q"
```

## Open design points

- Final tool set, and trimming API responses to the fields the model needs
- A real sandbox for `execute_python` and uploaded tools. **Uploading a tool is
  uploading code the platform runs**, so it also needs admin-only permission,
  review or approval, and an audit entry per upload.
- Uploaded tools: store in Postgres so every replica sees them (today: a local
  directory, so one replica only); valves (per-tool settings and secrets);
  pip dependencies (pre-approved list, or a per-tool image); versioning and
  enable/disable; letting a tool call platform APIs as the caller
- Which AI Switch model or service to use for tool calling
- docker-compose entry, gateway route and permissions (`api_permissions.json`)
- Streaming the trace (SSE) for a live demo UI
