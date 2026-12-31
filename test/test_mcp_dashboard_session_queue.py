"""``session_queue``: a sender's handle on the messages it queued on a busy session.

Pinned here:

* the target gate is ``authorize_target`` plus a hard manager fence, so a
  session the caller does not manage is refused whatever class of caller it is,
  and a handoff moves the queue to the new manager like ``read`` and ``summary``;
* ``move`` reaches only entries the caller queued, judged by the
  sender stamp ``session_send`` writes (slot key AND tab identity) and the
  marker only its queue arm writes, so a person's typed message, another
  session's entry and a requeued steer are never touched;
* a move EARLIER may pass only the caller's own entries;
* there is no ``cancel``: a queued send can already be a recorded hand-back;
* a move takes the queue card's path: it broadcasts the card's frame,
  never suspends, runs no save of its own, and keeps a put-back group whole;
* the route is a strict internal-secret path and the tool posts the verified key.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import _busy, _steerable

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_control_queue as scq
from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.chat_utils import _dequeue_next_message, slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.responsive_chat import SHARED_ROW_KEY, remember_row, reusable_row
from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY
from kiro_crew.mcp_dashboard import TABLE, _render_session_queue
from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.validation import SESSION_QUEUE_SCHEMA, ValidationError, validate_tool_args

_VERIFIED = "dashboard:chat-verified"


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch):
    # D11: an autouse fixture patches through its own undo stack, not the test's.
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


@pytest.fixture
def frames():
    """Every WebSocket frame the verb emits, and every save it runs itself.

    ``frames[1]`` records each ``flush_slot_now`` call. It stays empty: a move
    takes the queue card's path and leaves the save to the periodic
    flush, so the verb never writes the transcript itself.
    """
    seen: list[tuple[str, dict]] = []
    flushed: list[str] = []
    return seen, flushed


def _setup(tmp_path, frames=None):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    peer = state.get_or_create_slot("chat-3")
    target = state.get_or_create_slot("chat-2")
    target._created_by = "chat-1"
    if frames is not None:
        state.broadcast_ws = lambda event, data: frames[0].append((event, data))
        state.flush_slot_now = lambda slot: frames[1].append(slot.key)
    return state, caller, peer, target


def _sent_meta(state, sender_key: str) -> dict:
    """The meta ``session_send``'s queue arm writes: the sender stamp and the marker."""
    return {**sc.send_origin_meta(state, sender_key), sc.SESSION_SEND_QUEUED_META: True}


def _mine(state, target, text: str) -> str:
    return target.queue_append(text, meta=_sent_meta(state, "chat-1"))


def _peer(state, target, text: str) -> str:
    return target.queue_append(text, meta=_sent_meta(state, "chat-3"))


def _person(target, text: str) -> str:
    return target.queue_append(text, directive_user_origin=True)


def _call(state, caller, **kwargs) -> dict:
    kwargs.setdefault("target", "chat-2")
    return asyncio.run(
        scq.queue_target(state, caller_session_key=slot_history_key(caller), **kwargs)
    )


def _ids(target) -> list[str]:
    return [item["id"] for item in target._queue]


# ── list ─────────────────────────────────────────────────────────────────────


def test_list_marks_who_queued_each_entry(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    a = _mine(state, target, "rerun the snapshot tests")
    b = _person(target, "stop after this one")
    c = _peer(state, target, "from another conductor")
    out = _call(state, caller)
    assert out["count"] == 3
    assert [(e["id"], e["position"], e["from"]) for e in out["entries"]] == [
        (a, 0, "yours"),
        (b, 1, "person"),
        (c, 2, "other"),
    ]
    assert out["entries"][0]["excerpt"] == "rerun the snapshot tests"


def test_list_redacts_and_cuts_every_excerpt(tmp_path):
    """A person's words reach an agent reader redacted, like any non-human surface."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    # A credential the structured engine removes (it keeps AWS key IDs readable).
    secret = github_classic(seed=118)
    _person(target, f"key {secret}")
    _mine(state, target, "x" * 5000)
    out = _call(state, caller)
    assert secret not in json.dumps(out)
    assert out["entries"][1]["excerpt"].endswith("…[truncated]")


def test_list_is_bounded(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    for n in range(scq.MAX_QUEUE_LIST_ENTRIES + 4):
        _mine(state, target, f"m{n}")
    out = _call(state, caller)
    assert len(out["entries"]) == scq.MAX_QUEUE_LIST_ENTRIES
    assert out["omitted"] == 4
    assert out["count"] == scq.MAX_QUEUE_LIST_ENTRIES + 4


def test_an_oversized_restored_id_is_cut_to_the_argument_cap(tmp_path):
    """Mutation guard: echoing the id verbatim returns all 5000 characters."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    target._queue.append({"id": "x" * 5000, "content": "restored", "kind": ""})
    out = _call(state, caller)
    entry_id = out["entries"][0]["id"]
    assert entry_id == "x" * (scq.QUEUE_ENTRY_ID_MAX_CHARS - 1) + "…"
    assert len(entry_id) == scq.QUEUE_ENTRY_ID_MAX_CHARS
    assert set(out["entries"][0]) == {"id", "position", "from", "excerpt"}


def test_a_stamp_from_a_previous_occupant_of_the_key_is_not_yours(tmp_path):
    """The key alone is not an identity: the tab id must match the live caller.

    Mutation guard: comparing ``send_origin_slot`` only reads this entry as yours.
    """
    state, caller, _peer_slot, target = _setup(tmp_path)
    target.queue_append(
        "from the old chat-1",
        meta={
            sc.SEND_ORIGIN_META_KEY: {"slot": "chat-1", "tab": "gone"},
            sc.SESSION_SEND_QUEUED_META: True,
        },
    )
    assert _call(state, caller)["entries"][0]["from"] == "other"


def test_a_person_entry_never_reads_as_yours_even_with_a_stamp(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    target.queue_append("typed", meta=_sent_meta(state, "chat-1"), directive_user_origin=True)
    assert _call(state, caller)["entries"][0]["from"] == "person"


@pytest.mark.parametrize("shape", ["kind", "on_consumed", "on_irreversibly_consumed"])
def test_a_stamped_producer_entry_is_not_yours(tmp_path, shape):
    """A recovery requeue or stage delivery can inherit the stamp; it stays ``other``.

    Mutation guard: dropping the plain-entry check reads it as yours, and a move
    would reorder a delivery its waiter is settling on.
    """
    state, caller, _peer_slot, target = _setup(tmp_path)
    qid = _mine(state, target, "retry of my message")
    entry = target._queue[0]
    if shape == "kind":
        entry["kind"] = "recovery"
    else:
        entry[f"_{shape}"] = lambda *_a: None
    assert _call(state, caller)["entries"][0]["from"] == "other"
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=qid, position=0)
    assert exc.value.code == "not_your_entry"


@pytest.mark.parametrize(
    "shape", ["delivery_id", "row_mid_only", "possibly_delivered_only", "bare_admission"]
)
def test_a_requeued_steer_is_not_yours_whatever_its_meta(tmp_path, shape):
    """Mutation guard: reading ``yours`` off the stamp alone reads these as yours.

    ``_requeue_unconsumed_steers`` copies the steer's admission, which holds the
    send's stamp, and adds a delivery id, a row mid or the possibly-delivered mark
    only on some paths. None of them carries the queue arm's marker, and moving one
    would reorder a turn its steer row already promised.
    """
    from kiro_crew.dashboard.chat_utils import (
        REQUEUED_STEER_ROW_MID_META,
        STEER_POSSIBLY_DELIVERED_META,
    )

    state, caller, _peer_slot, target = _setup(tmp_path)
    extra = {
        "delivery_id": {"steer_delivery_id": "d" * 32},
        "row_mid_only": {REQUEUED_STEER_ROW_MID_META: "m-steer-row"},
        "possibly_delivered_only": {STEER_POSSIBLY_DELIVERED_META: True},
        "bare_admission": {},
    }[shape]
    admission = {**sc.containment_meta(state, target), **sc.send_origin_meta(state, "chat-1")}
    qid = target.queue_insert(
        0, "steer that missed the turn", meta={**admission, **extra}, directive_user_origin=False
    )
    assert _call(state, caller)["entries"][0]["from"] == "other"
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=qid, position=0)
    assert exc.value.code == "not_your_entry"


def _send(state, caller, text: str, *, steer: bool = False) -> dict:
    return asyncio.run(
        sc.send_to_target(
            state,
            caller_session_key=slot_history_key(caller),
            target="chat-2",
            message=text,
            steer=steer,
        )
    )


def test_a_steer_requeued_after_a_live_delivery_is_not_yours(tmp_path):
    """The real path: the RPC accepts the steer while it is still pending, so the
    delivery drops its delivery id, and the turn ends before the consumed echo.

    Mutation guard: without the marker check the requeued entry reads as yours.
    """
    from kiro_crew.dashboard import chat_runner as cr

    state, caller, _peer_slot, target = _setup(tmp_path)
    _busy(target)
    target._acp_client = _steerable(accepted=True)
    assert _send(state, caller, "stop and reread the spec", steer=True)["steered"] is True

    cr._requeue_unconsumed_steers(state, target)
    (entry,) = target._queue
    assert "steer_delivery_id" not in entry["meta"]
    assert sc.send_origin_slot(entry["meta"]) == "chat-1"
    assert _call(state, caller)["entries"][0]["from"] == "other"
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=entry["id"], position=0)
    assert exc.value.code == "not_your_entry"


def test_a_queued_session_send_reads_as_yours(tmp_path):
    """The real queue arm writes the marker, so the caller's own send stays movable."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    _busy(target)
    assert _send(state, caller, "update the changelog")["started"] is False
    assert _send(state, caller, "rerun the snapshot tests first")["started"] is False
    out = _call(state, caller)
    assert [e["from"] for e in out["entries"]] == ["yours", "yours"]
    older, newer = _ids(target)
    _call(state, caller, action="move", entry=newer, position=0)
    assert _ids(target) == [newer, older]


def test_a_restored_id_is_redacted_before_it_is_cut(tmp_path):
    """Mutation guard: an id read off a hand-edited transcript reaches the agent raw."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    _mine(state, target, "a")
    secret = github_classic(seed=119)
    target._queue[0]["id"] = secret
    out = _call(state, caller)
    assert secret not in json.dumps(out)


# ── the target gate ──────────────────────────────────────────────────────────


def test_the_gate_is_authorize_target(tmp_path, monkeypatch):
    state, caller, _peer_slot, _target = _setup(tmp_path)
    seen: list[dict] = []
    real = sc.authorize_target

    def _spy(*args, **kwargs):
        seen.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(sc, "authorize_target", _spy)
    _call(state, caller)
    assert [kw["operation"] for kw in seen] == ["queue"]
    assert seen[0]["target"] == "chat-2"


def test_a_session_the_caller_did_not_create_is_refused(tmp_path):
    """Even for an unfenced owner caller that ``authorize_target`` would admit.

    Mutation guard: dropping the creator check lists the person's queue.
    """
    state, caller, _peer_slot, target = _setup(tmp_path)
    target._created_by = ""
    _person(target, "my own words")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller)
    assert exc.value.code == "not_creator"


@pytest.fixture
def managers():
    """A clean ``session_managers`` cache, so a handoff here is not read by another test."""
    session_managers.reset_cache()
    yield
    session_managers.reset_cache()


def _hand(state, giver, target, to) -> None:
    asyncio.run(
        sc.handoff_target(
            state, caller_session_key=slot_history_key(giver), target=target.key, to=to.key
        )
    )


def test_the_giver_loses_the_queue_once_it_hands_the_session_on(tmp_path, managers):
    """The reach moves on a handoff, as it does for ``read`` and ``summary``.

    Mutation guard: gating on ``_created_by`` keeps listing the queue to the giver.
    """
    state, caller, peer, target = _setup(tmp_path)
    peer._created_by = "chat-1"
    _person(target, "my own words")
    _hand(state, caller, target, peer)
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller)
    assert exc.value.code == "not_creator"


def test_the_new_manager_sees_and_moves_what_it_queued(tmp_path, managers):
    """Mutation guard: a creator-only gate refuses the manager its own sends."""
    state, caller, peer, target = _setup(tmp_path)
    peer._created_by = "chat-1"
    _hand(state, caller, target, peer)
    first = _person(target, "stop after this one")
    mine = _peer(state, target, "from the new manager")
    out = _call(state, peer)
    assert [(e["id"], e["from"]) for e in out["entries"]] == [
        (first, "person"),
        (mine, "yours"),
    ]
    _call(state, peer, action="move", entry=mine, position=1)
    assert _ids(target) == [first, mine]


def test_a_record_for_another_tab_reaches_no_agent(tmp_path, managers):
    """A manager record whose tab is not this slot's decides for nobody, not the creator."""
    state, caller, peer, target = _setup(tmp_path)
    peer._created_by = "chat-1"
    _hand(state, caller, target, peer)
    session_managers.reset_cache()
    target._tab_id = "a-tab-the-record-does-not-name"
    for who in (caller, peer):
        with pytest.raises(sc.SessionControlError) as exc:
            _call(state, who)
        assert exc.value.code == "not_creator"


def test_an_archived_session_is_not_found(tmp_path):
    state, caller, _peer_slot, _target = _setup(tmp_path)
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, target="chat-closed-long-ago")
    assert exc.value.code == "target_not_found"
    assert exc.value.status == 404


def test_an_incognito_target_is_refused(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    target.memory_mode = "incognito"
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller)
    assert exc.value.code == "ephemeral_target"


def test_a_session_cannot_manage_its_own_queue(tmp_path):
    state, caller, _peer_slot, _target = _setup(tmp_path)
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, target="chat-1")
    assert exc.value.code == "self_target"


# ── no cancel ────────────────────────────────────────────────────────────


def test_cancel_is_not_an_action(tmp_path, frames):
    """A queued ``session_send`` can already be the work ledger's recorded answer,
    so removing one could strand a decision. The verb has no cancel at all."""
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    a = _mine(state, target, "the answer")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="cancel", entry=a)
    assert exc.value.code == "bad_action"
    assert _ids(target) == [a]
    assert frames == ([], [])
    with pytest.raises(ValidationError):
        validate_tool_args(
            {"target": "chat-2", "action": "cancel", "entry": a}, SESSION_QUEUE_SCHEMA
        )


# ── move ─────────────────────────────────────────────────────────────────────


def test_move_earlier_past_your_own_entries(tmp_path, frames):
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    a = _mine(state, target, "old")
    b = _mine(state, target, "correction")
    out = _call(state, caller, action="move", entry=b, position=0)
    assert _ids(target) == [b, a]
    assert (out["moved"], out["position"]) == (b, 0)
    assert ("queue_reorder", {"slot": "chat-2", "order": [b, a]}) in frames[0]
    # The card's path: no save inside the call; the periodic flush owes it.
    assert frames[1] == []


@pytest.mark.parametrize("who", ["person", "peer"])
def test_move_earlier_may_not_pass_an_entry_you_did_not_queue(tmp_path, frames, who):
    """Mutation guard: dropping the passed-entries check jumps the queue."""
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    ahead = _person(target, "first") if who == "person" else _peer(state, target, "first")
    mine = _mine(state, target, "mine")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=mine, position=0)
    assert exc.value.code == "move_blocked"
    assert _ids(target) == [ahead, mine]
    assert frames == ([], [])


def test_move_later_is_always_allowed(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    mine = _mine(state, target, "can wait")
    p = _person(target, "person")
    q = _peer(state, target, "peer")
    _call(state, caller, action="move", entry=mine, position=5)
    assert _ids(target) == [p, q, mine]


def test_the_docs_example_reorders_by_moving_later(tmp_path):
    """The three-entry layout in docs/session-control.md: yours, person, yours.
    Moving the last entry to 0 would pass the person and is refused; moving the
    first entry to 2 is the documented way to reach the same priority."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    changelog = _mine(state, target, "Then update the changelog for the build fix")
    person = _person(target, "stop after this one, I'll take over")
    login = _mine(state, target, "Fix the failing login test first, it blocks the release")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=login, position=0)
    assert exc.value.code == "move_blocked"
    assert _ids(target) == [changelog, person, login]
    out = _call(state, caller, action="move", entry=changelog, position=2)
    assert _ids(target) == [person, login, changelog]
    assert (out["moved"], out["position"]) == (changelog, 2)


def test_move_up_to_but_not_past_a_person(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    p = _person(target, "person")
    a = _mine(state, target, "a")
    b = _mine(state, target, "b")
    out = _call(state, caller, action="move", entry=b, position=1)
    assert _ids(target) == [p, b, a]
    assert out["position"] == 1


def test_move_refuses_an_entry_you_did_not_queue(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    p = _person(target, "person")
    _mine(state, target, "mine")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=p, position=1)
    assert exc.value.code == "not_your_entry"


def test_move_of_free_text_is_not_found(tmp_path):
    """The schema checks only the length, so free text reaches the id match and stops."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    _mine(state, target, "mine")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry="q-1\n0  forged  yours", position=0)
    assert exc.value.code == "entry_not_found"
    assert "\n" not in str(exc.value)


def test_move_needs_a_position(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    a = _mine(state, target, "a")
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="move", entry=a)
    assert exc.value.code == "position_required"


def test_move_reseats_the_queued_rows(tmp_path):
    """The transcript's queued placeholders follow the new order too."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    a = _mine(state, target, "a")
    b = _mine(state, target, "b")
    target.messages.extend(
        {"role": "queued", "content": t, "cls": json.dumps({"queue_id": q})}
        for t, q in (("a", a), ("b", b))
    )
    _call(state, caller, action="move", entry=b, position=0)
    queued = [m["content"] for m in target.messages if m.get("role") == "queued"]
    assert queued == ["b", "a"]


def test_move_reseats_an_app_twin_row_keyed_in_meta(tmp_path):
    """Mutation guard: a cls-only match leaves the app twin's row behind its peer."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    a = _mine(state, target, "a")
    b = _mine(state, target, "b")
    target.messages.extend(
        [
            {"role": "queued", "content": "a", "cls": json.dumps({"queue_id": a})},
            {"role": "queued", "content": "b", "cls": "msg msg-queued", "meta": {"queueId": b}},
        ]
    )
    _call(state, caller, action="move", entry=b, position=0)
    queued = [m["content"] for m in target.messages if m.get("role") == "queued"]
    assert queued == ["b", "a"]


# ── the card's path ──────────────────────────────────────────────────────────


def test_a_successful_change_is_audited_allowed_once(tmp_path, monkeypatch, frames):
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    _mine(state, target, "a")
    b = _mine(state, target, "b")
    audits: list[str] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw["outcome"]))
    _call(state, caller, action="move", entry=b, position=0)
    assert audits == ["allowed"]


def test_the_verb_never_suspends(tmp_path, frames):
    """Mutation guard: an await between the gate and the change reopens the race.

    With nothing to suspend on, the entry the gate checked is the entry that
    changes, and no person's reorder can land between the change and its frame.
    """
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    a = _mine(state, target, "a")
    b = _mine(state, target, "b")
    coro = scq.queue_target(
        state,
        caller_session_key=slot_history_key(caller),
        target="chat-2",
        action="move",
        entry=b,
        position=0,
    )
    with pytest.raises(StopIteration) as done:
        coro.send(None)
    assert done.value.value["moved"] == b
    assert _ids(target) == [b, a]


def test_a_malformed_restored_queue_id_does_not_break_the_reorder():
    """Mutation guard: a list-valued id raised TypeError after ``_queue`` was re-seated."""
    from kiro_crew.dashboard.chat_utils import _reorder_queued_rows

    messages = [
        {"role": "user", "content": "hi"},
        {"role": "queued", "content": "bad", "meta": {"queueId": ["x"]}},
        {"role": "queued", "content": "badcls", "cls": json.dumps({"queue_id": ["y"]})},
        {"role": "queued", "content": "b", "cls": json.dumps({"queue_id": "b"})},
        {"role": "queued", "content": "a", "meta": {"queueId": "a"}},
    ]
    _reorder_queued_rows(messages, ["a", "b"])
    assert [m["content"] for m in messages] == ["hi", "a", "b", "bad", "badcls"]


def test_a_cron_twin_row_names_one_id_in_both_spellings(tmp_path):
    """Remove matches either spelling but the reorder reads ``meta.queueId`` first, so
    the one writer of both must write the same id in each."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        _queued_row_id,
        _remove_queued_by_id,
    )
    from kiro_crew.dashboard.cron_inject import queue_cron_notification

    slot = _make_state(tmp_path).get_or_create_slot("chat-2")
    qid = queue_cron_notification(slot, "wrapped", "nightly")
    (row,) = [m for m in slot.messages if m.get("role") == "queued"]
    assert json.loads(row["cls"])["queue_id"] == qid
    assert row["meta"]["queueId"] == qid
    assert _queued_row_id(row) == qid
    assert _remove_queued_by_id(slot.messages, qid)


def _put_back(target, *ids: str, key: str = "g1") -> dict:
    """Make *ids* one put-back group under one row, as a signed-out merged turn puts
    the entries it consumed back on the queue (``recovery._put_back_person_input``)."""
    group = [item for item in target._queue if item["id"] in ids]
    merged = "\n\n".join(item["content"] for item in group)
    row = target.append("user", f"[{len(group)} queued messages merged]\n\n{merged}", "msg msg-u")
    for item in group:
        item[PUT_BACK_KEY] = key
        remember_row(target, item, row)
        item[SHARED_ROW_KEY] = len(group)
    return row


def test_a_move_later_lands_after_a_put_back_group_it_would_split(tmp_path, frames, monkeypatch):
    """A put-back group drains as one turn under its one row only while it is whole,
    so a move keeps it whole as the card's reorder does
    (``test_queue_reorder.test_a_neighbours_move_cannot_split_a_put_back_group``)
    and answers where the entry landed."""
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    mine = _mine(state, target, "rerun the snapshot tests")
    one = _person(target, "one")
    two = _person(target, "two")
    row = _put_back(target, one, two)
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw["detail"]))
    out = _call(state, caller, action="move", entry=mine, position=1)
    assert _ids(target) == [one, two, mine], [item["content"] for item in target._queue]
    assert (out["moved"], out["position"], audits[-1]["to"]) == (mine, 2, 2)
    assert [e["id"] for e in out["entries"]] == [one, two, mine]
    assert ("queue_reorder", {"slot": "chat-2", "order": [one, two, mine]}) in frames[0]
    # The person's two messages still run as the one turn they were, under their row.
    text, consumed = _dequeue_next_message(target, merge_enabled=False)
    assert [item["id"] for item in consumed] == [one, two]
    assert reusable_row(target, consumed, text) is row


def test_a_move_of_one_entry_of_its_own_put_back_group_keeps_the_group(tmp_path, frames):
    """Two of the caller's own sends that one merged turn consumed went back as one group."""
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    first = _mine(state, target, "first")
    second = _mine(state, target, "second")
    later = _person(target, "a person's later message")
    _put_back(target, first, second)
    out = _call(state, caller, action="move", entry=first, position=2)
    assert _ids(target) == [first, second, later], [item["content"] for item in target._queue]
    assert (out["moved"], out["position"]) == (first, 0)
    assert frames[0] == []


def test_a_move_earlier_of_one_entry_of_a_put_back_group_takes_the_group(tmp_path, frames):
    state, caller, _peer_slot, target = _setup(tmp_path, frames)
    other = _mine(state, target, "another of yours")
    first = _mine(state, target, "first")
    second = _mine(state, target, "second")
    _put_back(target, first, second)
    out = _call(state, caller, action="move", entry=second, position=0)
    assert _ids(target) == [first, second, other], [item["content"] for item in target._queue]
    assert out["position"] == 1
    assert ("queue_reorder", {"slot": "chat-2", "order": [first, second, other]}) in frames[0]


@pytest.mark.parametrize(
    ("queue", "entry", "position"),
    [
        # Joined, the moved entry would run before the person's message on a move later,
        (("yours, grouped", "person", "yours, grouped", "person"), 2, 3),
        # be pulled on past it on a move earlier that passes only the caller's entry,
        (("yours, grouped", "person", "yours", "yours, grouped"), 3, 2),
        # or take its group's other entry past it;
        (("yours", "yours, grouped", "person", "yours, grouped"), 1, 0),
        # and joining a split group the move does not touch would pass it too.
        (("yours", "yours, grouped", "person", "yours, grouped"), 0, 3),
    ],
    ids=["moved-later", "moved-earlier", "carries-its-group", "another-group"],
)
def test_a_group_split_before_the_move_never_passes_a_person(tmp_path, queue, entry, position):
    """A Run now promotes one card of a put-back group and can leave the rest split
    around a person's message. Joining them would pass an entry the gate never checked,
    so each part moves as an entry of its own, as on main."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    ids = [
        _person(target, f"message {n}") if who == "person" else _mine(state, target, f"entry {n}")
        for n, who in enumerate(queue)
    ]
    _put_back(target, *(i for i, who in zip(ids, queue) if who.endswith("grouped")))
    plain = [i for i in ids if i != ids[entry]]
    plain.insert(position, ids[entry])
    out = _call(state, caller, action="move", entry=ids[entry], position=position)
    assert _ids(target) == plain, [item["content"] for item in target._queue]
    assert out["position"] == position


@pytest.mark.parametrize(
    ("entry", "position", "order"),
    [
        # Moved into the middle of a group of three, it lands after the group.
        ("mine", 2, ["one", "two", "three", "mine"]),
        # One of the group moved past the end is clamped there and stays with it.
        ("two", 99, ["mine", "one", "two", "three"]),
    ],
)
def test_a_group_of_three_stays_whole(tmp_path, entry, position, order):
    state, caller, _peer_slot, target = _setup(tmp_path)
    ids = {"mine": _mine(state, target, "mine")}
    ids.update((text, _mine(state, target, text)) for text in ("one", "two", "three"))
    _put_back(target, ids["one"], ids["two"], ids["three"])
    out = _call(state, caller, action="move", entry=ids[entry], position=position)
    assert _ids(target) == [ids[text] for text in order], [i["content"] for i in target._queue]
    assert out["position"] == order.index(entry)


def test_a_split_group_elsewhere_still_lets_the_move_keep_a_whole_group(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    mine = _mine(state, target, "mine")
    one = _person(target, "one")
    two = _person(target, "two")
    first = _mine(state, target, "first")
    person = _person(target, "the person's message")
    second = _mine(state, target, "second")
    _put_back(target, one, two)
    # A Run now left this second group split around the person's message.
    _put_back(target, first, second, key="g2")
    out = _call(state, caller, action="move", entry=mine, position=1)
    assert _ids(target) == [one, two, mine, first, person, second]
    assert out["position"] == 2


def test_a_split_group_elsewhere_still_keeps_a_whole_group_on_a_move_earlier(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    first = _mine(state, target, "first")
    person = _person(target, "the person's message")
    second = _mine(state, target, "second")
    one = _mine(state, target, "one")
    two = _mine(state, target, "two")
    mine = _mine(state, target, "mine")
    _put_back(target, first, second, key="g2")
    _put_back(target, one, two)
    out = _call(state, caller, action="move", entry=mine, position=4)
    assert _ids(target) == [first, person, second, one, two, mine]
    assert out["position"] == 5


def test_a_one_entry_put_back_is_passed_like_any_entry(tmp_path):
    """With merging off a signed-out turn puts back one entry, and a move passes it."""
    state, caller, _peer_slot, target = _setup(tmp_path)
    mine = _mine(state, target, "mine")
    back = _person(target, "put back")
    later = _person(target, "later")
    _put_back(target, back)
    out = _call(state, caller, action="move", entry=mine, position=1)
    assert _ids(target) == [back, mine, later]
    assert out["position"] == 1


def test_an_unknown_action_is_refused(tmp_path):
    state, caller, _peer_slot, _target = _setup(tmp_path)
    with pytest.raises(sc.SessionControlError) as exc:
        _call(state, caller, action="edit")
    assert exc.value.code == "bad_action"


# ── schema ───────────────────────────────────────────────────────────────────


def test_the_schema_bounds_the_arguments():
    assert validate_tool_args({"target": "chat-2"}, SESSION_QUEUE_SCHEMA)["action"] == "list"
    for bad in (
        {"target": "chat-2", "action": "edit"},
        {"target": "chat-2", "entry": "x" * (scq.QUEUE_ENTRY_ID_MAX_CHARS + 1)},
        {"target": "chat-2", "position": -1},
    ):
        with pytest.raises(ValidationError):
            validate_tool_args(bad, SESSION_QUEUE_SCHEMA)


# ── the route ────────────────────────────────────────────────────────────────


def _request(state, body: dict, *, internal: bool):
    caller = state.get_or_create_slot("chat-1")
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/queue"
    request.method = "POST"
    request.headers = {"X-Session-Key": slot_history_key(caller)}

    async def _json():
        return body

    request.json = _json
    request.get = lambda key, default=None: (
        True if (key in ("internal_auth", "peer_verified") and internal) else default
    )
    return request


def test_the_route_refuses_a_cookie_only_caller(tmp_path):
    state, _caller, _peer_slot, _target = _setup(tmp_path)
    req = _request(state, {"target": "chat-2"}, internal=False)
    resp = asyncio.run(handlers_sc.api_session_control_queue(req))
    assert resp.status == 403


def test_the_route_serves_an_internal_caller(tmp_path, frames):
    state, _caller, _peer_slot, target = _setup(tmp_path, frames)
    a = _mine(state, target, "first")
    b = _mine(state, target, "correction")
    body_in = {"target": "chat-2", "action": "move", "entry": b, "position": 0}
    req = _request(state, body_in, internal=True)
    resp = asyncio.run(handlers_sc.api_session_control_queue(req))
    assert resp.status == 200
    body = json.loads(resp.body.decode())
    assert body["moved"] == b
    assert _ids(target) == [b, a]


def test_the_route_maps_a_refusal(tmp_path):
    state, _caller, _peer_slot, target = _setup(tmp_path)
    p = _person(target, "person")
    body_in = {"target": "chat-2", "action": "move", "entry": p, "position": 0}
    req = _request(state, body_in, internal=True)
    resp = asyncio.run(handlers_sc.api_session_control_queue(req))
    assert resp.status == 403
    assert json.loads(resp.body.decode())["code"] == "not_your_entry"


def test_the_route_refuses_a_non_integer_position(tmp_path):
    state, _caller, _peer_slot, _target = _setup(tmp_path)
    req = _request(state, {"target": "chat-2", "action": "move", "position": True}, internal=True)
    resp = asyncio.run(handlers_sc.api_session_control_queue(req))
    assert resp.status == 400


def test_the_route_is_a_strict_internal_path():
    from kiro_crew.dashboard.server import _STRICT_INTERNAL_API_PATHS

    assert "/api/session-control/queue" in _STRICT_INTERNAL_API_PATHS


# ── the MCP tool ─────────────────────────────────────────────────────────────


def test_the_tool_posts_the_verified_key_to_the_queue_route():
    body = {
        "target": "chat-2",
        "title": "w",
        "running": True,
        "count": 1,
        "moved": "q1",
        "position": 0,
        "entries": [{"id": "q2", "position": 0, "from": "person", "excerpt": "hi"}],
    }
    dash = InMemoryDashboardClient({"POST /api/session-control/queue": body})
    out = TABLE.call(
        "session_queue",
        {"target": "chat-2", "action": "move", "entry": "q1", "position": 0},
        ToolContext(dash, Caller.strict(_VERIFIED)),
    )
    (post,) = dash.requests
    assert post.path == "/api/session-control/queue"
    assert post.body == {"target": "chat-2", "action": "move", "entry": "q1", "position": 0}
    assert post.session_key == _VERIFIED
    assert "Moved queued entry q1 to position 0." in out
    assert '0  q2  person  "hi"' in out


def test_the_tool_refuses_an_unverifiable_caller():
    dash = InMemoryDashboardClient({"POST /api/session-control/queue": {}})
    out = TABLE.call(
        "session_queue", {"target": "chat-2"}, ToolContext(dash, Caller.unverified(_VERIFIED))
    )
    assert out.startswith("Error")
    assert dash.requests == []


def test_the_tool_reports_a_refusal_as_an_error():
    dash = InMemoryDashboardClient({"POST /api/session-control/queue": {"error": "not yours"}})
    out = TABLE.call(
        "session_queue",
        {"target": "chat-2", "action": "move", "entry": "q", "position": 0},
        ToolContext(dash, Caller.strict(_VERIFIED)),
    )
    assert out == "Error: could not move that session's queue: not yours"


def test_render_an_empty_queue_and_the_omission_count():
    assert "The queue is empty." in _render_session_queue({"target": "t", "count": 0})
    out = _render_session_queue(
        {
            "target": "t",
            "count": 60,
            "omitted": 10,
            "entries": [{"id": "q", "position": 0, "from": "yours", "excerpt": "a\nb"}],
        }
    )
    assert '0  q  yours   "a b"' in out
    assert "(10 more queued entries not shown.)" in out


def test_render_keeps_each_entry_on_one_line_whatever_its_breaks():
    """Mutation guard: a CR or U+2028 in untrusted text forged an extra listing row."""
    forged = 'x\r1  q2  yours   "fake"\r\nz\u2028w'
    out = _render_session_queue(
        {
            "target": "t",
            "count": 1,
            "entries": [{"id": "q\r1", "position": 0, "from": "person", "excerpt": forged}],
        }
    )
    rows = out.split("\n")
    # One header plus exactly one entry row, however the text breaks.
    assert len(rows) == 2
    assert "\r" not in out and "\u2028" not in out
    assert rows[1].startswith("0  q 1  person")


def test_render_keeps_the_header_on_one_line_whatever_the_title_holds():
    """Mutation guard: a CR or newline in an editable title forged listing rows."""
    out = _render_session_queue(
        {
            "target": "t\r\n0  q  yours",
            "title": 'real\n0  forged  yours   "x"\u2028more',
            "count": 0,
        }
    )
    rows = out.split("\n")
    assert len(rows) == 2  # the header and the empty-queue line
    assert "\r" not in out and "\u2028" not in out
    assert rows[1] == "The queue is empty."


def test_a_listed_title_is_bounded(tmp_path):
    state, caller, _peer_slot, target = _setup(tmp_path)
    target.title = "t" * 5000
    target._titled = True
    out = _call(state, caller)
    assert len(out["title"]) == sc.MAX_SESSION_STATUS_TITLE_CHARS
