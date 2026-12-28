"""A Bot's own change that stops before its write leaves the owner a card to press.

``handlers.member_self_apply`` puts the card back to pending only when it is known that
the goal write never started; a write that started, or may have, keeps the "may or may not
have taken effect" verdict. A card left to the owner carries no answer about the Heartbeat
until a person touches its checkbox.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from pathlib import Path
from typing import Any

import pytest
from guide_route_helpers import run_guide_app
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _goal,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_member_self_apply import (  # noqa: F401 -- fixtures
    GOAL_ASK,
    OLD_GOAL,
    _allow,
    _propose,
    _run_plan,
    _Sel,
    _State,
    audit,
    owner_browser,
)

from kiro_crew import member_goals
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.handlers import change_cards as card_routes
from kiro_crew.dashboard.handlers import member_goals as goal_routes
from kiro_crew.dashboard.handlers import member_self_apply as sa

NEW_GOAL = GOAL_ASK["params"]["long_term"]
#: Fails a test whose other side never came; no passing run waits for it.
NEVER_SECONDS = 60


def _record() -> dict[str, Any]:
    return member_goals.read_goals(_slug(ORDINARY), ORDINARY)


def _card(state: _State) -> dict[str, Any]:
    (rec,) = state._change_card_store._cards.values()
    return rec


def _after_restart(tmp_path: Path) -> dict[str, Any]:
    store = cards.CardStore(tmp_path / "cards.json")
    asyncio.run(store.warm())
    (rec,) = store._cards.values()
    return rec


@pytest.fixture
def state(tmp_path: Path, audit: _Sel) -> _State:  # noqa: F811
    _seed()
    _allow("goal")
    return _State(tmp_path)


# ── the disk is full ─────────────────────────────────────────────────────────


def test_an_admission_that_never_reached_disk_leaves_a_card_the_owner_can_press(
    state: _State, tmp_path: Path, monkeypatch, owner_browser  # noqa: F811
) -> None:
    real, writes = cards._write_locked, []

    def full_after_the_proposal(path, payload):
        writes.append(1)
        if len(writes) > 1:
            raise OSError("disk full")
        return real(path, payload)

    monkeypatch.setattr(cards, "_write_locked", full_after_the_proposal)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "pending"), body
    assert _card(state)["status"] == "pending" and not _card(state)["inflight"]
    assert _goal(_record()) == OLD_GOAL
    assert _after_restart(tmp_path)["status"] == "pending"
    # Room again: the owner presses the card as if nothing had happened.
    monkeypatch.setattr(cards, "_write_locked", real)
    assert _run_plan(state, body["id"], "apply") == [200]
    assert _goal(_record()) == NEW_GOAL


# ── the gateway stops ────────────────────────────────────────────────────────


def _cut_reading_the_card(patch: pytest.MonkeyPatch) -> None:
    real, reads = cards.read_state, []

    async def read_state(*a, **kw):
        reads.append(1)
        if len(reads) > 1:  # the first read builds the card
            raise asyncio.CancelledError
        return await real(*a, **kw)

    patch.setattr(cards, "read_state", read_state)


def _cut_after_the_admission_is_saved(patch: pytest.MonkeyPatch) -> None:
    real = asyncio.to_thread

    async def to_thread(fn, *a, **kw):
        if fn is sa._listed_now:
            raise asyncio.CancelledError
        return await real(fn, *a, **kw)

    patch.setattr(sa.asyncio, "to_thread", to_thread)


def _cut_on_the_worker_thread(patch: pytest.MonkeyPatch) -> Any:
    """Patch in what a cut needs; the answer cancels the request and waits for its end.

    Call the answer on the write's thread; before the request reached its write it is a no-op.
    """
    settled = threading.Event()
    request_task: list[tuple[asyncio.AbstractEventLoop, Any]] = []
    real_write, real_update = goal_routes.locked_goal_write, card_routes.send_card_update

    async def locked_goal_write(*a, **kw):
        request_task.append((asyncio.get_running_loop(), asyncio.current_task()))
        return await real_write(*a, **kw)

    async def send_card_update(state, public):
        if request_task:  # the card was settled after the cut
            settled.set()
        return await real_update(state, public)

    def cut() -> None:
        if request_task:
            loop, task = request_task[0]
            loop.call_soon_threadsafe(task.cancel)
            assert settled.wait(NEVER_SECONDS)

    patch.setattr(goal_routes, "locked_goal_write", locked_goal_write)
    patch.setattr(card_routes, "send_card_update", send_card_update)
    patch.setattr(card_routes, "_broadcast", send_card_update)
    return cut


def _cut_while_the_worker_thread_checks(patch: pytest.MonkeyPatch) -> None:
    """The request is cancelled while the write's thread runs and has not written yet."""
    cut = _cut_on_the_worker_thread(patch)
    patch.setattr(sa, "_still_allowed", lambda *_a: cut())


def _as_the_record_is_prepared(patch: Any, act: Any) -> None:
    """Run *act* under the record lock, once the new record is made and before its write."""
    real = member_goals._fit

    def fit(*a, **kw):
        act()
        return real(*a, **kw)

    patch.setattr(member_goals, "_fit", fit)


def _cut_while_the_record_is_prepared(patch: pytest.MonkeyPatch) -> None:
    """The request is cancelled after every check, with the record lock held."""
    _as_the_record_is_prepared(patch, _cut_on_the_worker_thread(patch))


@pytest.mark.parametrize(
    "cut",
    [
        _cut_reading_the_card,
        _cut_after_the_admission_is_saved,
        _cut_while_the_worker_thread_checks,
        _cut_while_the_record_is_prepared,
    ],
)
def test_a_stop_before_the_write_leaves_the_card_waiting(
    state: _State, tmp_path: Path, cut
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        cut(patch)
        with contextlib.suppress(BaseException):
            _propose(state, GOAL_ASK)
    assert _goal(_record()) == OLD_GOAL
    for rec in (_card(state), _after_restart(tmp_path)):
        assert (rec["status"], rec["error"], rec["inflight"]) == ("pending", None, None)


def test_a_stop_just_as_the_write_finishes_says_it_may_have_changed(
    state: _State, tmp_path: Path
) -> None:
    real = goal_routes.locked_goal_write

    async def written_then_cut(*a, **kw):
        await real(*a, **kw)
        raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(goal_routes, "locked_goal_write", written_then_cut)
        with contextlib.suppress(BaseException):
            _propose(state, GOAL_ASK)
    assert _goal(_record()) == NEW_GOAL
    for rec in (_card(state), _after_restart(tmp_path)):
        assert (rec["status"], rec["error"]["code"]) == ("partial", "interrupted")
        assert rec["plan"]["undo"] is None


# ── a check that fails under the lock ────────────────────────────────────────


def test_settings_that_cannot_be_read_under_the_lock_leave_the_card_waiting(
    state: _State, tmp_path: Path, monkeypatch
) -> None:
    reads: list[int] = []

    def listed_now(*_a) -> bool:
        reads.append(1)
        if len(reads) == 2:  # the read under the goal writer's lock
            raise RuntimeError("config.json cannot be read")
        return True

    monkeypatch.setattr(sa, "_listed_now", listed_now)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "pending"), body
    assert _goal(_record()) == OLD_GOAL
    assert _after_restart(tmp_path)["status"] == "pending"


def test_an_unknown_error_once_the_write_started_says_it_may_have_changed(
    state: _State, tmp_path: Path, monkeypatch
) -> None:
    real = member_goals.set_goal

    def written_then_broken(*a, **kw):
        result = real(*a, **kw)
        if kw.get("by") == member_goals.BY_CREWMATE:
            raise RuntimeError("broken after the write")
        return result

    monkeypatch.setattr(member_goals, "set_goal", written_then_broken)
    with contextlib.suppress(Exception):
        _propose(state, GOAL_ASK)
    assert _goal(_record()) == NEW_GOAL
    rec = _after_restart(tmp_path)
    assert (rec["status"], rec["error"]["code"]) == ("partial", "interrupted")


@pytest.mark.parametrize("mark", ["_turn_channel_narrowed", "_turn_foreign_steered"])
def test_a_turn_outside_text_reached_after_the_request_keeps_the_card(
    state: _State, monkeypatch, mark: str
) -> None:
    reads: list[int] = []

    def listed_now(*_a) -> bool:
        reads.append(1)
        if len(reads) == 1:  # before the lock; the mark is read under it
            for slot in state._slots.values():
                setattr(slot, mark, True)
        return True

    monkeypatch.setattr(sa, "_listed_now", listed_now)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "pending"), body
    assert _goal(_record()) == OLD_GOAL


@pytest.mark.parametrize("request_name", ["goal", "key_results"])
@pytest.mark.parametrize("by", ["the-list", "the-policy"])
def test_a_permission_taken_back_while_the_record_is_prepared_keeps_the_card(
    state: _State, tmp_path: Path, monkeypatch, by: str, request_name: str
) -> None:
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    _allow(request_name)
    before = _record()
    taken: list[bool] = []
    read = "_listed_now" if by == "the-list" else "policy_allows_self_apply"
    monkeypatch.setattr(sa, read, lambda *_a: not taken)
    _as_the_record_is_prepared(monkeypatch, lambda: taken.append(True))
    items = [{"text": "Demo runs", "target": "3/3"}]
    milestones = {"request": "key_results", "params": {"items": items}}
    status, body = _propose(state, GOAL_ASK if request_name == "goal" else milestones)
    assert taken and (status, body.get("status")) == (200, "pending"), body
    assert _record() == before
    assert _after_restart(tmp_path)["status"] == "pending"


@pytest.mark.parametrize("request_name", ["goal", "key_results"])
def test_text_steered_in_while_the_record_is_prepared_keeps_the_card(
    state: _State, tmp_path: Path, monkeypatch, request_name: str
) -> None:
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    _allow(request_name)
    before = _record()
    ended: list[bool] = []

    def end_the_checkin() -> None:
        for slot in state._slots.values():
            slot._turn_goal_checkin = False
            ended.append(True)

    _as_the_record_is_prepared(monkeypatch, end_the_checkin)
    items = [{"text": "Demo runs", "target": "3/3"}]
    milestones = {"request": "key_results", "params": {"items": items}}
    status, body = _propose(state, GOAL_ASK if request_name == "goal" else milestones)
    assert ended and (status, body.get("status")) == (200, "pending"), body
    assert _record() == before
    assert _after_restart(tmp_path)["status"] == "pending"


def test_the_owner_can_undo_after_taking_the_permission_back(
    state: _State, monkeypatch, owner_browser  # noqa: F811
) -> None:
    """The Undo is the owner's own press: it never asks what the Bot may do."""
    _status, body = _propose(state, GOAL_ASK)
    assert body["self_applied"] is True
    monkeypatch.setattr(sa, "_listed_now", lambda *_a: False)
    monkeypatch.setattr(sa, "policy_allows_self_apply", lambda *_a: False)
    for slot in state._slots.values():
        slot._turn_goal_checkin = False
    assert _run_plan(state, body["id"], "undo") == [200]
    assert _goal(_record()) == OLD_GOAL


def test_an_error_while_the_record_is_prepared_leaves_the_card_waiting(
    state: _State, tmp_path: Path, monkeypatch
) -> None:
    member_goals.set_goal(_slug(ORDINARY), ORDINARY, OLD_GOAL, by="user")

    def broken() -> None:
        raise RuntimeError("broken before the write")

    _as_the_record_is_prepared(monkeypatch, broken)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body.get("status")) == (200, "pending"), body
    assert _goal(_record()) == OLD_GOAL
    assert _after_restart(tmp_path)["status"] == "pending"


# ── another card is being saved ──────────────────────────────────────────────


@pytest.mark.parametrize("cut_off", [False, True], ids=["awaited", "cut-off"])
@pytest.mark.parametrize("disk_full", [False, True], ids=["saved", "disk-full"])
def test_a_card_is_not_pending_while_another_save_still_writes_its_admission(
    state: _State, tmp_path: Path, monkeypatch, disk_full: bool, cut_off: bool
) -> None:
    """Another card's save took the running card into its payload; the change then stops.

    That save counts to its end when its caller is cut off, as its thread still writes.
    """
    store = state._change_card_store
    release = threading.Event()
    writing: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
    real_write, real_read, reads = cards._write_locked, cards.read_state, []
    shown_while_writing: list[str] = []
    others: list[asyncio.Task[None]] = []

    class _Lock(asyncio.Lock):
        async def acquire(self):
            if self.locked():  # the handback waits for the other save here
                shown_while_writing.append(_card(state)["status"])
                release.set()
            return await super().acquire()

    def write(path, payload):
        if release.is_set() and disk_full:
            raise OSError("disk full")
        if writing and not release.is_set():
            loop, started = writing[0]
            loop.call_soon_threadsafe(started.set)
            assert release.wait(NEVER_SECONDS)
        real_write(path, payload)

    async def read_state(*a, **kw):
        reads.append(1)
        if len(reads) == 1:  # the first read builds the card
            return await real_read(*a, **kw)
        started = asyncio.Event()
        writing.append((asyncio.get_running_loop(), started))
        others.append(asyncio.ensure_future(store.flush(strict=True)))
        await asyncio.wait_for(started.wait(), NEVER_SECONDS)
        if cut_off:
            others[0].cancel()
            for _ in range(5):  # the loop turns a cancelled task needs to end
                await asyncio.sleep(0)
        raise cards.CardError(503, "state_unreadable", "cannot be read now")

    store._write_lock = _Lock()
    monkeypatch.setattr(cards, "_write_locked", write)
    monkeypatch.setattr(cards, "read_state", read_state)
    status, body = _propose(state, GOAL_ASK)
    assert shown_while_writing == ["applying"]
    assert _goal(_record()) == OLD_GOAL
    if disk_full:
        # Disk holds the admission, so memory never offers the card as pending.
        assert (status, body["code"]) == (503, "card_not_returned"), body
        assert _card(state)["status"] == "applying" and _card(state)["inflight"]
        assert _after_restart(tmp_path)["error"]["code"] == "interrupted"
    else:
        assert (status, body["status"]) == (200, "pending"), body
        assert _after_restart(tmp_path)["status"] == "pending"


# ── the Heartbeat checkbox of a card left to the owner ───────────────────────


def _preview(state: _State, **changed: Any) -> None:
    """The owner's edit of the card, through the preview route."""
    rec = _card(state)

    async def go(c):
        r = await c.request(
            "POST",
            f"/api/cards/{rec['id']}/preview",
            json={"params": {**rec["params"], **changed}, "revision": rec["revision"]},
        )
        assert r.status == 200, await r.text()

    route = ("POST", "/api/cards/{card_id}/preview", card_routes.api_cards_preview)
    run_guide_app(go, state, extra_routes=[route])


@pytest.mark.parametrize(
    ("touches", "answer"),
    [
        ([], None),
        ([{"long_term": "Ship the notes today"}], None),
        ([{"heartbeat": True}], "accepted"),
        ([{"heartbeat": True}, {"heartbeat": False}], "declined"),
    ],
    ids=["untouched", "only-the-text", "ticked", "ticked-then-unticked"],
)
def test_only_a_checkbox_a_person_touched_answers_the_heartbeat(
    state: _State, tmp_path: Path, owner_browser, touches, answer  # noqa: F811
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sa, "_listed_now", lambda *_a: False)
        assert _propose(state, GOAL_ASK)[1]["status"] == "pending"
    for changed in touches:
        _preview(state, **changed)
    # The card reloads whole, with the same plan.
    stored = _after_restart(tmp_path)
    assert (stored["status"], stored["plan"]) == ("pending", _card(state)["plan"])
    assert set(_run_plan(state, _card(state)["id"], "apply")) == {200}
    assert _record().get("heartbeat_offer") == answer


def test_a_plain_card_the_owner_unticks_is_a_no(
    tmp_path: Path, audit: _Sel, owner_browser  # noqa: F811
) -> None:
    _seed()
    state = _State(tmp_path)  # nothing listed: the card starts ticked
    assert _propose(state, GOAL_ASK)[1]["status"] == "pending"
    _preview(state, heartbeat=False)
    assert _run_plan(state, _card(state)["id"], "apply") == [200]
    assert _record()["heartbeat_offer"] == "declined"
