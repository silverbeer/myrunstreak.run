"""Telegram front end for the daily checklist (SB-385).

Turns Telegram updates into habit calls and a ``Checklist`` into a message.
Habit rules live in ``backend.habits``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import httpx
from backend.config import get_settings
from backend.habits import (
    KINDS,
    Checklist,
    build_checklist,
    log_habit,
    match_habit,
    parse_log,
    seed_habits,
    today_local,
)
from src.shared.supabase_ops import ChatLinksRepository, HabitsRepository
from supabase import Client

logger = logging.getLogger(__name__)

# httpx logs every request URL at INFO, and a Bot API URL contains the token.
logging.getLogger("httpx").setLevel(logging.WARNING)

CHANNEL = "telegram"
LINK_TTL_SECONDS = 600
COMMANDS = {
    "today": "Show today's checklist",
    "target": "Change a daily target: /target water 10",
    "pause": "Stop scheduled messages",
    "resume": "Start them again",
    "help": "What you can type",
}
HELP = (
    "Tap a button, or type what you did:\n"
    "• 30 pushups\n• walked the dogs\n• 2 waters\n\n"
    "/today shows the checklist\n"
    "/target water 10 changes a target (0 turns a habit off)\n"
    "/pause and /resume control the scheduled messages"
)
NOT_LINKED = (
    "This chat isn't connected yet. Open myrunstreak.run, go to Settings, and tap Connect Telegram."
)


class TelegramError(Exception):
    """A failed Bot API call. Never carries the URL, which holds the token."""


class TelegramClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=f"https://api.telegram.org/bot{token}/", timeout=10.0, transport=transport
        )

    def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        failure = ""
        try:
            body = self._http.post(method, json=payload or {}).json()
            if isinstance(body, dict) and body.get("ok"):
                return body.get("result")
            failure = str(body.get("description")) if isinstance(body, dict) else "bad response"
        except (httpx.HTTPError, ValueError) as exc:
            failure = type(exc).__name__
        raise TelegramError(f"{method}: {failure}")

    def send(
        self,
        chat_id: str,
        text: str,
        keyboard: list[list[dict[str, str]]] | None = None,
        silent: bool = False,
    ) -> str:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": silent,
        }
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return str(self.call("sendMessage", payload)["message_id"])

    def edit(
        self, chat_id: str, message_id: str, text: str, keyboard: list[list[dict[str, str]]]
    ) -> None:
        try:
            self.call(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": int(message_id),
                    "text": text,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": keyboard},
                },
            )
        except TelegramError as exc:
            if "message is not modified" not in str(exc):
                raise

    def answer(self, callback_id: str, text: str) -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def set_up(self, webhook_url: str, secret: str) -> str:
        """Point the bot at our webhook; return its username. Safe to repeat."""
        self.call(
            "setWebhook",
            {
                "url": webhook_url,
                "secret_token": secret,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        self.call(
            "setMyCommands",
            {"commands": [{"command": c, "description": d} for c, d in COMMANDS.items()]},
        )
        return str(self.call("getMe")["username"])


def get_client() -> TelegramClient | None:
    """A client, or None where Telegram is not configured."""
    settings = get_settings()
    if not (settings.telegram_bot_token and settings.telegram_webhook_secret):
        return None
    return TelegramClient(settings.telegram_bot_token)


# ---------------------------------------------------------------- link codes


def _mac(payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode(), b"telegram-link:" + payload, hashlib.sha256).digest()[:16]


def make_link_code(user_id: UUID, secret: str, now: float | None = None) -> str:
    """A short-lived signed code for t.me/<bot>?start=<code> (64 characters at most)."""
    expires = int((now or time.time()) + LINK_TTL_SECONDS)
    payload = user_id.bytes + expires.to_bytes(4, "big")
    return base64.urlsafe_b64encode(payload + _mac(payload, secret)).decode()


def read_link_code(code: str, secret: str, now: float | None = None) -> UUID | None:
    """The user a code was made for, or None if it is forged or expired."""
    try:
        raw = base64.urlsafe_b64decode(code.encode())
    except (binascii.Error, ValueError):
        return None
    payload, mac = raw[:20], raw[20:]
    if len(raw) != 36 or not hmac.compare_digest(mac, _mac(payload, secret)):
        return None
    if int.from_bytes(payload[16:], "big") < (now or time.time()):
        return None
    return UUID(bytes=payload[:16])


# ---------------------------------------------------------------- rendering


def render(checklist: Checklist) -> tuple[str, list[list[dict[str, str]]]]:
    """The checklist as message HTML and its buttons."""
    ran = checklist.run_miles is not None
    day = f"{checklist.day:%A, %b} {checklist.day.day}"
    waiting = "" if ran else " is waiting"
    lines = [f"<b>{day} · Day {checklist.streak_day:,}{waiting}</b>", ""]
    lines.append(f"✅ Run: {checklist.run_miles:.1f} mi" if ran else "⬜ Run")
    for item in checklist.items:
        line = f"{'✅' if item.done else '⬜'} {KINDS[item.key].label}"
        if item.target > 1 or item.total > 1:
            line += f": {item.total:g} / {item.target:g}"
        if item.streak > 1:
            line += f" · 🔥 {item.streak}"
        lines.append(line)
    if checklist.all_done:
        lines += ["", "🎉 All done today."]
    if checklist.milestone:
        lines += ["", f"<i>{checklist.milestone}</i>"]

    stamp = checklist.day.isoformat()
    buttons = [
        {
            "text": f"{KINDS[i.key].emoji} +{n} {KINDS[i.key].label.lower()}"
            if i.target > 1
            else f"{KINDS[i.key].emoji} {KINDS[i.key].label}",
            "callback_data": f"log|{i.key}|{n}|{stamp}",
        }
        for i in checklist.items
        if not (i.done and i.target == 1)
        for n in KINDS[i.key].quick_adds
    ]
    keyboard = [buttons[n : n + 2] for n in range(0, len(buttons), 2)]
    tools = [{"text": "↩️ Undo", "callback_data": f"undo|{stamp}"}]
    if not ran:
        tools.append({"text": "🔄 Sync run", "callback_data": f"sync|{stamp}"})
    return "\n".join(lines), [*keyboard, tools]


def send_checklist(
    supabase: Client, client: TelegramClient, link: dict[str, Any], day: date, silent: bool
) -> None:
    """Send a fresh checklist and make it the one that later logs update."""
    text, keyboard = render(build_checklist(supabase, UUID(link["user_id"]), day))
    ref = client.send(link["external_id"], text, keyboard, silent=silent)
    ChatLinksRepository(supabase, CHANNEL).update(
        link["id"], {"checklist_ref": ref, "checklist_day": day.isoformat()}
    )


def refresh_checklist(
    supabase: Client, client: TelegramClient, link: dict[str, Any], day: date
) -> bool:
    """Update the day's checklist in place. False when none was sent."""
    if not link.get("checklist_ref") or link.get("checklist_day") != day.isoformat():
        return False
    text, keyboard = render(build_checklist(supabase, UUID(link["user_id"]), day))
    client.edit(link["external_id"], link["checklist_ref"], text, keyboard)
    return True


def after_sync(supabase: Client, user_id: UUID, milestones: list[dict[str, Any]]) -> None:
    """Announce new milestones and tick the run on today's checklist."""
    client = get_client()
    link = ChatLinksRepository(supabase, CHANNEL).by_user(user_id) if client else None
    if client is None or link is None:
        return
    for m in milestones:
        what = (
            f"{m['threshold']:,} streak miles"
            if m["axis"] == "miles"
            else f"Day {m['threshold']:,}"
        )
        client.send(link["external_id"], f"🎉🔥 <b>{what}!</b> 🔥🎉\n\nMilestone reached.")
    refresh_checklist(supabase, client, link, today_local())


# ---------------------------------------------------------------- updates


@dataclass(frozen=True)
class Outcome:
    """What the caller still has to do after an update."""

    changed: UUID | None = None  # this user's data changed; drop their cache
    sync: UUID | None = None  # this user asked for a run sync


def handle_update(update: dict[str, Any], supabase: Client, client: TelegramClient) -> Outcome:
    """Act on one Telegram update. Only private chats are served."""
    if query := update.get("callback_query"):
        return _handle_press(update, query, supabase, client)
    message = update.get("message") or {}
    if (message.get("chat") or {}).get("type") != "private" or not message.get("text"):
        return Outcome()
    return _handle_text(update, message, supabase, client)


def _handle_press(
    update: dict[str, Any], query: dict[str, Any], supabase: Client, client: TelegramClient
) -> Outcome:
    message = query.get("message") or {}
    link = ChatLinksRepository(supabase, CHANNEL).by_external_id(str(query["from"]["id"]))
    if link is None or (message.get("chat") or {}).get("type") != "private":
        client.answer(query["id"], "This chat isn't connected.")
        return Outcome()

    user_id = UUID(link["user_id"])
    action, *args = str(query.get("data") or "").split("|")
    try:
        day = date.fromisoformat(args[-1])
    except (IndexError, ValueError):
        client.answer(query["id"], "This button no longer works. Send /today.")
        return Outcome()
    # Yesterday stays open so a late tap counts for the day it belongs to.
    if not today_local() - timedelta(days=1) <= day <= today_local():
        client.answer(query["id"], "That day is closed. Send /today.")
        return Outcome()

    if action == "sync":
        client.answer(query["id"], "Syncing…")
        return Outcome(sync=user_id)

    try:
        if action == "log" and len(args) == 3:
            key, amount = args[0], int(args[1])
            log_habit(
                supabase, user_id, key, amount, day, CHANNEL, f"{CHANNEL}:{update['update_id']}"
            )
            notice = f"Logged {KINDS[key].amount(amount)}"
        elif action == "undo":
            undone = HabitsRepository(supabase).undo_last(user_id, CHANNEL, day)
            notice = (
                f"Removed {KINDS[undone['metric_key']].amount(float(undone['value']))}"
                if undone
                else "Nothing to undo"
            )
        else:
            client.answer(query["id"], "This button no longer works. Send /today.")
            return Outcome()
    except Exception as exc:  # noqa: BLE001 — a lost tap must say so
        logger.error(f"Telegram {action} failed for {user_id}: {type(exc).__name__}")
        client.answer(query["id"], "That didn't save. Try again.")
        return Outcome()

    client.answer(query["id"], notice)
    text, keyboard = render(build_checklist(supabase, user_id, day))
    client.edit(link["external_id"], str(message["message_id"]), text, keyboard)
    return Outcome(changed=user_id)


def _handle_text(
    update: dict[str, Any], message: dict[str, Any], supabase: Client, client: TelegramClient
) -> Outcome:
    chat_id, text = str(message["from"]["id"]), message["text"].strip()
    links = ChatLinksRepository(supabase, CHANNEL)
    command, _, rest = text.partition(" ")
    command = command.split("@")[0].lower()

    if command == "/start" and rest:
        user_id = read_link_code(rest.strip(), get_settings().telegram_webhook_secret)
        if user_id is None:
            client.send(chat_id, "That link has expired. Get a new one from Settings.")
            return Outcome()
        link = links.link(user_id, chat_id)
        seed_habits(supabase, user_id)
        client.send(chat_id, f"<b>Connected.</b>\n\n{HELP}")
        send_checklist(supabase, client, link, today_local(), silent=True)
        return Outcome()

    found = links.by_external_id(chat_id)
    if found is None:
        client.send(chat_id, NOT_LINKED)
        return Outcome()
    link, user_id = found, UUID(found["user_id"])

    if command == "/today":
        send_checklist(supabase, client, link, today_local(), silent=True)
    elif command in ("/pause", "/resume"):
        paused = command == "/pause"
        links.update(link["id"], {"paused": paused})
        client.send(
            chat_id,
            "Paused. You can still log here; /resume brings the messages back."
            if paused
            else "Scheduled messages are back on.",
        )
    elif command == "/target":
        return _set_target(rest, user_id, link, supabase, client)
    elif command.startswith("/"):
        client.send(chat_id, HELP)
    else:
        return _log_text(update, text, user_id, link, supabase, client)
    return Outcome()


def _set_target(
    rest: str, user_id: UUID, link: dict[str, Any], supabase: Client, client: TelegramClient
) -> Outcome:
    name, _, number = rest.strip().rpartition(" ")
    key = match_habit(name)
    if key is None or not number.isdecimal() or int(number) > KINDS[key].max_per_log:
        client.send(link["external_id"], "Try: /target pushups 30")
        return Outcome()
    HabitsRepository(supabase).set_target(user_id, key, int(number))
    send_checklist(supabase, client, link, today_local(), silent=True)
    return Outcome(changed=user_id)


def _log_text(
    update: dict[str, Any],
    text: str,
    user_id: UUID,
    link: dict[str, Any],
    supabase: Client,
    client: TelegramClient,
) -> Outcome:
    chat_id, parsed = link["external_id"], parse_log(text)
    if parsed.needs_amount:
        client.send(chat_id, f"How many? Try: 20 {KINDS[parsed.needs_amount].plural}")
        return Outcome()
    if parsed.too_many:
        kind = KINDS[parsed.too_many]
        client.send(chat_id, f"I take 1 to {kind.amount(kind.max_per_log)} at a time.")
        return Outcome()
    if not parsed.logs:
        client.send(chat_id, f"I didn't catch that.\n\n{HELP}")
        return Outcome()

    try:
        for i, (key, amount) in enumerate(parsed.logs):
            external_id = f"{CHANNEL}:{update['update_id']}:{i}"
            log_habit(supabase, user_id, key, amount, today_local(), CHANNEL, external_id)
    except Exception as exc:  # noqa: BLE001 — a lost message must say so
        logger.error(f"Telegram text log failed for {user_id}: {type(exc).__name__}")
        client.send(chat_id, "That didn't all save. Check /today before trying again.")
        return Outcome(changed=user_id)

    client.send(
        chat_id,
        "Logged " + " and ".join(KINDS[k].amount(n) for k, n in parsed.logs) + ".",
        silent=True,
    )
    if not refresh_checklist(supabase, client, link, today_local()):
        send_checklist(supabase, client, link, today_local(), silent=True)
    return Outcome(changed=user_id)
