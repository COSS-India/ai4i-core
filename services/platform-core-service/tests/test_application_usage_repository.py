"""Unit tests for ApplicationUsageRepository."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.repositories.pay_per_use.application_usage_repository import (
    ApplicationUsageRepository,
)
from app.utils.usage_period import resolve_period


def _make_db(rows: list[SimpleNamespace]) -> AsyncMock:
    db = AsyncMock()
    result = SimpleNamespace(all=lambda: rows)
    db.execute = AsyncMock(return_value=result)
    return db


class TestGetSpendByApiKeyIds:
    @pytest.mark.asyncio
    async def test_empty_ids_short_circuits_without_querying(self):
        db = _make_db([])
        repo = ApplicationUsageRepository(db)

        result = await repo.get_spend_by_api_key_ids([])

        assert result == {}
        db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_maps_rows_to_spend_by_key_id(self):
        rows = [
            SimpleNamespace(api_key_id=1, api_key_budget_used=Decimal("70000.00")),
            SimpleNamespace(api_key_id=2, api_key_budget_used=Decimal("30000.00")),
        ]
        db = _make_db(rows)
        repo = ApplicationUsageRepository(db)

        result = await repo.get_spend_by_api_key_ids([1, 2, 3])

        assert result == {1: Decimal("70000.00"), 2: Decimal("30000.00")}

    @pytest.mark.asyncio
    async def test_null_budget_used_defaults_to_zero(self):
        rows = [SimpleNamespace(api_key_id=1, api_key_budget_used=None)]
        db = _make_db(rows)
        repo = ApplicationUsageRepository(db)

        result = await repo.get_spend_by_api_key_ids([1])

        assert result == {1: Decimal("0")}

    @pytest.mark.asyncio
    async def test_key_with_no_row_is_simply_absent(self):
        db = _make_db([])
        repo = ApplicationUsageRepository(db)

        result = await repo.get_spend_by_api_key_ids([99])

        assert result == {}


def _sql(stmt) -> str:
    from sqlalchemy.dialects import postgresql
    return str(stmt.compile(dialect=postgresql.dialect()))


class TestGetSpendByBucket:
    _NOW = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)

    @pytest.mark.asyncio
    async def test_empty_ids_short_circuits_without_querying(self):
        db = _make_db([])
        period = resolve_period("today", None, None, now=self._NOW)
        assert await ApplicationUsageRepository(db).get_spend_by_bucket(period, [], "hour") == ({}, {})
        db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_hourly_reads_usage_events_even_for_yesterday(self):
        db = _make_db([SimpleNamespace(bucket=3, spend=Decimal("1.5"), keys=2)])
        period = resolve_period("yesterday", None, None, now=self._NOW)
        result = await ApplicationUsageRepository(db).get_spend_by_bucket(period, [31], "hour")

        assert result == ({3: (Decimal("1.5"), 2)}, {})
        sql = _sql(db.execute.await_args.args[0])
        assert "usage_events" in sql and "daily_usage" not in sql
        assert "floor(EXTRACT(epoch FROM usage_events.occurred_at -" in sql
        assert "count(DISTINCT anon_1.api_key_id) FILTER (WHERE anon_1.cost >" in sql

    @pytest.mark.asyncio
    async def test_week_counts_keys_once_across_rollup_and_today(self):
        db = _make_db([])
        period = resolve_period("custom", "2026-11-01", "2026-12-08", now=self._NOW, include_today=True)
        await ApplicationUsageRepository(db).get_spend_by_bucket(period, [31], "week")

        buckets_sql, days_sql = (_sql(c.args[0]) for c in db.execute.await_args_list)
        # One query over both sources, so a key in both is counted once per week.
        assert "UNION ALL" in buckets_sql and "daily_usage" in buckets_sql and "usage_events" in buckets_sql
        assert "anon_1.slot / %(slot_1)s" in buckets_sql
        assert "GROUP BY anon_1.slot" in days_sql

    @pytest.mark.asyncio
    async def test_day_needs_no_separate_day_sums(self):
        db = _make_db([])
        period = resolve_period("last_7_days", None, None, now=self._NOW, include_today=True)
        await ApplicationUsageRepository(db).get_spend_by_bucket(period, [31], "day")
        assert db.execute.await_count == 1
