"""A KAS job's wake keeps Trust when only the chat's verified creator wrote in it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import members
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.testing.wait import await_until


def _crew(monkeypatch, creator_of: str | None = None) -> tuple[Any, Any, Any]:
    """A conductor chat ``chat-c``, its minted worker ``chat-w`` and a third chat ``chat-x``."""
    from kiro_crew.crew_log import session_tree_projection

    monkeypatch.setattr(session_tree_projection, "creator_of", lambda _key: creator_of)

    def chat(key: str, **attrs: Any) -> Any:
        base = {
            "key": key,
            "agent": "kirocrew",
            "linked_session_key": "",
            "mode": "",
            "_others_wrote": False,
            "_wake_foreign_wrote": False,
        }
        return SimpleNamespace(**{**base, **attrs})

    creator = chat("chat-c")
    worker = chat("chat-w", agent="kirocrew-worker", _lineage_minted=True, _created_by="chat-c")
    third = chat("chat-x")
    state = SimpleNamespace(_slots={s.key: s for s in (creator, worker, third)})
    return state, creator, worker


def _no_change(_state, _creator, _worker) -> None:
    return None


def _drop_creator(state, _creator, _worker) -> None:
    del state._slots["chat-c"]


def _set(target: str, **attrs: Any):
    def change(_state, creator, worker) -> None:
        for name, value in attrs.items():
            setattr(creator if target == "creator" else worker, name, value)

    return change


@pytest.mark.parametrize(
    "sender,change,creator_of,expected",
    [
        ("chat-c", _no_change, None, True),
        # The crew log's creation record vouches as the minted edge does.
        ("chat-c", _set("worker", _lineage_minted=False), "chat-c", True),
        ("chat-x", _no_change, None, False),
        ("", _no_change, None, False),
        ("chat-w", _no_change, None, False),
        ("chat-c", _drop_creator, None, False),
        ("chat-c", _set("worker", linked_session_key="dashboard:other"), None, False),
        # ``_created_by`` alone is read back from an editable file.
        ("chat-c", _set("worker", _lineage_minted=False), None, False),
        ("chat-c", _set("creator", mode=members.DM_SLOT_MODE), None, False),
        ("chat-c", _set("creator", _app="some-app"), None, False),
        ("chat-c", _set("creator", _trust_scope="remote-dispatch:hub"), None, False),
        # A creator someone else wrote in passes its mark on.
        ("chat-c", _set("creator", _wake_foreign_wrote=True), None, False),
    ],
    ids=[
        "verified-creator",
        "crew-log-creator",
        "third-chat",
        "no-sender",
        "itself",
        "creator-gone",
        "linked-child",
        "created-by-alone",
        "bot-creator",
        "app-creator",
        "remote-dispatch-creator",
        "tainted-creator",
    ],
)
def test_only_the_verified_creators_send_leaves_the_wake_mark_clean(
    monkeypatch, sender, change, creator_of, expected
):
    state, creator, worker = _crew(monkeypatch, creator_of=creator_of)
    change(state, creator, worker)
    assert dash_bt.creator_vouches(state, worker, sender) is expected


def test_a_creators_turn_marks_the_deny_rule_flag_but_not_the_wake_mark(monkeypatch):
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    _state, _creator, worker = _crew(monkeypatch)
    deny_override.note_turn_opener(worker, "user", False, creator_sent=True)
    # The deny-rule readers see the conductor's send as before (the deny-rule decision).
    assert worker._turn_mode_opener is False and worker._others_wrote is True
    assert worker._wake_foreign_wrote is False
    deny_override.note_turn_opener(worker, "user", False)
    assert worker._wake_foreign_wrote is True


def test_a_worker_wake_keeps_trust_but_still_shows_deny_override_cards(monkeypatch):
    import kiro_crew.shared_crew.preview as shared
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(shared, "preview_enabled", lambda: False)
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    _state, _creator, worker = _crew(monkeypatch)
    deny_override.note_turn_opener(worker, "user", False, creator_sent=True)
    # The job's wake: its plain cards take the chat's Trust or YOLO ...
    deny_override.note_turn_opener(worker, "agent", False, background=True)
    assert dash_bt.wake_follows_chat_mode(worker) is True
    wake = SimpleNamespace(_kas_wake=True)
    monkeypatch.setattr(dash_bt, "wake_asks_nobody", lambda _t, _s: False)
    assert dash_bt.wake_takes_no_grant(wake, worker) is False
    # ... while its deny-rule refusals do not follow the chat's mode, so under YOLO
    # or Trust an override card still shows (the deny-rule decision, unchanged).
    assert worker._turn_mode_opener is False
    worker._turn_owner_sent = False
    assert deny_override.turn_follows_chat_mode(worker) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sender,marked", [("chat-c", False), ("chat-x", True), ("", True)])
async def test_a_steer_marks_the_worker_unless_its_creator_sent_it(monkeypatch, sender, marked):
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state, _creator, _worker = _crew(monkeypatch)
    worker = _ChatSlot("chat-w")
    worker._lineage_minted, worker._created_by = True, "chat-c"
    state._slots["chat-w"] = worker
    mock_state = MagicMock()
    mock_state._slots = state._slots
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    worker._acp_client = client
    await chat_delivery.steer_into_running_turn(
        mock_state, worker, "rebase first", sender_key=sender
    )
    assert worker._turn_foreign_steered is True and worker._others_wrote is True
    assert worker._wake_foreign_wrote is marked


@pytest.mark.asyncio
async def test_a_peer_send_hands_its_caller_to_the_turn_it_starts_and_its_live_queue_entry(
    tmp_path, monkeypatch
):
    """The run arm and a live queue entry carry the resolved caller in memory; an
    entry restored from disk drains with none, so it marks the chat as anyone's does."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import background_tasks, chat_runner, session_deliver

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(background_tasks, "creator_vouches", lambda *_args, **_kw: True)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = state.get_or_create_slot("chat-w")
    state.get_or_create_slot("chat-c")
    started: list[dict] = []
    ran = asyncio.Event()

    async def capture(*_args: Any, **kwargs: Any) -> None:
        started.append(kwargs)
        ran.set()

    monkeypatch.setattr(chat_runner, "_run_chat", capture)
    outcome = await session_deliver.deliver(
        state, slot, "go", session_deliver.peer(steer=False, caller_key="chat-c")
    )
    assert outcome == session_deliver.DELIVERED_TURN
    await await_until(ran, what="the peer turn starting")
    assert started[0]["_live_sender_key"] == "chat-c"

    # Busy: the send queues, and the caller rides beside its entry in memory only.
    busy = MagicMock()
    busy.done.return_value = False
    slot.task = busy
    outcome = await session_deliver.deliver(
        state, slot, "and then", session_deliver.peer(steer=False, caller_key="chat-c")
    )
    assert outcome == session_deliver.DELIVERED_QUEUED
    [entry] = slot._queue
    assert "chat-c" not in repr(entry)  # nothing of it is in what the queue saves
    slot.task = None
    run_chat = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    assert run_chat.call_args.kwargs.get("_live_sender_key", "") == "chat-c"
    # Consumed with its entry: the map never holds a key for an entry not queued.
    assert slot._queued_sender_keys == {}

    # The same entry read back from disk: no caller, and a forged field changes nothing.
    slot.task = busy
    await session_deliver.deliver(
        state, slot, "later", session_deliver.peer(steer=False, caller_key="chat-c")
    )
    [entry] = slot._queue
    entry.setdefault("meta", {})["_live_sender_key"] = "chat-c"
    entry["meta"]["caller_key"] = "chat-c"
    slot._queued_sender_keys.clear()  # what a restart leaves: the in-memory half is gone
    slot.task = None
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    assert run_chat.call_args.kwargs.get("_live_sender_key", "") == ""


@pytest.mark.asyncio
async def test_a_send_that_did_not_vouch_as_it_queued_never_vouches_at_its_drain(
    tmp_path, monkeypatch
):
    """A marked creator's queued send keeps no caller, so a clean chat that later takes
    the deleted creator's key cannot vouch for the entry when it drains."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import background_tasks, chat_runner, session_deliver

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    vouches = {"now": False}  # the marked creator that queues
    monkeypatch.setattr(background_tasks, "creator_vouches", lambda *_args, **_kw: vouches["now"])
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = state.get_or_create_slot("chat-w")
    state.get_or_create_slot("chat-c")
    busy = MagicMock()
    busy.done.return_value = False
    slot.task = busy
    outcome = await session_deliver.deliver(
        state, slot, "and then", session_deliver.peer(steer=False, caller_key="chat-c")
    )
    assert outcome == session_deliver.DELIVERED_QUEUED
    assert slot._queued_sender_keys == {}
    vouches["now"] = True  # a clean replacement chat now answers to "chat-c"
    slot.task = None
    run_chat = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    assert run_chat.call_args.kwargs.get("_live_sender_key", "") == ""


class _Caller:
    """A caller slot stand-in a weak reference can point at."""

    def __init__(self, key: str) -> None:
        self.key = key


def _held(slot: Any) -> dict:
    return {qid: ref() for qid, ref in slot._queued_sender_keys.items()}


def test_a_merged_drain_vouches_only_when_every_entry_is_the_same_callers():
    import weakref

    from kiro_crew.dashboard import session_deliver

    c, x = _Caller("chat-c"), _Caller("chat-x")
    state = SimpleNamespace(_slots={"chat-c": c, "chat-x": x})

    def slot_with(callers):
        keys = {qid: weakref.ref(caller) for qid, caller in callers.items()}
        return SimpleNamespace(_queue=[], _queued_sender_keys=keys)

    slot = slot_with({"a": c, "b": c})
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}, {"id": "b"}], state) == "chat-c"
    assert slot._queued_sender_keys == {}
    slot = slot_with({"a": c, "x": x})
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}, {"id": "x"}], state) == ""
    slot = slot_with({"a": c})
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}, {"id": "typed"}], state) == ""
    assert session_deliver.take_queued_sender(slot_with({}), [], state) == ""


def test_a_replacement_chat_on_the_callers_key_gets_nothing_at_the_drain():
    """The map holds the caller slot itself: a later chat that took a deleted caller's
    key is another object, so the entry the caller queued vouches for nobody."""
    from kiro_crew.dashboard import session_deliver

    caller = _Caller("chat-c")
    state = SimpleNamespace(_slots={"chat-c": caller})
    slot = SimpleNamespace(_queue=[{"id": "a"}], _queued_sender_keys={})
    session_deliver._note_queued_sender(slot, set(), caller)
    state._slots["chat-c"] = _Caller("chat-c")  # deleted, key taken again
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}], state) == ""
    assert slot._queued_sender_keys == {}


def test_a_queued_entry_does_not_keep_a_closed_caller_alive():
    """The map holds the caller weakly: once closed and dropped, it is freed, and the
    entry it queued vouches for nobody."""
    import gc
    import weakref

    from kiro_crew.dashboard import session_deliver

    caller = _Caller("chat-c")
    gone = weakref.ref(caller)
    state = SimpleNamespace(_slots={"chat-c": caller})
    slot = SimpleNamespace(_queue=[{"id": "a"}], _queued_sender_keys={})
    session_deliver._note_queued_sender(slot, set(), caller)
    del state._slots["chat-c"], caller  # the caller closes
    gc.collect()
    assert gone() is None
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}], state) == ""


def test_the_sender_map_never_outgrows_the_live_queue():
    """Keys exist only for entries still queued: a drain consumes its entries' keys
    and drops keys of entries removed some other way, and a queued send prunes too."""
    from kiro_crew.dashboard import session_deliver

    c = _Caller("chat-c")
    state = SimpleNamespace(_slots={"chat-c": c})
    slot = SimpleNamespace(_queue=[], _queued_sender_keys={})
    for qid in ("a", "b", "c"):
        ids_before = {item["id"] for item in slot._queue}
        slot._queue.append({"id": qid})
        session_deliver._note_queued_sender(slot, ids_before, c)
    assert _held(slot) == {"a": c, "b": c, "c": c}
    # "a" drains; "b" is cancelled out of the queue by hand.
    slot._queue = [{"id": "c"}]
    assert session_deliver.take_queued_sender(slot, [{"id": "a"}], state) == "chat-c"
    assert _held(slot) == {"c": c}
    # A later queued send also drops a key whose entry left the queue.
    slot._queue.append({"id": "gone"})
    session_deliver._note_queued_sender(slot, {"c"}, c)
    slot._queue = [item for item in slot._queue if item["id"] != "gone"]
    slot._queue.append({"id": "d"})
    session_deliver._note_queued_sender(slot, {"c"}, c)
    assert _held(slot) == {"c": c, "d": c}


def test_an_edited_queue_entry_vouches_for_nobody():
    """Text someone edits in the queue is theirs, not the creator's who queued it."""
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-w")
    qid = slot.queue_append("rebase first")
    c = _Caller("chat-c")
    session_deliver._note_queued_sender(slot, set(), c)
    assert _held(slot) == {qid: c}
    assert slot.queue_edit_by_id(qid, "push to main") is True
    state = SimpleNamespace(_slots={"chat-c": c})
    assert session_deliver.take_queued_sender(slot, [{"id": qid}], state) == ""
    # A failed edit (an unknown id) leaves every caller as it was.
    slot._queued_sender_keys[qid] = "chat-c"
    assert slot.queue_edit_by_id("no-such-id", "x") is False
    assert slot._queued_sender_keys == {qid: "chat-c"}


def test_a_cancelled_queue_entry_takes_its_caller_with_it():
    """A cancel empties the map with the queue, so no key outlives its entry."""
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-w")
    first = slot.queue_append("rebase first")
    second = slot.queue_append("then push")
    slot._queued_sender_keys.update({first: "chat-c", second: "chat-c"})
    assert slot.queue_remove_by_id("no-such-id") is None
    assert slot._queued_sender_keys == {first: "chat-c", second: "chat-c"}
    assert slot.queue_remove_by_id(first) == "rebase first"
    assert slot.queue_remove_by_id(second) == "then push"
    assert slot._queue == [] and slot._queued_sender_keys == {}


def test_a_deferred_delivery_vouches_only_while_its_caller_still_holds_the_key():
    """A chat that takes a deleted caller's key is a different object: it gets nothing."""
    from kiro_crew.dashboard.session_control_parts.session_messaging import _caller_while_held

    creator = object()
    state = SimpleNamespace(_slots={"chat-c": creator})
    assert _caller_while_held(state, "chat-c", creator) == "chat-c"
    state._slots["chat-c"] = object()  # deleted, and a fresh chat took the key
    assert _caller_while_held(state, "chat-c", creator) == ""
    del state._slots["chat-c"]
    assert _caller_while_held(state, "chat-c", creator) == ""
    assert _caller_while_held(state, "", None) == ""


def test_only_a_turn_written_verb_hands_its_caller_on():
    from kiro_crew.dashboard.session_control_parts import session_messaging
    from kiro_crew.dashboard.workflow_session_port import WORKFLOW_SEND_VIA

    assert session_messaging._TURN_WRITTEN_VIAS == {
        "session_send",
        "session_create",
        session_messaging.BROADCAST_VIA,
    }
    assert WORKFLOW_SEND_VIA not in session_messaging._TURN_WRITTEN_VIAS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sender,marked",
    [("chat-c", False), ("chat-x", True), ("", True)],
    ids=["creator", "third-chat", "no-live-sender"],
)
async def test_a_turn_a_peer_send_starts_marks_the_wake_unless_the_creator_sent_it(
    monkeypatch, sender, marked
):
    """Through the real turn entry. No sender is every other delivery: a queued or
    restored entry, a workflow script's send, a resource wake, a channel host's turn."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import STOP_REASON_END_TURN, AcpEvent

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    seen: dict[str, Any] = {}

    def setup(ctx: Any) -> None:
        crew, _creator, _worker = _crew(monkeypatch)
        ctx.state._slots["chat-c"] = crew._slots["chat-c"]
        ctx.state._slots["chat-x"] = crew._slots["chat-x"]
        ctx.slot._lineage_minted, ctx.slot._created_by = True, "chat-c"
        seen["slot"] = ctx.slot

    await run_turn(
        TurnScript(
            message="go",
            user_row=False,
            run_kwargs={"_sound_automation": True, "_live_sender_key": sender},
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            setup=setup,
        )
    )
    slot = seen["slot"]
    assert slot._others_wrote is True
    assert slot._wake_foreign_wrote is marked
    assert dash_bt.wake_follows_chat_mode(slot) is (not marked)


@pytest.mark.asyncio
async def test_a_loop_wake_steer_leaves_a_restored_chats_kept_clean_mark(monkeypatch):
    """The deny-rule mark a restored chat starts with is not the wake's."""
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    slot = SimpleNamespace(_others_wrote=True, _wake_foreign_wrote=False)
    deny_override.note_steer(slot, loop_wake=True)
    assert slot._turn_foreign_steered is True and slot._wake_foreign_wrote is False
    # Under the Shared Crew preview a teammate can arm the loop: it marks.
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: False)
    deny_override.note_steer(slot, loop_wake=True)
    assert slot._wake_foreign_wrote is True
