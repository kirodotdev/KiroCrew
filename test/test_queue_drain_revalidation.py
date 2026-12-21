"""Drain-time re-validation of queued prompts.

Authorization is decided at ADMISSION — ``authorize_target`` for
``session_send``, the authenticated composer for a human typing into a busy
session — but a busy target QUEUES the prompt and delivers it later, and the
containment those decisions rest on can change in between: a target authorized
while unlinked can gain a channel or mirror link before its queue drains.

These tests pin the three-part fix end to end: producers stamp the
admission-time containment on the queue entry (``containment_meta``), the drain
re-asserts the same constraints and drops what stops qualifying, and a drop
is loud (queue card retracted, visible transcript notice, SEL record) — never a
silent vanish. They also pin the two designed non-drops: a constraint already
held at admission is not a change (channel-born sessions keep draining), and
structural orchestration entries are the runner's own machinery, exempt.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import textwrap
import threading
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew import session_map_store
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import (
    CRON_NOTIFICATION_KIND,
    SUBAGENT_COMPLETION_KIND,
    SYNTHETIC_RECOVERY_KIND,
    slot_history_key,
)
from kiro_crew.session_map import SessionMap


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    """Run in the shipped (enabled) session-control state without reading config."""
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


@pytest.fixture(autouse=True)
def _inline_audit(monkeypatch):
    """Route SEL writes inline to a mock: assertable, and no executor thread
    outlives the test."""
    fake = MagicMock()
    monkeypatch.setattr(sc, "sel", lambda: fake)
    monkeypatch.setattr(sc, "_sel_off_loop", lambda write, what: write())
    return fake


def _busy(slot):
    """``running`` is derived (``task is not None and not task.done()``)."""
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    return slot


def _link(slot):
    slot.linked_session_key = "C0LINKED|1700000000.000100"
    return slot


async def _never_runs(state, slot, prompt):  # pragma: no cover - queued, not run
    raise AssertionError("a queued prompt must not start a turn at enqueue")


def _snapshot_of(entry):
    return entry.get("meta", {}).get(sc.QUEUED_CONTAINMENT_META_KEY)


# ── Producers stamp the admission-time snapshot ──────────────────────────────


def test_human_typed_enqueue_stamps_admission_snapshot(tmp_path):
    """The composer path: ``enqueue_or_run_prompt`` on a busy slot records the
    constraints that held at admission on the entry it queues."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))

    started = slot.enqueue_or_run_prompt("hello there", _never_runs, state)

    assert started is False
    snap = _snapshot_of(slot._queue[0])
    assert snap == {
        "linked": False,
        "mirrored": False,
        "mirror_identity": "",
        "ephemeral": False,
        "app": False,
        "unattended": False,
        "workspace": "default",
    }


def test_session_send_enqueue_stamps_admission_snapshot(tmp_path):
    """The ``session_send`` path shares the same seam and the same stamp."""
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = _busy(state.get_or_create_slot("chat-2"))

    out = asyncio.run(
        sc.send_to_target(
            state,
            caller_session_key=slot_history_key(caller),
            target="chat-2",
            message="queued message",
        )
    )

    assert out["started"] is False
    snap = _snapshot_of(target._queue[0])
    assert snap is not None
    assert not any(v for k, v in snap.items() if k != "workspace")
    assert isinstance(snap["workspace"], str) and snap["workspace"]


def test_channel_born_enqueue_records_linked_true(tmp_path):
    """A slot that is ALREADY channel-linked at admission records that fact, so
    its own channel's queued messages keep draining (designed behaviour)."""
    state = _make_state(tmp_path)
    slot = _busy(_link(state.get_or_create_slot("chat-1")))

    slot.queue_append("from the thread", meta=sc.containment_meta(state, slot))

    assert _snapshot_of(slot._queue[0])["linked"] is True


def test_requeued_steer_is_stamped(tmp_path):
    """A steer degraded to a queue card is plain user speech re-entering the queue,
    and it is stamped with the containment its SEND was admitted under.

    The stamp comes from the caller, not from reading the slot here: this requeue
    runs in the turn's teardown, past the steer RPC's suspension, so a slot read
    would fold a mirror linked during that suspension into the entry's own baseline
    and the drain would then read the widened audience as one the authorization saw.
    """
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._pending_steers = ["steer me"]
    slot._steer_admissions["steer me"] = sc.containment_meta(state, slot)

    cr._requeue_unconsumed_steers(state, slot)

    assert _snapshot_of(slot._queue[0]) is not None


# ── The drain drops what stops qualifying, loudly ─────────────────────────


def test_linked_after_enqueue_drops_with_visible_notice(tmp_path, _inline_audit):
    """The issue's core scenario: authorized while unlinked, linked before the
    drain. The entry is dropped, the transcript says why, and the SEL records it."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)

    _link(slot)
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "linked to a channel" in notices[-1]["content"]
    assert "dropped" in notices[-1]["content"].lower()
    call = _inline_audit.log_tool_invocation.call_args
    assert call.kwargs["outcome"] == "denied"
    assert "linked" in call.kwargs["metadata"]["newly_held"]


def test_mirror_added_after_enqueue_drops(tmp_path):
    """The other mechanism the issue names: an OUTBOUND mirror link appearing
    between enqueue and drain (the ``_has_channel_mirror`` gap)."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)

    state.sessions.set_mirror_link(slot_history_key(slot), "C0MIRROR", "1700000000.000200")
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "outbound channel mirror" in notices[-1]["content"]


def test_mirror_retargeted_while_queued_drops(tmp_path, _inline_audit):
    """A mirror RETARGETED between enqueue and drain (A -> B) keeps the boolean
    true at both ends while substituting the audience — the identity comparison
    must catch what the boolean cannot. Directive provenance does not exempt it:
    the message's author does not control mirror links."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    state.sessions.set_mirror_link(slot_history_key(slot), "C0AUDIENCE_A", "1700000000.000400")
    slot.enqueue_or_run_prompt("meant for audience A", _never_runs, state)
    slot._queue[0]["_directive_user_origin"] = True

    state.sessions.set_mirror_link(slot_history_key(slot), "C0AUDIENCE_B", "1700000000.000500")
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "retargeted" in notices[-1]["content"]
    call = _inline_audit.log_tool_invocation.call_args
    assert call.kwargs["outcome"] == "denied"
    assert "mirror_retarget" in call.kwargs["metadata"]["newly_held"]


def test_mirror_unchanged_identity_still_drains(tmp_path):
    """The identity comparison must not turn an UNCHANGED admitted mirror into a
    drop: a session mirrored to the same channel at both ends keeps its queue."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    state.sessions.set_mirror_link(slot_history_key(slot), "C0AUDIENCE_A", "1700000000.000400")
    slot.enqueue_or_run_prompt("same audience", _never_runs, state)

    cr._drop_stale_admissions(state, slot)

    assert [q["content"] for q in slot._queue] == ["same audience"]


def test_mirror_unlinked_while_queued_is_a_narrowing_and_drains(tmp_path, _inline_audit):
    """A mirror that goes AWAY while the entry waits is a narrowing, not a
    retarget: every room the delivery can now reach was admitted. The composed
    identity (mirror row + Slack thread) must not turn the thread's unlink into a
    ``mirror_retarget`` drop of a delivery whose audience only shrank -- while a
    rebind to a DIFFERENT thread is a room the admission never saw and drops."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    key = slot_history_key(slot)
    state.sessions.set_mirror_link(key, "C0AUDIENCE_A", "1700000000.000400")
    state.sessions.set_slack_link(key, "1700000000.000700", "C0OPSROOM")
    slot.enqueue_or_run_prompt("meant for both rooms", _never_runs, state)
    assert _snapshot_of(slot._queue[0])["mirror_identity"] == (
        "slack:C0AUDIENCE_A:1700000000.000400|slack:C0OPSROOM:1700000000.000700"
    )

    assert state.sessions.clear_slack_link(key) is True
    cr._drop_stale_admissions(state, slot)

    assert [q["content"] for q in slot._queue] == ["meant for both rooms"]
    assert [m for m in slot.messages if m.get("role") == "notice"] == []
    assert _inline_audit.log_tool_invocation.call_count == 0

    state.sessions.set_slack_link(key, "1700000000.000800", "C0OPSROOM")
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "retargeted" in notices[-1]["content"]
    assert (
        "mirror_retarget"
        in _inline_audit.log_tool_invocation.call_args.kwargs["metadata"]["newly_held"]
    )


def test_admission_and_drain_do_not_wait_for_a_held_session_map_lock(tmp_path):
    """The mirror probe reads the session map without its lock.

    Another thread holding the map's lock (a worker-thread save writing the file, a
    batch) must not stall the stamps and the drain's rechecks of a chat it is not
    touching: on the gateway that wait is the event loop's. The probe still reads the
    real binding: the entry stamps it, and the unchanged mirror keeps the queued
    entry and the waiting note.
    """
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-2"))
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        state.sessions = SessionMap()
    state.sessions.set_slack_link(slot_history_key(slot), "1700000000.000900", "C0MIRROR")
    held, release = threading.Event(), threading.Event()
    let_go: list[bool] = []

    def hold_the_lock() -> None:
        with session_map_store._MAP_LOCK:
            held.set()
            # False when the ceiling ran out: the holder let go before the test did.
            let_go.append(release.wait(timeout=60))

    holder = threading.Thread(target=hold_the_lock)
    holder.start()
    try:
        assert held.wait(timeout=60)
        slot.enqueue_or_run_prompt("queued while the map is busy", _never_runs, state)
        note = {"source": "note", "content": "the build is green"}
        note["admission"] = sc.containment_meta(state, slot)
        slot._pending_context.append(note)
        cr._drop_stale_admissions(state, slot)
        cr.drop_session_notes_out_of_reach(state, slot)
        # Still held: nothing above waited for the holder to let go.
        still_held = holder.is_alive()
    finally:
        release.set()
        holder.join(timeout=60)

    assert still_held, "a stamp or a drain recheck waited for the session map lock"
    assert let_go == [True], "the holder's ceiling ran out before the test released it"
    assert [q["content"] for q in slot._queue] == ["queued while the map is busy"]
    assert _snapshot_of(slot._queue[0])["mirror_identity"] == "slack:C0MIRROR:1700000000.000900"
    assert slot._pending_context == [note]


def test_unchanged_containment_drains(tmp_path):
    """No containment change, no drop — including a constraint that already
    held at admission (a channel-born session keeps its queue)."""
    state = _make_state(tmp_path)
    plain = _busy(state.get_or_create_slot("chat-1"))
    plain.enqueue_or_run_prompt("still fine", _never_runs, state)
    born_linked = _busy(_link(state.get_or_create_slot("chat-2")))
    born_linked.queue_append("thread msg", meta=sc.containment_meta(state, born_linked))

    cr._drop_stale_admissions(state, plain)
    cr._drop_stale_admissions(state, born_linked)

    assert [q["content"] for q in plain._queue] == ["still fine"]
    assert [q["content"] for q in born_linked._queue] == ["thread msg"]


def test_unmarked_legacy_entry_fails_closed(tmp_path):
    """An entry with no snapshot is checked against the FULL current-constraint
    set: an untagged producer can never ride a queued prompt past a boundary
    the tagged paths respect."""
    state = _make_state(tmp_path)
    slot = _link(state.get_or_create_slot("chat-1"))
    slot._queue = [{"id": "legacy1", "content": "hi"}]

    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []


def test_unmarked_entry_in_unconstrained_slot_survives(tmp_path):
    """Fail-closed is about constraints that HOLD: with none holding, an
    unmarked entry drains exactly as before this change."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._queue = [{"id": "legacy1", "content": "hi"}]

    cr._drop_stale_admissions(state, slot)

    assert [q["content"] for q in slot._queue] == ["hi"]


def test_unsent_restored_cards_wait_and_a_sent_one_is_judged(tmp_path):
    """A restored card carries no snapshot (the restore strips it) and no drain
    runs it, so the sweep leaves it for the user. The card the user sends, named
    or marked chosen, is judged like any unmarked entry and fails closed."""
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
    )

    state = _make_state(tmp_path)
    slot = _link(state.get_or_create_slot("chat-1"))
    slot._queue = [
        {"id": "r1", "content": "old one", RESTORED_QUEUE_KEY: True},
        {"id": "r2", "content": "old two", RESTORED_QUEUE_KEY: True},
    ]

    cr._drop_stale_admissions(state, slot)
    assert [q["id"] for q in slot._queue] == ["r1", "r2"]

    cr._drop_stale_admissions(state, slot, selected_id="r2")
    assert [q["id"] for q in slot._queue] == ["r1"]

    slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
    cr._drop_stale_admissions(state, slot)
    assert slot._queue == []


def test_cron_and_subagent_entries_are_exempt(tmp_path):
    """Cron notifications and sub-agent completions are minted fresh by trusted
    internal producers for THIS slot's own turn lifecycle — channel-born
    sessions receive them by design, so the sweep must not touch them even
    unmarked."""
    state = _make_state(tmp_path)
    slot = _link(state.get_or_create_slot("chat-1"))
    slot.queue_append("[cron] tick", kind=CRON_NOTIFICATION_KIND)
    slot.queue_append("[Subagent completion event] done", kind=SUBAGENT_COMPLETION_KIND)

    cr._drop_stale_admissions(state, slot)

    assert len(slot._queue) == 2


def test_unmarked_recovery_entry_fails_closed(tmp_path):
    """A synthetic-recovery entry replays externally admitted content verbatim
    under a fresh queue id, so it is NOT exempt: unmarked, it is checked
    against the full boolean constraint set like any untagged producer — the
    retry window must not ride past a link the original admission never saw."""
    state = _make_state(tmp_path)
    slot = _link(state.get_or_create_slot("chat-1"))
    slot.queue_append("continue", kind=SYNTHETIC_RECOVERY_KIND)

    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []


def test_stamped_recovery_entry_follows_its_admission(tmp_path):
    """A recovery requeue stamps admission context at requeue time: linked
    recorded True keeps draining (channel-born recovery machinery survives),
    while a link appearing AFTER the requeue drops the retry."""
    state = _make_state(tmp_path)
    born_linked = _link(state.get_or_create_slot("chat-1"))
    born_linked.queue_append(
        "continue",
        kind=SYNTHETIC_RECOVERY_KIND,
        meta=sc.containment_meta(state, born_linked),
    )
    cr._drop_stale_admissions(state, born_linked)
    assert [q["content"] for q in born_linked._queue] == ["continue"]

    plain = state.get_or_create_slot("chat-2")
    plain.queue_append(
        "replayed send prompt",
        kind=SYNTHETIC_RECOVERY_KIND,
        meta=sc.containment_meta(state, plain),
    )
    _link(plain)
    cr._drop_stale_admissions(state, plain)
    assert plain._queue == []


# ── Helper semantics ─────────────────────────────────────────────────────────


def test_snapshot_probe_failure_directions(tmp_path):
    """The mirror probe fails closed in BOTH directions: at enqueue an
    unreadable link records not-mirrored (least-authorized admission, so the
    drain re-validates), at drain it reads as mirrored (refuse delivery) and
    carries the ``mirror_unverified`` marker so the notice can say the state
    could not be verified instead of asserting a mirror appeared."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    state.sessions.get_mirror_link = MagicMock(side_effect=RuntimeError("store down"))

    at_enqueue = sc.containment_snapshot(state, slot, on_probe_failure=False)
    at_drain = sc.containment_snapshot(state, slot, on_probe_failure=True)

    assert at_enqueue["mirrored"] is False
    assert "mirror_unverified" not in at_enqueue
    assert at_drain["mirrored"] is True
    assert at_drain["mirror_unverified"] is True
    # The marker is wording/telemetry, never a constraint to compare.
    assert "mirror_unverified" not in sc.newly_held_constraints(
        at_drain, {sc.QUEUED_CONTAINMENT_META_KEY: dict(at_drain)}
    )
    # An unverifiable drain-side probe fails closed EVEN for an entry admitted
    # under a mirror: the audience may have been retargeted since admission and
    # there is no identity to compare, so "mirrored at both ends" is not
    # positive authorization.
    assert "mirrored" in sc.newly_held_constraints(
        at_drain,
        {sc.QUEUED_CONTAINMENT_META_KEY: {"mirrored": True, "mirror_identity": "slack:C0A:1"}},
    )


def test_admitted_mirrored_entry_drops_on_drain_probe_failure(tmp_path):
    """End to end: a session mirrored at admission whose store stops answering
    by drain time REFUSES delivery — an unverifiable mirror state may hide a
    retarget, and `authorize_target`'s posture is refuse-not-open. The notice
    says the state could not be verified."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    state.sessions.set_mirror_link(slot_history_key(slot), "C0AUDIENCE_A", "1700000000.000600")
    slot.enqueue_or_run_prompt("admitted under mirror A", _never_runs, state)

    state.sessions.get_mirror_link = MagicMock(side_effect=RuntimeError("store down"))
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "could not be verified" in notices[-1]["content"]


def test_malformed_snapshot_fails_closed():
    """Queue meta is untrusted plumbing: any shape other than a dict snapshot
    degrades to the all-False baseline."""
    now = {"linked": True, "mirrored": False}
    assert sc.newly_held_constraints(now, None) == ["linked"]
    assert sc.newly_held_constraints(now, {"other": 1}) == ["linked"]
    assert sc.newly_held_constraints(now, {sc.QUEUED_CONTAINMENT_META_KEY: "junk"}) == ["linked"]
    assert sc.newly_held_constraints(now, {sc.QUEUED_CONTAINMENT_META_KEY: {"linked": True}}) == []


def test_workspace_change_invalidates_admission(tmp_path):
    """`authorize_target`'s sixth refusal is `workspace_mismatch`, and
    `slot.workspace` is mutable while a queue waits (the agent-switch endpoint
    re-derives it): a prompt admitted under workspace A must not run with
    workspace B's memory, lessons and project context."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.workspace = "team-a"
    slot.enqueue_or_run_prompt("workspace-a prompt", _never_runs, state)

    slot.workspace = "team-b"
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "different workspace" in notices[-1]["content"]


def test_workspace_not_compared_for_unmarked_entries(tmp_path):
    """An unmarked entry has no least-authorized workspace to assume, so its
    fail-closed floor stays the boolean set — it drains in any workspace when
    no boolean constraint holds."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.workspace = "team-b"
    slot._queue = [{"id": "legacy1", "content": "hi"}]

    cr._drop_stale_admissions(state, slot)

    assert [q["content"] for q in slot._queue] == ["hi"]


def test_directive_user_origin_exempts_linked_only(tmp_path):
    """A human linking their OWN busy session must not destroy the messages
    they already typed (`api_chat` applies no linked refusal to composer
    input) — but the exemption covers ONLY the link: a NEW outbound mirror
    (which the message's author does not control) and a workspace change both
    still drop a directive entry."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.workspace = "team-a"
    slot.queue_append(
        "typed by the owner",
        meta=sc.containment_meta(state, slot),
        directive_user_origin=True,
    )

    _link(slot)
    cr._drop_stale_admissions(state, slot)
    assert [q["content"] for q in slot._queue] == ["typed by the owner"]

    state.sessions.set_mirror_link(slot_history_key(slot), "C0MIRROR", "1700000000.000300")
    cr._drop_stale_admissions(state, slot)
    assert slot._queue == []

    slot2 = _busy(state.get_or_create_slot("chat-2"))
    slot2.workspace = "team-a"
    slot2.queue_append(
        "typed by the owner",
        meta=sc.containment_meta(state, slot2),
        directive_user_origin=True,
    )
    slot2.workspace = "team-b"
    cr._drop_stale_admissions(state, slot2)
    assert slot2._queue == []


def test_drop_retracts_the_queue_card_unconditionally(tmp_path):
    """The frontend's queue card comes from the producer's queue_push, not a
    transcript placeholder row, so the retraction broadcast must not be gated
    on a placeholder existing."""
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)
    qid = slot._queue[0]["id"]

    _link(slot)
    cr._drop_stale_admissions(state, slot)

    pops = [c for c in state.broadcast_ws.call_args_list if c.args and c.args[0] == "queue_pop"]
    assert pops and pops[-1].args[1]["queue_id"] == qid


def test_probe_failure_drop_says_unverified_not_gained(tmp_path):
    """When the drain-side mirror probe fails, the refusal stands (fail closed)
    but the notice must describe an unverifiable state, not assert a mirror
    appeared."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)

    state.sessions.get_mirror_link = MagicMock(side_effect=RuntimeError("store down"))
    cr._drop_stale_admissions(state, slot)

    assert slot._queue == []
    notices = [m for m in slot.messages if m.get("role") == "notice"]
    assert notices and "could not be verified" in notices[-1]["content"]
    assert "gained an outbound channel mirror" not in notices[-1]["content"]


def test_drop_audit_uses_the_effective_session_key(tmp_path, _inline_audit):
    """A linked slot's turns run under `linked_session_key`; filing the drop
    under the slot key would hide exactly the drops this feature records."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)

    _link(slot)
    cr._drop_stale_admissions(state, slot)

    call = _inline_audit.log_tool_invocation.call_args
    assert call.kwargs["session_key"] == effective_session_key(slot)
    assert call.kwargs["metadata"]["target"] == slot.key


@pytest.mark.asyncio
async def test_consumed_entry_emits_an_allowed_audit(tmp_path, monkeypatch, _inline_audit):
    """The ALLOW side of the drain's permission decision is audited too,
    matching `authorize_target`'s convention: an entry that passes
    re-validation and becomes a turn leaves an `allowed` SEL row naming its
    queue id — emitted at consumption, so waiting across sweeps does not
    multiply rows."""
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("still fine", _never_runs, state)
    qid = slot._queue[0]["id"]
    slot.task = None

    async def _stub_run_chat(_state, _slot, _prompt, **_kwargs):
        return None

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)

    assert await cr._start_next_queued_turn(state, slot) is True

    allowed = [
        c
        for c in _inline_audit.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "allowed"
        and c.kwargs.get("tool_name") == "queue_drain_revalidation"
    ]
    assert allowed and qid in allowed[-1].kwargs["metadata"]["queue_ids"]


@pytest.mark.asyncio
async def test_channel_provenance_reaches_the_drained_turn(tmp_path, monkeypatch, _inline_audit):
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.queue_append(
        "watch the pull request",
        meta=sc.containment_meta(state, slot),
        directive_user_origin=True,
        directive_channel_origin=True,
    )
    slot.task = None
    captured: dict[str, object] = {}

    def _stub_run_chat(_state, _slot, _prompt, **kwargs):
        captured.update(kwargs)

        async def _done():
            return None

        return _done()

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)

    assert await cr._start_next_queued_turn(state, slot) is True
    assert captured["_directive_user_origin"] is True
    assert captured["_directive_channel_origin"] is True


@pytest.mark.asyncio
async def test_mixed_origin_merge_keeps_channel_provenance(tmp_path, monkeypatch, _inline_audit):
    """Any channel entry makes the merged turn channel-authorized.

    Changing the origin reduction back to ``all`` would let an adjacent dashboard
    entry erase the channel boundary for the whole model turn.
    """
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    admission = sc.containment_meta(state, slot)
    slot.queue_append(
        "from the linked channel",
        meta=admission,
        directive_user_origin=True,
        directive_channel_origin=True,
    )
    slot.queue_append(
        "from the dashboard",
        meta=admission,
        directive_user_origin=True,
    )
    slot.task = None
    config = MagicMock()
    config.dashboard.merge_queued_messages = True
    captured: dict[str, object] = {}

    def _stub_run_chat(_state, _slot, _prompt, **kwargs):
        captured.update(kwargs)

        async def _done():
            return None

        return _done()

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(cr.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)

    assert await cr._start_next_queued_turn(state, slot) is True
    assert captured["_directive_channel_origin"] is True


def test_requeued_steer_in_a_plain_slot_carries_human_provenance(tmp_path):
    """A COMPOSER steer keeps the audience exemption: its author typed into this
    session's own surface, so linking the session is that owner's deliberate act.

    Provenance is now reported by the steer's caller rather than derived from the
    slot. It was derivable while ``steer_into_running_turn`` had exactly one caller
    (the api_chat composer branch); ``session_send``'s steer is a second caller with
    no such author, so the flag has to say which one produced the text. The composer
    records ``True`` -- ``user_origin`` defaults to it -- which is what this asserts.
    """
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._pending_steers = ["steer me"]
    slot._steer_user_origin["steer me"] = True

    cr._requeue_unconsumed_steers(state, slot)

    assert slot._queue[0].get("_directive_user_origin") is True


def test_a_requeued_steer_with_no_recorded_provenance_fails_closed(tmp_path):
    """An unrecorded steer is not treated as the session owner's.

    The exemption is the one thing a peer must not inherit, so the absent case has
    to fall on the unexempted side: the entry faces the LINKED drop like any other
    queued prompt rather than riding past it on an assumption nobody made.
    """
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._pending_steers = ["no provenance recorded"]

    cr._requeue_unconsumed_steers(state, slot)

    assert slot._queue[0].get("_directive_user_origin") is not True


# ── The full drain path ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_drain_drops_stale_entry_and_starts_nothing(tmp_path, monkeypatch):
    """Through ``_start_next_queued_turn``: a stale entry is dropped before the
    dequeue ever sees it, and no turn is spawned for it."""
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("exfil me", _never_runs, state)
    slot.task = None  # the turn ended; the tail-drain runs
    _link(slot)

    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - must not be reached
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)
    started = await cr._start_next_queued_turn(state, slot)

    assert started is False
    assert not spawned.called
    assert slot._queue == []
    assert any(m.get("role") == "notice" for m in slot.messages)


@pytest.mark.asyncio
async def test_drain_strips_snapshot_from_the_persisted_row(tmp_path, monkeypatch):
    """A surviving entry's snapshot is queue plumbing, consumed at the drain —
    it must not ride into the transcript row's persisted meta."""
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("still fine", _never_runs, state)
    slot.task = None

    async def _stub_run_chat(_state, _slot, _prompt, **_kwargs):
        return None

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)

    started = await cr._start_next_queued_turn(state, slot)

    assert started is True
    user_rows = [m for m in slot.messages if m.get("role") == "user"]
    assert user_rows, "the drained entry must land as a user row"
    row_meta = user_rows[-1].get("meta") or {}
    assert sc.QUEUED_CONTAINMENT_META_KEY not in row_meta


def _restored_cards():
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    return [
        {"id": "r1", "content": "accepted parked send", RESTORED_QUEUE_KEY: True},
        {"id": "r2", "content": "waiting card", RESTORED_QUEUE_KEY: True},
    ]


@pytest.mark.asyncio
async def test_restored_parked_send_on_linked_slot_is_dropped_not_dispatched(tmp_path, monkeypatch):
    """The restore drain picks an accepted parked send AFTER the opening sweep,
    which left the unsent restored cards unjudged. The picked card has no
    snapshot, so on a slot that is now linked it fails closed: dropped, never
    dispatched. The card the drain did not pick keeps waiting for the user."""
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _link(state.get_or_create_slot("chat-1"))
    slot._queue = _restored_cards()

    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - must not be reached
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)
    previous = cr._RESTORED_DRAIN_IDS.get()
    cr._RESTORED_DRAIN_IDS.set({slot.key: frozenset({"r1"})})
    try:
        started = await cr._start_next_queued_turn(state, slot)
    finally:
        cr._RESTORED_DRAIN_IDS.set(previous)

    assert started is False
    assert not spawned.called
    assert [q["id"] for q in slot._queue] == ["r2"]


@pytest.mark.asyncio
async def test_restored_parked_send_on_unconstrained_slot_still_runs(tmp_path, monkeypatch):
    """The same accepted parked send on a slot with no containment constraint
    passes the check and runs; the unpicked restored card stays queued."""
    state = _make_state(tmp_path)
    state.subagents = None
    slot = state.get_or_create_slot("chat-1")
    slot._queue = _restored_cards()

    async def _stub_run_chat(_state, _slot, _prompt, **_kwargs):
        return None

    def _fake_spawn(_state, _slot, coro):
        coro.close()
        task = MagicMock()
        task.done.return_value = True
        return task

    monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
    monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)
    previous = cr._RESTORED_DRAIN_IDS.get()
    cr._RESTORED_DRAIN_IDS.set({slot.key: frozenset({"r1"})})
    try:
        started = await cr._start_next_queued_turn(state, slot)
    finally:
        cr._RESTORED_DRAIN_IDS.set(previous)

    assert started is True
    assert [q["id"] for q in slot._queue] == ["r2"]
    user_rows = [m for m in slot.messages if m.get("role") == "user"]
    assert user_rows and "accepted parked send" in user_rows[-1]["content"]


def test_a_restored_entry_loses_its_composer_send_mark():
    """The act-now mark lets an entry drain past the sub-agent hold, so the
    reader drops it with the other authority-bearing keys."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        COMPOSER_SEND_META,
        releases_past_subagent_hold,
    )
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    saved = [{"id": "s1", "content": "act now", "meta": {COMPOSER_SEND_META: True, "sendId": "x"}}]
    (restored,) = sanitize_restored_queue(json.loads(json.dumps(saved)))

    assert COMPOSER_SEND_META not in restored["meta"]
    assert restored["meta"]["sendId"] == "x"
    assert not releases_past_subagent_hold(restored)


@pytest.mark.asyncio
async def test_a_restored_steer_under_the_subagent_hold_is_not_dispatched(tmp_path, monkeypatch):
    """A saved act-now steer, restored onto a slot that is now linked while a
    sub-agent hold is active, must not drain through the hold's system path:
    that path runs no containment sweep. It waits as an ordinary card."""
    from kiro_crew.dashboard.chat_utils_injected_rows import COMPOSER_SEND_META
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    state = _make_state(tmp_path)
    state.subagents = None
    slot = _link(state.get_or_create_slot("chat-1"))
    saved = [{"id": "s1", "content": "act now", "meta": {COMPOSER_SEND_META: True}}]
    slot._queue[:] = sanitize_restored_queue(json.loads(json.dumps(saved)))
    slot._subagent_deliveries_inflight = 1

    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - must not be reached
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)
    started = await cr._start_next_queued_turn(state, slot)

    assert started is False
    assert not spawned.called
    assert [q["id"] for q in slot._queue] == ["s1"]


def test_the_subagent_hold_path_never_drains_an_unchosen_restored_card():
    """Even a restored card still wearing the act-now mark (built here directly,
    so the reader's strip does not apply) stays queued on the hold's system path;
    an in-process steer behind it still drains."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        COMPOSER_SEND_META,
        _dequeue_next_system_message,
    )
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    restored = {
        "id": "r1",
        "content": "restored steer",
        "kind": "",
        RESTORED_QUEUE_KEY: True,
        "meta": {COMPOSER_SEND_META: True},
    }
    live = {"id": "l1", "content": "live steer", "kind": "", "meta": {COMPOSER_SEND_META: True}}
    slot = MagicMock()
    slot._queue = [restored, live]
    slot.queue_pop = slot._queue.pop

    content, consumed = _dequeue_next_system_message(slot)

    assert content == "live steer"
    assert [c["id"] for c in consumed] == ["l1"]
    assert [q["id"] for q in slot._queue] == ["r1"]


@pytest.mark.asyncio
async def test_a_card_chosen_during_the_drains_await_is_judged_before_it_runs(
    tmp_path, monkeypatch
):
    """The drain waits in the Shared Crew cancelled-parked check while an unsent
    restored card is queued. A "run this next" click marks the card chosen
    during that wait. On a slot that is now linked the card is judged after
    the wait, so it is dropped, not dispatched."""
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
    )
    from kiro_crew.shared_crew import admission_gate

    entered, release = asyncio.Event(), asyncio.Event()

    class _ParkedCheckThatWaits:
        enabled = True

        async def _cancelled_parked(self, work_ids):
            entered.set()
            await release.wait()
            return None

    monkeypatch.setattr(admission_gate, "installed_service", lambda: _ParkedCheckThatWaits())
    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - must not be reached
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _link(state.get_or_create_slot("chat-1"))
    slot._queue[:] = [
        {
            "id": "X",
            "content": "restored card",
            "kind": "",
            RESTORED_QUEUE_KEY: True,
            "meta": {"sharedCrewWork": "w-1"},
        }
    ]

    drain = asyncio.create_task(cr._start_next_queued_turn(state, slot))
    await asyncio.wait_for(entered.wait(), timeout=30)
    # What the interrupt route does after its body read: promote, mark chosen.
    assert slot.queue_promote_by_id("X")
    slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
    release.set()
    started = await asyncio.wait_for(drain, timeout=30)

    assert started is False
    assert not spawned.called
    assert [q["id"] for q in slot._queue] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [True, False], ids=["named-card", "queue-head"])
async def test_a_slot_linked_during_the_drains_await_is_judged_before_the_pop(
    tmp_path, monkeypatch, named
):
    """A card admitted while the slot was unlinked waits through the drain's
    Shared Crew cancelled-parked check, and the slot is linked during that
    wait. The card is judged after the wait, before it is popped: dropped, not
    dispatched, whether a card's send named it or it was next."""
    from kiro_crew.shared_crew import admission_gate

    entered, release = asyncio.Event(), asyncio.Event()

    class _ParkedCheckThatWaits:
        enabled = True

        async def _cancelled_parked(self, work_ids):
            entered.set()
            await release.wait()
            return None

    monkeypatch.setattr(admission_gate, "installed_service", lambda: _ParkedCheckThatWaits())
    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - must not be reached
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)
    state = _make_state(tmp_path)
    state.subagents = None
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot.enqueue_or_run_prompt("queued while unlinked", _never_runs, state)
    slot.task = None
    (entry,) = slot._queue
    entry["meta"]["sharedCrewWork"] = "w-1"

    drain = asyncio.create_task(
        cr._start_next_queued_turn(state, slot, required_queue_id=entry["id"] if named else None)
    )
    await asyncio.wait_for(entered.wait(), timeout=30)
    _link(slot)
    release.set()
    started = await asyncio.wait_for(drain, timeout=30)

    assert started is False
    assert not spawned.called
    assert slot._queue == []


# ── Constraint-set parity with authorize_target ──────────────────────
#
# The constraint set now has two hand-maintained spellings: `authorize_target`
# refuses admission inline, and `containment_snapshot` re-derives the same
# predicates so the drain can re-assert them. Drift between them fails OPEN --
# a refusal added to `authorize_target` alone is enforced at enqueue and NOT at
# delivery, silently reopening the enqueue->drain window this file exists to
# close, with nothing red. These tests make that divergence fail CI instead.
#
# ADDING A REFUSAL TO `authorize_target`? Classify it in exactly one of the two
# tables below. Either it is a per-slot containment constraint -- then it needs
# a `containment_snapshot` key, or the drain cannot re-check it -- or it is not,
# and it belongs in `_NON_CONTAINMENT_REFUSALS` with a reason.

# Target-side containment refusals, mapped to the snapshot key that re-asserts
# each one at drain time. `workspace_mismatch` is the sixth (see
# `test_workspace_change_invalidates_admission`); it is an identity rather than
# a boolean, but it is still a constraint the drain compares.
_TARGET_CONTAINMENT_REFUSALS = {
    "linked_session_target": "linked",
    "mirrored_target": "mirrored",
    "ephemeral_target": "ephemeral",
    "app_scoped_target": "app",
    "unattended_target": "unattended",
    "workspace_mismatch": "workspace",
}

_NON_CONTAINMENT_REFUSALS = {
    # Caller-side: a property of who is asking, not of the target slot. The
    # drain has nothing to re-validate -- by then the caller's turn is over.
    "caller_unidentified",
    "unattended_caller",
    "app_scoped_caller",
    "ephemeral_caller",
    "linked_session_caller",
    "mirrored_caller",
    "caller_gone",
    # Caller-relative ownership: fires only for member callers, comparing the
    # caller's key to the target's created_by. Both are written once at birth
    # and never mutate, so the relation that admitted an entry cannot flip
    # while it waits -- and the drain has no caller left to re-evaluate.
    "not_creator",
    # Not containment: global config state, a resolution failure, and the
    # self-target guard. None of the three can change while an entry waits in a
    # queue in a way the drain could act on.
    "session_control_disabled",
    "target_not_found",
    "self_target",
    # A name that resolves to two different slots is refused before any entry is
    # queued; a queued entry is keyed by its slot, so the drain has no name left
    # to resolve.
    "ambiguous_target",
}

# Comparison detail rather than constraints: both are set by the mirror probe to
# tell the drain HOW to compare `mirrored`, and neither has its own refusal.
_SNAPSHOT_NON_CONSTRAINT_KEYS = {"mirror_identity", "mirror_unverified"}


def _authorize_target_refusal_codes() -> set[str]:
    """Every literal ``deny(..., code)`` in the target-authorization GATE, from source.

    Parsed rather than hand-listed on purpose. A hand-listed copy would be a
    THIRD spelling of the constraint set, free to drift from the other two --
    which is the failure this test exists to catch, not to reproduce.

    The gate is THREE functions, not one. ``authorize_target`` keeps the
    target-side refusals and delegates the caller-side ones to
    ``refuse_caller_identity`` (before it resolves a target) and
    ``refuse_caller_surface`` (after), so the targetless verbs can share one copy
    of those checks instead of growing a second sequence that drifts. All three
    are parsed together because the tables below describe the gate a queued
    prompt met, and it does not matter to a drain which of the three functions
    raised. Parsing only ``authorize_target`` silently loses eight caller-side
    refusals and reports every one of them as removed.

    One ``deny`` call re-raises a resolution failure with ``exc.code`` rather
    than a literal; it carries no new constraint, so a non-literal code is
    skipped instead of failing the parse.

    ``refuse_caller_surface`` delegates its slot-field half to
    ``_check_caller_slot_fields`` so ``revive_session`` can re-assert those
    refusals synchronously beside its publish; that helper is parsed too.
    The four live-target containment refusals live in ``_live_target_refusal``,
    which RETURNS ``(reason, code)`` for its caller to raise through ``deny``, so
    its returned tuples are read as codes the same way.
    """
    codes: set[str] = set()
    for fn in (
        sc.authorize_target,
        sc.refuse_caller_identity,
        sc.refuse_caller_surface,
        sc._check_caller_slot_fields,
    ):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        codes |= _deny_codes(tree)
    codes |= _returned_refusal_codes(
        ast.parse(textwrap.dedent(inspect.getsource(sc._live_target_refusal)))
    )
    return codes


def _returned_refusal_codes(tree: ast.AST) -> set[str]:
    """Codes from ``return ("reason", "code")`` statements in a refusal helper."""
    codes: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple)):
            continue
        elts = node.value.elts
        if len(elts) == 2 and isinstance(elts[1], ast.Constant) and isinstance(elts[1].value, str):
            codes.add(elts[1].value)
    return codes


def _deny_codes(tree: ast.AST) -> set[str]:
    codes: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "deny"):
            continue
        positional = node.args[1] if len(node.args) >= 2 else None
        keyword = next((kw.value for kw in node.keywords if kw.arg == "code"), None)
        for candidate in (keyword, positional):
            if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str):
                codes.add(candidate.value)
                break
    return codes


def _base_snapshot(tmp_path) -> dict:
    """A snapshot of an unconstrained slot: every constraint key, no probe extras."""
    state = _make_state(tmp_path)
    return sc.containment_snapshot(
        state, state.get_or_create_slot("chat-1"), on_probe_failure=False
    )


def test_the_parse_finds_the_refusals_it_is_asked_to_pin():
    """Guard the guard: an empty or tiny parse would make the tests below vacuous.

    If the gate's refusals ever stop being spelled as ``deny(..., "code")`` the
    extraction silently returns less, and a parity test that compares against
    nothing passes while pinning nothing.

    One refusal from EACH of the gate's three functions is named, so the parse
    losing a whole function is caught here rather than surfacing as eight
    refusals that look deleted: ``workspace_mismatch`` is raised by
    ``authorize_target`` itself, ``unattended_caller`` by
    ``refuse_caller_identity`` before a target is resolved, and
    ``ephemeral_caller`` by ``refuse_caller_surface`` after.
    """
    codes = _authorize_target_refusal_codes()
    assert len(codes) >= len(_TARGET_CONTAINMENT_REFUSALS) + len(_NON_CONTAINMENT_REFUSALS)
    for code, fn in (
        ("workspace_mismatch", "authorize_target"),
        ("unattended_caller", "refuse_caller_identity"),
        ("ephemeral_caller", "refuse_caller_surface"),
    ):
        assert code in codes, f"{fn}'s refusals are not visible to the parse ({code} missing)"


def test_every_refusal_is_classified():
    """A new refusal in ``authorize_target`` must be classified, not ignored."""
    classified = set(_TARGET_CONTAINMENT_REFUSALS) | _NON_CONTAINMENT_REFUSALS
    unclassified = _authorize_target_refusal_codes() - classified
    assert not unclassified, (
        f"unclassified refusal(s) in authorize_target: {sorted(unclassified)}. "
        "Add each to _TARGET_CONTAINMENT_REFUSALS with the containment_snapshot key "
        "that re-asserts it at drain time, or to _NON_CONTAINMENT_REFUSALS with a "
        "reason it needs no drain-time check."
    )


def test_every_classified_refusal_still_exists():
    """A removed refusal must not leave a stale mapping claiming coverage."""
    codes = _authorize_target_refusal_codes()
    stale = (set(_TARGET_CONTAINMENT_REFUSALS) | _NON_CONTAINMENT_REFUSALS) - codes
    assert not stale, (
        f"refusal(s) mapped here but no longer raised by authorize_target: {sorted(stale)}. "
        "Drop the entry so the tables keep describing the code."
    )


def test_every_containment_refusal_has_a_snapshot_key(tmp_path):
    """The fail-open direction: enforced at admission, unchecked at drain."""
    snap = _base_snapshot(tmp_path)
    missing = set(_TARGET_CONTAINMENT_REFUSALS.values()) - set(snap)
    assert not missing, (
        f"containment_snapshot does not record {sorted(missing)}, so the drain cannot "
        "re-assert the matching refusal(s) -- a queued prompt rides past a constraint "
        "the enqueue side enforces."
    )


def test_the_snapshot_carries_no_unmapped_constraint(tmp_path):
    """The reverse drift: a snapshot key with no refusal behind it."""
    snap = _base_snapshot(tmp_path)
    extra = set(snap) - set(_TARGET_CONTAINMENT_REFUSALS.values()) - _SNAPSHOT_NON_CONSTRAINT_KEYS
    assert not extra, (
        f"containment_snapshot key(s) with no authorize_target refusal behind them: "
        f"{sorted(extra)}. Map each to its refusal, or add it to "
        "_SNAPSHOT_NON_CONSTRAINT_KEYS if it is comparison detail rather than a constraint."
    )
