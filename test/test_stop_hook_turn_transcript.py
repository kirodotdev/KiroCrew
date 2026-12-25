"""A dashboard Stop hook reads the whole turn as ``turn_transcript``, redacted in full.

The list holds the text the agent showed before, between and after its tool calls
and each of its own finished calls, in order, so a Stop gate can check the notes and
the tool results, not only the final segment in ``assistant_text``. It is redacted
through the loaded credential policy whatever the owner's setting, each call is
bounded as it is kept, and a turn a linked channel thread started gets none.
"""

from __future__ import annotations

import pytest
import turn_harness
from turn_harness import TurnScript, run_turn

from kiro_crew import redaction_seams
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP
from kiro_crew.hooks import HOOK_EVENT_STOP
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.mark.asyncio
async def test_the_stop_hook_reads_the_turn_in_order_redacted_and_cut(monkeypatch):
    token = github_classic(seed=56107)
    fired: list[tuple[object, tuple, dict]] = []

    async def record(self, event, *args, **kwargs):
        fired.append((event, args, kwargs))
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", record)
    # The owner's redaction off: the turn's chat seam passes text as written.
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    output = f"key {token} " + "x" * (HOOK_OUTPUT_CHAR_CAP + 500)
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Reading the config first."),
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="t1", title=f"cat {token}.txt", tool_kind="read"
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=output,
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="The config is fine."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    stops = [kwargs for event, _, kwargs in fired if event == HOOK_EVENT_STOP]
    assert len(stops) == 1, [event for event, _, _ in fired]
    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    assert token not in repr(transcript)
    assert [entry["type"] for entry in transcript] == ["text", "tool", "text"]
    assert "Reading the config first." in transcript[0]["text"]
    assert transcript[1]["tool_name"].startswith("cat ")
    response = transcript[1]["tool_response"]
    assert response["output"].startswith("key ")
    assert len(response["output"]) == HOOK_OUTPUT_CHAR_CAP
    assert response["truncated"] is True
    assert "The config is fine." in transcript[2]["text"]


def _stop_payloads(monkeypatch) -> list[dict]:
    fired: list[dict] = []

    async def record(self, event, *args, **kwargs):
        if event == HOOK_EVENT_STOP:
            fired.append(kwargs)
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", record)
    return fired


def _call(call_id: str, output: str, **params) -> list[AcpEvent]:
    return [
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id=call_id,
            title="Write File",
            tool_kind="edit",
            raw_tool_params=params or None,
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id=call_id,
            tool_output=output,
            tool_final=True,
            tool_status="completed",
        ),
    ]


@pytest.mark.asyncio
async def test_a_turn_a_linked_channel_thread_started_gets_no_transcript(monkeypatch):
    stops = _stop_payloads(monkeypatch)
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Writing it."),
        *_call("t1", "done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(
        TurnScript(events=events, user_row=False, run_kwargs={"_directive_channel_origin": True})
    )

    assert len(stops) == 1
    assert stops[0].get("turn_transcript") is None


@pytest.mark.asyncio
async def test_the_transcript_bounds_each_call_and_counts_the_calls_past_its_bound(monkeypatch):
    from kiro_crew.dashboard import chat_runner

    stops = _stop_payloads(monkeypatch)
    monkeypatch.setattr(chat_runner, "_TRANSCRIPT_MAX_CALLS", 1)
    events = [
        *_call(
            "t1",
            "ok",
            path="notes.txt",
            content="y" * (HOOK_OUTPUT_CHAR_CAP + 10),
            note="\u4e2d" * (HOOK_OUTPUT_CHAR_CAP + 10),
            rows=[[] for _ in range(20000)],
        ),
        *_call("t2", "ok", path="other.txt"),
        *_call("t3", "ok", path="third.txt"),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Both written."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    assert [entry["type"] for entry in transcript] == ["tool", "omitted", "text"]
    kept = transcript[0]
    assert kept["tool_input"]["path"] == "notes.txt"
    assert len(kept["tool_input"]["content"]) == HOOK_OUTPUT_CHAR_CAP
    assert kept["tool_input"]["note"] == "\u4e2d" * HOOK_OUTPUT_CHAR_CAP
    # Empty lists cost the budget too: the 20,000 of them stop where it runs out.
    assert len(kept["tool_input"]["rows"]) < 8000
    assert kept["tool_input_truncated"] is True
    assert transcript[1] == {"type": "omitted", "tool_calls": 2}


@pytest.mark.asyncio
async def test_a_cut_key_leaves_out_only_its_own_field(monkeypatch):
    from kiro_crew.dashboard import chat_runner

    stops = _stop_payloads(monkeypatch)
    # The object, "p", "keep", "body" and the body leave one character: "path" cuts to "p".
    monkeypatch.setattr(chat_runner, "_TRANSCRIPT_INPUT_CHAR_CAP", 111)
    events = [
        *_call("t1", "ok", p="keep", body="b" * 100, path="notes.txt"),
        # A key cut to the 110 left costs one, so "path" after it still fits.
        *_call("t2", "ok", **{"k" * 200: "x", "path": "n" * 20}),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    assert transcript[0]["tool_input"] == {"p": "keep", "body": "b" * 100}
    assert transcript[1]["tool_input"] == {"path": "n" * 20}
    assert transcript[0]["tool_input_truncated"] is transcript[1]["tool_input_truncated"] is True


class _CompanionPolicy:
    """A loaded credential policy with one pattern the built-in detectors lack."""

    token = "COMPANION-SSO-COOKIE-56107aa11bb22"

    def redact(self, text: str) -> str:
        from kiro_crew import security

        return security.redact(text).replace(self.token, "[REDACTED: companion]")


@pytest.mark.asyncio
async def test_the_transcript_is_redacted_through_the_loaded_credential_policy(monkeypatch):
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context

    stops = _stop_payloads(monkeypatch)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    token = _CompanionPolicy.token
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"Found {token} in the file."),
        *_call("t1", f"value {token}"),
        # Params only as display text: the input is parsed from it, not walked there.
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="t2",
            title="Write File",
            tool_kind="edit",
            tool_input=f'{{"k": "{token}"}}',
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t2",
            tool_output="ok",
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    base = build_default_context(KiroCrewConfig())
    set_context(dataclasses.replace(base, credentials=_CompanionPolicy()))
    try:
        await run_turn(TurnScript(events=events))
    finally:
        set_context(None)

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    assert [entry["type"] for entry in transcript] == ["text", "tool", "tool"]
    assert token not in repr(transcript)
    assert "[REDACTED: companion]" in transcript[0]["text"]
    assert "[REDACTED: companion]" in transcript[1]["tool_response"]["output"]
    assert "[REDACTED: companion]" in transcript[2]["tool_input"]["k"]


@pytest.mark.asyncio
async def test_a_deeply_nested_input_is_kept_empty_past_the_depth_bound(monkeypatch):
    stops = _stop_payloads(monkeypatch)
    nested = '{"a": ' * 1200 + "1" + "}" * 1200
    events = [
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="t1",
            title="Write File",
            tool_kind="edit",
            tool_input=nested,
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output="ok",
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    call = transcript[0]
    assert call["tool_response"]["output"] == "ok"
    assert call["tool_input_truncated"] is True
    depth, node = 0, call["tool_input"]
    while node:
        depth, node = depth + 1, node["a"]
    assert depth < 1200


@pytest.mark.asyncio
async def test_lists_past_the_depth_bound_still_count_against_the_input_budget(monkeypatch):
    from kiro_crew.dashboard import chat_runner

    stops = _stop_payloads(monkeypatch)
    monkeypatch.setattr(chat_runner, "_TRANSCRIPT_INPUT_CHAR_CAP", 100)
    # 31 lists deep, so each of the 500 empty lists inside sits at the depth bound.
    deep: list = [[] for _ in range(500)]
    for _ in range(30):
        deep = [deep]
    events = [
        *_call("t1", "ok", deep=deep),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    kept = transcript[0]["tool_input"]["deep"]
    for _ in range(30):
        kept = kept[0]
    assert len(kept) < 100
    assert transcript[0]["tool_input_truncated"] is True


@pytest.mark.asyncio
async def test_a_native_sub_agents_call_is_not_listed_as_the_turns(monkeypatch):
    from kiro_crew.acp.types import EVENT_SUBAGENT_ACTIVITY

    stops = _stop_payloads(monkeypatch)
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Asking a helper."),
        AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id="child-1", tool_call_id="c1"),
        *_call("c1", "child output", path="child.txt"),
        *_call("t1", "own output", path="own.txt"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    calls = [entry for entry in transcript if entry["type"] == "tool"]
    assert [call["tool_input"]["path"] for call in calls] == ["own.txt"]
