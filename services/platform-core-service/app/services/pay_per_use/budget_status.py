"""Budget Status: one classification for institutions, applications and API keys.

The Nearing Exhaustion threshold is the `budget-status` config row
(`{"nearing_exhaustion_pct": 80}`), editable through PUT /config/{id}. It is
read on every call, so a change applies from the next data refresh.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.config_management.config import Config

logger = logging.getLogger(__name__)

BUDGET_STATUS_CONFIG_TYPE = "budget-status"
DEFAULT_NEARING_EXHAUSTION_PCT = 80


class BudgetStatusConfigData(BaseModel):
    """`data` of the `budget-status` config row."""

    model_config = ConfigDict(extra="forbid")

    nearing_exhaustion_pct: StrictInt = Field(ge=1, le=99)


class BudgetStatus(str, Enum):
    NO_BUDGET = "NO_BUDGET"
    WITHIN_LIMIT = "WITHIN_LIMIT"
    NEARING_EXHAUSTION = "NEARING_EXHAUSTION"
    EXHAUSTED = "EXHAUSTED"


def classify_budget(spent: Decimal, limit: Optional[Decimal], nearing_pct: int) -> BudgetStatus:
    """Spend against a limit → status. No limit is No Budget; a zero limit is
    No Budget until something is spent against it, then Exhausted."""
    if limit is None:
        return BudgetStatus.NO_BUDGET
    if limit <= 0:
        return BudgetStatus.EXHAUSTED if spent > 0 else BudgetStatus.NO_BUDGET
    if spent >= limit:
        return BudgetStatus.EXHAUSTED
    if spent * 100 >= limit * nearing_pct:
        return BudgetStatus.NEARING_EXHAUSTION
    return BudgetStatus.WITHIN_LIMIT


async def get_nearing_exhaustion_pct(session: AsyncSession) -> int:
    """The configured threshold; the default when the row is missing or invalid."""
    data = (
        await session.execute(select(Config.data).where(Config.type == BUDGET_STATUS_CONFIG_TYPE))
    ).scalar_one_or_none()
    if data is None:
        logger.warning(
            "Config '%s' not found; using the default Nearing Exhaustion threshold %d%%",
            BUDGET_STATUS_CONFIG_TYPE, DEFAULT_NEARING_EXHAUSTION_PCT,
        )
        return DEFAULT_NEARING_EXHAUSTION_PCT
    try:
        return BudgetStatusConfigData.model_validate(data).nearing_exhaustion_pct
    except PydanticValidationError:
        logger.warning(
            "Config '%s' has invalid data %r; using the default Nearing Exhaustion threshold %d%%",
            BUDGET_STATUS_CONFIG_TYPE, data, DEFAULT_NEARING_EXHAUSTION_PCT,
        )
        return DEFAULT_NEARING_EXHAUSTION_PCT
