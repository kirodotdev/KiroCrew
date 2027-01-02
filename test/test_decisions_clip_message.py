"""What the decision points send of a new message longer than their cap."""

from __future__ import annotations

import pytest
from credential_cut_cases import CJK, CUT_CORPUS, spans_of

from kiro_crew.decisions import points
from kiro_crew.decisions.points import (
    memory_recall,
    message_steer,
    model_route,
    skills_select,
    work_size,
)

CAP = 2000
JOIN = " \u2026 "

#: Where the start's cut falls in a message of ``"w "`` words over :data:`CAP`.
HEAD_END = 1499
#: Characters the end keeps when the start is cut at :data:`HEAD_END`.
TAIL_ROOM = CAP - HEAD_END - len(JOIN)

POINT_EXCERPTS = [
    lambda text: skills_select.build_state_rows(text, [{"key": "k", "description": "d"}], [])[
        "message"
    ],
    lambda text: memory_recall.build_state(text, [{"key": "a", "snippet": "s"}])["message"],
    lambda text: model_route.build_state(text)["message"],
    lambda text: message_steer.build_state(text)["message"],
    lambda text: work_size.build_state(text)["message"],
]
POINTS = ["skills.select", "memory.recall", "model.route", "message.steer", "work.size"]
EXCERPTS = pytest.mark.parametrize("excerpt", POINT_EXCERPTS, ids=POINTS)


def _parts(sent: str) -> tuple[str, str]:
    assert len(sent) <= CAP
    assert sent.count(JOIN) == 1, "the start and the end are not joined by one mark"
    head, tail = sent.split(JOIN)
    return head, tail


def _parts_a_key(excerpt, message: str, start: int, end: int) -> bool:
    """Whether a cut of *message* falls inside the key at ``message[start:end]``."""
    head, tail = _parts(excerpt(message))
    assert message.startswith(head) and message.endswith(tail)
    return start < len(head) < end or start < len(message) - len(tail) < end


@EXCERPTS
@pytest.mark.parametrize("text", [None, "", "short ask", "x" * CAP])
def test_a_message_that_fits_is_sent_as_it_is(excerpt, text):
    assert excerpt(text) == (text or "")


@EXCERPTS
def test_one_character_over_the_cap_sends_the_start_and_the_end(excerpt):
    text = ("w " * CAP)[: CAP + 1]
    head, tail = _parts(excerpt(text))
    assert text.startswith(head) and text.endswith(tail)
    assert len(head) + len(tail) < len(text), "the start and the end share no text"


@EXCERPTS
def test_the_ask_after_a_long_paste_is_sent(excerpt):
    paste = "".join(
        f"10:{i % 60:02d}:11Z worker-3 INFO batch id={i} rows=500 ok\n" for i in range(80)
    )
    ask = "Which skill should look at why batch 41 was slow?"
    head, tail = _parts(excerpt("Here is the log:\n" + paste + ask))
    assert head.startswith("Here is the log:") and tail.endswith(ask)


@pytest.mark.parametrize("limit", range(0, 12))
def test_no_cap_is_overrun(limit):
    assert len(points.clip_message("w " * 50, limit)) <= limit


@EXCERPTS
def test_neither_cut_keeps_part_of_a_key(excerpt):
    for case, text in CUT_CORPUS:
        _neither_cut_keeps_part_of_a_key(excerpt, case, text)


def _neither_cut_keeps_part_of_a_key(excerpt, case, text):
    for start, end in spans_of(text):
        for place in sorted({start + 1, (start + end) // 2, end - 1}):
            assert place < HEAD_END, (case, "a key too long to place at the start's cut")
            before = ("w " * HEAD_END)[: HEAD_END - place - 1] + "\n"
            message = before + text + "\n" + " w" * 400
            at = len(before)
            assert not _parts_a_key(excerpt, message, at + start, at + end), (case, "start", place)
            after = TAIL_ROOM - (len(text) - place)
            if after < 0:
                continue
            before = "w " * 1000 + "\n"
            message = before + text + ("\n" + " w" * after)[:after]
            at = len(before)
            assert not _parts_a_key(excerpt, message, at + start, at + end), (case, "end", place)


@EXCERPTS
@pytest.mark.parametrize("char", ["\u00e9", CJK[0], "\U0001f600"])
def test_a_character_past_ascii_at_either_cut_is_kept_whole(excerpt, char):
    text = "w " * 740 + char * 40 + " w" * 300 + char * 40 + " w" * 240
    sent = excerpt(text)
    head, tail = _parts(sent)
    assert sent.encode("utf-8").decode("utf-8") == sent
    assert text.startswith(head) and text.endswith(tail)
    assert head.endswith(char) and tail.startswith(char), "a cut falls in each run"


def test_only_what_the_gate_reads_of_a_longer_message_is_cut_for_its_end(monkeypatch):
    read = []

    def cut_tail(text, limit):
        read.append(len(text))
        return text[len(text) - limit :]

    monkeypatch.setattr(points, "cut_tail", cut_tail)
    bound = points.MAX_UNCLIPPED_SCAN_CHARS
    for size in (CAP + 1, bound, bound + 1, 100 * bound):
        points.clip_message(("w " * size)[:size], CAP)
    assert read == [CAP + 1, bound, bound, bound]
