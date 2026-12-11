"""A ``session_read_message`` poll across a Stop pressed mid-reply.

A soft Stop appends its stop card (a durable ``system`` row) while the reply is
still a run of ``chunk`` rows. When the segment then flushes, ``_flush_segment``
lands the finished reply BEFORE that card, so the card moves one place down. A
cursor taken between the two must still see every durable row exactly once: the
reply the worker wrote before it stopped, and the card once.
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _peer_target,
    _slot,
)

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_api.turn_stop import _open_stop_event_card
from kiro_crew.dashboard.chat_handlers import _resolve_stop_event
from kiro_crew.dashboard.chat_runner import _flush_segment

REPLY = "Here is the partial report"


def _durable(slot) -> list[str]:
    return [
        str(m.get("content", "")) for m in slot.messages if m.get("role") not in sc.TRANSIENT_ROLES
    ]


def _stream(target, *, tool_between: bool) -> None:
    target.append("user", "write the report", "msg msg-u")
    target.append("chunk", "Here is ", "")
    if tool_between:
        # A deferred cut: a tool call lands between the segment's chunks.
        target.append("tool", "read_file report.md", "tool")
    target.append("chunk", "the partial report", "")


@pytest.mark.parametrize("tool_between", [False, True], ids=["plain-reply", "tool-in-segment"])
def test_a_poll_between_a_mid_reply_stop_and_the_flush_misses_no_row(tmp_path, tool_between):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    _stream(target, tool_between=tool_between)

    # The person (or the Bot's own session_stop) presses Stop while the reply streams.
    _open_stop_event_card(target, "stopping")

    first = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")
    seen = [m["content"] for m in first["messages"]]

    # The cancelled turn ends and its segment flushes (the turn-end path).
    _flush_segment(state, target, REPLY, broadcast=False)

    second = sc.read_messages(
        state, caller_session_key=_key(caller), target="chat-2", since=first["next_since"]
    )
    seen += [m["content"] for m in second["messages"]]

    assert seen == _durable(target), (
        "two polls across the flush must cover each durable row once, in order; "
        f"the poller saw {[s[:24] for s in seen]} but the transcript is "
        f"{[s[:24] for s in _durable(target)]}"
    )
    assert seen.count(REPLY) == 1, "the reply the worker wrote before Stop was never served"


def test_a_stop_card_with_no_reply_streaming_is_served_at_once(tmp_path):
    """A Stop during a tool call, with no text streaming, moves nothing: serve it."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("user", "run the build", "msg msg-u")
    target.append("tool", "shell make", "tool")
    _open_stop_event_card(target, "stopping")

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert [m["role"] for m in out["messages"]] == ["user", "tool", "system"]
    assert out["next_since"] == out["total"] == 3
    assert "streaming" not in out


class _LiveTurn:
    """A turn task that has not finished, so ``slot.turn_running`` is true."""

    def done(self) -> bool:
        return False


def _poll(state, caller, since=None):
    kwargs = {} if since is None else {"since": since}
    return sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", **kwargs)


def test_a_late_chunk_after_a_stop_during_a_tool_call_misses_no_row(tmp_path):
    """The cancel is still in flight when the poll lands, then text streams and flushes."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("user", "run the build", "msg msg-u")
    target.append("tool", "shell make", "tool")
    target.task = _LiveTurn()
    _open_stop_event_card(target, "stopping")

    first = _poll(state, caller)
    target.append("chunk", "the partial report", "")
    _flush_segment(state, target, REPLY, broadcast=False)
    target.task = None  # the cancel lands and the turn ends
    second = _poll(state, caller, first["next_since"])

    seen = [m["content"] for m in first["messages"] + second["messages"]]
    assert seen == _durable(target), (
        f"the poller saw {[s[:24] for s in seen]} but the transcript is "
        f"{[s[:24] for s in _durable(target)]}"
    )
    assert seen.count(REPLY) == 1


def test_a_stop_resolved_before_a_flush_with_no_chunk_row_misses_no_row(tmp_path):
    """The Stop resolves, a poll lands, then the turn flushes text that never became a chunk."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("user", "run the build", "msg msg-u")
    target.append("tool", "shell make", "tool")
    target.task = _LiveTurn()
    _open_stop_event_card(target, "stopping")
    _resolve_stop_event(target, "soft")

    first = _poll(state, caller)
    _flush_segment(state, target, REPLY, broadcast=False)
    target.task = None
    second = _poll(state, caller, first["next_since"])

    seen = [m["content"] for m in first["messages"] + second["messages"]]
    assert seen == _durable(target), (
        f"the poller saw {[s[:24] for s in seen]} but the transcript is "
        f"{[s[:24] for s in _durable(target)]}"
    )
    assert seen.count(REPLY) == 1


def test_a_stop_card_is_held_while_its_turn_runs_and_served_once_it_ends(tmp_path):
    """A card at the tail of a running turn is not settled; once the turn ends it is."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("user", "run the build", "msg msg-u")
    target.task = _LiveTurn()
    _open_stop_event_card(target, "stopping")

    held = _poll(state, caller)
    assert [m["role"] for m in held["messages"]] == ["user"]

    target.task = None
    served = _poll(state, caller, held["next_since"])
    assert [m["role"] for m in served["messages"]] == ["system"]
