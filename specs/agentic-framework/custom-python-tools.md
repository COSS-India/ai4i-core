# Custom Python tools

An institution can register tools by uploading a Python script instead of hosting an MCP or OpenAPI server. The script becomes a tool server with `source_type` `custom_python`. Its tools then follow the same registry flow as any other tool: draft, test, review, publish, bind to agents and share.

## 1. Writing a script

The format is Open WebUI's tool format ([Open WebUI: Tools](https://docs.openwebui.com/reference/plugins/tools/)). Scripts run in a sandbox (§3) that, like Open WebUI's Tool Sandbox, has part of the standard library and no packages, so a tool written for Open WebUI's sandbox ports as is; one that imports `requests` or `httpx` moves its HTTP calls to `http_request`.

```python
from typing import Literal


class Tools:
    def to_inr(self, amount: float, currency: Literal["USD", "EUR"] = "USD") -> dict:
        """Convert an amount to Indian Rupees.

        :param amount: How much to convert.
        :param currency: The currency it is in.
        """
        return {"inr": amount * 83.0, "currency": currency}
```

| Rule | |
|---|---|
| `class Tools` | Required at the top level. Each public method (sync or `async def`) is one tool, named after the method (at most 64 letters, digits, `_`). Methods starting with `_` are helpers and are not tools. `__init__` runs before every call. |
| Docstring | Required. The text before the first `:param` is the tool's description, which the model reads to choose the tool. Each `:param name:` line describes that argument. |
| Type hints | Make up the input schema: `str`, `int`, `float`, `bool`, `list[X]`, `dict`, `Literal[...]`, `Optional[X]` / `X \| None`, `Union[...]`. An argument without a hint is a string. A default value makes the argument optional. |
| Result | A `str` is returned as is; anything else is returned as JSON. `print()` output is not part of the result. |
| Imports | The modules the sandbox has: `asyncio`, `base64`, `binascii`, `bisect`, `collections`, `copy`, `csv`, `dataclasses`, `datetime`, `decimal`, `fnmatch`, `functools`, `hashlib`, `itertools`, `json`, `math`, `os` (restricted), `pathlib`, `posixpath`, `random`, `re`, `sys`, `time`, `tomllib`, `typing`, `unicodedata`. No pip packages. Any other import, and relative imports, are refused at registration. |
| Network | `await http_request(method, url, params=None, headers=None, json=None, data=None)` returns `{"status", "headers", "text", "json"}` (`json` is `None` when the body isn't JSON). It does not raise on 4xx/5xx: check `status`. It raises `PermissionError` when the egress guard refuses the address (not https, private or unknown host), `TimeoutError`, `ConnectionError` (also for a compressed response: bodies are requested uncompressed), or `ValueError` for a response over the cap. `Host`, `Accept-Encoding` and hop-by-hop headers the script sets are ignored. A method that calls it must be `async def`. At most `PYTHON_TOOL_MAX_HTTP_CALLS` (default 20) per call. |
| API keys | Never in the script. Register the server with `endpoint_url` and a key (§2); the platform adds it to the script's requests to that host. |
| Not supported | Class inheritance, `async with`, files, environment variables, subprocesses, sockets. Arguments injected by Open WebUI (`__user__`, `__event_emitter__` …) unless they have a default, Valves, and positional-only arguments. |

The script is at most 256 KB. Samples: [sample_tool.py](examples/python-tools/sample_tool.py) is a template that uses every rule above; [api_key_tools.py](examples/python-tools/api_key_tools.py) calls an API that needs a key.

## 2. Registering

In the UI: Tools > Register server, source type **Python script**; paste the script or load a `.py` file. Through the API, `POST /api/v1/tool-servers`:

```json
{"name": "in.acme.fx", "source_type": "custom_python", "python_code": "<script>"}
```

- `openapi_doc` is refused for `custom_python`; `python_code` is refused for the other types. `endpoint_url` is optional: the API the script calls, needed when the server has a key.
- The tools are read from the script's AST. The script is then loaded once in the sandbox to create `Tools()`, so nothing of it runs in the service. A script that doesn't parse, breaks a rule above, uses something the sandbox doesn't support, or fails to load is refused with 422 `INVALID_PYTHON_TOOL`, whose message says why. Nothing is stored.
- Each method becomes a `draft` tool with `side_effect` `write` (the script doesn't declare read-only).
- The server's detail shows `python_code` to its owner and ADMIN only, as `openapi_doc` is. `endpoint_url` is `null` unless it was given.
- Refresh re-reads the stored script. The scheduled drift check skips these servers because there is no upstream to drift.
- The script can't be changed after registration in this release; register a new server instead. Versioning the script is planned (AI4IDS-3973 §6).

### API keys

A script that calls an API needing a key is registered like an MCP or OpenAPI server with one:

```json
{"name": "in.acme.partner", "source_type": "custom_python", "python_code": "<script>",
 "endpoint_url": "https://api.partner.example", "auth_header": "Authorization", "auth_scheme": "Bearer", "api_key": "<key>"}
```

- The key is stored encrypted per institution, as for other servers: `PUT /tool-servers/{id}/credential` sets or rotates it, `share_key` and the ADMIN default key work the same, and a call without a key is `TOOL_CREDENTIAL_MISSING` before the script runs.
- On each call the gateway adds `auth_header` (written per `auth_scheme`) to the script's `http_request` calls whose scheme, host and port match `endpoint_url`. It replaces a header of the same name the script set. Requests to any other host go without it, and a redirect that leaves the host drops it.
- The script never sees the key: it isn't passed into the sandbox. So a script, including the owner's script on a public server, can't send another institution's key to a host of its choosing.
- A key without `endpoint_url` is refused (422). APIs that take the key in the query string aren't covered; send it in a header.

## 3. Running

Every call (a review test or an agent's call) goes through the tool gateway like any other tool: arguments are checked against the input schema, the output against the output schema, and the content is cut to `max_output_bytes`. The gateway sends the call to the **Python tool runner**, which runs the method in [Monty](https://github.com/pydantic/monty) (`pydantic-monty`, MIT), a Python interpreter written in Rust, as Open WebUI's Tool Sandbox does.

Two layers keep a script away from the platform:

1. **Monty** (`app/python_runner/sandbox.py`). The script runs in a `monty` worker process, a fresh one for every call, which starts with an empty environment. It has no file system, environment variables, subprocesses or sockets: `open('/proc/1/environ')` is refused, `os.environ` isn't available, and `subprocess`, `socket` and `__import__` don't exist. Its only network access is `http_request`.
2. **The runner** (`app/python_runner/`), a separate deployment that holds none of harness's secrets and is reached only by harness. A script that escaped Monty would find no database password, internal token, encryption key or route to platform services.

Harness never runs a script: its process doesn't import Monty, and when the runner is unset or unreachable nothing falls back to running locally.

- `http_request` is sent by the runner through the same egress guard as harness's tool calls (allow list, private-address block, pinned DNS, redirect checks), with each response capped at `UPSTREAM_MAX_RESPONSE_BYTES`.
- Limits: heap `PYTHON_TOOL_MEMORY_MB` (default 256), recursion depth, and the tool's `timeout_ms`; past the timeout the call is `UPSTREAM_TIMEOUT`.
- At most `PYTHON_TOOL_MAX_WORKERS` (default 4) calls run at once per runner pod; more wait for a worker, for up to the tool's timeout; a call still waiting then did not run: it is `TOOL_RUNNER_UNAVAILABLE` and not billed. The tool's timeout for the run itself starts once it has a worker.

| Outcome | Response |
|---|---|
| The method returns | `ok`, the result as content |
| It raises | `UPSTREAM_ERROR`, the exception with the script's traceback (`tool.py`, line numbers) |
| Too slow | `UPSTREAM_TIMEOUT` |
| Out of memory | `UPSTREAM_ERROR`, `MemoryError` |
| `http_request` refused by the egress guard | a `PermissionError` in the script; unhandled, `UPSTREAM_ERROR` |
| More `http_request` calls than allowed | `UPSTREAM_ERROR` |
| Output over `UPSTREAM_MAX_RESPONSE_BYTES` | `UPSTREAM_ERROR` |
| The runner is unreachable or answers with an error | `TOOL_RUNNER_UNAVAILABLE`, "The Python tool runner is unavailable."; not billed |
| `PYTHON_RUNNER_URL` is unset | `TOOL_MISCONFIGURED`; registering a `custom_python` server is 503 |

What a script can do is what Monty implements, with the network only through `http_request`. The price is a subset of Python: no packages, and the gaps in the Not supported row above.

## 4. Deploying the runner

The runner is its own image, built from the repository root with `docker build -f services/harness-service/Dockerfile.runner .`, and its own deployment (port 8097). The image holds only the modules the runner imports and the packages they need: no harness routes, registry, runtime, database, Redis or Kafka code. Its entrypoint is `python runner_main.py`. Each image has its own ignore file (`Dockerfile.dockerignore`, `Dockerfile.runner.dockerignore`), so neither build context carries a local `.env` or virtualenv; Docker reads these files only with BuildKit, the default builder since Docker 23. Its settings are in `services/harness-service/runner.env.template`; it reads the environment only, never a `.env` file.

| | Harness | Runner |
|---|---|---|
| Settings | `PYTHON_RUNNER_URL` (the runner's service URL), `PYTHON_RUNNER_TOKEN` | `PYTHON_RUNNER_TOKEN` (the same value, at least 32 characters), `PYTHON_TOOL_*`, `EGRESS_*`, `UPSTREAM_MAX_RESPONSE_BYTES` |
| Secrets | as today | only `PYTHON_RUNNER_TOKEN`: none of `POSTGRES_*`, `REDIS_*`, `INTERNAL_SERVICE_TOKEN`, `SERVICE_CREDENTIALS_ENCRYPTION_KEY` |
| Network | | ingress from harness pods only (port 8097); egress to DNS and the egress proxy only |
| Kubernetes | | `automountServiceAccountToken: false`, non-root |

`EGRESS_*` follow harness's startup rules: outside a local environment the runner refuses to start without `EGRESS_PROXY_URL` (or `EGRESS_PROXY_REQUIRED=false` with `EGRESS_DENY_CIDRS`), and `EGRESS_ALLOW_HOSTS` entries need a port.

API (`Authorization: Bearer <PYTHON_RUNNER_TOKEN>` on `/v1`): `POST /v1/call` runs one method, `POST /v1/check` loads the script and creates `Tools()` (registration and refresh), `GET /health`. A script's own failure is a 200 with `ok: false`; any other status means the runner didn't run it.
