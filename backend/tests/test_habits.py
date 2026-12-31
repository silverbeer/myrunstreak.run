"""Habit rules: reading logs from words, and streaks (SB-385)."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest
from backend.habits import habit_streak, log_habit, match_habit, parse_log

TODAY = date(2026, 12, 31)


@pytest.mark.parametrize(
    ("text", "logs"),
    [
        ("30 pushups", [("pushups", 30)]),
        ("did 20 push ups", [("pushups", 20)]),
        ("Push-ups: 15", [("pushups", 15)]),
        ("walked the dogs", [("dog_walk", 1)]),
        ("went and walked the dogs", [("dog_walk", 1)]),
        ("2 dog walks", [("dog_walk", 2)]),
        ("walked the dogs 2 miles", [("dog_walk", 1)]),
        ("walked the dogs at 7", [("dog_walk", 1)]),
        ("water", [("water", 1)]),
        ("water 3", [("water", 3)]),
        ("2 waters", [("water", 2)]),
        ("3 glasses of water", [("water", 3)]),
        ("30 pushups and 2 waters", [("pushups", 30), ("water", 2)]),
        ("30 pushups 2 waters, dogs", [("pushups", 30), ("water", 2), ("dog_walk", 1)]),
        ("water 30 pushups", [("water", 1), ("pushups", 30)]),
        ("didn't walk the dogs", []),
        ("no water today", []),
        ("did I walk the dogs?", []),
        ("hello", []),
        ("underwater", []),
    ],
)
def test_parse_log(text: str, logs: list[tuple[str, int]]) -> None:
    parsed = parse_log(text)
    assert list(parsed.logs) == logs
    assert parsed.needs_amount is None and parsed.too_many is None


@pytest.mark.parametrize("text", ["pushups", "did my push-ups", "1,000 pushups", "1.5 pushups"])
def test_pushups_need_a_plain_number(text: str) -> None:
    parsed = parse_log(text)
    assert parsed.needs_amount == "pushups" and not parsed.logs


@pytest.mark.parametrize("text", ["5000 pushups", "0 pushups", "99 waters"])
def test_implausible_amounts_log_nothing(text: str) -> None:
    parsed = parse_log(text)
    assert parsed.too_many and not parsed.logs


def test_match_habit() -> None:
    assert match_habit("push ups") == "pushups"
    assert match_habit("dogs") == "dog_walk"
    assert match_habit("yoga") is None


@pytest.mark.parametrize(("key", "amount"), [("yoga", 1), ("water", 0), ("water", 31)])
def test_log_habit_rejects_bad_input(key: str, amount: int) -> None:
    supabase = MagicMock()
    with pytest.raises(ValueError):
        log_habit(supabase, MagicMock(), key, amount, TODAY, "telegram", "x")
    supabase.table.assert_not_called()


def _totals(*days_ago: int, amount: float = 25) -> dict[date, float]:
    return {TODAY - timedelta(days=n): amount for n in days_ago}


@pytest.mark.parametrize(
    ("days_ago", "expected"),
    [
        ((0, 1, 2), 3),
        ((1, 2, 3), 3),  # today unfinished is not a miss
        ((2, 3), 2),  # yesterday missed: the one allowed rest
        ((3, 4), 0),  # two missed days break it
        ((0, 2, 4), 3),
        ((), 0),
    ],
)
def test_habit_streak_allows_one_missed_day(days_ago: tuple[int, ...], expected: int) -> None:
    assert habit_streak(_totals(*days_ago), 25, 1, TODAY) == expected


def test_a_day_below_target_does_not_count() -> None:
    assert habit_streak(_totals(0, 1, 2, amount=10), 25, 1, TODAY) == 0
