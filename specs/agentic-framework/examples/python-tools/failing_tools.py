"""Sample custom Python tool that fails on purpose, to show what callers see.

Register it and run "Test" on each tool (or call them from an agent):

  - divide_by_zero  -> UPSTREAM_ERROR with the script's traceback (tool.py, line numbers)
  - bad_input       -> UPSTREAM_ERROR with the ValueError message
  - flaky_service   -> ok: a third-party 503 turned into a clear answer
  - service_error   -> UPSTREAM_ERROR: the same 503, raised instead
  - too_slow        -> UPSTREAM_TIMEOUT once the tool's timeout_ms passes
  - blocked_address -> UPSTREAM_ERROR: the egress guard refuses private addresses

http_request does not raise on 4xx or 5xx: check resp["status"] yourself.
It raises PermissionError when the address is refused (private, non-https,
unknown host), TimeoutError, ConnectionError, or ValueError when the
response is too large.
"""


class Tools:
    def divide_by_zero(self, number: int) -> float:
        """Divide a number by zero (always fails).

        :param number: Any number.
        """
        return number / 0

    def bad_input(self, age: int) -> str:
        """Reject an age below zero.

        :param age: An age in years.
        """
        if age < 0:
            raise ValueError(f"age must be 0 or more, got {age}")
        return f"{age} years"

    async def flaky_service(self) -> str:
        """Call a service that is down and say so clearly."""
        resp = await http_request("GET", "https://httpbin.org/status/503")
        if resp["status"] >= 500:
            return f"The service is unavailable right now (HTTP {resp['status']}). Try again later."
        return "The service is up."

    async def service_error(self) -> str:
        """Call a service that is down and fail."""
        resp = await http_request("GET", "https://httpbin.org/status/503")
        if resp["status"] != 200:
            raise RuntimeError(f"The service answered HTTP {resp['status']}")
        return "ok"

    async def too_slow(self) -> str:
        """Wait on a slow service (fails when the tool's timeout is under 10 s)."""
        await http_request("GET", "https://httpbin.org/delay/10")
        return "finished"

    async def blocked_address(self) -> str:
        """Try to reach the cloud metadata address (always refused)."""
        await http_request("GET", "https://169.254.169.254/latest/meta-data")
        return "reached"
