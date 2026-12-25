"""Scripted OpenAI-compatible LLM (vLLM stand-in) at /v1/chat/completions.

The last user message picks the script:
  "usage of <name>" -> find_tenant, then get_tenant_usage(tenant_id from the result), then answer
  "tiers and usage" -> list_tiers + get_tenant_usage in one parallel turn, then answer
  "loop"            -> list_tiers with identical arguments every turn
  "badargs"         -> set_tenant_status with schema-invalid arguments
  "suspend"         -> set_tenant_status
  "openapi"         -> getTenantUsage + listPlans in one turn, then addTenantNote, then answer
  "python tools"    -> active_plans(limit=2), then answer with its result
  "slow read <tag> [seconds]"  -> slow_read(tag), then answer with its result
  "slow write <tag> [seconds]" -> slow_write(tag), then answer with its result
  "slow chain <tag> [seconds]" -> slow_read(tag), then slow_read(tag-2), then answer
  anything else     -> plain answer
"""
import json
import uuid

from fastapi import FastAPI, Request

app = FastAPI()
CALLS: list[dict] = []


def call(name, args):
    return {"id": "call_" + uuid.uuid4().hex[:8], "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def reply(content=None, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"id": "chatcmpl-" + uuid.uuid4().hex[:8], "object": "chat.completion", "model": "mock",
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    CALLS.append({"tools": [t["function"]["name"] for t in body.get("tools", [])],
                  "auth": request.headers.get("authorization", "")[:12]})
    msgs = body["messages"]
    user = next(m["content"] for m in reversed(msgs) if m["role"] == "user")
    tool_msgs = [m for m in msgs[msgs.index(next(m for m in reversed(msgs) if m["role"] == "user")):] if m["role"] == "tool"]
    if user.startswith("slow "):
        words = user.split()
        kind, tag = words[1], words[2]
        seconds = float(words[3]) if len(words) > 3 else 6
        tool = "slow_write" if kind == "write" else "slow_read"
        if kind == "chain" and len(tool_msgs) == 1:
            return reply(tool_calls=[call("slow_read", {"tag": tag + "-2", "seconds": seconds})])
        if tool_msgs:
            return reply("Result: " + " | ".join(m["content"] for m in tool_msgs))
        return reply(tool_calls=[call(tool, {"tag": tag, "seconds": seconds})])
    if "openapi" in user:
        if not tool_msgs:
            return reply(tool_calls=[call("getTenantUsage", {"tenant_id": "t-514", "month": "2026-11"}),
                                     call("listPlans", {"active": True, "limit": 2})])
        if len(tool_msgs) == 2:
            return reply(tool_calls=[call("addTenantNote", {"tenant_id": "t-514", "body": {"text": "e2e note"}})])
        return reply("OpenAPI: " + " | ".join(m["content"] for m in tool_msgs))
    if "python tools" in user:
        if tool_msgs:
            return reply("Python: " + tool_msgs[-1]["content"])
        return reply(tool_calls=[call("active_plans", {"limit": 2})])
    if "loop" in user:
        return reply(tool_calls=[call("list_tiers", {})])
    if "badargs" in user:
        if tool_msgs:
            return reply("Tool rejected: " + tool_msgs[-1]["content"][:80])
        return reply(tool_calls=[call("set_tenant_status", {"tenant_id": "514", "status": "suspended"})])
    if "suspend" in user:
        if tool_msgs:
            return reply("Tenant suspended.")
        return reply(tool_calls=[call("set_tenant_status", {"tenant_id": "514", "status": "SUSPENDED", "reason": "e2e"})])
    if "tiers and usage" in user:
        if tool_msgs:
            return reply("Tiers: " + tool_msgs[0]["content"][:60] + " | usage: " + tool_msgs[-1]["content"][:60])
        return reply(tool_calls=[call("list_tiers", {}), call("get_tenant_usage", {"tenant_id": "514", "month": "2026-11"})])
    if "usage of" in user:
        if not tool_msgs:
            return reply(tool_calls=[call("find_tenant", {"name": user.split("usage of", 1)[1].strip(" ?.")})])
        if len(tool_msgs) == 1:
            try:
                tid = json.loads(tool_msgs[0]["content"]).get("tenant_id", "0")
            except ValueError:
                return reply("Lookup failed: " + tool_msgs[0]["content"])
            return reply(tool_calls=[call("get_tenant_usage", {"tenant_id": tid, "month": "2026-11"})])
        return reply("Usage: " + tool_msgs[-1]["content"])
    return reply("Hello from the mock model.")


@app.get("/_calls")
def calls():
    return CALLS
