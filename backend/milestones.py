"""Streak milestones: which round numbers a streak has hit, and what is next (SB-479).

The computation is pure: milestones are derived from daily distance, so history
is always complete and correct. Only the *celebration* is stored (see
``MilestonesRepository``), because "already celebrated" is the one fact that
cannot be recomputed.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from backend.goals import km_to_miles
from backend.streaks import Streak, compute_streaks
from src.shared.supabase_ops import MilestonesRepository, RunsRepository

logger = logging.getLogger(__name__)

Axis = Literal["days", "miles"]


@dataclass(frozen=True)
class Ladder:
    """Early one-off rungs, then one every ``step`` forever."""

    early: tuple[int, ...]
    step: int

    def reached(self, value: float) -> list[int]:
        """Every rung at or below ``value``, ascending."""
        repeating = range(self.step, math.floor(value) + 1, self.step)
        return sorted({r for r in self.early if r <= value} | set(repeating))

    def next_after(self, value: float) -> int:
        """The lowest rung strictly above ``value``."""
        repeating = (math.floor(value) // self.step + 1) * self.step
        return min([r for r in self.early if r > value] + [repeating])


# The rungs. Change these to change what gets celebrated.
LADDERS: dict[Axis, Ladder] = {
    "days": Ladder(early=(100, 250, 500), step=1000),
    "miles": Ladder(early=(), step=1000),
}

# Only a milestone reached this recently is celebrated. Older ones (first
# deploy, a backfill) appear in history without announcing themselves. Wide
# enough that a few failed syncs do not swallow a celebration.
CELEBRATE_WITHIN_DAYS = 14

# Window for the average that projects when the next mileage milestone lands.
PACE_WINDOW_DAYS = 90


@dataclass(frozen=True)
class Milestone:
    axis: Axis
    threshold: int
    reached_on: date
    streak_start: date

    def to_dict(self) -> dict[str, Any]:
        return {
            "axis": self.axis,
            "threshold": self.threshold,
            "reached_on": self.reached_on.isoformat(),
            "streak_start": self.streak_start.isoformat(),
        }


def _total_miles(km: float) -> float:
    """Miles with float drift removed, so 200 five-mile days is 1,000 and not
    999.9999999, which would land the milestone a day late."""
    return round(km_to_miles(km), 6)


def streak_milestones(streak: Streak, km_by_day: dict[date, float]) -> list[Milestone]:
    """Every milestone one streak reached, oldest first."""
    found = [
        Milestone("days", rung, streak.start_date + timedelta(days=rung - 1), streak.start_date)
        for rung in LADDERS["days"].reached(streak.length_days)
    ]

    total_km = 0.0
    next_rung = LADDERS["miles"].next_after(0)
    for offset in range(streak.length_days):
        day = streak.start_date + timedelta(days=offset)
        total_km += km_by_day.get(day, 0.0)
        miles = _total_miles(total_km)
        while miles >= next_rung:
            found.append(Milestone("miles", next_rung, day, streak.start_date))
            next_rung = LADDERS["miles"].next_after(next_rung)

    return sorted(found, key=lambda m: (m.reached_on, m.axis, m.threshold))


def all_milestones(km_by_day: dict[date, float], today: date) -> list[Milestone]:
    """Milestones across every streak, past and current, oldest first."""
    found = [m for s in compute_streaks(km_by_day, today) for m in streak_milestones(s, km_by_day)]
    return sorted(found, key=lambda m: (m.reached_on, m.axis, m.threshold))


def next_milestones(km_by_day: dict[date, float], today: date) -> dict[str, Any] | None:
    """Distance to the next milestone on each axis, or None with no live streak."""
    current = next((s for s in compute_streaks(km_by_day, today) if s.is_current), None)
    if current is None:
        return None

    streak_days = [
        current.start_date + timedelta(days=offset) for offset in range(current.length_days)
    ]
    miles = _total_miles(sum(km_by_day[d] for d in streak_days))
    recent = streak_days[-PACE_WINDOW_DAYS:]
    miles_per_day = km_to_miles(sum(km_by_day[d] for d in recent)) / len(recent)

    next_days = LADDERS["days"].next_after(current.length_days)
    next_miles = LADDERS["miles"].next_after(miles)
    miles_left = next_miles - miles
    miles_eta = (
        current.end_date + timedelta(days=math.ceil(round(miles_left / miles_per_day, 6)))
        if miles_per_day > 0
        else None
    )

    return {
        "days": {
            "threshold": next_days,
            "current": current.length_days,
            "remaining": next_days - current.length_days,
            "projected_on": (current.start_date + timedelta(days=next_days - 1)).isoformat(),
        },
        "miles": {
            "threshold": next_miles,
            "current": round(miles, 1),
            "remaining": round(miles_left, 1),
            "projected_on": miles_eta.isoformat() if miles_eta else None,
        },
    }


def celebrate_new_milestones(
    user_id: UUID,
    runs_repo: RunsRepository,
    milestones_repo: MilestonesRepository,
    today: date,
) -> list[dict[str, Any]]:
    """Record recently reached milestones; return only the newly recorded ones.

    The table's unique key decides what is new, so re-running a sync, or two
    syncs racing, still yields one celebration.
    """
    cutoff = today - timedelta(days=CELEBRATE_WITHIN_DAYS)
    recent = [
        m.to_dict()
        for m in all_milestones(runs_repo.get_km_by_day(user_id), today)
        if m.reached_on >= cutoff
    ]
    if not recent:
        return []
    created = milestones_repo.record(user_id, recent)
    for row in created:
        logger.info(f"Milestone for {user_id}: {row['threshold']} {row['axis']}")
    return created
