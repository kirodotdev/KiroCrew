"""A chat schedules wake-ups for itself: rights, ids, the second cron store and the fire.

The chat itself is a recorder here (``inbox_worker._receive``); what a real chat does with
the event is ``test_inbox_worker.py``'s. Everything else is real: the inbox store, the cron
engine on its own store, the signatures.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.dashboard.handlers import automation as handler
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Chat:
    """What the chat took, and what it answers next."""

    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        self.taken.append({"event": message.event, "delivery_id": message.delivery_id, **kw})
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


def _orch() -> Any:
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    return SimpleNamespace(dashboard_state=state)


async def _wakes() -> ChatWakes:
    wakes = ChatWakes(_orch(), ENTRY)
    await wakes.start()
    return wakes


# ── Rights ──


def test_an_event_is_a_pure_function_of_its_occurrence(key: None) -> None:
    one = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    two = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert one == two
    assert one["type"] == "kiro.schedule.due"
    assert wake_rights.event_follows(CHAT.inbox, one) is True


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e["data"].update(text="other"),
        lambda e: e["data"].update(follows=False),
        lambda e: e["data"].update(due=61.0),
        lambda e: e.update(id="sch_j_120"),
        lambda e: e["data"].pop("mac"),
    ],
)
def test_a_changed_event_gives_no_right(key: None, change: Any) -> None:
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    change(event)
    assert wake_rights.event_follows(CHAT.inbox, event) is not True


def test_an_event_from_another_chat_gives_no_right(key: None) -> None:
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    other = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
    assert wake_rights.event_follows(other.inbox, event) is None


def test_no_key_means_no_right(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> bytes:
        raise RuntimeError("no key")

    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", missing)
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert event["data"]["follows"] is False
    assert wake_rights.sign_grant(CHAT.inbox, "n", [], follows=True).startswith("w1:0:")


def test_a_schedule_signature_covers_its_text_and_time(key: None) -> None:
    rule = ["at", None, 100.0, None, ""]
    header = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check", rule], follows=True)
    assert wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["check", rule]) is True
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["other", rule])
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["check", ["at"]])
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake b", ["check", rule])
    flipped = header.replace(":1:", ":0:")
    assert not wake_rights.grant_follows(flipped, CHAT.inbox, "wake a", ["check", rule])
    no = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check", rule], follows=False)
    assert not wake_rights.grant_follows(no, CHAT.inbox, "wake a", ["check", rule])


def test_a_match_event_is_signed_and_its_type_is_covered(key: None) -> None:
    event = wake_rights.signed_event(
        CHAT.inbox, "evt_s_1", 60.0, "pr changed", follows=True, kind=wake_rights.MATCH_TYPE
    )
    assert wake_rights.event_follows(CHAT.inbox, event) is True
    event["type"] = wake_rights.WAKE_TYPE
    assert wake_rights.event_follows(CHAT.inbox, event) is None
    with pytest.raises(ValueError):
        wake_rights.signed_event(CHAT.inbox, "x", 1.0, "t", follows=True, kind="other")


# ── Ids and times ──


def test_an_occurrence_keeps_its_number() -> None:
    sched = SimpleNamespace(kind="at", at_ts=1234.5, every_secs=None, cron_expr=None)
    job = SimpleNamespace(schedule=sched, last_run_ts=None, created_ts=10.0)
    assert chat_wakes.occurrence(job, 1.0) == chat_wakes.occurrence(job, 99.0) == 1234
    job.schedule = SimpleNamespace(kind="every", at_ts=None, every_secs=60, cron_expr=None)
    assert chat_wakes.occurrence(job, 500.0) == 70
    job.last_run_ts = 100.0
    assert chat_wakes.occurrence(job, 500.0) == 160
    job.schedule = SimpleNamespace(kind="cron", at_ts=None, every_secs=None, cron_expr="* * * * *")
    assert chat_wakes.occurrence(job, 125.0) == chat_wakes.occurrence(job, 179.0) == 120


def test_a_conversation_name_reads_back() -> None:
    assert chat_wakes.conversation_in(CHAT.inbox) == CHAT
    assert chat_wakes.conversation_in("other") is None
    assert chat_wakes.conversation_in("wakes:[1,2]") is None


@pytest.mark.parametrize(
    "body, want",
    [
        ({"in_seconds": 60}, "at_ts"),
        ({"at": datetime.fromtimestamp(time.time() + 86400, timezone.utc).isoformat()}, "at_ts"),
        ({"every_seconds": 3600}, "every_secs"),
        ({"cron": "0 9 * * *", "timezone": "Europe/Berlin"}, "cron_expr"),
        ({}, "Give one"),
        ({"in_seconds": 60, "cron": "0 9 * * *"}, "Give one"),
        ({"in_seconds": 5}, "15 seconds"),
        ({"every_seconds": 30}, "at least 60"),
        ({"at": "2030-01-01T09:00:00"}, "UTC offset"),
    ],
)
def test_the_time_rule_is_read_or_refused(body: dict[str, Any], want: str) -> None:
    got = handler._when(body, time.time())
    if isinstance(got, dict):
        assert want in got
    else:
        assert want in got


@pytest.mark.asyncio
async def test_to_names_only_this_chat() -> None:
    said = await handler._answer(None, CHAT, True, {"op": "schedule", "to": "tab-2", "text": "x"})  # type: ignore[arg-type]
    assert "only be self" in said


# ── The second store and the fire ──


@pytest.mark.asyncio
async def test_old_cron_jobs_are_not_touched(key: None, home: Path, chat: Chat) -> None:
    old = home / "cron-store"
    old.mkdir()
    (old / "crons.json").write_text('{"jobs": []}\n')
    before = (old / "crons.json").read_bytes()
    wakes = await _wakes()
    try:
        await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    finally:
        await wakes.stop()
    assert (old / "crons.json").read_bytes() == before
    assert (chat_wakes.store_dir() / "cron-store" / "crons.json").exists()


@pytest.mark.asyncio
async def test_a_fire_comes_once_and_waits_for_its_turn(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "check the build", {"at_ts": time.time() + 600}, follows=True
        )
        job = wakes.cron.get_job(made["id"])
        assert job is not None and job.header.startswith("w1:1:")
        await wakes._fire(job)
        assert len(chat.taken) == 1
        taken = chat.taken[0]
        # The chat row is keyed by the event id, which the occurrence names.
        assert taken["delivery_id"] == f"sch_{job.id}_{int(job.schedule.at_ts)}"
        assert taken["crew"] is True and taken["signed"] is True and taken["tab"] == "tab-1"
        assert "check the build" in taken["own_text"]
        assert not job.run_skipped and job.last_status != "error"
        # The same occurrence again: no second turn, and the fire does not wait.
        await asyncio.wait_for(wakes._fire(job), 2)
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_resend_after_a_crash_is_the_same_delivery(
    key: None, home: Path, chat: Chat
) -> None:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    address = store.ensure(key=CHAT.inbox)["address"]
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    first = store.send(address=address, event=event)
    again = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert store.send(address=address, event=again) == first


@pytest.mark.asyncio
async def test_an_unsigned_schedule_wakes_untrusted(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=False)
        job = wakes.cron.get_job(made["id"])
        await wakes._fire(job)
        assert chat.taken[0]["crew"] is False
        assert "untrusted" in chat.taken[0]["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_busy_chat_past_the_deadline_skips_the_run_and_keeps_the_event(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    monkeypatch.setattr(chat_wakes, "_DEADLINE_MARGIN_SECS", 10**6)
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        await wakes._fire(job)
        assert job.run_skipped is True
        # The turn ends: the waiting event still comes, once.
        chat.answer = None
        wakes._watch(CHAT, wakes._boxes[CHAT])
        await async_wait_until(lambda: len(chat.taken) == 1)
        # The next fire of that job waits for no second event.
        await asyncio.wait_for(wakes._fire(job), 2)
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_restart_finds_what_waits(key: None, home: Path, chat: Chat) -> None:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    address = store.ensure(key=CHAT.inbox)["address"]
    store.send(
        address=address,
        event=wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True),
    )
    wakes = await _wakes()
    try:
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert chat.taken[0]["delivery_id"] == "sch_j_60"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_list_and_cancel_see_only_this_chats_schedules(
    key: None, home: Path, chat: Chat
) -> None:
    other = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
    wakes = await _wakes()
    try:
        mine = await wakes.schedule(CHAT, "mine", {"every_secs": 3600}, follows=True)
        theirs = await wakes.schedule(other, "theirs", {"cron_expr": "0 9 * * *"}, follows=True)
        assert [row["id"] for row in await wakes.list(CHAT)] == [mine["id"]]
        assert not await wakes.cancel(CHAT, theirs["id"])
        assert await wakes.cancel(CHAT, mine["id"])
        assert await wakes.list(CHAT) == []
        assert [row["id"] for row in await wakes.list(other)] == [theirs["id"]]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_chat_has_twenty_at_most(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "WAKES_MAX", 2)
    wakes = await _wakes()
    try:
        for _ in range(2):
            await wakes.schedule(CHAT, "x", {"every_secs": 3600}, follows=True)
        with pytest.raises(ValueError):
            await wakes.schedule(CHAT, "x", {"every_secs": 3600}, follows=True)
    finally:
        await wakes.stop()


def test_the_setting_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    assert chat_wakes.entry_error(ENTRY) == ""
    assert chat_wakes.entry_error({"path": "x"})
    assert chat_wakes.entry_error({"url": "https://x", "token": "plain"})
    monkeypatch.setattr("kiro_crew.edition_locks.locked_off", lambda: True)
    assert chat_wakes.entry_error(ENTRY)


@pytest.mark.asyncio
async def test_another_sender_reaches_the_same_receiver(key: None, home: Path, chat: Chat) -> None:
    """The calls a subscription or another sender uses: address, grant, signed event, send."""
    wakes = await _wakes()
    try:
        address = await wakes.address_of(CHAT)
        assert address == await wakes.address_of(CHAT)
        grant = wake_rights.sign_grant(CHAT.inbox, "sub_1", ["pr #1"], follows=True)
        follows = wake_rights.grant_follows(grant, CHAT.inbox, "sub_1", ["pr #1"])
        event = wake_rights.signed_event(
            CHAT.inbox,
            "evt_sub_1_42",
            60.0,
            "the PR changed",
            follows=follows,
            kind=wake_rights.MATCH_TYPE,
            extra={"source": "mcp:github", "subject": "sub:sub_1"},
        )
        await wakes.send(CHAT, event)
        assert await wakes.wait_end("evt_sub_1_42", 5) == {}
        assert [t["delivery_id"] for t in chat.taken] == ["evt_sub_1_42"]
        # Signed, so no outside policy is asked; a third party's text stays untrusted.
        assert chat.taken[0]["signed"] is True and chat.taken[0]["crew"] is False
        await wakes.send(CHAT, event)  # again, as after a crash
        assert await wakes.wait_end("evt_sub_1_42", 1) == {}
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()
