"""Telegram channel: who may act, what a press does, what a message says (SB-385)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from backend import telegram as tg
from backend.auth import authenticate_request
from backend.habits import Checklist, HabitItem, today_local
from backend.jobs import habit_messages
from backend.routes import telegram as route
from fastapi import FastAPI
from fastapi.testclient import TestClient

SECRET = "s" * 32
USER = uuid4()
LINK = {
    "id": "l1",
    "user_id": str(USER),
    "external_id": "42",
    "paused": False,
    "checklist_ref": "7",
    "checklist_day": today_local().isoformat(),
}


def _checklist(run: float | None = None, water: float = 3) -> Checklist:
    items = (
        HabitItem("pushups", 25, 25, 4),
        HabitItem("dog_walk", 1, 1, 1),
        HabitItem("water", water, 8, 0),
    )
    return Checklist(today_local(), 4514, run, items, "345 mi to 20,000 streak miles")


@pytest.fixture
def env() -> Iterator[dict[str, Any]]:
    """handle_update's collaborators, faked at the module boundary."""
    links, habits = MagicMock(), MagicMock()
    links.by_external_id.side_effect = lambda ext: LINK if ext == "42" else None
    links.link.return_value = LINK
    with (
        patch.object(tg, "ChatLinksRepository", return_value=links),
        patch.object(tg, "HabitsRepository", return_value=habits),
        patch.object(tg, "build_checklist", return_value=_checklist()),
        patch.object(tg, "log_habit", return_value=True) as log,
        patch.object(tg, "seed_habits") as seed,
        patch.object(tg, "get_settings", return_value=MagicMock(telegram_webhook_secret=SECRET)),
    ):
        yield {"links": links, "habits": habits, "log": log, "seed": seed, "bot": MagicMock()}


def _press(data: str, sender: int = 42, chat: str = "private") -> dict[str, Any]:
    return {
        "update_id": 9,
        "callback_query": {
            "id": "q",
            "from": {"id": sender},
            "data": data,
            "message": {"message_id": 7, "chat": {"id": sender, "type": chat}},
        },
    }


def _text(text: str, sender: int = 42, chat: str = "private") -> dict[str, Any]:
    return {
        "update_id": 9,
        "message": {"from": {"id": sender}, "chat": {"id": sender, "type": chat}, "text": text},
    }


def _handle(env: dict[str, Any], update: dict[str, Any]) -> tg.Outcome:
    return tg.handle_update(update, MagicMock(), env["bot"])


# ---------------------------------------------------------------- link codes


def test_link_code_round_trips_and_fits_telegram() -> None:
    code = tg.make_link_code(USER, SECRET)
    assert len(code) <= 64 and "=" not in code
    assert tg.read_link_code(code, SECRET) == USER


def test_link_code_rejects_forged_expired_and_garbage() -> None:
    code = tg.make_link_code(USER, SECRET, now=1000)
    assert tg.read_link_code(code, SECRET, now=1000 + tg.LINK_TTL_SECONDS + 1) is None
    assert tg.read_link_code(code, "other", now=1000) is None
    assert tg.read_link_code("A" + code[1:], SECRET, now=1000) is None
    assert tg.read_link_code("not a code é", SECRET) is None
    assert tg.read_link_code("", SECRET) is None


# ---------------------------------------------------------------- rendering


def test_render_open_day() -> None:
    text, keyboard = tg.render(_checklist())
    assert "Day 4,514 is waiting" in text
    assert "⬜ Run" in text
    assert "✅ Push-ups: 25 / 25 · 🔥 4" in text
    assert "⬜ Water: 3 / 8" in text
    assert "345 mi to 20,000 streak miles" in text
    data = [b["callback_data"] for row in keyboard for b in row]
    assert not any("dog_walk" in d for d in data)  # done, nothing left to tap
    assert any(d.startswith("sync|") for d in data)
    assert all(len(d.encode()) <= 64 for d in data)


def test_render_finished_day() -> None:
    text, keyboard = tg.render(_checklist(run=4.5, water=8))
    assert "✅ Run: 4.5 mi" in text and "All done today" in text
    assert "waiting" not in text
    assert not any(b["callback_data"].startswith("sync|") for row in keyboard for b in row)


# ---------------------------------------------------------------- presses


def test_press_logs_and_updates_the_message(env: dict[str, Any]) -> None:
    day = today_local()
    outcome = _handle(env, _press(f"log|pushups|10|{day}"))
    args = env["log"].call_args.args
    assert args[1:] == (USER, "pushups", 10, day, "telegram", "telegram:9")
    env["bot"].answer.assert_called_once_with("q", "Logged 10 push-ups")
    env["bot"].edit.assert_called_once()
    assert outcome.changed == USER


def test_yesterdays_press_counts_for_yesterday(env: dict[str, Any]) -> None:
    yesterday = today_local() - timedelta(days=1)
    _handle(env, _press(f"log|water|1|{yesterday}"))
    assert env["log"].call_args.args[4] == yesterday


@pytest.mark.parametrize("offset", [-2, 1])
def test_press_outside_the_window_is_refused(env: dict[str, Any], offset: int) -> None:
    day = today_local() + timedelta(days=offset)
    assert _handle(env, _press(f"log|water|1|{day}")) == tg.Outcome()
    env["log"].assert_not_called()


@pytest.mark.parametrize("kwargs", [{"sender": 666}, {"chat": "group"}])
def test_strangers_and_groups_cannot_press(env: dict[str, Any], kwargs: dict[str, Any]) -> None:
    assert _handle(env, _press(f"log|water|1|{today_local()}", **kwargs)) == tg.Outcome()
    env["log"].assert_not_called()
    env["bot"].edit.assert_not_called()


@pytest.mark.parametrize("data", ["", "junk", "log|water", "nope|x|2026-13-40"])
def test_junk_buttons_are_answered(env: dict[str, Any], data: str) -> None:
    assert _handle(env, _press(data)) == tg.Outcome()
    env["bot"].answer.assert_called_once()


def test_failed_save_is_reported(env: dict[str, Any]) -> None:
    env["log"].side_effect = RuntimeError("db down")
    assert _handle(env, _press(f"log|water|1|{today_local()}")) == tg.Outcome()
    env["bot"].answer.assert_called_once_with("q", "That didn't save. Try again.")


def test_undo_and_sync(env: dict[str, Any]) -> None:
    env["habits"].undo_last.return_value = {"metric_key": "water", "value": 1}
    _handle(env, _press(f"undo|{today_local()}"))
    env["bot"].answer.assert_called_with("q", "Removed 1 glass of water")
    env["habits"].undo_last.return_value = None
    _handle(env, _press(f"undo|{today_local()}"))
    env["bot"].answer.assert_called_with("q", "Nothing to undo")
    assert _handle(env, _press(f"sync|{today_local()}")).sync == USER


# ---------------------------------------------------------------- text


def test_text_logs_each_habit_once(env: dict[str, Any]) -> None:
    assert _handle(env, _text("30 pushups and 2 waters")).changed == USER
    logged = [(c.args[2], c.args[3], c.args[6]) for c in env["log"].call_args_list]
    assert logged == [("pushups", 30, "telegram:9:0"), ("water", 2, "telegram:9:1")]
    assert "30 push-ups and 2 glasses of water" in env["bot"].send.call_args.args[1]
    env["bot"].edit.assert_called_once()  # today's checklist ticks in place


@pytest.mark.parametrize(
    ("text", "reply"),
    [("pushups", "How many?"), ("5000 pushups", "1 to 1000"), ("hi", "didn't catch")],
)
def test_text_that_cannot_be_logged(env: dict[str, Any], text: str, reply: str) -> None:
    assert _handle(env, _text(text)) == tg.Outcome()
    assert reply in env["bot"].send.call_args.args[1]
    env["log"].assert_not_called()


def test_strangers_are_told_to_connect_and_groups_ignored(env: dict[str, Any]) -> None:
    _handle(env, _text("30 pushups", sender=666))
    env["bot"].send.assert_called_once_with("666", tg.NOT_LINKED)
    env["bot"].reset_mock()
    _handle(env, _text("30 pushups", chat="group"))
    env["bot"].send.assert_not_called()
    env["log"].assert_not_called()


def test_start_links_only_with_a_good_code(env: dict[str, Any]) -> None:
    _handle(env, _text("/start forged", sender=666))
    env["links"].link.assert_not_called()
    _handle(env, _text(f"/start {tg.make_link_code(USER, SECRET)}", sender=666))
    env["links"].link.assert_called_once_with(USER, "666")
    env["seed"].assert_called_once()


def test_commands(env: dict[str, Any]) -> None:
    _handle(env, _text("/pause"))
    env["links"].update.assert_called_with("l1", {"paused": True})
    _handle(env, _text("/resume"))
    env["links"].update.assert_called_with("l1", {"paused": False})
    _handle(env, _text("/target push ups 40"))
    env["habits"].set_target.assert_called_once_with(USER, "pushups", 40)
    _handle(env, _text("/target yoga 4"))
    assert "Try:" in env["bot"].send.call_args.args[1]
    env["habits"].set_target.assert_called_once()


# ---------------------------------------------------------------- client


def test_client_never_leaks_the_token(caplog: pytest.LogCaptureFixture) -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request"})

    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"no route to {request.url}")

    with caplog.at_level(logging.INFO):
        for handler in (refuse, drop):
            client = tg.TelegramClient("TOKEN123", transport=httpx.MockTransport(handler))
            with pytest.raises(tg.TelegramError) as exc:
                client.send("42", "hi")
            assert "TOKEN123" not in str(exc.value)
            assert exc.value.__cause__ is None and exc.value.__context__ is None
    assert "TOKEN123" not in caplog.text


def test_client_ignores_unmodified_edits_and_sends_silently() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        if request.url.path.endswith("editMessageText"):
            body = {"ok": False, "description": "Bad Request: message is not modified: x"}
            return httpx.Response(400, json=body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 5}})

    client = tg.TelegramClient("t", transport=httpx.MockTransport(handler))
    client.edit("42", "7", "same", [])
    assert client.send("42", "hi", silent=True) == "5"
    assert seen[-1]["disable_notification"] is True


def test_after_sync_announces_and_ticks(env: dict[str, Any]) -> None:
    env["links"].by_user.return_value = LINK
    with patch.object(tg, "get_client", return_value=env["bot"]):
        tg.after_sync(MagicMock(), USER, [{"axis": "miles", "threshold": 20000}])
    assert "20,000 streak miles" in env["bot"].send.call_args.args[1]
    assert not env["bot"].send.call_args.kwargs.get("silent")
    env["bot"].edit.assert_called_once()


def test_after_sync_does_nothing_when_unconfigured() -> None:
    supabase = MagicMock()
    with patch.object(tg, "get_client", return_value=None):
        tg.after_sync(supabase, USER, [])
    supabase.table.assert_not_called()


# ---------------------------------------------------------------- routes


@pytest.fixture
def api() -> Iterator[tuple[TestClient, MagicMock]]:
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[authenticate_request] = lambda: USER
    settings = MagicMock(telegram_webhook_secret=SECRET, public_api_url="https://api.example/")
    bot = MagicMock()
    bot.set_up.return_value = "stk_bot"
    with (
        patch.object(route, "get_client", return_value=bot),
        patch.object(route, "get_settings", return_value=settings),
        patch.object(route, "get_supabase_client"),
        patch.object(route, "invalidate_user", AsyncMock()),
    ):
        yield TestClient(app), bot


def test_webhook_requires_the_secret(api: tuple[TestClient, MagicMock]) -> None:
    client, _ = api
    with patch.object(route, "handle_update", return_value=tg.Outcome()) as handle:
        assert client.post("/telegram/webhook", json={}).status_code == 403
        bad = {"X-Telegram-Bot-Api-Secret-Token": "wrong"}
        assert client.post("/telegram/webhook", json={}, headers=bad).status_code == 403
        handle.assert_not_called()
        good = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
        assert client.post("/telegram/webhook", json={}, headers=good).status_code == 200
        handle.side_effect = RuntimeError("boom")
        assert client.post("/telegram/webhook", json={}, headers=good).status_code == 200


def test_webhook_syncs_and_reports_no_run(api: tuple[TestClient, MagicMock]) -> None:
    client, bot = api
    with (
        patch.object(route, "handle_update", return_value=tg.Outcome(sync=USER)),
        patch.object(route, "run_user_sync") as sync,
        patch.object(route, "build_checklist", return_value=_checklist()),
        patch.object(route, "ChatLinksRepository") as links,
    ):
        links.return_value.by_user.return_value = LINK
        headers = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
        client.post("/telegram/webhook", json={}, headers=headers)
    sync.assert_called_once_with(USER)
    assert "No run on SmashRun" in bot.send.call_args.args[1]


def test_create_link_registers_the_webhook(api: tuple[TestClient, MagicMock]) -> None:
    client, bot = api
    url = client.post("/telegram/link").json()["url"]
    bot.set_up.assert_called_once_with("https://api.example/telegram/webhook", SECRET)
    assert url.startswith("https://t.me/stk_bot?start=")
    assert tg.read_link_code(url.split("start=")[1], SECRET) == USER


def test_routes_when_telegram_is_off(api: tuple[TestClient, MagicMock]) -> None:
    client, _ = api
    with patch.object(route, "get_client", return_value=None):
        assert client.get("/telegram/link").json()["available"] is False
        assert client.post("/telegram/link").status_code == 404
        assert client.post("/telegram/webhook", json={}).status_code == 404


# ---------------------------------------------------------------- scheduled


@pytest.mark.parametrize(
    ("when", "checklist", "sent"),
    [
        ("morning", _checklist(), True),
        ("evening", _checklist(), True),
        ("evening", _checklist(run=4.5, water=8), False),
    ],
)
def test_scheduled_messages(when: str, checklist: Checklist, sent: bool) -> None:
    links = MagicMock()
    links.list_scheduled.return_value = [LINK]
    with (
        patch.object(habit_messages, "get_client", return_value=MagicMock()),
        patch.object(habit_messages, "get_supabase_client"),
        patch.object(habit_messages, "ChatLinksRepository", return_value=links),
        patch.object(habit_messages, "build_checklist", return_value=checklist),
        patch.object(habit_messages, "run_user_sync", side_effect=RuntimeError) as sync,
        patch.object(habit_messages, "send_checklist") as send,
    ):
        assert habit_messages.main([when]) == 0
    assert send.called is sent
    assert sync.called is (when == "evening")
    if sent:
        assert send.call_args.kwargs["silent"] is (when == "morning")


def test_scheduled_job_is_quiet_when_unconfigured() -> None:
    with patch.object(habit_messages, "get_client", return_value=None):
        assert habit_messages.main(["morning"]) == 0
    assert habit_messages.main([]) == 2
