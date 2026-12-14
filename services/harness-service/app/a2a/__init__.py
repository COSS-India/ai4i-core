"""A2A protocol endpoints for published agents (specs/agentic-framework/a2a.md)."""

import os

# Each A2A call is a run, traced by the runtime; the SDK's own spans would add traces
# with no tenant. Read by a2a-sdk at import, so set before any a2a module loads.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
