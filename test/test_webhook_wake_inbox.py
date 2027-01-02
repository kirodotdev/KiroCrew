"""``channel_servers.webhook_wake_inbox``: a webhook message kept in two parts.

The text in a hidden file under ``webhooks/`` (``_Texts``), the row in the chat's wake
inbox with no text. These tests drive the module with a real store file and a stand-in for
the chat wakes; the route and the reader are driven in ``test_webhook_wake_inbox_route``.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
import stat
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew import webhooks
from kiro_crew.channel_host import wake_rights
from kiro_crew.channel_host.wake_receiver import wake_line
from kiro_crew.dashboard import webhook_delivery, webhook_wake_inbox, webhook_wake_inbox_boot
from kiro_crew.portable_events.api import EVENT_MAX_BYTES, Fault
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("chat-1", "dashboard_chat-1", "2026-12-31T00:00:00")
SECRET = "the build of payments-api failed at step 7"


class Wakes:
    """The chat wakes as this module uses them: a local entry, the engine and one send."""

    def __init__(self, path, *, fail: Fault | None = None) -> None:
        self._entry = {"path": "schedule-wakes.db", "account": "crew"}
        self._port = SqliteStore(path).for_account("crew")
        self.fail = fail
        self.sent: list[tuple[str, dict]] = []
        self.engine = 0
        #: A Bot reader is joined already, as when MCP event subscriptions run.
        self.reader = SimpleNamespace(_kinds={"bot:": None})

    def _open(self):
        return self._port

    async def _engine_for_write(self):
        self.engine += 1

    async def send(self, chat, event):
        if self.fail is not None:
            raise self.fail
        key = chat.inbox if isinstance(chat, Conversation) else chat
        address = self._port.ensure(key=key)["address"]
        self._port.send(address=address, event=event)
        self.sent.append((key, event))
        return ""


@pytest.fixture(name="keyed")
def keyed_fixture(monkeypatch):
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32)


@pytest.fixture(name="inbox")
def inbox_fixture(tmp_path, keyed):
    wakes = Wakes(tmp_path / "schedule-wakes.db")
    orch = SimpleNamespace(_wakes=wakes, dashboard_state=None)
    texts = webhook_wake_inbox._Texts(webhook_wake_inbox_boot.texts_path())
    found = webhook_wake_inbox.WakeWebhooks(orch, texts, time.time())
    found.sending = True
    return found


async def keep(inbox, delivery_id="whk_1", *, framed=SECRET, at=None, address=CHAT):
    return await inbox.keep(
        address,
        CHAT.tab,
        delivery_id,
        label="ci-bot",
        framed=framed,
        untrusted=False,
        admission={},
        history=CHAT.history,
        target={"kind": "chat", "id": CHAT.tab},
        connection="wht_abc",
        cut_mark="m1",
        at=time.time() if at is None else at,
    )


# ── S1: text first, then the row; a row that fails takes its text ──


@pytest.mark.asyncio
async def test_text_then_row_are_both_stored_before_keep_returns(inbox):
    assert await keep(inbox) == ""
    assert inbox._texts.get("whk_1", CHAT.inbox)["framed"] == SECRET
    (sent,) = inbox._orch._wakes.sent
    assert sent[1]["id"] == "whk_1" and sent[1]["type"] == webhook_wake_inbox.EVENT_TYPE
    assert inbox._orch._wakes.engine == 1  # The local store's reader runs now.


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["unavailable", "full", "too_large"])
async def test_row_write_fails_text_removed(inbox, code):
    inbox._orch._wakes.fail = Fault(code)
    refusal = await keep(inbox)
    assert refusal == (
        webhook_wake_inbox.TOO_LARGE if code == "too_large" else webhook_wake_inbox.NOT_KEPT
    )
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_no_signing_key_keeps_nothing(inbox, monkeypatch):
    monkeypatch.setattr(wake_rights, "_key", lambda label: None)
    assert await keep(inbox) == webhook_wake_inbox.NOT_KEPT
    assert inbox._texts.get("whk_1", CHAT.inbox) is None and not inbox._orch._wakes.sent


# ── S5: the row holds no text, label or preview ──


@pytest.mark.asyncio
async def test_row_holds_no_text_or_label(inbox, tmp_path):
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    raw = str(event)
    assert SECRET not in raw and "ci-bot" not in raw and "payments" not in raw
    assert event["data"]["text"] == webhook_wake_inbox.FIXED_LINE
    assert event["data"]["source"] == "webhook:wht_abc"
    stored = (tmp_path / "schedule-wakes.db").read_bytes()
    assert SECRET.encode() not in stored and b"ci-bot" not in stored


# ── S6 / R9: an older reader shows the fixed line, untrusted ──


@pytest.mark.asyncio
async def test_older_reader_sees_fixed_line_untrusted(inbox):
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    assert wake_rights.event_follows(CHAT.inbox, event) is False
    assert not wake_rights.runs_in_chat_mode(CHAT.inbox, event)
    assert not wake_rights.runs_as_listed(CHAT.inbox, event)
    line = wake_line(Message("d", "crew", event), crew=False, now=time.time())
    assert line.startswith("[Wake-up, untrusted")
    assert "cannot show its text" in line and "send it again" in line
    assert SECRET not in line


# ── R3: a message too long to keep ──


@pytest.mark.asyncio
async def test_long_message_too_large_to_keep(inbox):
    noise = random.Random(7).randbytes(30_000).hex()  # Does not compress under the cap.
    assert await keep(inbox, framed=noise) == webhook_wake_inbox.TOO_LARGE
    assert inbox._texts.get("whk_1", CHAT.inbox) is None and not inbox._orch._wakes.sent


@pytest.mark.asyncio
async def test_long_message_that_compresses_is_kept(inbox):
    long = "build failed. " * 3_500  # 49,000 characters
    assert len(long) > EVENT_MAX_BYTES
    assert await keep(inbox, framed=long) == ""
    data = inbox._texts.get("whk_1", CHAT.inbox)
    assert "framed_z" in data and webhook_wake_inbox._framed(data) == long


# ── S2: orphans ──


def put(inbox, delivery_id, at, *, store=None):
    here = webhook_wake_inbox.store_of(inbox._orch._wakes._entry)
    inbox._texts.put(delivery_id, CHAT.tab, CHAT.inbox, store or here, at, "{}")


@pytest.mark.asyncio
async def test_orphan_text_swept_at_start_and_live_one_kept(inbox):
    await keep(inbox, "whk_live")
    put(inbox, "whk_orphan", time.time() - 60)
    later = webhook_wake_inbox.WakeWebhooks(inbox._orch, inbox._texts, time.time() + 1)
    await later.start()
    assert inbox._texts.get("whk_orphan", CHAT.inbox) is None
    assert inbox._texts.get("whk_live", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_text_of_this_process_kept_by_the_sweep(inbox):
    # Written by this process with its row still on its way in: never swept.
    put(inbox, "whk_new", time.time() + 5)
    await inbox.start()
    assert inbox._texts.get("whk_new", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_a_text_of_another_wake_store_is_not_swept(inbox):
    """A message waiting in store A survives a start on store B: B's rows say nothing
    about it, and it runs when A is used again."""
    put(inbox, "whk_a", time.time() - 60, store="other.db#crew")
    await inbox.start()
    assert inbox._texts.get("whk_a", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_what_waits_for_a_chat_is_read_with_its_text_until_it_is_dropped(inbox, monkeypatch):
    """The end of a remote credential names and drops each (``remote_ended.read_inboxes``)."""
    here = webhook_wake_inbox.store_of(inbox._orch._wakes._entry)
    monkeypatch.setattr(webhook_wake_inbox, "_store", here)
    long = "build 9 failed\n" * 2400  # kept compressed
    await keep(inbox, "whk_8", framed="build 8 failed")
    await keep(inbox, "whk_9", framed=long)
    held = await webhook_wake_inbox.held_for(CHAT.tab)
    assert held == {"whk_8": "build 8 failed", "whk_9": long}
    assert await webhook_wake_inbox.held_for("another-chat") == {}
    assert await webhook_wake_inbox.drop_card(CHAT.tab, "whk_8")
    assert list(await webhook_wake_inbox.held_for(CHAT.tab)) == ["whk_9"]
    # One that waits in another wake store runs when that store is used again, so it stays.
    put(inbox, "whk_a", time.time(), store="other.db#crew")
    assert list(await webhook_wake_inbox.held_for(CHAT.tab)) == ["whk_9"]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["whole", "failed", "no chat inbox", "chat inbox failed"])
async def test_each_start_says_which_messages_run_here(inbox, monkeypatch, start):
    """Those of this gateway's wake store, also when the reader could not start: they run after the
    next start. With no store here, those of every store: one of them can be this gateway's again.
    While that store is not known the end of a credential waits."""
    for name in ("_running", "_store"):
        monkeypatch.setattr(webhook_wake_inbox, name, None)
    await keep(inbox, "whk_9", framed="build 9 failed")
    put(inbox, "whk_a", time.time(), store="other.db#crew")
    with pytest.raises(OSError):
        await webhook_wake_inbox.held_for(CHAT.tab)
    orch = inbox._orch if start in ("whole", "failed") else SimpleNamespace(dashboard_state=None)
    begin = AsyncMock(side_effect=OSError if start == "failed" else None)
    monkeypatch.setattr(webhook_wake_inbox.WakeWebhooks, "start", begin)
    monkeypatch.setattr(webhook_wake_inbox.WakeWebhooks, "ensure_bot_reader", lambda _self: None)
    await webhook_wake_inbox.start_webhook_wake_inbox(
        orch, switched_on=False, wakes_expected=start != "no chat inbox"
    )
    if start == "chat inbox failed":
        with pytest.raises(OSError):
            await webhook_wake_inbox.held_for(CHAT.tab)
        return
    found = ["whk_9"] if start in ("whole", "failed") else ["whk_9", "whk_a"]
    assert list(await webhook_wake_inbox.held_for(CHAT.tab)) == found
    for one in found:
        assert await webhook_wake_inbox.drop_card(CHAT.tab, one)
    assert await webhook_wake_inbox.held_for(CHAT.tab) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["", "here.db#crew"])
async def test_an_old_file_that_is_no_database_holds_no_resume_where_no_store_runs(
    keyed, monkeypatch, store
):
    """Nothing in it can ever run there. Where a store runs, nobody can say what it held."""
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    monkeypatch.setattr(webhook_wake_inbox, "_store", store)
    path = webhook_wake_inbox_boot.texts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"no database at all. " * 200)
    if store:
        with pytest.raises(sqlite3.DatabaseError):
            await webhook_wake_inbox.held_for(CHAT.tab)
    else:
        assert await webhook_wake_inbox.held_for(CHAT.tab) == {}
        assert await webhook_wake_inbox.drop_card(CHAT.tab, "whk_9")


# ── S7: same rights as webhooks/inbox.db ──


def test_sidecar_file_mode_and_folder(inbox):
    path = webhook_wake_inbox_boot.texts_path()
    assert path.parent.name == webhooks.SECRETS_DIRNAME
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


# ── R2: only a local wake inbox ──


@pytest.mark.parametrize(
    ("entry", "local"),
    [
        ({"path": "schedule-wakes.db", "account": "crew"}, True),
        ({"path": "other.db", "account": "a"}, True),
        ({"url": "https://inbox.example", "token": "x"}, False),
        (None, False),
    ],
)
def test_only_a_local_wake_inbox_is_written(entry, local):
    assert webhook_wake_inbox.local_entry(entry) is local


@pytest.mark.asyncio
async def test_remote_wakes_entry_takes_todays_path(inbox):
    inbox._orch._wakes._entry = {"url": "https://inbox.example", "token": "x"}
    assert inbox.wakes() is None
    assert await keep(inbox) == webhook_wake_inbox.NOT_KEPT


# ── Receiving ──


class Slot(SimpleNamespace):
    pass


def state_with(slot=None):
    return SimpleNamespace(
        get_slot=lambda key: slot if slot is not None and key == slot.key else None
    )


async def receive(inbox, event, *, slot=None, opened=(None, webhook_delivery.CHAT_UNAVAILABLE)):
    inbox._orch.dashboard_state = state_with(slot)

    async def open_slot(state):
        return opened

    return await inbox.receive(
        CHAT.tab, CHAT.inbox, Message("d1", "crew", event), open_slot=open_slot
    )


@pytest.mark.asyncio
async def test_reader_waits_for_inprocess_hand(inbox):
    inbox.handing("whk_1")
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    left = await receive(inbox, event)
    assert isinstance(left, NotNow)
    assert inbox._texts.get("whk_1", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_dropped_row_is_let_go_with_its_text(inbox):
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    inbox._texts.drop(CHAT.tab, "whk_1")
    assert await receive(inbox, event) is None
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_hard_stop_cutoff_drops_a_row_that_came_before(inbox):
    at = time.time()
    await keep(inbox, at=at)
    ((_, event),) = inbox._orch._wakes.sent
    inbox._texts.cut(CHAT.tab, at + 1)
    assert await receive(inbox, event) is None
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_drop_read_with_flag_off(inbox):
    inbox.sending = False  # Turned off since: the reader side still applies drops.
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    inbox._texts.drop(CHAT.tab, "whk_1")
    assert await receive(inbox, event) is None


@pytest.mark.asyncio
async def test_row_without_text_ends_once_visible(inbox, monkeypatch, caplog):
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    inbox._texts.remove("whk_1")
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        webhooks, "run_store", lambda: SimpleNamespace(record=lambda **kw: recorded.append(kw))
    )
    assert await receive(inbox, event) is None
    assert [r["detail"] for r in recorded] == [webhook_wake_inbox.LOST]
    assert recorded[0]["outcome"] == webhooks.OUTCOME_UNDELIVERED
    assert "its text is gone" in caplog.text


@pytest.mark.asyncio
async def test_a_text_is_read_only_for_its_own_inbox(inbox):
    await keep(inbox)
    other = Conversation("chat-2", "dashboard_chat-2", "2026-12-31T00:00:00")
    assert inbox._texts.get("whk_1", other.inbox) is None
    assert inbox._texts.get("whk_1", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_takes_only_a_signed_webhook_row(keyed):
    takes = webhook_wake_inbox_boot.takes
    signed = wake_rights.signed_event(
        CHAT.inbox, "whk_1", 1.0, "x", follows=False, kind="kiro.webhook.message", own=False
    )
    assert await takes(CHAT.inbox, signed)
    other = Conversation("chat-2", "dashboard_chat-2", "2026-12-31T00:00:00")
    assert not await takes(other.inbox, signed)  # Signed for another inbox.
    forged = {"id": "whk_1", "type": "kiro.webhook.message", "data": {"text": "x"}}
    assert not await takes(CHAT.inbox, forged)
    schedule = wake_rights.signed_event(CHAT.inbox, "sch_1", 1.0, "x", follows=True)
    assert not await takes(CHAT.inbox, schedule)


@pytest.mark.asyncio
@pytest.mark.parametrize("bot", [False, True], ids=["chat", "bot"])
async def test_a_row_read_before_the_store_started_waits(inbox, monkeypatch, bot):
    """The chat wakes start before this module: a row read then waits, text kept, and runs
    once the store is up (the reader looks again)."""
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    message = Message("d1", "crew", event)
    if bot:
        left = await webhook_wake_inbox.receive_bot("member-momo", "momo", message)
    else:
        left = await webhook_wake_inbox.receive_chat(CHAT, message)
    assert isinstance(left, NotNow)
    assert inbox._texts.get("whk_1", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_an_unreadable_signing_key_keeps_the_row_waiting(inbox, monkeypatch):
    """Not shown as an outside event, not acked: it waits for a start that can check it."""
    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    monkeypatch.setattr(wake_rights, "_key", lambda label: None)
    assert await webhook_wake_inbox_boot.takes(CHAT.inbox, event)
    assert isinstance(await receive(inbox, event), NotNow)
    assert inbox._texts.get("whk_1", CHAT.inbox) is not None


@pytest.mark.asyncio
async def test_a_replacement_conversation_never_gets_the_message(inbox, monkeypatch):
    """A new chat took the tab: the row is treated as its closed chat's, never run there."""
    from kiro_crew.dashboard import slot_close_handoff, webhook_inbox

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    other = Slot(key=CHAT.tab, messages=[], window_pending=False, _queue=[], is_closing=False)
    monkeypatch.setattr(webhook_inbox, "queued", lambda slot, delivery_id: False)
    monkeypatch.setattr(webhooks, "token_store", lambda: None)
    monkeypatch.setattr(
        webhook_inbox, "_live_entry", lambda connection, row: {"cut_mark": "m1", "created_by": ""}
    )

    async def nothing(*args, **kwargs):
        return None

    async def told(*args, **kwargs):
        return True

    async def not_saved(*args, **kwargs):
        return False

    monkeypatch.setattr(slot_close_handoff, "bell_holds", nothing)
    monkeypatch.setattr(slot_close_handoff, "tell_closed_chat", told)
    monkeypatch.setattr(webhook_inbox, "_row_saved", not_saved)
    delivered: list[Any] = []

    async def deliver(*args, **kwargs):
        delivered.append(args)

    monkeypatch.setattr(webhook_delivery, "deliver_admitted", deliver)
    inbox._orch.dashboard_state = state_with(other)

    async def open_slot(state):
        return other, ""

    left = await inbox.receive(
        CHAT.tab,
        CHAT.inbox,
        Message("d1", "crew", event),
        open_slot=open_slot,
        is_for=lambda slot: False,
    )
    assert left is None and delivered == []
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_two_writes_cannot_both_take_the_last_place(inbox):
    async with inbox.reserving("chat-1") as first:
        async with inbox.reserving("chat-1") as second:
            assert (first, second) == (0, 1)
    assert inbox._reserved == {}


@pytest.mark.asyncio
async def test_a_drop_is_written_while_the_reader_is_not_up(inbox, monkeypatch):
    """A hard Stop or a cancel before the reader started still lands in the file."""
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    assert await webhook_wake_inbox.on_hard_stop(CHAT.tab, 5.0)
    assert await webhook_wake_inbox.drop_card(CHAT.tab, "whk_9")
    assert inbox._texts.holds(CHAT.tab, "whk_x", 4.0)
    assert inbox._texts.holds(CHAT.tab, "whk_9", 99.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_rewinds_drops_are_on_disk_before_it_answers(inbox, monkeypatch, fails):
    """Written off the loop; the rewind awaits them and is told when they are not on disk."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    if fails:

        def refuse(chat, delivery_id):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(inbox._texts, "drop", refuse)
    webhook_wake_inbox.note_dropped(CHAT.tab, [{"meta": {DELIVERY_ID_META_KEY: "whk_7"}}])
    assert await webhook_wake_inbox.drops_written(CHAT.tab) is not fails
    assert inbox._texts.holds(CHAT.tab, "whk_7", 99.0) is not fails
    assert "whk_7" in inbox._dropped  # This process runs it no more either way.


@pytest.mark.asyncio
async def test_a_local_chat_inbox_that_did_not_start_refuses(inbox, monkeypatch):
    """The setting is on and the chat inbox should run but did not: refused, not memory."""
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    orch = SimpleNamespace(dashboard_state=None)
    await webhook_wake_inbox.start_webhook_wake_inbox(orch, switched_on=True, wakes_expected=True)
    assert webhook_wake_inbox._failed is True
    found = await webhook_wake_inbox.send(None, {"kind": "chat", "id": "c"}, {}, None, "x")
    assert found.refused == webhook_delivery.NOT_NOW


@pytest.mark.asyncio
async def test_schedules_off_takes_the_old_path(monkeypatch):
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    orch = SimpleNamespace(dashboard_state=None)
    await webhook_wake_inbox.start_webhook_wake_inbox(orch, switched_on=True, wakes_expected=False)
    assert webhook_wake_inbox._failed is False
    assert await webhook_wake_inbox.send(None, {"kind": "chat", "id": "c"}, {}, None, "x") is None


@pytest.mark.asyncio
async def test_another_stores_messages_hold_no_place_here(inbox):
    put(inbox, "whk_a", time.time(), store="other.db#crew")
    assert inbox.waiting(CHAT.tab) == 0
    await keep(inbox)
    assert inbox.waiting(CHAT.tab) == 1


def test_the_bot_handler_comes_back_when_the_event_source_leaves(inbox, monkeypatch):
    from kiro_crew.channel_host.bot_inbox import PREFIX

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    readers: dict[str, Any] = {}
    inbox._orch._wakes.reader = SimpleNamespace(
        _kinds=readers, add_reader=lambda prefix, kind: readers.__setitem__(prefix, kind)
    )
    webhook_wake_inbox_boot.bot_reader_left()
    assert readers[PREFIX] is inbox._bots


@pytest.mark.asyncio
async def test_a_store_that_fails_to_open_refuses_and_never_holds_in_memory(monkeypatch):
    monkeypatch.setattr(webhook_wake_inbox, "_failed", True)
    found = await webhook_wake_inbox.send(None, {"kind": "chat", "id": "c"}, {}, None, "x")
    assert found.refused == webhook_delivery.NOT_NOW


@pytest.mark.asyncio
async def test_kill_between_let_go_and_ack_ends_with_no_lost_record(inbox, monkeypatch):
    """The text went and the gateway died before the ack: the row comes again, its turn
    is in the chat, so it is acked with no turn and no "lost" record."""
    from kiro_crew.dashboard import webhook_inbox

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    await inbox._let_go("whk_1")
    slot = Slot(key=CHAT.tab, messages=[], window_pending=False, _queue=[])
    monkeypatch.setattr(webhook_inbox, "queued", lambda slot, delivery_id: False)
    monkeypatch.setattr(
        "kiro_crew.channel_host.deliver._holds_delivery", lambda messages, delivery_id: True
    )

    async def flushed(state, slot):
        return True

    monkeypatch.setattr(webhook_inbox, "_flushed", flushed)
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        webhooks, "run_store", lambda: SimpleNamespace(record=lambda **kw: recorded.append(kw))
    )
    assert await receive(inbox, event, slot=slot) is None
    assert recorded == []


# ── The route's side: off is today ──


@pytest.mark.asyncio
async def test_send_takes_todays_path_when_not_started(monkeypatch):
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    monkeypatch.setattr(webhook_wake_inbox, "_starting", False)
    assert await webhook_wake_inbox.send(None, {"kind": "chat", "id": "c"}, {}, None, "x") is None


@pytest.mark.asyncio
async def test_send_refuses_while_starting(monkeypatch):
    monkeypatch.setattr(webhook_wake_inbox, "_starting", True)
    found = await webhook_wake_inbox.send(None, {"kind": "chat", "id": "c"}, {}, None, "x")
    assert found.refused == webhook_delivery.NOT_NOW


@pytest.mark.asyncio
@pytest.mark.parametrize(("starting", "failed"), [(True, False), (False, True), (False, False)])
async def test_send_new_chat_takes_todays_path(inbox, monkeypatch, starting, failed):
    """Also while the store starts or failed: a new chat does not use it."""
    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    monkeypatch.setattr(webhook_wake_inbox, "_starting", starting)
    monkeypatch.setattr(webhook_wake_inbox, "_failed", failed)
    assert await webhook_wake_inbox.send(None, {"kind": "new", "id": "a"}, {}, None, "x") is None


@pytest.mark.asyncio
async def test_bot_that_is_not_there_is_refused_now(inbox, monkeypatch):
    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)

    async def refused(state, target, **kwargs):
        return webhook_delivery.Delivery(refused=webhook_delivery.BOT_UNAVAILABLE)

    monkeypatch.setattr(webhook_delivery, "admit_message", refused)
    call = SimpleNamespace(token_id="wht_abc", cut_mark="m1", admitted_at=time.time())
    found = await webhook_wake_inbox.send(None, {"kind": "bot", "id": "momo"}, {}, call, "x")
    assert found.refused == webhook_delivery.BOT_UNAVAILABLE
    assert not inbox._orch._wakes.sent


def bot_thread() -> Slot:
    return Slot(key="member-momo", _queue=[], running=False, _app="")


@pytest.mark.asyncio
async def test_bot_message_is_admitted_kept_and_left_to_the_bot_handler(inbox, monkeypatch):
    """Admitted as today (its thread opened, the audience taken), kept with that audience,
    and stored at the Bot's address for the Bot handler, which this module starts if
    nothing else did."""
    from kiro_crew.channel_host.bot_inbox import PREFIX, address_of

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    thread = bot_thread()

    async def admitted(state, target, **kwargs):
        return webhook_delivery.Admitted(thread, "ci", f"[framed] {SECRET}", False, {"a": 1})

    monkeypatch.setattr(webhook_delivery, "admit_message", admitted)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: "dashboard:momo"
    )
    readers: dict[str, Any] = {}
    inbox._orch._wakes.reader = SimpleNamespace(
        _kinds=readers, add_reader=lambda prefix, kind: readers.__setitem__(prefix, kind)
    )
    call = SimpleNamespace(token_id="wht_abc", cut_mark="m1", admitted_at=time.time())
    found = await webhook_wake_inbox.send(
        None, {"kind": "bot", "id": "momo"}, {"label": "ci"}, call, SECRET
    )
    assert (found.status, found.session_key) == (webhook_delivery.QUEUED, "dashboard:momo")
    ((key, event),) = inbox._orch._wakes.sent
    assert key == address_of("momo") and SECRET not in str(event)
    data = inbox._texts.get(event["id"], address_of("momo"))
    assert SECRET in webhook_wake_inbox._framed(data) and data["admission"] == {"a": 1}
    assert PREFIX in readers


@pytest.mark.asyncio
async def test_a_full_bot_thread_refuses(inbox, monkeypatch):
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
    from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    thread = bot_thread()
    thread._queue = [{"meta": {}} for _ in range(MAX_LIVE_QUEUE_ENTRIES)]
    assert all(DELIVERY_ID_META_KEY not in e["meta"] for e in thread._queue)

    async def admitted(state, target, **kwargs):
        return webhook_delivery.Admitted(thread, "ci", "x", False, {})

    monkeypatch.setattr(webhook_delivery, "admit_message", admitted)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: "")
    call = SimpleNamespace(token_id="wht_abc", cut_mark="m1", admitted_at=time.time())
    found = await webhook_wake_inbox.send(None, {"kind": "bot", "id": "momo"}, {}, call, "x")
    assert found.refused == webhook_delivery.QUEUE_FULL and not inbox._orch._wakes.sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("on", "kept", "starts"), [(False, False, None), (False, True, False), (True, False, True)]
)
async def test_boot_starts_the_reader_side_whenever_a_message_waits(monkeypatch, on, kept, starts):
    """Off with nothing kept: the module is not started. Off with a text kept by an earlier
    life (on, then off): the reader side starts, the writer side does not."""
    started: list[bool] = []

    async def start(orch, *, switched_on, wakes_expected):
        started.append(switched_on)

    monkeypatch.setattr(webhook_wake_inbox_boot, "has_texts", lambda: kept)
    monkeypatch.setattr(webhook_wake_inbox, "start_webhook_wake_inbox", start)
    cfg = SimpleNamespace(
        channel_servers=SimpleNamespace(webhook_inbox=True, webhook_wake_inbox=on)
    )
    await webhook_wake_inbox_boot.start(SimpleNamespace(), cfg)
    assert started == ([] if starts is None else [starts])


@pytest.mark.asyncio
async def test_on_off_restart_no_schedule_runs_waiting_row(inbox, monkeypatch):
    """A message kept with the setting on, then a start with it off and no schedule: the
    reader side starts and the local engine with it, so the row has a reader."""
    await keep(inbox)
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    wakes = inbox._orch._wakes
    wakes.engine = 0
    await webhook_wake_inbox.start_webhook_wake_inbox(inbox._orch, switched_on=False)
    found = webhook_wake_inbox.running()
    assert found is not None and found.sending is False
    assert wakes.engine == 1
    await webhook_wake_inbox.stop_webhook_wake_inbox()


# ── A row that cannot be handed over, a hand that fails, a forged row ──


@pytest.mark.asyncio
@pytest.mark.parametrize("bot", [False, True], ids=["chat", "bot"])
async def test_a_row_whose_texts_file_is_gone_ends_once_as_lost(monkeypatch, bot, keyed):
    """Its side not up and no texts file at all: the text can never come, so the row ends
    once, recorded as lost, and holds nothing behind it."""
    from kiro_crew.channel_host.bot_inbox import address_of

    event = wake_rights.signed_event(
        address_of("momo") if bot else CHAT.inbox,
        "whk_1",
        1.0,
        "x",
        follows=False,
        kind=webhook_wake_inbox.EVENT_TYPE,
        own=False,
        extra={"source": "webhook:wht_abc"},
    )
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    monkeypatch.setattr(webhook_wake_inbox_boot, "has_texts", lambda: False)
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        webhooks, "run_store", lambda: SimpleNamespace(record=lambda **kw: recorded.append(kw))
    )
    message = Message("d1", "crew", event)
    if bot:
        left = await webhook_wake_inbox.receive_bot("member-momo", "momo", message)
    else:
        left = await webhook_wake_inbox.receive_chat(CHAT, message)
    assert left is None
    assert [(r["detail"], r["token_id"]) for r in recorded] == [
        (webhook_wake_inbox.LOST, "wht_abc")
    ]


def _chat_slot() -> Slot:
    return Slot(key=CHAT.tab, _queue=[], running=False, messages=[], _app="")


def _admit_chat(monkeypatch, slot) -> None:
    async def admitted(state, target, **kwargs):
        return webhook_delivery.Admitted(slot, "ci", f"[framed] {SECRET}", False, {})

    monkeypatch.setattr(webhook_delivery, "admit_message", admitted)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: "")
    monkeypatch.setattr(webhook_wake_inbox, "_history", lambda slot: CHAT.history)


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", [RuntimeError("boom"), asyncio.CancelledError()])
async def test_the_hand_gives_the_row_back_however_it_ends(inbox, monkeypatch, ends):
    """An error or a cancel in the hand-over leaves no mark that would keep the reader off
    the row for the life of the process."""
    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    slot = _chat_slot()
    _admit_chat(monkeypatch, slot)
    monkeypatch.setattr(webhook_wake_inbox, "_conversation", lambda slot: CHAT)

    async def deliver(*args, **kwargs):
        raise ends

    monkeypatch.setattr(webhook_delivery, "deliver_admitted", deliver)
    call = SimpleNamespace(token_id="wht_abc", cut_mark="m1", admitted_at=time.time())
    with pytest.raises(type(ends)):
        await webhook_wake_inbox.send(None, {"kind": "chat", "id": CHAT.tab}, {}, call, SECRET)
    assert inbox._handing == set() and inbox._handed == set()
    assert len(inbox._orch._wakes.sent) == 1  # Kept: the reader hands it over.


@pytest.mark.asyncio
async def test_a_rows_unsigned_source_and_cut_decide_nothing(inbox, monkeypatch):
    """The connection and the cut mark a delivery is checked against are the hidden
    record's: a row whose unsigned copies name another connection changes nothing."""
    from kiro_crew.dashboard import slot_close_handoff, webhook_inbox

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    event["data"].update(source="webhook:wht_other", cut="m9")
    assert wake_rights.event_follows(CHAT.inbox, event) is not None  # Still signed.
    asked: list[tuple[str, dict]] = []

    def live_entry(connection, data):
        asked.append((connection, dict(data)))
        return None  # Its connection ended: let go.

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(webhook_inbox, "_live_entry", live_entry)
    monkeypatch.setattr(slot_close_handoff, "bell_holds", nothing)
    assert await receive(inbox, event) is None
    assert asked == [("wht_abc", {"cut": "m1", "due": event["data"]["due"]})]


@pytest.mark.asyncio
@pytest.mark.parametrize("up", [True, False])
async def test_texts_of_rows_acked_with_no_hand_over_go(inbox, monkeypatch, up):
    await keep(inbox)
    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox if up else None)
    await webhook_wake_inbox_boot.texts_gone(["whk_1"])
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_a_gone_bots_webhook_rows_take_their_texts(inbox, monkeypatch):
    """A deleted Bot's rows are acked with no hand-over: their texts go with them."""
    from kiro_crew.channel_host.bot_inbox import BotInbox, address_of

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    address = address_of("momo")
    await keep(inbox, address=address)
    port = inbox._orch._wakes._port
    box = port.ensure(key=address)["address"]
    handler = BotInbox(inbox._orch, lambda: inbox._orch._wakes)
    assert await handler._drop_all(port, box, address) is True
    assert inbox._texts.get("whk_1", address) is None


@pytest.mark.asyncio
async def test_a_row_of_an_unloaded_chat_found_in_its_transcript_is_not_lost(inbox, monkeypatch):
    """A kill between the let go and the ack, and the chat not loaded now: the row is
    found in the conversation's own transcript, acked, and not recorded as lost."""
    from kiro_crew.dashboard import webhook_inbox

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    await inbox._let_go("whk_1")
    read: list[str] = []

    async def saved(state, history, delivery_id):
        read.append(history)
        return True

    monkeypatch.setattr(webhook_inbox, "_row_saved", saved)
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        webhooks, "run_store", lambda: SimpleNamespace(record=lambda **kw: recorded.append(kw))
    )
    inbox._orch.dashboard_state = state_with(None)

    async def open_slot(state):
        raise AssertionError("not opened")

    left = await inbox.receive(
        CHAT.tab,
        CHAT.inbox,
        Message("d1", "crew", event),
        open_slot=open_slot,
        history=CHAT.history,
    )
    assert left is None and read == [CHAT.history] and recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("inbox_on", "outcome", "taken", "expect"),
    [
        (True, None, False, None),  # ``channel_servers.webhook_inbox`` keeps it.
        (False, webhook_delivery.STARTED, False, webhook_delivery.STARTED),
        (False, webhook_delivery.QUEUED, True, webhook_delivery.NOT_NOW),
        # Gone from the queue with no turn holding it (its connection ended): not kept.
        (False, webhook_delivery.QUEUED, False, webhook_delivery.NOT_NOW),
        (False, webhook_delivery.QUEUED, "turn", webhook_delivery.STARTED),
    ],
)
async def test_an_unsaved_idle_tab_answers_only_a_turn_that_started(
    inbox, monkeypatch, inbox_on, outcome, taken, expect
):
    """No inbox address yet: a turn now, or the message is taken back and refused, so a
    ``queued`` answer never rests on memory only (a drain held by memory preparation)."""
    from kiro_crew.dashboard import webhook_queue
    from kiro_crew.dashboard.handlers import webhook_connections

    monkeypatch.setattr(webhook_wake_inbox, "_running", inbox)
    slot = _chat_slot()
    slot._lock = asyncio.Lock()
    _admit_chat(monkeypatch, slot)
    monkeypatch.setattr(webhook_wake_inbox, "_conversation", lambda slot: None)
    monkeypatch.setattr(webhook_connections, "_inbox_on", lambda: inbox_on)

    async def deliver(state, admitted, **kwargs):
        return webhook_delivery.Delivery(status=outcome)

    monkeypatch.setattr(webhook_delivery, "deliver_admitted", deliver)
    monkeypatch.setattr(webhook_queue, "drop_delivery", lambda state, delivery_id: taken is True)
    monkeypatch.setattr(
        "kiro_crew.channel_host.deliver._holds_delivery",
        lambda messages, delivery_id: taken == "turn",
    )
    call = SimpleNamespace(token_id="wht_abc", cut_mark="m1", admitted_at=time.time())
    found = await webhook_wake_inbox.send(None, {"kind": "chat", "id": CHAT.tab}, {}, call, "x")
    if expect is None:
        assert found is None
    else:
        assert expect in (found.status, found.refused)
    assert not inbox._orch._wakes.sent


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder modes")
def test_a_texts_file_that_cannot_be_read_is_not_gone(tmp_path, monkeypatch):
    """Only a missing file means the texts are gone: one behind a folder that cannot be
    read now still may hold messages, so its rows wait (``Path.exists`` says False there
    from Python 3.14 on)."""
    import os

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads any folder")
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "wake-texts.db").write_bytes(b"")
    monkeypatch.setattr(webhook_wake_inbox_boot, "texts_path", lambda: shut / "wake-texts.db")
    shut.chmod(0)
    try:
        assert webhook_wake_inbox_boot.has_texts() is True
    finally:
        shut.chmod(0o700)
    monkeypatch.setattr(webhook_wake_inbox_boot, "texts_path", lambda: tmp_path / "none.db")
    assert webhook_wake_inbox_boot.has_texts() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("bot", [False, True], ids=["chat", "bot"])
async def test_an_unverified_row_with_no_texts_file_waits_and_is_not_recorded(monkeypatch, bot):
    """The signing key cannot be read, so a row of the type cannot be told from an outside
    one: with this side not up and no texts file it is not acked or recorded lost."""
    monkeypatch.setattr(wake_rights, "_key", lambda label: None)
    event = {"id": "whk_1", "type": webhook_wake_inbox.EVENT_TYPE, "data": {"text": "x"}}
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    monkeypatch.setattr(webhook_wake_inbox_boot, "has_texts", lambda: False)
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(
        webhooks, "run_store", lambda: SimpleNamespace(record=lambda **kw: recorded.append(kw))
    )
    assert await webhook_wake_inbox_boot.takes(CHAT.inbox, event)  # Taken, to wait.
    message = Message("d1", "crew", event)
    if bot:
        left = await webhook_wake_inbox.receive_bot("member-momo", "momo", message)
    else:
        left = await webhook_wake_inbox.receive_chat(CHAT, message)
    assert isinstance(left, NotNow) and recorded == []


@pytest.mark.parametrize(
    ("parent", "child", "on"),
    [(False, False, False), (True, False, False), (False, True, False), (True, True, True)],
    ids=["both-off", "parent-only", "child-only", "both-on"],
)
def test_new_messages_go_this_way_only_with_both_switches_on(parent, child, on):
    """It is a choice under ``channel_servers.webhook_inbox``: the start and its mark write
    through the chat's inbox only while both are on."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_channels import build_channel_servers_config

    cfg = KiroCrewConfig()
    cfg.channel_servers = build_channel_servers_config(
        {"webhook_inbox": parent, "webhook_wake_inbox": child}
    )
    assert webhook_wake_inbox_boot.switched_on(cfg) is on


@pytest.mark.asyncio
@pytest.mark.parametrize(("parent", "child"), [(True, False), (False, True), (False, False)])
async def test_with_either_switch_off_a_kept_message_still_has_its_reader(
    inbox, monkeypatch, parent, child
):
    """A message kept while both were on: a start with either off writes nothing new this
    way, but the reader side starts, so the message still runs."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_channels import build_channel_servers_config

    await keep(inbox)
    monkeypatch.setattr(webhook_wake_inbox, "_running", None)
    started: list[bool] = []

    async def start(orch, *, switched_on, wakes_expected):
        started.append(switched_on)

    monkeypatch.setattr(webhook_wake_inbox, "start_webhook_wake_inbox", start)
    cfg = KiroCrewConfig()
    cfg.channel_servers = build_channel_servers_config(
        {"webhook_inbox": parent, "webhook_wake_inbox": child}
    )
    await webhook_wake_inbox_boot.start(inbox._orch, cfg)
    assert started == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("dropped", [True, False])
async def test_a_text_that_cannot_be_decoded_is_settled_as_far_as_it_can_then_raises(dropped):
    """``webhook_settle.settle`` reads a store's text only when it needs it: a dropped row
    whose text is broken is still let go, and one that is not raises (its tries count and it
    is parked), never waits for ever, as ``webhook_inbox`` always did."""
    import binascii
    import sqlite3

    from kiro_crew.dashboard import webhook_settle

    def broken() -> str:
        raise binascii.Error("bad base64")

    done: list[str] = []

    class Reader:
        key, name, unreadable = CHAT.tab, "test", "cannot be read"
        read_errors = (OSError, sqlite3.Error)

        def waits(self):
            return None

        async def done(self, delivery_id):
            done.append(delivery_id)

        def handed(self, delivery_id):
            return False

        async def read(self, delivery_id, at):
            held = webhook_settle.Held("ci", broken, False, {}, "", {}, "wht_abc", {})
            return dropped, held

    state = state_with(None)
    if dropped:
        assert await webhook_settle.settle(Reader(), state, "whk_1", 1.0) is None
        assert done == ["whk_1"]
    else:
        with pytest.raises(ValueError):
            await webhook_settle.settle(Reader(), state, "whk_1", 1.0)


# ── ``channel_host.held_text``: a webhook row is a held-text kind that hands over itself ──


@pytest.mark.asyncio
async def test_a_webhook_row_names_its_text_as_held_text_and_hands_itself_over(inbox):
    """The row names its hidden text under ``held_text``'s key, bound to its own id, and
    its kind hands its rows over itself: the shared readers never read, hold or show it."""
    from kiro_crew.channel_host import held_text

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    assert held_text.held_of(event) == (webhook_wake_inbox.HELD_KIND, "whk_1")
    webhook_wake_inbox_boot.register_held()
    assert held_text.hands_over(event)
    assert held_text.resolve(event, CHAT.inbox) is None
    assert held_text.read_all([("whk_1", event)], CHAT.inbox) == {}


@pytest.mark.asyncio
async def test_a_webhook_row_let_go_by_a_shared_reader_takes_only_its_own_inbox_text(inbox):
    """A row the shared readers let go with no hand-over removes its text, only for the
    inbox it was kept for, also with this side not up."""
    from kiro_crew.channel_host import held_text

    await keep(inbox)
    ((_, event),) = inbox._orch._wakes.sent
    webhook_wake_inbox_boot.register_held()
    other = Conversation("chat-2", "dashboard_chat-2", "2026-12-31T00:00:00")
    held_text.let_go(event, other.inbox)
    assert inbox._texts.get("whk_1", CHAT.inbox) is not None
    held_text.let_go(event, CHAT.inbox)
    assert inbox._texts.get("whk_1", CHAT.inbox) is None


@pytest.mark.asyncio
async def test_the_boot_registers_the_kind_whatever_the_switches_say(monkeypatch):
    from kiro_crew.channel_host import held_text

    monkeypatch.setattr(webhook_wake_inbox_boot, "has_texts", lambda: False)
    cfg = SimpleNamespace(
        channel_servers=SimpleNamespace(webhook_inbox=False, webhook_wake_inbox=False)
    )
    await webhook_wake_inbox_boot.start(SimpleNamespace(), cfg)
    event = {
        "id": "whk_9",
        "type": webhook_wake_inbox.EVENT_TYPE,
        "data": {held_text.HELD_KEY: held_text.reference(webhook_wake_inbox.HELD_KIND, "whk_9")},
    }
    assert held_text.hands_over(event)
