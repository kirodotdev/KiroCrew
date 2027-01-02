"""Tests for the Crew page's masked work-ledger read (RFC Phase 4, the surfaces).

Two conductors and two workers, the shape Phase 2's own tests established, so
isolation is exercised rather than assumed. Ledgers are written through the
store's real API (``ensure_conductor`` / ``apply_conductor_action`` /
``apply_worker_report``), because the two criteria under test are both about the
shape the store actually produces.

The outstanding rule is tested twice over: once end to end against a real
unanswered question, and once as a unit against explicit timestamps. The ordering
cases (decided-then-asked-again versus asked-then-decided) need timestamps that
differ by a known sign, which back-to-back store writes cannot guarantee.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.dashboard.handlers import work_ledger as wlh
from kiro_crew.dashboard.handlers import work_ledger_board as board
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

CONDUCTOR = "chat-1-conductor"
OTHER_CONDUCTOR = "chat-9-other-conductor"
WORKER = "chat-2-worker"
OTHER_WORKER = "chat-8-other-worker"
OWNER = "owner-subject"
NON_OWNER = "some-other-subject"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Every test writes into its own data home, never the live one."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


def _item(conductor: str = CONDUCTOR, *, title: str = "port the gate") -> str:
    """Mint one item on *conductor*'s ledger and return its id."""
    wl.ensure_conductor(conductor, goal="drive the fleet")
    result = wl.apply_conductor_action(
        conductor, "create", title=title, acceptance={"kind": "human_approval"}
    )
    return result["item"].item_id


def _bind(item_id: str, worker: str = WORKER, conductor: str = CONDUCTOR) -> None:
    wl.apply_conductor_action(conductor, "bind", item_id=item_id, worker_session_key=worker)


def _report(item_id: str, status: str, summary: str = "here is where it is", **kw) -> None:
    wl.apply_worker_report(CONDUCTOR, item_id, status=status, summary=summary, **kw)


def _slot(*, running: bool = False):
    return SimpleNamespace(key="", linked_session_key="", running=running)


def _state(slots: dict | None = None):
    table = dict(slots or {})
    for key, slot in table.items():
        slot.key = key
    return SimpleNamespace(
        _slots=table,
        get_slot=lambda key: table.get(key),
        owner_id=OWNER,
        subagents=None,
        workflow_service=None,
    )


def _as_owner(request, caller: str | None = None, app_token: str = ""):
    """Stamp the caller identity the owner gate reads.

    ``is_owner_dashboard_request`` wants a non-empty ``user``, an ``app`` of ``""``
    (an app-scoped token is never the owner), and a ``user`` equal to
    ``state.owner_id``. Passing ``caller`` or ``app_token`` produces the two
    non-owner shapes without inventing a second request shape.

    ``test.dashboard_owner_helpers.as_owner`` is the shared helper for this, and it
    does not fit here: it appends a middleware to a real ``web.Application`` for
    tests driving a ``TestClient``, whereas these call the handler directly with a
    mocked request -- the hand-rolled case its own docstring points elsewhere for.
    It also installs ``owner_id=""``, the bootstrap shape, where a CONFIGURED owner
    is what a gateway in normal use has.
    """
    request["user"] = OWNER if caller is None else caller
    request["app"] = app_token
    return request


async def _call(state, conductor: str, caller: str | None = None):
    request = make_mocked_request(
        "GET", f"/api/crew-board?conductor={conductor}", app={"state": state}
    )
    _as_owner(request, caller)
    response = await board.api_work_ledger_board(request)
    return json.loads(response.body.decode()), response


# ── criterion 4: the masked field is absent ───────────────────────────────


@pytest.mark.asyncio
async def test_no_row_carries_worker_session_key():
    """The one field Phase 4 forbids on a Crew page payload.

    Asserted against an item that HAS one bound, so the test would fail if the
    mask were merely never exercised.
    """
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert body["items"], "the fixture must produce at least one row"
    for row in body["items"]:
        assert "worker_session_key" not in row


@pytest.mark.asyncio
async def test_the_key_is_absent_from_the_whole_serialized_payload():
    """Not just the row dicts — the spelling appears nowhere in the response.

    Catches a key that gets reintroduced somewhere other than the row, which a
    per-row check would pass.
    """
    item_id = _item()
    _bind(item_id)
    body, response = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert "worker_session_key" not in response.body.decode()
    assert WORKER not in json.dumps(body)


@pytest.mark.asyncio
async def test_the_bind_event_text_is_emptied_because_it_is_the_key():
    """The leak a per-row mask does not close.

    A ``bind`` line's text IS the worker session key, so stripping only
    ``WorkItem.worker_session_key`` still publishes it inside the event log. The
    line is kept — its ``kind`` and ``ts`` are when dispatch happened — and only
    the text goes.
    """
    item_id = _item()
    _bind(item_id)
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    binds = [e for e in body["items"][0]["events"] if e["kind"] == "bind"]
    assert binds, "the fixture must produce a bind event"
    for event in binds:
        assert event["text"] == ""
        assert event["ts"], "the timeline still needs when dispatch happened"


# ── criterion 1: the conductor's shape, minus the masked field ─────────────


@pytest.mark.asyncio
async def test_a_row_is_the_conductor_item_shape_minus_the_masked_field():
    """Pins the projection against the store's own serializer, key by key.

    Built from ``WorkItem.to_dict()`` rather than a hand-written list, so adding a
    field to the item without deciding whether the page shows it fails here.
    """
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    row = body["items"][0]

    item_keys = set(wl.WorkItem().to_dict()) - {"worker_session_key"}
    derived = {
        "orphaned",
        "stale",
        "looping",
        "acceptance_concrete",
        "report_undelivered",
        "awaits_person",
        "events",
    }
    joined = {"alive", "outstanding", "terminal"}
    assert set(row) == item_keys | derived | joined


@pytest.mark.asyncio
async def test_events_ride_on_the_row_in_the_store_s_event_shape():
    """Criterion 1's "items and events from the same endpoint" half."""
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    events = body["items"][0]["events"]
    assert events, "a bound, reported item has events"
    assert set(events[0]) == set(wl.WorkEvent().to_dict())
    assert {e["kind"] for e in events} <= wl.EVENT_KINDS


@pytest.mark.asyncio
async def test_every_event_tail_is_read_in_one_executor_hop(monkeypatch):
    """Each executor hop queues behind the shared pool, so a large board must not
    take one per item: five items cost the hops one does, each row its own tail."""
    hops: list[object] = []
    real = asyncio.to_thread

    async def counting(func, /, *args, **kwargs):
        hops.append(func)
        return await real(func, *args, **kwargs)

    async def hops_of_a_read() -> tuple[int, dict]:
        # Counted on a second read of the same board, so a once-only load on a
        # first read is never taken for a per-item cost.
        await _call(_state(), CONDUCTOR)
        hops.clear()
        body, _ = await _call(_state(), CONDUCTOR)
        return len(hops), body

    monkeypatch.setattr(board.asyncio, "to_thread", counting)
    _item(title="item 0")
    one_item, _ = await hops_of_a_read()
    for n in range(1, 5):
        _item(title=f"item {n}")
    five_items, body = await hops_of_a_read()
    assert len(body["items"]) == 5
    assert five_items == one_item
    for row in body["items"]:
        tail = board._tail_events(CONDUCTOR, row["item_id"], board._MAX_EVENT_TAIL)
        assert row["events"] == [event.to_dict() for event in tail]


# ── the "Needs a ruling" band ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_question_with_no_decision_is_outstanding():
    item_id = _item()
    _bind(item_id)
    _report(item_id, "question", summary="which option do you want?")
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert body["items"][0]["outstanding"] is True


@pytest.mark.asyncio
async def test_a_progress_report_is_not_outstanding():
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert body["items"][0]["outstanding"] is False


def test_a_decision_after_the_question_answers_it():
    item = wl.WorkItem(status="question", last_report_at="2026-09-22T04:00:00+00:00")
    events = [
        {"ts": "2026-09-22T04:00:00+00:00", "kind": "report", "status": "question"},
        {"ts": "2026-09-22T05:00:00+00:00", "kind": "decision", "status": None},
    ]
    assert board._is_outstanding(item, events) is False


def test_a_decision_before_a_fresh_question_does_not_answer_it():
    """Decided, handed back, asked again — the old ruling must not silence it."""
    item = wl.WorkItem(status="question", last_report_at="2026-09-22T06:00:00+00:00")
    events = [
        {"ts": "2026-09-22T04:00:00+00:00", "kind": "report", "status": "question"},
        {"ts": "2026-09-22T05:00:00+00:00", "kind": "decision", "status": None},
        {"ts": "2026-09-22T06:00:00+00:00", "kind": "report", "status": "question"},
    ]
    assert board._is_outstanding(item, events) is True


def test_a_question_whose_ask_cannot_be_dated_is_left_outstanding():
    """Fails toward the human: an undateable question still gets looked at."""
    item = wl.WorkItem(status="question", last_report_at="not a timestamp")
    events = [{"ts": "nonsense", "kind": "report", "status": "question"}]
    assert board._is_outstanding(item, events) is True


def test_a_peer_stamp_without_an_offset_does_not_fail_the_board():
    """A remote item's report stamp may carry no offset; an aware/naive compare
    would raise and take the whole board GET down with it."""
    item = wl.WorkItem(status="question", last_report_at="2000-01-01T00:00:00")
    events = [{"ts": "2026-09-22T05:00:00+00:00", "kind": "decision", "status": None}]
    assert board._is_outstanding(item, events) is False
    naive_answer = [{"ts": "2000-01-01T00:00:00", "kind": "decision", "status": None}]
    later = wl.WorkItem(status="question", last_report_at="2026-09-22T05:00:00Z")
    assert board._is_outstanding(later, naive_answer) is True


def test_only_a_question_status_can_be_outstanding():
    for status in ("progress", "done", "blocked"):
        item = wl.WorkItem(status=status)
        assert board._is_outstanding(item, []) is False


# ── the alive join ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_alive_is_joined_server_side_from_the_worker_slot():
    """Three states, derived from a key the payload never carries."""
    running = _item(title="busy")
    idle = _item(title="waiting")
    gone = _item(title="finished")
    for item_id, worker in ((running, "w-run"), (idle, "w-idle"), (gone, "w-gone")):
        _bind(item_id, worker)
    state = _state({"w-run": _slot(running=True), "w-idle": _slot()})
    body, _ = await _call(state, CONDUCTOR)
    alive = {row["title"]: row["alive"] for row in body["items"]}
    assert alive == {"busy": "running", "waiting": "idle", "finished": "closed"}


@pytest.mark.asyncio
async def test_the_board_reports_workflow_activity_owned_by_its_conductor():
    _item()
    state = _state({CONDUCTOR: _slot()})
    state.workflow_service = SimpleNamespace(
        registry=SimpleNamespace(has_pending_work_for=lambda key: key == f"dashboard:{CONDUCTOR}")
    )
    body, _ = await _call(state, CONDUCTOR)
    assert body["conductor_working"] is True


@pytest.mark.asyncio
async def test_a_worker_workflow_keeps_its_milestone_live(monkeypatch):
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    state = _state({WORKER: _slot()})
    state.workflow_service = SimpleNamespace(
        registry=SimpleNamespace(has_pending_work_for=lambda key: key == f"dashboard:{WORKER}")
    )
    real = wl.is_stale
    monkeypatch.setattr(
        board.work_ledger,
        "is_stale",
        lambda item, **kwargs: real(item, **{**kwargs, "window_secs": 0}),
    )
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["alive"] == "running"
    assert body["items"][0]["stale"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn", "awaits"),
    [(False, True), (True, False)],
    ids=["background-work", "model-turn"],
)
async def test_only_a_model_turn_clears_the_persons_ask_on_the_board(turn, awaits):
    """The page's Needs you reads the board's ``awaits_person`` alone: a worker's
    workflow keeps the item running without answering the person; its next
    model turn means it moved on."""
    item_id = _item()
    _bind(item_id)
    _report(item_id, "question", "pick a region", reason="needs_human")
    wl.apply_ask_record(CONDUCTOR, item_id, what="Pick a region")
    worker = SimpleNamespace(key="", linked_session_key="", running=turn, turn_running=turn)
    state = _state({WORKER: worker})
    state.workflow_service = SimpleNamespace(
        registry=SimpleNamespace(has_pending_work_for=lambda key: key == f"dashboard:{WORKER}")
    )
    body, _ = await _call(state, CONDUCTOR)
    row = body["items"][0]
    assert row["alive"] == "running"
    assert row["awaits_person"] is awaits


@pytest.mark.asyncio
async def test_an_unreadable_activity_probe_does_not_hide_a_stale_worker(monkeypatch):
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    state = _state({WORKER: _slot()})

    def unreadable(_key):
        raise RuntimeError("unreadable")

    state.subagents = SimpleNamespace(running_agents_for=unreadable)
    real = wl.is_stale
    monkeypatch.setattr(
        board.work_ledger,
        "is_stale",
        lambda item, **kwargs: real(item, **{**kwargs, "window_secs": 0}),
    )
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["alive"] == "idle"
    assert body["items"][0]["stale"] is True


@pytest.mark.asyncio
async def test_a_reported_worker_whose_session_closed_reads_stale_at_once():
    """The badge reads the gate's own resolver, so it does not wait out the window.

    The worker reported ``progress`` a moment ago, which is inside the stale window.
    While its slot exists the row is not stale; once the slot is gone the same row is
    stale on the very next read, as the work-ledger wake gate already decided.
    """
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    table = {WORKER: _slot()}
    state = _state(table)
    state.slot_exists = lambda key: key in table
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["stale"] is False
    table.clear()
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["stale"] is True


@pytest.mark.asyncio
async def test_the_board_reads_a_looping_worker_through_the_gates_resolver(monkeypatch):
    """The board badge asks the same looping question the stall wake asks."""
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    state = _state({WORKER: _slot()})
    seen: list[bool] = []
    real = wl.is_stale

    def _spy(item, **kwargs):
        seen.append(kwargs.get("worker_looping", False))
        return real(item, **{**kwargs, "window_secs": 0})

    monkeypatch.setattr(board.work_ledger, "is_stale", _spy)
    monkeypatch.setattr(wlh.ledger_wake, "worker_looping", lambda _svc, key: key == WORKER)
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["stale"] is False
    # The page reads the loop itself, so the milestone shows as running.
    assert body["items"][0]["looping"] is True
    # A turn in flight keeps its own live reading: `looping` is for the idle wait only.
    body, _ = await _call(_state({WORKER: _slot(running=True)}), CONDUCTOR)
    assert body["items"][0]["looping"] is False
    monkeypatch.setattr(wlh.ledger_wake, "worker_looping", lambda _svc, _key: False)
    body, _ = await _call(state, CONDUCTOR)
    assert body["items"][0]["stale"] is True
    assert body["items"][0]["looping"] is False
    assert seen == [True, True, False]


@pytest.mark.asyncio
async def test_an_unbound_item_is_closed_not_running():
    """Nothing is running for an item that was never dispatched."""
    _item(title="never dispatched")
    body, _ = await _call(_state(), CONDUCTOR)
    assert body["items"][0]["alive"] == "closed"


def _accept(item_id: str) -> None:
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="pass")
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="accepted", decision="ok")


@pytest.mark.asyncio
async def test_a_busy_worker_runs_only_the_item_it_is_bound_to_now():
    """One chat bound to v1, then v2, then v3: its turn is for v3 alone.

    v1 and v2 are accepted and still name the chat, but its one binding names v3.
    """
    ids = []
    for title in ("v1", "v2", "v3"):
        ids.append(_item(title=title))
        _bind(ids[-1])
        if title != "v3":
            _accept(ids[-1])
    body, _ = await _call(_state({WORKER: _slot(running=True)}), CONDUCTOR)
    alive = {row["title"]: row["alive"] for row in body["items"]}
    assert alive == {"v1": "idle", "v2": "idle", "v3": "running"}


@pytest.mark.asyncio
async def test_closed_items_read_as_their_workers_slots_while_the_worker_has_a_newer_item(
    monkeypatch,
):
    """One worker is busy with its newer item, one chat is open, one is gone.

    Then the busy worker's chat closes while the board reads its binding: nothing runs
    for either of its items any more, and both say so.
    """
    for title, worker in (("old", WORKER), ("open", "w-idle"), ("gone", "w-gone")):
        item_id = _item(title=title)
        _bind(item_id, worker)
        _accept(item_id)
    _bind(_item(title="new"))
    table = {WORKER: _slot(running=True), "w-idle": _slot()}
    state = _state(table)

    async def alive() -> dict[str, str]:
        body, _ = await _call(state, CONDUCTOR)
        return {row["title"]: row["alive"] for row in body["items"]}

    assert await alive() == {"old": "idle", "open": "idle", "gone": "closed", "new": "running"}

    real = wl.read_binding

    def closing(worker_slot_key, **kwargs):
        state._slots.pop(WORKER, None)
        return real(worker_slot_key, **kwargs)

    monkeypatch.setattr(wl, "read_binding", closing)
    state = _state(table)  # a gateway that has kept no board yet
    assert await alive() == {"old": "closed", "open": "idle", "gone": "closed", "new": "closed"}


@pytest.mark.asyncio
async def test_an_accepted_item_whose_worker_works_on_it_again_is_running():
    """An accepted item its worker is still bound to runs when the worker does."""
    item_id = _item(title="done once")
    _bind(item_id)
    _accept(item_id)
    body, _ = await _call(_state({WORKER: _slot(running=True)}), CONDUCTOR)
    assert body["items"][0]["alive"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [3, 12])
async def test_a_closed_item_with_an_idle_worker_costs_no_binding_read(monkeypatch, closed):
    """Only a running worker's binding decides a row, so an idle one's is never read.

    The board is polled while it is on screen and a ledger keeps every closed item,
    so a read per closed item would grow with every item the conductor finished.
    """
    slots = {}
    for index in range(closed):
        worker = f"chat-9-old{index}"
        item_id = _item(title=f"old {index}")
        _bind(item_id, worker)
        _accept(item_id)
        slots[worker] = _slot()
    reads: list[str] = []
    real = wl.read_binding

    def counted(worker_slot_key, **kwargs):
        reads.append(worker_slot_key)
        return real(worker_slot_key, **kwargs)

    monkeypatch.setattr(wl, "read_binding", counted)
    body, _ = await _call(_state(slots), CONDUCTOR)

    assert {row["alive"] for row in body["items"]} == {"idle"}
    assert reads == [], f"{len(reads)} binding reads for {closed} closed items with idle workers"


# ── terminal and orphaned ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_terminal_comes_from_the_store_s_own_property():
    open_id = _item(title="still open")
    closed_id = _item(title="finished")
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=closed_id, verdict="pass")
    wl.apply_conductor_action(
        CONDUCTOR, "close", item_id=closed_id, state="accepted", decision="looks right"
    )
    body, _ = await _call(_state(), CONDUCTOR)
    terminal = {row["title"]: row["terminal"] for row in body["items"]}
    assert terminal == {"still open": False, "finished": True}
    assert open_id != closed_id


@pytest.mark.asyncio
async def test_the_orphaned_flag_is_carried_through_to_the_page():
    """It drives the take-over and stop affordances, so it must survive the mask."""
    item_id = _item()
    _bind(item_id)
    body, _ = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert "orphaned" in body["items"][0]
    # The conductor's own slot is absent from this fixture's table.
    assert body["conductor_alive"] == "closed"
    assert item_id


# ── two conductors, two workers: isolation ────────────────────────────────


@pytest.mark.asyncio
async def test_a_report_the_harness_never_delivered_is_on_the_board_without_the_key():
    """The board says "couldn't send its report" from this flag, and the flag carries
    nothing but the tool and the time: no worker key, no harness text."""

    item_id = _item()
    _bind(item_id)
    wl.note_undelivered(WORKER, "work_report")
    body, response = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    flag = body["items"][0]["report_undelivered"]
    assert set(flag) == {"tool", "at"} and flag["tool"] == "work_report"
    assert WORKER not in response.body.decode()


@pytest.mark.asyncio
async def test_a_hosted_discussion_reaches_the_board_row():
    """The Board's "discussing" row reads `discussion` from this payload."""
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress", discussion={"phase": "talking", "round": 2, "agreed": ["ship A"]})
    body, _ = await _call(_state({WORKER: _slot(running=True)}), CONDUCTOR)
    talk = body["items"][0]["discussion"]
    assert (talk["phase"], talk["round"], talk["agreed"]) == ("talking", 2, ["ship A"])


@pytest.mark.asyncio
async def test_a_board_shows_only_its_own_conductor_s_items():
    mine = _item(CONDUCTOR, title="mine")
    theirs = _item(OTHER_CONDUCTOR, title="theirs")
    _bind(mine, WORKER, CONDUCTOR)
    wl.apply_conductor_action(
        OTHER_CONDUCTOR, "bind", item_id=theirs, worker_session_key=OTHER_WORKER
    )
    body, _ = await _call(_state({WORKER: _slot(), OTHER_WORKER: _slot()}), CONDUCTOR)
    assert [row["title"] for row in body["items"]] == ["mine"]


# ── refusals and the ad-hoc gap ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_missing_conductor_parameter_is_refused():
    body, response = await _call(_state(), "")
    assert response.status == 400
    assert body["code"] == "missing_conductor"


@pytest.mark.asyncio
async def test_a_session_with_no_work_ledger_answers_no_ledger():
    """Every ad-hoc conductor today: only the conductor tooling opens a ledger."""
    _body, response = await _call(_state(), "chat-77-never-conducted")
    assert response.status != 200


@pytest.mark.asyncio
async def test_the_payload_carries_no_channel_fields_until_phase_5():
    """Phase 5's channel band has no data source and no reader, so no flag for it.

    The RFC's open-channel criterion needs channel records that do not exist on
    main. Shipping a ``channels_available: false`` for it looked like forward
    compatibility, but nothing read it -- so the field waits for the band.
    """
    _item()
    body, _ = await _call(_state(), CONDUCTOR)
    assert "channels_available" not in body


# ── the action route ──────────────────────────────────────────────────────


async def _act(
    state,
    conductor: str,
    item_id: str,
    action: str,
    caller: str | None = None,
    app_token: str = "",
):
    request = make_mocked_request("POST", "/api/crew-board/action", app={"state": state})
    _as_owner(request, caller, app_token)
    request.json = _async_json({"conductor": conductor, "item_id": item_id, "action": action})
    response = await board.api_work_ledger_board_action(request)
    return json.loads(response.body.decode()), response


def _async_json(payload):
    async def _read():
        return payload

    return _read


@pytest.fixture
def _stop_calls(monkeypatch):
    """Record every delegation to the shared stop primitive."""
    calls: list[dict] = []

    async def _fake_stop(state, slot, *, source="dashboard", escalate=True, **kw):
        calls.append({"slot": slot, "source": source, "escalate": escalate})
        return {"ok": True}

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.stop_slot_turn", _fake_stop, raising=True
    )
    return calls


def _orphaned_item() -> str:
    """An item whose conductor slot is gone and which is not terminal."""
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress")
    return item_id


@pytest.mark.asyncio
async def test_stop_delegates_to_the_shared_primitive(_stop_calls):
    """The Stop button's own path, not a second one invented here."""
    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    assert response.status == 200
    assert body["ok"] is True
    assert len(_stop_calls) == 1
    assert _stop_calls[0]["source"] == "crew_board"


@pytest.mark.asyncio
async def test_stop_does_not_escalate_because_a_browser_retries(_stop_calls):
    """A timed-out request re-sent must not discard the worker's queue."""
    item_id = _orphaned_item()
    await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    assert _stop_calls[0]["escalate"] is False


@pytest.mark.parametrize("answer", [{"ok": True}, {"ok": False}, {"ok": True, "compacting": True}])
@pytest.mark.asyncio
async def test_a_stop_that_took_is_not_continued_by_resume_all(monkeypatch, answer):
    from kiro_crew import crew_pause

    worker = _slot(running=True)
    worker._turn_generation = 3
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.stop_slot_turn", AsyncMock(return_value=answer)
    )
    await _act(_state({WORKER: worker}), CONDUCTOR, _orphaned_item(), "stop")
    assert crew_pause.stop_pressed(worker) is (answer == {"ok": True})


@pytest.fixture
def _audits(monkeypatch):
    """Record the outcome and resources of every audit line this route writes."""
    written: list[tuple[str, str]] = []

    def _record(key, event, outcome, **kw):
        written.append((outcome, str(kw.get("resources", ""))))

    monkeypatch.setattr(board, "_audit", _record, raising=True)
    return written


@pytest.mark.asyncio
async def test_a_stop_that_reached_the_worker_is_audited_as_ok(_stop_calls, _audits):
    """The success half of the pair, so the failure half below is discriminating."""
    item_id = _orphaned_item()
    body, _ = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    assert body["ok"] is True
    assert _audits[-1][0] == "ok"


@pytest.mark.asyncio
async def test_an_unreachable_worker_is_audited_as_a_failure(monkeypatch, _audits):
    """The audit outcome comes from the result, not from reaching the line.

    ``stop_slot_turn`` answers 200 with ``ok: False`` when it cannot reach the
    worker's session. Recording that as ``ok`` leaves an audit line that
    disagrees with the event, and the line is written once and never corrected.
    """

    async def _unreachable(state, slot, *, source="dashboard", escalate=True, **kw):
        return {"ok": False, "code": "remote_stop_unreachable"}

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.stop_slot_turn", _unreachable, raising=True
    )

    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")

    assert response.status == 200
    assert body["ok"] is False
    outcome, resources = _audits[-1]
    assert outcome == "failure"
    assert "remote_stop_unreachable" in resources


@pytest.fixture
def _audit_callers(monkeypatch):
    """Record the (caller, event, outcome, resources) of every audit line.

    Separate from ``_audits`` so the older tests keep their 2-tuple unpack. The
    caller is the field the fix turns on: an owner-authenticated dashboard route
    must attribute the SEL line to the operator, never to the conductor whose
    ledger the request names.
    """
    written: list[tuple[str, str, str, str]] = []

    def _record(caller, event, outcome, **kw):
        written.append((str(caller), str(event), str(outcome), str(kw.get("resources", ""))))

    monkeypatch.setattr(board, "_audit", _record, raising=True)
    return written


@pytest.mark.asyncio
async def test_the_allowed_read_is_audited_to_the_owner_not_the_conductor(_audit_callers):
    """A grant is logged, and the caller is the operator, not the ledger key.

    Safe GET methods skip the dashboard audit middleware, so if the handler does
    not record the grant it is recorded nowhere -- an owner gate that can prove
    only denials. And the conductor whose ledger was read is a resource, never
    the caller: attributing the read to the subject being read is the exact
    misattribution the security finding named.
    """
    _item(CONDUCTOR)
    body, response = await _call(_state(), CONDUCTOR)
    assert response.status == 200
    reads = [row for row in _audit_callers if row[1] == "crew_board_read"]
    assert reads, "the allowed read must be audited"
    caller, _event, outcome, resources = reads[-1]
    assert caller == OWNER
    assert outcome == "ok"
    assert f"conductor={board.session_ledger.ledger_key(CONDUCTOR)}" in resources
    # The conductor key must appear ONLY as a resource, never as the caller.
    assert caller != board.session_ledger.ledger_key(CONDUCTOR)


@pytest.mark.asyncio
async def test_an_action_is_audited_to_the_owner_with_the_conductor_as_resource(
    _stop_calls, _audit_callers
):
    """The POST audit attributes the permission decision to the operator.

    ``stop_slot_turn`` is the acted primitive; the SEL line for it must name the
    authenticated dashboard user as caller and carry the conductor and item as
    resources, so an auditor reads who acted and on whose ledger.
    """
    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    assert body["ok"] is True
    actions = [row for row in _audit_callers if row[1] == "crew_board_action"]
    assert actions, "the action must be audited"
    caller, _event, outcome, resources = actions[-1]
    assert caller == OWNER
    assert outcome == "ok"
    assert f"conductor={board.session_ledger.ledger_key(CONDUCTOR)}" in resources
    assert f"item={item_id}" in resources
    assert caller != board.session_ledger.ledger_key(CONDUCTOR)


@pytest.fixture
def _denial_audit_callers(monkeypatch):
    """Record audit lines emitted from the shared ownership helpers.

    The ``no_ledger`` and ``cache_dirty`` denials are logged inside
    ``_own_ledger`` / ``_refuse_if_dirty``, which live in the ``work_ledger``
    handler module and resolve ``_audit`` from THAT module's globals -- so
    patching ``board._audit`` would not see them. Patch the handler module's
    ``_audit`` to capture the caller the denial is attributed to.
    """
    written: list[tuple[str, str, str, str]] = []

    def _record(caller, operation, outcome, resources="", error=""):
        written.append((str(caller), str(operation), str(outcome), str(error)))

    monkeypatch.setattr(wlh, "_audit", _record, raising=True)
    return written


@pytest.mark.asyncio
async def test_the_no_ledger_denial_is_audited_to_the_owner_not_the_conductor(
    _denial_audit_callers,
):
    """A missing-ledger refusal on the read route names the operator as caller.

    ``no_ledger`` is the ROUTINE answer for any ad-hoc conductor, so the denial
    path is reached on a normal request -- not a rare timing. Before the fix the
    shared helper audited ``caller=key`` (the conductor key being read), so the
    SEL row named the resource as the actor. The owner gate has already
    authenticated the operator; the denial must be attributed to them, and SEL
    rows are append-only (a misattributed one is never corrected).
    """
    # No _item(CONDUCTOR): the conductor owns no ledger, so _own_ledger refuses.
    _body, response = await _call(_state(), CONDUCTOR)
    assert response.status == 404
    denials = [row for row in _denial_audit_callers if row[3] == wl.CODE_NO_LEDGER]
    assert denials, "the no_ledger refusal must be audited"
    caller, _op, outcome, _err = denials[-1]
    assert caller == OWNER
    assert outcome == "denied"
    assert caller != board.session_ledger.ledger_key(CONDUCTOR)


@pytest.mark.asyncio
async def test_the_no_ledger_denial_on_the_action_route_is_audited_to_the_owner(
    _stop_calls, _denial_audit_callers
):
    """Same attribution on the POST action route's missing-ledger refusal."""
    # CONDUCTOR owns no ledger, so _own_ledger refuses before any item lookup.
    _body, response = await _act(_state(), CONDUCTOR, "nope", "stop")
    assert response.status == 404
    denials = [row for row in _denial_audit_callers if row[3] == wl.CODE_NO_LEDGER]
    assert denials, "the no_ledger refusal must be audited on the action route"
    caller, _op, outcome, _err = denials[-1]
    assert caller == OWNER
    assert caller != board.session_ledger.ledger_key(CONDUCTOR)


@pytest.mark.asyncio
async def test_no_chat_key_appears_anywhere_in_an_action_response(_stop_calls):
    """The whole-response assertion: the route acts on a key it never reveals."""
    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    raw = response.body.decode()
    assert "chat-" not in raw
    assert WORKER not in raw
    assert "worker_session_key" not in raw
    assert CONDUCTOR not in json.dumps(body)


@pytest.mark.asyncio
async def test_another_conductors_item_is_not_actionable(_stop_calls):
    """Cross-ledger isolation: the item is looked up only on the named ledger.

    Distinct from the owner gate, which decides whether the CALLER may act at
    all. This one assumes an authorized caller and pins that naming someone
    else's item id does not reach it.
    """
    theirs = _item(OTHER_CONDUCTOR, title="not yours")
    _bind(theirs, OTHER_WORKER, OTHER_CONDUCTOR)
    _item()  # our own ledger exists, so this is isolation and not an empty store
    body, response = await _act(_state({OTHER_WORKER: _slot()}), CONDUCTOR, theirs, "stop")
    assert response.status == 404
    assert body["code"] == "item_not_found"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_non_owner_caller_cannot_read_a_board():
    """The gate runs before the conductor key is read, so no ledger is disclosed.

    A dashboard token that is not the owner (a member, an app) is a first-class
    caller class, and a ledger holds one operator's goal, items and worker
    reports. Asserted against a ledger that DOES exist, so a pass cannot come
    from there being nothing to find.
    """
    _item()
    body, response = await _call(_state(), CONDUCTOR, caller=NON_OWNER)
    assert response.status == 403
    assert body["code"] == "owner_only"
    assert "goal" not in body


@pytest.mark.asyncio
async def test_a_non_owner_caller_cannot_act_on_an_item(_stop_calls):
    """The action route stops a worker, so the gate must refuse before the store."""
    item_id = _orphaned_item()
    state = _state({WORKER: _slot(running=True)})
    body, response = await _act(state, CONDUCTOR, item_id, "stop", caller=NON_OWNER)
    assert response.status == 403
    assert body["code"] == "owner_only"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_an_app_scoped_token_is_not_the_owner(_stop_calls):
    """An app token carrying the owner's own subject is still not the owner.

    ``is_owner_dashboard_request`` requires ``app`` to be empty, so this pins the
    app case separately from a wrong subject: an app inherits the session it runs
    in and must not reach a worker-stop through it.
    """
    item_id = _orphaned_item()
    state = _state({WORKER: _slot(running=True)})
    body, response = await _act(state, CONDUCTOR, item_id, "stop", app_token="some-app")
    assert response.status == 403
    assert body["code"] == "owner_only"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_key_that_cannot_name_a_directory_is_refused_400():
    """A path separator in the conductor key is a 400, not a 500.

    `conductor_dir` refuses a separator because it would let the key escape its own
    directory, and that refusal reaches the handler as an exception. Unhandled it is
    an HTTP 500 on an otherwise ordinary GET, which reads as a broken board rather
    than a bad request.
    """
    _item()
    body, response = await _call(_state(), "chat-1/../etc")
    assert response.status == 400
    assert body["code"] == "invalid_conductor"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "status", "code"),
    [
        (OSError(5, "Input/output error"), 503, "ledger_unreadable"),
        (CrewLogError("the fold was refused", code="unit_unknown"), 409, "crew_log_unreadable"),
        (wl.WorkLedgerError("closed", code=wl.CODE_ITEM_CLOSED), 409, wl.CODE_ITEM_CLOSED),
        (RuntimeError("a defect in the build"), 500, "read_failed"),
    ],
)
async def test_a_failed_read_answers_with_a_code_and_logs_it_with_the_key(
    monkeypatch, caplog, fault, status, code
):
    """A fault in the board's read is a coded answer, never aiohttp's bare 500, and its
    traceback is logged with the conductor key."""
    _item()

    def failing(*_args, **_kwargs):
        raise fault

    monkeypatch.setattr(wl, "read_events", failing)
    with caplog.at_level(logging.WARNING, logger=board.logger.name):
        try:
            body, response = await _call(_state(), CONDUCTOR)
        except type(fault):
            pytest.fail(f"the read raised {fault!r} instead of answering {status} {code}")
    assert (response.status, body["code"]) == (status, code)
    logged = [r for r in caplog.records if r.exc_info and r.exc_info[1] is fault]
    assert logged and CONDUCTOR in logged[0].getMessage()


@pytest.mark.asyncio
async def test_a_key_that_cannot_name_a_directory_is_refused_400_on_the_action(_stop_calls):
    """Same on the action route, and nothing is stopped on the way to refusing."""
    _orphaned_item()
    body, response = await _act(_state(), "chat-1\\..\\etc", "it_whatever", "stop")
    assert response.status == 400
    assert body["code"] == "invalid_conductor"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_dirty_cache_refuses_the_board_read_until_a_rebuild_clears_it():
    """A cache flagged dirty holds a mutation the record may never have seen.

    The flag is set when an undo failed, so the cached items are not the record's
    items. Serving them renders phantom state on a page whose whole purpose is to
    be trusted about which workers are live, so the read refuses and names its cure
    rather than answering 200 with state nobody stands behind.
    """
    _item()
    wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")

    body, response = await _call(_state(), CONDUCTOR)
    assert response.status == 409
    assert body["code"] == "cache_dirty"
    # Both exits are named: rebuild from the record, or drop the marker to keep it.
    assert "work_ledger_rebuild" in body["error"]
    assert f"{wl.DIRTY_FILE!r} marker" in body["error"]

    wl.rebuild_from_projection(CONDUCTOR)
    wl.clear_cache_dirty(CONDUCTOR)
    assert wl.cache_dirty(CONDUCTOR) is None
    body, response = await _call(_state(), CONDUCTOR)
    assert response.status == 200, body


@pytest.mark.asyncio
async def test_a_dirty_cache_refuses_the_action_before_it_can_stop_a_worker(_stop_calls):
    """The sharper half: the action route ENDS a session the cache names.

    A dirty cache can name a worker the record never bound, so acting on it stops
    the wrong session -- an effect no later rebuild undoes. The refusal has to land
    before the delegation, which is what the empty call list proves.
    """
    item_id = _orphaned_item()
    wl.mark_cache_dirty(CONDUCTOR, "the write ahead could not be undone")

    body, response = await _act(_state({WORKER: _slot(running=True)}), CONDUCTOR, item_id, "stop")
    assert response.status == 409
    assert body["code"] == "cache_dirty"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_non_orphaned_item_is_refused_409(_stop_calls):
    """The conductor is still reading its own reports, so there is nothing to take over."""
    item_id = _orphaned_item()
    alive = _state({CONDUCTOR: _slot(), WORKER: _slot(running=True)})
    body, response = await _act(alive, CONDUCTOR, item_id, "stop")
    assert response.status == 409
    assert body["code"] == "not_orphaned"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_terminal_item_is_refused_because_it_is_not_orphaned(_stop_calls):
    """``is_orphaned`` is a conjunction: a closed item never qualifies."""
    item_id = _orphaned_item()
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="pass")
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="accepted")
    body, response = await _act(_state({WORKER: _slot()}), CONDUCTOR, item_id, "stop")
    assert response.status == 409
    assert body["code"] == "not_orphaned"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_an_unknown_item_is_refused_404(_stop_calls):
    _item()
    body, response = await _act(_state(), CONDUCTOR, "it_deadbeef", "stop")
    assert response.status == 404
    assert body["code"] == "item_not_found"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_an_unknown_action_is_refused_400(_stop_calls):
    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot()}), CONDUCTOR, item_id, "delete")
    assert response.status == 400
    assert body["code"] == "unknown_action"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_take_over_is_refused_because_no_primitive_exists(_stop_calls):
    """Phase 4 names the affordance; nothing on this gateway performs it.

    Refused with the same code the read advertises, so the page's disabled reason
    and the route's refusal cannot drift apart.
    """
    item_id = _orphaned_item()
    body, response = await _act(_state({WORKER: _slot()}), CONDUCTOR, item_id, "take_over")
    assert response.status == 501
    assert body["code"] == board._TAKE_OVER_UNAVAILABLE_CODE
    assert not _stop_calls


@pytest.mark.asyncio
async def test_an_item_with_no_bound_worker_has_nothing_to_stop(_stop_calls):
    item_id = _item()
    body, response = await _act(_state(), CONDUCTOR, item_id, "stop")
    assert response.status == 409
    assert body["code"] == "no_worker_bound"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_closed_worker_session_has_nothing_to_stop(_stop_calls):
    """Bound, orphaned, but its session is gone — refused rather than a false ok."""
    item_id = _orphaned_item()
    body, response = await _act(_state(), CONDUCTOR, item_id, "stop")
    assert response.status == 409
    assert body["code"] == "worker_closed"
    assert not _stop_calls


@pytest.mark.asyncio
async def test_a_credential_in_a_worker_summary_is_redacted():
    """Agent-authored prose reaches a browser, so it goes through the redactor.

    Nothing between ``apply_worker_report`` and this read inspects a summary, so a
    worker that pasted a token into its own status line would otherwise have it
    rendered verbatim on the page. The masking above removes the one field known to
    be a secret; this covers prose that happens to contain one.
    """
    item_id = _item()
    _bind(item_id)
    _report(item_id, "progress", summary=f"pushed with {SAMPLE_SLACK_BOT_TOKEN} just now")
    body, response = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    raw = response.body.decode()
    assert SAMPLE_SLACK_BOT_TOKEN not in raw
    assert SAMPLE_SLACK_BOT_TOKEN not in json.dumps(body)


@pytest.mark.asyncio
async def test_redaction_reaches_nested_artifact_values():
    """Recursive, not a named list of prose fields: artifacts are agent-written too."""
    item_id = _item()
    _bind(item_id)
    _report(
        item_id,
        "progress",
        artifacts={"note": f"token {SAMPLE_SLACK_BOT_TOKEN} in the branch name"},
    )
    _body, response = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert SAMPLE_SLACK_BOT_TOKEN not in response.body.decode()


@pytest.mark.asyncio
async def test_redaction_reaches_artifact_keys_not_only_values():
    """An artifact NAME is a free agent-authored string and reaches the browser.

    A redactor that walks values but hands keys through unchanged leaves the one
    half of a mapping the worker names itself, which is the same paste class the
    recursive walk exists to catch.
    """
    item_id = _item()
    _bind(item_id)
    _report(
        item_id,
        "progress",
        artifacts={SAMPLE_SLACK_BOT_TOKEN: "the branch"},
    )
    body, response = await _call(_state({WORKER: _slot()}), CONDUCTOR)
    assert SAMPLE_SLACK_BOT_TOKEN not in response.body.decode()
    assert SAMPLE_SLACK_BOT_TOKEN not in json.dumps(body)


def test_two_keys_redacting_alike_both_survive(monkeypatch):
    """Redacting a key can collide, and a collision must not drop a row.

    Two distinct names that reduce to the same placeholder are still two artifacts
    the conductor recorded, so the projection keeps both rather than letting the
    later one overwrite the earlier.

    The redactor is replaced with one that maps everything to a single placeholder,
    rather than feeding real credential-shaped strings in: the guard is about what
    happens WHEN two keys collide, so a test that depends on which patterns the
    live redactor happens to match would be testing the redactor instead.
    """
    monkeypatch.setattr(board, "redact_via_context", lambda _s: "[redacted]")
    out = board._redact_deep({"first_name": "first", "second_name": "second"})
    assert len(out) == 2
    assert sorted(out.values()) == ["[redacted]", "[redacted]"]
    assert sorted(out.keys()) == ["[redacted]", "[redacted] (2)"]


def _old_redact_deep(value):
    """The pre-memo walk, kept verbatim as the reference the memo must equal."""
    if isinstance(value, str):
        return board.redact_via_context(value)
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            safe_key = board.redact_via_context(key) if isinstance(key, str) else key
            if safe_key in redacted:
                suffix = 2
                while f"{safe_key} ({suffix})" in redacted:
                    suffix += 1
                safe_key = f"{safe_key} ({suffix})"
            redacted[safe_key] = _old_redact_deep(item)
        return redacted
    if isinstance(value, list):
        return [_old_redact_deep(item) for item in value]
    return value


def _repetitive_board():
    """A board whose keys, states and prose repeat, with secrets among them."""
    secret = SAMPLE_SLACK_BOT_TOKEN
    items = []
    for n in range(40):
        items.append(
            {
                "item_id": f"it_{n % 7:08x}",
                "state": "open" if n % 3 else "accepted",
                "summary": f"pushed {secret}" if n % 5 == 0 else "waiting on CI",
                "artifacts": {secret: "the branch", "pr": str(n % 4), 7: None},
                "events": [{"kind": "report", "ts": "2026-11-03", "n": n}] * 3,
            }
        )
    return {"items": items, "take_over_available": False}


def test_redact_deep_output_matches_the_per_string_walk():
    """Memoising must not change one byte of the reply, real redactor included."""
    payload = _repetitive_board()
    new = board._redact_deep(payload)
    assert json.dumps(new) == json.dumps(_old_redact_deep(payload))
    assert SAMPLE_SLACK_BOT_TOKEN not in json.dumps(new)


def _distinct_strings(value, seen):
    if isinstance(value, str):
        seen.add(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            _distinct_strings(key, seen)
            _distinct_strings(item, seen)
    elif isinstance(value, list):
        for item in value:
            _distinct_strings(item, seen)
    return seen


def test_redact_deep_redacts_each_distinct_string_once_per_call(monkeypatch):
    """One redactor call per distinct string, and a fresh memo on every call.

    The second half pins that nothing is cached ACROSS calls: a memo that outlived
    one reply would hand one user's redacted text to another's read.
    """
    calls: list[str] = []
    real = board.redact_via_context

    def counting(text):
        calls.append(text)
        return real(text)

    monkeypatch.setattr(board, "redact_via_context", counting)
    payload = _repetitive_board()
    distinct = len(_distinct_strings(payload, set()))
    board._redact_deep(payload)
    assert len(calls) == distinct
    assert len(calls) == len(set(calls))
    board._redact_deep(payload)
    assert len(calls) == 2 * distinct


@pytest.mark.asyncio
async def test_the_read_advertises_whether_take_over_is_possible():
    """The one capability the page reads, because it changes what renders.

    No ``stop_available`` / ``channels_available`` / reason code beside it: a field
    nothing reads is a claim the payload makes and the page ignores, so each waits
    for the change that adds its reader.
    """
    _item()
    body, _ = await _call(_state(), CONDUCTOR)
    assert body["take_over_available"] is False
    assert "stop_available" not in body
    assert "channels_available" not in body
    assert "take_over_unavailable_code" not in body
