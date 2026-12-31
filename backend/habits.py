"""Daily habits: what is done today, and logging it from words (SB-385).

Knows nothing about Telegram or Slack. A chat channel renders a ``Checklist``
and calls these functions; every rule about habits lives here.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from backend.goals import km_to_miles
from backend.metrics_progress import current_streak
from backend.milestones import LADDERS
from src.shared.supabase_ops import HabitsRepository, MetricEntriesRepository, RunsRepository
from supabase import Client

LOCAL_TZ = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class HabitKind:
    """How a habit is named, spotted in text, and logged."""

    label: str
    emoji: str
    singular: str
    plural: str
    pattern: str
    quick_adds: tuple[int, ...]
    max_per_log: int
    default_amount: int | None  # None: a number is required
    starting_target: int

    def amount(self, n: float) -> str:
        return f"{n:g} {self.singular if n == 1 else self.plural}"


KINDS: dict[str, HabitKind] = {
    "pushups": HabitKind(
        label="Push-ups",
        emoji="💪",
        singular="push-up",
        plural="push-ups",
        pattern=r"push[\s-]?ups?",
        quick_adds=(10, 25),
        max_per_log=1000,
        default_amount=None,
        starting_target=25,
    ),
    "dog_walk": HabitKind(
        label="Dog walk",
        emoji="🐕",
        singular="dog walk",
        plural="dog walks",
        pattern=r"walk(?:ed|ing)?\s+(?:the\s+|my\s+)?dogs?|dogs?\s+walk(?:s|ed)?|dogs?",
        quick_adds=(1,),
        max_per_log=10,
        default_amount=1,
        starting_target=1,
    ),
    "water": HabitKind(
        label="Water",
        emoji="💧",
        singular="glass of water",
        plural="glasses of water",
        pattern=r"(?:(?:glass(?:es)?|cups?)\s+(?:of\s+)?)?waters?",
        quick_adds=(1,),
        max_per_log=30,
        default_amount=1,
        starting_target=8,
    ),
}


@dataclass(frozen=True)
class HabitItem:
    key: str
    total: float
    target: float
    streak: int

    @property
    def done(self) -> bool:
        return self.total >= self.target


@dataclass(frozen=True)
class Checklist:
    day: date
    streak_day: int  # the run-streak day that ``day`` is, or would be
    run_miles: float | None  # None until a run is synced
    items: tuple[HabitItem, ...]
    milestone: str | None

    @property
    def all_done(self) -> bool:
        return self.run_miles is not None and all(i.done for i in self.items)


def today_local() -> date:
    return datetime.now(LOCAL_TZ).date()


def habit_streak(totals: dict[date, float], target: float, rest_budget: int, day: date) -> int:
    """Days the target was met, in the chain that reaches ``day``.

    ``day`` itself is not a miss until it is over, so an unfinished day shows
    the chain as it stood last night.
    """
    met = {d for d, total in totals.items() if total >= target}
    return current_streak(met, day if day in met else day - timedelta(days=1), rest_budget)


def build_checklist(supabase: Client, user_id: UUID, day: date) -> Checklist:
    habits_repo = HabitsRepository(supabase)
    habits = [h for h in habits_repo.list_active(user_id) if h["metric_key"] in KINDS]
    totals = habits_repo.daily_totals(user_id, [h["metric_key"] for h in habits], day)
    items = tuple(
        HabitItem(
            key=h["metric_key"],
            total=totals[h["metric_key"]].get(day, 0.0),
            target=float(h["target"]),
            streak=habit_streak(
                totals[h["metric_key"]], float(h["target"]), int(h["rest_budget"]), day
            ),
        )
        for h in habits
    )

    runs = MetricEntriesRepository(supabase).list(
        user_id, metric_key="running_distance", date_from=day, date_to=day
    )
    run_miles = km_to_miles(sum(float(r["value"]) for r in runs)) if runs else None

    stats = RunsRepository(supabase).get_user_running_stats(user_id) or {}
    start, last = stats.get("current_streak_start"), stats.get("last_run_date")
    streak_day, alive = 1, False
    if start and last and date.fromisoformat(last) >= day - timedelta(days=1):
        streak_day, alive = (day - date.fromisoformat(start)).days + 1, True

    milestone = None
    if alive:
        miles = km_to_miles(float(stats.get("current_streak_distance_km") or 0))
        rung = LADDERS["miles"].next_after(miles)
        milestone = f"{math.ceil(rung - miles):,} mi to {rung:,} streak miles"

    return Checklist(day, streak_day, run_miles, items, milestone)


def seed_habits(supabase: Client, user_id: UUID) -> None:
    HabitsRepository(supabase).seed(
        user_id,
        [
            {"metric_key": key, "target": kind.starting_target, "position": i}
            for i, (key, kind) in enumerate(KINDS.items())
        ],
    )


def log_habit(
    supabase: Client,
    user_id: UUID,
    key: str,
    amount: int,
    day: date,
    source: str,
    external_id: str,
) -> bool:
    """Record an amount. False when this exact event was already recorded.

    Raises:
        ValueError: unknown habit, or an amount outside what one log allows.
    """
    kind = KINDS.get(key)
    if kind is None or not 1 <= amount <= kind.max_per_log:
        raise ValueError(f"cannot log {amount} of {key}")
    entry: dict[str, Any] = {
        "metric_key": key,
        "value": amount,
        "occurred_on": day.isoformat(),
        "source": source,
        "external_id": external_id,
    }
    if day == today_local():
        entry["occurred_at"] = datetime.now(UTC).isoformat()
    return HabitsRepository(supabase).log(user_id, entry)


# ---------------------------------------------------------------- words

# "didn't walk the dogs" must not log a walk; neither should a question.
_NOT_A_LOG = re.compile(
    r"\b(?:no|not|never|skip(?:ped)?|forgot|without|dont|didnt|cant|wont|havent|\w+n['’]t)\b|\?",
    re.I,
)
_ANY = "|".join(k.pattern for k in KINDS.values())
_NUMBER = r"(?<![\d.,-])(\d{1,6})"
# A trailing number is an amount only when nothing says otherwise: "water 3", but
# not "walked the dogs 2 miles".
_ENDS_AMOUNT = r"(?=\s*(?:$|[,;.&+\n](?!\d)|(?:and|times?|x|reps?|glass(?:es)?|cups?)\b))"


@dataclass(frozen=True)
class ParsedLog:
    logs: tuple[tuple[str, int], ...] = ()
    needs_amount: str | None = None  # a habit named without a required number
    too_many: str | None = None  # a habit with an implausible number


def match_habit(text: str) -> str | None:
    """The habit a name refers to: "push ups" -> "pushups"."""
    for key, kind in KINDS.items():
        if re.fullmatch(kind.pattern, text.strip(), re.I):
            return key
    return None


def parse_log(text: str) -> ParsedLog:
    """Read "30 pushups and 2 waters" as amounts to log.

    A number before the habit wins over one after it ("water 3").
    """
    if _NOT_A_LOG.search(text):
        return ParsedLog()
    found = re.finditer(
        rf"(?:{_NUMBER}\s*(?:x\s*)?)?\b(?P<habit>{_ANY})\b"
        rf"(?:\s*[:=x]?\s*(\d{{1,6}}){_ENDS_AMOUNT})?",
        text,
        re.I,
    )
    logs: list[tuple[str, int]] = []
    for m in found:
        key = match_habit(m["habit"])
        if key is None:
            continue
        kind = KINDS[key]
        number = m[1] or m[3]
        amount = int(number) if number else kind.default_amount
        if amount is None:
            return ParsedLog(needs_amount=key)
        if not 1 <= amount <= kind.max_per_log:
            return ParsedLog(too_many=key)
        logs.append((key, amount))
    return ParsedLog(logs=tuple(logs))
