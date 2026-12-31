"""Telegram delivery for the habit checklist (SB-385).

What is said, and what a tap does, is decided in ``backend.chat``.
"""

from __future__ import annotations

import html
import logging
from typing import Any

import httpx
from backend.chat import COMMANDS, ChannelError, Chat, ChecklistView, Outcome
from backend.config import get_settings

logger = logging.getLogger(__name__)

# httpx logs every request URL at INFO, and a Bot API URL contains the token.
logging.getLogger("httpx").setLevel(logging.WARNING)


class TelegramError(ChannelError):
    """A failed Bot API call. Never carries the URL, which holds the token."""


class TelegramChannel:
    name = "telegram"
    command_prefix = "/"

    def __init__(
        self, token: str, webhook_secret: str, transport: httpx.BaseTransport | None = None
    ):
        self.link_secret = webhook_secret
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

    def say(self, address: str, text: str, title: str = "", silent: bool = False) -> None:
        body = html.escape(text, quote=False)
        self._send(address, f"<b>{html.escape(title)}</b>\n\n{body}" if title else body, silent)

    def send_checklist(self, address: str, view: ChecklistView, silent: bool) -> str:
        return self._send(address, _render(view), silent, _keyboard(view))

    def edit_checklist(self, address: str, ref: str, view: ChecklistView) -> None:
        payload = {
            "chat_id": address,
            "message_id": int(ref),
            "text": _render(view),
            "parse_mode": "HTML",
            "reply_markup": _keyboard(view),
        }
        try:
            self.call("editMessageText", payload)
        except TelegramError as exc:
            if "message is not modified" not in str(exc):
                raise

    def _send(
        self, address: str, text: str, silent: bool, keyboard: dict[str, Any] | None = None
    ) -> str:
        payload: dict[str, Any] = {
            "chat_id": address,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": silent,
        }
        if keyboard:
            payload["reply_markup"] = keyboard
        return str(self.call("sendMessage", payload)["message_id"])

    def answer(self, callback_id: str, text: str) -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def set_up(self, webhook_url: str) -> str:
        """Point the bot at our webhook; return its username. Safe to repeat."""
        self.call(
            "setWebhook",
            {
                "url": webhook_url,
                "secret_token": self.link_secret,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        self.call(
            "setMyCommands",
            {"commands": [{"command": c, "description": d} for c, d in COMMANDS.items()]},
        )
        return str(self.call("getMe")["username"])


def get_channel() -> TelegramChannel | None:
    """The Telegram channel, or None where it is not configured."""
    settings = get_settings()
    if not (settings.telegram_bot_token and settings.telegram_webhook_secret):
        return None
    return TelegramChannel(settings.telegram_bot_token, settings.telegram_webhook_secret)


def _render(view: ChecklistView) -> str:
    text = f"<b>{html.escape(view.title)}</b>\n\n" + "\n".join(map(html.escape, view.lines))
    return f"{text}\n\n<i>{html.escape(view.footer)}</i>" if view.footer else text


def _keyboard(view: ChecklistView) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row] for row in view.buttons
        ]
    }


def handle_update(update: dict[str, Any], chat: Chat, channel: TelegramChannel) -> Outcome:
    """Act on one Telegram update. Only private chats are served."""
    event_id = str(update.get("update_id"))
    if query := update.get("callback_query"):
        message = query.get("message") or {}

        def notify(text: str, _shown: bool) -> None:
            channel.answer(query["id"], text)

        if (message.get("chat") or {}).get("type") != "private":
            notify("This chat isn't connected.", False)
            return Outcome()
        return chat.press(
            channel,
            str(query["from"]["id"]),
            str(query.get("data") or ""),
            event_id,
            str(message["message_id"]),
            notify,
        )

    message = update.get("message") or {}
    if (message.get("chat") or {}).get("type") != "private" or not message.get("text"):
        return Outcome()
    sender = str(message["from"]["id"])
    return chat.text(channel, sender, sender, message["text"], event_id)
