"""A long slot-list broadcast runs in slices, so a person's send never waits behind it.

FINAL (a) measured a person's message at 1000 held workers waiting ~300 ms between
its dispatch and its turn task's first step: the send handler's
``push_slots_update()`` ran a whole O(slots) pass on the loop before the handler
yielded. These tests pin the sliced pass that replaces it once a pass outgrows
one slice: the push returns at once, the loop runs between slices, one pass runs
at a time, and every socket gets the frame the synchronous pass would have sent.

Every time here is a fake pass clock that each serialized row moves by
:data:`ROW_S`; no test reads the wall clock.
"""

from __future__ import annotations

import asyncio
import copy
import gc
import json
import re
import threading
import warnings
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from runtime_fabric_fakes import Clock

from kiro_crew import fabric_slots_push as slots_push_fabric
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import slots_frame, slots_push
from kiro_crew.dashboard.websocket_hub import SLOT_DIFF_WS_FLAG
from kiro_crew.testing.wait import async_wait_until, finished

# A sliced pass is Runtime Fabric behaviour; with the fabric off every pass is inline.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: Fake seconds one serialized row costs: 40 rows hold a whole pass for 0.2 s.
ROW_S = 0.005
SLOTS = 40
#: Rows one slice may build before it lets the loop run.
ROWS_PER_SLICE = int(round(slots_frame.SLOT_PASS_SLICE_S / ROW_S))


class _Ws(dict):
    """A socket that is a mapping, as ``aiohttp``'s ``WebSocketResponse`` is."""

    closed = False

    def __init__(self, name: str, **flags: Any) -> None:
        super().__init__(_is_dashboard_user=True, **flags)
        self.name = name

    __hash__ = object.__hash__
    __eq__ = object.__eq__  # type: ignore[assignment]


@pytest.fixture
def clock(monkeypatch) -> Clock:
    fake = Clock(0.0)
    monkeypatch.setattr("kiro_crew.dashboard.state._pass_clock", fake)
    # A list this short runs inline in production; these tests slice it on purpose.
    monkeypatch.setattr(slots_push_fabric, "_SLICED_PASS_MIN_ROWS", 0)
    return fake


@pytest.fixture
def built(monkeypatch, tmp_path, clock) -> list[str]:
    """The keys of the rows serialized, in order, each moving the clock by ROW_S."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return []


def _state(monkeypatch, built: list[str], clock: Clock, n: int = SLOTS) -> DashboardState:
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    state.is_yolo_active = lambda: False  # type: ignore[method-assign]
    state._serving_loop = asyncio.get_running_loop()
    with state.suspend_slots_push():
        for i in range(n):
            state.get_or_create_slot(f"chat-{i}").append("assistant", f"row {i}", "msg")
    real = DashboardState.serialize_slot

    def serialize_slot(slot, **kwargs):
        built.append(slot.key)
        clock.now += ROW_S
        return real(state, slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", serialize_slot)
    state._slots_broadcast_interval = 0.0
    return state


def _sent(monkeypatch, state: DashboardState) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        state, "_spawn_ws_send", lambda ws, msg: out.append((ws.name, json.loads(msg)))
    )
    return out


def _sliced(state: DashboardState) -> None:
    """The last pass outgrew a slice: the next one is sliced."""
    state._slots_last_pass_secs = 1.0


async def _to_first_slice() -> None:
    """Step the loop until a pass started by the last push has built its first slice: the
    round's yields for a dispatching turn (``slots_push_fabric._DISPATCH_HOPS``), then the slice."""
    for _ in range(slots_push_fabric._DISPATCH_HOPS + 1):
        await asyncio.sleep(0)


async def _settle(state: DashboardState) -> None:
    task = getattr(state, "_slots_pass_task", None)
    assert task is not None, "no sliced pass was started"
    await finished(task, "the sliced pass ends")


@pytest.mark.asyncio
async def test_a_push_returns_before_the_pass_and_the_loop_runs_between_slices(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    _sliced(state)
    beats = [0]
    at_row: list[int] = []
    real = state.serialize_slot

    def counting(slot, **kwargs):
        at_row.append(beats[0])
        return real(slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", counting)
    stop = asyncio.Event()

    async def beat() -> None:
        while not stop.is_set():
            await asyncio.sleep(0)
            beats[0] += 1

    beater = asyncio.create_task(beat())
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    assert len(built) < SLOTS, "the push ran the whole pass before it returned"
    await _settle(state)
    stop.set()
    await finished(beater, "the beat task stops")
    assert len(at_row) == SLOTS
    # No more rows than one slice holds are built between two turns of the loop.
    runs: dict[int, int] = {}
    for b in at_row:
        runs[b] = runs.get(b, 0) + 1
    assert max(runs.values()) <= ROWS_PER_SLICE + 1, runs


@pytest.mark.asyncio
async def test_one_pass_at_a_time_and_pushes_during_it_give_one_trailing_pass(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    owner = _Ws("owner")
    state.register_ws(owner, owner=True)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    first = state._slots_pass_task
    for _ in range(3):
        await asyncio.sleep(0)
        state._slots_broadcast_last = -1e9  # each one is due now, not coalesced by time
        state.push_slots_update()
        assert state._slots_pass_task is first, "a second pass started beside the first"
    await _settle(state)
    lists = [m for _ws, m in sent if m.get("type") == "slots"]
    assert len(lists) == 2, [m.get("type") for _ws, m in sent]
    assert len(built) == 2 * SLOTS


async def _frames_of_one_pass(monkeypatch, state, sliced: bool) -> list[tuple[str, dict]]:
    """The list frames one pass sent. A ``refresh`` an earlier message owes goes out on a
    timer of its own, so it can land inside a sliced pass and is no part of it."""
    sent = _sent(monkeypatch, state)
    state._slots_last_pass_secs = 1.0 if sliced else 0.0
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    if sliced:
        await _settle(state)
    return [(name, m) for name, m in sent if m.get("type") in ("slots", "slots_diff")]


@pytest.mark.asyncio
async def test_the_sliced_frames_equal_the_synchronous_ones_and_status_stays_owner_only(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    public_url = "https://github.com/acme/public/pull/1"
    private_url = "https://github.com/acme/private/pull/2"
    state._slots["chat-0"].append("assistant", f"opened {public_url}", "msg")
    state._slots["chat-1"].append("assistant", f"opened {private_url}", "msg")
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers._session_card_chips_snapshot", True
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.state._cached_check_status",
        lambda url: {"ci": "passed", "state": "OPEN"},
    )
    monkeypatch.setattr("kiro_crew.dashboard.state._repo_is_public", lambda url: url == public_url)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_grant", lambda url: None)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_denied", lambda url: None)
    owner = _Ws("owner")
    user_diff = _Ws("user-diff", **{SLOT_DIFF_WS_FLAG: True})
    user_full = _Ws("user-full")
    state.register_ws(owner, owner=True)
    state.register_ws(user_diff)
    state.register_ws(user_full)
    await _frames_of_one_pass(monkeypatch, state, sliced=False)  # every socket holds a base
    state._slots["chat-2"].append("assistant", "moved", "msg")
    held = (
        copy.deepcopy(state._slot_diff_bases),
        state._slot_diff_seq,
        {ws.name: dict(ws) for ws in (owner, user_diff, user_full)},
    )
    sliced = await _frames_of_one_pass(monkeypatch, state, sliced=True)
    state._slot_diff_bases, state._slot_diff_seq = copy.deepcopy(held[0]), held[1]
    for ws in (owner, user_diff, user_full):
        ws.clear()
        ws.update(held[2][ws.name])
    synchronous = await _frames_of_one_pass(monkeypatch, state, sliced=False)
    assert sliced == synchronous
    assert {name for name, _m in sliced} == {"owner", "user-diff", "user-full"}
    seqs = [m["data"]["seq"] for _n, m in sliced if m.get("type") == "slots_diff"]
    assert seqs and all(seq == held[1] + 1 for seq in seqs)
    # Provider status of a private repository reaches the owner socket only.
    rows = {name: {r["key"]: r for r in m["data"]} for name, m in sliced if m["type"] == "slots"}
    assert rows["owner"]["chat-1"]["source_links"][0]["ci"] == "passed"
    assert "ci" not in rows["user-full"]["chat-1"]["source_links"][0]
    assert rows["user-full"]["chat-0"]["source_links"][0]["ci"] == "passed"


@pytest.mark.asyncio
async def test_a_slot_closed_mid_pass_is_left_out_and_seq_never_goes_back(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    user = _Ws("user", **{SLOT_DIFF_WS_FLAG: True})
    state.register_ws(user)
    await _frames_of_one_pass(monkeypatch, state, sliced=False)
    seq_before = state._slot_diff_seq
    sent = _sent(monkeypatch, state)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await asyncio.sleep(0)
    # The pass is between slices: close a slot it has already built and one it has not.
    assert "chat-0" in state._slots and f"chat-{SLOTS - 1}" in state._slots
    state._slots.pop("chat-0")
    state._slots.pop(f"chat-{SLOTS - 1}")
    await _settle(state)
    (frame,) = [m for _n, m in sent if m.get("type") in ("slots", "slots_diff")]
    assert state._slot_diff_seq == seq_before + 1
    removed = frame["data"].get("removed", []) if frame["type"] == "slots_diff" else None
    if removed is not None:
        assert set(removed) == {"chat-0", f"chat-{SLOTS - 1}"}
    else:
        keys = [row["key"] for row in frame["data"]]
        assert "chat-0" not in keys and f"chat-{SLOTS - 1}" not in keys


@pytest.mark.asyncio
async def test_moving_only_the_push_to_call_soon_still_holds_the_next_step(
    monkeypatch, built, clock
):
    """The class proof: a deferred synchronous pass blocks the turn's next step anyway."""
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    rows_in_gap: list[int] = []

    async def turn() -> None:
        before = len(built)
        await asyncio.sleep(0)
        rows_in_gap.append(len(built) - before)

    for sliced in (False, True):
        state._slots_last_pass_secs = 1.0 if sliced else 0.0
        state._slots_broadcast_last = -1e9
        # The handler starts the turn task, then defers its push behind it.
        stepped = asyncio.create_task(turn())
        asyncio.get_running_loop().call_soon(state.push_slots_update)
        await finished(stepped, "the turn steps")
        if sliced:
            await _settle(state)
    # Deferred but synchronous: every row ran between the turn's two steps.
    assert rows_in_gap[0] == SLOTS
    # Sliced: at most one slice ran there.
    assert rows_in_gap[1] <= ROWS_PER_SLICE + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("n", [0, 1])
async def test_an_empty_or_one_row_list_runs_sliced_without_error(monkeypatch, built, clock, n):
    state = _state(monkeypatch, built, clock, n=n)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    (frame,) = [m for _n, m in sent if m.get("type") == "slots"]
    assert [row["key"] for row in frame["data"]] == [f"chat-{i}" for i in range(n)]


@pytest.mark.asyncio
async def test_a_push_from_another_thread_runs_sliced_on_the_loop(monkeypatch, built, clock):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    rows: list[tuple[str, bool]] = []
    real = state.serialize_slot

    def where(slot, **kwargs):
        rows.append((threading.current_thread().name, state._slots_pass_task is not None))
        return real(slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", where)
    await asyncio.to_thread(state.push_slots_update)
    await async_wait_until(
        lambda: [m for _n, m in sent if m.get("type") == "slots"],
        describe=lambda: f"{len(rows)} rows built",
    )
    assert set(rows) == {(threading.main_thread().name, True)}
    assert len([m for _n, m in sent if m.get("type") == "slots"]) == 1


@pytest.mark.asyncio
async def test_a_pass_that_cannot_be_scheduled_runs_inline(monkeypatch, built, clock):
    """A loop refusing new tasks (closing) still gets its list, at once, as before."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    loop = asyncio.get_running_loop()

    def refuse(*_a, **_k):
        raise RuntimeError("loop is closing")

    state._slots_broadcast_last = -1e9
    # Another test's dropped coroutine warns here, not inside the recording below.
    gc.collect()
    with monkeypatch.context() as mp, warnings.catch_warnings(record=True) as caught:
        mp.setattr(loop, "create_task", refuse)
        warnings.simplefilter("always")
        state.push_slots_update()
        gc.collect()
    assert len([m for _n, m in sent if m.get("type") == "slots"]) == 1
    assert not [w for w in caught if "never awaited" in str(w.message)], caught


@pytest.mark.asyncio
async def test_a_pass_longer_than_a_slice_makes_the_next_one_sliced(monkeypatch, built, clock):
    """No hint is set: the first pass is timed inline, and only a long one slices the next."""
    for n, sliced in ((SLOTS, True), (ROWS_PER_SLICE - 1, False)):
        state = _state(monkeypatch, built, clock, n=n)
        _sent(monkeypatch, state)
        state._slots_broadcast_last = -1e9
        state.push_slots_update()  # the first pass: inline, and timed
        assert state._slots_pass_task is None
        state._slots_broadcast_last = -1e9
        state.push_slots_update()
        assert (state._slots_pass_task is not None) is sliced, n
        if sliced:
            await _settle(state)


@pytest.mark.asyncio
async def test_a_legacy_only_push_with_no_legacy_reader_serializes_nothing(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update(legacy_only=True)
    task = getattr(state, "_slots_pass_task", None)
    if task is not None:
        await _settle(state)
    assert built == []
    assert [m for _n, m in sent if m.get("type") == "slots"] == []
    # A normal push after it reaches the patch socket with the whole list.
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert len([m for _n, m in sent if m.get("type") == "slots"]) == 1


@pytest.mark.asyncio
async def test_a_pass_cancelled_at_stop_leaves_the_next_push_working(monkeypatch, built, clock):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    task = state._slots_pass_task
    assert task is not None
    await asyncio.sleep(0)
    task.cancel()
    await finished(asyncio.wait({task}), "the cancelled pass ends")
    assert task.cancelled()
    assert state._slots_pass_task is None
    assert [m for _n, m in sent if m.get("type") == "slots"] == []
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert len([m for _n, m in sent if m.get("type") == "slots"]) == 1


@pytest.mark.asyncio
async def test_a_slot_created_between_slices_is_in_that_pass_s_frame(monkeypatch, built, clock):
    """The list a pass sends holds every slot that exists when it is sent, in the inline order."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built and f"chat-{SLOTS - 1}" not in built, "not between two slices"
    state.get_or_create_slot("chat-new")  # its own push is owed to the next pass
    await _settle(state)
    lists = [m for _n, m in sent if m.get("type") == "slots"]
    assert lists, "no list was sent"
    first = [row["key"] for row in lists[0]["data"]]
    assert first == list(state._slots), first[-3:]


@pytest.mark.asyncio
@pytest.mark.parametrize("created", [True, False], ids=["created", "refused"])
async def test_a_pass_that_ends_inside_a_suspension_leaves_the_list_to_its_exit(
    monkeypatch, built, clock, created
):
    """A create holds the push while it sets its new chat up: a pass already running sends
    nothing meanwhile, so no client sees a half-made chat or one the create then refuses."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert f"chat-{SLOTS - 1}" not in built, "not between two slices"

    def lists() -> list[list[str]]:
        return [[row["key"] for row in m["data"]] for _n, m in sent if m.get("type") == "slots"]

    with state.suspend_slots_push():
        state.get_or_create_slot("chat-new")
        await _settle(state)
        assert lists() == [], "the pass published inside the suspension"
        if not created:
            del state._slots["chat-new"]
        state._slots_broadcast_last = -1e9
    if state._slots_pass_task is not None:
        await _settle(state)
    assert lists() == [list(state._slots)]
    assert ("chat-new" in lists()[0]) is created


@pytest.mark.asyncio
async def test_an_inline_pass_between_slices_is_never_followed_by_older_rows(
    monkeypatch, built, clock
):
    """A pass run inline meanwhile (``_deferred_slots_flush`` does) sent newer rows."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    full = _Ws("full")
    diff = _Ws("diff", **{SLOT_DIFF_WS_FLAG: True})
    state.register_ws(full)
    state.register_ws(diff)
    await _frames_of_one_pass(monkeypatch, state, sliced=False)  # the diff socket holds a base
    sent = _sent(monkeypatch, state)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    state._slots["chat-0"].append("assistant", "newer than the sliced row", "msg")
    state._do_slots_broadcast()  # inline, between two slices
    inline = [m for name, m in sent if name == "full" and m["type"] == "slots"][-1]
    want = {row["key"]: row for row in inline["data"]}["chat-0"]
    await _settle(state)
    after = [m for name, m in sent if name == "full" and m["type"] == "slots"]
    last = {row["key"]: row for row in after[-1]["data"]}["chat-0"]
    assert last == want, "a frame sent after the inline one carried an older chat-0"
    seqs = []
    for name, m in sent:
        if name == "diff" and m["type"] in ("slots", "slots_diff"):
            seqs.append(m["data"]["seq"] if m["type"] == "slots_diff" else m["slotsSeq"])
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs
    held = diff.get("_slot_diff_seq")
    assert held is not None and held[1] == seqs[-1]


@pytest.mark.asyncio
async def test_a_failing_sliced_pass_is_logged_and_the_next_push_still_publishes(
    monkeypatch, built, clock, caplog
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    real = slots_frame.slot_views
    fail = [True]

    def views(self, **kwargs):
        if fail[0]:
            raise TypeError("not serializable")
        return real(self, **kwargs)

    monkeypatch.setattr(slots_frame, "slot_views", views)
    state._slots_broadcast_last = -1e9
    with caplog.at_level("ERROR", logger="kiro_crew.dashboard.state"):
        state.push_slots_update()
        await _settle(state)
    assert "Sliced slots broadcast failed" in caplog.text
    fail[0] = False
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert len([m for _n, m in sent if m.get("type") == "slots"]) == 1


@pytest.mark.asyncio
async def test_a_row_a_patch_restated_mid_pass_is_sent_as_patched(monkeypatch, built, clock):
    """A ``slot_patch`` sent while the pass runs is never undone by the list after it."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built the first row yet"
    state._slots["chat-0"].title = "Renamed mid-pass"
    state.push_slot_patch("chat-0", ("title",))
    await _settle(state)
    types = [m.get("type") for _n, m in sent]
    assert types.index("slot_patch") < types.index("slots")
    (listed,) = [m for _n, m in sent if m.get("type") == "slots"]
    rows = {row["key"]: row for row in listed["data"]}
    assert rows["chat-0"]["title"] == "Renamed mid-pass"


@pytest.mark.asyncio
async def test_a_turn_started_mid_pass_never_gets_an_idle_row_sent(monkeypatch, built, clock):
    """An idle row built before the slot's turn started would finalize the live reply."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    state._slots["chat-0"]._turn_admission_reserved = True  # the turn starts
    state.push_slots_update()
    await _settle(state)
    lists = [m for _n, m in sent if m.get("type") == "slots"]
    assert lists
    assert [{r["key"]: r for r in m["data"]}["chat-0"]["running"] for m in lists] == [True] * len(
        lists
    )


@pytest.mark.asyncio
async def test_a_slot_replaced_between_slices_is_sent_as_the_new_one(monkeypatch, built, clock):
    from kiro_crew.dashboard.state import _ChatSlot

    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    replacement = _ChatSlot(key="chat-0")
    replacement.append("assistant", "the replacement's row", "msg")
    state._slots["chat-0"] = replacement  # same key, same place, a new slot
    await _settle(state)
    (listed,) = [m for _n, m in sent if m.get("type") == "slots"]
    assert listed["data"][0]["key"] == "chat-0"
    assert listed["data"][0]["last_message"] == "the replacement's row"


@pytest.mark.asyncio
async def test_a_legacy_only_inline_pass_between_slices_makes_the_pass_build_every_row(
    monkeypatch, built, clock
):
    """Only legacy sockets got the inline list: the patch socket still gets this pass's, all new."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("legacy"))
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    _sliced(state)
    slots_push_fabric.run_slots_pass(state)  # a trailing flush: no audience flag owed
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    state._slots["chat-0"].append("assistant", "newer", "msg")
    state._slots_push_legacy_owed = True
    state._do_slots_broadcast()  # inline, legacy sockets only
    await _settle(state)
    lists = [(n, m) for n, m in sent if m.get("type") == "slots"]
    assert [n for n, _m in lists if n == "legacy"] and [n for n, _m in lists if n == "patcher"]
    for name in ("legacy", "patcher"):
        last = [m for n, m in lists if n == name][-1]
        assert last["data"][0]["last_message"] == "newer", name


@pytest.mark.asyncio
async def test_a_redaction_change_during_the_pass_builds_every_row_again(monkeypatch, built, clock):
    from kiro_crew.dashboard import chat_utils_display

    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    stamps = iter([("before",), ("after",)])
    real = chat_utils_display.display_redaction_stamp

    def stamp():
        try:
            return next(stamps)
        except StopIteration:
            return real()

    built.clear()
    monkeypatch.setattr(chat_utils_display, "display_redaction_stamp", stamp)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert built.count("chat-0") == 2 and len(built) >= 2 * SLOTS


@pytest.mark.asyncio
async def test_no_redaction_stamp_before_or_after_the_pass_builds_each_row_once(
    monkeypatch, built, clock
):
    from kiro_crew.dashboard import chat_utils_display

    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    built.clear()
    monkeypatch.setattr(chat_utils_display, "display_redaction_stamp", lambda: None)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert built.count("chat-0") == 1 and len(built) == SLOTS


@pytest.mark.asyncio
async def test_a_slot_whose_construction_ends_mid_pass_is_in_that_pass_s_frame(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    state._slots_under_construction.add("chat-1")
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-2" in built and "chat-1" not in built, "not between two slices"
    state._slots_under_construction.discard("chat-1")
    await _settle(state)
    (listed,) = [m for _n, m in sent if m.get("type") == "slots"]
    assert [row["key"] for row in listed["data"]] == list(state._slots)


@pytest.mark.asyncio
async def test_a_deferred_flush_between_slices_is_followed_by_one_rebuilt_pass(
    monkeypatch, built, clock
):
    """The reviewer's B1: a plain create's deferred flush lands between two slices."""
    from kiro_crew.dashboard.state import _ChatSlot

    state = _state(monkeypatch, built, clock)
    owner = _Ws("owner")
    diff = _Ws("diff", **{SLOT_DIFF_WS_FLAG: True})
    state.register_ws(owner, owner=True)
    state.register_ws(diff)
    await _frames_of_one_pass(monkeypatch, state, sliced=False)  # the diff socket holds a base
    sent = _sent(monkeypatch, state)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built and f"chat-{SLOTS - 1}" not in built, "not between two slices"
    with state.suspend_slots_push():
        state._slots["chat-new"] = _ChatSlot(key="chat-new")  # nothing owed by the create
    state._deferred_slots_flush("plain create", 1)  # inline, between two slices
    inline_at = len(sent)
    await _settle(state)
    after = sent[inline_at:]
    owner_lists = [m for n, m in after if n == "owner" and m["type"] == "slots"]
    assert len(owner_lists) == 1, "the overtaken pass builds again and sends once"
    assert "chat-new" in [row["key"] for row in owner_lists[0]["data"]]
    for name, m in after:
        if name == "diff" and m["type"] == "slots_diff":
            assert "chat-new" not in m["data"]["removed"]
        if name == "diff" and m["type"] == "slots":
            assert "chat-new" in [row["key"] for row in m["data"]]
    seqs = [
        m["data"]["seq"] if m["type"] == "slots_diff" else m["slotsSeq"]
        for n, m in sent
        if n == "diff" and m["type"] in ("slots", "slots_diff")
    ]
    assert seqs == sorted(set(seqs)) and diff["_slot_diff_seq"][1] == seqs[-1]
    assert "chat-new" in state._slot_diff_bases["user"].keys


class _Subagents:
    """Sub-agent counts the rows read, by session: who runs, how many wait and why."""

    def __init__(self) -> None:
        self.running: set[str] = set()
        self.waiting: dict[str, int] = {}
        self.why: dict[str, dict] = {}

    def running_agents_for(self, session_key: str) -> list[str]:
        return ["agent"] if session_key in self.running else []

    def published_queued_depths(self) -> dict[str, int]:
        return dict(self.waiting)

    def published_queued_labels(self) -> dict[str, dict]:
        return dict(self.why)


@pytest.mark.asyncio
async def test_a_sub_agent_patch_mid_pass_is_copied_onto_the_built_rows(monkeypatch, built, clock):
    state = _state(monkeypatch, built, clock)
    subs = _Subagents()
    state.subagents = subs  # type: ignore[assignment]
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    sent = _sent(monkeypatch, state)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    subs.running.add("dashboard:chat-0")
    state.push_subagent_patch()
    await _settle(state)
    assert len(built) == SLOTS, "a sub-agent patch rebuilt rows"
    (sliced,) = [m for _n, m in sent if m["type"] == "slots"]
    inline = await _frames_of_one_pass(monkeypatch, state, sliced=False)
    (want,) = [m for _n, m in inline if m["type"] == "slots"]
    assert sliced["data"] == want["data"]
    assert sliced["data"][0]["subagents_running"] is True


@pytest.mark.asyncio
async def test_the_sse_list_of_a_sliced_pass_carries_no_provider_status(monkeypatch, built, clock):
    """The bare list (SSE) is built with neither owner status nor the dashboard-user view."""
    state = _state(monkeypatch, built, clock)
    public_url = "https://github.com/acme/public/pull/1"
    private_url = "https://github.com/acme/private/pull/2"
    state._slots["chat-0"].append("assistant", f"opened {public_url}", "msg")
    state._slots["chat-1"].append("assistant", f"opened {private_url}", "msg")
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers._session_card_chips_snapshot", True
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.state._cached_check_status",
        lambda url: {"ci": "passed", "state": "OPEN"},
    )
    monkeypatch.setattr("kiro_crew.dashboard.state._repo_is_public", lambda url: url == public_url)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_grant", lambda url: None)
    monkeypatch.setattr("kiro_crew.dashboard.state._audit_public_status_denied", lambda url: None)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    sse: asyncio.Queue = asyncio.Queue()
    state._sse_queues.append(sse)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    notes = []
    while not sse.empty():
        notes.append(sse.get_nowait())
    rows = json.loads([n for n in notes if n.get("_type") == "slots"][-1]["slots"])
    links = {row["key"]: row["source_links"] for row in rows}
    for key in ("chat-0", "chat-1"):
        assert links[key] and all("ci" not in c and "state" not in c for c in links[key]), key


@pytest.mark.asyncio
async def test_the_pass_time_counts_every_slice(monkeypatch, built, clock):
    """The interval is sized from all the rows' busy time plus the last step, not one slice."""
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    assert state._slots_last_pass_secs >= SLOTS * ROW_S - ROW_S / 2


@pytest.mark.asyncio
async def test_a_slot_title_mid_pass_is_sent_in_place(monkeypatch, built, clock):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    state._slots["chat-0"].title = "Titled mid-pass"
    state.push_slot_title("chat-0", "Titled mid-pass", full=False)
    await _settle(state)
    (listed,) = [m for _n, m in sent if m.get("type") == "slots"]
    assert [row["key"] for row in listed["data"]] == list(state._slots)
    assert listed["data"][0]["title"] == "Titled mid-pass"


@pytest.mark.asyncio
async def test_a_push_from_another_thread_creates_the_task_on_the_loop_thread(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    loop = asyncio.get_running_loop()
    real = loop.create_task
    where: list[str] = []

    def create_task(coro, **kwargs):
        where.append(threading.current_thread().name)
        return real(coro, **kwargs)

    monkeypatch.setattr(loop, "create_task", create_task)
    state._slots_broadcast_last = -1e9
    await asyncio.to_thread(state.push_slots_update)
    await async_wait_until(lambda: [m for _n, m in sent if m.get("type") == "slots"])
    assert where and set(where) == {threading.main_thread().name}, where


@pytest.mark.asyncio
async def test_a_legacy_owed_pass_with_everyone_owed_too_reaches_everyone(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    _sliced(state)
    real = slots_push.broadcast
    passes: list[bool] = []

    def broadcast(self, bare, bare_secs):
        passes.append(bare is not None)
        return real(self, bare, bare_secs)

    monkeypatch.setattr("kiro_crew.dashboard.state.broadcast", broadcast)
    state._slots_push_legacy_owed = state._slots_push_all_owed = True
    slots_push_fabric.run_slots_pass(state)
    await _settle(state)
    assert [n for n, m in sent if m.get("type") == "slots"] == ["patcher"]
    assert passes == [True], "the everyone-owed pass took the legacy shortcut"


@pytest.mark.asyncio
async def test_a_failing_legacy_shortcut_is_logged_and_leaves_no_task_exception(
    monkeypatch, built, clock, caplog
):
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    _sliced(state)

    def broadcast(bare=None, bare_secs=0.0):
        raise TypeError("the shortcut failed")

    monkeypatch.setattr(state, "_do_slots_broadcast", broadcast)
    state._slots_push_legacy_owed, state._slots_push_all_owed = True, False
    with caplog.at_level("ERROR", logger="kiro_crew.dashboard.state"):
        slots_push_fabric.run_slots_pass(state)
        task = state._slots_pass_task
        await _settle(state)
    assert task.exception() is None
    assert "Sliced slots broadcast failed" in caplog.text


@pytest.mark.asyncio
async def test_a_short_list_runs_inline_however_long_its_last_pass_took(monkeypatch, built, clock):
    """A slow first pass (imports, a GC pause) never slices a short list or moves its frames."""
    monkeypatch.setattr(slots_push_fabric, "_SLICED_PASS_MIN_ROWS", SLOTS + 1)
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    assert state._slots_pass_task is None and len(built) == SLOTS
    assert [n for n, m in sent if m["type"] == "slots"] == ["owner"]


@pytest.mark.asyncio
async def test_an_inline_push_while_a_pass_runs_raises_and_the_pass_rebuilds_once(
    monkeypatch, built, clock
):
    """``inline=True`` mid-pass (source-link unlink) still raises its failure to the caller."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    real, fail = state.serialize_slot_views, [False]

    def views(**kwargs):
        if fail[0]:
            raise TypeError("a slot field is not serializable")
        return real(**kwargs)

    monkeypatch.setattr(state, "serialize_slot_views", views)
    _sliced(state)
    built.clear()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built and f"chat-{SLOTS - 1}" not in built, "not between two slices"
    state._slots["chat-0"].append("assistant", "newest text", "msg")
    fail[0], state._slots_broadcast_last = True, -1e9
    with pytest.raises(TypeError):
        slots_push_fabric.push_inline(state)
    assert state._slots_pass_superseded is True
    fail[0] = False
    await _settle(state)
    lists = [m for _n, m in sent if m["type"] == "slots"]
    assert len(lists) == 1, "the overtaken pass builds again and sends once"
    assert lists[0]["data"][0]["last_message"] == "newest text"


@pytest.mark.asyncio
async def test_a_sub_agent_patch_is_not_copied_into_the_next_owed_round(monkeypatch, built, clock):
    state = _state(monkeypatch, built, clock)
    subs = _Subagents()
    state.subagents = subs  # type: ignore[assignment]
    state.register_ws(_Ws("patcher", _slot_patch=True), owner=True)
    sent = _sent(monkeypatch, state)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    subs.running.add("dashboard:chat-0")
    state.push_subagent_patch()  # recorded for this round
    state._slots_broadcast_last = -1e9
    state.push_slots_update()  # owes one more round
    subs.running.discard("dashboard:chat-0")  # ends again with no patch of its own
    await _settle(state)
    lists = [m for _n, m in sent if m["type"] == "slots"]
    assert len(lists) == 2
    assert lists[-1]["data"][0]["subagents_running"] is False


# -- a push during a round's yields for a dispatching turn is that round's: one list ----


async def _step_until(done: Callable[[], bool], what: str) -> None:
    """Step the loop one turn at a time until *done*; bounded by a step count, not a clock."""
    for _ in range(10_000):
        if done():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"{what} did not happen in 10000 loop steps")


def _slots_lists(sent: list[tuple[str, dict]]) -> list[dict]:
    return [m for _n, m in sent if m.get("type") == "slots"]


@pytest.mark.asyncio
async def test_a_push_in_the_first_rounds_yields_is_sent_in_that_rounds_one_list(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    task = state._slots_pass_task
    assert task is not None, "no sliced pass was started"
    await asyncio.sleep(0)  # the pass task has started: it is inside the round's yields
    assert built == [], "the round built a row before its yields for a dispatching turn"
    state._slots["chat-0"].append("assistant", "pushed in the yields", "msg")
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    lists = _slots_lists(sent)
    assert len(lists) == 1, (
        f"{len(lists)} lists for one round: a push in the round's yields must be that "
        "round's (the yields come before the round's bookkeeping reset)"
    )
    assert "pushed in the yields" in json.dumps(lists[0]["data"])


@pytest.mark.asyncio
async def test_a_push_in_an_owed_rounds_yields_is_sent_in_that_rounds_list(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    assert state._slots_pass_task is not None, "no sliced pass was started"
    await _to_first_slice()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()  # mid-round: owes a second round
    await _step_until(lambda: len(_slots_lists(sent)) == 1, "the first round's list")
    # The first list went out at the pass's last step: the owed round is in its yields.
    assert len(built) == SLOTS, "the owed round built a row before its yields"
    state._slots["chat-0"].append("assistant", "pushed in the owed yields", "msg")
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _settle(state)
    lists = _slots_lists(sent)
    assert len(lists) == 2, (
        f"{len(lists)} lists for two rounds: a push in an owed round's yields must be that "
        "round's (every round yields, not only the first)"
    )
    assert "pushed in the owed yields" in json.dumps(lists[-1]["data"])


@pytest.mark.asyncio
async def test_a_rename_with_nobody_connected_is_built_again_by_a_pass_in_flight(
    monkeypatch, built, clock
):
    """The chat list's events are compared with the pass's rows, whoever is connected."""
    state = _state(monkeypatch, built, clock)
    key = next(iter(state._slots))
    state._slots_pass_patched = set()
    assert not state._has_slot_patch_clients()
    state.push_slot_patch(key, ["title"])
    assert state._slots_pass_patched == {key}


#: The chat's first row and the change, as fixed instants: no clock decides which is newer.
EARLIER, LATER = "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00"


def _plan_moves(state: DashboardState, slot: Any) -> None:
    task = {"id": "1", "text": "read the files", "completed": True}
    slot.set_todo({"description": "plan", "tasks": [task]})
    state.broadcast_ws("todo_update", {"slot": slot.key, "todo": slot.todo_payload()})


def _report_arrives(state: DashboardState, slot: Any) -> None:
    state.sessions.get_provider.return_value.session_id = "session-1"
    slot.set_mcp_report({"connected": ["files"]}, "session-1")
    report = slot.mcp_report_payload()
    state.broadcast_ws("mcp_report_update", {"slot": slot.key, "mcp_report": report})


def _person_steers(state: DashboardState, slot: Any) -> None:
    slot.append("user", "look there first", "msg msg-u", ts=LATER, meta={"steer": True})
    frame = {"slot": slot.key, "content": "look there first", "ts": LATER}
    state.broadcast_ws("steer_push", frame)


def _person_queues(state: DashboardState, slot: Any) -> None:
    slot.queue_append("then test it")
    slot._last_enqueue_ts = LATER
    state.broadcast_ws("queue_push", {"slot": slot.key, "content": "then test it", "ts": LATER})


def _note_lands(state: DashboardState, slot: Any) -> None:
    slot.append("inject", "the build is green", "reconcile-note", ts=LATER)


def _channel_row_lands(state: DashboardState, slot: Any) -> None:
    slot.append("user", "how is it going?", "msg msg-u", ts=LATER, broadcast_user=True)


def _agent_switches(state: DashboardState, slot: Any) -> None:
    slot.agent = "kirocrew-plan"
    state.broadcast_ws("slot_agent_switch", {"slot": slot.key, "agent": slot.agent})


def _sub_agents_wait(state: DashboardState, slot: Any) -> None:
    subs, session, why = _Subagents(), f"dashboard:{slot.key}", {"reason": "low_memory"}
    subs.waiting[session], subs.why[session] = 5, why
    state.subagents = subs  # type: ignore[assignment]
    state.broadcast_ws("subagent_queued", {"slot": slot.key, "queued": 5, **why})


def _sub_agent_starts(state: DashboardState, slot: Any) -> None:
    subs = _Subagents()
    subs.running.add(f"dashboard:{slot.key}")
    state.subagents = subs  # type: ignore[assignment]
    state.push_subagent_patch()


_TIMES = ("last_ts", "last_turn_ts", "last_activity_ts")
_WAITING = ("subagents_queued", "subagents_queued_reason")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame, change, busy, fields",
    [
        ("todo_update", _plan_moves, True, ("todo",)),
        ("mcp_report_update", _report_arrives, True, ("mcp_report",)),
        ("steer_push", _person_steers, True, _TIMES),
        ("queue_push", _person_queues, True, ("last_turn_ts", "last_activity_ts")),
        ("chat_message", _note_lands, False, _TIMES),
        ("chat_message", _channel_row_lands, True, _TIMES),
        ("slot_agent_switch", _agent_switches, True, ("agent",)),
        ("subagent_queued", _sub_agents_wait, True, _WAITING),
    ],
    ids=["todo", "mcp-report", "steer", "queued-send", "note", "channel-row", "agent", "waiting"],
)
async def test_the_list_never_undoes_a_chats_own_frame_sent_while_it_was_built(
    monkeypatch, built, clock, frame, change, busy, fields
):
    """A page puts these frames on the chat's row, and no list may follow for a long time."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    slot = state._slots["chat-0"]
    slot.messages[0]["ts"] = EARLIER
    slot._turn_admission_reserved = busy  # before and after: its turn neither starts nor ends
    older = state.serialize_slots()[0]
    built.clear()
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    change(state, slot)
    newer = state.serialize_slots()[0]
    assert all(newer[field] != older.get(field) for field in fields), "the change moved no field"
    await _settle(state)
    assert [m["type"] for _n, m in sent] == [frame, "slots"]
    (listed,) = _slots_lists(sent)
    row = listed["data"][0]
    assert {field: row.get(field) for field in fields} == {field: newer[field] for field in fields}


@pytest.mark.asyncio
async def test_two_chats_that_change_while_the_list_is_built_both_keep_it(
    monkeypatch, built, clock
):
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    changed = [state._slots["chat-0"], state._slots["chat-1"]]
    assert {slot.key for slot in changed} <= set(built), "the pass has not built both yet"
    for slot in changed:
        _plan_moves(state, slot)
    await _settle(state)
    (listed,) = _slots_lists(sent)
    assert [row["todo"] for row in listed["data"][:2]] == [s.todo_payload() for s in changed]


@pytest.mark.asyncio
async def test_a_chat_that_changes_while_an_owed_list_is_built_keeps_it(monkeypatch, built, clock):
    """Every round notes its own changes, not only the first."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    state._slots_broadcast_last = -1e9
    state.push_slots_update()  # owes one more round
    await _step_until(lambda: len(_slots_lists(sent)) == 1, "the first round's list")
    built.clear()
    await _step_until(lambda: "chat-0" in built, "the owed round's first slice")
    slot = state._slots["chat-0"]
    _plan_moves(state, slot)
    await _settle(state)
    _first, owed = _slots_lists(sent)
    assert owed["data"][0]["todo"] == slot.todo_payload()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, field",
    [
        (_plan_moves, "todo"),
        (_note_lands, "last_ts"),
        (_sub_agent_starts, "subagents_running"),
    ],
    ids=["typed", "appended", "sub-agent"],
)
async def test_a_page_opened_while_the_list_is_built_keeps_a_change_made_before_it_opened(
    monkeypatch, built, clock, change, field
):
    """Its first list has the change; the list of the pass in flight comes after that one."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    slot = state._slots["chat-0"]
    slot.messages[0]["ts"] = EARLIER
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    change(state, slot)  # no page is connected
    state.register_ws(_Ws("owner"), owner=True)
    opened_with = state.serialize_slots()[0]
    await _settle(state)
    (listed,) = _slots_lists(sent)
    assert listed["data"][0][field] == opened_with[field] is not None


@pytest.mark.asyncio
async def test_an_agents_own_frames_build_no_row_again(monkeypatch, built, clock):
    """Every running chat sends these: with them, the last step would build a fleet's whole list."""
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    slot = state._slots["chat-0"]
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    slot.append("assistant", "reading the files", "msg")
    state.broadcast_ws("chat_chunk", {"slot": "chat-0", "content": "now"})
    state.broadcast_ws("tool_call", {"slot": "chat-0", "tool_call_id": "tc-1"})
    await _settle(state)
    assert built.count("chat-0") == 1 and len(built) == SLOTS


async def _answer(
    state: DashboardState, method: str, route: str, *, status: int = 200, slot: str = "chat-0"
) -> None:
    """The gateway's answer to a request about one chat, up to the first byte it would send.

    The app carries the hooks the gateway's own registrar puts on it.
    """
    from kiro_crew.dashboard import server

    registered, app = web.Application(), web.Application()
    server._register_mcp_routes(registered)
    app["state"] = state
    app.on_response_prepare.extend(registered.on_response_prepare)
    app.on_response_prepare.freeze()
    path = f"/api/chat/slots/{slot}{route}"
    request = make_mocked_request(method, path, app=app, match_info={"slot": slot})
    await web.json_response({"ok": status < 400}, status=status).prepare(request)


def _sets(field: str, picked: Any) -> Callable[[DashboardState, Any], None]:
    return lambda _state, slot: setattr(slot, field, picked)


def _pauses_slack(state: DashboardState, _slot: Any) -> None:
    state.sessions.is_slack_paused = lambda _key: True  # type: ignore[method-assign]


def _answers_the_approval(_state: DashboardState, slot: Any) -> None:
    slot._approval_futures["tc-1"].set_result("allow")


#: What a person changes on one chat: the request, what it changes, the row's field.
_OWN_CHANGES = {
    "color": ("PATCH", "/color", _sets("color_index", 7), "color_index"),
    "model": ("POST", "/model", _sets("model", "auto"), "model"),
    "effort": ("POST", "/reasoning-effort", _sets("reasoning_effort", "high"), "reasoning_effort"),
    "agent": ("POST", "/agent", _sets("agent", "kirocrew-plan"), "agent"),
    "project": ("POST", "/project", _sets("project", "/work/app"), "project"),
    "chips": ("PATCH", "/source-links-off", _sets("source_links_off", True), "source_links_off"),
    "channel-link": ("POST", "/slack-pause", _pauses_slack, "links"),
    "approval": ("POST", "/approve", _answers_the_approval, "pending_approval"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, route, change, field", list(_OWN_CHANGES.values()), ids=list(_OWN_CHANGES)
)
async def test_the_list_never_undoes_a_change_the_person_made_while_it_was_built(
    monkeypatch, built, clock, method, route, change, field
):
    """The page shows the change at once, and the next list is a window away."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    slot = state._slots["chat-0"]
    slot._slack_thread_ts, slot._slack_channel = "1700000000.000100", "C0123456789"
    slot._approval_futures["tc-1"] = asyncio.get_running_loop().create_future()
    older = state.serialize_slot(slot)
    built.clear()
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    change(state, slot)
    state.push_slots_update()
    await _answer(state, method, route)
    newer = state.serialize_slot(slot)
    assert newer[field] != older[field], "the change moved no field"
    await _settle(state)
    assert _slots_lists(sent)[0]["data"][0][field] == newer[field]


def _orders_the_pins(state: DashboardState, keys: list[str]) -> None:
    state._pinned_session_order = keys
    state.bump_pinned_order_rev()


def _orders_the_chats(state: DashboardState, keys: list[str]) -> None:
    state.manual_session_order.adopt(keys, True, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drag, place, revision",
    [
        (_orders_the_pins, "pin_rank", "pin_rev"),
        (_orders_the_chats, "manual_rank", "manual_rev"),
    ],
    ids=["pinned", "manual"],
)
async def test_the_list_never_undoes_a_drag_made_while_it_was_built(
    monkeypatch, built, clock, drag, place, revision
):
    """A page takes every row's place by the highest revision in a list, so a list has one."""
    state = _state(monkeypatch, built, clock)
    sent = _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    for key in ("chat-0", "chat-1"):
        state._slots[key].pinned = True
    drag(state, ["chat-0", "chat-1"])
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-1" in built and f"chat-{SLOTS - 1}" not in built, "not between two slices"
    drag(state, ["chat-1", "chat-0"])
    state.push_slots_update()
    places = {row["key"]: (row[place], row[revision]) for row in state.serialize_slots()}
    assert [places[key][0] for key in ("chat-0", "chat-1")] == [1, 0], "the drag moved no chat"
    await _settle(state)
    listed = _slots_lists(sent)[0]["data"]
    assert {row["key"]: (row[place], row[revision]) for row in listed} == places


@pytest.mark.asyncio
async def test_a_read_and_a_refused_change_build_no_row_again(monkeypatch, built, clock):
    """An open chat is read all the time, and a refused request changed nothing."""
    state = _state(monkeypatch, built, clock)
    _sent(monkeypatch, state)
    state.register_ws(_Ws("owner"), owner=True)
    _sliced(state)
    state._slots_broadcast_last = -1e9
    state.push_slots_update()
    await _to_first_slice()
    assert "chat-0" in built, "the pass has not built chat-0 yet"
    await _answer(state, "GET", "")
    await _answer(state, "PATCH", "/color", status=403)
    await _settle(state)
    assert built.count("chat-0") == 1 and len(built) == SLOTS


@pytest.mark.asyncio
async def test_an_answer_leaves_whatever_state_its_app_carries() -> None:
    """Every app that registers the gateway's table has the hook, with a slot list or without."""
    await _answer(SimpleNamespace(), "POST", "/model")  # type: ignore[arg-type]


def test_every_change_under_a_chats_own_address_names_the_chat_slot() -> None:
    """``note_answer`` finds the chat by that name, and the first route that matches answers.

    A drag names its chats in the body: the revision of its order covers it.
    """
    from test_dashboard_route_table import _slice_routes

    from kiro_crew.dashboard import routes

    first: dict[tuple[str, str], str] = {}
    for part in ("../server_runtime/mcp_routes", *routes.REGISTRAR_NAMES):
        for method, path in _slice_routes(part):
            named = re.fullmatch(r"/api/chat/slots/\{(\w+)\}(.*)", path)
            if named and method != "GET":
                first.setdefault((method, named[2]), named[1])
    assert set(first.values()) == {"slot"}
    assert {(method, route) for method, route, *_ in _OWN_CHANGES.values()} <= set(first)
