"""A key inside JSON text is found at every level of escaping, whole or cut short.

A tool call's arguments are stored as JSON text, and an argument can hold JSON text
again. There a newline is a backslash and a letter, so a key that starts a line stands
right behind a letter and no pattern matches it. The gate reads each string with its
escapes undone level by level (``scan_text.readings``), and the points that replace keys
before they clip do the same (``scan_text.redact_readings``). The table below is every
escape, at 0 to 3 levels, whole and cut short, at each point that sends caller text.
"""

from __future__ import annotations

import base64
import json

import pytest

from kiro_crew.acp._dispatch_parts.session_update_parser import _build_tool_call_event
from kiro_crew.decisions import gate
from kiro_crew.decisions.points import (
    build_history,
    compaction_keep,
    memory_recall,
    message_steer,
    model_route,
    nudge_wake,
    skills_select,
)
from kiro_crew.decisions.types import Choice, Noul
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

GOOGLE = "AIza" + synth(35, ALNUM, 5)
PASSWORD = "password=" + synth(20, ALNUM, 7)
#: What stands right before the key, as one level of JSON writes it.
ESCAPES = {
    "newline": "\\n",
    "tab": "\\t",
    "carriage-return": "\\r",
    "unicode-newline": "\\u000a",
    "unicode-upper": "\\u000A",
    "quote": '\\"',
    "slash": "\\/",
}
BY_ESCAPE = pytest.mark.parametrize("escape", list(ESCAPES.values()), ids=list(ESCAPES))
BY_LEVEL = pytest.mark.parametrize("level", [0, 1, 2, 3])
BY_CUT = pytest.mark.parametrize("whole", [True, False], ids=["whole", "cut"])


def _text(escape: str, level: int, whole: bool, key: str = GOOGLE) -> str:
    """A tool's arguments holding *key* behind *escape*, *level* times inside JSON text."""
    inner = json.loads(f'"{escape}"') if level == 0 else None
    text = f"cat file{inner if inner is not None else escape}{key} end"
    if level:
        text = '{"command": "' + text + '"}'
        for _again in range(level - 1):
            text = json.dumps({"input": text})
    # Cut after the key: what is left is no JSON any more.
    return text if whole else text[: text.index(key) + len(key) + 1]


#: The points that replace a key and send the rest: ``text -> (what is sent, state)``.
def _compaction(text: str) -> dict:
    row = {"role": "tool", "content": text, "meta": {"tool_call_id": "t", "input": text}}
    transcript = compaction_keep.build_transcript([{"role": "user", "content": text}, row])
    return compaction_keep.build_state(transcript, compaction_keep.STAGES[0])


def _recalled(text: str) -> dict:
    snippet = memory_recall.scrubbed(text, memory_recall.MAX_SNIPPET_CHARS)
    return memory_recall.build_state("which?", [{"key": "m", "snippet": snippet}])


def _steered(text: str) -> dict:
    rows = [{"role": "user", "content": text}, {"role": "assistant", "content": text}]
    request, activity = message_steer.running_turn_excerpts(rows, 4000)
    return message_steer.build_state("stop", running_message=request, activity=activity)


REPLACES = {"compaction": _compaction, "recalled": _recalled, "running turn": _steered}

#: The points whose text the gate refuses whole.
REFUSES = {
    "skill message": lambda text: (skills_select.build_state_rows(text, [], []), []),
    "earlier turn": lambda text: (
        model_route.build_state(
            "hi", build_history([{"role": "user", "content": text}], history_budget_chars=2000)
        ),
        [],
    ),
    "recall question": lambda text: (memory_recall.build_state(text, []), []),
    "loop instruction": lambda text: (nudge_wake.build_state(text), []),
    "voice": lambda text: ({"utterance": text, "assistant_last_line": "", "front_app": ""}, []),
    "browser page text": lambda text: ({"goal": "g", "text": text, "steps": {"s0": "ok"}}, []),
    "browser facts": lambda text: ({"goal": "g", "facts": [text]}, []),
    "browser value": lambda text: (
        {"goal": "g"},
        [Choice(id="value", prompt="which?", options=["v0"], criteria={"v0": text})],
    ),
    "browser until": lambda text: ({"goal": "g"}, [Noul(id="until", prompt=text)]),
}


REPLACES_AT_A_LINE_START = (REFUSES["earlier turn"], REFUSES["loop instruction"])


@pytest.mark.parametrize("point", list(REPLACES.values()), ids=list(REPLACES))
@BY_ESCAPE
@BY_LEVEL
@BY_CUT
def test_a_point_that_replaces_keys_replaces_it(point, escape, level, whole):
    text = _text(escape, level, whole)
    state = point(text)
    assert GOOGLE not in json.dumps(state)
    assert "REDACTED" in json.dumps(state), "replaced, not dropped"
    assert gate.scrub_reason(state, []) is None


@pytest.mark.parametrize("point", list(REFUSES.values()), ids=list(REFUSES))
@BY_ESCAPE
@BY_LEVEL
@BY_CUT
def test_the_gate_refuses_every_other_point_s_text(point, escape, level, whole):
    state, questions = point(_text(escape, level, whole))
    line_start = level == 0 and json.loads(f'"{escape}"').isspace()
    if point in REPLACES_AT_A_LINE_START and line_start:
        # A real line break before the key: the field's quotes would hide it, so the point
        # replaces it before the gate reads (``credential_cut.without_unread_keys``).
        assert GOOGLE not in json.dumps(state)
        return
    assert gate.scrub_reason(state, questions) == gate.ERROR_SCRUBBED_CREDENTIAL


@BY_ESCAPE
@BY_LEVEL
@BY_CUT
def test_a_watched_item_holding_one_is_left_out(escape, level, whole):
    for kind in (nudge_wake.KIND_TRANSCRIPT_TAIL, nudge_wake.KIND_PR_COMMENT):
        text = _text(escape, level, whole)
        assert nudge_wake.evidence_item("session:chat-1", kind, 1.0, text) is None


@pytest.mark.parametrize("key", [PASSWORD, GOOGLE], ids=["password", "google"])
def test_a_multi_line_argument_goes_from_the_parser_to_the_request_without_its_key(key):
    """The path in full: the frame a harness sends, the stored row, the request."""
    frame = {
        "sessionUpdate": "tool_call",
        "title": "Write the env file",
        "kind": "execute",
        "toolCallId": "t0",
        "rawInput": {"command": f"cat > .env <<EOF\n{key}\nEOF", "cwd": "/w"},
    }
    stored = _build_tool_call_event(frame, {}).tool_input
    assert "\\n" in stored, "the arguments are stored as JSON text"
    value = key.removeprefix("password=")
    assert value not in stored, "the key is masked when the arguments are stored"
    row = {"role": "tool", "content": "Write", "meta": {"tool_call_id": "t0", "input": stored}}
    transcript = compaction_keep.build_transcript([{"role": "user", "content": "go"}, row])
    state = compaction_keep.build_state(transcript, compaction_keep.STAGES[0])
    assert value not in json.dumps(state)
    assert "cat > .env" in state["calls"][0]["input"], "the rest of the argument still goes"
    # And the gate refuses the arguments as the harness sent them, whoever hands them over.
    assert (
        gate.scrub_reason({"text": json.dumps(frame["rawInput"])}, [])
        == gate.ERROR_SCRUBBED_CREDENTIAL
    )


def test_a_key_past_the_clip_is_replaced_before_the_clip():
    """Clipping first would leave a fragment at the cut that no pattern matches."""
    room = compaction_keep.MAX_FIELD_CHARS
    head = '{"command": "' + "x " * ((room - 40) // 2)
    text = head + "\\n" + GOOGLE + '"}'
    cleaned = compaction_keep.redacted(text, room)
    assert "AIza" not in cleaned


def test_the_scrub_alone_never_clears_text_escaped_deeper_than_the_bound():
    """``decide`` takes such a run out first (``test_decisions_escape_depth.py``)."""
    from kiro_crew.decisions import scan_text

    deep = "\\" + "u005c" * (scan_text.MAX_LEVELS + 2) + "n"
    assert gate.scrub_reason({"text": deep}, []) == gate.ERROR_SCRUBBED_SCAN_BOUND


def test_text_inside_the_bound_is_read_to_the_end():
    text = "a\n" + GOOGLE
    for _level in range(6):
        text = json.dumps(text)
    assert gate.scrub_reason({"text": text}, []) == gate.ERROR_SCRUBBED_CREDENTIAL


@pytest.mark.parametrize(
    ("text", "read"),
    [
        ("a\\nb", "a\nb"),
        ("a\\\\nb", "a\\nb"),
        ('\\"x\\"', '"x"'),
        ("a\\/b", "a/b"),
        ("\\u0041\\u00e9", "A\u00e9"),
        ("\\ud83d\\ude00", "\U0001f600"),
        ("\\ud83dx", "\ufffdx"),
        ("x\\ude00", "x\ufffd"),
        ("\\u12", "\\u12"),
        ("\\u12 4z", "\\u12 4z"),
        ("\\d+\\s", "\\d+\\s"),
        ("tail\\", "tail\\"),
        ("plain", "plain"),
    ],
)
def test_one_level_is_undone_and_nothing_else(text, read):
    from kiro_crew.decisions import scan_text

    # ascii: half a surrogate pair in a failure report breaks the test runner itself.
    assert ascii(next(scan_text.readings(text), text)) == ascii(read)


def test_clean_text_with_escapes_passes_unchanged():
    text = '{"path": "C:\\\\new\\\\temp", "find": "\\\\bword\\\\b", "say": "one\\ntwo"}'
    assert gate.scrub_reason({"text": text}, []) is None
    assert compaction_keep.redacted(text, 1000) == text


def test_a_state_that_holds_itself_is_refused():
    state: dict = {"text": "hi"}
    state["again"] = state
    assert gate.scrub_reason(state, []) == gate.ERROR_SCRUBBED_SCAN_FAILED


def test_an_encoded_run_is_read_once_per_text_not_once_per_reading():
    """The scanner's decode allowance is spent per text, so each level is its own text."""
    from kiro_crew.security.redaction_structured.encoded import DECODE_BUDGET

    words = ("plain words and more words. " * 6000)[: DECODE_BUDGET * 7 // 16]
    run = base64.b64encode(words.encode()).decode()
    # Two runs fit one reading; the same two read twice in one text would not.
    assert len(run) < DECODE_BUDGET < 2 * len(run)
    text = f"{run} and\\n{run} end"
    assert gate.scrub_reason({"text": text}, []) is None
