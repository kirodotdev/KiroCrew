"""A string escaped deeper than the scan reads costs only itself, and is never sent.

``scan_text.readings`` undoes 16 levels of JSON's escapes. A backslash spelled as
``\\u005c`` adds five characters a level, so a page, a message or a memory can go past that
in a hundred characters. Refusing the request for it would let one short string stop every
decision that holds it. The run of text that holds it is left out instead, and everything
beside it is scanned and sent. Every case here goes through ``gate.decide`` or the redactor
a point sends with.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from test_decisions_gate import consent  # noqa: F401 - fixture
from test_decisions_gate import install_impl  # noqa: F401 - fixture
from test_decisions_gate import log_home  # noqa: F401 - fixture
from test_decisions_gate import POINT, QUESTIONS, _config

from kiro_crew.computer_use.desktop_agent import addressed
from kiro_crew.decisions import gate
from kiro_crew.decisions.points import (
    compaction_keep,
    memory_recall,
    message_steer,
    model_route,
    nudge_wake,
    skills_select,
)
from kiro_crew.decisions.types import Choice, Noul, Score
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

#: ``scan_text``'s own, spelled here because main has no such module to import them from.
MAX_LEVELS, UNREAD = 16, "[escaped too deep to read]"

KEY = "AIza" + synth(35, ALNUM, 5)
NEAR, AFTER = "the words before", "the words after"

#: One more level, spelled each way. The mixed one doubles three times and spells the rest.
SPELLINGS = {
    "doubled": lambda text, _level: text.replace("\\", "\\\\"),
    "spelled": lambda text, _level: text.replace("\\", "\\u005c"),
    "mixed": lambda text, level: text.replace("\\", "\\\\" if level % 6 == 2 else "\\u005c"),
}
#: 40 doubled levels are 2**39 backslashes, which no text holds.
CASES = [
    pytest.param(SPELLINGS[name], level, id=f"{name}-{level}")
    for name in SPELLINGS
    for level in (15, 16, 17, 40)
    if (name, level) != ("doubled", 40)
]
READ = [case for case in CASES if case.values[1] <= MAX_LEVELS]
UNREADABLE = [case for case in CASES if case.values[1] > MAX_LEVELS]


def _escaped(spelling, level: int, inner: str) -> str:
    """*inner* behind a newline, with *level* levels of escapes to undo."""
    text = "\\n" + inner
    for at in range(2, level + 1):
        text = spelling(text, at)
    return text


class _Words:
    def __init__(self, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text


#: Every place a text that somebody else wrote can stand: ``text -> (state, questions, unclipped)``.
PLACES = {
    "state value": lambda text: ({"text": text}, QUESTIONS, ""),
    "whole state": lambda text: (text, QUESTIONS, ""),
    "history": lambda text: (
        {"message": "hi", "history": [{"role": "user", "text": text}]},
        QUESTIONS,
        "",
    ),
    "tuple": lambda text: ({"steps": ("ok", text)}, QUESTIONS, ""),
    "no string": lambda text: ({"text": _Words(text)}, QUESTIONS, ""),
    "option description": lambda text: (
        {"goal": "g"},
        [Choice(id="value", prompt="which?", options=["v0", "v1"], criteria={"v0": text})],
        "",
    ),
}
#: What makes the question itself, so there is no question without it.
MAKES_THE_QUESTION = {
    "name": lambda text: ({"read": {text: "1"}}, QUESTIONS),
    "prompt": lambda text: ({"goal": "g"}, [Noul(id="until", prompt=text)]),
    "option": lambda text: (
        {"goal": "g"},
        [Choice(id="v", prompt="which?", options=[text, "other"])],
    ),
    "yes means": lambda text: ({"goal": "g"}, [Noul(id="ok", prompt="ok?", true_means=text)]),
    "level": lambda text: ({"goal": "g"}, [Score(id="s", prompt="how?", levels=[text, "high"])]),
}


class _Listens:
    """A provider that keeps what it was asked and answers nothing usable."""

    def __init__(self) -> None:
        self.asked: list[tuple] = []

    async def ask(self, state, questions):
        self.asked.append((state, questions))
        return {}


@pytest.fixture
def decide(install_impl, log_home, consent):  # noqa: F811
    """``(what the provider got as one text or None, the refusal)`` for one request."""

    def _decide(state, questions, unclipped=""):
        oracle = install_impl(_Listens())
        before = len(log_home())
        asyncio.run(gate.decide(POINT, state, questions, config=_config(), unclipped=unclipped))
        rows = log_home()[before:]
        if not oracle.asked:
            return None, rows[0]["error"]
        got, asked = oracle.asked[0]
        return json.dumps([got, [vars(q) for q in asked]], default=str), None

    return _decide


@pytest.mark.parametrize("place", list(PLACES.values()), ids=list(PLACES))
@pytest.mark.parametrize(("spelling", "level"), UNREADABLE)
def test_only_the_string_past_the_bound_is_left_out(decide, place, spelling, level):
    text = f"{NEAR} {_escaped(spelling, level, KEY)} {AFTER}"
    sent, refusal = decide(*place(text))
    assert refusal is None
    assert NEAR in sent and AFTER in sent and UNREAD in sent
    assert KEY not in sent and KEY[4:20] not in sent and "u005c" not in sent


@pytest.mark.parametrize("place", list(PLACES.values()), ids=list(PLACES))
@pytest.mark.parametrize(("spelling", "level"), READ)
def test_a_string_inside_the_bound_is_read_to_the_end(decide, place, spelling, level):
    assert decide(*place(f"{NEAR} {_escaped(spelling, level, KEY)} {AFTER}")) == (
        None,
        gate.ERROR_SCRUBBED_CREDENTIAL,
    )
    sent, refusal = decide(*place(f"{NEAR} {_escaped(spelling, level, 'plain')} {AFTER}"))
    assert refusal is None
    assert UNREAD not in sent and "plain" in sent


@pytest.mark.parametrize("place", list(MAKES_THE_QUESTION.values()), ids=list(MAKES_THE_QUESTION))
@pytest.mark.parametrize(("spelling", "level"), CASES)
def test_a_question_is_not_asked_without_its_own_words(decide, place, spelling, level):
    sent, refusal = decide(*place(_escaped(spelling, level, "plain")))
    if level > MAX_LEVELS:
        assert (sent, refusal) == (None, gate.ERROR_SCRUBBED_SCAN_BOUND)
    else:
        assert refusal is None and "plain" in sent


#: Each point that clips a message, a page or speech: ``text -> the text it sends of it``.
CLIPS = {
    "skill message": lambda text: skills_select.build_state_rows(text, [], [])["message"],
    "mid-turn message": lambda text: message_steer.build_state(text)["message"],
    "routed message": lambda text: model_route.build_state(text)["message"],
    "recall question": lambda text: memory_recall.build_state(text, [])["message"],
    "speech": lambda text: addressed.request_state(
        text, last_line="", spoke_recently=False, front_app="", text_limit=2000
    )["utterance"],
}


@pytest.mark.parametrize("clip", list(CLIPS.values()), ids=list(CLIPS))
def test_a_point_s_clip_cannot_turn_one_into_plain_text(clip):
    """A clip could end inside the run, on escapes few enough to read or in the key."""
    deep = _escaped(SPELLINGS["spelled"], 40, KEY)
    for room in range(1, len(deep), 7):
        lead = "w " * 3000
        sent = clip(lead[: 2000 - room - room % 2] + deep + f" {AFTER}")
        assert "AIza" not in sent and "005c" not in sent and "w w" in sent, room


def test_a_name_that_starts_like_such_a_run_stays(decide):
    """Only the run goes: a skill offered as ``format`` keeps its name in the menu."""
    deep = "format" + _escaped(SPELLINGS["spelled"], 20, "x")
    text = f"{NEAR} {deep} {AFTER}"
    rows = [{"key": "format", "description": "Formats a file"}]
    questions = [Choice(id="v", prompt="Which?", options=["NONE", "format"])]
    sent, refusal = decide(skills_select.build_state_rows(text, rows, []), questions, text)
    assert refusal is None
    assert '"format"' in sent and NEAR in sent and "u005c" not in sent


def test_what_a_point_did_not_send_is_still_scanned(decide):
    deep = _escaped(SPELLINGS["spelled"], 40, "x")
    state = {"message": NEAR}
    assert decide(state, QUESTIONS, f"{NEAR} {deep}\n{KEY}") == (
        None,
        gate.ERROR_SCRUBBED_CREDENTIAL,
    )
    assert decide(state, QUESTIONS, f"{NEAR} {deep} {AFTER}")[1] is None


def test_a_point_s_own_request_goes_out_beside_one(decide):
    text = f"{NEAR} {_escaped(SPELLINGS['spelled'], 17, KEY)} {AFTER}"
    state = skills_select.build_state_rows(text, [], [])
    sent, refusal = decide(state, QUESTIONS, text)
    assert refusal is None and NEAR in sent and AFTER in sent and KEY not in sent


@pytest.mark.parametrize(
    "redacted",
    [compaction_keep.redacted, memory_recall.scrubbed, message_steer.redacted],
    ids=["compaction", "recalled", "running turn"],
)
@pytest.mark.parametrize(("spelling", "level"), UNREADABLE)
def test_a_point_that_replaces_keys_leaves_out_the_same_run(redacted, spelling, level):
    cleaned = redacted(f"{NEAR} {_escaped(spelling, level, KEY)} {AFTER}\n{KEY}", 1000)
    assert NEAR in cleaned and AFTER in cleaned and UNREAD in cleaned
    assert KEY not in cleaned and "u005c" not in cleaned
    assert "REDACTED" in cleaned, "a key beside it is still replaced"
    assert gate.scrub_reason({"text": cleaned}, []) is None


@pytest.mark.parametrize(("spelling", "level"), UNREADABLE)
def test_a_watched_comment_goes_without_the_run(spelling, level):
    text = f"{NEAR} {_escaped(spelling, level, KEY)} {AFTER}"
    item = nudge_wake.evidence_item("pr:o/r#1 by dev", nudge_wake.KIND_PR_COMMENT, 5.0, text)
    assert item is not None
    assert item["text"] == f"{NEAR} {UNREAD} {AFTER}"
    # With no words beside it the judge would read nothing, so a new one wakes the loop.
    refusals: dict[str, int] = {}
    alone = f" {_escaped(spelling, level, KEY)}\n"
    kind = nudge_wake.KIND_PR_COMMENT
    assert nudge_wake.evidence_item("pr:o/r#1 by dev", kind, 5.0, alone, refusals) is None
    assert refusals == {"scrubbed": 1, "scrubbed_fresh": 1}


@pytest.mark.parametrize(("spelling", "level"), UNREADABLE)
def test_a_memory_of_which_nothing_can_be_read_is_kept_not_judged(spelling, level):
    deep = _escaped(spelling, level, KEY)
    rows = [{"id": "a", "text": f" {deep} "}, {"id": "b", "text": f"{NEAR} {deep} {AFTER}"}]
    offered = memory_recall.screen_candidates(rows)
    assert [row["key"] for row in offered] == ["b"]
    assert memory_recall.surviving_rows(rows, offered, []) == [rows[0]]


def test_a_key_that_stands_partly_in_the_run_goes_with_it(decide):
    """The half beside the escapes would match no pattern."""
    deep = _escaped(SPELLINGS["spelled"], 20, "x")
    sent, refusal = decide({"text": f"{NEAR} {KEY[:22]}{deep}{KEY[22:]} {AFTER}"}, QUESTIONS)
    assert refusal is None
    assert KEY[:22] not in sent and KEY[22:] not in sent and NEAR in sent


def test_a_private_key_with_one_inside_is_not_sent(decide):
    """Both markers are read, and a run left out between them hides neither."""
    body = "\n".join(synth(64, ALNUM, seed) for seed in range(3))
    deep = _escaped(SPELLINGS["spelled"], 20, "x")
    # Assembled, so this file holds no key header.
    begin, end = (f"-----{edge} RSA " + "PRIVATE KEY-----" for edge in ("BEGIN", "END"))
    text = f"{NEAR}\n{begin}\n{body}\n{deep}\n{body}\n{end}"
    assert decide({"text": text}, QUESTIONS) == (None, gate.ERROR_SCRUBBED_CREDENTIAL)
    for redacted in (compaction_keep.redacted, memory_recall.scrubbed, message_steer.redacted):
        assert body.split("\n")[0] not in redacted(text, 5000)


def test_every_blank_that_ends_a_run_keeps_its_neighbours():
    from kiro_crew.decisions import scan_text

    assert (MAX_LEVELS, UNREAD) == (scan_text.MAX_LEVELS, scan_text.UNREAD)
    deep = _escaped(SPELLINGS["spelled"], 17, "x")
    text = f"\t{NEAR}\n\n{deep}\u00a0{AFTER}  {deep}\r\n"
    assert scan_text.without_unread(text) == (f"\t{NEAR}\n\n{UNREAD}\u00a0{AFTER}  {UNREAD}\r\n")


@pytest.mark.parametrize("deep", [True, False], ids=["past the bound", "inside it"])
@pytest.mark.parametrize("apart", [" ", ""], ids=["many runs", "one run"])
def test_the_cost_grows_with_the_text_and_no_faster(monkeypatch, deep, apart):
    """Characters the decoder is handed, not seconds: a fixed number of passes over it."""
    import kiro_crew.memory_v2 as memory
    from kiro_crew.decisions import scan_text

    read = 0
    real = memory.decode_json_escapes

    def _counted(text: str) -> str:
        nonlocal read
        read += len(text)
        return real(text)

    monkeypatch.setattr(memory, "decode_json_escapes", _counted)
    one = _escaped(SPELLINGS["spelled"], 40 if deep else 16, "x")
    text = apart.join([one] * (100_000 // len(one)))
    scan_text.sendable({"text": text}, [])
    # Once over the whole text, once over its runs, each at most this many levels.
    assert read <= 2 * (MAX_LEVELS + 1) * len(text)
