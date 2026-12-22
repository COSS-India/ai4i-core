"""Pre-call guards (design §6.3 steps 4 and 7).

Checked before every LLM call and every tool call: cancellation, wall clock,
agent status (re-resolved at most every AGENT_STATUS_REFRESH_S), then the
per-kind limits. Limit checks are synchronous so a caller can check and
increment a counter with no await in between (parallel tool tasks share
one event loop).
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from app.clients import Clients, ResolvedAgent
from app.core import errors
from app.core.errors import LeaseLost, RunCancelled, RunTerminated, TransientError
from app.repositories.runs import RunStore, Totals

logger = logging.getLogger(__name__)


@dataclass
class GuardState:
    run_id: object
    tenant_id: int
    agent: ResolvedAgent
    limits: dict
    deadline: datetime
    totals: Totals = field(default_factory=Totals)
    call_counts: dict = field(default_factory=dict)
    agent_checked_at: float = 0.0
    lease_lost: bool = False


def check_llm_limits(state: GuardState) -> None:
    limits, totals = state.limits, state.totals
    if totals.steps >= limits["max_steps"]:
        raise RunTerminated("failed", errors.LIMIT_MAX_STEPS, f"Run reached max_steps={limits['max_steps']}.")
    if totals.input_tokens >= limits["max_input_tokens"] or totals.output_tokens >= limits["max_output_tokens"]:
        raise RunTerminated(
            "failed",
            errors.LIMIT_TOKENS,
            f"Run reached its token limit (input {totals.input_tokens}/{limits['max_input_tokens']}, "
            f"output {totals.output_tokens}/{limits['max_output_tokens']}).",
        )


def check_tool_limits(state: GuardState) -> None:
    if state.totals.tool_calls >= state.limits["max_tool_calls"]:
        raise RunTerminated(
            "failed", errors.LIMIT_MAX_TOOL_CALLS, f"Run reached max_tool_calls={state.limits['max_tool_calls']}."
        )


def repeat_blocked(state: GuardState, key: tuple[str, str]) -> bool:
    """An identical call (exposed_name, args_hash) runs at most 1 + max_same_call_repeats times."""
    return state.call_counts.get(key, 0) > state.limits["max_same_call_repeats"]


def check_wall_clock(state: GuardState, now: datetime) -> None:
    if now >= state.deadline:
        raise RunTerminated("expired", errors.RUN_EXPIRED, "Run exceeded max_wall_clock_s.")


def check_agent(agent: Optional[ResolvedAgent]) -> None:
    if agent is None:
        raise RunTerminated(
            "failed", errors.AGENT_NOT_FOUND, "Agent no longer exists or is no longer shared with this tenant."
        )
    if agent.status != "active":
        raise RunTerminated("failed", errors.AGENT_SUSPENDED, f"Agent status is {agent.status}.")


def unavailable_tools_message(agent: ResolvedAgent) -> str:
    return f"Agent '{agent.name}' can't run: tool {'; '.join(agent.unavailable_tools)}."


class Guard:
    def __init__(
        self,
        state: GuardState,
        store: RunStore,
        clients: Clients,
        refresh_s: float,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.state = state
        self.store = store
        self.clients = clients
        self.refresh_s = refresh_s
        self.clock = clock
        self.now = now

    async def check_run(self) -> None:
        """Lease, cancellation, wall clock and agent status."""
        if self.state.lease_lost:
            raise LeaseLost()
        status = await self.store.run_status(self.state.run_id)
        if status == "cancelled":
            raise RunCancelled()
        if status != "running":
            raise LeaseLost()
        check_wall_clock(self.state, self.now())
        await self.refresh_agent()

    async def refresh_agent(self, force: bool = False) -> None:
        if not force and self.clock() - self.state.agent_checked_at < self.refresh_s:
            return
        agent = self.state.agent
        try:
            resolved = await self.clients.resolve_agent(agent.agent_id, self.state.tenant_id, agent.version)
        except TransientError as exc:
            logger.warning("Agent status refresh skipped for run %s: %s", self.state.run_id, exc)
            return
        self.state.agent_checked_at = self.clock()
        check_agent(resolved)

    async def before_llm(self) -> None:
        await self.check_run()
        check_llm_limits(self.state)

    async def explain_auth_failure(self) -> None:
        """A 401/403 on the run token: cancellation or suspension explains it, otherwise the caller fails the run."""
        await self.check_run()
        await self.refresh_agent(force=True)
