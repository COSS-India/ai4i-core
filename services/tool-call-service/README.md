# Tool Call Service (framework-free function-calling POC)

Shows the OpenAI function-calling flow with nothing but plain Python
functions and `httpx` — no LangChain, no LangGraph, no agent SDK. One tool is
wired up end to end: `get_tenant_details`, which calls auth-service's real
`GET /api/v1/auth/tenants/{tenant_id}`.

Reference: https://developers.openai.com/api/docs/guides/function-calling

## What a "tool" is here

Two things, both in `app/tools.py`, with no decorator or registry class:

```python
async def get_tenant_details(tenant_id: str) -> dict:
    ...                                   # 1. the function that does the work

TOOL_SCHEMAS = [{
    "type": "function",
    "function": {
        "name": "get_tenant_details",     # 2. the JSON schema the LLM reads
        "description": "...",             #    to decide when to call it and
        "parameters": {"type": "object", "properties": {...}, "required": [...]},
    },
}]

TOOLS = {"get_tenant_details": get_tenant_details}   # name -> function, for dispatch
```

To add another tool: write the function, add one entry to `TOOL_SCHEMAS`,
add one entry to `TOOLS`. Nothing else changes.

## The loop (`app/agent.py`)

```
send(messages + TOOL_SCHEMAS) -> LLM
  LLM replies with tool_calls?
    yes -> run the matching Python function per call,
           append each result as a role="tool" message,
           send again
    no  -> that reply is the final answer, stop
```

Capped by `MAX_TOOL_TURNS` so a model that never stops asking for tools
can't loop forever. `app/agent.py` is ~70 lines; read it directly, there is
no hidden machinery underneath it.

## Layout

```
app/
  config.py        env settings (LLM endpoint, auth-service URL)
  context.py        per-request auth headers, forwarded to auth-service (contextvar)
  tools.py          the tool: function + OpenAI-format schema + name->function map
  agent.py          the tool-calling loop described above
  routes/chat.py     POST /api/v1/tool-call/chat
tests/
  test_tools.py      schema shape + get_tenant_details hits auth-service correctly
  test_agent.py       the loop against a scripted LLM transport (no real model needed)
```

## Run

```bash
cp env.template .env   # set LLM_* (model must support tool calling) and AUTH_SERVICE_URL
pip install -r requirements.txt
python main.py          # :8100

curl -X POST localhost:8100/api/v1/tool-call/chat \
  -H "Authorization: Bearer <JWT>" \
  -H "Content-Type: application/json" \
  -d '{"message": "What is the status of tenant 42?"}'
```

Auth follows the rest of the platform: the client sends `Authorization` (and,
when calling the service directly rather than through the gateway, the
gateway-injected `X-User-ID` / `X-Tenant-ID` / `X-Permission-IDs` / etc.).
Those headers are forwarded unchanged to auth-service, so `get_tenant_details`
only ever sees what the caller is allowed to see.

## Tests

```bash
pip install -r requirements.txt
pytest -q
```

## Open design points

- Only one tool is wired up; more admin-API tools would each be a 10-line
  addition to `app/tools.py`.
- No streaming, no persisted conversation history — one message in, one
  answer out.
- Which AI Switch model/endpoint to point `LLM_BASE_URL` at, and a
  docker-compose entry + gateway route, are still open (same as agent-service).
