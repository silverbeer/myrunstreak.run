"""Telegram delivery: what reaches the Bot API, and what an update means (SB-385)."""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from backend import telegram as tg
from backend.chat import ChecklistView, Outcome

VIEW = ChecklistView("Day 5 <b>", ("⬜ Run",), "347 mi & more", ((("Go", "log|water|1|x"),),))


def _channel(seen: list[tuple[str, dict[str, Any]]], reply: dict[str, Any]) -> tg.TelegramChannel:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path.rsplit("/", 1)[1], json.loads(request.content)))
        return httpx.Response(200, json=reply)

    return tg.TelegramChannel("T", "s", transport=httpx.MockTransport(handler))


def test_checklist_is_sent_escaped_with_buttons() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    channel = _channel(seen, {"ok": True, "result": {"message_id": 5}})
    assert channel.send_checklist("42", VIEW, silent=True) == "5"
    method, body = seen[0]
    assert method == "sendMessage" and body["disable_notification"] is True
    assert "Day 5 &lt;b&gt;" in body["text"] and "347 mi &amp; more" in body["text"]
    button = body["reply_markup"]["inline_keyboard"][0][0]
    assert button == {"text": "Go", "callback_data": "log|water|1|x"}


def test_unchanged_edit_is_not_an_error_but_others_are() -> None:
    same = {"ok": False, "description": "Bad Request: message is not modified: x"}
    _channel([], same).edit_checklist("42", "7", VIEW)
    with pytest.raises(tg.TelegramError):
        gone = {"ok": False, "description": "message to edit not found"}
        _channel([], gone).edit_checklist("42", "7", VIEW)


def test_the_token_never_leaks(caplog: pytest.LogCaptureFixture) -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request"})

    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"no route to {request.url}")

    with caplog.at_level(logging.INFO):
        for handler in (refuse, drop):
            channel = tg.TelegramChannel("TOKEN123", "s", transport=httpx.MockTransport(handler))
            with pytest.raises(tg.TelegramError) as exc:
                channel.say("42", "hi")
            assert "TOKEN123" not in str(exc.value)
            assert exc.value.__cause__ is None and exc.value.__context__ is None
    assert "TOKEN123" not in caplog.text


def _press(chat: str = "private") -> dict[str, Any]:
    message = {"message_id": 7, "chat": {"id": 42, "type": chat}}
    query = {"id": "q", "from": {"id": 42}, "data": "d", "message": message}
    return {"update_id": 9, "callback_query": query}


def _text(chat: str = "private") -> dict[str, Any]:
    message = {"from": {"id": 42}, "chat": {"id": 42, "type": chat}, "text": "hi"}
    return {"update_id": 9, "message": message}


def test_updates_reach_the_chat() -> None:
    chat, channel = MagicMock(), MagicMock()
    tg.handle_update(_press(), chat, channel)
    assert chat.press.call_args.args[1:5] == ("42", "d", "9", "7")
    chat.press.call_args.args[5]("Logged", True)
    channel.answer.assert_called_once_with("q", "Logged")
    tg.handle_update(_text(), chat, channel)
    chat.text.assert_called_once_with(channel, "42", "42", "hi", "9")


def test_groups_and_other_updates_are_ignored() -> None:
    chat = MagicMock()
    for update in (_press("group"), _text("group"), {"update_id": 1}):
        assert tg.handle_update(update, chat, MagicMock()) == Outcome()
    chat.press.assert_not_called()
    chat.text.assert_not_called()
