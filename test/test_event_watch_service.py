"""The event-watch scheduler: one message per change, none for none, and when it stops."""

from __future__ import annotations

import asyncio
import itertools
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import webhooks
from kiro_crew.dashboard import webhook_delivery
from kiro_crew.dashboard.webhook_delivery import Delivery
from kiro_crew.event_watch import engine, service, sources, store
from kiro_crew.event_watch.service import WatchService
from kiro_crew.event_watch.sources import PollResult, WatchError, WatchField, WatchItem
from kiro_crew.event_watch.store import WatchStore
from kiro_crew.testing.wait import async_wait_until


class FakeSource:
    kind = "fake"
    label = "Fake"
    fields = (WatchField("what", "What"),)
    min_interval_seconds = 10

    def __init__(self) -> None:
        self.answer: list[WatchItem] | Exception = []
        self.polls = 0
        self.given: list[str] = []

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        return params

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult:
        self.polls += 1
        self.given.append(cursor)
        if isinstance(self.answer, Exception):
            raise self.answer
        return PollResult(tuple(self.answer), f"after-{self.polls}")


@pytest.fixture
def world(tmp_path: Path, monkeypatch):
    sources._load_builtins()
    fake = FakeSource()
    monkeypatch.setitem(sources._SOURCES, "fake", fake)
    monkeypatch.setattr(webhooks, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(service, "_audit", lambda *a, **k: None)
    # One clock for the switch and the watches; each read is later than the one before.
    ticks = itertools.count(1_800_000_000)
    clock = SimpleNamespace(time=lambda: float(next(ticks)), monotonic=time.monotonic)
    for module in (webhooks, service, store):
        monkeypatch.setattr(module, "time", clock)
    sent: list[dict] = []
    world = SimpleNamespace(source=fake, sent=sent, answer=Delivery(status="started"), rung=[])

    async def deliver(state, target, *, label, text, instruction, connection, cut_mark, created_by):
        if not world.answer.refused:
            sent.append({"target": target, "label": label, "text": text, "do": instruction})
            assert (connection, created_by) == (world.row["id"], "watch")
            cut_at = world.store.get(connection).get("cut_at")
            off_at = webhooks.token_store().switched_off_at()
            assert cut_mark == webhooks.cut_mark(off_at, cut_at)
            if world.answer.queue_id:
                named = {"webhookConnection": connection}
                entry = {"id": world.answer.queue_id, "kind": "webhook_message", "meta": named}
                world.queue.append(entry)
        return world.answer

    monkeypatch.setattr(webhook_delivery, "deliver_message", deliver)
    bus = SimpleNamespace(push=world.rung.append)
    world.queue = []
    chats = {"chat-1": SimpleNamespace(_queue=world.queue)}
    world.state = SimpleNamespace(_background_tasks=set(), notification_bus=bus, _slots=chats)
    world.store = WatchStore(tmp_path)
    world.service = WatchService(world.state, world.store)
    world.row = world.store.create(
        label="mine",
        source="fake",
        params={"what": "x"},
        target={"kind": "chat", "id": "chat-1"},
        instruction="Fix it.",
        interval=60,
    )
    return world


def _item(id: str, version: str = "1") -> WatchItem:
    return WatchItem(id, version, f"title {id}")


async def _check(world, *items: WatchItem) -> float:
    world.source.answer = list(items)
    return await world.service.check(world.row)


@pytest.mark.asyncio
async def test_the_first_poll_records_and_each_later_change_is_one_message(world) -> None:
    await _check(world, _item("a"), _item("b"))
    assert world.sent == []
    await _check(world, _item("a"), _item("b"))
    assert world.sent == []
    await _check(world, _item("a", "2"), _item("b"), _item("c"))
    assert len(world.sent) == 1
    message = world.sent[0]
    assert (message["target"]["id"], message["label"], message["do"]) == (
        "chat-1",
        "mine",
        "Fix it.",
    )
    assert '"a"' in message["text"] and '"c"' in message["text"] and '"b"' not in message["text"]
    await _check(world, _item("a", "2"), _item("b"), _item("c"))
    assert len(world.sent) == 1


@pytest.mark.asyncio
async def test_a_restart_neither_repeats_nor_misses(world) -> None:
    await _check(world, _item("a"))
    world.service = WatchService(world.state, WatchStore(world.store._dir.parent))
    await _check(world, _item("a"), _item("b"))
    assert len(world.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [webhook_delivery.QUEUE_FULL, webhook_delivery.CHAT_LIMIT])
async def test_news_there_was_no_room_for_is_sent_later_once(world, full) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(refused=full)
    assert await _check(world, _item("a"), _item("b")) > 60
    world.answer = Delivery(status="queued")
    await _check(world, _item("a"), _item("b"))
    await _check(world, _item("a"), _item("b"))
    assert len(world.sent) == 1
    assert world.store.load_state(world.row["id"]).failures == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [webhook_delivery.QUEUE_FULL, webhook_delivery.CHAT_UNAVAILABLE])
async def test_news_that_is_gone_by_the_next_poll_is_still_sent(world, full) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(refused=full)
    await _check(world, _item("a", "2"), _item("b"))
    world.answer = Delivery(status="queued")
    await _check(world, _item("a", "3"))
    [message] = world.sent
    assert '"b"' in message["text"] and message["text"].count('"id": "a"') == 1
    await _check(world, _item("a", "3"))
    assert len(world.sent) == 1


@pytest.mark.asyncio
async def test_news_past_what_is_kept_is_still_counted(world, monkeypatch) -> None:
    monkeypatch.setattr(engine, "ITEMS_MAX", 3)
    await _check(world)
    world.answer = Delivery(refused=webhook_delivery.QUEUE_FULL)
    await _check(world, _item("a"), _item("b"), _item("c"))
    await _check(world, _item("d"), _item("e"))
    held = world.store.load_state(world.row["id"])
    assert ([row["id"] for row in held.pending], held.pending_more) == (["c", "d", "e"], 2)
    world.answer = Delivery(status="queued")
    await _check(world)
    assert world.sent[0]["text"].startswith("5 new or changed")
    assert world.store.load_state(world.row["id"]).pending_more == 0


@pytest.mark.asyncio
async def test_a_cursor_is_kept_only_with_the_items_it_covers(world, monkeypatch) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(refused=webhook_delivery.QUEUE_FULL)
    await _check(world, _item("b"))
    held = world.store.load_state(world.row["id"])
    assert (held.cursor, [row["id"] for row in held.pending]) == ("after-2", ["b"])
    world.answer = Delivery(status="started")
    saves: list = []
    keep = world.store.save_state
    monkeypatch.setattr(
        world.store,
        "save_state",
        lambda row, state: (saves.append((len(world.sent), state)), keep(row, state)),
    )
    await _check(world, _item("b"))
    assert world.source.given == ["", "after-1", "after-2"]
    [(told, saved)] = saves
    assert told == 1 and saved.cursor == "after-3"
    assert engine.item_key(_item("b")) in saved.seen
    assert saved.pending == []


@pytest.mark.asyncio
async def test_a_poll_that_finds_nothing_new_writes_nothing(world, monkeypatch) -> None:
    await _check(world, _item("a"))
    monkeypatch.setattr(world.source, "polls", 0)  # the same cursor as before
    monkeypatch.setattr(world.store, "save_state", lambda *a: pytest.fail("wrote"))
    await _check(world, _item("a"))


@pytest.mark.asyncio
async def test_a_lost_sign_in_backs_off_then_pauses_with_its_reason(world) -> None:
    await _check(world, _item("a"))
    world.source.answer = WatchError("auth", "sign in again")
    waits = [await world.service.check(world.row) for _ in range(3)]
    assert waits == [120, 240, 480]
    row = world.store.get(world.row["id"])
    assert (row["enabled"], row["paused_reason"]) == (False, "auth")
    assert world.store.load_state(row["id"]).error == "sign in again"
    assert [note.title for note in world.rung] == ["Watch paused: mine"]
    assert world.rung[0].waits_on_person
    assert world.sent == []


@pytest.mark.asyncio
async def test_a_service_that_is_down_never_pauses_the_watch(world) -> None:
    world.source.answer = WatchError("unavailable", "down")
    for _ in range(20):
        assert await world.service.check(world.row) <= 3600
    assert world.store.get(world.row["id"])["enabled"] is True


@pytest.mark.asyncio
async def test_a_target_that_is_gone_pauses(world) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(refused=webhook_delivery.CHAT_UNAVAILABLE)
    for _ in range(3):
        await _check(world, _item("b"))
    assert world.store.get(world.row["id"])["paused_reason"] == "target_unavailable"


@pytest.mark.asyncio
async def test_an_error_inside_a_source_is_contained(world) -> None:
    world.source.answer = KeyError("secret-detail")
    await world.service.check(world.row)
    saved = world.store.load_state(world.row["id"])
    assert saved.error_code == "unavailable"
    assert "secret-detail" not in saved.error


@pytest.mark.asyncio
async def test_the_webhook_switch_stops_watches_too(world, monkeypatch) -> None:
    monkeypatch.setattr(webhooks.WebhookTokenStore, "is_switch_on", lambda self: False)
    await _check(world, _item("a"))
    with pytest.raises(WatchError) as refused:
        await world.service.preview("fake", {"what": "x"})
    assert refused.value.code == "webhooks_off"
    assert world.source.polls == 0


@pytest.mark.asyncio
async def test_a_watch_paused_while_it_polls_wakes_nobody(world) -> None:
    await _check(world, _item("a"))
    world.store.update(world.row["id"], enabled=False)
    await _check(world, _item("b"))
    assert world.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [[_item("b")], WatchError("auth", "sign in again")])
async def test_a_pause_and_resume_during_a_poll_ends_that_poll(world, monkeypatch, answer) -> None:
    await _check(world, _item("a"))
    poll = world.source.poll

    async def poll_while_toggled(params, cursor):
        world.store.update(world.row["id"], enabled=False, paused_reason="owner")
        await world.service.resume(world.store.get(world.row["id"]))
        world.store.update(world.row["id"], enabled=True, paused_reason="")
        return await poll(params, cursor)

    monkeypatch.setattr(world.source, "poll", poll_while_toggled)
    world.source.answer = answer
    await world.service.check(world.row)
    assert world.sent == []
    assert world.store.load_state(world.row["id"]) == engine.WatchState()


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [False, True])
async def test_webhooks_turned_off_during_a_poll_end_it(world, monkeypatch, again) -> None:
    await _check(world, _item("a"))
    poll = world.source.poll

    async def poll_while_toggled(params, cursor):
        webhooks.token_store().set_switch(False)
        if again:
            webhooks.token_store().set_switch(True)
        return await poll(params, cursor)

    monkeypatch.setattr(world.source, "poll", poll_while_toggled)
    await _check(world, _item("b"))
    assert world.sent == []
    webhooks.token_store().set_switch(True)
    monkeypatch.setattr(world.source, "poll", poll)
    await _check(world, _item("b"))
    assert len(world.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["pause", "delete", "switch"])
async def test_a_watch_stopped_while_it_waits_for_a_slot_never_polls(world, stop) -> None:
    for _ in range(service.MAX_POLLS):
        await world.service._slots.acquire()
    waiting = asyncio.create_task(world.service.check(world.row))
    await async_wait_until(lambda: world.service._slots._waiters)
    if stop == "pause":
        world.store.update(world.row["id"], enabled=False)
    elif stop == "delete":
        world.store.delete(world.row["id"])
    else:
        webhooks.token_store().set_switch(False)
    world.service._slots.release()
    await waiting
    assert world.source.polls == 0


@pytest.mark.asyncio
async def test_a_test_of_a_watch_deleted_meanwhile_never_polls(world) -> None:
    world.store.delete(world.row["id"])
    with pytest.raises(WatchError, match="deleted"):
        await world.service.preview("fake", {"what": "x"}, world.row["id"])
    assert world.source.polls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("at_first", [False, True])
async def test_a_list_that_is_too_long_is_still_checked(world, monkeypatch, at_first) -> None:
    monkeypatch.setattr(engine, "ITEMS_MAX", 3)
    if at_first:
        world.source.answer = [_item(name) for name in "zabc"]
        await _check(world, *world.source.answer)
        world.source.answer[0] = _item("z", "2")
        found = await world.service.preview("fake", {}, world.row["id"])
        assert [item.id for item in found.fresh] == ["z"] and len(found.items) == 2
        world.source.answer = [_item("more:items")]
        named_so = await world.service.preview("fake", {})
        assert named_so.limit is None and len(named_so.items) == 1
        assert found.limit is not None and "too long" in found.limit.title
        await _check(world, *(_item(name) for name in "nabc"))
        assert '"n"' in world.sent[0]["text"]
        return
    await _check(world, _item("a"), _item("b"), _item("c"))
    long = (_item("n"), _item("a"), _item("b"), _item("c"))
    await _check(world, *long)
    [message] = world.sent
    assert '"n"' in message["text"] and "too long" in message["text"]
    await _check(world, *long)
    assert len(world.sent) == 1


@pytest.mark.asyncio
async def test_news_in_a_busy_chats_queue_outlives_a_restart(world) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("a"), _item("b"))
    await _check(world, _item("a"), _item("b"))
    world.answer = Delivery(status="queued", queue_id="q2")
    await _check(world, _item("a"), _item("b"), _item("c"))
    assert _waiting(world) == ["q1", "q2"]
    first, second = [message["text"] for message in world.sent]

    _restart(world)
    world.answer = Delivery(status="started")
    await _check(world, _item("a"), _item("b"), _item("c"), _item("d"))
    # Each as it was and in its order, before what is new.
    assert [message["text"] for message in world.sent[:2]] == [first, second]
    assert len(world.sent) == 3 and '"d"' in world.sent[2]["text"]
    world.sent.clear()
    await _check(world, _item("a"), _item("b"), _item("c"), _item("d"))
    assert world.sent == [] and _waiting(world) == []


def _waiting(world) -> list[str]:
    return [m["entry"] for m in world.store.load_state(world.row["id"]).waiting]


def _restart(world) -> None:
    """Another gateway process: its queues are empty and it knows nothing of the old ones."""
    for task in world.state._background_tasks:
        task.cancel()
    world.queue.clear()
    world.sent.clear()
    world.service = WatchService(world.state, world.store)


@pytest.mark.asyncio
async def test_a_queued_message_that_ran_is_not_sent_after_a_restart(world, monkeypatch) -> None:
    """Though no check came between: the queues are looked at on their own."""
    monkeypatch.setattr(service, "SETTLE_SECONDS", 0)
    await _check(world, _item("a"))
    for entry, found in (("q1", "b"), ("q2", "c")):
        world.answer = Delivery(status="queued", queue_id=entry)
        await _check(world, _item(found))
    world.queue.pop(0)
    await async_wait_until(lambda: _waiting(world) == ["q2"], off_loop=True)
    _restart(world)
    world.answer = Delivery(status="started")
    await _check(world, _item("c"))
    [message] = world.sent
    assert '"c"' in message["text"] and '"b"' not in message["text"]


@pytest.mark.asyncio
async def test_a_queue_that_empties_as_the_gateway_stops_is_kept(world, monkeypatch) -> None:
    import kiro_crew.session

    monkeypatch.setattr(service, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(kiro_crew.session, "process_shutdown_requested", lambda sessions: True)
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("b"))
    world.queue.clear()
    await async_wait_until(lambda: world.service._settling.done())
    assert _waiting(world) == ["q1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["auth", "owner"])
async def test_a_watch_that_paused_itself_sends_what_a_restart_left(world, reason) -> None:
    """It polls no more, so its start does it; the owner's own pause ended its messages."""
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("b"))
    if reason == "auth":
        assert world.store.pause_failed(world.row, "auth")
    else:
        world.store.update(world.row["id"], enabled=False, paused_reason="owner")
    _restart(world)
    world.answer = Delivery(status="started")
    await world.service._send_left()
    await world.service._send_left()
    assert len(world.sent) == (1 if reason == "auth" else 0)
    assert _waiting(world) == ([] if reason == "auth" else ["q1"])


@pytest.mark.asyncio
async def test_a_start_that_cannot_read_the_store_sends_what_is_left_later(
    world, monkeypatch
) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("b"))
    assert world.store.pause_failed(world.row, "auth")
    _restart(world)
    world.answer = Delivery(status="started")
    monkeypatch.setattr(service, "STORE_RETRY_SECONDS", 0)
    monkeypatch.setattr("kiro_crew.dashboard.server.await_crewmate_prune_settled", AsyncMock())
    switch_on = AsyncMock(side_effect=[webhooks.WebhookStoreUnreadable("no"), True])
    monkeypatch.setattr(service, "switch_on", switch_on)
    await world.service._run(1e-9)
    assert len(world.sent) == 1 and _waiting(world) == []


@pytest.mark.asyncio
async def test_a_left_message_that_runs_at_once_is_not_sent_again(world, monkeypatch) -> None:
    """It can be gone from the queue before its new entry is written down."""
    monkeypatch.setattr(service, "SETTLE_SECONDS", 0)
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("b"))
    assert world.store.pause_failed(world.row, "auth")
    _restart(world)
    world.answer = Delivery(status="queued", queue_id="q2")
    change = world.service._change

    async def ran_first(row, **changes):
        world.queue.clear()
        for _ in range(20):
            await asyncio.sleep(0)
        assert world.service._queued == {"q2": row["id"]}
        await change(row, **changes)

    monkeypatch.setattr(world.service, "_change", ran_first)
    await world.service._send_left()
    await async_wait_until(lambda: _waiting(world) == [], off_loop=True)


@pytest.mark.asyncio
async def test_what_a_restart_left_waits_while_the_chat_has_no_room(world) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("b"))
    _restart(world)
    world.answer = Delivery(refused=webhook_delivery.QUEUE_FULL)
    await _check(world, _item("b"), _item("c"))
    saved = world.store.load_state(world.row["id"])
    assert (_waiting(world), [row["id"] for row in saved.pending]) == (["q1"], ["c"])
    world.answer = Delivery(status="started")
    await _check(world, _item("b"), _item("c"))
    assert ['"b"' in m["text"] for m in world.sent] == [True, False]


@pytest.mark.asyncio
async def test_only_the_first_poll_says_what_it_could_not_record(world, monkeypatch) -> None:
    async def poll(params, cursor):
        return PollResult((_item("a"),), "c", partial=not cursor)

    monkeypatch.setattr(world.source, "poll", poll)
    assert (await world.service.preview("fake", {})).partial is True
    await world.service.check(world.row)
    await world.service.check(world.row)
    assert world.store.load_state(world.row["id"]).partial is True
    assert (await world.service.preview("fake", {}, world.row["id"])).partial is True


@pytest.mark.asyncio
async def test_news_the_queue_let_go_is_not_sent_again(world) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(status="queued", queue_id="q1")
    await _check(world, _item("a"), _item("b"))
    world.queue.clear()
    await _check(world, _item("a"), _item("b"))
    assert _waiting(world) == []
    world.service = WatchService(world.state, world.store)
    await _check(world, _item("a"), _item("b"))
    assert len(world.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["pending", "waiting"])
async def test_news_held_from_before_webhooks_went_off_is_dropped(world, held) -> None:
    await _check(world, _item("a"))
    full = Delivery(refused=webhook_delivery.QUEUE_FULL)
    world.answer = full if held == "pending" else Delivery(status="queued", queue_id="q1")
    await _check(world, _item("a"), _item("b"))
    assert getattr(world.store.load_state(world.row["id"]), held)
    webhooks.token_store().set_switch(False)
    webhooks.token_store().set_switch(True)
    _restart(world)
    world.answer = Delivery(status="started")
    await _check(world, _item("a"), _item("b"), _item("c"))
    [message] = world.sent
    assert '"c"' in message["text"] and '"b"' not in message["text"]


@pytest.mark.asyncio
async def test_held_news_is_sent_although_the_source_fails_now(world) -> None:
    await _check(world, _item("a"))
    world.answer = Delivery(refused=webhook_delivery.QUEUE_FULL)
    await _check(world, _item("a"), _item("b"))
    world.answer = Delivery(status="started")
    world.source.answer = WatchError("auth", "sign in again")
    await world.service.check(world.row)
    await world.service.check(world.row)
    assert len(world.sent) == 1 and '"b"' in world.sent[0]["text"]
    saved = world.store.load_state(world.row["id"])
    assert (saved.error_code, saved.failures, saved.pending) == ("auth", 2, [])


@pytest.mark.asyncio
async def test_a_pause_and_resume_during_a_delivery_leaves_no_memory(world, monkeypatch) -> None:
    await _check(world, _item("a"))

    async def deliver(*args, **kwargs):
        world.store.update(world.row["id"], enabled=False, paused_reason="owner")
        await world.service.resume(world.store.get(world.row["id"]))
        world.store.update(world.row["id"], enabled=True, paused_reason="")
        return Delivery(refused=webhook_delivery.QUEUE_FULL)

    monkeypatch.setattr(webhook_delivery, "deliver_message", deliver)
    monkeypatch.setattr(engine, "should_pause", lambda code, failures: True)
    await _check(world, _item("a"), _item("b"))
    assert world.store.load_state(world.row["id"]) == engine.WatchState()
    assert world.rung == [] and world.service.checked == {}
    assert world.store.get(world.row["id"])["enabled"] is True


@pytest.mark.asyncio
async def test_a_check_counts_as_done_once_it_is_saved(world, monkeypatch) -> None:
    poll = world.source.poll

    async def polling(params, cursor):
        assert world.row["id"] not in world.service.checked
        return await poll(params, cursor)

    monkeypatch.setattr(world.source, "poll", polling)
    await _check(world, _item("a"))
    assert world.service.checked[world.row["id"]] > 0
    assert world.store.load_state(world.row["id"]).checked_at > 0


@pytest.mark.asyncio
async def test_the_watch_that_waited_longest_goes_first(world, monkeypatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(service, "MAX_POLLS", 1)

    async def turn(row):
        started.append(row["id"])

    monkeypatch.setattr(world.service, "_turn", turn)
    rows = [{"id": name, "interval_seconds": 60} for name in ("first", "second", "third")]
    world.service._due = {"first": -1.0, "second": -3.0, "third": -2.0}
    world.service._start_due(rows, False)
    await async_wait_until(lambda: started)
    assert started == ["second"]


@pytest.mark.asyncio
async def test_a_test_waits_for_one_of_the_poll_slots(world, monkeypatch) -> None:
    gate, running, most = asyncio.Event(), 0, 0

    async def poll(params, cursor):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await gate.wait()
        running -= 1
        return PollResult((), "")

    monkeypatch.setattr(world.source, "poll", poll)
    tests = [asyncio.create_task(world.service.preview("fake", {})) for _ in range(6)]
    await async_wait_until(lambda: running == service.MAX_POLLS)
    gate.set()
    await asyncio.gather(*tests)
    assert most == service.MAX_POLLS


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "messages"), [("owner", 0), ("auth", 1)])
async def test_what_happened_during_a_pause(world, reason: str, messages: int) -> None:
    """Not news after the owner's own pause; news after a failure's."""
    await _check(world, _item("a"))
    await world.service.resume({**world.row, "paused_reason": reason})
    await _check(world, _item("a"), _item("b"))
    assert len(world.sent) == messages
    await _check(world, _item("a"), _item("b"), _item("c"))
    assert len(world.sent) == messages + 1


@pytest.mark.asyncio
async def test_a_preview_wakes_nobody_and_saves_nothing(world) -> None:
    await _check(world, _item("a"))
    world.source.answer = [_item("a"), _item("b")]
    before = world.store.load_state(world.row["id"])
    found = await world.service.preview("fake", {}, world.row["id"])
    assert [i.id for i in found.items] == ["a", "b"]
    assert [i.id for i in found.fresh] == ["b"]
    assert world.store.load_state(world.row["id"]) == before
    assert world.sent == []


# -- the loop --


def _parked(world, monkeypatch) -> list[float | None]:
    """How long the loop waits each time it has started every poll that is due."""
    waits: list[float | None] = []
    wait = world.service._wait

    async def spy(seconds: float | None) -> None:
        waits.append(seconds)
        await wait(seconds)

    monkeypatch.setattr(world.service, "_wait", spy)
    return waits


async def _stop(world) -> None:
    for task in list(world.state._background_tasks):
        task.cancel()
    await asyncio.gather(*world.state._background_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_no_task_stays_when_no_watch_is_on(world) -> None:
    world.store.update(world.row["id"], enabled=False)
    world.service.changed()
    await async_wait_until(lambda: not world.state._background_tasks)
    assert world.source.polls == 0
    world.store.update(world.row["id"], enabled=True)
    world.service.changed(world.row["id"])
    await async_wait_until(lambda: world.source.polls == 1)
    await _stop(world)


@pytest.mark.asyncio
async def test_a_new_watch_is_polled_at_once_and_then_on_its_interval(world, monkeypatch) -> None:
    waits = _parked(world, monkeypatch)
    world.service.changed(world.row["id"])
    await async_wait_until(lambda: waits and waits[-1])
    assert world.source.polls == 1
    assert waits[-1] == pytest.approx(world.row["interval_seconds"], abs=5)
    world.service.changed(world.row["id"])
    await async_wait_until(lambda: world.source.polls == 2)
    await _stop(world)


@pytest.mark.asyncio
async def test_no_more_polls_run_at_once_than_there_are_workers(world, monkeypatch) -> None:
    gate, running = asyncio.Event(), []

    async def check(row) -> float:
        running.append(row["id"])
        await gate.wait()
        return 60.0

    monkeypatch.setattr(world.service, "check", check)
    waits = _parked(world, monkeypatch)
    for n in range(9):
        world.store.create(
            label=f"w{n}", source="fake", params={}, target={"kind": "new", "id": ""},
            instruction="", interval=60,
        )  # fmt: skip
    world.service.changed()
    await async_wait_until(lambda: len(running) == service.MAX_POLLS)
    assert waits == [None]
    world.service._changed.set()
    await async_wait_until(lambda: len(waits) == 2)
    assert (len(running), waits[-1]) == (service.MAX_POLLS, None)
    gate.set()
    await async_wait_until(lambda: len(set(running)) == 10)
    assert len(running) == 10
    await _stop(world)


def test_registering_a_source_loads_no_built_in_one(monkeypatch) -> None:
    """An edition registers in every process it composes; a lookup loads the rest."""
    monkeypatch.setattr(sources, "_SOURCES", {})
    monkeypatch.setattr(sources, "_builtins_loaded", False)
    fake = FakeSource()
    sources.register_watch_source(fake)
    assert sources._SOURCES == {"fake": fake}
    assert sources._builtins_loaded is False
    kinds = [source.kind for source in sources.watch_sources()]
    assert kinds == [*sources.BUILTIN_KINDS, "fake"]
    assert sources.watch_source("fake") is fake


@pytest.mark.parametrize("loaded", [False, True])
def test_a_source_kind_is_registered_once(monkeypatch, loaded: bool) -> None:
    monkeypatch.setattr(sources, "_SOURCES", {})
    monkeypatch.setattr(sources, "_builtins_loaded", False)
    if loaded:
        sources.watch_sources()
    fake = FakeSource()
    sources.register_watch_source(fake)
    with pytest.raises(ValueError, match="already registered"):
        sources.register_watch_source(FakeSource())
    for kind in sources.BUILTIN_KINDS:
        fake.kind = kind
        with pytest.raises(ValueError, match="built in"):
            sources.register_watch_source(fake)
    fake.kind = "Bad Kind"
    with pytest.raises(ValueError):
        sources.register_watch_source(fake)


def test_every_built_in_source_meets_the_contract() -> None:
    kinds = [source.kind for source in sources.watch_sources()]
    assert kinds[:5] == ["github", "gitlab", "mcp_tool", "command", "file"]
    for source in sources.watch_sources():
        assert isinstance(source, sources.WatchSource)
        assert source.min_interval_seconds > 0
        names = {field.name for field in source.fields}
        assert set(getattr(source, "choices", {})) <= names
