"""Who wrote in a chat, and what its job wakes take because of it.

With the Shared Crew preview off every writer is the owner's own crew, so a turn, a
steer and a job's wake all follow the chat's mode. With it on a teammate may stand
behind any of them: only the chat's verified creator leaves the marks clean.
"""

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


#: The Shared Crew preview: a teammate exists only while it is on.
_PREVIEW = pytest.mark.parametrize("preview", [False, True], ids=["owner-alone", "shared-crew"])


def _set_preview(monkeypatch, on: bool) -> None:
    import kiro_crew.shared_crew.preview as shared

    monkeypatch.setattr(shared, "preview_enabled", lambda: on)


@_PREVIEW
def test_a_creators_turn_follows_the_chats_mode_and_leaves_both_marks_clean(monkeypatch, preview):
    from kiro_crew.dashboard import deny_override

    _set_preview(monkeypatch, preview)
    _state, _creator, worker = _crew(monkeypatch)
    # The conductor's send: the worker's turn follows the worker chat's mode.
    deny_override.note_turn_opener(worker, "user", False, creator_sent=True)
    assert worker._turn_mode_opener is True and worker._others_wrote is False
    assert worker._wake_foreign_wrote is False
    # A third chat's send follows it too while no teammate exists to stand behind it.
    deny_override.note_turn_opener(worker, "user", False)
    assert worker._turn_mode_opener is (not preview) and worker._others_wrote is preview
    assert worker._wake_foreign_wrote is True


@_PREVIEW
def test_a_worker_wake_takes_trust_and_passes_a_deny_rule_as_the_chat_does(monkeypatch, preview):
    from kiro_crew.dashboard import deny_override

    _set_preview(monkeypatch, preview)
    _state, _creator, worker = _crew(monkeypatch)
    deny_override.note_turn_opener(worker, "user", False, creator_sent=True)
    # The job's wake: its plain cards take the chat's Trust or YOLO ...
    deny_override.note_turn_opener(worker, "agent", False, background=True)
    assert dash_bt.wake_takes_no_grant(SimpleNamespace(_kas_wake=True), worker) is False
    # ... and its deny-rule refusals follow the chat's mode as well. A teammate can start
    # a job, so under the Shared Crew preview an override card still shows.
    worker._turn_owner_sent = False
    assert deny_override.turn_follows_chat_mode(worker) is (not preview)


@pytest.mark.asyncio
@_PREVIEW
@pytest.mark.parametrize("sender,marked", [("chat-c", False), ("chat-x", True), ("", True)])
async def test_a_steer_marks_the_worker_unless_its_creator_sent_it(
    monkeypatch, sender, marked, preview
):
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    _set_preview(monkeypatch, preview)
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
    # The steer ends the turn's chat mode only where a teammate may have sent it.
    ends_mode = preview and marked
    assert worker._turn_foreign_steered is ends_mode and worker._others_wrote is ends_mode
    assert worker._wake_foreign_wrote is marked


@pytest.mark.asyncio
async def test_a_peer_send_hands_its_caller_to_the_turn_it_starts_and_never_to_the_queue(
    tmp_path, monkeypatch
):
    """The run arm carries the resolved caller in memory; a queued entry, live or
    restored from disk, drains with none, so it marks the chat as anyone's text does."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_runner, session_deliver

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = state.get_or_create_slot("chat-w")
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

    # Busy: the send queues, and its entry names no caller the drain could vouch with.
    busy = MagicMock()
    busy.done.return_value = False
    slot.task = busy
    outcome = await session_deliver.deliver(
        state, slot, "and then", session_deliver.peer(steer=False, caller_key="chat-c")
    )
    assert outcome == session_deliver.DELIVERED_QUEUED
    [entry] = slot._queue
    # A forged field written into the saved entry changes nothing.
    entry.setdefault("meta", {})["_live_sender_key"] = "chat-c"
    entry["meta"]["caller_key"] = "chat-c"
    slot.task = None
    run_chat = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    assert run_chat.call_args.kwargs.get("_live_sender_key", "") == ""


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
@_PREVIEW
@pytest.mark.parametrize(
    "sender,marked",
    [("chat-c", False), ("chat-x", True), ("", True)],
    ids=["creator", "third-chat", "no-live-sender"],
)
async def test_a_turn_a_peer_send_starts_marks_the_wake_unless_the_creator_sent_it(
    monkeypatch, sender, marked, preview
):
    """Through the real turn entry. No sender is every other delivery: a queued or
    restored entry, a workflow script's send, a resource wake, a channel host's turn."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import STOP_REASON_END_TURN, AcpEvent

    _set_preview(monkeypatch, preview)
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
    assert slot._wake_foreign_wrote is marked
    # The mark counts, for the chat's sub-agents and its wakes, only where a teammate exists.
    assert slot._others_wrote is (preview and marked)
    assert dash_bt.wake_withholds_grants(slot) is (preview and marked)


@pytest.mark.asyncio
async def test_a_loop_wake_steer_leaves_a_restored_chats_kept_clean_mark(monkeypatch):
    """The deny-rule mark a restored chat starts with is not the wake's."""
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    slot = SimpleNamespace(
        _others_wrote=True, _wake_foreign_wrote=False, _turn_foreign_steered=False
    )
    deny_override.note_steer(slot, loop_wake=True)
    # The turn it lands in keeps the chat's mode, whatever the restored mark says.
    assert slot._turn_foreign_steered is False and slot._wake_foreign_wrote is False
    # Under the Shared Crew preview a teammate can arm the loop: it marks.
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: False)
    deny_override.note_steer(slot, loop_wake=True)
    assert slot._turn_foreign_steered is True and slot._wake_foreign_wrote is True
