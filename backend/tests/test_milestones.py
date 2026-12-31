"""Streak milestones: detection, countdown, and firing exactly once (SB-479)."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from backend.milestones import (
    LADDERS,
    all_milestones,
    celebrate_new_milestones,
    next_milestones,
)
from backend.routes import stats
from fastapi import HTTPException

MILE_KM = 1 / 0.621371
TODAY = date(2026, 12, 31)


def _streak(days: int, miles: float, end: date = TODAY) -> dict[date, float]:
    start = end - timedelta(days=days - 1)
    return {start + timedelta(days=i): miles * MILE_KM for i in range(days)}


class _FakeTable:
    """MilestonesRepository.record with the table's unique key."""

    def __init__(self) -> None:
        self.keys: set[tuple[Any, ...]] = set()

    def record(self, user_id: UUID, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        created = []
        for row in rows:
            key = (user_id, row["streak_start"], row["axis"], row["threshold"])
            if key not in self.keys:
                self.keys.add(key)
                created.append(row)
        return created


def _celebrate(table: _FakeTable, user_id: UUID, km: dict[date, float], today: date) -> list[Any]:
    runs = MagicMock()
    runs.get_km_by_day.return_value = km
    return celebrate_new_milestones(user_id, runs, table, today)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "reached", "upcoming"),
    [
        (99, [], 100),
        (100, [100], 250),
        (500, [100, 250, 500], 1000),
        (2500, [100, 250, 500, 1000, 2000], 3000),
    ],
)
def test_day_ladder(value: int, reached: list[int], upcoming: int) -> None:
    assert LADDERS["days"].reached(value) == reached
    assert LADDERS["days"].next_after(value) == upcoming


def test_history_dates_each_milestone_on_the_day_it_landed() -> None:
    km = _streak(260, 5.0)
    start = min(km)
    found = {(m.axis, m.threshold): m.reached_on for m in all_milestones(km, TODAY)}
    assert found == {
        ("days", 100): start + timedelta(days=99),
        ("miles", 1000): start + timedelta(days=199),
        ("days", 250): start + timedelta(days=249),
    }


def test_one_day_can_cross_two_mileage_marks() -> None:
    found = all_milestones({TODAY: 2001 * MILE_KM}, TODAY)
    assert [m.threshold for m in found] == [1000, 2000]


def test_miles_do_not_carry_across_a_broken_streak() -> None:
    km = _streak(150, 5.0) | _streak(150, 5.0, end=TODAY - timedelta(days=151))
    found = all_milestones(km, TODAY)
    assert [m.axis for m in found] == ["days", "days"]  # day 100, twice; never 1,000 mi
    assert found[0].streak_start != found[1].streak_start


def test_next_counts_down_on_both_axes() -> None:
    result = next_milestones(_streak(240, 4.0), TODAY)
    assert result is not None
    assert result["days"]["threshold"] == 250
    assert result["days"]["remaining"] == 10
    assert result["days"]["projected_on"] == (TODAY + timedelta(days=10)).isoformat()
    assert result["miles"]["threshold"] == 1000
    assert result["miles"]["remaining"] == pytest.approx(40.0)
    assert result["miles"]["projected_on"] == (TODAY + timedelta(days=10)).isoformat()


def test_next_is_none_without_a_live_streak() -> None:
    assert next_milestones(_streak(50, 3.0, end=TODAY - timedelta(days=5)), TODAY) is None
    assert next_milestones({}, TODAY) is None


def test_crossing_sync_celebrates_once_and_resync_does_not() -> None:
    table, user = _FakeTable(), uuid4()
    before = _streak(99, 3.0, end=TODAY - timedelta(days=1))
    assert _celebrate(table, user, before, TODAY) == []

    after = before | {TODAY: 3.0 * MILE_KM}
    fired = _celebrate(table, user, after, TODAY)
    assert [(m["axis"], m["threshold"]) for m in fired] == [("days", 100)]
    assert _celebrate(table, user, after, TODAY) == []


def test_old_milestones_are_history_only() -> None:
    table = _FakeTable()
    assert _celebrate(table, uuid4(), _streak(130, 3.0), TODAY) == []
    assert table.keys == set()


def test_endpoint_returns_next_unseen_and_newest_first_history() -> None:
    unseen = [{"id": "m1", "axis": "days", "threshold": 250}]
    runs, repo = MagicMock(), MagicMock()
    runs.get_km_by_day.return_value = _streak(255, 5.0)
    repo.list_unseen.return_value = unseen
    with (
        patch.object(stats, "get_supabase_client"),
        patch.object(stats, "RunsRepository", return_value=runs),
        patch.object(stats, "MilestonesRepository", return_value=repo),
        patch.object(stats, "_today_local", return_value=TODAY),
        patch("backend.cache.get_redis", AsyncMock(return_value=None)),
    ):
        result = asyncio.run(stats.get_milestones(user_id=uuid4()))
    assert result["unseen"] == unseen
    assert [m["threshold"] for m in result["history"]] == [250, 1000, 100]
    assert result["next"]["days"]["threshold"] == 500


@pytest.mark.parametrize("owned", [True, False])
def test_mark_seen_is_404_for_someone_elses(owned: bool) -> None:
    repo, invalidate = MagicMock(), AsyncMock()
    repo.mark_seen.return_value = owned
    with (
        patch.object(stats, "get_supabase_client"),
        patch.object(stats, "MilestonesRepository", return_value=repo),
        patch.object(stats, "invalidate_user", invalidate),
    ):
        call = stats.mark_milestone_seen(milestone_id=uuid4(), user_id=uuid4())
        if owned:
            asyncio.run(call)
            invalidate.assert_awaited_once()
        else:
            with pytest.raises(HTTPException) as exc:
                asyncio.run(call)
            assert exc.value.status_code == 404
