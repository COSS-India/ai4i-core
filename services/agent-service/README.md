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
  tools/sandbox.py       isolated process for execute_python
  tools/python_exec.py   execute_python tool                     (question 1)
  tools/dynamic/         upload: parser, store, manager          (question 3)
  tools/dynamic/openai_tools.py   uploads as OpenAI function definitions (OpenAI agent)
  tools/admin_apis.py    platform-core + auth-service admin tools (LangChain @tool)
  tools/admin_apis_openai.py      the same admin tools in OpenAI function-calling format
  openai_agent/tools.py  every OpenAI-agent tool: admin + execute_python + uploads
  openai_agent/loop.py   OpenAI SDK tool-calling loop over /chat/completions
  graph/builder.py       LangGraph ReAct loop                    (question 2)
  graph/trace.py         decisions (what the LLM asked) + callback handler timing what ran
  graph/cache.py         rebuilds the graph when the tool set changes
  routes/agent.py        POST /api/v1/agent/chat
  routes/tools.py        GET / POST /api/v1/agent/tools, DELETE /api/v1/agent/tools/{id}
  routes/openai_agent.py the same four endpoints for the OpenAI agent, under /api/v1/agent/openai
demo/tools/              example uploadable script: the format a tool upload must follow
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
| `POST /api/v1/agent/tools` (form-data: `id`, `file`) | The schema is read from the AST: names, types, defaults and docstrings become a JSON schema. |
| Load | Like Open WebUI, the script is **executed in the service process** and one `Tools()` instance is kept. A script that fails to parse or load gets a 422 and is not saved. |
| Register | The script is saved (`DYNAMIC_TOOLS_DIR`). Each method is registered as `<id>_<method>` and calls the bound method directly. `registry.version` goes up. |
| Next chat | `graph/cache.py` sees the new version and rebuilds the graph, so the LLM is offered the new tools. No restart. |
| Call | Async methods are awaited; sync methods run in a worker thread so they don't block the event loop. Exceptions go back to the LLM through `ToolNode`. |
| Startup | Stored scripts are loaded and registered again. A broken script is skipped and logged. |

**Uploaded code runs inside the service.** It can read the service's env vars
(including `LLM_API_KEY`), use its memory, and hang or crash it. Only trusted
admins should be able to upload. The isolated-process path (`harness.py` +
`sandbox.py`) is still in `manager.py`, commented out, if this needs to change.

**How this differs from Open WebUI:** the loading and calling follow Open
WebUI. `__user__`-style injected arguments are left out of the schema but not
passed in yet. Valves (per-tool settings) and `requirements:` frontmatter are
not supported.

```bash
curl -X POST localhost:8099/api/v1/agent/tools -F "id=budget_forecast" -F "file=@demo/tools/budget_forecast.py"
curl -X DELETE localhost:8099/api/v1/agent/tools/budget_forecast
```

## Two agents: LangChain and OpenAI

The same assistant is built twice, so the two approaches can be compared side by side.
Both use the same LLM (`LLM_BASE_URL`, `/chat/completions`), system prompt, admin tools,
`execute_python` and upload format, and return the same response shape.

| | LangChain agent | OpenAI agent |
|---|---|---|
| List tools | `GET /api/v1/agent/tools` | `GET /api/v1/agent/openai/tools` |
| Upload tool | `POST /api/v1/agent/tools` (form-data `id`, `file`) | `POST /api/v1/agent/openai/tools` (form-data `id`, `file`) |
| Delete tool | `DELETE /api/v1/agent/tools/{id}` | `DELETE /api/v1/agent/openai/tools/{id}` |
| Chat | `POST /api/v1/agent/chat` | `POST /api/v1/agent/openai/chat` |
| Tool definitions | LangChain `@tool` (schema from type hints) | hand-written OpenAI function JSON (`strict: true`) |
| Loop | LangGraph `StateGraph` + `ToolNode` | plain `AsyncOpenAI` loop (`openai_agent/loop.py`) |
| Upload store | `DYNAMIC_TOOLS_DIR` | `OPENAI_DYNAMIC_TOOLS_DIR` |

Uploads are separate: a script uploaded to one agent is not visible to the other.
In the OpenAI agent, uploaded methods become strict function definitions. Arguments with
defaults are nullable, and the model sends `null` to use the default. A method that strict mode
cannot describe (an untyped argument or a free-form `dict`) is sent with `strict: false`.

```bash
curl -X POST localhost:8099/api/v1/agent/openai/tools -F id=budget_forecast -F file=@demo/tools/budget_forecast.py
curl -X POST localhost:8099/api/v1/agent/openai/chat -H 'Content-Type: application/json' \
     -d '{"message": "format 1234567 in INR"}'
```

## Run

```bash
cp env.template .env        # set LLM_* (the model must support tool calling) and service URLs
pip install -r requirements.txt
python main.py              # :8099

curl localhost:8099/api/v1/agent/tools
curl -X POST localhost:8099/api/v1/agent/chat -H "Authorization: Bearer <admin JWT>" \
  -H "Content-Type: application/json" -d '{"message": "Which models were used the most today?"}'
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
