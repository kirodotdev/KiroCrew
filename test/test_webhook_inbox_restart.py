"""``channel_servers.webhook_inbox``: a webhook message the gateway took outlives a restart.

Real route, chat, queue drain and store (``webhook_connection_helpers``); only the agent
process is scripted. A gateway death is the chat's queue in memory cleared, the inbox of
that life stopped and the store's clock moved past every lease it held; the next life is
a new :class:`webhook_inbox.WebhookInbox` on the same file.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from webhook_connection_helpers import desk_fixture, injected, wired_fixture

from kiro_crew import webhooks
from kiro_crew.channel_host.deliver import _holds_delivery, _row_on_disk
from kiro_crew.config.sections_channels import build_channel_servers_config
from kiro_crew.dashboard import remote_ended, webhook_delivery, webhook_inbox, webhook_settle
from kiro_crew.dashboard.chat_persistence import (
    _local_turn_prompt,
    _save_slot_to_history,
    rehydrate_slot_from_history_async,
)
from kiro_crew.dashboard.chat_runner import _begin_local_turn_marker, _local_turn_opening_row
from kiro_crew.dashboard.handlers import hooks_webhook_admission
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events import worker
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

__all__ = ["desk_fixture", "wired_fixture"]


class Life:
    """Starts gateway lives over one desk and one store file, with a clock the test moves."""

    def __init__(self, desk, monkeypatch) -> None:
        self.desk = desk
        # One clock for every stamp: the route's admission, a Stop's cutoff and the
        # store's leases. It moves only when the test moves it.
        self.clock = ManualClock()
        self.clock.install(monkeypatch, hooks_webhook_admission)
        self.orch = SimpleNamespace(dashboard_state=desk.state)
        folder = webhooks.config_dir() / webhooks.SECRETS_DIRNAME

        def opened():
            store = store_mod.SqliteStore(folder / webhook_inbox.FILENAME, clock=self.clock.time)
            return store, webhook_inbox._Drops(folder / webhook_inbox.DROPS_FILENAME)

        monkeypatch.setattr(webhook_inbox, "_open", opened)
        # A stopped gateway's worker may be inside a claim on its thread: counted, so a
        # death waits for it to land before it moves the clock past the lease it takes.
        self.claiming = 0
        claim, count = store_mod.Account.claim, threading.Lock()

        def counted(port, **kwargs):
            with count:
                self.claiming += 1
            try:
                return claim(port, **kwargs)
            finally:
                with count:
                    self.claiming -= 1

        monkeypatch.setattr(store_mod.Account, "claim", counted)
        monkeypatch.setattr(webhook_inbox, "POLL_SECS", 0.01)  # flake-ok: a poll period
        monkeypatch.setattr(webhook_inbox, "RETRY_MAX_SECS", 0.02)  # flake-ok: a poll period

    async def start(self) -> webhook_inbox.WebhookInbox:
        await webhook_inbox.start_webhook_inbox(self.orch)
        inbox = webhook_inbox.running()
        assert isinstance(inbox, webhook_inbox.WebhookInbox)
        return inbox

    async def stop(self) -> None:
        """This life's inbox stops; a claim its worker was making has landed."""
        await webhook_inbox.stop_webhook_inbox()
        await async_wait_until(lambda: self.claiming == 0)

    async def die(self, slot) -> None:
        """The gateway is killed: its inbox stops, the chat's queue is gone, leases end."""
        await self.stop()
        slot._queue.clear()
        self.clock.advance(3600)
        self.desk.agent.release.set()
        await self.desk.quiet(slot)


@pytest_asyncio.fixture(name="life")
async def life_fixture(desk, monkeypatch):
    yield Life(desk, monkeypatch)
    await webhook_inbox.stop_webhook_inbox()


def waiting(inbox: webhook_inbox.WebhookInbox, slot) -> int:
    port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
    return sum(box["waiting"] for box in port.backlog()["inboxes"])


def webhook_cards(slot) -> list[dict]:
    return [entry for entry in slot._queue if DELIVERY_ID_META_KEY in (entry.get("meta") or {})]


async def busy_chat(desk, life, *texts: str):
    slot = desk.open_chat()
    made = await desk.connect()
    inbox = await life.start()
    desk.agent.hold = True
    assert (await desk.send(made["token"], "build-7 failed"))[1]["status"] == "started"
    await async_wait_until(lambda: desk.agent.prompts)
    for text in texts:
        assert (await desk.send(made["token"], text)) == (202, {"ok": True, "status": "queued"})
    assert waiting(inbox, slot) == len(texts)
    return slot, made, inbox


@pytest.mark.asyncio
async def test_a_message_waiting_when_the_gateway_dies_starts_one_turn_after_the_restart(
    desk, life
):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    assert len(desk.agent.prompts) == 1

    inbox = await life.start()

    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)
    assert "build-8 failed" in desk.agent.prompts[1]
    rows = injected(slot)
    assert ["build-8 failed" in row["content"] for row in rows] == [False, True]
    assert rows[1]["meta"][DELIVERY_ID_META_KEY].startswith("whk_")
    assert rows[1]["meta"]["outOfMemory"] is True
    assert len(desk.agent.prompts) == 2


@pytest.mark.asyncio
async def test_messages_waiting_when_the_gateway_dies_run_in_the_order_they_came(desk, life):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    # One card at a time goes into the chat's queue; the next waits in the inbox.
    assert len(webhook_cards(slot)) == 1
    await life.die(slot)

    inbox = await life.start()

    await async_wait_until(lambda: len(desk.agent.prompts) == 3 and not waiting(inbox, slot))
    await desk.quiet(slot)
    said = [row["content"] for row in injected(slot)]
    assert [next(n for n in "789" if f"build-{n}" in text) for text in said] == ["7", "8", "9"]


@pytest.mark.asyncio
async def test_messages_that_wait_in_one_life_run_in_order_and_are_settled(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")

    desk.agent.release.set()

    await async_wait_until(lambda: len(desk.agent.prompts) == 3 and not waiting(inbox, slot))
    await desk.quiet(slot)
    said = [row["content"] for row in injected(slot)]
    assert [next(n for n in "789" if f"build-{n}" in text) for text in said] == ["7", "8", "9"]


@pytest.mark.asyncio
async def test_a_message_whose_turn_started_before_the_death_does_not_run_again(desk, life):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    # Its turn starts and its row is saved, but the gateway dies before the row is acked.
    await life.stop()
    desk.agent.release.set()
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 2
    desk.state.flush_slot_now(slot)
    life.clock.advance(3600)

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("open_at_start", [True, False], ids=["open", "loaded-by-the-inbox"])
async def test_a_message_whose_row_only_the_turn_marker_holds_is_not_delivered_again(
    desk, life, open_at_start
):
    """Killed after the turn's admission and before the row's first save: the restart puts
    the row back from the marker, and the inbox must know it as its own message."""
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    (card,) = webhook_cards(slot)
    await life.die(slot)
    state, key = desk.state, slot.key
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)
    row = {"role": "inject", "content": card["content"], "ts": "", "meta": dict(card["meta"])}
    row["meta"].update({"mid": "m-lost", "injectKind": "webhook"})
    marker = {
        "turn_in_flight_generation": 9,
        "turn_in_flight_prompt": _local_turn_opening_row(SimpleNamespace(messages=[row])),
    }
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, f"dashboard:{key}", marker)
    del state._slots[key]
    if open_at_start:
        assert await rehydrate_slot_from_history_async(state, key) is not None

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    again = state.get_slot(key)
    await desk.quiet(again)
    assert len(desk.agent.prompts) == 1
    assert ["build-8 failed" in row["content"] for row in injected(again)] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["too-long", "write-failed", "disk-full"])
async def test_a_message_the_turn_marker_cannot_hold_is_on_disk_before_its_turn_runs(
    desk, monkeypatch, why
):
    """The id must be on disk before the model gets the message, in one place or the other."""
    slot = desk.open_chat()
    slot.append("user", "hello")  # a chat with no transcript yet is saved whole anyway
    state, log = desk.state, desk.state.conversation_log
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)
    text = "build-8 failed" if why == "write-failed" else "x" * 49_500
    meta = {"injectKind": "webhook", DELIVERY_ID_META_KEY: "evt_1"}
    slot.append("inject", text, meta=meta)
    if why == "write-failed":

        def refuse(*args, **kwargs):
            raise OSError("no")

        monkeypatch.setattr(log, "update_metadata_if", refuse)

    if why == "disk-full":

        def full(*args, **kwargs):
            raise OSError("no space")

        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence._save_slot_to_history", full)
        with pytest.raises(RuntimeError, match="did not run it"):
            await _begin_local_turn_marker(state, slot, 9, slot.messages[-1])
        return

    await _begin_local_turn_marker(state, slot, 9, slot.messages[-1])

    assert await asyncio.to_thread(_row_on_disk, log, f"dashboard:{slot.key}", "evt_1")


def test_the_turn_marker_keeps_every_delivery_a_turn_took():
    """A turn that takes several of a channel server's messages lists all their ids."""
    row = {"role": "user", "content": "two", "meta": {DELIVERY_ID_META_KEY: ["evt_1", "evt_2"]}}
    kept = _local_turn_opening_row(SimpleNamespace(messages=[row]))
    restored = _local_turn_prompt({"turn_in_flight_prompt": kept})
    assert restored is not None
    assert _holds_delivery([restored], "evt_1") and _holds_delivery([restored], "evt_2")


@pytest.mark.parametrize("planted", ["", [], ["evt_1", 7], {"id": "evt_1"}, 7])
def test_a_malformed_delivery_id_on_the_turn_marker_is_dropped(planted):
    row = {"role": "inject", "content": "x", "meta": {"mid": "m", DELIVERY_ID_META_KEY: planted}}
    restored = _local_turn_prompt({"turn_in_flight_prompt": row})
    assert restored is not None and restored["meta"] == {"mid": "m"}


@pytest.mark.asyncio
async def test_a_message_of_a_removed_connection_never_runs_after_the_restart(desk, life):
    slot, made, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    gone = await desk.client.delete(f"/api/webhooks/tokens/{made['entry']['id']}")
    assert gone.status == 200, await gone.text()

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_replaced_tokens_message_never_runs_when_the_clock_stepped_back(
    desk, life, monkeypatch
):
    slot, made, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    earlier = life.clock.time() - 7200
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: earlier))
    webhooks.token_store().rotate(made["entry"]["id"], overlap_seconds=0)

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_message_kept_before_marks_were_stored_still_runs(desk, life, monkeypatch):
    stored = webhook_inbox._event

    def without_mark(*args):
        event = stored(*args)
        del event["data"]["cut"]
        return event

    monkeypatch.setattr(webhook_inbox, "_event", without_mark)
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert "build-8 failed" in str(desk.agent.prompts[1:])


@pytest.mark.asyncio
async def test_a_row_stored_without_a_mark_is_compared_by_time(desk):
    desk.open_chat()
    made = await desk.connect()
    store, token_id = webhooks.token_store(), made["entry"]["id"]
    store.rotate(token_id, overlap_seconds=0)
    cut = next(e for e in store.list_entries() if e["id"] == token_id)["cut_at"]

    assert webhook_inbox._live_entry(token_id, {"due": cut - 1}) is None
    assert webhook_inbox._live_entry(token_id, {"due": cut + 1})


@pytest.mark.asyncio
async def test_a_paused_connection_drops_its_waiting_messages_in_this_life_too(desk, life):
    slot, made, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    paused = await desk.client.patch(
        f"/api/webhooks/tokens/{made['entry']['id']}", json={"enabled": False}
    )
    assert paused.status == 200, await paused.text()
    assert not webhook_cards(slot)

    await async_wait_until(lambda: not waiting(inbox, slot))
    desk.agent.release.set()
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


def said(slot) -> list[str]:
    return [
        next(n for n in ("10", "7", "8", "9") if f"build-{n}" in row["content"])
        for row in injected(slot)
    ]


async def hard_stop(life, slot) -> bool:
    """What a hard Stop does to the chat's queue and the inbox (``turn_stop``)."""
    at = life.clock.time()
    slot._queue.clear()
    webhook_inbox.note_hard_stop(slot.key, at)
    return await webhook_inbox.on_hard_stop(slot.key, at)


@pytest.mark.asyncio
async def test_a_cancelled_card_never_runs_after_a_restart(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    [card] = webhook_cards(slot)

    gone = await desk.client.delete(f"/api/chat/slots/{slot.key}/queue/{card['id']}")
    assert gone.status == 200, await gone.text()
    await life.die(slot)
    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_cancel_the_disk_refuses_keeps_the_card_and_the_message_runs_once(
    desk, life, monkeypatch
):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    [card] = webhook_cards(slot)

    def refused(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(webhook_inbox._Drops, "drop", refused)
        answer = await desk.client.delete(f"/api/chat/slots/{slot.key}/queue/{card['id']}")
        assert answer.status == 503
        assert (await answer.json())["code"] == "queue_cancel_not_saved"
    assert webhook_cards(slot) == [card]
    await life.die(slot)
    inbox = await life.start()

    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)
    assert said(slot) == ["7", "8"]


@pytest.mark.asyncio
async def test_a_webhook_card_cannot_be_edited_so_nothing_is_kept_twice(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    [card] = webhook_cards(slot)

    edit = await desk.client.patch(
        f"/api/chat/slots/{slot.key}/queue/{card['id']}", json={"content": "build-9 failed"}
    )

    assert edit.status == 404
    assert waiting(inbox, slot) == 1


@pytest.mark.asyncio
async def test_a_hard_stop_drops_the_waiting_messages_and_keeps_later_ones(desk, life):
    slot, made, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    assert await hard_stop(life, slot)
    # build-10 comes in after the Stop, by the one clock both read.
    life.clock.advance(1)

    assert (await desk.send(made["token"], "build-10 failed"))[1]["status"] == "queued"
    desk.agent.release.set()

    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)
    assert said(slot) == ["7", "10"]


@pytest.mark.asyncio
async def test_a_hard_stop_while_an_old_lease_holds_the_first_row_still_drops_it(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    await life.stop()
    # The gateway dies while it holds the first row's lease.
    port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
    address = port.backlog()["inboxes"][0]["address"]
    # None when the stopped worker's own claim still holds it: an old lease either way.
    port.claim(address=address, lease_seconds=600)
    slot._queue.clear()
    desk.agent.release.set()
    await desk.quiet(slot)

    inbox = await life.start()
    assert await hard_stop(life, slot)
    life.clock.advance(3600)

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_hard_stop_while_the_disk_refuses_the_chats_save_drops_what_waits(
    desk, life, monkeypatch
):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    with monkeypatch.context() as refusing:
        refusing.setattr(desk.state, "flush_slot_now", lambda _slot: False)
        assert await hard_stop(life, slot)
        desk.agent.release.set()
        await desk.quiet(slot)
        await life.die(slot)
    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_hard_stop_whose_cutoff_cannot_be_written_says_so(desk, life, monkeypatch):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")

    def refused(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(webhook_inbox._Drops, "cut", refused)

    assert not await hard_stop(life, slot)


@pytest.mark.asyncio
async def test_a_message_to_a_new_chat_is_not_kept(desk, life):
    await life.start()
    made = await desk.connect("new", "kirocrew")

    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "started"

    with webhook_inbox.running()._store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM delivery").fetchone()[0] == 0
    for slot in list(desk.state._slots.values()):
        await desk.quiet(slot)


@pytest.mark.asyncio
async def test_a_gateway_start_frees_the_rows_of_quiet_chats(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    desk.agent.release.set()
    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)
    await life.stop()

    inbox = await life.start()

    with inbox._store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM delivery").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM account").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_a_stop_between_the_check_and_the_insert_keeps_the_message_out(
    desk, life, monkeypatch
):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    loaded = webhook_delivery._load_chat

    async def stopped_meanwhile(state, key):
        # The hard Stop lands after the drop check, while the chat is being opened.
        webhook_inbox.note_hard_stop(key, life.clock.time())
        return await loaded(state, key)

    monkeypatch.setattr(webhook_delivery, "_load_chat", stopped_meanwhile)
    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_cancel_and_stop_say_not_saved_when_the_inbox_is_on_but_not_open(
    desk, life, monkeypatch
):
    def broken():
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(webhook_inbox, "_open", broken)
        await webhook_inbox.start_webhook_inbox(life.orch)
    assert webhook_inbox.running() == webhook_inbox.UNAVAILABLE
    assert not await webhook_inbox.drop_card("chat-1", "whk_1")
    assert not await webhook_inbox.on_hard_stop("chat-1", life.clock.time())

    await life.start()
    await life.stop()  # shutdown: stopped, not switched off
    assert not await webhook_inbox.drop_card("chat-1", "whk_1")
    assert not await webhook_inbox.on_hard_stop("chat-1", life.clock.time())

    monkeypatch.setattr(webhook_inbox, "_running", None)  # switched off
    assert await webhook_inbox.drop_card("chat-1", "whk_1")
    assert await webhook_inbox.on_hard_stop("chat-1", life.clock.time())


@pytest.mark.asyncio
async def test_a_drop_store_that_cannot_be_read_holds_the_message_and_never_parks_it(
    desk, life, monkeypatch
):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    reads = []

    def unreadable(*_args):
        reads.append(1)
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(webhook_inbox._Drops, "holds", unreadable)
        inbox = await life.start()
        await async_wait_until(lambda: len(reads) > 2 * worker.MAX_TRIES)
        port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
        [box] = port.backlog()["inboxes"]
        assert (box["waiting"], box["parked"]) == (1, 0)
        assert len(desk.agent.prompts) == 1

    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)


@pytest.mark.asyncio
async def test_a_new_chat_that_cannot_start_at_once_is_refused_released_and_a_retry_works(
    desk, life
):
    inbox = await life.start()
    preparing = asyncio.get_running_loop().create_future()
    desk.state.memory_startup_task = preparing
    made = await desk.connect("new", "kirocrew")
    before = set(desk.state._slots)

    status, body = await desk.send(made["token"], "build-8 failed")

    assert (status, body["code"]) == (503, "try_again")
    assert set(desk.state._slots) == before
    with inbox._store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM delivery").fetchone()[0] == 0
    preparing.set_result(None)

    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "started"
    await async_wait_until(lambda: len(desk.agent.prompts) == 1)
    for slot in list(desk.state._slots.values()):
        await desk.quiet(slot)
    assert "build-8 failed" in desk.agent.prompts[0]


@pytest.mark.asyncio
async def test_a_card_a_rewind_discards_never_runs_after_a_restart(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    [card] = webhook_cards(slot)
    # What a rewind does to the queue it discards (``chat_rewind``).
    slot._queue.clear()
    webhook_inbox.note_dropped(slot.key, [card])
    await asyncio.gather(*inbox._writes)
    await life.die(slot)

    inbox = await life.start()

    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_what_is_kept_is_the_cleaned_text_the_chat_gets(desk, life):
    slot, _, inbox = await busy_chat(desk, life, "build-8 failed")
    [card] = webhook_cards(slot)
    port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
    with inbox._store.transaction(write=False) as db:
        [payload] = [
            row[0] for row in db.execute("SELECT payload FROM delivery WHERE done IS NULL")
        ]
    data = json.loads(payload)["data"]

    assert data["text"] == card["content"]
    assert data["slot"] == slot.key
    assert port.backlog()["inboxes"][0]["key"] == webhook_inbox.INBOX_KEY


@pytest.mark.asyncio
async def test_a_message_the_store_cannot_write_is_refused_and_kept_nowhere(
    desk, life, monkeypatch
):
    slot = desk.open_chat()
    made = await desk.connect()
    await life.start()
    desk.agent.hold = True
    await desk.send(made["token"], "build-7 failed")
    await async_wait_until(lambda: desk.agent.prompts)

    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store_mod.Account, "send", full)
    status, body = await desk.send(made["token"], "build-8 failed")

    assert (status, body["code"]) == (503, "try_again")
    assert not slot._queue
    assert webhooks.run_store().list_runs()[0]["outcome"] == "undelivered"


@pytest.mark.asyncio
async def test_an_inbox_that_could_not_open_refuses_what_would_wait_in_memory(
    desk, life, monkeypatch
):
    def broken():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(webhook_inbox, "_open", broken)
    await webhook_inbox.start_webhook_inbox(life.orch)
    assert webhook_inbox.running() == webhook_inbox.UNAVAILABLE
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    # An idle chat starts the turn as with the setting off; nothing of it waits.
    assert (await desk.send(made["token"], "build-7 failed"))[1]["status"] == "started"
    await async_wait_until(lambda: desk.agent.prompts)

    status, body = await desk.send(made["token"], "build-8 failed")

    assert (status, body["code"]) == (503, "try_again")
    assert not slot._queue


@pytest.mark.asyncio
async def test_a_message_that_would_wait_before_the_inbox_has_started_is_refused(desk, life):
    webhook_inbox.mark_starting()
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    assert (await desk.send(made["token"], "build-7 failed"))[1]["status"] == "started"
    await async_wait_until(lambda: desk.agent.prompts)

    status, body = await desk.send(made["token"], "build-8 failed")

    assert (status, body["code"]) == (503, "try_again")
    assert not slot._queue
    inbox = await life.start()
    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "queued"
    assert waiting(inbox, slot) == 1


@pytest.mark.asyncio
async def test_the_inbox_is_off_by_default_and_then_a_waiting_message_is_kept_in_memory(desk):
    assert build_channel_servers_config({}).webhook_inbox is False
    assert build_channel_servers_config({"webhook_inbox": "yes"}).webhook_inbox is False
    assert webhook_inbox.running() is None
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.send(made["token"], "build-7 failed")
    await async_wait_until(lambda: desk.agent.prompts)

    assert (await desk.send(made["token"], "build-8 failed"))[1]["status"] == "queued"

    [entry] = slot._queue
    assert DELIVERY_ID_META_KEY not in entry["meta"]
    assert not (webhooks.config_dir() / webhooks.SECRETS_DIRNAME / webhook_inbox.FILENAME).exists()


@pytest.mark.asyncio
async def test_what_waits_for_a_chat_is_read_with_its_text_until_it_is_dropped(desk, life):
    """The end of a remote credential names and drops each (``remote_ended.read_inboxes``)."""
    slot, _, _ = await busy_chat(desk, life, "build-8 failed", "build-9 failed")
    held = await webhook_inbox.held_for(slot.key)
    assert [next(n for n in "89" if f"build-{n}" in text) for text in held.values()] == ["8", "9"]
    assert await webhook_inbox.held_for("another-chat") == {}

    first, second = held
    assert await webhook_inbox.drop_card(slot.key, second)
    assert list(await webhook_inbox.held_for(slot.key)) == [first]


@pytest.mark.asyncio
async def test_what_waits_goes_while_the_setting_is_off_too(desk, life, monkeypatch):
    """Else it runs in the resumed Bot once the setting is on again."""
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    monkeypatch.setattr(webhook_inbox, "_running", None)  # switched off
    (one,) = await webhook_inbox.held_for(slot.key)

    with monkeypatch.context() as refusing:
        full = Mock(side_effect=sqlite3.OperationalError("disk full"))
        refusing.setattr(webhook_inbox._Drops, "drop", full)
        assert not await webhook_inbox.drop_card(slot.key, one)
    assert await webhook_inbox.drop_card(slot.key, one)

    assert await webhook_inbox.held_for(slot.key) == {}
    inbox = await life.start()
    await async_wait_until(lambda: not waiting(inbox, slot))
    await desk.quiet(slot)
    assert len(desk.agent.prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before it is read", "before the insert"])
async def test_a_chat_that_a_resume_is_about_to_read_takes_no_message_in(
    desk, life, monkeypatch, when
):
    """It came before the Bot was let go, so the Resume drops it (``remote_ended.rereads``)."""
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    held, real, tries = remote_ended.to_reread(desk.state), webhook_delivery._load_chat, []
    if when == "before it is read":
        held.add(slot.key)

    async def load(state, key):
        tries.append(len(held))
        if when == "before the insert" and len(tries) == 1:
            held.add(key)
        return await real(state, key)

    monkeypatch.setattr(webhook_delivery, "_load_chat", load)
    answers, settle = [], webhook_settle.settle

    async def settled(*args):
        answers.append(await settle(*args))
        return answers[-1]

    monkeypatch.setattr(webhook_settle, "settle", settled)
    inbox = await life.start()
    await async_wait_until(lambda: len(answers) > 2)
    assert {answer.reason for answer in answers} == {webhook_settle.REREAD}
    assert len(desk.agent.prompts) == 1 and waiting(inbox, slot) == 1

    held.clear()
    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)


@pytest.mark.asyncio
async def test_an_inbox_that_is_on_but_not_open_is_not_read_as_empty(monkeypatch):
    """What it holds runs once it is open. Switched off, it holds nothing."""
    monkeypatch.setattr(webhook_inbox, "_running", webhook_inbox.UNAVAILABLE)
    with pytest.raises(OSError):
        await webhook_inbox.held_for("chat-1")
    monkeypatch.setattr(webhook_inbox, "_running", None)
    assert await webhook_inbox.held_for("chat-1") == {}


@pytest.mark.asyncio
async def test_an_old_file_that_is_no_database_holds_no_resume_while_the_setting_is_off(
    monkeypatch,
):
    """No start opens it, so nothing in it can run. One that is only busy has to be asked again."""
    monkeypatch.setattr(webhook_inbox, "_running", None)
    path = webhooks.config_dir() / webhooks.SECRETS_DIRNAME / webhook_inbox.FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"no database at all. " * 200)
    assert await webhook_inbox.held_for("chat-1") == {}
    assert await webhook_inbox.drop_card("chat-1", "whk_1")
    busy = Mock(side_effect=sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(webhook_inbox, "_open", busy)
    with pytest.raises(sqlite3.OperationalError):
        await webhook_inbox.held_for("chat-1")
    assert not await webhook_inbox.drop_card("chat-1", "whk_1")


def test_a_long_message_is_kept_compressed_and_read_back_the_same():
    slot = SimpleNamespace(key="chat-1")
    quoted = '"build-8" failed\n' * 2400
    message = webhook_delivery.Admitted(slot, "CI", quoted, False, {})

    event = webhook_inbox._event("whk_1", message, "tok", 1.0, "", {"kind": "chat", "id": "chat-1"})

    assert event is not None and "text_z" in event["data"]
    assert webhook_inbox._text(event["data"]) == quoted
    short = webhook_delivery.Admitted(slot, "CI", "hi", False, {})
    assert webhook_inbox._event("whk_2", short, "tok", 1.0, "", {})["data"]["text"] == "hi"


@pytest.mark.asyncio
async def test_an_open_chats_file_that_cannot_be_read_never_parks_its_message(
    desk, life, monkeypatch
):
    slot, _, _ = await busy_chat(desk, life, "build-8 failed")
    await life.die(slot)
    reads = []

    def unreadable(*_args, **_kwargs):
        reads.append(1)
        raise PermissionError("the file is held")

    with monkeypatch.context() as patch:
        patch.setattr(desk.state.conversation_log, "read_newest_first", unreadable)
        inbox = await life.start()
        await async_wait_until(lambda: len(reads) > 2 * worker.MAX_TRIES)
        port = inbox._store.for_account(webhook_inbox.ACCOUNT_PREFIX + slot.key)
        [box] = port.backlog()["inboxes"]
        assert (box["waiting"], box["parked"]) == (1, 0)

    await async_wait_until(lambda: len(desk.agent.prompts) == 2 and not waiting(inbox, slot))
    await desk.quiet(slot)
