"""SB-479: milestone countdown, celebration and history rendering."""

from __future__ import annotations

from typing import Any

from cli import cache, display
from rich.console import Console

_MILE_MARK = {
    "axis": "miles",
    "threshold": 20000,
    "reached_on": "2027-04-06",
    "streak_start": "2014-08-24",
}
_DATA: dict[str, Any] = {
    "next": {
        "miles": {"threshold": 20000, "remaining": 345.4, "projected_on": "2027-04-06"},
        "days": {"threshold": 5000, "remaining": 487, "projected_on": "2028-05-01"},
    },
    "unseen": [],
    "history": [{"axis": "days", "threshold": 4000, "reached_on": "2025-08-05"}],
}


def _capture(monkeypatch: Any) -> Console:
    console = Console(record=True, width=100)
    monkeypatch.setattr(display, "console", console)
    return console


def test_milestones_shows_both_countdowns_and_history(monkeypatch: Any) -> None:
    console = _capture(monkeypatch)
    display.display_milestones(_DATA)
    out = console.export_text()
    assert "20,000 streak miles  345.4 mi to go" in out
    assert "Day 5,000  487 days to go" in out
    assert "Day 4,000" in out and "2025-08-05" in out


def test_celebration_is_loud(monkeypatch: Any) -> None:
    console = _capture(monkeypatch)
    display.display_milestone_celebration(_MILE_MARK)
    assert "20,000 STREAK MILES" in console.export_text()


def test_dashboard_works_with_and_without_milestones(monkeypatch: Any) -> None:
    console = _capture(monkeypatch)
    display.display_dashboard({"current_streak": 4513}, None, None, None, None)
    assert "to go" not in console.export_text()
    display.display_dashboard(
        {"current_streak": 4513}, None, None, None, {**_DATA, "unseen": [_MILE_MARK]}
    )
    out = console.export_text()
    assert "20,000 streak miles!" in out
    assert "345.4 mi to go" in out


def test_milestones_are_never_cached() -> None:
    assert cache.policy("stats/milestones") is None
    assert cache.policy("stats/streaks") == "versioned"
