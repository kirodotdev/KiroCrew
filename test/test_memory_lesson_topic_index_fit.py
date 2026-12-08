"""``memory_lesson_topic_index.render``: every topic line that fits is shown.

Pinned: a topic line that does not fit is skipped and a later, shorter one that
fits is shown, in the topics' own order; the "more" line is written exactly when
left-out rules remain that no shown topic names, counts them, and always fits (a
topic line is skipped when the "more" line needs its room); room for the "more"
line is held back only while such rules remain; an index that fits whole is
unchanged; the text never passes its cap.
"""

from __future__ import annotations

import pytest

from kiro_crew import memory_lesson_topic_index as ti

_BIG = ti.Topic(keys=[f"a{i}" for i in range(6)], label=("configuration", "infrastructure", "auth"))
_MID = ti.Topic(keys=[f"b{i}" for i in range(5)], label=("git", "push"))
_SMALL = ti.Topic(keys=[f"c{i}" for i in range(4)], label=("sql", "db"))
_BIG_LINE = "- configuration, infrastructure, auth: 6 rules"
_MID_LINE = "- git, push: 5 rules"
_SMALL_LINE = "- sql, db: 4 rules"


def _more(count: int) -> str:
    return ti._MORE_LINE.format(count=count)


def _size(*lines: str) -> int:
    return len(ti.INDEX_HEADER) + sum(len(line) + 1 for line in lines)


class TestRenderKeepsWhatFits:
    def test_a_line_that_does_not_fit_is_skipped_and_a_later_one_is_shown(self):
        cap = _size(_MID_LINE, _SMALL_LINE, _more(6))
        assert _size(_BIG_LINE, _more(9)) > cap
        text, shown = ti.render([_BIG, _MID, _SMALL], 15, cap)
        assert shown == [_MID, _SMALL]
        assert text == "\n".join([ti.INDEX_HEADER, _MID_LINE, _SMALL_LINE, _more(6)])
        assert len(text) == cap

    def test_the_shown_lines_keep_the_topics_order(self):
        cap = _size(_BIG_LINE, _SMALL_LINE)
        text, shown = ti.render([_BIG, _MID, _SMALL], 15, cap + len(_more(5)) + 1)
        assert shown == [_BIG, _SMALL]
        assert text.splitlines()[1:] == [_BIG_LINE, _SMALL_LINE, _more(5)]

    def test_nothing_renders_when_no_line_fits(self):
        assert ti.render([_BIG, _MID], 11, _size(_MID_LINE) - 1) == ("", [])


class TestRenderMoreLine:
    def test_no_room_is_held_back_when_every_left_out_rule_is_named(self):
        cap = _size(_MID_LINE)
        text, shown = ti.render([_MID], 5, cap)
        assert shown == [_MID]
        assert text == ti.INDEX_HEADER + "\n" + _MID_LINE
        assert ti.render([_MID], 5, cap - 1) == ("", [])

    def test_the_more_line_counts_the_rules_no_shown_topic_names(self):
        text, shown = ti.render([_BIG, _MID, _SMALL], 20, 1500)
        assert shown == [_BIG, _MID, _SMALL]
        assert text.splitlines()[-1] == _more(5)

    def test_the_more_line_is_not_written_when_nothing_is_left(self):
        text, _ = ti.render([_BIG, _MID, _SMALL], 15, 1500)
        assert "more rules" not in text

    def test_a_line_is_skipped_when_the_more_line_needs_its_room(self):
        cap = _size(_MID_LINE, _more(20 - 5))
        assert cap < _size(_MID_LINE, _SMALL_LINE, _more(20 - 9))
        text, shown = ti.render([_MID, _SMALL], 20, cap)
        assert shown == [_MID]
        assert text == "\n".join([ti.INDEX_HEADER, _MID_LINE, _more(15)])
        assert len(text) <= cap

    def test_a_cap_that_fits_no_line_with_the_more_line_renders_nothing(self):
        assert ti.render([_MID], 9, _size(_MID_LINE)) == ("", [])


class TestRenderUnchangedWhenItFits:
    def test_an_index_that_fits_whole_is_the_same_text(self):
        text, shown = ti.render([_BIG, _MID, _SMALL], 17, 1500)
        assert shown == [_BIG, _MID, _SMALL]
        assert text == "\n".join([ti.INDEX_HEADER, _BIG_LINE, _MID_LINE, _SMALL_LINE, _more(2)])

    def test_no_topic_renders_nothing(self):
        assert ti.render([], 10, 1500) == ("", [])


@pytest.mark.parametrize("omitted", [0, 9, 15, 40, 1000])
def test_the_text_never_passes_its_cap_and_names_the_rest_exactly(omitted):
    topics = [_BIG, _MID, _SMALL]
    for cap in range(0, _size(_BIG_LINE, _MID_LINE, _SMALL_LINE, _more(max(omitted, 1))) + 3):
        text, shown = ti.render(topics, omitted, cap)
        assert len(text) <= cap
        assert (text == "") == (shown == [])
        assert [t for t in topics if t in shown] == shown
        rest = omitted - sum(len(t.keys) for t in shown)
        if shown:
            assert text.splitlines()[-1].endswith("smaller topics") == (rest > 0)
            if rest > 0:
                assert text.splitlines()[-1] == _more(rest)
