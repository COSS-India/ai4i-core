"""Local stand-in for the APISIX edge: forward-auth against auth-service, then route by path.

Copies every X-* header from the /validate response onto the upstream request,
as APISIX does, and strips inbound X-* identity headers first.
"""
import os

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

AUTH = os.getenv("AUTH_URL", "http://localhost:8081")
ROUTES = [
    ("/api/v1/runs", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/threads", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/a2a", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/tool-servers", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/tools", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/agents", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/skills", os.getenv("RUNTIME_URL", "http://localhost:8096")),
    ("/api/v1/chat/", os.getenv("INFERENCE_URL", "http://localhost:8090")),
    ("/api/v1/inference/", os.getenv("INFERENCE_URL", "http://localhost:8090")),
    ("/api/v1/", os.getenv("PLATFORM_CORE_URL", "http://localhost:8095")),
]
HOP = {"host", "content-length", "connection", "transfer-encoding", "accept-encoding"}

app = FastAPI()
client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5))


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def edge(path: str, request: Request):
    uri = "/" + path + (("?" + request.url.query) if request.url.query else "")
    v = await client.get(
        f"{AUTH}/api/v1/auth/validate",
        headers={
            "Authorization": request.headers.get("authorization", ""),
            "X-API-Key": request.headers.get("x-api-key", ""),
            "X-Original-URI": uri,
            "X-Original-Method": request.method,
        },
    )
    if v.status_code != 200:
        return Response(v.content, status_code=v.status_code, media_type="application/json")
    upstream = next((base for prefix, base in ROUTES if ("/" + path).startswith(prefix)), None)
    if upstream is None:
        return Response(b'{"detail": "Not Found"}', status_code=404, media_type="application/json")
    # Inbound X-* identity headers are stripped; X-Correlation-ID is the request's
    # correlation id, not identity, and passes through.
    headers = {k: val for k, val in request.headers.items()
               if k.lower() not in HOP and (not k.lower().startswith("x-") or k.lower() == "x-correlation-id")}
    # Identity headers from /validate; its own X-Correlation-ID is auth-service's,
    # not the caller's, and is not copied (APISIX forward-auth copies a fixed list).
    headers.update({k: val for k, val in v.headers.items()
                    if k.lower().startswith("x-") and k.lower() != "x-correlation-id"})
    req = client.build_request(request.method, upstream + uri, headers=headers, content=await request.body())
    resp = await client.send(req, stream=True)
    out_headers = {k: val for k, val in resp.headers.items() if k.lower() not in HOP}
    return StreamingResponse(resp.aiter_raw(), status_code=resp.status_code, headers=out_headers,
                             background=None)
