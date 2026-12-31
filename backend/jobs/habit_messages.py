"""K8s CronJob entry point: the morning checklist and evening reminder (SB-385).

    python -m backend.jobs.habit_messages morning   # silent, every day
    python -m backend.jobs.habit_messages evening   # buzzes, only if something is open

Each user is messaged in one app, however many they connected. A failed message
is logged and dropped, never retried: silence beats a storm.
"""

from __future__ import annotations

import logging
import os
import sys
from itertools import groupby
from typing import Any
from uuid import UUID

from backend.chat import Chat, reminder_link
from backend.chat_channels import open_chat
from backend.habits import build_checklist, today_local
from backend.routes.sync import run_user_sync
from src.shared.supabase_client import get_supabase_client

logger = logging.getLogger(__name__)


def send_morning(chat: Chat, link: dict[str, Any]) -> bool:
    chat.send_checklist(link, today_local(), silent=True)
    return True


def send_evening(chat: Chat, link: dict[str, Any]) -> bool:
    """Remind only when something is open. Returns whether it sent."""
    user_id = UUID(link["user_id"])
    # The scheduled syncs end at midday, so without this an afternoon run
    # would be nagged about.
    try:
        run_user_sync(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Pre-reminder sync failed for {user_id}: {type(exc).__name__}")
    if build_checklist(chat.supabase, user_id, today_local()).all_done:
        return False
    chat.send_checklist(link, today_local(), silent=False)
    return True


SENDERS = {"morning": send_morning, "evening": send_evening}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in SENDERS:
        logger.error("Usage: habit_messages morning|evening")
        return 2
    chat = open_chat(get_supabase_client())
    if chat is None:
        logger.info("No chat app is configured; nothing to send")
        return 0

    failures = 0
    usable = [x for x in chat.links.list_all() if x["channel"] in chat.channels]
    for user_id, links in groupby(usable, key=lambda x: x["user_id"]):
        link = reminder_link(list(links))
        if link is None or link["paused"]:
            continue
        try:
            sent = SENDERS[args[0]](chat, link)
            logger.info(f"{args[0]} for {user_id}: {'sent' if sent else 'nothing open'}")
        except Exception as exc:  # noqa: BLE001 — one user must not sink the rest
            failures += 1
            logger.error(f"{args[0]} failed for {user_id}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
