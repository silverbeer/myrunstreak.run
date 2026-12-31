"""/telegram/* — connect a Telegram account, and receive its updates (SB-385)."""

from __future__ import annotations

import hmac
import logging
from typing import Any
from uuid import UUID

from backend.auth import authenticate_request
from backend.cache import invalidate_user
from backend.config import get_settings
from backend.habits import build_checklist, today_local
from backend.routes.sync import run_user_sync
from backend.telegram import (
    CHANNEL,
    LINK_TTL_SECONDS,
    TelegramClient,
    TelegramError,
    get_client,
    handle_update,
    make_link_code,
)
from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from src.shared.supabase_client import get_supabase_client
from src.shared.supabase_ops import ChatLinksRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/telegram", tags=["telegram"])


def _require_client() -> TelegramClient:
    client = get_client()
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Telegram is not set up")
    return client


@router.get("/link")
def get_link(user_id: UUID = Depends(authenticate_request)) -> dict[str, bool]:
    """Whether Telegram is available here, and connected for this user."""
    if get_client() is None:
        return {"available": False, "connected": False, "paused": False}
    link = ChatLinksRepository(get_supabase_client(), CHANNEL).by_user(user_id)
    return {
        "available": True,
        "connected": link is not None,
        "paused": bool(link and link["paused"]),
    }


@router.post("/link")
def create_link(user_id: UUID = Depends(authenticate_request)) -> dict[str, Any]:
    """A short-lived t.me link that ties the opener's Telegram to this account.

    Also (re)registers the webhook, so connecting is the only setup step.
    """
    client, settings = _require_client(), get_settings()
    try:
        username = client.set_up(
            f"{settings.public_api_url.rstrip('/')}/telegram/webhook",
            settings.telegram_webhook_secret,
        )
    except TelegramError as exc:
        logger.error(f"Telegram setup failed: {exc}")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Telegram is not responding") from exc
    code = make_link_code(user_id, settings.telegram_webhook_secret)
    return {"url": f"https://t.me/{username}?start={code}", "expires_in": LINK_TTL_SECONDS}


@router.delete("/link", status_code=status.HTTP_204_NO_CONTENT)
def delete_link(user_id: UUID = Depends(authenticate_request)) -> None:
    ChatLinksRepository(get_supabase_client(), CHANNEL).unlink(user_id)


async def _sync_for(user_id: UUID, client: TelegramClient) -> None:
    """Sync runs after a tap. The sync ticks the checklist when it finds one."""

    def work() -> None:
        supabase = get_supabase_client()
        link = ChatLinksRepository(supabase, CHANNEL).by_user(user_id)
        try:
            run_user_sync(user_id)
            ran = build_checklist(supabase, user_id, today_local()).run_miles is not None
            note = None if ran else "No run on SmashRun yet today."
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Sync from Telegram failed for {user_id}: {type(exc).__name__}")
            note = "Couldn't sync just now. Try again in a few minutes."
        if note and link:
            client.send(link["external_id"], note, silent=True)

    try:
        await run_in_threadpool(work)
    except TelegramError as exc:
        logger.warning(f"Telegram reply failed: {exc}")
    await invalidate_user(user_id)


@router.post("/webhook", include_in_schema=False)
async def webhook(
    background: BackgroundTasks,
    update: dict[str, Any] = Body(...),
    secret: str = Header(default="", alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    """Updates from Telegram, which proves itself with the shared secret.

    Always 200 once authenticated: Telegram resends anything else, and the
    handler has already told the user when something did not save.
    """
    client = _require_client()
    if not hmac.compare_digest(secret.encode(), get_settings().telegram_webhook_secret.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    try:
        outcome = await run_in_threadpool(handle_update, update, get_supabase_client(), client)
    except TelegramError as exc:
        logger.warning(f"Telegram reply failed: {exc}")
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Telegram update failed: {type(exc).__name__}", exc_info=True)
        return {"ok": True}
    if outcome.changed:
        await invalidate_user(outcome.changed)
    if outcome.sync:
        background.add_task(_sync_for, outcome.sync, client)
    return {"ok": True}
