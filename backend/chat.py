"""The habit checklist as a conversation, whichever app it happens in (SB-2339).

A ``Channel`` knows how to deliver messages in one app. ``Chat`` decides what is
said and what a tap or a typed message does, so the apps cannot drift apart.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Protocol
from uuid import UUID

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

# Every app, in the order that gets reminders when the user has not chosen.
CHANNELS = ("telegram", "slack")
LABELS = {"telegram": "Telegram", "slack": "Slack"}
LINK_TTL_SECONDS = 600
COMMANDS = {
    "today": "Show today's checklist",
    "target": "Change a daily target: target water 10",
    "reminders": "Send scheduled messages to this app",
    "pause": "Stop scheduled messages",
    "resume": "Start them again",
    "help": "What you can type",
}


class ChannelError(Exception):
    """A message could not be delivered."""


@dataclass(frozen=True)
class ChecklistView:
    """A checklist as words and buttons, before an app's own formatting."""

    title: str
    lines: tuple[str, ...]
    footer: str
    buttons: tuple[tuple[tuple[str, str], ...], ...]  # rows of (label, press data)


class Channel(Protocol):
    name: str
    command_prefix: str  # Slack keeps "/" for itself
    link_secret: str

    def say(self, address: str, text: str, title: str = "", silent: bool = False) -> None: ...

    def send_checklist(self, address: str, view: ChecklistView, silent: bool) -> str:
        """Send it; return a reference that ``edit_checklist`` accepts."""
        ...

    def edit_checklist(self, address: str, ref: str, view: ChecklistView) -> None: ...


@dataclass(frozen=True)
class Outcome:
    """What the caller still has to do after a message or tap."""

    changed: UUID | None = None  # this user's data changed; drop their cache
    sync: UUID | None = None  # this user asked for a run sync


# Called with a notice and whether the updated checklist already shows it.
Notify = Callable[[str, bool], None]


# ---------------------------------------------------------------- link codes


def _mac(payload: bytes, channel: Channel) -> bytes:
    message = f"{channel.name}-link:".encode() + payload
    return hmac.new(channel.link_secret.encode(), message, hashlib.sha256).digest()[:16]


def make_link_code(user_id: UUID, channel: Channel, now: float | None = None) -> str:
    """A short-lived signed code that proves who is connecting.

    Base32, because chat apps turn "_" and "--" into formatting. 58 characters;
    Telegram allows 64.
    """
    expires = int((now or time.time()) + LINK_TTL_SECONDS)
    payload = user_id.bytes + expires.to_bytes(4, "big")
    return base64.b32encode(payload + _mac(payload, channel)).decode().rstrip("=")


def read_link_code(code: str, channel: Channel, now: float | None = None) -> UUID | None:
    """The user a code was made for, or None if it is forged or expired."""
    try:
        raw = base64.b32decode(code + "=" * (-len(code) % 8), casefold=True)
    except (binascii.Error, ValueError):
        return None
    payload, mac = raw[:20], raw[20:]
    if len(raw) != 36 or not hmac.compare_digest(mac, _mac(payload, channel)):
        return None
    if int.from_bytes(payload[16:], "big") < (now or time.time()):
        return None
    return UUID(bytes=payload[:16])


# ---------------------------------------------------------------- words


def describe(checklist: Checklist) -> ChecklistView:
    ran = checklist.run_miles is not None
    waiting = "" if ran else " is waiting"
    title = f"{checklist.day:%A, %b} {checklist.day.day} · Day {checklist.streak_day:,}{waiting}"
    lines = [f"✅ Run: {checklist.run_miles:.1f} mi" if ran else "⬜ Run"]
    for item in checklist.items:
        line = f"{'✅' if item.done else '⬜'} {KINDS[item.key].label}"
        if item.target > 1 or item.total > 1:
            line += f": {item.total:g} / {item.target:g}"
        if item.streak > 1:
            line += f" · 🔥 {item.streak}"
        lines.append(line)
    if checklist.all_done:
        lines += ["", "🎉 All done today."]

    stamp = checklist.day.isoformat()
    buttons = [
        (
            f"{KINDS[i.key].emoji} +{n} {KINDS[i.key].label.lower()}"
            if i.target > 1
            else f"{KINDS[i.key].emoji} {KINDS[i.key].label}",
            f"log|{i.key}|{n}|{stamp}",
        )
        for i in checklist.items
        if not (i.done and i.target == 1)
        for n in KINDS[i.key].quick_adds
    ]
    rows = [tuple(buttons[n : n + 2]) for n in range(0, len(buttons), 2)]
    tools = [("↩️ Undo", f"undo|{stamp}")]
    if not ran:
        tools.append(("🔄 Sync run", f"sync|{stamp}"))
    return ChecklistView(title, tuple(lines), checklist.milestone or "", (*rows, tuple(tools)))


def help_text(channel: Channel) -> str:
    p = channel.command_prefix
    return (
        "Tap a button, or type what you did:\n"
        "• 30 pushups\n• walked the dogs\n• 2 waters\n\n"
        f"{p}today shows the checklist\n"
        f"{p}target water 10 changes a target (0 turns a habit off)\n"
        f"{p}reminders sends the scheduled messages to this app\n"
        f"{p}pause and {p}resume control the scheduled messages"
    )


def reminder_link(links: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one link that gets scheduled messages: the chosen one, or the default."""
    return min(
        links, key=lambda x: (not x["reminders"], CHANNELS.index(x["channel"])), default=None
    )


# ---------------------------------------------------------------- conversation

# Quick taps are handled in parallel. Without this, the slower one could redraw
# the checklist as it was before the other. One backend replica, so a process
# lock is enough.
_locks: defaultdict[UUID, threading.RLock] = defaultdict(threading.RLock)


class Chat:
    def __init__(self, supabase: Client, channels: dict[str, Channel]):
        self.supabase = supabase
        self.channels = channels
        self.links = ChatLinksRepository(supabase)

    def user_links(self, user_id: UUID) -> list[dict[str, Any]]:
        """The user's links in apps that are switched on here."""
        return [x for x in self.links.for_user(user_id) if x["channel"] in self.channels]

    def send_checklist(self, link: dict[str, Any], day: date, silent: bool) -> None:
        """Send a fresh checklist and make it the one that later logs update."""
        view = describe(build_checklist(self.supabase, UUID(link["user_id"]), day))
        ref = self.channels[link["channel"]].send_checklist(link["address"], view, silent)
        self.links.set_checklist(link["id"], ref, day)

    def refresh(self, user_id: UUID, day: date, skip: tuple[str, str] | None = None) -> None:
        """Redraw the day's checklist in every app, except the ``(app, ref)`` just drawn."""
        with _locks[user_id]:
            shown = [
                x
                for x in self.user_links(user_id)
                if x["checklist_ref"]
                and x["checklist_day"] == day.isoformat()
                and (x["channel"], x["checklist_ref"]) != skip
            ]
            if not shown:
                return
            view = describe(build_checklist(self.supabase, user_id, day))
            for link in shown:
                try:
                    self.channels[link["channel"]].edit_checklist(
                        link["address"], link["checklist_ref"], view
                    )
                except ChannelError as exc:
                    logger.warning(f"Checklist refresh failed: {exc}")

    def announce(self, user_id: UUID, milestones: list[dict[str, Any]]) -> None:
        """Celebrate new milestones, once, where the user gets reminders."""
        link = reminder_link(self.user_links(user_id)) if milestones else None
        if link is None:
            return
        for m in milestones:
            axis, n = m["axis"], m["threshold"]
            what = f"{n:,} streak miles" if axis == "miles" else f"Day {n:,}"
            self.channels[link["channel"]].say(
                link["address"], "Milestone reached.", title=f"🎉🔥 {what}! 🔥🎉"
            )

    # ------------------------------------------------------------ taps

    def press(
        self, channel: Channel, external_id: str, data: str, event_id: str, ref: str, notify: Notify
    ) -> Outcome:
        """Act on a tapped button of the checklist message ``ref``."""
        link = self.links.by_external_id(channel.name, external_id)
        if link is None:
            notify("This chat isn't connected.", False)
            return Outcome()

        user_id = UUID(link["user_id"])
        today_command = f"{channel.command_prefix}today"
        stale = f"This button no longer works. Send {today_command}."
        action, *args = data.split("|")
        try:
            day = date.fromisoformat(args[-1])
        except (IndexError, ValueError):
            notify(stale, False)
            return Outcome()
        # Yesterday stays open so a late tap counts for the day it belongs to.
        if not today_local() - timedelta(days=1) <= day <= today_local():
            notify(f"That day is closed. Send {today_command}.", False)
            return Outcome()
        if action == "sync":
            notify("Syncing…", False)
            return Outcome(sync=user_id)

        with _locks[user_id]:
            try:
                if action == "log" and len(args) == 3:
                    key, amount = args[0], int(args[1])
                    external = f"{channel.name}:{event_id}"
                    log_habit(self.supabase, user_id, key, amount, day, channel.name, external)
                    notify(f"Logged {KINDS[key].amount(amount)}", True)
                elif action == "undo":
                    # Any app's entry: the checklist shows them all as one total.
                    undone = HabitsRepository(self.supabase).undo_last(user_id, CHANNELS, day)
                    if undone is None:
                        notify("Nothing to undo", False)
                        return Outcome()
                    amount_undone = float(undone["value"])
                    notify(f"Removed {KINDS[undone['metric_key']].amount(amount_undone)}", True)
                else:
                    notify(stale, False)
                    return Outcome()
            except ChannelError as exc:
                logger.warning(f"Notice failed: {exc}")  # saved; still redraw below
            except Exception as exc:  # noqa: BLE001 — a lost tap must say so
                logger.error(f"{channel.name} {action} failed for {user_id}: {type(exc).__name__}")
                notify("That didn't save. Try again.", False)
                return Outcome()

            try:
                view = describe(build_checklist(self.supabase, user_id, day))
                channel.edit_checklist(link["address"], ref, view)
            except ChannelError as exc:
                logger.warning(f"Checklist update failed: {exc}")
            self.refresh(user_id, day, skip=(channel.name, ref))
        return Outcome(changed=user_id)

    # ------------------------------------------------------------ text

    def text(
        self, channel: Channel, external_id: str, address: str, text: str, event_id: str
    ) -> Outcome:
        """Act on a typed message: a command, or habits to log."""
        first, _, rest = text.strip().partition(" ")
        rest = rest.strip()
        command = first.split("@")[0].lower().removeprefix("/")

        if command in ("start", "connect") and rest:
            self._connect(channel, external_id, address, rest)
            return Outcome()

        link = self.links.by_external_id(channel.name, external_id)
        if link is None:
            channel.say(
                address,
                "This chat isn't connected yet. Open myrunstreak.run, go to Settings, "
                f"and choose Connect {LABELS[channel.name]}.",
            )
            return Outcome()

        user_id = UUID(link["user_id"])
        # A bare word is a command only by itself: "today I did 30 pushups" is a log.
        if first.startswith("/") or (command in COMMANDS and not rest) or command == "target":
            return self._command(channel, link, user_id, command, rest)
        return self._log_text(channel, link, user_id, text, event_id)

    def _connect(self, channel: Channel, external_id: str, address: str, code: str) -> None:
        user_id = read_link_code(code.strip("`* "), channel)
        if user_id is None:
            channel.say(address, "That code has expired. Get a new one from Settings.")
            return
        link = self.links.link(user_id, channel.name, external_id, address)
        seed_habits(self.supabase, user_id)
        channel.say(address, help_text(channel), title="Connected.")
        self.send_checklist(link, today_local(), silent=True)

    def _command(
        self, channel: Channel, link: dict[str, Any], user_id: UUID, command: str, rest: str
    ) -> Outcome:
        address, prefix = link["address"], channel.command_prefix
        if command == "today":
            self.send_checklist(link, today_local(), silent=True)
        elif command == "pause":
            self.links.set_paused(user_id, True)
            channel.say(
                address,
                f"Paused. You can still log here; {prefix}resume brings the messages back.",
            )
        elif command == "resume":
            self.links.set_paused(user_id, False)
            channel.say(address, "Scheduled messages are back on.")
        elif command == "reminders":
            self.links.choose_reminders(user_id, channel.name)
            channel.say(address, "Scheduled messages will come here, and only here.")
        elif command == "target":
            name, _, number = rest.rpartition(" ")
            key = match_habit(name)
            if key is None or not number.isdecimal() or int(number) > KINDS[key].max_per_log:
                channel.say(address, f"Try: {prefix}target pushups 30")
                return Outcome()
            HabitsRepository(self.supabase).set_target(user_id, key, int(number))
            self.send_checklist(link, today_local(), silent=True)
            return Outcome(changed=user_id)
        else:
            channel.say(address, help_text(channel))
        return Outcome()

    def _log_text(
        self, channel: Channel, link: dict[str, Any], user_id: UUID, text: str, event_id: str
    ) -> Outcome:
        address, parsed, today = link["address"], parse_log(text), today_local()
        if parsed.needs_amount:
            channel.say(address, f"How many? Try: 20 {KINDS[parsed.needs_amount].plural}")
            return Outcome()
        if parsed.too_many:
            kind = KINDS[parsed.too_many]
            channel.say(address, f"I take 1 to {kind.amount(kind.max_per_log)} at a time.")
            return Outcome()
        if not parsed.logs:
            channel.say(address, f"I didn't catch that.\n\n{help_text(channel)}")
            return Outcome()

        try:
            new = [
                log_habit(
                    self.supabase,
                    user_id,
                    key,
                    amount,
                    today,
                    channel.name,
                    f"{channel.name}:{event_id}:{i}",
                )
                for i, (key, amount) in enumerate(parsed.logs)
            ]
        except Exception as exc:  # noqa: BLE001 — a lost message must say so
            logger.error(f"{channel.name} text log failed for {user_id}: {type(exc).__name__}")
            channel.say(
                address,
                f"That didn't all save. Check {channel.command_prefix}today before trying again.",
            )
            return Outcome(changed=user_id)
        if not any(new):
            return Outcome()  # the app resent a message we already handled

        done = " and ".join(KINDS[k].amount(n) for k, n in parsed.logs)
        try:
            channel.say(address, f"Logged {done}.", silent=True)
            if link["checklist_day"] != today.isoformat():
                self.send_checklist(link, today, silent=True)
        except ChannelError as exc:
            logger.warning(f"Reply failed: {exc}")
        self.refresh(user_id, today)
        return Outcome(changed=user_id)
