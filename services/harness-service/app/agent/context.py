"""What the nodes need for one run, passed to the graph as its context."""

from dataclasses import dataclass
from typing import Any

from opentelemetry.context import Context

from app.agent.guards import Guard
from app.clients import Clients
from app.repositories.runs import RunStore


@dataclass
class RunContext:
    run_id: Any
    token: str
    store: RunStore
    clients: Clients
    guard: Guard
    root_context: Context
    trace_id: str
    # True while the run's input is still on the runs row; the first llm step clears it.
    input_pending: bool
