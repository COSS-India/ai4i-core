"""Budget Status classification and the configured Nearing Exhaustion threshold."""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.pay_per_use.budget_status import (
    DEFAULT_NEARING_EXHAUSTION_PCT,
    BudgetStatus,
    classify_budget,
    get_nearing_exhaustion_pct,
)


class TestClassifyBudget:
    @pytest.mark.parametrize("spent,limit,expected", [
        ("0", "100", BudgetStatus.WITHIN_LIMIT),
        ("79.99", "100", BudgetStatus.WITHIN_LIMIT),
        ("80", "100", BudgetStatus.NEARING_EXHAUSTION),
        ("99.99", "100", BudgetStatus.NEARING_EXHAUSTION),
        ("100", "100", BudgetStatus.EXHAUSTED),
        ("130", "100", BudgetStatus.EXHAUSTED),
    ])
    def test_status_follows_threshold(self, spent, limit, expected):
        assert classify_budget(Decimal(spent), Decimal(limit), 80) is expected

    def test_a_different_threshold_moves_the_boundary(self):
        assert classify_budget(Decimal(75), Decimal(100), 80) is BudgetStatus.WITHIN_LIMIT
        assert classify_budget(Decimal(75), Decimal(100), 70) is BudgetStatus.NEARING_EXHAUSTION

    @pytest.mark.parametrize("spent", [Decimal(0), Decimal(5)])
    def test_no_budget_allocated(self, spent):
        assert classify_budget(spent, None, 80) is BudgetStatus.NO_BUDGET

    def test_zero_budget_with_nothing_spent_is_no_budget(self):
        assert classify_budget(Decimal(0), Decimal(0), 80) is BudgetStatus.NO_BUDGET

    def test_spend_against_a_zero_budget_is_exhausted(self):
        assert classify_budget(Decimal(1), Decimal(0), 80) is BudgetStatus.EXHAUSTED


def _session(data) -> MagicMock:
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = data
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
class TestGetNearingExhaustionPct:
    async def test_reads_configured_value(self):
        assert await get_nearing_exhaustion_pct(_session({"nearing_exhaustion_pct": 70})) == 70

    async def test_missing_row_falls_back_to_default(self, caplog):
        assert await get_nearing_exhaustion_pct(_session(None)) == DEFAULT_NEARING_EXHAUSTION_PCT
        assert "not found" in caplog.text

    @pytest.mark.parametrize("data", [{"nearing_exhaustion_pct": 150}, {"pct": 70}, [70]])
    async def test_invalid_row_falls_back_to_default(self, data, caplog):
        assert await get_nearing_exhaustion_pct(_session(data)) == DEFAULT_NEARING_EXHAUSTION_PCT
        assert "invalid data" in caplog.text
