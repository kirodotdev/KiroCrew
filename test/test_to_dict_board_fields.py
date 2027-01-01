"""Tests for to_dict() Board fields: options, waiting_for_input, pending_approval_info, last_activity_ts."""

import asyncio
import json
from types import SimpleNamespace

from kiro_crew.dashboard.member_waiting import _option_items
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.messaging.alternation_echo import OPENER
from kiro_crew.preview_text import speech_preview
from kiro_crew.tool_row_prefix import tool_row


def _slot(*messages: dict, key: str = "test-slot", mode: str = "") -> _ChatSlot:
    s = _ChatSlot(key, mode=mode)
    for m in messages:
        s.messages.append(m)
    return s


def test_options_from_assistant():
    s = _slot({"role": "assistant", "content": "Pick one.\n[OPTIONS: A | B | C]", "ts": "t1"})
    d = s.to_dict()
    assert d["has_options"] is True
    assert d["options"] == ["A", "B", "C"]
    assert d["options_ts"] == "t1"
    assert "[OPTIONS:" not in d["prompt_preview"]


def test_the_preview_of_an_offer_leaves_the_steering_note_out():
    """The inbox draws it once a posted note follows the reply."""
    for note in (
        "[STEERING steer-398b: I left [it](x).]\n",
        "",
        "[STEERING steer-398b: I left it.]",
    ):
        s = _slot({"role": "assistant", "content": f"Pick one.\n{note}\n[OPTIONS: A | B]"})
        d = s.to_dict()
        assert (d["options"], d["prompt_preview"]) == (["A", "B"], "Pick one.")


def test_a_preview_keeps_a_marker_the_chat_keeps_as_text():
    """The chat reads the choices first, so a marker a note follows on its line stays text."""
    for text in (
        "Not [OPTIONS: C | D] [STEERING steer-1: ok]\n[OPTIONS: A | B]",
        "[OPTIONS: A | B]\nNot [OPTIONS: C | D] [STEERING steer-1: I",
        "Not [OPTIONS: C | D] [STEERING steer-1: I offered\n[OPTIONS: A | B]",
        "Not [OPTIONS: C | D] [STEERING steer-1: I offered [OPTIONS: A | B]",
    ):
        row = {"role": "assistant", "content": text}
        d = _slot(row).to_dict()
        (item,) = _option_items([row])
        assert d["options"] == item["options"] == ["A", "B"]
        line = speech_preview(text, role="assistant")
        assert {d["prompt_preview"], d["last_message"], item["text"], line} == {
            "Not [OPTIONS: C | D]"
        }
    quoting = "Done. [STEERING steer-1: I offered [OPTIONS: A | B]]"
    assert speech_preview(quoting, role="assistant") == "Done."


def test_a_bots_waiting_ask_leaves_out_a_note_the_turn_was_stopped_in():
    text = "Pick one.\n[OPTIONS: A | B]\n[STEERING steer-398b: I left"
    (item,) = _option_items([{"role": "assistant", "content": text}])
    assert (item["options"], item["text"]) == (["A", "B"], "Pick one.")


def test_options_ts_stays_on_reply_after_system_notice():
    s = _slot({"role": "assistant", "content": "Pick one.\n[OPTIONS: A | B]", "ts": "t1"})
    before = s.to_dict()
    s.messages.append(
        {
            "role": "assistant",
            "content": "Session reloaded.",
            "meta": {"kind": "session_reload"},
            "ts": "t2",
        }
    )
    after = s.to_dict()
    assert before["last_ts"] == "t1"
    assert after["last_ts"] == "t2"
    assert after["has_options"] is True
    assert after["options"] == before["options"] == ["A", "B"]
    assert after["options_ts"] == before["options_ts"] == "t1"


# ── stale options ending ──
# A reply ending in [OPTIONS:] older than the cutoff does not count as waiting,
# so a finished session leaves the Waiting lane and the Needs-you list on its own.


def _iso_ago(seconds: float) -> str:
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def test_old_options_ending_no_longer_waits():
    ts = _iso_ago(8 * 24 * 3600)
    s = _slot({"role": "assistant", "content": "Done.\n[OPTIONS: Ship it | Hold]", "ts": ts})
    d = s.to_dict()
    assert d["has_options"] is False
    # The reply is unchanged: its labels and stamp still travel.
    assert d["options"] == ["Ship it", "Hold"]
    assert d["options_ts"] == ts
    # A finished turn with nothing owed reads like any other finished turn.
    assert d["waiting_for_input"] is True


def test_recent_options_ending_still_waits():
    from kiro_crew.dashboard.slot_projection import OPTIONS_WAITING_MAX_AGE_SECS

    ts = _iso_ago(OPTIONS_WAITING_MAX_AGE_SECS - 3600)
    s = _slot({"role": "assistant", "content": "Pick.\n[OPTIONS: A | B]", "ts": ts})
    d = s.to_dict()
    assert d["has_options"] is True
    assert d["waiting_for_input"] is False


def test_options_ending_cutoff_edges():
    from kiro_crew.dashboard.slot_projection import (
        OPTIONS_WAITING_MAX_AGE_SECS,
        options_ending_is_stale,
    )

    now = 1_800_000_000.0
    from datetime import datetime, timezone

    def stamp(at: float) -> str:
        return datetime.fromtimestamp(at, timezone.utc).isoformat()

    assert options_ending_is_stale(stamp(now - OPTIONS_WAITING_MAX_AGE_SECS - 1), now) is True
    assert options_ending_is_stale(stamp(now - OPTIONS_WAITING_MAX_AGE_SECS), now) is False
    # An unreadable stamp keeps the old behaviour: still waiting.
    assert options_ending_is_stale("t1", now) is False
    assert options_ending_is_stale("", now) is False


def test_options_ts_empty_without_options():
    assert _slot().to_dict()["options_ts"] == ""
    s = _slot({"role": "assistant", "content": "Done.", "ts": "t1"})
    assert s.to_dict()["options_ts"] == ""


def test_no_options_after_a_goal_loop_cycle_ran_past_the_ask():
    """A silent cycle (``nothing_to_do``) writes only its ``nudge`` row.

    The loop has run past the ask, so the slot must not read as waiting on it.
    """
    s = _slot(
        {"role": "assistant", "content": "Armed.\n[OPTIONS: Stop | Keep going]", "ts": "t1"},
        {"role": "nudge", "content": "Check the PR and report.", "ts": "t2"},
        {"role": "tool_call", "content": "", "ts": "t3"},
    )
    d = s.to_dict()
    assert d["has_options"] is False
    assert d["options"] == []
    assert d["options_ts"] == ""
    assert d["prompt_preview"] == ""


def test_options_kept_when_the_cycle_reply_carries_them():
    """A cycle whose own reply ends in an ask still holds for the user."""
    s = _slot(
        {"role": "assistant", "content": "Old.\n[OPTIONS: A | B]", "ts": "t1"},
        {"role": "nudge", "content": "Check the PR and report.", "ts": "t2"},
        {"role": "assistant", "content": "Red CI.\n[OPTIONS: Fix it | Skip]", "ts": "t3"},
    )
    d = s.to_dict()
    assert d["has_options"] is True
    assert d["options"] == ["Fix it", "Skip"]
    assert d["options_ts"] == "t3"


def test_no_options_when_user_last():
    s = _slot(
        {"role": "assistant", "content": "Here you go.\n[OPTIONS: X | Y]", "ts": "t1"},
        {"role": "user", "content": "X", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["has_options"] is False
    assert d["options"] == []
    assert d["options_ts"] == ""


def test_waiting_for_input_assistant_last():
    s = _slot({"role": "assistant", "content": "Done. What next?", "ts": "t1"})
    # task=None means not running
    d = s.to_dict()
    assert d["waiting_for_input"] is True


def test_not_waiting_when_user_last():
    s = _slot(
        {"role": "assistant", "content": "Done.", "ts": "t1"},
        {"role": "user", "content": "Thanks", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["waiting_for_input"] is False


def test_not_waiting_when_running():
    s = _slot({"role": "assistant", "content": "Working on it.", "ts": "t1"})
    loop = asyncio.new_event_loop()
    # Create a non-done future to simulate running
    s.task = loop.create_future()
    d = s.to_dict()
    assert d["waiting_for_input"] is False
    loop.close()


def test_pending_approval_info():
    meta = json.dumps({"tool_input": "ls -la", "tool_kind": "bash", "request_id": "r1"})
    s = _slot()
    row = s.append("permission", "shell", meta)
    loop = asyncio.new_event_loop()
    fut = loop.create_future()
    s.register_approval("r1", fut, row)
    d = s.to_dict()
    assert d["pending_approval"] is True
    assert d["pending_approval_info"]["tool"] == "shell"
    assert d["pending_approval_info"]["request_id"] == "r1"
    loop.close()


def test_the_first_of_several_open_cards_stays_and_carries_the_others():
    """A later request never takes the place of the one a person is reading."""
    s = _slot()
    loop = asyncio.new_event_loop()
    futures = {}
    for request_id, command in (("r1", "date"), ("r2", "aws s3 rb s3://logs"), ("r3", "ls")):
        meta = {"tool_input": command, "request_id": request_id, "outlives_turn": "1"}
        row = s.append("permission", command, json.dumps(meta))
        futures[request_id] = loop.create_future()
        s.register_approval(request_id, futures[request_id], row)
    record = {"id": "spawn:a1", "tool": "spawn_run", "instance": "ab12"}
    s._coordinator_approvals = lambda _key: [record]
    info = s.to_dict()["pending_approval_info"]
    assert info["request_id"] == "r1" and info["card"]["tool_input"] == "date"
    assert [card["request_id"] for card in info["more"]] == ["r2", "r3", "spawn:a1"]
    assert [card["origin"] for card in info["more"]] == ["native", "native", "coordinator"]
    # Only the slot's own page draws from ``card``, and only the first request.
    assert not any("card" in card or "more" in card for card in info["more"])
    futures["r1"].set_result("approved")
    s._coordinator_approvals = None
    info = s.to_dict()["pending_approval_info"]
    assert info["request_id"] == "r2"
    assert [card["request_id"] for card in info["more"]] == ["r3"]
    futures["r2"].set_result("rejected_once")
    assert "more" not in s.to_dict()["pending_approval_info"]
    loop.close()


def test_pending_approval_skips_resolved():
    old_meta = json.dumps({"resolved": True, "request_id": "r0"})
    new_meta = json.dumps({"tool_input": "cat foo", "request_id": "r2"})
    s = _slot(
        {"role": "permission", "content": "old_tool", "cls": old_meta, "ts": "t1"},
    )
    row = s.append("permission", "new_tool", new_meta)
    loop = asyncio.new_event_loop()
    fut = loop.create_future()
    s.register_approval("r2", fut, row)
    d = s.to_dict()
    assert d["pending_approval_info"]["tool"] == "new_tool"
    assert d["pending_approval_info"]["request_id"] == "r2"
    loop.close()


def test_last_activity_ts_from_tool_call():
    s = _slot(
        {"role": "assistant", "content": "Let me check.", "ts": "t1"},
        {"role": "tool_call", "content": "grep ...", "ts": "t2"},
        {"role": "tool_result", "content": "found", "ts": "t3"},
        {"role": "assistant", "content": "Here's what I found.", "ts": "t4"},
    )
    d = s.to_dict()
    assert d["last_activity_ts"] == "t4"


# ── last_activity_ts normalization (store boundary) ──
# last_activity_ts is the newest durable, non-notice row of any role, so every
# consumer that sorts by it ranks a session by when it last moved, without its
# own max(last_activity_ts, last_ts) derivation. last_agent_ts keeps the old
# "newest assistant / tool row" reading for the artifact freshness nudge.


def test_last_activity_ts_advances_to_last_ts_when_user_prompt_is_newer():
    # A user message AFTER the last assistant turn leaves last_activity_ts stuck
    # at the assistant row on the raw scan; the normalizer must take last_ts.
    # Two consumers disagreed on the pre-fix behavior: byRecentActivity sorted
    # by last_activity_ts ("t1"), while slotRecency() correctly returned "t2".
    s = _slot(
        {"role": "assistant", "content": "done", "ts": "t1"},
        {"role": "user", "content": "follow-up", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["last_ts"] == "t2"
    assert d["last_activity_ts"] == "t2"  # normalized to last_ts, not stale "t1"


def test_last_activity_ts_unchanged_when_assistant_is_already_newest():
    # When the latest row is an assistant/tool row, last_activity_ts is already
    # the correct value; the normalizer must leave it alone.
    s = _slot(
        {"role": "user", "content": "do it", "ts": "t1"},
        {"role": "assistant", "content": "done", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["last_activity_ts"] == "t2"
    assert d["last_ts"] == "t2"


def test_last_activity_ts_takes_last_ts_when_no_assistant_row():
    # A session where only user rows exist has last_activity_ts == "" on the raw
    # scan; the normalizer promotes the latest non-notice durable row so the
    # slot sorts correctly.
    s = _slot(
        {"role": "user", "content": "hello", "ts": "t1"},
    )
    d = s.to_dict()
    assert d["last_ts"] == "t1"
    assert d["last_activity_ts"] == "t1"


def test_last_activity_ts_does_not_advance_for_notice_rows():
    # System-notice rows (e.g. session-reload cards) are excluded from the
    # non-notice durable scan, so they do not count as user activity and the
    # session is not incorrectly ranked above ones a person actually used.
    s = _slot(
        {"role": "assistant", "content": "done", "ts": "t1"},
        {
            "role": "assistant",
            "content": "Session reloaded.",
            "meta": {"kind": "session_reload"},
            "ts": "t2",
        },
    )
    d = s.to_dict()
    assert d["last_ts"] == "t2"  # last_ts includes the notice row
    assert d["last_activity_ts"] == "t1"  # notice row does not advance this


def test_last_activity_ts_takes_newer_user_row_across_offsets():
    # The newer user row is the SMALLER string: 09:00+08:00 is 01:00Z, and the
    # prompt at 02:00+00:00 came an hour later. Rows mix offsets (a channel reply
    # restored from another host, a DST change), so position decides, not text.
    s = _slot(
        {"role": "assistant", "content": "done", "ts": "2026-08-17T09:00:00+08:00"},
        {"role": "user", "content": "follow-up", "ts": "2026-08-17T02:00:00+00:00"},
    )
    d = s.to_dict()
    assert d["last_activity_ts"] == "2026-08-17T02:00:00+00:00"
    assert d["last_agent_ts"] == "2026-08-17T09:00:00+08:00"


def test_last_activity_ts_takes_newer_user_row_after_naive_agent_row():
    # An older build wrote naive rows; a current one writes aware rows.
    s = _slot(
        {"role": "assistant", "content": "done", "ts": "2026-08-17T10:00:00"},
        {"role": "user", "content": "follow-up", "ts": "2026-08-17T09:30:00+00:00"},
    )
    assert s.to_dict()["last_activity_ts"] == "2026-08-17T09:30:00+00:00"


def test_last_agent_ts_stays_on_the_agent_row_after_a_user_prompt():
    s = _slot(
        {"role": "assistant", "content": "done", "ts": "t1"},
        {"role": "user", "content": "follow-up", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["last_agent_ts"] == "t1"
    assert d["last_activity_ts"] == "t2"


def test_last_agent_ts_empty_without_an_agent_row():
    d = _slot({"role": "user", "content": "hello", "ts": "t1"}).to_dict()
    assert d["last_agent_ts"] == ""
    assert _slot().to_dict()["last_activity_ts"] == ""


def test_last_activity_ts_counts_a_send_queued_behind_a_running_turn():
    # The dashboard bumps last_activity_ts on queue_push; the snapshot must agree,
    # or the next slots frame drops the session back down the grid.
    s = _slot(
        {"role": "user", "content": "do it", "ts": "2026-08-17T01:00:00+00:00"},
        {"role": "tool", "content": "grep ...", "ts": "2026-08-17T01:00:05+00:00"},
    )
    s.task = SimpleNamespace(done=lambda: False)
    s.queue_append("and also this")
    d = s.to_dict()
    assert d["last_activity_ts"] == s._last_enqueue_ts
    assert d["last_activity_ts"] != d["last_ts"]
    assert d["last_agent_ts"] == "2026-08-17T01:00:05+00:00"


def test_last_agent_ts_counts_the_tool_row_the_dashboard_writes():
    s = _slot({"role": "user", "content": "do it", "ts": "2026-11-28T10:00:00+00:00"})
    row = s.append(
        "tool", tool_row("call", "grep foo"), "msg msg-tool", meta={"tool_call_id": "c1"}
    )
    assert row["role"] == "tool"
    assert s.to_dict()["last_agent_ts"] == row["ts"]


def test_a_bot_thread_waiting_on_an_approval_badges_from_its_tool_row():
    # While a member slot waits on the person, its unread time is the agent's
    # last act, here the tool call the approval holds, not the reply already read.
    s = _slot(
        {"role": "assistant", "content": "hi", "ts": "2026-11-28T10:00:00+00:00"},
        {"role": "user", "content": "next task", "ts": "2026-11-28T10:00:01+00:00"},
        {
            "role": "tool",
            "content": tool_row("call", "grep foo"),
            "ts": "2026-11-28T10:00:05+00:00",
        },
        key="member-approval",
        mode="member",
    )
    meta = json.dumps({"tool_input": "grep foo", "tool_kind": "bash", "request_id": "r1"})
    permission = s.append("permission", "shell", meta)
    loop = asyncio.new_event_loop()
    try:
        s.register_approval("r1", loop.create_future(), permission)
        d = s.to_dict()
    finally:
        loop.close()
    assert d["pending_approval"] is True
    assert d["unread_ts"] == d["last_agent_ts"] == "2026-11-28T10:00:05+00:00"


def _quiet_patrol_rows() -> list[dict]:
    # A reply already read, then a patrol cycle that ran a tool, ended with
    # nothing_to_do and stored the say-nothing reply.
    return [
        {"role": "assistant", "content": "all clear", "ts": "2026-11-28T10:00:00+00:00"},
        {"role": "nudge", "content": "patrol", "ts": "2026-11-28T10:05:00+00:00"},
        {
            "role": "tool",
            "content": tool_row("call", "gh pr view"),
            "ts": "2026-11-28T10:05:02+00:00",
        },
        {
            "role": "tool",
            "content": tool_row("call", "@kirocrew-core/nothing_to_do"),
            "ts": "2026-11-28T10:05:04+00:00",
            "meta": {"tool_call_id": "b", "tool_name": "nothing_to_do", "ends_turn": True},
        },
        {
            "role": "assistant",
            "content": f"{OPENER} for the preceding turn.)",
            "ts": "2026-11-28T10:05:05+00:00",
        },
    ]


def test_a_quiet_patrol_is_the_agents_last_act_but_badges_no_bot_thread():
    bot = _slot(*_quiet_patrol_rows(), key="member-patrol", mode="member").to_dict()
    chat = _slot(*_quiet_patrol_rows()).to_dict()
    # A Bot thread badges on a reply only, so the quiet cycle does not move its unread time.
    assert bot["unread_ts"] == "2026-11-28T10:00:00+00:00"
    # Any other chat badges on the cycle's last tool row: `unread_ts`, and under
    # unread-on-attention `last_agent_ts`.
    assert chat["unread_ts"] == "2026-11-28T10:05:04+00:00"
    assert bot["last_agent_ts"] == chat["last_agent_ts"] == "2026-11-28T10:05:04+00:00"


# ── last_turn_ts ──
# The instant the session list is ORDERED by: the last prompt or turn
# completion, never a mid-turn row. `last_ts` (newest row of any role) advances
# on every streamed tool call, so ranking by it reshuffles the sidebar
# continuously while several sessions work.


def test_last_turn_ts_is_last_row_when_idle():
    # Turn over: the newest row IS the completion.
    s = _slot(
        {"role": "user", "content": "do it", "ts": "t1"},
        {"role": "tool_call", "content": "grep ...", "ts": "t2"},
        {"role": "assistant", "content": "done", "ts": "t3"},
    )
    d = s.to_dict()
    assert d["last_turn_ts"] == "t3"
    assert d["last_ts"] == "t3"


def test_last_turn_ts_holds_the_prompt_while_running():
    # The whole point: rows keep arriving (t3, t4) and the ordering key does not
    # move off the prompt that asked for the work.
    s = _slot(
        {"role": "assistant", "content": "earlier answer", "ts": "t1"},
        {"role": "user", "content": "do it", "ts": "t2"},
        {"role": "tool_call", "content": "grep ...", "ts": "t3"},
        {"role": "tool_result", "content": "found", "ts": "t4"},
    )
    s.task = SimpleNamespace(done=lambda: False)
    d = s.to_dict()
    assert d["last_turn_ts"] == "t2"
    assert d["last_ts"] == "t4"


def test_last_turn_ts_counts_an_injected_prompt():
    # A cron notification / subagent completion event asks for work just as a
    # human send does, so it settles the rank of the turn it starts.
    s = _slot(
        {"role": "user", "content": "earlier", "ts": "t1"},
        {"role": "assistant", "content": "done", "ts": "t2"},
        {"role": "inject", "content": "[Cron notification]", "ts": "t3"},
        {"role": "tool_call", "content": "gh pr view", "ts": "t4"},
    )
    s.task = SimpleNamespace(done=lambda: False)
    d = s.to_dict()
    assert d["last_turn_ts"] == "t3"


def test_last_turn_ts_empty_when_running_with_no_prompt_row():
    # Nothing to rank by — the frontend falls back down its own ladder rather
    # than receiving a bogus instant.
    s = _slot({"role": "assistant", "content": "streaming…", "ts": "t1"})
    s.task = SimpleNamespace(done=lambda: False)
    d = s.to_dict()
    assert d["last_turn_ts"] == ""


def test_last_turn_ts_counts_a_send_queued_behind_a_running_turn():
    # A send that lands mid-turn is QUEUED, not appended, so a message-only scan
    # would rank the session by the older prompt — and this snapshot is
    # authoritative, so it would drop a row the user just typed into back down
    # the list even after the client bumped it.
    s = _slot(
        {"role": "user", "content": "do it", "ts": "2026-08-17T01:00:00+00:00"},
        {"role": "tool_call", "content": "grep ...", "ts": "2026-08-17T01:00:05+00:00"},
    )
    s.task = SimpleNamespace(done=lambda: False)
    s.queue_append("and also this")
    d = s.to_dict()
    assert d["last_turn_ts"] > "2026-08-17T01:00:00+00:00"
    assert d["last_turn_ts"] != d["last_ts"]


def test_queue_entries_keep_their_exact_shape():
    # The enqueue instant lives beside the queue, not on the entry: entry dicts
    # are compared wholesale across the suite, so widening them would make those
    # comparisons depend on a clock.
    s = _slot()
    qid = s.queue_append("later")
    assert s._queue == [{"id": qid, "content": "later", "kind": ""}]


def test_last_turn_ts_ignores_the_queue_once_idle():
    # Queue drains only while a turn runs; an idle slot's newest row is the
    # completion, and a leftover queued entry must not outrank it.
    s = _slot(
        {"role": "user", "content": "do it", "ts": "2026-08-17T01:00:00+00:00"},
        {"role": "assistant", "content": "done", "ts": "2026-08-17T01:00:09+00:00"},
    )
    s.queue_append("held")
    d = s.to_dict()
    assert d["last_turn_ts"] == "2026-08-17T01:00:09+00:00"


def test_last_turn_ts_empty_for_empty_slot():
    d = _slot().to_dict()
    assert d["last_turn_ts"] == ""
    assert d["last_ts"] == ""


# ── last_ts is a durable instant ──
# The dashboard stores `last_ts` as a slot's unread watermark and later clears
# it only with a `last_ts` that covers it. A row the save path never persists
# (the turn-end `done` row and the other transient roles) disappears when a
# gateway restart rebuilds the slot from disk, so a `last_ts` taken from one
# moves backwards across the restart and strands the watermark.


def test_last_ts_skips_the_turn_end_done_row():
    s = _slot(
        {"role": "user", "content": "question", "ts": "2026-09-22T22:08:00.000000+00:00"},
        {"role": "assistant", "content": "final reply", "ts": "2026-09-22T22:08:03.989142+00:00"},
        {"role": "done", "content": "", "ts": "2026-09-22T22:08:04.001106+00:00"},
    )
    d = s.to_dict()
    assert d["last_ts"] == "2026-09-22T22:08:03.989142+00:00"
    assert d["last_turn_ts"] == "2026-09-22T22:08:03.989142+00:00"


def test_last_ts_is_unchanged_by_a_rebuild_from_disk():
    # The same transcript before and after a restart: the live slot still holds
    # the unsaved rows, the rebuilt one holds only what the save path keeps.
    from kiro_crew.dashboard.chat_persistence import _build_message_entry

    s = _ChatSlot("test-slot")
    s.append("user", "question", "msg msg-u")
    s.append("assistant", "final reply", "msg msg-a")
    s.append("done", "", "done")
    live = s.to_dict()["last_ts"]

    rebuilt = _ChatSlot("test-slot")
    rebuilt.messages = [dict(m) for m in s.messages if _build_message_entry(m) is not None]
    assert live == rebuilt.to_dict()["last_ts"]


def test_message_count_is_unchanged_by_a_rebuild_from_disk():
    # Each finished turn leaves a `done` row the save path never keeps, so a
    # count of every window row reads one row per turn higher until a restart.
    from kiro_crew.dashboard.chat_persistence import _build_message_entry

    s = _ChatSlot("test-slot")
    s.append("user", "question", "msg msg-u")
    s.append("assistant", "final reply", "msg msg-a")
    s.append("done", "", "done")

    rebuilt = _ChatSlot("test-slot")
    rebuilt.messages = [dict(m) for m in s.messages if _build_message_entry(m) is not None]
    assert s.to_dict()["messages"] == rebuilt.to_dict()["messages"] == 2


def test_last_ts_skips_every_transient_role():
    from kiro_crew.dashboard.state import _TRANSIENT_ROLES

    for role in sorted(_TRANSIENT_ROLES):
        s = _slot(
            {"role": "assistant", "content": "reply", "ts": "t1"},
            {"role": role, "content": "x", "ts": "t2"},
        )
        assert s.to_dict()["last_ts"] == "t1", role


def test_last_ts_empty_when_only_transient_rows():
    s = _slot({"role": "done", "content": "", "ts": "t1"})
    assert s.to_dict()["last_ts"] == ""


def test_the_dashboard_unsaved_role_list_matches_the_save_path():
    # The dashboard refuses to take an unread watermark from a row the gateway
    # never saves; its copy of the role set must be this one.
    import re
    from pathlib import Path

    from kiro_crew.dashboard.state import _TRANSIENT_ROLES

    source = (
        Path(__file__).resolve().parents[1] / "website/src/hooks/unreadOnAttention.ts"
    ).read_text(encoding="utf-8")
    match = re.search(r"UNSAVED_ROLES[^=]*= new Set\(\[([^\]]*)\]\)", source)
    assert match, "UNSAVED_ROLES not found in unreadOnAttention.ts"
    assert set(re.findall(r"'([a-z_]+)'", match.group(1))) == set(_TRANSIENT_ROLES)


def test_the_dashboard_restart_notice_kinds_match_the_row_summary():
    # A boot's Trust row badges nothing live (the dashboard) and moves neither
    # `unread_ts` nor `last_activity_ts` (the slot row); both read one kind set.
    import re
    from pathlib import Path

    from kiro_crew.dashboard.system_notices import RESTART_NOTICE_KINDS

    source = (
        Path(__file__).resolve().parents[1] / "website/src/hooks/unreadOnAttention.ts"
    ).read_text(encoding="utf-8")
    match = re.search(r"const RESTART_NOTICE_KINDS\b[^=]*= new Set\(\[([^\]]*)\]\)", source)
    assert match, "RESTART_NOTICE_KINDS not found in unreadOnAttention.ts"
    assert set(re.findall(r"'([a-z_]+)'", match.group(1))) == set(RESTART_NOTICE_KINDS)


def test_the_restart_notice_rows_move_neither_unread_nor_activity():
    s = _slot(
        {"role": "user", "content": "Check the job.", "ts": "2026-12-02T05:00:00+00:00"},
        {"role": "assistant", "content": "On it.", "ts": "2026-12-02T05:00:01+00:00"},
        {
            "role": "system",
            "content": "Trust mode is still on: Kiro Crew restarted without being stopped.",
            "ts": "2026-12-02T06:00:00+00:00",
            "meta": {"kind": "trust_kept_notice", "approval_mode": "trust"},
        },
        {
            "role": "system",
            "content": "Read mode was turned off because Kiro Crew restarted.",
            "ts": "2026-12-02T06:00:01+00:00",
            "meta": {"kind": "trust_reset_notice", "approval_mode": "trust_reads"},
        },
    )
    d = s.to_dict()
    assert d["last_turn_ts"] == d["last_activity_ts"] == "2026-12-02T05:00:01+00:00"
    assert d["unread_ts"] == "2026-12-02T05:00:01+00:00"
    # The read watermark covers the rows, so a read clears them.
    assert d["last_ts"] == "2026-12-02T06:00:01+00:00"


def test_a_chat_with_only_restart_rows_is_ordered_by_its_creation():
    # Trust picked before the first message, then a restart: the rows are all the
    # boot's, so the list orders the chat by when it was made, never by the restart.
    s = _slot(
        {
            "role": "system",
            "content": "Trust mode is still on: Kiro Crew restarted without being stopped.",
            "ts": "2026-12-02T06:00:00+00:00",
            "meta": {"kind": "trust_kept_notice", "approval_mode": "trust"},
        },
    )
    s.created_at = "2026-12-02T05:00:00+00:00"
    d = s.to_dict()
    assert d["last_turn_ts"] == d["created"] == "2026-12-02T05:00:00+00:00"
    assert d["last_activity_ts"] == d["unread_ts"] == ""
    assert d["last_ts"] == "2026-12-02T06:00:00+00:00"


def test_the_legacy_kept_row_match_names_the_modes_a_chat_holds():
    from kiro_crew.dashboard import chat_trust_restart, system_notices

    assert system_notices._RESTART_NOTICE_MODES == set(chat_trust_restart._MODE_LABELS)
    # Any other system row carrying `approval_mode` is not a boot's row, and saved
    # meta of any JSON shape answers False rather than raising.
    for meta in (
        {"approval_mode": "normal"},
        {"kind": []},
        {"kind": {}, "approval_mode": ["trust"]},
    ):
        assert not system_notices.is_restart_notice("system", meta)


def test_a_kept_row_an_earlier_release_wrote_moves_neither_unread_nor_activity():
    # Written with `approval_mode` and no `kind`: the transcripts of the chats this
    # is for hold such rows from every restart before the kind existed.
    s = _slot(
        {"role": "assistant", "content": "On it.", "ts": "2026-12-02T05:00:01+00:00"},
        {
            "role": "system",
            "content": "Trust mode is still on: Kiro Crew restarted without being stopped.",
            "ts": "2026-12-02T06:00:00+00:00",
            "meta": {"approval_mode": "trust"},
        },
    )
    d = s.to_dict()
    assert d["last_turn_ts"] == d["last_activity_ts"] == "2026-12-02T05:00:01+00:00"
    assert d["unread_ts"] == "2026-12-02T05:00:01+00:00"
    assert d["last_ts"] == "2026-12-02T06:00:00+00:00"


def test_prompt_preview_truncation():
    long_text = "x" * 300 + "\n[OPTIONS: A | B]"
    s = _slot({"role": "assistant", "content": long_text, "ts": "t1"})
    d = s.to_dict()
    assert len(d["prompt_preview"]) == 241  # 240 + "…"
    assert d["prompt_preview"].endswith("…")


def test_queue_depth_zero_when_no_queue():
    s = _slot({"role": "assistant", "content": "Done. What next?", "ts": "t1"})
    d = s.to_dict()
    assert d["queue_depth"] == 0


def test_queue_depth_reflects_queued_prompts():
    # A finished turn (assistant last) with prompts queued behind it: the Board
    # must see queue_depth so it can show the session in Working, not Your Turn.
    s = _slot({"role": "assistant", "content": "Done.", "ts": "t1"})
    s.queue_append("next prompt")
    s.queue_append("and another")
    d = s.to_dict()
    assert d["queue_depth"] == 2


# ── interrupted ──
# The transcript-evidence flag behind the composer's Resume button, surfaced on
# the summary so the sidebar can stop rendering a goal-loop session as actively
# working while it actually sits dead until resumed. Must mirror
# chat_handlers._is_interrupted (same scan — see state.is_turn_interrupted).


def test_interrupted_trailing_error_after_assistant():
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {"role": "assistant", "content": "starting…", "ts": "t2"},
        {"role": "error", "content": "The model failed to generate a response", "ts": "t3"},
    )
    d = s.to_dict()
    assert d["interrupted"] is True


def test_interrupted_unanswered_user_row():
    # A gateway restart mid-turn writes no error row; the unanswered user row is
    # the only evidence.
    s = _slot({"role": "user", "content": "do the thing", "ts": "t1"})
    d = s.to_dict()
    assert d["interrupted"] is True


def test_not_interrupted_on_clean_finish():
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {"role": "assistant", "content": "done", "ts": "t2"},
    )
    d = s.to_dict()
    assert d["interrupted"] is False


_QUIET_META = {"tool_call_id": "b", "tool_name": "nothing_to_do", "mcp_server": "kirocrew-core"}


def test_not_interrupted_after_a_quiet_end():
    # A `nothing_to_do` turn ends on its tool row: [user, tool, tool] is the
    # same tail a mid-turn crash leaves, so the directive's persisted TRUSTED
    # identity plus the runner's `ends_turn` stamp is what tells the two apart.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {"role": "tool", "content": "🔧 gh pr view", "ts": "t2", "meta": {"tool_call_id": "a"}},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t3",
            "meta": {**_QUIET_META, "ends_turn": True},
        },
    )
    assert s.to_dict()["interrupted"] is False


def test_a_refused_quiet_end_is_still_interrupted():
    # Same identity, no `ends_turn`: the applier refused (a person opened the
    # turn), so the turn is unanswered and Resume stays offered.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": dict(_QUIET_META),
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_quiet_end_followed_by_more_tool_work_does_not_close_the_turn():
    # The model broke the contract (a tool call after nothing_to_do) and the
    # gateway then died: the quiet-end row is not the last act, so the tail
    # reads as interrupted and Resume is offered.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {**_QUIET_META, "ends_turn": True},
        },
        {"role": "tool", "content": "🔧 gh pr view", "ts": "t3", "meta": {"tool_call_id": "c"}},
    )
    assert s.to_dict()["interrupted"] is True


def test_a_settled_quiet_end_followed_by_more_tool_work_is_not_interrupted():
    # Same contract violation, but this turn settled normally: the clean settle
    # path stamped `meta.quiet_end_settled` on the quiet-end row
    # (`turn_settle._mark_quiet_end_settled`) with this turn's newest tool row's
    # own ts. The turn is over, so Resume is not offered.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {
                **_QUIET_META,
                "ends_turn": True,
                "quiet_end_settled": True,
                "quiet_end_settled_ts": "t3",
            },
        },
        {
            "role": "tool",
            "content": "🔧 gh pr view",
            "ts": "t3",
            "meta": {"tool_call_id": "c"},
        },
    )
    assert s.to_dict()["interrupted"] is False


def test_a_settled_quiet_end_does_not_settle_a_later_turn_cut_off():
    # Turn N settled on its quiet-end row naming its newest tool row (ts "t4").
    # Turn N+1 reuses the queued user row, runs its own tool and is cut off.
    # Its tool row reuses the provider's call id "c" (DeepSeek numbers calls
    # ``call_0``, ``call_1`` again per turn), so only the row's own ts can tell
    # it from the older one: the newest tool row is "t5", not "t4", the mark
    # cannot settle the cut-off turn, and Resume stays offered.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {"role": "user", "content": "queued", "ts": "t2"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t3",
            "meta": {
                **_QUIET_META,
                "ends_turn": True,
                "quiet_end_settled": True,
                "quiet_end_settled_ts": "t4",
            },
        },
        {"role": "tool", "content": "🔧 gh pr view", "ts": "t4", "meta": {"tool_call_id": "c"}},
        {"role": "tool", "content": "🔧 edit", "ts": "t5", "meta": {"tool_call_id": "c"}},
    )
    assert s.to_dict()["interrupted"] is True


def test_a_quiet_end_cut_off_by_closing_the_chat_stays_interrupted():
    # Closing the chat during the later tool work stamps `meta.turn_end` on the
    # newest row (`_mark_turn_end`), but never `quiet_end_settled`: the close
    # cut the turn off, so Resume stays offered.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {**_QUIET_META, "ends_turn": True},
        },
        {
            "role": "tool",
            "content": "🔧 gh pr view",
            "ts": "t3",
            "meta": {"tool_call_id": "c", "turn_end": True},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_failed_turn_marked_turn_end_stays_interrupted():
    # `_mark_turn_end` stamps the error row too when a turn fails; an error is
    # not a settled end, so Resume stays offered.
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {"role": "assistant", "content": "starting…", "ts": "t2"},
        {
            "role": "error",
            "content": "The model failed to generate a response",
            "ts": "t3",
            "meta": {"turn_end": True},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_failed_turn_with_a_flushed_file_change_row_marked_turn_end_stays_interrupted():
    # A failed turn with file changes: the flush appends a content-less
    # assistant row after the error, and `_mark_turn_end` stamps that newest
    # row. The mark must not hide the error row below it.
    s = _slot(
        {"role": "user", "content": "edit the file", "ts": "t1"},
        {"role": "assistant", "content": "starting…", "ts": "t2"},
        {"role": "error", "content": "The model failed to generate a response", "ts": "t3"},
        {
            "role": "assistant",
            "content": "",
            "ts": "t4",
            "meta": {"turn_end": True, "file_changes": []},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_failed_turn_after_a_quiet_end_and_later_tool_work_stays_interrupted():
    # Quiet end, later tool work, then the turn fails before any reply text:
    # the flush appends a content-less assistant row after the error and the
    # runner stamps it. The error must still decide the turn.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {
                **_QUIET_META,
                "ends_turn": True,
                "quiet_end_settled": True,
                "quiet_end_settled_ts": "t3",
            },
        },
        {"role": "tool", "content": "🔧 edit", "ts": "t3", "meta": {"tool_call_id": "c"}},
        {"role": "error", "content": "The model failed to generate a response", "ts": "t4"},
        {
            "role": "assistant",
            "content": "",
            "ts": "t5",
            "meta": {"turn_end": True, "file_changes": []},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_previous_settled_heartbeats_mark_does_not_settle_the_next_failed_one():
    # A heartbeat that settled on its quiet-end row carries `quiet_end_settled`.
    # The next heartbeat starts with no opener row, runs a tool and fails: the
    # older mark is behind a tool row, so it cannot settle the newer turn.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {
                **_QUIET_META,
                "ends_turn": True,
                "quiet_end_settled": True,
                "quiet_end_settled_ts": "t3",
            },
        },
        {"role": "tool", "content": "🔧 edit", "ts": "t3", "meta": {"tool_call_id": "c"}},
        {
            "role": "error",
            "content": "The model failed to generate a response",
            "ts": "t4",
            "meta": {"turn_end": True},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_a_failed_turn_opened_by_a_subagent_after_a_settled_turn_stays_interrupted():
    # The previous turn settled after a quiet end and later tool work; a
    # drained sub-agent completion then opens the next turn, and that turn
    # fails before any reply. The older mark must not settle the newer turn.
    s = _slot(
        {"role": "user", "content": "first", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 @kirocrew-core/nothing_to_do",
            "ts": "t2",
            "meta": {
                **_QUIET_META,
                "ends_turn": True,
                "quiet_end_settled": True,
                "quiet_end_settled_ts": "t3",
            },
        },
        {"role": "tool", "content": "🔧 gh pr view", "ts": "t3", "meta": {"tool_call_id": "c"}},
        {"role": "subagent", "content": "sub-agent finished", "ts": "t4"},
        {
            "role": "error",
            "content": "The model failed to generate a response",
            "ts": "t5",
            "meta": {"turn_end": True},
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_quiet_end_needs_the_trusted_identity_not_the_title():
    # A shell row whose TITLE names the tool has no `_meta.kiro` identity and
    # must not close the turn.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 echo nothing_to_do",
            "ts": "t2",
            "meta": {"tool_call_id": "a"},
        },
    )
    assert s.to_dict()["interrupted"] is True
    # ...and the right name on a foreign server is a foreign tool.
    s = _slot(
        {"role": "user", "content": "patrol", "ts": "t1"},
        {
            "role": "tool",
            "content": "🔧 nothing_to_do",
            "ts": "t2",
            "meta": {
                "tool_call_id": "a",
                "tool_name": "nothing_to_do",
                "mcp_server": "other-mcp",
                "ends_turn": True,
            },
        },
    )
    assert s.to_dict()["interrupted"] is True


def test_not_interrupted_after_deliberate_stop():
    # Pressing Stop ENDS the turn — same [user, stop_event] tail as a crash, but
    # the stop card must win.
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {
            "role": "system",
            "content": "stopped",
            "cls": json.dumps({"kind": "stop_event"}),
            "ts": "t2",
        },
    )
    d = s.to_dict()
    assert d["interrupted"] is False


def test_not_interrupted_while_running():
    # A trailing error belongs to a superseded turn once a new one is in
    # flight; the live status already tells the truth. `running` reads only
    # `task.done()`, so a plain stub keeps the test loop-free (nothing to
    # close, no ResourceWarning leaking into later tests on assert failure).
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {"role": "error", "content": "transient", "ts": "t2"},
    )
    s.task = SimpleNamespace(done=lambda: False)
    d = s.to_dict()
    assert d["interrupted"] is False


def test_interrupted_inject_successor_outranks_older_stop():
    s = _slot(
        {"role": "user", "content": "first", "ts": "t1"},
        {
            "role": "system",
            "content": "stopped",
            "cls": json.dumps({"kind": "stop_event"}),
            "ts": "t2",
        },
        {
            "role": "inject",
            "content": "continue queued work",
            "ts": "t3",
            "meta": {"injectKind": "recovery"},
        },
        {"role": "tool", "content": "read complete", "ts": "t4"},
    )

    assert s.to_dict()["interrupted"] is True


def test_halted_hook_inject_is_not_interrupted():
    # A Stop-hook halt card is appended as ``inject`` but dispatched nothing, so
    # the deliberately halted run must not read as interrupted.
    s = _slot(
        {"role": "user", "content": "first", "ts": "t1"},
        {"role": "assistant", "content": "done", "ts": "t2"},
        {"role": "inject", "content": "Stop hook halted #3", "ts": "t3"},
    )

    assert s.to_dict()["interrupted"] is False


def test_interrupted_scan_tolerates_non_string_cls():
    # A row whose persisted `cls` is object-valued (foreign writer / corrupted
    # transcript) must not crash the summary scan — `to_dict()` runs on every
    # slots push and at gateway startup, so a TypeError here aborts snapshots.
    # The predicate treats such a row as not-a-stop and the scan continues.
    s = _slot(
        {"role": "user", "content": "do the thing", "ts": "t1"},
        {"role": "system", "content": "odd row", "cls": {"kind": "stop_event"}, "ts": "t2"},
    )
    d = s.to_dict()
    # The object-valued cls is NOT recognized as a stop card, so the unanswered
    # user row makes the transcript read interrupted.
    assert d["interrupted"] is True
