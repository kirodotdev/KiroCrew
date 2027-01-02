"""No decision request holds half of a surrogate pair, which its UTF-8 body cannot encode.

The page script counts a cap in UTF-16 units, so the cap can fall inside an emoji and leave
one half of it at the end of the kept text and the other at the start of the text after it.
A page's own text can hold such a half too, and so can a turn or a skill's name. The HTTP
client then refuses to build the request, and the decision is lost.

Each request goes past the real gate, and its body is built by the real provider mapping
and encoded by the real client library. Nothing is sent.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import test_browser_folded_names as _names
import test_browser_reflex as _reflex
import test_decisions_unread_keys as _points

from kiro_crew.browser_harness import frames
from kiro_crew.decisions import gate, impl_systemone
from kiro_crew.decisions.types import Choice, Noul

pick_seam = _names.pick_seam
seam = _names.seam
notes = _names.notes

MARK = "\u2026"
EMOJI = "\U0001f3b2"
HIGH, LOW = "\ud83c", "\udfb2"


def _body(state: Any, questions: list) -> str:
    """The body of the request as the client encodes it."""
    wire = impl_systemone._to_wire(state, "jev-latest", questions)
    return httpx.Request("POST", "https://decisions.example/v1", json=wire).content.decode("utf-8")


def _bodies(calls: list[dict]) -> str:
    assert calls, "the decision is asked for"
    return "\n".join(_body(call["state"], call["questions"]) for call in calls)


def _units(text: str, start: int, end: int | None = None) -> str:
    """``text.slice(start, end)`` in the page: the offsets count UTF-16 units."""
    raw = text.encode("utf-16-le", "surrogatepass")
    part = raw[2 * start : None if end is None else 2 * end]
    # One code unit at a time, as JSON carries a string the page cut inside a pair.
    escaped = "".join(f"\\u{part[i + 1]:02x}{part[i]:02x}" for i in range(0, len(part), 2))
    return json.loads(f'"{escaped}"')


def _page_cut(text: str, cap: int) -> dict[str, str]:
    return {"cutHead": _units(text, 0, cap), "cutAfter": _units(text, cap)}


def _emoji_at(offset: int, length: int = 400) -> str:
    words = ("word " * length)[:length]
    return words[:offset] + EMOJI + words[offset:]


def test_the_page_cut_leaves_a_half_at_the_cap() -> None:
    cut = _page_cut(_emoji_at(119), 120)
    assert cut["cutHead"][-1] == HIGH and cut["cutAfter"][0] == LOW
    with pytest.raises(UnicodeEncodeError):
        _body({"name": cut["cutHead"]}, [Noul(id="q", prompt="p")])


@pytest.mark.parametrize("offset", range(116, 123))
@pytest.mark.parametrize("where", _names.OUTLINE[:2])
def test_a_pick_is_asked_with_an_emoji_at_the_cap_of_a_name(pick_seam, tmp_path, where, offset):
    calls = _names._outline_calls(pick_seam, tmp_path, where, _page_cut(_emoji_at(offset), 120))
    assert "word word" in _bodies(calls) and "\ufffd" not in _bodies(calls)


@pytest.mark.parametrize("offset", range(116, 123))
@pytest.mark.parametrize("where", _names.LOOP[:4])
def test_the_loop_asks_with_an_emoji_at_the_cap_of_a_name(seam, tmp_path, where, offset):
    calls, result = _names._loop_calls(seam, tmp_path, where, _page_cut(_emoji_at(offset), 120))
    assert "word word" in _bodies(calls) and "\ufffd" not in _bodies(calls)
    json.dumps(result, ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize(("where", "cap"), [("text", 3000), ("read", 200)])
def test_the_loop_asks_with_an_emoji_at_the_cap_of_the_pages_text(seam, tmp_path, where, cap):
    for offset in range(cap - 4, cap + 3):
        text = _page_cut(_emoji_at(offset, cap + 300), cap)
        calls, result = _names._loop_calls(seam, tmp_path, where, text)
        assert "word word" in _bodies(calls) and "\ufffd" not in _bodies(calls), offset
        json.dumps(result, ensure_ascii=False).encode("utf-8")


def test_a_grid_cell_the_page_cut_inside_an_emoji_is_sent(seam, tmp_path):
    for offset in range(1, 41):
        cell = _units(_emoji_at(offset, 80), 0, 40)
        calls = _names._loop_calls(seam, tmp_path, "grid", cell)[0]
        assert MARK in _bodies(calls), offset


#: A half on its own, on either side of words, and two that spell one character.
HALVES = {
    "high": f"Save {HIGH} it",
    "low": f"{LOW} Save it",
    "end": f"Save it{HIGH}",
    "pair": f"Save {HIGH}{LOW} it",
}


@pytest.mark.parametrize("half", list(HALVES))
@pytest.mark.parametrize("where", [*_names.OUTLINE, *_names.OUTLINE_MORE])
def test_a_pick_is_asked_when_a_text_holds_a_half(pick_seam, tmp_path, where, half):
    sent = _bodies(_names._outline_calls(pick_seam, tmp_path, where, HALVES[half]))
    assert "Save" in sent and (EMOJI if half == "pair" else "\ufffd") in sent


@pytest.mark.parametrize("half", list(HALVES))
@pytest.mark.parametrize("where", [*_names.LOOP, *_names.LOOP_MORE])
def test_the_loop_asks_when_a_text_holds_a_half(seam, tmp_path, where, half):
    sent = _bodies(_names._loop_calls(seam, tmp_path, where, HALVES[half])[0])
    # A name of a mapping gets an alias, unless its halves came as one character.
    alias = where == "read_name" and half != "pair"
    assert '"name_0"' in sent if alias else "Save" in sent


@pytest.mark.parametrize("half", list(HALVES))
@pytest.mark.parametrize("where", _names.JUDGE)
def test_the_judge_is_asked_when_a_text_holds_a_half(
    seam, notes, tmp_path, monkeypatch, where, half
):
    calls = _names._judge_calls(seam, tmp_path, monkeypatch, where, HALVES[half])
    judged = [call for call in calls if any(q.id == "success" for q in call["questions"])]
    assert "Save" in _bodies(judged)


@pytest.mark.parametrize("point", list(_points.POINTS))
def test_every_other_point_can_be_encoded_past_the_gate(seam, point):
    for text in HALVES.values():
        state, questions, unclipped = _points.POINTS[point](text)
        seam.provider = _reflex.Provider(_reflex.judge())
        asked = questions or [Noul(id="done", prompt="p")]
        asyncio.run(gate.decide("browser.step", state, asked, unclipped=unclipped))
        assert "Save" in _bodies(seam.provider.calls), text


def test_an_option_and_its_rubric_keep_one_name(seam):
    seam.provider = _reflex.Provider(_reflex.judge())
    question = Choice(id="pick", prompt="p", options=[f"a{HIGH}", "b"], criteria={f"a{HIGH}": "x"})
    asyncio.run(gate.decide("browser.step", {"goal": "g"}, [question]))
    (sent,) = seam.provider.calls[0]["questions"]
    assert sent.options == ["a\ufffd", "b"] and sent.criteria == {"a\ufffd": "x"}


def test_a_request_with_no_half_reaches_the_provider_as_it_was_built(seam):
    seam.provider = _reflex.Provider(_reflex.judge())
    state, questions = {"goal": f"g {EMOJI}"}, [Noul(id="done", prompt="p")]
    asyncio.run(gate.decide("browser.step", state, questions))
    assert seam.provider.calls[0]["state"] is state
    assert seam.provider.calls[0]["questions"] is questions


def test_a_value_across_the_cap_is_found_on_the_page_and_shown_whole() -> None:
    long = frames.LongText(**dict(zip(("head", "after"), _page_cut(_emoji_at(119), 120).values())))
    assert long.whole() == _emoji_at(119)
    assert long.shown() == _emoji_at(119)[:119] + MARK
