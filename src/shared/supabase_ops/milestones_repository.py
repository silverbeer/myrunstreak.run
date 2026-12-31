"""Repository for celebrated streak milestones (SB-479)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

from supabase import Client

_FIELDS = ("id", "axis", "threshold", "reached_on", "streak_start")


class MilestonesRepository:
    """Records which milestones have been celebrated, and which were seen."""

    def __init__(self, supabase: Client):
        self.supabase = supabase

    def record(self, user_id: UUID, milestones: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Insert milestones, skipping any already recorded.

        Returns:
            Only the rows this call created.
        """
        rows = [{"user_id": str(user_id), **m} for m in milestones]
        result = (
            self.supabase.table("streak_milestones")
            .upsert(
                rows,
                on_conflict="user_id,streak_start,axis,threshold",
                ignore_duplicates=True,
            )
            .execute()
        )
        created = cast(list[dict[str, Any]], result.data or [])
        return [{k: row[k] for k in _FIELDS} for row in created]

    def list_unseen(self, user_id: UUID, since: date) -> list[dict[str, Any]]:
        """Celebrations reached on or after ``since`` and not yet dismissed."""
        result = (
            self.supabase.table("streak_milestones")
            .select(",".join(_FIELDS))
            .eq("user_id", str(user_id))
            .is_("seen_at", "null")
            .gte("reached_on", since.isoformat())
            .order("reached_on")
            .execute()
        )
        return cast(list[dict[str, Any]], result.data)

    def mark_seen(self, user_id: UUID, milestone_id: UUID) -> bool:
        """Dismiss a celebration. False when it is not this user's."""
        result = (
            self.supabase.table("streak_milestones")
            .update({"seen_at": datetime.now(UTC).isoformat()})
            .eq("id", str(milestone_id))
            .eq("user_id", str(user_id))
            .execute()
        )
        return bool(result.data)
