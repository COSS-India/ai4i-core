# Custom Python tools

An institution can register tools by uploading a Python script instead of hosting an MCP or OpenAPI server. The script becomes a tool server with `source_type` `custom_python`. Its tools then follow the same registry flow as any other tool: draft, test, review, publish, bind to agents and share.

## 1. Writing a script

The format is Open WebUI's tool format ([Open WebUI: Tools](https://docs.openwebui.com/reference/plugins/tools/)), so an Open WebUI tool usually ports as is.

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
| Imports | The standard library, plus the installed packages in `PYTHON_TOOL_ALLOWED_PACKAGES` (default `httpx,pydantic`). Nothing is installed at runtime. Relative imports are refused. |
| Not supported | Arguments injected by Open WebUI (`__user__`, `__event_emitter__` …) unless they have a default, Valves, and positional-only arguments. |

The script is at most 256 KB. Samples: [examples/python-tools](examples/python-tools/); [sample_tool.py](examples/python-tools/sample_tool.py) is a template that uses every rule above.

## 2. Registering

`POST /api/v1/tool-servers`:

```json
{"name": "in.acme.fx", "source_type": "custom_python", "python_code": "<script>"}
```

- `endpoint_url`, `openapi_doc`, `auth_header` and `api_key` are refused for `custom_python`; `python_code` is refused for the other types.
- The tools are read from the script's AST, so registering runs no tool code. The script is then loaded once in the isolated process to create `Tools()`. A script that doesn't parse, breaks a rule above, or fails to load is refused with 422 `INVALID_PYTHON_TOOL`, whose message says why. Nothing is stored.
- Each method becomes a tool with a `draft` version 1 and `side_effect` `write` (the script doesn't declare read-only).
- The server's detail shows `python_code` to its owner and ADMIN only, as `openapi_doc` is. `endpoint_url` is `null`.
- Refresh re-reads the stored script. The scheduled drift check skips these servers because there is no upstream to drift.
- The script can't be changed after registration in this release; register a new server instead. Versioning the script per tool version is planned (AI4IDS-3973 §6).

## 3. Running

Every call (a review test or an agent's call) goes through the tool gateway like any other tool: arguments are checked against the input schema, the output against the output schema, and the content is cut to `max_output_bytes`. The gateway runs the method in a new child process (`app/gateway/services/python_tools/runner.py`):

- `python -I` in a fresh temporary directory, with an empty environment, so none of the service's secrets reach it. `HTTP(S)_PROXY` is set to `EGRESS_PROXY_URL` when one is configured.
- OS limits: address space `PYTHON_TOOL_MEMORY_MB` (default 512), CPU time, open files and file size. The process group is killed when the call ends.
- The tool version's `timeout_ms` applies; past it the call is `UPSTREAM_TIMEOUT`.

| Outcome | Response |
|---|---|
| The method returns | `ok`, the result as content |
| It raises | `UPSTREAM_ERROR`, the exception with the script's traceback (`tool.py`, line numbers) |
| Too slow | `UPSTREAM_TIMEOUT` |
| Out of memory | `UPSTREAM_ERROR`, `MemoryError` |
| Output over `UPSTREAM_MAX_RESPONSE_BYTES` | `UPSTREAM_ERROR` |

The child process isolates the service from the script: its secrets, memory and event loop. It is not a full sandbox. The script runs as the service's user, can open network connections (directly, if a client ignores the proxy variables) and can read files that user can read. Running it in a container with no network and a read-only root is the next step before fully untrusted code.
