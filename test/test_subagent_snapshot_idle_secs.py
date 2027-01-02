"""The subagent_snapshot replay frame must carry the stall idle span.

The live ``subagent_stalled`` event sends ``idle_secs`` on the not-stalled →
stalled transition, and the stalled row renders "possibly stalled at <tool> —
no activity for Ns" when it has that span, falling back to a plain
"no activity" wording when it does not. That fallback exists for a gateway too
old to send the field -- but the reconnect replay frame omitted ``idle_secs``
too, so in practice ANY reconnect during an active stall took it. The user saw
a strictly less informative badge purely because their socket blipped.

These assert the frame's contents directly, via the extracted
``build_subagent_snapshot``: the handler that wraps it needs a live aiohttp WS,
which is why the omission survived.
"""

from __future__ import annotations

from types import SimpleNamespace

from redaction_structured_cases import github_classic

# ``ws.py`` imports ``handlers.updates`` mid-module, and ``handlers/__init__``
# imports ``handlers.side``, which imports back from ``ws`` — so importing
# ``ws`` FIRST in a fresh interpreter dies on the partially-initialized module.
# Importing the handlers package first resolves the cycle in the direction
# every green consumer uses, and keeps this file collectable when a
# pytest-xdist worker imports it before any other dashboard module.
import kiro_crew.dashboard.handlers  # noqa: F401
from kiro_crew.dashboard.ws import _subagent_replay_has_owner, build_subagent_snapshot

# A GitHub token with a valid checksum, which the plan redacts. An AWS key ID
# stays visible as an identifier, so it cannot show that a value is redacted.
_SECRET_TOKEN = github_classic(seed=36)


def _agent(**over):
    """A minimal stand-in for the SubagentInfo fields the frame reads."""
    base = dict(
        id="a1",
        parent_session_key="dashboard:main",
        task="do a thing",
        agent="kirocrew",
        resolved_model="model-1",
        requested_model="",
        streaming_text="",
        last_tool="Running: sleep 600",
        tool_count=3,
        stalled=False,
        started=1000.0,
        last_activity=1000.0,
        batch_id="",
    )
    base.update(over)
    return SimpleNamespace(**base)


def test_a_stalled_agent_replays_with_its_idle_span():
    a = _agent(stalled=True, last_activity=1000.0)
    data = build_subagent_snapshot(a, now=1117.0)
    assert data["stalled"] is True
    assert data["idle_secs"] == 117


def test_the_span_is_measured_at_replay_time_not_at_the_transition():
    """By reconnect the agent has usually been idle longer than it was when
    flagged, and last_activity is the field the reaper itself measures -- so a
    later replay must report a larger span, not the frozen transition value."""
    a = _agent(stalled=True, last_activity=1000.0)
    assert build_subagent_snapshot(a, now=1200.0)["idle_secs"] == 200
    assert build_subagent_snapshot(a, now=1800.0)["idle_secs"] == 800


def test_a_healthy_agent_carries_no_idle_span():
    """Omitted rather than zero: the reducer pairs the span with the flag, so a
    healthy row must not be able to acquire an idle figure at all."""
    data = build_subagent_snapshot(_agent(stalled=False), now=9999.0)
    assert data["stalled"] is False
    assert "idle_secs" not in data


def test_a_backwards_clock_cannot_produce_a_negative_span():
    a = _agent(stalled=True, last_activity=2000.0)
    assert build_subagent_snapshot(a, now=1000.0)["idle_secs"] == 0


def test_the_rest_of_the_frame_is_unchanged():
    """The added key must not disturb the fields clients already read."""
    data = build_subagent_snapshot(_agent(stalled=True), now=1000.0)
    assert data["id"] == "a1"
    assert data["task"] == "do a thing"
    assert data["agent"] == "kirocrew"
    assert data["model"] == "model-1"
    assert data["last_tool"] == "Running: sleep 600"
    assert data["tool_count"] == 3
    assert data["started"] == 1000.0
    assert data["slot"]


def test_the_frame_carries_the_last_tool_call_id():
    """The reducer matches the replay to the card's newest tool row by this id,
    so an approval that bumped ``tool_count`` without a frame adds no row."""
    data = build_subagent_snapshot(_agent(last_tool_call_id="tc-1"), now=1000.0)
    assert data["last_tool_call_id"] == "tc-1"
    assert build_subagent_snapshot(_agent(), now=1000.0)["last_tool_call_id"] == ""


def test_the_frame_carries_the_childs_own_session_key():
    """The Session Breakdown tree fetches each node's OWN context-trace by this
    key, so the snapshot must name where the sub-agent writes its ctx_blocks:
    ``subagent:<id>`` when it has no explicit conversation key."""
    data = build_subagent_snapshot(_agent(id="x9"), now=1000.0)
    assert data["child_session"] == "subagent:x9"


def test_an_explicit_conversation_key_wins_for_the_child_session():
    """A sub-agent given a conversation key writes its rows there, so the frame
    must report that key rather than the ``subagent:<id>`` fallback -- mirroring
    the run key ``conversation_key or subagent:<id>`` in SubagentManager."""
    data = build_subagent_snapshot(_agent(id="x9", conversation_key="chat-7"), now=1000.0)
    assert data["child_session"] == "chat-7"


def test_the_frame_still_redacts_credentials():
    """The extraction must not drop the redaction the inline builder applied."""
    a = _agent(stalled=True, task="curl -H 'Authorization: Bearer sk-ant-api03-SECRETVALUE'")
    data = build_subagent_snapshot(a, now=1000.0)
    assert "sk-ant-api03-SECRETVALUE" not in data["task"]


def test_snapshot_includes_requested_model_when_set():
    """``requested_model`` must appear in the frame so the frontend can
    render the amber downgrade chip on the live card."""
    a = _agent(requested_model="claude-opus-4.8", resolved_model="claude-opus-4.7")
    data = build_subagent_snapshot(a, now=1000.0)
    assert data["requested_model"] == "claude-opus-4.8"


def test_snapshot_redacts_a_credential_shaped_requested_model():
    """The requested pin is caller-supplied (spawn_run.model), so an
    token-shaped value must be redacted before it reaches the socket."""
    a = _agent(requested_model=_SECRET_TOKEN, resolved_model="model-1")
    data = build_subagent_snapshot(a, now=1000.0)
    assert _SECRET_TOKEN not in data["requested_model"]


def test_snapshot_requested_model_is_empty_string_when_unset():
    """An unpinned run must carry ``requested_model: ''`` — not absent —
    so the frontend guard (only-overwrite-known-with-known) has a value to
    evaluate rather than having to treat a missing key as a sentinel."""
    a = _agent(requested_model="")
    data = build_subagent_snapshot(a, now=1000.0)
    assert data["requested_model"] == ""


def test_snapshot_carries_batch_id_when_the_run_is_part_of_a_wave():
    """A wave member's ``batch_id`` must survive into the replay frame so a
    reconnect during a live wave keeps the panel's batch chip -- the queued
    members get fresh ids that never appear in the launch text, so this is the
    only on-wire tie to their siblings (#759 item 4)."""
    a = _agent(batch_id="wave-abc123")
    data = build_subagent_snapshot(a, now=1000.0)
    assert data["batch_id"] == "wave-abc123"


def test_snapshot_omits_batch_id_for_a_solo_spawn():
    """Omitted rather than '' — the reducer reads an absent key as "this frame
    does not say" and a solo spawn genuinely has no wave, so it must not carry
    an empty-string batch that a client would render as a chip."""
    data = build_subagent_snapshot(_agent(batch_id=""), now=1000.0)
    assert "batch_id" not in data


def test_snapshot_tolerates_a_missing_batch_id_attribute():
    """An older SubagentInfo with no ``batch_id`` attribute at all must not
    raise -- the frame reads it defensively and treats absence as a solo run."""
    a = _agent()
    delattr(a, "batch_id")
    data = build_subagent_snapshot(a, now=1000.0)
    assert "batch_id" not in data


def test_replay_accepts_a_frame_with_an_owning_slot():
    frame = {"type": "subagent_snapshot", "data": {"id": "a1", "slot": "chat-7"}}
    assert _subagent_replay_has_owner(frame) is True


def test_replay_rejects_an_ownerless_snapshot():
    """An unresolved parent must stay global instead of being adopted by the
    active chat in an older frontend."""
    frame = {"type": "subagent_snapshot", "data": {"id": "orphan", "slot": ""}}
    assert _subagent_replay_has_owner(frame) is False


def test_replay_rejects_malformed_frames_without_guessing_an_owner():
    assert _subagent_replay_has_owner({"type": "subagent_snapshot"}) is False
    assert _subagent_replay_has_owner({"type": "subagent_snapshot", "data": []}) is False
    assert (
        _subagent_replay_has_owner({"type": "subagent_snapshot", "data": {"slot": None}}) is False
    )
    assert _subagent_replay_has_owner({"type": "subagent_snapshot", "data": {"slot": 7}}) is False
    assert _subagent_replay_has_owner(None) is False


def test_the_snapshot_frame_carries_the_backend():
    data = build_subagent_snapshot(_agent(harness_backend="claude"), now=1000.0)
    assert data["backend"] == "claude"


def test_the_snapshot_frame_backend_is_empty_on_kiro():
    assert build_subagent_snapshot(_agent(harness_backend=""), now=1000.0)["backend"] == ""
