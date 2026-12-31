"""Repositories for daily habits and linked chat accounts (SB-385).

The backend connects with the service-role key, which bypasses RLS, so every
per-user query here scopes by ``user_id`` itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any, cast
from uuid import UUID

from postgrest.exceptions import APIError

from supabase import Client

_UNIQUE_VIOLATION = "23505"
_PAGE = 1000


class HabitsRepository:
    """A user's daily habits and the entries that satisfy them."""

    def __init__(self, supabase: Client):
        self.supabase = supabase

    def list_active(self, user_id: UUID) -> list[dict[str, Any]]:
        result = (
            self.supabase.table("daily_habits")
            .select("metric_key,target,rest_budget")
            .eq("user_id", str(user_id))
            .eq("active", True)
            .order("position")
            .execute()
        )
        return cast(list[dict[str, Any]], result.data)

    def seed(self, user_id: UUID, habits: list[dict[str, Any]]) -> None:
        """Add starting habits, leaving any the user already has untouched."""
        self.supabase.table("daily_habits").upsert(
            [{"user_id": str(user_id), **h} for h in habits],
            on_conflict="user_id,metric_key",
            ignore_duplicates=True,
        ).execute()

    def set_target(self, user_id: UUID, metric_key: str, target: float) -> None:
        """Change a daily target. Zero switches the habit off."""
        row: dict[str, Any] = {"user_id": str(user_id), "metric_key": metric_key}
        if target > 0:
            row |= {"target": target, "active": True}
            self.supabase.table("daily_habits").upsert(
                row, on_conflict="user_id,metric_key"
            ).execute()
        else:
            self.supabase.table("daily_habits").update({"active": False}).eq(
                "user_id", str(user_id)
            ).eq("metric_key", metric_key).execute()

    def daily_totals(
        self, user_id: UUID, metric_keys: Sequence[str], until: date
    ) -> dict[str, dict[date, float]]:
        """Total per day for each metric, over all history up to ``until``."""
        totals: dict[str, dict[date, float]] = {key: {} for key in metric_keys}
        if not metric_keys:
            return totals
        offset = 0
        while True:
            batch = cast(
                list[dict[str, Any]],
                self.supabase.table("metric_daily_totals")
                .select("metric_key,occurred_on,total")
                .eq("user_id", str(user_id))
                .in_("metric_key", list(metric_keys))
                .lte("occurred_on", until.isoformat())
                .order("occurred_on")
                .order("metric_key")
                .range(offset, offset + _PAGE - 1)
                .execute()
                .data,
            )
            for row in batch:
                day = date.fromisoformat(row["occurred_on"])
                totals[row["metric_key"]][day] = float(row["total"])
            if len(batch) < _PAGE:
                return totals
            offset += _PAGE

    def log(self, user_id: UUID, entry: dict[str, Any]) -> bool:
        """Insert an entry. False when its ``external_id`` was already logged."""
        try:
            self.supabase.table("metric_entries").insert(
                {"user_id": str(user_id), **entry}
            ).execute()
        except APIError as exc:
            if exc.code == _UNIQUE_VIOLATION:
                return False
            raise
        return True

    def undo_last(self, user_id: UUID, sources: Sequence[str], day: date) -> dict[str, Any] | None:
        """Delete the newest entry any of ``sources`` logged for ``day``; return it."""
        rows = cast(
            list[dict[str, Any]],
            self.supabase.table("metric_entries")
            .select("id,metric_key,value")
            .eq("user_id", str(user_id))
            .in_("source", list(sources))
            .eq("occurred_on", day.isoformat())
            .order("created_at", desc=True)
            .limit(1)
            .execute()
            .data,
        )
        if not rows:
            return None
        self.supabase.table("metric_entries").delete().eq("id", rows[0]["id"]).eq(
            "user_id", str(user_id)
        ).execute()
        return rows[0]


class ChatLinksRepository:
    """Chat accounts allowed to act for a user, at most one per app."""

    def __init__(self, supabase: Client):
        self.supabase = supabase

    def by_external_id(self, channel: str, external_id: str) -> dict[str, Any] | None:
        rows = cast(
            list[dict[str, Any]],
            self.supabase.table("chat_links")
            .select("*")
            .eq("channel", channel)
            .eq("external_id", external_id)
            .execute()
            .data,
        )
        return rows[0] if rows else None

    def for_user(self, user_id: UUID) -> list[dict[str, Any]]:
        result = self.supabase.table("chat_links").select("*").eq("user_id", str(user_id)).execute()
        return cast(list[dict[str, Any]], result.data)

    def list_all(self) -> list[dict[str, Any]]:
        result = self.supabase.table("chat_links").select("*").order("user_id").execute()
        return cast(list[dict[str, Any]], result.data)

    def link(self, user_id: UUID, channel: str, external_id: str, address: str) -> dict[str, Any]:
        """Tie a chat account to a user, replacing what either was tied to."""
        self.supabase.table("chat_links").delete().eq("channel", channel).eq(
            "external_id", external_id
        ).execute()
        self.unlink(user_id, channel)
        result = (
            self.supabase.table("chat_links")
            .insert(
                {
                    "user_id": str(user_id),
                    "channel": channel,
                    "external_id": external_id,
                    "address": address,
                }
            )
            .execute()
        )
        return cast(list[dict[str, Any]], result.data)[0]

    def unlink(self, user_id: UUID, channel: str) -> None:
        self.supabase.table("chat_links").delete().eq("channel", channel).eq(
            "user_id", str(user_id)
        ).execute()

    def set_checklist(self, link_id: str, ref: str, day: date) -> None:
        self.supabase.table("chat_links").update(
            {"checklist_ref": ref, "checklist_day": day.isoformat()}
        ).eq("id", link_id).execute()

    def set_paused(self, user_id: UUID, paused: bool) -> None:
        """Pause or resume in every app, so pausing in one is enough."""
        self.supabase.table("chat_links").update({"paused": paused}).eq(
            "user_id", str(user_id)
        ).execute()

    def choose_reminders(self, user_id: UUID, channel: str) -> None:
        """Send scheduled messages to ``channel`` and nowhere else."""
        self.supabase.table("chat_links").update({"reminders": False}).eq(
            "user_id", str(user_id)
        ).execute()
        self.supabase.table("chat_links").update({"reminders": True}).eq(
            "user_id", str(user_id)
        ).eq("channel", channel).execute()
