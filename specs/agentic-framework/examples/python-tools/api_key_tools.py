"""Sample custom Python tool: calls an API that needs an API key, without the key in the code.

Register it with the API's address and the key, like an MCP or OpenAPI server:

    POST /api/v1/tool-servers
    {
      "name": "in.acme.partner",
      "source_type": "custom_python",
      "python_code": "<this file>",
      "endpoint_url": "https://httpbin.org",      # the API the key is sent to
      "auth_header": "Authorization",
      "auth_scheme": "Bearer",                    # sent as "Bearer <key>"; omit to send the key as is
      "api_key": "<your key>"                     # stored encrypted, never returned
    }

In AI Switch: Tools > Register tool server > Custom tool (Python), then fill in
"API URL" and the API key section.

How the key is used:
  - The platform adds the header to every http_request this script makes to
    the endpoint_url host (here httpbin.org). The script never sees the key.
  - Requests to any other host go without it, and a redirect that leaves the
    host drops it, so a script can't send the key elsewhere.
  - Each institution using a shared server stores its own key
    (PUT /api/v1/tool-servers/{id}/credential); without one, the call fails
    with TOOL_CREDENTIAL_MISSING before the script runs.

httpbin.org/bearer answers 200 with the token it received, or 401 without one:
a stand-in for a partner API.
"""


class Tools:
    async def check_access(self) -> dict:
        """Check that the partner API accepts our institution's API key."""
        resp = await http_request("GET", "https://httpbin.org/bearer")
        if resp["status"] == 401:
            raise PermissionError("The partner API refused the key. Ask your admin to check the institution's API key.")
        if resp["status"] != 200:
            raise RuntimeError(f"The partner API answered {resp['status']}")
        return {"authenticated": resp["json"]["authenticated"]}
