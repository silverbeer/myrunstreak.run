"""K8s CronJob entry point: the morning checklist and evening reminder (SB-385).

    python -m backend.jobs.habit_messages morning   # silent, every day
    python -m backend.jobs.habit_messages evening   # buzzes, only if something is open

A failed message is logged and dropped, never retried: silence beats a storm.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any
from uuid import UUID

from backend.habits import build_checklist, today_local
from backend.routes.sync import run_user_sync
from backend.telegram import CHANNEL, TelegramClient, get_client, send_checklist
from src.shared.supabase_client import get_supabase_client
from src.shared.supabase_ops import ChatLinksRepository
from supabase import Client

logger = logging.getLogger(__name__)


def send_morning(supabase: Client, client: TelegramClient, link: dict[str, Any]) -> bool:
    send_checklist(supabase, client, link, today_local(), silent=True)
    return True


def send_evening(supabase: Client, client: TelegramClient, link: dict[str, Any]) -> bool:
    """Remind only when something is open. Returns whether it sent."""
    user_id = UUID(link["user_id"])
    # The scheduled syncs end at midday, so without this an afternoon run
    # would be nagged about.
    try:
        run_user_sync(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Pre-reminder sync failed for {user_id}: {type(exc).__name__}")
    if build_checklist(supabase, user_id, today_local()).all_done:
        return False
    send_checklist(supabase, client, link, today_local(), silent=False)
    return True


SENDERS = {"morning": send_morning, "evening": send_evening}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in SENDERS:
        logger.error("Usage: habit_messages morning|evening")
        return 2
    client = get_client()
    if client is None:
        logger.info("Telegram is not configured; nothing to send")
        return 0

    supabase = get_supabase_client()
    failures = 0
    for link in ChatLinksRepository(supabase, CHANNEL).list_scheduled():
        try:
            sent = SENDERS[args[0]](supabase, client, link)
            logger.info(f"{args[0]} for {link['user_id']}: {'sent' if sent else 'nothing open'}")
        except Exception as exc:  # noqa: BLE001 — one user must not sink the rest
            failures += 1
            logger.error(f"{args[0]} failed for {link['user_id']}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
