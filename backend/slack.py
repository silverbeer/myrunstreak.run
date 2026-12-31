"""Slack delivery for the habit checklist (SB-2339).

What is said, and what a tap does, is decided in ``backend.chat``.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import time
from typing import Any

import httpx
from backend.chat import ChannelError, Chat, ChecklistView, Outcome
from backend.config import get_settings

logger = logging.getLogger(__name__)

SIGNATURE_MAX_AGE_SECONDS = 300


class SlackError(ChannelError):
    """A failed Web API call."""


class SlackChannel:
    """Slack has no silent messages, so ``silent`` has no effect here."""

    name = "slack"
    command_prefix = ""

    def __init__(
        self, token: str, signing_secret: str, transport: httpx.BaseTransport | None = None
    ):
        self.link_secret = signing_secret
        self._http = httpx.Client(
            base_url="https://slack.com/api/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
            transport=transport,
        )

    def call(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        failure = ""
        try:
            body = self._http.post(method, json=payload or {}).json()
            if isinstance(body, dict) and body.get("ok"):
                return body
            failure = str(body.get("error")) if isinstance(body, dict) else "bad response"
        except (httpx.HTTPError, ValueError) as exc:
            failure = type(exc).__name__
        raise SlackError(f"{method}: {failure}")

    def say(self, address: str, text: str, title: str = "", silent: bool = False) -> None:
        body = _escape(text)
        message = f"*{_escape(title)}*\n\n{body}" if title else body
        self.call("chat.postMessage", {"channel": address, "text": message})

    def send_checklist(self, address: str, view: ChecklistView, silent: bool) -> str:
        return str(self.call("chat.postMessage", {"channel": address, **_render(view)})["ts"])

    def edit_checklist(self, address: str, ref: str, view: ChecklistView) -> None:
        self.call("chat.update", {"channel": address, "ts": ref, **_render(view)})

    def bot_name(self) -> str:
        return str(self.call("auth.test")["user"])


def get_channel() -> SlackChannel | None:
    """The Slack channel, or None where it is not configured."""
    settings = get_settings()
    if not (settings.slack_bot_token and settings.slack_signing_secret):
        return None
    return SlackChannel(settings.slack_bot_token, settings.slack_signing_secret)


def verify_signature(
    secret: str, timestamp: str, body: bytes, signature: str, now: float | None = None
) -> bool:
    """Whether Slack signed this exact body, within the last five minutes."""
    if not timestamp.isdecimal():
        return False
    if abs((now or time.time()) - int(timestamp)) > SIGNATURE_MAX_AGE_SECONDS:
        return False
    message = f"v0:{timestamp}:".encode() + body
    expected = "v0=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def _render(view: ChecklistView) -> dict[str, Any]:
    text = f"*{_escape(view.title)}*\n\n" + "\n".join(map(_escape, view.lines))
    blocks: list[dict[str, Any]] = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    if view.footer:
        footer = {"type": "mrkdwn", "text": _escape(view.footer)}
        blocks.append({"type": "context", "elements": [footer]})
    for row in view.buttons:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": label, "emoji": True},
                        "action_id": data,
                        "value": data,
                    }
                    for label, data in row
                ],
            }
        )
    return {"text": view.title, "blocks": blocks}  # text is what notifications show


def handle_event(payload: dict[str, Any], chat: Chat, channel: SlackChannel) -> Outcome:
    """Act on a direct message to the app."""
    event = payload.get("event") or {}
    # Our own messages and edits come back as events too. Edits, deletions and
    # joins carry a subtype; only a person's plain message has neither.
    if (
        event.get("type") != "message"
        or event.get("channel_type") != "im"
        or event.get("bot_id")
        or event.get("subtype")
        or not event.get("user")
        or not event.get("text")
    ):
        return Outcome()
    text = html.unescape(event["text"])
    return chat.text(channel, event["user"], event["channel"], text, str(payload["event_id"]))


def handle_interaction(payload: dict[str, Any], chat: Chat, channel: SlackChannel) -> Outcome:
    """Act on a tapped button."""
    container = payload.get("container") or {}
    if payload.get("type") != "block_actions" or not container.get("message_ts"):
        return Outcome()

    def notify(text: str, shown: bool) -> None:
        # Slack has no toast; the redrawn checklist is the confirmation.
        if not shown:
            channel.say(container["channel_id"], text)

    return chat.press(
        channel,
        payload["user"]["id"],
        str(payload["actions"][0].get("value") or ""),
        str(payload["trigger_id"]),
        str(container["message_ts"]),
        notify,
    )
