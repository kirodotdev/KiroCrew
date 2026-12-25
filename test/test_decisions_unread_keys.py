"""No decision point outside the browser puts a key where the gate cannot read it.

The gate reads some keys only at the start of a line or after a command word that starts
one. A request is JSON, so each field's own quote stands before its text, and a point can
put words before a text as well. For each such key of the credential detector's corpus,
each point builds its state (and its questions), and the real gate is asked about it: it
refuses the request, or the request does not hold the key.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from credential_cut_cases import CUT_CORPUS, spans_of

from kiro_crew import irq
from kiro_crew.computer_use.desktop_agent import addressed
from kiro_crew.decisions import gate, points
from kiro_crew.decisions.points import (
    compaction_keep,
    memory_recall,
    message_steer,
    model_route,
    nudge_wake,
    skills_select,
)

CAP = 700


def _unread() -> list[tuple[str, str, str]]:
    """``(id, text, key)`` where the gate reads the key in *text* and not in a JSON field, or
    not after other words."""
    out = []
    for case, text in CUT_CORPUS:
        for lead, words in (("start", ""), ("later", "Please look at this\n")):
            whole = words + text
            fields = (whole, f"alice commented: {whole}", f'"{whole}"')
            if any(gate.scrub_reason({"text": f}, []) is None for f in fields):
                out += [(f"{case}-{lead}", whole, whole[s:e]) for s, e in spans_of(whole)]
    return out


UNREAD = _unread()


def _parts(key: str, sent: str) -> bool:
    return any(w[i : i + 5] in sent for w in key.split() for i in range(max(1, len(w) - 4)))


def _history(text: str) -> tuple[Any, list, str]:
    rows = points.build_history(
        [{"role": "user", "content": text}], "now", history_budget_chars=4000
    )
    return {"message": "now", "history": rows}, [], "now"


def _clipped_history(text: str) -> tuple[Any, list, str]:
    """The turn the budget clips, its key before the clip."""
    return _history(f"{text}\n" + "and some more words " * 400)


def _skill_description(text: str) -> tuple[Any, list, str]:
    rows = skills_select.screen_candidates([{"key": "deploy", "description": text}])
    return skills_select.build_state("now", rows), skills_select.build_questions(rows), "now"


def _skill_name(text: str) -> tuple[Any, list, str]:
    """A name is an option of the question too, on a line of its own."""
    from kiro_crew.decisions.types import Choice

    rows = skills_select.screen_candidates([{"key": text, "description": "d"}])
    options = [Choice(id="pick", prompt="p", options=[row["key"] for row in rows])]
    return skills_select.build_state("now", rows), options, "now"


def _memory_text(text: str) -> tuple[Any, list, str]:
    rows = memory_recall.screen_candidates([{"id": "ep1", "text": text}])
    return memory_recall.build_state("now", rows), [], "now"


def _running_turn(role: str):
    def build(text: str) -> tuple[Any, list, str]:
        rows = [{"role": "user", "content": "go"}, {"role": role, "content": text}]
        request, activity = message_steer.running_turn_excerpts(rows, 4000)
        state = message_steer.build_state("now", running_message=request, activity=activity)
        return state, [], "now"

    return build


def _message(module: Any):
    def build(text: str) -> tuple[Any, list, str]:
        return module.build_state(text), [], text

    return build


def _compaction(field: str):
    def build(text: str) -> tuple[Any, list, str]:
        meta = {"tool_call_id": "t1", "input": text if field == "input" else "ls", "output": "x"}
        rows = [{"role": "user", "content": text if field == "message" else "go"}]
        rows += [{"role": "tool", "content": text if field == "tool" else "Run", "meta": meta}]
        rows += [{"role": "assistant", "content": "ok"}] * 12
        transcript = compaction_keep.build_transcript(rows)
        return compaction_keep.build_state(transcript, compaction_keep.STAGES[0]), [], ""

    return build


def _evidence(text: str) -> tuple[Any, list, str]:
    item = {"source": "s", "kind": nudge_wake.KIND_TRANSCRIPT_TAIL, "age_s": 1.0, "text": text}
    return nudge_wake.build_state("watch", evidence=[item]), [], ""


def _loop_text(field: str):
    def build(text: str) -> tuple[Any, list, str]:
        given = {field: text} if field != "instruction" else {}
        instruction = text if field == "instruction" else "watch"
        state = nudge_wake.build_state(instruction, **given)
        return state, nudge_wake.build_questions(**given), ""

    return build


def _label(form: str):
    """A check, workflow or author name (``irq.sanitize_label``) in the text that lists it."""

    def build(text: str) -> tuple[Any, list, str]:
        return _evidence(form.format(irq.sanitize_label(text)))

    return build


def _spoken(field: str):
    def build(text: str) -> tuple[Any, list, str]:
        given = {"last_line": "", "front_app": ""} | ({field: text} if field != "said" else {})
        said = text if field == "said" else "open it"
        state = addressed.request_state(said, spoke_recently=False, text_limit=CAP, **given)
        return state, [], "\n".join((said, *given.values()))

    return build


POINTS = {
    "history turn": _history,
    "clipped history turn": _clipped_history,
    "skill description": _skill_description,
    "skill name": _skill_name,
    "memory text": _memory_text,
    "running turn, text": _running_turn("assistant"),
    "running turn, tool": _running_turn("tool"),
    "new message, steer": _message(message_steer),
    "new message, route": _message(model_route),
    "compaction message": _compaction("message"),
    "compaction tool title": _compaction("tool"),
    "compaction tool input": _compaction("input"),
    "wake evidence": _evidence,
    "wake instruction": _loop_text("instruction"),
    "wake_when": _loop_text("wake_when"),
    "quiet_when": _loop_text("quiet_when"),
    "check name": _label("failing: CI / {}"),
    "author name": _label("{} commented: looks good"),
    "spoken words": _spoken("said"),
    "last line": _spoken("last_line"),
    "front app": _spoken("front_app"),
}


@pytest.mark.parametrize("point", list(POINTS))
def test_no_point_passes_the_gate_with_a_key(point: str) -> None:
    held = []
    for case, text, key in UNREAD:
        state, questions, unclipped = POINTS[point](text)
        if gate.scrub_reason(state, questions, unclipped=unclipped) is None:
            asked = [gate.question_texts(q) for q in questions]
            if _parts(key, json.dumps([state, asked], ensure_ascii=False)):
                held.append(case)
    assert sorted(set(held)) == []


@pytest.mark.parametrize("point", list(POINTS))
def test_each_point_does_send_its_text(point: str) -> None:
    state, questions, unclipped = POINTS[point]("Save it now")
    assert "Save it now" in json.dumps([state, [gate.question_texts(q) for q in questions]])
    assert gate.scrub_reason(state, questions, unclipped=unclipped) is None


def _names(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [*value, *(name for part in value.values() for name in _names(part))]
    return [name for part in value for name in _names(part)] if isinstance(value, list) else []


@pytest.mark.parametrize("point", list(POINTS))
def test_each_point_sends_its_text_as_a_value_alone(point: str) -> None:
    """No name of an entry and no id of a question holds a text, so none goes out unread.
    A skill's name is an option as well, and the gate reads every option."""
    state, questions, _unclipped = POINTS[point]("Save it now")
    assert not any("Save it now" in name for name in _names(state))
    assert not any("Save it now" in question.id for question in questions)


def test_the_corpus_has_keys_a_field_hides() -> None:
    assert len({case.rsplit("-", 1)[0] for case, _text, _key in UNREAD}) >= 5


def test_a_replaced_key_costs_the_history_only_what_is_sent() -> None:
    """The budget and the strip's count are of the text that goes out, so a turn whose key
    was replaced leaves its room to an older one."""
    turn = "docker login -u me -p Zq8Lm3Xv7Rt2Wq9Zq8Lm3 registry.example.com"
    rows = [{"role": "user", "content": "older words"}, {"role": "user", "content": turn}]
    trace: dict[str, Any] = {}
    history = points.build_history(rows, "now", history_budget_chars=len(turn), trace=trace)
    assert [row["text"] for row in history][1:] == ["older words"]
    assert "Zq8" not in history[0]["text"] and "\u2026" in history[0]["text"]
    assert trace == {"history_chars": sum(len(row["text"]) for row in history), "truncated": 0}
