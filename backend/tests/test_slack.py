"""Slack delivery: signatures, blocks, and what an event means (SB-2339)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from backend import slack
from backend.chat import ChecklistView, Outcome

VIEW = ChecklistView("Day 5", ("⬜ Run <3",), "347 mi", ((("Go", "log|water|1|x"),),))


def _sign(secret: str, timestamp: str, body: bytes) -> str:
    message = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def test_signature_matches_slacks_published_example() -> None:
    # https://docs.slack.dev/authentication/verifying-requests-from-slack
    body = (
        b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow"
        b"&channel_id=G8PSS9T3V&channel_name=foobar&user_id=U2CERLKJA&user_name=roadrunner"
        b"&command=%2Fwebhook-collect&text=&response_url=https%3A%2F%2Fhooks.slack.com%2Fcommands"
        b"%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN"
        b"&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c"
    )
    signature = "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"
    secret = "8f742231b10e8888abcd99yyyzzz85a5"
    assert slack.verify_signature(secret, "1531420618", body, signature, now=1531420700)


def test_bad_signatures_are_refused() -> None:
    good = _sign("s", "1000", b"x")
    assert slack.verify_signature("s", "1000", b"x", good, now=1000)
    assert not slack.verify_signature("s", "1000", b"y", good, now=1000)
    assert not slack.verify_signature("other", "1000", b"x", good, now=1000)
    assert not slack.verify_signature("s", "1000", b"x", good, now=1301)  # replayed later
    assert not slack.verify_signature("s", "", b"x", good, now=1000)
    assert not slack.verify_signature("s", "1000", b"x", "", now=1000)


def _channel(seen: list[httpx.Request], reply: dict[str, Any]) -> slack.SlackChannel:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=reply)

    return slack.SlackChannel("TOKEN123", "s", transport=httpx.MockTransport(handler))


def test_checklist_blocks() -> None:
    seen: list[httpx.Request] = []
    channel = _channel(seen, {"ok": True, "ts": "1.2"})
    assert channel.send_checklist("D1", VIEW, silent=True) == "1.2"
    channel.edit_checklist("D1", "1.2", VIEW)
    sent, edited = (json.loads(r.content) for r in seen)
    assert seen[0].headers["Authorization"] == "Bearer TOKEN123"
    assert sent["channel"] == "D1" and sent["text"] == "Day 5"
    assert "⬜ Run &lt;3" in sent["blocks"][0]["text"]["text"]
    button = sent["blocks"][-1]["elements"][0]
    assert button["value"] == "log|water|1|x" and button["text"]["text"] == "Go"
    assert edited["ts"] == "1.2" and seen[1].url.path.endswith("chat.update")


def test_slack_reports_errors_in_a_200() -> None:
    with pytest.raises(slack.SlackError, match="channel_not_found"):
        _channel([], {"ok": False, "error": "channel_not_found"}).say("D1", "hi")


def _event(**changes: Any) -> dict[str, Any]:
    event = {"type": "message", "channel_type": "im", "channel": "D1", "user": "U1"}
    return {"event_id": "Ev1", "event": {**event, "text": "30 pushups &amp; 2 waters", **changes}}


def test_a_direct_message_reaches_the_chat() -> None:
    chat, channel = MagicMock(), MagicMock()
    slack.handle_event(_event(), chat, channel)
    chat.text.assert_called_once_with(channel, "U1", "D1", "30 pushups & 2 waters", "Ev1")


@pytest.mark.parametrize(
    "changes",
    [
        {"bot_id": "B1"},  # our own message: answering it would loop
        {"subtype": "message_changed"},
        {"channel_type": "channel"},
        {"type": "reaction_added"},
        {"text": ""},
    ],
)
def test_other_events_are_ignored(changes: dict[str, Any]) -> None:
    chat = MagicMock()
    assert slack.handle_event(_event(**changes), chat, MagicMock()) == Outcome()
    chat.text.assert_not_called()


def test_a_tap_reaches_the_chat_and_only_news_is_said() -> None:
    chat, channel = MagicMock(), MagicMock()
    payload = {
        "type": "block_actions",
        "user": {"id": "U1"},
        "trigger_id": "t1",
        "container": {"type": "message", "message_ts": "1.2", "channel_id": "D1"},
        "actions": [{"value": "log|water|1|x"}],
    }
    slack.handle_interaction(payload, chat, channel)
    assert chat.press.call_args.args[1:5] == ("U1", "log|water|1|x", "t1", "1.2")
    notify = chat.press.call_args.args[5]
    notify("Logged", True)
    channel.say.assert_not_called()
    notify("Nothing to undo", False)
    channel.say.assert_called_once_with("D1", "Nothing to undo")
    assert slack.handle_interaction({"type": "view_closed"}, chat, channel) == Outcome()
