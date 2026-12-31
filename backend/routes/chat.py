"""Connect chat apps to an account, and receive what is typed and tapped there.

/chat/*               for the signed-in user (SB-385, SB-2339)
/telegram/webhook     from Telegram, proven by a shared secret
/slack/events         from Slack, proven by a signature
/slack/interactions   "
"""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import parse_qs
from uuid import UUID

from backend import slack, telegram
from backend.auth import authenticate_request
from backend.cache import invalidate_user
from backend.chat import CHANNELS, LINK_TTL_SECONDS, ChannelError, Chat, Outcome, make_link_code
from backend.chat import reminder_link as pick_reminder_link
from backend.chat_channels import open_chat
from backend.config import get_settings
from backend.habits import build_checklist, today_local
from backend.routes.sync import run_user_sync
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from src.shared.supabase_client import get_supabase_client
from src.shared.supabase_ops import ChatLinksRepository

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])

ChannelName = Literal["telegram", "slack"]


class ChatLinkStatus(BaseModel):
    channel: str
    available: bool
    connected: bool = False
    paused: bool = False
    reminders: bool = False  # scheduled messages arrive here


class ReminderChoice(BaseModel):
    channel: ChannelName


@router.get("/chat/links")
def list_links(user_id: UUID = Depends(authenticate_request)) -> list[ChatLinkStatus]:
    """Every chat app: whether it is switched on here, and connected for this user."""
    chat = open_chat(get_supabase_client())
    links = {x["channel"]: x for x in chat.user_links(user_id)} if chat else {}
    chosen = pick_reminder_link(list(links.values()))
    return [
        ChatLinkStatus(
            channel=name,
            available=bool(chat and name in chat.channels),
            connected=name in links,
            paused=name in links and links[name]["paused"],
            reminders=bool(chosen and chosen["channel"] == name),
        )
        for name in CHANNELS
    ]


@router.post("/chat/{channel}/link")
def create_link(
    channel: ChannelName, user_id: UUID = Depends(authenticate_request)
) -> dict[str, Any]:
    """What to open or send to tie the user's chat account to this one.

    For Telegram this also (re)registers the webhook, so connecting is the only
    setup step.
    """
    app = telegram.get_channel() if channel == "telegram" else slack.get_channel()
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{channel} is not set up")
    code = make_link_code(user_id, app)
    try:
        if isinstance(app, telegram.TelegramChannel):
            base = get_settings().public_api_url.rstrip("/")
            username = app.set_up(f"{base}/telegram/webhook")
            how = {"url": f"https://t.me/{username}?start={code}"}
        else:
            how = {"bot": app.bot_name(), "message": f"connect {code}"}
    except ChannelError as exc:
        logger.error(f"{channel} setup failed: {exc}")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"{channel} is not responding") from exc
    return {**how, "expires_in": LINK_TTL_SECONDS}


@router.delete("/chat/{channel}/link", status_code=status.HTTP_204_NO_CONTENT)
def delete_link(channel: ChannelName, user_id: UUID = Depends(authenticate_request)) -> None:
    ChatLinksRepository(get_supabase_client()).unlink(user_id, channel)


@router.put("/chat/reminders", status_code=status.HTTP_204_NO_CONTENT)
def choose_reminders(choice: ReminderChoice, user_id: UUID = Depends(authenticate_request)) -> None:
    """Send scheduled messages to one app, and only that one."""
    links = ChatLinksRepository(get_supabase_client())
    if choice.channel not in {x["channel"] for x in links.for_user(user_id)}:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{choice.channel} is not connected")
    links.choose_reminders(user_id, choice.channel)


# ---------------------------------------------------------------- incoming


async def _process(channel: str, handle: Callable[[Chat], Outcome]) -> None:
    """Run a handler after the app has had its reply.

    Slack allows three seconds. Handlers tell the user when something did not
    save, so nothing is gained by making the app resend.
    """

    def work() -> tuple[Chat, Outcome] | None:
        chat = open_chat(get_supabase_client())
        return (chat, handle(chat)) if chat else None

    try:
        done = await run_in_threadpool(work)
    except ChannelError as exc:
        logger.warning(f"{channel} reply failed: {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        logger.error(f"{channel} message failed: {type(exc).__name__}", exc_info=True)
        return
    if done is None:
        return
    chat, outcome = done
    if outcome.changed:
        await invalidate_user(outcome.changed)
    if outcome.sync:
        await run_in_threadpool(_sync, chat, channel, outcome.sync)
        await invalidate_user(outcome.sync)


def _sync(chat: Chat, channel: str, user_id: UUID) -> None:
    """Sync runs after a tap. The sync ticks the checklist when it finds one."""
    try:
        run_user_sync(user_id)
        ran = build_checklist(chat.supabase, user_id, today_local()).run_miles is not None
        note = "" if ran else "No run on SmashRun yet today."
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Sync from {channel} failed for {user_id}: {type(exc).__name__}")
        note = "Couldn't sync just now. Try again in a few minutes."
    if not note:
        return
    try:
        for link in chat.user_links(user_id):
            if link["channel"] == channel:
                chat.channels[channel].say(link["address"], note, silent=True)
    except ChannelError as exc:
        logger.warning(f"{channel} reply failed: {exc}")


@router.post("/telegram/webhook", include_in_schema=False)
def telegram_webhook(
    background: BackgroundTasks,
    update: dict[str, Any] = Body(...),
    secret: str = Header(default="", alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    app = telegram.get_channel()
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Telegram is not set up")
    if not hmac.compare_digest(secret.encode(), app.link_secret.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    background.add_task(_process, app.name, lambda chat: telegram.handle_update(update, chat, app))
    return {"ok": True}


async def _slack_body(
    request: Request,
    timestamp: str = Header(default="", alias="X-Slack-Request-Timestamp"),
    signature: str = Header(default="", alias="X-Slack-Signature"),
) -> bytes:
    """The raw body, once its signature is checked."""
    app = slack.get_channel()
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Slack is not set up")
    body = await request.body()
    if not slack.verify_signature(app.link_secret, timestamp, body, signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    return body


def _in_slack(
    background: BackgroundTasks,
    payload: dict[str, Any],
    handler: Callable[[dict[str, Any], Chat, slack.SlackChannel], Outcome],
) -> None:
    app = slack.get_channel()
    if app is not None:
        background.add_task(_process, app.name, lambda chat: handler(payload, chat, app))


@router.post("/slack/events", include_in_schema=False)
def slack_events(background: BackgroundTasks, body: bytes = Depends(_slack_body)) -> dict[str, Any]:
    payload = json.loads(body)
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge")}
    _in_slack(background, payload, slack.handle_event)
    return {"ok": True}


@router.post("/slack/interactions", include_in_schema=False)
def slack_interactions(background: BackgroundTasks, body: bytes = Depends(_slack_body)) -> Response:
    # An empty 200: Slack may read a body as a message to show.
    payload = json.loads(parse_qs(body.decode())["payload"][0])
    _in_slack(background, payload, slack.handle_interaction)
    return Response()
