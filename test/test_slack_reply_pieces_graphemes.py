"""A reply piece cut at the limit never splits one visible character."""

import pytest

from kiro_crew.slack.reply_pieces import _append_pieces

CLUSTERS = ["\U0001f1fa\U0001f1f8", "\U0001f468\u200d\U0001f469\u200d\U0001f467", "e\u0301"]


@pytest.mark.parametrize("cluster", CLUSTERS)
def test_no_break_cut_keeps_the_cluster_whole(cluster):
    text = "a" * 99 + cluster + "b" * 20
    pieces = _append_pieces(text, 100)
    assert "".join(pieces) == text
    assert all(len(p) <= 100 for p in pieces)
    assert any(cluster in p for p in pieces)


def test_run_of_joining_marks_still_progresses():
    text = "\u0301" * 250
    pieces = _append_pieces(text, 100)
    assert "".join(pieces) == text
