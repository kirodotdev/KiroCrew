"""A graph request answers from the layout it has and never waits for its upkeep.

``StoreGraph.serve`` is what every graph route does before it answers; the catch-up
(placing new rows, removing forgotten ones, weights) runs in one background pass
per store. Each test holds that pass on an event, never a sleep, so what a request
does while it runs is seen exactly. Every held event is released when the test
ends, pass or fail (the ``gates`` fixture), so a held pass never runs into the next
test.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import struct
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from memory_graph_upkeep import settle
from test_memory_graph_layout_api import EVERYWHERE, _fading_store, _ready, _seed, _tier

from kiro_crew import memory_graph_service
from kiro_crew import memory_graph_sidecar as sidecar_module
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

BOX = (-1e9, -1e9, 1e9, 1e9)
#: Longest wait on an event or a thread, far under the per-test timeout.
WAIT = 30


@pytest.fixture
def gates():
    """Events a test holds a pass on; all set when the test ends, pass or fail,
    and then every upkeep thread and every thread the test registered
    (``gates.threads``) is joined, so none runs into the next test."""
    made: list[threading.Event] = []

    def gate() -> threading.Event:
        made.append(threading.Event())
        return made[-1]

    gate.threads = []  # type: ignore[attr-defined]
    yield gate
    for event in made:
        event.set()
    for t in [*gate.threads, *threading.enumerate()]:  # type: ignore[attr-defined]
        if t is not threading.current_thread() and (
            t in gate.threads or t.name.startswith("memory-graph-upkeep-")  # type: ignore[attr-defined]
        ):
            t.join(WAIT)
            assert not t.is_alive(), f"{t.name} still runs after the test"


class Held:
    """Holds every call of ``StoreGraph._reconcile`` on an event: counts the
    calls, the most that ran at once, and the threads they ran on."""

    def __init__(self, monkeypatch, gate) -> None:
        self.entered = gate()
        self.release = gate()
        self.calls = 0
        self.running = 0
        self.most = 0
        self.threads: set[int] = set()
        self._lock = threading.Lock()
        real = memory_graph_service.StoreGraph._reconcile

        def held(graph, tier, now):
            with self._lock:
                self.calls += 1
                self.running += 1
                self.most = max(self.most, self.running)
                self.threads.add(threading.get_ident())
            self.entered.set()
            try:
                assert self.release.wait(WAIT), "the test never released the catch-up"
                return real(graph, tier, now)
            finally:
                with self._lock:
                    self.running -= 1

        monkeypatch.setattr(memory_graph_service.StoreGraph, "_reconcile", held)


class Counted(list):
    """A list a test can wait on: each append wakes a waiter (``wait_len``)."""

    def __init__(self) -> None:
        super().__init__()
        self._grew = threading.Condition()

    def append(self, item) -> None:  # type: ignore[override]
        with self._grew:
            super().append(item)
            self._grew.notify_all()

    def wait_len(self, n: int, timeout: float = WAIT) -> bool:
        with self._grew:
            return self._grew.wait_for(lambda: len(self) >= n, timeout)


class Stopping(threading.Condition):
    """The graph's wake condition: ``stop()`` notifies it right after it sets its
    flag, so ``stopped`` is set at that exact point (install it once the work
    the test waits on is in hand, so no earlier notify counts)."""

    def __init__(self, lock) -> None:
        super().__init__(lock)
        self.stopped = threading.Event()

    def notify_all(self) -> None:
        super().notify_all()
        self.stopped.set()


def _passes(monkeypatch) -> Counted:
    """Count every upkeep pass that runs."""
    calls = Counted()
    real = memory_graph_service.StoreGraph._pass

    def counted(graph, *args):
        calls.append(1)
        return real(graph, *args)

    monkeypatch.setattr(memory_graph_service.StoreGraph, "_pass", counted)
    return calls


async def _built(env, name: str) -> memory_graph_service.StoreGraph:
    """A store of 30 memories with its layout built, seen by a NEW StoreGraph, as
    after a gateway restart: no stamp yet."""
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    memory_graph_service.forget_graphs()
    return memory_graph_service.graph_for(Path(tier._db_path))


def _name_topics(graph, label: str) -> None:
    """Give every topic a name, as a build that named them would."""
    db = sqlite3.connect(graph.sidecar.path)
    db.execute("UPDATE clusters SET label = ? || ' ' || id WHERE id >= 0", (label,))
    db.commit()
    db.close()


def _named_after(db: sqlite3.Connection, row: str, label: str) -> int:
    """Name the topic of *row* *label*, made from that row alone, as a build that
    took the name from its words records it (``name_parts``, ``name_rows``)."""
    (cluster,) = db.execute("SELECT cluster FROM nodes WHERE id = ?", (row,)).fetchone()
    db.execute("UPDATE clusters SET label = ? WHERE id = ?", (label, cluster))
    db.execute("DELETE FROM name_rows WHERE cluster = ?", (cluster,))
    db.execute("DELETE FROM name_parts WHERE cluster = ?", (cluster,))
    db.execute("INSERT INTO name_parts VALUES (?, 0)", (cluster,))
    db.execute("INSERT INTO name_rows VALUES (?, 0, ?)", (cluster, row))
    return cluster


def _in_topics(tier, keys: list[str]) -> None:
    """Vectors in two directions, so the memories sit in two topics (not on the
    no-topic band)."""
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        for i, key in enumerate(keys):
            v = (1.0, 0.02 * i, 0.0, 0.0) if i % 2 else (0.0, 0.0, 1.0, 0.02 * i)
            tier.db.execute(
                f"UPDATE {table} SET embedding = ? WHERE key = ?", (struct.pack("4f", *v), key)
            )
        tier.db.commit()


@pytest.mark.asyncio
async def test_the_first_request_after_a_restart_answers_ready_while_its_catch_up_waits(
    env, monkeypatch, gates
):
    graph = await _built(env, "default")
    held = Held(monkeypatch, gates)
    tier = _tier(env, "default")

    # The pass is held: an answer that waited for it would never come.
    assert graph.serve(tier) == memory_graph_service.STATUS_READY
    assert held.entered.wait(WAIT)
    assert threading.get_ident() not in held.threads
    # A second request during it starts none and does not wait either.
    worker = graph._worker
    assert graph.serve(tier, force=True) == memory_graph_service.STATUS_READY
    assert graph._worker is worker and held.calls == 1
    assert graph.catch_up_state() == {"done": 0, "total": None}

    held.release.set()
    await settle(tier._db_path)
    # The forced request asked for one more pass, run after the first, never beside it.
    assert held.calls == 2 and held.most == 1
    assert graph.catch_up_state() == {}


@pytest.mark.asyncio
async def test_a_write_during_a_catch_up_is_placed_by_the_pass_after_it(env, monkeypatch, gates):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    # Held once its rows are placed (it records the store's mark next): a write
    # now is one this pass has already gone by.
    entered, release = gates(), gates()
    real = graph.sidecar.note_content

    def note_content(mark, **kw):
        if not entered.is_set():
            entered.set()
            assert release.wait(WAIT)
        return real(mark, **kw)

    monkeypatch.setattr(graph.sidecar, "note_content", note_content)
    graph.serve(tier)
    assert entered.wait(WAIT)

    assert (
        tier.set_semantic("user.late", "written during the catch-up", 0.9, "user_explicit") is None
    )
    graph.serve(tier)
    release.set()
    await settle(tier._db_path)

    assert "user.late" in graph.sidecar.ids_in_box(BOX)


@pytest.mark.asyncio
async def test_the_overview_carries_the_catch_ups_counts_while_it_runs_and_none_after(
    env, monkeypatch, gates
):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    for i in range(5):
        assert tier.set_semantic(f"user.new{i}", f"new {i}", 0.9, "user_explicit") is None
    # One row per batch, each held: the counts are read between two batches.
    monkeypatch.setattr(memory_graph_service, "PLACE_BATCH", 1)
    entered, release = gates(), gates()
    real = graph.sidecar.place

    def place(items, **kw):
        out = real(items, **kw)
        if len(graph.sidecar.ids_in_box(BOX)) == 32:
            entered.set()
            assert release.wait(WAIT)
        return out

    monkeypatch.setattr(graph.sidecar, "place", place)
    body = await api.api_memory_graph_overview(_request(env))
    assert entered.wait(WAIT)
    during = await api.api_memory_graph_overview(_request(env))
    release.set()
    await settle(tier._db_path)
    after = await api.api_memory_graph_overview(_request(env))

    assert _json(body)["status"] == "ready"
    # Two rows are written, the second batch is held before its count: one of five.
    assert _json(during)["catchup"] == {"done": 1, "total": 5}
    assert "catchup" not in _json(after)
    assert {f"user.new{i}" for i in range(5)} <= set(graph.sidecar.ids_in_box(BOX))


@pytest.mark.asyncio
async def test_a_read_during_the_pass_waits_for_one_batch_at_most(env, monkeypatch, gates):
    """The pass is parked INSIDE its second placement write (its transaction is
    open, the file's lock held): a read waits for that one write and answers as
    soon as it commits, while the pass still has batches to go."""
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    for i in range(5):
        assert tier.set_semantic(f"user.new{i}", f"new {i}", 0.9, "user_explicit") is None
    monkeypatch.setattr(memory_graph_service, "PLACE_BATCH", 1)
    entered, release = gates(), gates()
    real = sidecar_module.same_build
    writes = [0]

    def same_build(db, built_at):
        real(db, built_at)
        writes[0] += 1
        if writes[0] == 2:
            # Inside the write: the batch's statements and commit follow.
            db.execute("DELETE FROM links WHERE 0")
            entered.set()
            assert release.wait(WAIT)

    monkeypatch.setattr(sidecar_module, "same_build", same_build)
    graph.serve(tier)
    assert entered.wait(WAIT)
    assert graph._upkeep.locked()
    held = graph.sidecar._lock
    assert held.locked(), "the pass holds the file's lock inside its write"
    reached = threading.Event()

    class Spy:
        # The pass leaves through the lock it entered; the reader comes through here.
        def __enter__(self):
            reached.set()
            return held.__enter__()

        def __exit__(self, *exc):
            return held.__exit__(*exc)

    monkeypatch.setattr(graph.sidecar, "_lock", Spy())
    answered = threading.Event()
    reader = threading.Thread(target=lambda: (graph.sidecar.clusters(), answered.set()))
    gates.threads.append(reader)
    reader.start()
    # It waits for the one write in hand, and only as long as that write: it has
    # reached the lock, which the pass still holds, and has not answered.
    assert reached.wait(WAIT)
    assert held.locked()
    assert not answered.is_set()
    release.set()
    assert answered.wait(WAIT)
    assert graph._worker is not None or len(graph.sidecar.ids_in_box(BOX)) == 35
    # The overview, a box of nodes and a box count answer as the pass goes on.
    for handler, query in (
        (api.api_memory_graph_overview, {}),
        (api.api_memory_graph_nodes, {"bbox": EVERYWHERE}),
        (api.api_memory_graph_select, {"body": {"boxes": [[0, *BOX]]}}),
    ):
        text = await asyncio.wait_for(_send(env, handler, **query), timeout=WAIT)
        assert json.loads(text)["status"] == "ready"
    await settle(tier._db_path)
    assert writes[0] >= 5


@pytest.mark.asyncio
async def test_a_stop_ends_the_catch_up_at_its_next_batch(env, monkeypatch, gates):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    for i in range(5):
        assert tier.set_semantic(f"user.new{i}", f"new {i}", 0.9, "user_explicit") is None
    monkeypatch.setattr(memory_graph_service, "PLACE_BATCH", 1)
    entered, release = gates(), gates()
    real = graph.sidecar.place

    def place(items, **kw):
        entered.set()
        assert release.wait(WAIT)
        return real(items, **kw)

    monkeypatch.setattr(graph.sidecar, "place", place)
    graph.serve(tier)
    assert entered.wait(WAIT)
    worker = graph._worker
    graph._wake = Stopping(graph._lock)
    stopper = threading.Thread(target=graph.stop)
    gates.threads.append(stopper)
    stopper.start()
    # Released only once stop() has set its flag, so the batch in hand is the last.
    assert graph._wake.stopped.wait(WAIT) and graph._closed
    release.set()
    stopper.join(WAIT)

    assert not stopper.is_alive() and not worker.is_alive()
    # The batch in hand was written; none after it.
    placed = {f"user.new{i}" for i in range(5)} & set(graph.sidecar.ids_in_box(BOX))
    assert len(placed) == 1
    # No pass starts after a stop.
    graph.serve(tier)
    assert graph._worker is None


@pytest.mark.asyncio
async def test_a_forgotten_memorys_text_comes_back_in_no_reply(env, monkeypatch, gates):
    """A memory whose words name its topic and which has a link is forgotten.
    Every reply a page can get, read before the pass that removes it, while that
    pass runs and after it, carries neither its text, its raw id, its opaque id
    nor a topic name made from it, and a box counts only the live memories."""
    from kiro_crew.dashboard.handlers import memory_edit, memory_member

    name = "default"
    text, raw = "the walrus ledger", "user.quokka_gone"
    tier = _tier(env, name)
    _seed(tier, 30)
    assert tier.set_semantic(raw, text, 0.9, "user_explicit") is None
    _in_topics(tier, [f"user.n{i}" for i in range(30)] + [raw])
    layout = (await _ready(env, name))["layout"]
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    opaque = api._graph_id(raw, graph.sidecar.id_salt())
    # Its words name its topic, and it has a link to a memory that stays.
    db = sqlite3.connect(graph.sidecar.path)
    cluster = _named_after(db, raw, "Walrus ledger")
    x, y = db.execute("SELECT x, y FROM nodes WHERE id = ?", (raw,)).fetchone()
    db.execute("INSERT OR REPLACE INTO links VALUES ('user.n1', ?, 0.9)", (raw,))
    db.commit()
    db.close()
    dot = f"{x - 0.5},{y - 0.5},{x + 0.5},{y + 0.5}"
    boxes = _everywhere(graph)
    frames = Counted()

    class Socket:
        closed = False

    env.state._owner_ws_clients = {Socket()}
    env.state.broadcast_ws_owners = lambda kind, data: frames.append(json.dumps(data))

    async def every_reply() -> list[str]:
        out = [
            await _send(env, api.api_memory_graph_overview, poll="1"),
            await _send(env, api.api_memory_graph_nodes, bbox=EVERYWHERE, fields="dots"),
            await _send(env, api.api_memory_graph_nodes, bbox=EVERYWHERE),
            await _send(env, api.api_memory_graph_nodes, bbox=dot),
            await _send(env, api.api_memory_graph_search, q="walrus"),
            await _send(env, api.api_memory_graph_select, body={"boxes": boxes, "q": "walrus"}),
        ]
        body = {
            "store": name,
            "selection": {"query": {"filters": {"box": boxes, "box_layout": layout}}},
            "operation": {"type": "forget"},
        }
        hand_off = await memory_edit.api_memory_bulk_preview(request(env, body=body, owner=True))
        out.append(hand_off.text)
        # A recall that hits: the activity frame it sends goes to the page too.
        sent = len(frames)
        recall = await memory_member.api_memory_recall(
            request(env, query={"q": "walrus ledger zebra note", "store": name}, owner=True)
        )
        assert recall.status == 200
        out.append(recall.text)
        # The frame is sent off the request's own path: wait for it, bounded.
        await asyncio.to_thread(frames.wait_len, sent + 1)
        out.extend(frames[sent:])
        return out

    async def box_count() -> int:
        return json.loads(
            await _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
        )["count"]

    tier.delete_semantic(raw, "user_explicit")
    # Before: the pass that would remove it is held at its start.
    held = Held(monkeypatch, gates)
    entered, release = gates(), gates()
    real_remove = graph.sidecar.remove

    def remove(ids, **kw):
        entered.set()
        assert release.wait(WAIT)
        return real_remove(ids, **kw)

    monkeypatch.setattr(graph.sidecar, "remove", remove)
    replies = {"before": [await _send(env, api.api_memory_graph_overview)]}
    assert held.entered.wait(WAIT)
    replies["before"] += await every_reply()
    counts = {"before": await box_count()}
    assert raw in graph.sidecar.ids_in_box(BOX)
    # During: the pass has read its plan and waits at the removal.
    held.release.set()
    assert entered.wait(WAIT)
    replies["during"] = await every_reply()
    counts["during"] = await box_count()
    release.set()
    await settle(tier._db_path)
    replies["after"] = [await _send(env, api.api_memory_graph_overview)] + await every_reply()
    counts["after"] = await box_count()

    # Before the pass, while it runs and after it: no text, no raw id, no opaque
    # id (no dot, no link end) and no topic name made from the memory.
    for when, texts in replies.items():
        for at, reply in enumerate(texts):
            assert text not in reply and raw not in reply, f"{when} reply {at}"
            assert opaque not in reply, f"{when} reply {at}"
            assert "walrus ledger" not in reply.lower(), f"{when} reply {at}"
    # A box over everything counts only the live memories, in every phase.
    assert counts == {"before": 30, "during": 30, "after": 30}
    clusters = json.loads(replies["after"][0])["clusters"]
    touched = next(c for c in clusters if c["id"] == cluster)
    assert not touched["label"] or "walrus" not in touched["label"].lower()
    # The other memories are still answered with their text, the linked one too.
    assert "note 1 about zebra" in replies["after"][3]
    assert len(frames) == 3, "each recall sent an activity frame"


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["access stamp", "new row"])
async def test_a_store_written_all_the_time_keeps_its_names_and_refresh_ends(
    env, monkeypatch, gates, write
):
    """Every recall moves a store's files. The page's progress poll asks for no
    pass, so the passes do not run back to back; the names stay shown; and a
    Refresh that waits for its pass ends."""
    tier = _fading_store(env, datetime(2026, 11, 1, tzinfo=timezone.utc))
    _seed(tier, 10)
    assert tier.set_semantic("user.walrus", "the walrus ledger", 0.9, "user_explicit") is None
    _in_topics(tier, [f"user.n{i}" for i in range(10)] + ["user.walrus"])
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    _name_topics(graph, "Zebra notes")
    # The topic of one memory is named after its words.
    db = sqlite3.connect(graph.sidecar.path)
    _named_after(db, "user.walrus", "Walrus ledger")
    db.commit()
    db.close()
    passes = _passes(monkeypatch)
    n = [0]

    def written() -> None:
        n[0] += 1
        if write == "new row":
            assert tier.set_semantic(f"user.w{n[0]}", f"w {n[0]}", 0.9, "user_explicit") is None
        else:
            with tier._db_lock:
                tier.db.execute("UPDATE episodic_memories SET last_accessed_at = ?", (str(n[0]),))
                tier.db.commit()

    # The open: one plain overview, then the page's polls, a write before each.
    written()
    await _send(env, api.api_memory_graph_overview)
    await settle(tier._db_path)
    opened = len(passes)
    assert opened <= 1
    for _ in range(3):
        written()
        body = json.loads(await _send(env, api.api_memory_graph_overview, poll="1"))
        # The names are the layout file's, whatever the writes.
        assert any(c["label"] and c["id"] >= 0 for c in body["clusters"]), "names shown"
        # A picture read started again after a placement moved asks for no pass either.
        written()
        await _send(env, api.api_memory_graph_nodes, bbox=EVERYWHERE, fields="dots", poll="1")
        written()
        await _send(env, api.api_memory_graph_nodes, bbox=EVERYWHERE, poll="1")
    # Any pass one of them asked for has run by now.
    await settle(tier._db_path)
    assert len(passes) == opened
    # That memory is forgotten while the page polls: its text is in no reply,
    # and its topic goes unnamed until the pass removes it.
    tier.delete_semantic("user.walrus", "user_explicit")
    for _ in range(3):
        written()
        text = await _send(env, api.api_memory_graph_overview, poll="1")
        assert "the walrus ledger" not in text
    assert len(passes) == opened

    # Refresh: one forced overview, then its polls until its own pass ended. Its
    # pass is held until the first answer is read, so that answer is before it.
    held = Held(monkeypatch, gates)
    written()
    body = json.loads(await _send(env, api.api_memory_graph_overview, reconcile="1"))
    asked = body["pass_asked"]
    assert asked > body["pass_done"]
    held.release.set()
    # A write while the pass runs; the page then polls once that pass has ended.
    written()
    await settle(tier._db_path)
    body = json.loads(await _send(env, api.api_memory_graph_overview, poll="1"))
    assert body["pass_done"] >= asked, "Refresh's wait ends"
    assert len(passes) == opened + 1
    # After the pass that removed it, the other topics are named again, and the
    # forgotten memory's words are still in no reply.
    text = await _send(env, api.api_memory_graph_overview, poll="1")
    body = json.loads(text)
    assert "walrus" not in text.lower()
    assert any(c["label"] and c["id"] >= 0 for c in body["clusters"]), "names shown"


@pytest.mark.asyncio
async def test_a_pass_that_found_nothing_is_not_asked_again_for_an_access_stamp(env, monkeypatch):
    tier = _fading_store(env, datetime(2026, 11, 1, tzinfo=timezone.utc))
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    passes = _passes(monkeypatch)
    with tier._db_lock:
        tier.db.execute("UPDATE episodic_memories SET last_accessed_at = 'later'")
        tier.db.commit()
    assert graph._last_idle
    graph.serve(tier)
    assert graph._worker is None and passes == []
    # A real write moves the revision counter and is asked for at once.
    assert tier.set_semantic("user.real", "a real one", 0.9, "user_explicit") is None
    graph.serve(tier)
    await settle(tier._db_path)
    assert passes == [1] and "user.real" in graph.sidecar.ids_in_box(BOX)


@pytest.mark.asyncio
async def test_passes_nobody_forced_wait_out_the_gap_and_a_forced_one_does_not(
    env, monkeypatch, gates
):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    graph.serve(tier)
    await settle(tier._db_path)
    # No unforced pass ends inside this gap; a signal wakes the test, never the gap.
    gap = 60.0
    monkeypatch.setattr(memory_graph_service, "PASS_GAP_SECS", gap)  # flake-ok: never waited
    passes = _passes(monkeypatch)
    waiting = gates()

    class Signalled(threading.Condition):
        def wait(self, timeout=None):  # type: ignore[override]
            waiting.set()
            return super().wait(timeout)

    graph._wake = Signalled(graph._lock)
    assert tier.set_semantic("user.a", "a", 0.9, "user_explicit") is None
    graph.serve(tier)
    # The worker waits out the gap; the pass is reported as due, with no count.
    assert waiting.wait(WAIT)
    assert passes == [] and graph.catch_up_state() == {"done": 0, "total": None}
    graph.serve(tier, force=True)
    await settle(tier._db_path)
    assert passes == [1] and "user.a" in graph.sidecar.ids_in_box(BOX)


@pytest.mark.asyncio
async def test_an_ask_as_the_worker_ends_starts_a_new_worker(env, monkeypatch):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    passes = _passes(monkeypatch)
    real = memory_graph_service.StoreGraph._take_work
    asked: list[int] = []

    def take_work(self, me):
        work = real(self, me)
        if work is None and not asked:
            # The window as the worker ends: an ask comes after it found nothing
            # more to do and before its thread is gone.
            asked.append(1)
            self.serve(tier, force=True)
        return work

    monkeypatch.setattr(memory_graph_service.StoreGraph, "_take_work", take_work)
    graph.serve(tier)
    # The second pass is the event: wait for it (bounded), then for its worker to end.
    assert passes.wait_len(2), "the pass the late ask starts"
    await settle(tier._db_path)
    assert len(passes) == 2


@pytest.mark.asyncio
async def test_forget_graphs_stops_a_graph_before_a_lookup_can_make_another(
    env, monkeypatch, gates
):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    held = Held(monkeypatch, gates)
    graph.serve(tier)
    assert held.entered.wait(WAIT)
    graph._wake = Stopping(graph._lock)
    forgetter = threading.Thread(target=memory_graph_service.forget_graphs)
    gates.threads.append(forgetter)
    forgetter.start()
    assert graph._wake.stopped.wait(WAIT) and graph._closed
    # While the stop waits for the pass, the store still has its one graph.
    assert memory_graph_service.graph_for(Path(tier._db_path)) is graph
    held.release.set()
    forgetter.join(WAIT)
    assert not forgetter.is_alive()
    assert memory_graph_service.graph_for(Path(tier._db_path)) is not graph


@pytest.mark.asyncio
async def test_a_failed_forced_pass_is_redone_by_the_next_pass(env, monkeypatch):
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    graph.serve(tier)
    await settle(tier._db_path)
    calls: list[int] = []
    real = memory_graph_service.StoreGraph._reconcile

    def failing_once(self, *args):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return real(self, *args)

    monkeypatch.setattr(memory_graph_service.StoreGraph, "_reconcile", failing_once)
    monkeypatch.setattr(memory_graph_service, "PASS_GAP_SECS", 0.0)
    graph.serve(tier, force=True)
    await settle(tier._db_path)
    assert graph.catch_up_state() == {"failed": True}
    # Asked again inside the forced window, with no change in the store.
    graph.serve(tier, force=True)
    await settle(tier._db_path)
    assert len(calls) == 2 and graph.catch_up_state() == {}


@pytest.mark.asyncio
async def test_a_placement_since_the_box_was_drawn_refuses_the_hand_off(env, monkeypatch):
    from kiro_crew.dashboard.handlers import memory_edit

    name = "default"
    tier = _tier(env, name)
    _seed(tier, 5)
    layout = (await _ready(env, name))["layout"]
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    assert graph.sidecar.ids_at_revision(layout, [tuple(b) for b in _everywhere(graph)])
    assert tier.set_semantic("user.late", "late", 0.9, "user_explicit") is None
    # A batch of placements lands as the hand-off starts reading the box: after a
    # revision check that would run first, before the ids are read.
    real = graph.sidecar._discs_sql
    landed: list[int] = []

    def discs_sql(boxes, kinds):
        if not landed:
            landed.append(1)
            graph.refresh(tier)
        return real(boxes, kinds)

    monkeypatch.setattr(graph.sidecar, "_discs_sql", discs_sql)
    filters = {"box": _everywhere(graph), "box_layout": layout}
    body = {
        "store": name,
        "selection": {"query": {"filters": filters}},
        "operation": {"type": "forget"},
    }
    response = await memory_edit.api_memory_bulk_preview(request(env, body=body, owner=True))
    assert landed
    assert response.status == 409 and json.loads(response.text)["code"] == "stale_memory_box"


@pytest.mark.asyncio
async def test_pages_of_tied_weights_hand_every_node_once(env, monkeypatch):
    tier = _tier(env, "default")
    _seed(tier, 30)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    db = sqlite3.connect(graph.sidecar.path)
    db.execute(
        "UPDATE nodes SET weight = CASE WHEN rowid % 3 = 0 THEN 0.1 ELSE 0.30000000000000004 END"
    )
    db.commit()
    db.close()
    # SQLite promises no order inside json_group_array: hand every page reversed.
    real = graph.sidecar._read_json

    def reversed_rows(sql, args=(), empty=None):
        out = real(sql, args, empty)
        return list(reversed(out)) if isinstance(out, list) and "weight DESC" in sql else out

    monkeypatch.setattr(graph.sidecar, "_read_json", reversed_rows)
    seen: list[str] = []
    cursor = None
    for _ in range(30):
        nodes, cursor = graph.sidecar.nodes_in_box(BOX, limit=7, cursor=cursor)
        seen += [n["id"] for n in nodes]
        if cursor is None:
            break
    assert cursor is None
    assert sorted(seen) == sorted(set(seen)) and len(seen) == 30


@pytest.mark.asyncio
async def test_a_sqlite_without_json_functions_is_told_once_and_builds_nothing(
    env, monkeypatch, caplog
):
    tier = _tier(env, "default")
    _seed(tier, 5)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(sidecar_module, "_JSON_OK", False)
    monkeypatch.setattr(memory_graph_service, "_unsupported_logged", False)
    caplog.set_level("ERROR", logger=memory_graph_service.logger.name)
    # The file is still read as usable: no build starts for it.
    assert graph.sidecar.meta() is not None
    for _ in range(2):
        response = await api.api_memory_graph_overview(_request(env))
        assert response.status == 503
    assert graph._build is None
    assert sum("JSON functions" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_refresh_reads_its_clock_while_it_holds_the_store_lock(env, monkeypatch):
    tier = _fading_store(env, datetime(2026, 11, 1, tzinfo=timezone.utc))
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    held: list[bool] = []
    real = memory_graph_service.datetime

    class Watched(real):  # type: ignore[misc, valid-type]
        @classmethod
        def now(cls, tz=None):
            held.append(graph._upkeep.locked())
            return real.now(tz)

    monkeypatch.setattr(memory_graph_service, "datetime", Watched)
    assert await asyncio.to_thread(graph.refresh, tier) == memory_graph_service.STATUS_READY
    assert held == [True]


def _request(env):
    return request(env, query={"store": "default"}, owner=True)


async def _send(env, handler, body=None, **query) -> str:
    """One request's reply text, with no wait for the upkeep it asks for."""
    response = await handler(
        request(env, query={"store": "default", **query}, body=body, owner=True)
    )
    assert response.status == 200, response.text
    return response.text


def _everywhere(graph) -> list[list[float]]:
    """A box select over the whole file: one box per disc, each over everything."""
    return [[c["id"], *BOX] for c in graph.sidecar.clusters()]


def _all_boxes(env) -> list[list[float]]:
    """A box select over the whole default store, as the page sends one: by disc."""
    return _everywhere(memory_graph_service.graph_for(Path(_tier(env, "default")._db_path)))


def _json(response):
    return json.loads(response.text)


@pytest.mark.asyncio
async def test_refresh_waits_for_its_own_pass_while_another_reader_asks_for_more(
    env, monkeypatch, gates
):
    """Another reader writes and reads all the time, so a pass is nearly always
    running or due: Refresh still ends, at the pass that covers its ask, and that
    pass has placed what was written before the ask."""
    tier = _tier(env, "default")
    _seed(tier, 10)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service, "PASS_GAP_SECS", 0)
    entered, release = gates(), gates()
    real = graph.sidecar.place

    def place(items, **kw):
        # The first pass is held after it read its plan; every batch is slow.
        entered.set()
        assert release.wait(WAIT)
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the stubbed batch's own slowness, so the other reader keeps a pass due; nothing waits on it
        time.sleep(0.2)
        return real(items, **kw)

    monkeypatch.setattr(graph.sidecar, "place", place)
    assert tier.set_semantic("user.r0", "r 0", 0.9, "user_explicit") is None
    await _send(env, api.api_memory_graph_overview)
    assert entered.wait(WAIT)
    # Written after that pass read its plan, then Refresh asks: the NEXT pass
    # covers the ask.
    assert tier.set_semantic("user.asked", "asked", 0.9, "user_explicit") is None
    body = json.loads(await _send(env, api.api_memory_graph_overview, reconcile="1"))
    asked, before = body["pass_asked"], body["pass_done"]
    assert asked == graph._pass_started + 1 and before < asked
    release.set()
    busy = 0
    for i in range(1, 200):
        # The other reader: a new memory, then an ordinary read that asks a pass.
        assert tier.set_semantic(f"user.r{i}", f"r {i}", 0.9, "user_explicit") is None
        await _send(env, api.api_memory_graph_overview)
        body = json.loads(await _send(env, api.api_memory_graph_overview, poll="1"))
        busy += "catchup" in body
        if body["pass_done"] >= asked:
            break
    assert body["pass_done"] >= asked, "Refresh's pass ended"
    # Its pass had ended: what was written before the ask is in the file.
    assert "user.asked" in graph.sidecar.ids_in_box(BOX)
    # Another pass was still running or due on the way.
    assert busy


@pytest.mark.asyncio
async def test_a_batch_planned_on_a_replaced_layout_writes_nothing(env, monkeypatch, caplog):
    tier = _tier(env, "default")
    _seed(tier, 10)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    assert tier.set_semantic("user.late", "late", 0.9, "user_explicit") is None
    real = graph.sidecar.items_for

    def replaced(*args, **kw):
        # Between the batch's read and its write, another build takes the file.
        db = sqlite3.connect(graph.sidecar.path)
        db.execute("UPDATE meta SET value = '\"another build\"' WHERE key = 'built_at'")
        db.commit()
        db.close()
        return real(*args, **kw)

    monkeypatch.setattr(graph.sidecar, "items_for", replaced)
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    await _send(env, api.api_memory_graph_overview)
    await settle(tier._db_path)
    assert "user.late" not in graph.sidecar.ids_in_box(BOX)
    assert sum("layout replaced" in r.getMessage() for r in caplog.records) == 1
    # A write that names that build directly is refused too.
    with pytest.raises(sidecar_module.LayoutReplaced):
        graph.sidecar.remove(["user.n1"], built_at="the planned build")
    assert "user.n1" in graph.sidecar.ids_in_box(BOX)


@pytest.mark.asyncio
async def test_forget_graphs_keeps_a_graph_whose_pass_has_not_ended(
    env, monkeypatch, gates, caplog
):
    tier = _tier(env, "default")
    _seed(tier, 5)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    held = Held(monkeypatch, gates)
    assert tier.set_semantic("user.x", "x", 0.9, "user_explicit") is None
    await _send(env, api.api_memory_graph_overview)
    assert held.entered.wait(WAIT)
    monkeypatch.setattr(memory_graph_service, "STOP_JOIN_SECS", 0)
    caplog.set_level("WARNING", logger=memory_graph_service.logger.name)
    memory_graph_service.forget_graphs()
    # Its pass still runs: the same graph answers the next lookup, none beside it.
    assert memory_graph_service.graph_for(Path(tier._db_path)) is graph
    assert any("kept" in r.getMessage() for r in caplog.records)
    held.release.set()
    graph._worker and graph._worker.join(WAIT)
    memory_graph_service.forget_graphs()
    assert memory_graph_service.graph_for(Path(tier._db_path)) is not graph


@pytest.mark.asyncio
async def test_a_background_pass_without_json_functions_builds_nothing(env, monkeypatch, caplog):
    tier = _tier(env, "default")
    _seed(tier, 5)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    assert tier.set_semantic("user.late", "late", 0.9, "user_explicit") is None
    spawned: list[object] = []
    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", lambda *a: spawned.append(a))
    monkeypatch.setattr(sidecar_module, "_JSON_OK", False)
    monkeypatch.setattr(memory_graph_service, "_unsupported_logged", False)
    passes = _passes(monkeypatch)
    caplog.set_level("WARNING", logger=memory_graph_service.logger.name)
    caplog.clear()
    with graph._lock:
        assert graph._start_build() is False
        graph._tier = tier
        graph._kick(True)
        worker = graph._worker
    worker.join(WAIT)
    assert not worker.is_alive()
    # The pass was refused at its start: no build, nothing written, no failure
    # to retry, one log line and no other.
    assert len(passes) == 1 and spawned == [] and graph._build is None
    assert "user.late" not in graph.sidecar.ids_in_box(BOX)
    assert not graph._catchup_failed_at
    mine = [r.getMessage() for r in caplog.records if r.name == memory_graph_service.logger.name]
    assert len(mine) == 1 and "JSON functions" in mine[0]


@pytest.mark.asyncio
async def test_a_box_count_reads_the_box_again_when_a_batch_lands_between_its_reads(
    env, monkeypatch
):
    graph = await _built(env, "default")
    real = graph.sidecar.ids_at_revision
    calls: list[str] = []

    def moved_once(revision, box, kinds=None):
        calls.append(revision)
        # The first read sees a revision a catch-up batch has just moved past.
        return None if len(calls) == 1 else real(revision, box, kinds)

    monkeypatch.setattr(graph.sidecar, "ids_at_revision", moved_once)
    body = json.loads(
        await _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
    )
    assert body["count"] == 30 and len(calls) == 2


@pytest.mark.asyncio
async def test_only_a_topic_holding_a_forgotten_row_is_held_back(env):
    from kiro_crew import memory_graph_forgotten as forgotten

    tier = _tier(env, "default")
    _seed(tier, 10)
    assert tier.write_episodic("Kept the walrus pen clean.", conversation_id="c1", tags=["ops"])
    await _ready(env, "default")
    await settle(tier._db_path)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    marks = (graph.sidecar.meta() or {}).get("forget_marks")
    # The pass recorded where the store's logs stood: nothing forgotten since.
    assert isinstance(marks, dict) and forgotten.forgotten_in(graph) == {}
    assert forgotten.forgotten_rows(graph.db_path, graph.sidecar.path, None) == {}
    db = sqlite3.connect(graph.sidecar.path)
    rows = dict(db.execute("SELECT id, cluster FROM nodes WHERE kind = 'episode'").fetchall())
    (fact_cluster,) = db.execute("SELECT cluster FROM nodes WHERE id = 'user.n1'").fetchone()
    db.close()
    ((eid, cluster),) = rows.items()
    # An experience and a fact are forgotten; the layout holds both until the catch-up.
    assert tier.delete_episodic(eid)
    assert tier.delete_semantic("user.n1", "user_explicit")
    want = {eid: cluster, "user.n1": fact_cluster}
    # Read from the logs since the marks, and the same when compared whole.
    assert forgotten.forgotten_in(graph) == want
    assert forgotten.forgotten_rows(graph.db_path, graph.sidecar.path, None) == want
    # A forgotten memory written again is live: nothing is held back for it.
    assert tier.set_semantic("user.n1", "note 1 again", 0.9, "user_explicit") is None
    assert forgotten.forgotten_in(graph) == {eid: cluster}


@pytest.mark.asyncio
async def test_a_store_replaced_by_an_older_copy_is_compared_whole(env, tmp_path):
    """A restore replaces the database with an older one, whose logs stand below
    the layout's marks: the logs cannot say what changed, so the store and the
    layout are compared whole and the rows the older copy lacks are held back."""
    tier = _tier(env, "default")
    _seed(tier, 10)
    await _ready(env, "default")
    await settle(tier._db_path)
    older = tmp_path / "older.db"
    # The product's own SQLite: the test's library and it must not share one WAL.
    from kiro_crew import memory_graph_forgotten as forgotten
    from kiro_crew._sqlite_compat import sqlite3 as product_sqlite

    src, dst = product_sqlite.connect(tier._db_path), product_sqlite.connect(older)
    src.backup(dst)
    src.close()
    dst.close()
    for i in range(5):
        assert tier.set_semantic(f"user.m{i}", f"a later note {i}", 0.9, "user_explicit") is None
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    graph.refresh(tier, force=True)
    marks = (graph.sidecar.meta() or {}).get("forget_marks")
    assert {f"user.m{i}" for i in range(5)} <= set(graph.sidecar.ids_in_box(BOX))
    # The older copy has none of the later rows: each is held back, with its topic.
    held = forgotten.forgotten_rows(older, graph.sidecar.path, marks)
    assert set(held) == {f"user.m{i}" for i in range(5)}
    assert held == forgotten.forgotten_rows(older, graph.sidecar.path, None)
    # An older copy whose logs went on past the marks with other writes: the row
    # at each mark is not the one marked, so it is still compared whole.
    db = product_sqlite.connect(older)
    for table, key in (("memory_revisions", "revisions"), ("memory_events", "events")):
        (top,) = db.execute(f"SELECT coalesce(max(id), 0) FROM {table}").fetchone()
        db.execute(f"UPDATE sqlite_sequence SET seq = ? WHERE name = '{table}'", (marks[key] - 1,))
        if table == "memory_events":
            db.execute(
                "INSERT INTO memory_events (event_type, memory_type, memory_key, source, "
                "created_at) VALUES ('write', 'semantic', 'user.other', 'test', 'another day')"
            )
        else:
            db.execute(
                "INSERT INTO memory_revisions (record_id, revision, base_revision, status, "
                "operation, source, metadata_json, created_at) VALUES "
                "('key:user.other', 1, 0, 'applied', 'write', 'test', '{}', 'another day')"
            )
        assert top < marks[key]
    db.commit()
    db.close()
    assert set(forgotten.forgotten_rows(older, graph.sidecar.path, marks)) == set(held)


def test_a_reply_read_across_a_placement_batch_names_the_newer_placement(monkeypatch):
    class Sidecar:
        def __init__(self, revisions):
            self._revisions = iter(revisions)

        def revision(self):
            return next(self._revisions)

    class Graph:
        def __init__(self, revisions):
            self.sidecar = Sidecar(revisions)

    def read():
        return {"status": "ready"}

    # A batch of the catch-up placed rows mid-read: the same build.
    same = api._read_at_one_layout(Graph(["123.5.7", "123.5.8"]), read)
    assert same["layout"] == "123.5.8"
    # A rebuild adopted mid-read: another build.
    other = api._read_at_one_layout(Graph(["123.5.7", "124.0.1"]), read)
    assert other["layout"] == api.LAYOUT_CHANGED


@pytest.mark.asyncio
async def test_a_pass_that_ends_between_two_reads_of_a_reply_leaks_nothing(env, monkeypatch):
    """The pass that removes a forgotten row lands right after the reply's layout
    read: the reply still carries neither the row's dot nor its topic's name."""
    from kiro_crew import memory_graph_forgotten as forgotten

    text, raw = "the walrus ledger", "user.quokka_gone"
    tier = _tier(env, "default")
    _seed(tier, 30)
    assert tier.set_semantic(raw, text, 0.9, "user_explicit") is None
    _in_topics(tier, [f"user.n{i}" for i in range(30)] + [raw])
    await _ready(env, "default")
    await settle(tier._db_path)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    opaque = api._graph_id(raw, graph.sidecar.id_salt())
    db = sqlite3.connect(graph.sidecar.path)
    _named_after(db, raw, "Walrus ledger")
    db.commit()
    db.close()
    tier.delete_semantic(raw, "user_explicit")
    built_at = graph.sidecar.meta()["built_at"]

    def finish_the_pass() -> None:
        # The removal clears the topic's name, then the pass records its marks.
        graph.sidecar.remove([raw], built_at=built_at)
        graph.sidecar.note_content(
            None, built_at=built_at, forget_marks=forgotten.store_marks(graph.db_path)
        )

    def after(real):
        def wrapped(*args, **kwargs):
            out = real(*args, **kwargs)
            if raw in graph.sidecar.ids_in_box(BOX):
                finish_the_pass()
            return out

        return wrapped

    # No pass of the request's own runs: the test lands the pass itself.
    with monkeypatch.context() as m:
        m.setattr(memory_graph_service.StoreGraph, "_reconcile", lambda *_a: None)
        m.setattr(graph.sidecar, "clusters", after(graph.sidecar.clusters))
        overview = await _send(env, api.api_memory_graph_overview, poll="1")
    assert "walrus" not in overview.lower()
    # The same for a dots page, a node page's links and a box count, each on the
    # row written, placed and forgotten again.
    db = sqlite3.connect(graph.sidecar.path)
    db.execute("INSERT OR REPLACE INTO links VALUES ('user.n1', ?, 0.9)", (raw,))
    db.commit()
    db.close()
    for read, request_args in (
        ("nodes_in_box", (api.api_memory_graph_nodes, {"bbox": EVERYWHERE, "fields": "dots"})),
        ("links", (api.api_memory_graph_nodes, {"bbox": EVERYWHERE})),
        ("ids_at_revision", (api.api_memory_graph_select, {"body": {"boxes": _all_boxes(env)}})),
    ):
        assert tier.set_semantic(raw, text, 0.9, "user_explicit") is None
        _in_topics(tier, [raw])
        await _send(env, api.api_memory_graph_overview)
        await settle(tier._db_path)
        assert raw in graph.sidecar.ids_in_box(BOX)
        db = sqlite3.connect(graph.sidecar.path)
        db.execute("INSERT OR REPLACE INTO links VALUES ('user.n1', ?, 0.9)", (raw,))
        db.commit()
        db.close()
        built_at = graph.sidecar.meta()["built_at"]
        live = json.loads(
            await _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
        )["count"]
        tier.delete_semantic(raw, "user_explicit")
        handler, query = request_args
        with monkeypatch.context() as m:
            m.setattr(memory_graph_service.StoreGraph, "_reconcile", lambda *_a: None)
            m.setattr(graph.sidecar, read, after(getattr(graph.sidecar, read)))
            reply = await _send(env, handler, **query)
        assert opaque not in reply, read
        if read == "ids_at_revision":
            assert json.loads(reply)["count"] == live - 1


@pytest.mark.asyncio
async def test_a_box_counted_while_a_pass_is_due_hands_off_under_the_layout_it_leaves(
    env, monkeypatch, gates
):
    """An agent writes a memory while the tab is open, then the person draws a box:
    the count waits for the pass that write asked for, so the list the box hands
    off to reads the same layout and is not refused as stale."""
    from kiro_crew.dashboard.handlers import memory_edit

    tier = _tier(env, "default")
    _seed(tier, 10)
    await _ready(env, "default")
    await settle(tier._db_path)
    held = Held(monkeypatch, gates)
    assert tier.set_semantic("user.late", "a late note", 0.9, "user_explicit") is None
    await _send(env, api.api_memory_graph_overview)
    assert held.entered.wait(WAIT)
    counted = asyncio.ensure_future(
        _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
    )
    held.release.set()
    selected = json.loads(await asyncio.wait_for(counted, WAIT))
    assert selected["count"] == 11
    filters = {"box": _all_boxes(env), "box_layout": selected["layout"]}
    # The hand-off sends the box as a body, as the page does.
    listed = await memory_edit.api_memory_records(
        request(env, body={"store": "default", **filters}, owner=True)
    )
    assert listed.status == 200, listed.text
    assert json.loads(listed.text)["total"] == 11


@pytest.mark.asyncio
async def test_a_box_count_answers_when_the_due_pass_outlasts_its_wait(env, monkeypatch, gates):
    """A pass that does not end within SELECT_WAIT_SECS does not hold the count: the
    person gets the box's count as the layout stands, not a silent nothing."""
    tier = _tier(env, "default")
    _seed(tier, 10)
    await _ready(env, "default")
    await settle(tier._db_path)
    monkeypatch.setattr(
        api,
        "SELECT_WAIT_SECS",
        0.05,  # flake-ok: shortened so the wait runs out; asserts the timeout path
    )
    held = Held(monkeypatch, gates)
    assert tier.set_semantic("user.late", "a late note", 0.9, "user_explicit") is None
    await _send(env, api.api_memory_graph_overview)
    assert held.entered.wait(WAIT)
    # The pass is still held: the count comes back anyway, before the late row is placed.
    selected = json.loads(
        await _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
    )
    assert selected["status"] == "ready" and selected["count"] == 10
    held.release.set()


@pytest.mark.asyncio
async def test_a_box_count_names_the_revision_it_counted_at(env, monkeypatch):
    """A placement batch that lands just after the box was counted does not
    relabel the count: the hand-off reads the box at the revision counted, so
    it never takes a row the count did not hold."""
    graph = await _built(env, "default")
    tier = _tier(env, "default")
    await _send(env, api.api_memory_graph_overview)
    await settle(tier._db_path)
    counted = graph.sidecar.revision()
    real = graph.sidecar.ids_at_revision

    def then_a_batch(revision, box, kinds=None):
        found = real(revision, box, kinds)
        db = sqlite3.connect(graph.sidecar.path)
        db.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'positions'")
        db.commit()
        db.close()
        return found

    monkeypatch.setattr(graph.sidecar, "ids_at_revision", then_a_batch)
    body = json.loads(
        await _send(env, api.api_memory_graph_select, body={"boxes": _all_boxes(env)})
    )
    assert graph.sidecar.revision() != counted
    assert body["layout"] == counted and body["count"] == 30


@pytest.mark.asyncio
async def test_a_legacy_row_with_no_key_does_not_keep_a_forgotten_memory_in_the_layout(env):
    """An older importer could write a fact with a NULL key (``TEXT PRIMARY KEY``
    takes it). The catch-up still removes a forgotten memory from the layout, so
    the pass that moves the forget marks does not let it come back in replies."""
    name = "default"
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    from kiro_crew._sqlite_compat import sqlite3 as store_sqlite

    graph = memory_graph_service.graph_for(Path(tier._db_path))
    # The store's own SQLite build: a second library on its WAL fails to open it.
    db = store_sqlite.connect(tier._db_path)
    columns = [row[1] for row in db.execute("PRAGMA table_info(semantic_memory)")]
    picked = ", ".join("NULL" if c == "key" else c for c in columns)
    db.execute(
        f"INSERT INTO semantic_memory ({', '.join(columns)}) "
        f"SELECT {picked} FROM semantic_memory WHERE key = 'user.n1'"
    )
    db.commit()
    (nulls,) = db.execute("SELECT COUNT(*) FROM semantic_memory WHERE key IS NULL").fetchone()
    db.close()
    assert nulls == 1
    tier.delete_semantic("user.n0", "user_explicit")
    await _ready(env, name)
    await settle(tier._db_path)
    assert "user.n0" not in graph.sidecar.ids_in_box(BOX)
    assert "user.n1" in graph.sidecar.ids_in_box(BOX)
