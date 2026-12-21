"""How a failed LLM or tool-gateway request ends the run."""

from typing import NoReturn

from app.agent.context import RunContext
from app.clients import HTTPFailure
from app.core import errors
from app.core.errors import RunTerminated


async def end_run_for(ctx: RunContext, failure: HTTPFailure, what: str) -> NoReturn:
    """The run ends with the status its failure explains."""
    if failure.status_code in (401, 403):
        # Cancellation or suspension revoke the run token; those end the run with their own status.
        await ctx.guard.explain_auth_failure()
    if failure.code == errors.BUDGET_EXHAUSTED:
        raise RunTerminated("failed", errors.BUDGET_EXHAUSTED, "Budget exhausted.")
    if failure.code == errors.QUOTA_EXCEEDED:
        raise RunTerminated("failed", errors.QUOTA_EXCEEDED, "Quota exceeded.")
    raise RunTerminated("failed", errors.UPSTREAM_ERROR, f"{what} failed: {failure}")
