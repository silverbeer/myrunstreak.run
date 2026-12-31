"""Which chat apps are switched on, and what runs and schedules send to them."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from backend import slack, telegram
from backend.chat import Channel, Chat
from backend.habits import today_local
from supabase import Client


def open_chat(supabase: Client) -> Chat | None:
    """The chat over every configured app, or None when there are none."""
    found: list[Channel | None] = [telegram.get_channel(), slack.get_channel()]
    channels = {c.name: c for c in found if c is not None}
    return Chat(supabase, channels) if channels else None


def after_sync(supabase: Client, user_id: UUID, milestones: list[dict[str, Any]]) -> None:
    """Tick the run on today's checklists and announce new milestones."""
    chat = open_chat(supabase)
    if chat is None:
        return
    chat.refresh(user_id, today_local())
    chat.announce(user_id, milestones)
