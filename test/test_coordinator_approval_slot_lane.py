"""A coordinator (sub-agent / spawn) approval lights the owning slot's lane.

``ApprovalCoordinator.request`` parks its future on the STATE-level registry and
records the owning ``slot`` key; ``slot._approval_futures`` never sees it. The
slot projection must still report ``pending_approval`` / ``pending_approval_info``
for that slot, and the coordinator must push a slots update on both edges so
the Needs Approval lane, the command palette and Crew Companion's session watch
recompute without waiting for an unrelated push.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.chat_utils import _MAX_TOOL_PURPOSE, _redact_tool_field
from kiro_crew.dashboard.interaction_coordinator import ApprovalCoordinator
from kiro_crew.dashboard.state import DashboardState, _ChatSlot, row_mid
from kiro_crew.history import ConversationLog
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until

_WAIT_SECS = 30.0


def _record(approval_id: str, slot: str, *, tool: str = "spawn_run(t)") -> dict:
    return {
        "id": approval_id,
        "source": "subagent",
        "tool": tool,
        "tool_input": "task text",
        "tool_purpose": "",
        "slot": slot,
        "ts": 1.0,
    }


def _make_state(tmp_path) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    return state


async def _register(state: DashboardState, approval_id: str, slot_key: str) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(
        state.request_approval(approval_id, "subagent", "spawn_run(t)", slot=slot_key)
    )
    await async_wait_until(
        lambda: approval_id in state._pending_approvals,
        timeout=_WAIT_SECS,
        describe=lambda: f"approval {approval_id!r} never registered",
    )
    return task


# Projection: the slot dict reads coordinator records for its own key.


def test_projection_reads_coordinator_record_for_this_slot() -> None:
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [{**_record("spawn:a1", key), "instance": "a1b2"}]

    payload = slot.to_dict()

    assert payload["pending_approval"] is True
    # ``request_instance`` pins a Crew Mode card decision to this record.
    assert payload["pending_approval_info"] == {
        "origin": "coordinator",
        "tool": "spawn_run(t)",
        "tool_input": "task text",
        "tool_kind": "spawn",
        "request_id": "spawn:a1",
        "request_instance": "a1b2",
    }
    # A parked slot is not "waiting for input": the user has a decision, not a turn.
    assert payload["waiting_for_input"] is False


def test_projection_carries_the_first_use_aws_mark_from_either_registry() -> None:
    # A form that relays the card reads the mark here: it shows the card's text
    # beside its approving choice, or offers none.
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [
        {**_record("req-8", key), "instance": "inst-8", "aws_first_use": "1"}
    ]
    assert slot.to_dict()["pending_approval_info"]["aws_first_use"] == "1"

    own = _ChatSlot("own")
    meta = json.dumps({"tool_input": "card text", "request_id": "r1", "aws_first_use": "1"})
    row = own.append("permission", "Ask for AWS access", meta)
    loop = asyncio.new_event_loop()
    try:
        own.register_approval("r1", loop.create_future(), row)
        info = own.to_dict()["pending_approval_info"]
    finally:
        loop.close()
    assert info["origin"] == "native"
    assert info["aws_first_use"] == "1"
    assert "mode_set_aside" not in info


def test_projection_names_the_rule_that_kept_the_mode_off_a_call() -> None:
    # The conductor's card reads only this projection, never the worker's row.
    slot = _ChatSlot("worker")
    meta = json.dumps({"request_id": "r1", "mode_set_aside": "wake_shared_crew"})
    row = slot.append("permission", "Shell", meta)
    loop = asyncio.new_event_loop()
    try:
        slot.register_approval("r1", loop.create_future(), row)
        info = slot.to_dict()["pending_approval_info"]
    finally:
        loop.close()
    assert info["mode_set_aside"] == "wake_shared_crew"


def test_projection_carries_an_override_cards_fields_from_either_registry() -> None:
    # The Crew Mode conductor's card draws the override from these alone; a plain
    # approve never answers one, so every other form reads ``deny_override``.
    marks = {
        "deny_override_rule": "aws-destructive-ec2-terminate",
        "deny_override_family": "cloud",
        "deny_override_detail": "Terminates instances.",
        "deny_override_command": "aws ec2 terminate-instances",
        "deny_override_irreversible": "The instances are gone.",
        "deny_override_session_only": "1\naws ec2",
        "deny_override_once_only": "1",
    }
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [{**_record("req-9", key), **marks, "instance": "a9"}]
    own = _ChatSlot("own")
    row = own.append("permission", "Shell", json.dumps({"request_id": "r1", **marks}))
    loop = asyncio.new_event_loop()
    try:
        own.register_approval("r1", loop.create_future(), row)
        infos = [chat.to_dict()["pending_approval_info"] for chat in (slot, own)]
    finally:
        loop.close()
    assert [info["origin"] for info in infos] == ["coordinator", "native"]
    for info in infos:
        assert {k: v for k, v in info.items() if k.startswith("deny_override")} == {
            "deny_override": "1",
            **marks,
        }


def test_projection_names_the_coordinator_request_instance() -> None:
    # The id is the caller's and recurs; a client decides through the slot and
    # this instance, so a stale card cannot decide a later request under the id.
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [{**_record("req-7", key), "instance": "inst-7"}]

    info = slot.to_dict()["pending_approval_info"]

    assert info["origin"] == "coordinator"
    assert info["request_id"] == "req-7"
    assert info["request_instance"] == "inst-7"


def test_projection_without_coordinator_records_is_unchanged() -> None:
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: []

    payload = slot.to_dict()

    assert payload["pending_approval"] is False
    assert payload["pending_approval_info"] is None


def test_projection_preserves_only_the_selected_coordinator_purpose() -> None:
    slot = _ChatSlot("parent")
    first = {**_record("spawn:first", "parent"), "tool_purpose": "Check the release"}
    second = {**_record("spawn:second", "parent"), "tool_purpose": "Unrelated purpose"}
    slot._coordinator_approvals = lambda key: [first, second]
    info = slot.to_dict()["pending_approval_info"]
    assert info["request_id"] == "spawn:first"
    assert info["tool_purpose"] == "Check the release"


def test_projection_tolerates_an_unwired_slot() -> None:
    """A slot built outside DashboardState (tests, probes) has no callback."""
    slot = _ChatSlot("bare")

    payload = slot.to_dict()

    assert payload["pending_approval"] is False
    assert payload["pending_approval_info"] is None


@pytest.mark.parametrize("character,extra", [("x", -1), ("x", 0), ("x", 1), ("界", 0), ("界", 1)])
def test_projection_bounds_coordinator_purpose_without_splitting_text(character, extra):
    slot = _ChatSlot("parent")
    unit_bytes = len(character.encode("utf-8"))
    purpose = character * (_MAX_TOOL_PURPOSE // unit_bytes + extra)
    slot._coordinator_approvals = lambda key: [{**_record("request", key), "tool_purpose": purpose}]
    actual = slot.to_dict()["pending_approval_info"]["tool_purpose"]
    if len(purpose.encode("utf-8")) <= _MAX_TOOL_PURPOSE:
        assert actual == purpose
    else:
        prefix, sentinel = actual.split("\n", 1)
        assert len(prefix.encode("utf-8")) <= _MAX_TOOL_PURPOSE
        assert prefix == character * (_MAX_TOOL_PURPOSE // unit_bytes)
        assert sentinel == f"… [truncated at {_MAX_TOOL_PURPOSE:,} bytes]"


def test_projection_redacts_full_coordinator_purpose_before_the_display_cut(monkeypatch):
    from kiro_crew.dashboard import state as state_module

    secret = github_classic(seed=128)  # a ghp_ without a valid checksum is no token
    purpose = "x" * (_MAX_TOOL_PURPOSE - 13) + " " + secret + " tail" * 10
    original_redact = state_module._redact
    seen = []

    def redact(text):
        seen.append(text)
        return original_redact(text).replace("tail", "safe")

    monkeypatch.setattr(state_module, "_redact", redact)
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [{**_record("request", key), "tool_purpose": purpose}]
    actual = slot.to_dict()["pending_approval_info"]["tool_purpose"]
    assert purpose in seen
    assert "ghp_" not in actual
    assert "tail" not in actual
    assert actual.endswith(f"… [truncated at {_MAX_TOOL_PURPOSE:,} bytes]")


def test_projection_preserves_native_upstream_cap_and_one_intact_notice():
    raw = "x" * (_MAX_TOOL_PURPOSE - 51) + " " + github_classic(seed=129) + " tail" * 100
    purpose = _redact_tool_field(raw, limit=_MAX_TOOL_PURPOSE)
    slot = _ChatSlot("parent")
    loop = asyncio.new_event_loop()
    try:
        meta = json.dumps({"approval_id": "request", "tool_purpose": purpose})
        row = slot.append("permission", "shell", meta)
        slot.register_approval("request", loop.create_future(), row)
        actual = slot.to_dict()["pending_approval_info"]["tool_purpose"]
    finally:
        loop.close()
    assert actual == purpose
    assert "ghp_" not in actual
    assert actual.count("[truncated at") == 1
    assert actual.endswith(f"… [truncated at {_MAX_TOOL_PURPOSE:,} bytes]")


def test_non_spawn_coordinator_record_has_empty_tool_kind() -> None:
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [_record("req-7", key, tool="fs_write")]

    info = slot.to_dict()["pending_approval_info"]

    assert info["tool"] == "fs_write"
    assert info["tool_kind"] == ""
    assert info["request_id"] == "req-7"


def test_slot_registry_future_still_supplies_the_card_first() -> None:
    """The registry that owns a live future describes the card; the coordinator
    record is only the fallback for a slot whose own registry is empty."""
    slot = _ChatSlot("parent")
    meta = json.dumps({"tool_input": "ls", "tool_kind": "bash", "request_id": "r1"})
    row = slot.append("permission", "shell", meta)
    loop = asyncio.new_event_loop()
    try:
        slot.register_approval("r1", loop.create_future(), row)
        slot._coordinator_approvals = lambda key: [_record("r1", key)]

        info = slot.to_dict()["pending_approval_info"]
    finally:
        loop.close()

    assert info["request_id"] == "r1"
    assert info["origin"] == "native"
    assert info["request_mid"] == row_mid(row)
    assert info["tool"] == "shell"


@pytest.mark.parametrize("stale_kind", ["missing", "done", "idless", "malformed"])
def test_native_projection_selects_only_a_live_matching_permission_row(stale_kind):
    slot = _ChatSlot("parent")
    loop = asyncio.new_event_loop()
    try:
        live = slot.append("permission", "live tool", json.dumps({"approval_id": "live"}))
        slot.register_approval("live", loop.create_future(), live)
        if stale_kind == "done":
            slot._approval_futures["stale"] = loop.create_future()
            slot._approval_futures["stale"].set_result(True)
        slot.messages = [
            live,
            {
                "role": "permission",
                "content": "stale tool",
                "cls": json.dumps(
                    {}
                    if stale_kind == "idless"
                    else {"request_id": [] if stale_kind == "malformed" else "stale"}
                ),
            },
        ]
        info = slot.to_dict()["pending_approval_info"]
        assert info["request_id"] == "live"
        assert info["tool"] == "live tool"
        assert info["origin"] == "native"
        slot.messages = slot.messages[1:]
        assert slot.to_dict()["pending_approval_info"] is None
        assert slot.to_dict()["pending_approval"] is True
    finally:
        loop.close()


@pytest.mark.parametrize("replacement", ["registered", "unbound", "done", "missing"])
def test_native_projection_and_cleanup_are_bound_to_the_exact_future(replacement):
    slot = _ChatSlot("parent")
    loop = asyncio.new_event_loop()
    try:
        old_row = slot.append("permission", "Old", json.dumps({"request_id": "same"}))
        old = loop.create_future()
        slot.register_approval("same", old, old_row)
        current_row = slot.append("permission", "Current", json.dumps({"request_id": "same"}))
        current = loop.create_future()
        if replacement == "registered":
            slot.register_approval("same", current, current_row)
        else:
            slot._approval_futures["same"] = current
            if replacement == "done":
                current.set_result("rejected")
            elif replacement == "missing":
                slot._approval_futures.pop("same")
        # Replaying an old row last must not describe the replacement future.
        slot.messages.append(dict(old_row))
        info = slot.to_dict()["pending_approval_info"]
        if replacement == "registered":
            assert info["tool"] == "Current"
            assert info["request_mid"] == row_mid(current_row)
        else:
            assert info is None
        assert slot.unregister_approval("same", old) is False
        if replacement == "registered":
            assert slot.approval_instance("same") == row_mid(current_row)
            assert slot._approval_futures["same"] is current
            assert slot.unregister_approval("same", current) is True
            assert slot.approval_instance("same") is None
            assert not slot._approval_instances
        elif replacement != "missing":
            assert slot._approval_futures["same"] is current
    finally:
        loop.close()


def test_stale_permission_row_does_not_describe_a_coordinator_approval() -> None:
    """A coordinator approval writes no transcript row, so an old unresolved
    row (from a turn whose future is long gone) must not be mistaken for it."""
    slot = _ChatSlot("parent")
    stale = json.dumps({"tool_input": "rm -rf x", "tool_kind": "bash", "request_id": "old"})
    slot.messages.append({"role": "permission", "content": "shell", "cls": stale, "ts": "t1"})
    slot._coordinator_approvals = lambda key: [_record("spawn:a1", key)]

    info = slot.to_dict()["pending_approval_info"]

    assert info["request_id"] == "spawn:a1"
    assert info["tool"] == "spawn_run(t)"


def test_projection_reads_only_the_oldest_record() -> None:
    slot = _ChatSlot("parent")
    slot._coordinator_approvals = lambda key: [
        _record("spawn:first", key, tool="spawn_run(one)"),
        _record("spawn:second", key, tool="spawn_run(two)"),
    ]

    info = slot.to_dict()["pending_approval_info"]

    assert info["request_id"] == "spawn:first"


# State lookup: which records count for which slot.


def test_pending_coordinator_approvals_filters_by_slot_and_liveness(tmp_path) -> None:
    state = _make_state(tmp_path)
    loop = asyncio.new_event_loop()
    try:
        live = loop.create_future()
        done = loop.create_future()
        done.set_result(True)
        state._approval_futures.update({"live": live, "done": done, "other": loop.create_future()})
        state._pending_approvals.update(
            {
                "live": _record("live", "parent"),
                "done": _record("done", "parent"),
                "other": _record("other", "sibling"),
                "orphan": _record("orphan", "parent"),  # record without a future
                "unowned": _record("unowned", ""),
            }
        )

        assert [r["id"] for r in state.pending_coordinator_approvals("parent")] == ["live"]
        assert [r["id"] for r in state.pending_coordinator_approvals("sibling")] == ["other"]
        assert state.pending_coordinator_approvals("") == []
        assert state.pending_coordinator_approvals("nobody") == []
    finally:
        loop.close()


def test_state_created_slot_is_wired_to_the_lookup(tmp_path) -> None:
    state = _make_state(tmp_path)

    slot = state.get_or_create_slot("parent")

    assert slot._coordinator_approvals == state.pending_coordinator_approvals


# End to end through the coordinator: request, resolve, expire.


@pytest.mark.asyncio
async def test_spawn_approval_lights_only_the_owning_slot_and_clears_on_resolve(tmp_path):
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    sibling = state.get_or_create_slot("sibling")
    state.push_slots_update.reset_mock()  # slot creation pushes; count from here
    task = await _register(state, "spawn:a1", parent.key)

    lit = state.serialize_slot(parent)
    assert lit["pending_approval"] is True
    assert lit["pending_approval_info"]["request_id"] == "spawn:a1"
    assert state.serialize_slot(sibling)["pending_approval"] is False
    # Registration itself pushed the lane recompute -- the request edge.
    assert state.push_slots_update.call_count == 1

    assert state.resolve_state_approval("spawn:a1", True) is True
    # The future is decided: the lane clears even before the record is popped.
    assert state.serialize_slot(parent)["pending_approval"] is False
    assert await task is True
    assert "spawn:a1" not in state._pending_approvals
    # The resolve edge pushed too, after the record was retired.
    assert state.push_slots_update.call_count == 2
    assert state.serialize_slot(parent)["pending_approval_info"] is None


@pytest.mark.asyncio
async def test_expired_spawn_approval_clears_the_lane_and_pushes(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    monkeypatch.setattr(state, "_APPROVAL_TIMEOUT", 0.01)
    state.push_slots_update.reset_mock()

    result = await state.request_approval("spawn:a2", "subagent", "spawn_run(t)", slot=parent.key)

    assert result is False
    assert state.serialize_slot(parent)["pending_approval"] is False
    assert state.push_slots_update.call_count == 2


@pytest.mark.asyncio
async def test_expired_older_request_leaves_its_same_id_replacement_live(tmp_path, monkeypatch):
    """A recurring caller id leaves the replacement wait's record and lane alone.

    The earlier wait's exit removes only its own record and future, broadcasts nothing,
    and still audits its undecided end. Negative control: an unreplaced wait clears the
    lane on expiry. The earlier wait ends by cancellation, not a raced short timeout."""
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    monkeypatch.setattr(state, "_APPROVAL_TIMEOUT", 3600)
    resolved = []
    audited = []
    monkeypatch.setattr(state, "_audit_and_broadcast_approval", lambda *a, **k: resolved.append(a))
    monkeypatch.setattr(state, "_audit_approval", lambda *a, **k: audited.append(a))

    older = await _register(state, "same", parent.key)
    older_instance = state._pending_approvals["same"]["instance"]
    # _register returns once the id has a record, which the older wait's already
    # is; wait for the replacement to have written its own.
    replacement = await _register(state, "same", parent.key)
    await async_wait_until(
        lambda: state._pending_approvals["same"]["instance"] != older_instance,
        timeout=_WAIT_SECS,
        describe=lambda: "replacement never registered",
    )
    live = state._approval_futures["same"]
    state.push_slots_update.reset_mock()

    older.cancel()
    assert await asyncio.wait_for(older, _WAIT_SECS) is False
    assert state._approval_futures["same"] is live
    assert state._pending_approvals["same"]["instance"] != older_instance
    assert state.serialize_slot(parent)["pending_approval"] is True
    assert resolved == []
    assert audited == [(parent.key, "same", False, "superseded")]
    assert state.push_slots_update.call_count == 0

    assert state.resolve_state_approval("same", True) is True
    assert await asyncio.wait_for(replacement, _WAIT_SECS) is True
    assert "same" not in state._pending_approvals
    assert state.serialize_slot(parent)["pending_approval"] is False

    lone = await _register(state, "lone", parent.key)
    lone.cancel()
    assert await asyncio.wait_for(lone, _WAIT_SECS) is False
    assert "lone" not in state._approval_futures
    assert any(a[1] == "lone" for a in resolved)
    assert state.serialize_slot(parent)["pending_approval"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("slot_key", ["parent", ""])
async def test_a_same_id_takeover_names_its_own_instance_and_retires_nothing(tmp_path, slot_key):
    """A request that takes over a live request's id raises one ``approval``
    frame naming its own instance and broadcasts no resolution for the request
    it replaced. A card left on screen for the replaced request cannot decide
    the replacement: its press names the old instance and the server refuses
    it, which retires that card. Negative control: an id whose earlier request
    already ended broadcasts no resolution on reuse either."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent").key if slot_key else ""

    older = await _register(state, "same", slot)
    older_instance = state._pending_approvals["same"]["instance"]
    state.broadcast_ws.reset_mock()
    replacement = await _register(state, "same", slot)
    await async_wait_until(
        lambda: state._pending_approvals["same"]["instance"] != older_instance,
        describe=lambda: "replacement never registered",
    )
    new_instance = state._pending_approvals["same"]["instance"]

    # The shared-decision record the takeover writes is its own frame family;
    # only the approval frames are this test's concern.
    frames = [
        (c.args[0], c.args[1])
        for c in state.broadcast_ws.call_args_list
        if c.args[0].startswith("approval")
    ]
    assert [kind for kind, _ in frames] == ["approval"]
    assert frames[0][1]["instance"] == new_instance

    older.cancel()
    assert await asyncio.wait_for(older, _WAIT_SECS) is False
    assert [
        c.args[0] for c in state.broadcast_ws.call_args_list if c.args[0].startswith("approval")
    ] == ["approval"]
    assert state.resolve_state_approval("same", True) is True
    assert await asyncio.wait_for(replacement, _WAIT_SECS) is True

    state.broadcast_ws.reset_mock()
    reused = await _register(state, "same", slot)
    kinds = [c.args[0] for c in state.broadcast_ws.call_args_list]
    assert "approval_resolved" not in kinds
    reused.cancel()
    await asyncio.wait_for(reused, _WAIT_SECS)


@pytest.mark.asyncio
async def test_unowned_approval_lights_no_slot(tmp_path):
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    task = await _register(state, "req-bg", "")

    assert state.serialize_slot(parent)["pending_approval"] is False

    assert state.resolve_state_approval("req-bg", False) is True
    assert await task is False


@pytest.mark.asyncio
async def test_push_failure_never_breaks_the_approval(tmp_path):
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    state.push_slots_update = MagicMock(side_effect=RuntimeError("socket gone"))
    task = await _register(state, "spawn:a3", parent.key)

    assert state.serialize_slot(parent)["pending_approval"] is True
    assert ApprovalCoordinator.resolve_state(state, "spawn:a3", True) is True
    assert await task is True


@pytest.mark.asyncio
async def test_a_huge_coordinator_purpose_is_bounded_before_it_is_retained(tmp_path):
    from kiro_crew.dashboard.chat_utils import _MAX_TOOL_PURPOSE

    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent")
    task = asyncio.get_running_loop().create_task(
        state.request_approval(
            "big", "subagent", "shell", slot=parent.key, tool_purpose="p" * (4 * 1024 * 1024)
        )
    )
    await async_wait_until(
        lambda: "big" in state._pending_approvals,
        timeout=_WAIT_SECS,
        describe=lambda: "approval never registered",
    )
    retained = state._pending_approvals["big"]["tool_purpose"]
    assert len(retained.encode("utf-8")) <= _MAX_TOOL_PURPOSE + 200
    task.cancel()
    assert await asyncio.wait_for(task, _WAIT_SECS) is False
