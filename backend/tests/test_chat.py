"""The checklist conversation: who may act, and what a tap or message does."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from backend import chat as chat_module
from backend import chat_channels, slack, telegram
from backend.auth import authenticate_request
from backend.chat import (
    LINK_TTL_SECONDS,
    ChannelError,
    Chat,
    Outcome,
    describe,
    make_link_code,
    read_link_code,
    reminder_link,
)
from backend.habits import Checklist, HabitItem, today_local
from backend.jobs import habit_messages
from backend.routes import chat as route
from fastapi import FastAPI
from fastapi.testclient import TestClient

USER = uuid4()
TODAY = today_local()


def _link(channel: str, **changes: Any) -> dict[str, Any]:
    link = {
        "id": f"{channel}-link",
        "user_id": str(USER),
        "channel": channel,
        "external_id": "me",
        "address": f"{channel}-dm",
        "paused": False,
        "reminders": False,
        "checklist_ref": f"{channel}-7",
        "checklist_day": TODAY.isoformat(),
    }
    return {**link, **changes}


def _checklist(run: float | None = None, water: float = 3) -> Checklist:
    items = (
        HabitItem("pushups", 25, 25, 4),
        HabitItem("dog_walk", 1, 1, 1),
        HabitItem("water", water, 8, 0),
    )
    return Checklist(TODAY, 4514, run, items, "345 mi to 20,000 streak miles")


def _channel(name: str, prefix: str = "") -> MagicMock:
    channel = MagicMock(command_prefix=prefix, link_secret=f"{name}-secret")
    channel.name = name
    channel.send_checklist.return_value = "new-ref"
    return channel


@pytest.fixture
def env() -> Iterator[dict[str, Any]]:
    """A chat over both apps, with the database faked at the module boundary."""
    links, habits = MagicMock(), MagicMock()
    both = [_link("telegram"), _link("slack")]
    links.by_external_id.side_effect = lambda channel, ext: (
        next(x for x in both if x["channel"] == channel) if ext == "me" else None
    )
    links.for_user.return_value = both
    links.link.return_value = both[1]
    tg, sl = _channel("telegram", "/"), _channel("slack")
    with (
        patch.object(chat_module, "ChatLinksRepository", return_value=links),
        patch.object(chat_module, "HabitsRepository", return_value=habits),
        patch.object(chat_module, "build_checklist", return_value=_checklist()),
        patch.object(chat_module, "log_habit", return_value=True) as log,
        patch.object(chat_module, "seed_habits") as seed,
    ):
        yield {
            "chat": Chat(MagicMock(), {"telegram": tg, "slack": sl}),
            "links": links,
            "habits": habits,
            "log": log,
            "seed": seed,
            "tg": tg,
            "sl": sl,
            "notify": MagicMock(),
        }


def _press(env: dict[str, Any], data: str, who: str = "me") -> Outcome:
    return env["chat"].press(env["sl"], who, data, "ev", "slack-7", env["notify"])


def _say(env: dict[str, Any], text: str, who: str = "me") -> Outcome:
    return env["chat"].text(env["sl"], who, "D-new", text, "ev")


# ---------------------------------------------------------------- link codes


def test_link_code_round_trips_and_survives_retyping() -> None:
    channel = _channel("slack")
    code = make_link_code(USER, channel)
    assert len(code) <= 64 and code.isalnum()
    assert read_link_code(code, channel) == USER
    assert read_link_code(code.lower(), channel) == USER


def test_link_code_rejects_forged_expired_and_other_apps() -> None:
    channel = _channel("slack")
    code = make_link_code(USER, channel, now=1000)
    assert read_link_code(code, channel, now=1000) == USER
    assert read_link_code(code, channel, now=1001 + LINK_TTL_SECONDS) is None
    other = _channel("telegram")
    other.link_secret = channel.link_secret
    assert read_link_code(code, other, now=1000) is None
    flipped = ("B" if code[0] == "A" else "A") + code[1:]
    assert read_link_code(flipped, channel, now=1000) is None
    for junk in ("", "nope", "é", "1" * 58):
        assert read_link_code(junk, channel) is None


# ---------------------------------------------------------------- words


def test_open_day() -> None:
    view = describe(_checklist())
    assert "Day 4,514 is waiting" in view.title
    assert view.lines[:2] == ("⬜ Run", "✅ Push-ups: 25 / 25 · 🔥 4")
    assert "⬜ Water: 3 / 8" in view.lines
    assert view.footer == "345 mi to 20,000 streak miles"
    data = [d for row in view.buttons for _, d in row]
    assert not any("dog_walk" in d for d in data)  # done, nothing left to tap
    assert any(d.startswith("sync|") for d in data)
    assert all(len(d.encode()) <= 64 for d in data)  # Telegram's limit


def test_finished_day() -> None:
    view = describe(_checklist(run=4.5, water=8))
    assert "✅ Run: 4.5 mi" in view.lines and "🎉 All done today." in view.lines
    assert "waiting" not in view.title
    assert not any(d.startswith("sync|") for row in view.buttons for _, d in row)


# ---------------------------------------------------------------- taps


def test_a_tap_logs_and_updates_both_apps(env: dict[str, Any]) -> None:
    assert _press(env, f"log|pushups|10|{TODAY}").changed == USER
    assert env["log"].call_args.args[1:] == (USER, "pushups", 10, TODAY, "slack", "slack:ev")
    env["notify"].assert_called_once_with("Logged 10 push-ups", True)
    assert env["sl"].edit_checklist.call_count == 1
    assert env["sl"].edit_checklist.call_args.args[:2] == ("slack-dm", "slack-7")
    assert env["tg"].edit_checklist.call_args.args[:2] == ("telegram-dm", "telegram-7")


def test_one_app_failing_does_not_lose_the_tap(env: dict[str, Any]) -> None:
    env["tg"].edit_checklist.side_effect = ChannelError("down")
    env["sl"].edit_checklist.side_effect = ChannelError("down")
    assert _press(env, f"log|water|1|{TODAY}").changed == USER


def test_yesterdays_tap_counts_for_yesterday(env: dict[str, Any]) -> None:
    yesterday = TODAY - timedelta(days=1)
    _press(env, f"log|water|1|{yesterday}")
    assert env["log"].call_args.args[4] == yesterday
    env["tg"].edit_checklist.assert_not_called()  # it shows today


@pytest.mark.parametrize("offset", [-2, 1])
def test_a_tap_outside_the_window_is_refused(env: dict[str, Any], offset: int) -> None:
    assert _press(env, f"log|water|1|{TODAY + timedelta(days=offset)}") == Outcome()
    env["log"].assert_not_called()


def test_strangers_cannot_tap(env: dict[str, Any]) -> None:
    assert _press(env, f"log|water|1|{TODAY}", who="stranger") == Outcome()
    env["log"].assert_not_called()
    env["sl"].edit_checklist.assert_not_called()


@pytest.mark.parametrize("data", ["", "junk", "log|water", "nope|x|2026-13-40", f"nope|{TODAY}"])
def test_junk_buttons_are_answered(env: dict[str, Any], data: str) -> None:
    assert _press(env, data) == Outcome()
    env["notify"].assert_called_once()


def test_a_failed_save_is_reported(env: dict[str, Any]) -> None:
    env["log"].side_effect = RuntimeError("db down")
    assert _press(env, f"log|water|1|{TODAY}") == Outcome()
    env["notify"].assert_called_once_with("That didn't save. Try again.", False)


def test_undo_reaches_entries_from_either_app(env: dict[str, Any]) -> None:
    env["habits"].undo_last.return_value = {"metric_key": "water", "value": 1}
    assert _press(env, f"undo|{TODAY}").changed == USER
    env["habits"].undo_last.assert_called_with(USER, ("telegram", "slack"), TODAY)
    env["notify"].assert_called_with("Removed 1 glass of water", True)
    env["habits"].undo_last.return_value = None
    assert _press(env, f"undo|{TODAY}") == Outcome()
    env["notify"].assert_called_with("Nothing to undo", False)


def test_sync_is_left_to_the_caller(env: dict[str, Any]) -> None:
    assert _press(env, f"sync|{TODAY}").sync == USER


# ---------------------------------------------------------------- text


def test_text_logs_each_habit_and_updates_both_apps(env: dict[str, Any]) -> None:
    assert _say(env, "30 pushups and 2 waters").changed == USER
    logged = [(c.args[2], c.args[3], c.args[6]) for c in env["log"].call_args_list]
    assert logged == [("pushups", 30, "slack:ev:0"), ("water", 2, "slack:ev:1")]
    assert "30 push-ups and 2 glasses of water" in env["sl"].say.call_args.args[1]
    env["sl"].edit_checklist.assert_called_once()
    env["tg"].edit_checklist.assert_called_once()


def test_a_resent_message_is_not_answered_twice(env: dict[str, Any]) -> None:
    env["log"].return_value = False
    assert _say(env, "2 waters") == Outcome()
    env["sl"].say.assert_not_called()


@pytest.mark.parametrize(
    ("text", "reply"),
    [("pushups", "How many?"), ("5000 pushups", "1 to 1000"), ("hi", "didn't catch")],
)
def test_text_that_cannot_be_logged(env: dict[str, Any], text: str, reply: str) -> None:
    assert _say(env, text) == Outcome()
    assert reply in env["sl"].say.call_args.args[1]
    env["log"].assert_not_called()


def test_strangers_are_told_how_to_connect(env: dict[str, Any]) -> None:
    _say(env, "30 pushups", who="stranger")
    address, text = env["sl"].say.call_args.args
    assert address == "D-new" and "Connect Slack" in text
    env["log"].assert_not_called()


def test_connect_needs_a_good_code(env: dict[str, Any]) -> None:
    _say(env, "connect forged", who="new")
    env["links"].link.assert_not_called()
    _say(env, f"connect `{make_link_code(USER, env['sl'])}`", who="new")
    env["links"].link.assert_called_once_with(USER, "slack", "new", "D-new")
    env["seed"].assert_called_once()
    env["sl"].send_checklist.assert_called_once()


def test_commands_work_with_and_without_a_slash(env: dict[str, Any]) -> None:
    for text in ("today", "/today", "Today"):
        _say(env, text)
    assert env["sl"].send_checklist.call_count == 3
    _say(env, "pause")
    env["links"].set_paused.assert_called_with(USER, True)
    _say(env, "/resume")
    env["links"].set_paused.assert_called_with(USER, False)
    _say(env, "reminders")
    env["links"].choose_reminders.assert_called_once_with(USER, "slack")
    _say(env, "target push ups 40")
    env["habits"].set_target.assert_called_once_with(USER, "pushups", 40)
    _say(env, "target yoga 4")
    assert "Try:" in env["sl"].say.call_args.args[1]


def test_a_sentence_starting_with_a_command_word_is_a_log(env: dict[str, Any]) -> None:
    assert _say(env, "today I did 30 pushups").changed == USER


# ---------------------------------------------------------------- reminders


def test_one_app_gets_reminders() -> None:
    tg, sl = _link("telegram"), _link("slack")
    assert reminder_link([sl, tg]) is tg  # the default
    assert reminder_link([sl]) is sl
    chosen = _link("slack", reminders=True)
    assert reminder_link([tg, chosen]) is chosen
    assert reminder_link([]) is None


def test_after_sync_ticks_everywhere_and_announces_once(env: dict[str, Any]) -> None:
    with patch.object(chat_channels, "open_chat", return_value=env["chat"]):
        chat_channels.after_sync(MagicMock(), USER, [{"axis": "miles", "threshold": 20000}])
    env["tg"].edit_checklist.assert_called_once()
    env["sl"].edit_checklist.assert_called_once()
    assert "20,000 streak miles" in env["tg"].say.call_args.kwargs["title"]
    assert not env["tg"].say.call_args.kwargs.get("silent")
    env["sl"].say.assert_not_called()


def test_after_sync_does_nothing_when_no_app_is_configured() -> None:
    supabase = MagicMock()
    with (
        patch.object(telegram, "get_channel", return_value=None),
        patch.object(slack, "get_channel", return_value=None),
    ):
        chat_channels.after_sync(supabase, USER, [])
    supabase.table.assert_not_called()


@pytest.mark.parametrize(
    ("when", "checklist", "sent"),
    [
        ("morning", _checklist(), True),
        ("evening", _checklist(), True),
        ("evening", _checklist(run=4.5, water=8), False),
    ],
)
def test_scheduled_messages(
    env: dict[str, Any], when: str, checklist: Checklist, sent: bool
) -> None:
    env["links"].list_all.return_value = [_link("slack"), _link("telegram")]
    with (
        patch.object(habit_messages, "open_chat", return_value=env["chat"]),
        patch.object(habit_messages, "get_supabase_client"),
        patch.object(habit_messages, "build_checklist", return_value=checklist),
        patch.object(habit_messages, "run_user_sync", side_effect=RuntimeError) as sync,
    ):
        assert habit_messages.main([when]) == 0
    assert env["tg"].send_checklist.called is sent
    env["sl"].send_checklist.assert_not_called()  # never both
    assert sync.called is (when == "evening")
    if sent:
        assert env["tg"].send_checklist.call_args.args[2] is (when == "morning")


def test_paused_users_get_nothing(env: dict[str, Any]) -> None:
    env["links"].list_all.return_value = [_link("telegram", paused=True)]
    with (
        patch.object(habit_messages, "open_chat", return_value=env["chat"]),
        patch.object(habit_messages, "get_supabase_client"),
    ):
        assert habit_messages.main(["morning"]) == 0
    env["tg"].send_checklist.assert_not_called()


def test_the_job_is_quiet_when_unconfigured() -> None:
    with (
        patch.object(habit_messages, "open_chat", return_value=None),
        patch.object(habit_messages, "get_supabase_client"),
    ):
        assert habit_messages.main(["morning"]) == 0
    assert habit_messages.main([]) == 2


# ---------------------------------------------------------------- routes


@pytest.fixture
def api(env: dict[str, Any]) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[authenticate_request] = lambda: USER
    settings = MagicMock(public_api_url="https://api.example/")
    tg = MagicMock(spec=telegram.TelegramChannel, link_secret="tg-secret")
    tg.name, tg.set_up.return_value = "telegram", "stk_bot"
    env["sl"].link_secret, env["sl"].bot_name.return_value = "sl-secret", "myrunstreak"
    with (
        patch.object(route.telegram, "get_channel", return_value=tg),
        patch.object(route.slack, "get_channel", return_value=env["sl"]),
        patch.object(route, "open_chat", return_value=env["chat"]),
        patch.object(route, "get_settings", return_value=settings),
        patch.object(route, "get_supabase_client"),
        patch.object(route, "ChatLinksRepository", return_value=env["links"]),
        patch.object(route, "invalidate_user", AsyncMock()) as invalidate,
    ):
        env["api_tg"], env["invalidate"] = tg, invalidate
        yield TestClient(app)


def test_link_status_and_reminder_choice(api: TestClient, env: dict[str, Any]) -> None:
    tg, sl = api.get("/chat/links").json()
    assert (tg["channel"], tg["available"], tg["reminders"]) == ("telegram", True, True)
    assert (sl["channel"], sl["connected"], sl["reminders"]) == ("slack", True, False)
    assert api.put("/chat/reminders", json={"channel": "slack"}).status_code == 204
    env["links"].choose_reminders.assert_called_once_with(USER, "slack")
    env["links"].for_user.return_value = []
    assert api.put("/chat/reminders", json={"channel": "slack"}).status_code == 409
    assert api.put("/chat/reminders", json={"channel": "irc"}).status_code == 422
    assert api.delete("/chat/slack/link").status_code == 204
    env["links"].unlink.assert_called_once_with(USER, "slack")


def test_connecting_each_app(api: TestClient, env: dict[str, Any]) -> None:
    url = api.post("/chat/telegram/link").json()["url"]
    env["api_tg"].set_up.assert_called_once_with("https://api.example/telegram/webhook")
    assert url.startswith("https://t.me/stk_bot?start=")
    assert read_link_code(url.split("start=")[1], env["api_tg"]) == USER
    how = api.post("/chat/slack/link").json()
    assert how["bot"] == "myrunstreak"
    assert read_link_code(how["message"].removeprefix("connect "), env["sl"]) == USER
    env["sl"].bot_name.side_effect = ChannelError("down")
    assert api.post("/chat/slack/link").status_code == 502


def test_telegram_webhook_needs_its_secret(api: TestClient) -> None:
    with patch.object(route.telegram, "handle_update", return_value=Outcome()) as handle:
        for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
            assert api.post("/telegram/webhook", json={}, headers=headers).status_code == 403
        handle.assert_not_called()
        good = {"X-Telegram-Bot-Api-Secret-Token": "tg-secret"}
        assert api.post("/telegram/webhook", json={}, headers=good).status_code == 200
        handle.assert_called_once()
        handle.side_effect = RuntimeError("boom")
        assert api.post("/telegram/webhook", json={}, headers=good).status_code == 200


def _signed(body: bytes, secret: str = "sl-secret") -> dict[str, str]:
    stamp = str(int(time.time()))
    mac = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256)
    return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": f"v0={mac.hexdigest()}"}


def test_slack_needs_a_signature(api: TestClient) -> None:
    body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
    for path in ("/slack/events", "/slack/interactions"):
        assert api.post(path, content=body).status_code == 403
        assert api.post(path, content=body, headers=_signed(body, "wrong")).status_code == 403
    ok = api.post("/slack/events", content=body, headers=_signed(body))
    assert ok.json() == {"challenge": "abc"}


def test_slack_message_and_tap_end_to_end(api: TestClient, env: dict[str, Any]) -> None:
    event = {"type": "message", "channel_type": "im", "channel": "D1", "user": "me"}
    message = {"type": "event_callback", "event_id": "E", "event": {**event, "text": "2 waters"}}
    body = json.dumps(message).encode()
    assert api.post("/slack/events", content=body, headers=_signed(body)).status_code == 200
    assert env["log"].call_args.args[2:4] == ("water", 2)

    tap = {
        "type": "block_actions",
        "user": {"id": "me"},
        "trigger_id": "t",
        "container": {"message_ts": "1.2", "channel_id": "D1"},
        "actions": [{"value": f"log|pushups|25|{TODAY}"}],
    }
    body = urlencode({"payload": json.dumps(tap)}).encode()
    reply = api.post("/slack/interactions", content=body, headers=_signed(body))
    assert reply.status_code == 200 and reply.content == b""
    assert env["log"].call_args.args[2:4] == ("pushups", 25)
    env["invalidate"].assert_awaited_with(USER)


def test_sync_tap_reports_no_run(api: TestClient, env: dict[str, Any]) -> None:
    good = {"X-Telegram-Bot-Api-Secret-Token": "tg-secret"}
    with (
        patch.object(route.telegram, "handle_update", return_value=Outcome(sync=USER)),
        patch.object(route, "run_user_sync") as sync,
        patch.object(route, "build_checklist", return_value=_checklist()),
    ):
        api.post("/telegram/webhook", json={}, headers=good)
    sync.assert_called_once_with(USER)
    assert "No run on SmashRun" in env["tg"].say.call_args.args[1]


def test_everything_is_404_or_unavailable_when_off(api: TestClient) -> None:
    with (
        patch.object(route.telegram, "get_channel", return_value=None),
        patch.object(route.slack, "get_channel", return_value=None),
        patch.object(route, "open_chat", return_value=None),
    ):
        assert [x["available"] for x in api.get("/chat/links").json()] == [False, False]
        for path in ("/chat/slack/link", "/chat/telegram/link", "/telegram/webhook"):
            assert api.post(path, json={}).status_code == 404
        assert api.post("/slack/events", json={}).status_code == 404
