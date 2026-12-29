"""The resume notice's button labels and session names are cut on a whole character.

``_label`` (75-character button text) and ``_names`` (300-character notice line)
ask ``messaging.graphemes.joins_previous`` before they cut, as the chat splitter
does, so a flag, a Thai sign or an accent at the cut is left out whole instead of
leaving a stray half. The tests build the one-slot state the resume tests use.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from kiro_crew.slack.code_channels import resume

FLAG = "\U0001f1fa\U0001f1f8"
THAI = "\u0e01\u0e49"
ACCENT = "e\u0301"


class _State:
    """The one method ``_names`` asks of a conversation state."""

    def __init__(self, title: str) -> None:
        self._slot = SimpleNamespace(title=title)

    def get_slot(self, key: str) -> Any:
        return self._slot


def _label(title: str) -> str:
    return resume._label("Resume", _State(title), ["k"])


def test_a_flag_across_the_label_cut_is_left_out_whole():
    assert _label("t" * 66 + FLAG + "u" * 20) == "Resume " + "t" * 66 + "…"


def test_a_thai_sign_across_the_label_cut_is_left_out_whole():
    assert _label("t" * 66 + THAI + "u" * 20) == "Resume " + "t" * 66 + "…"


def test_an_accent_across_the_label_cut_is_left_out_whole():
    assert _label("t" * 66 + ACCENT + "u" * 20) == "Resume " + "t" * 66 + "…"


def test_a_flag_across_the_names_cut_is_left_out_whole():
    assert resume._names(_State("n" * 298 + FLAG + "m" * 20), ["k"]) == "n" * 298 + "…"


def test_a_cut_between_whole_clusters_keeps_the_plain_cut():
    # The flag ends exactly at the label's cut index: nothing is split.
    assert _label("t" * 65 + FLAG + "u" * 20) == "Resume " + "t" * 65 + FLAG + "…"
    assert resume._names(_State("n" * 297 + FLAG + "m" * 20), ["k"]) == "n" * 297 + FLAG + "…"


def test_ascii_over_the_limit_is_cut_as_before():
    label = _label("x" * 120)
    assert label == ("Resume " + "x" * 120)[:74] + "…"
    assert len(label) == 75
    assert resume._names(_State("y" * 400), ["k"]) == "y" * 299 + "…"


def test_text_within_the_limit_is_returned_untouched():
    title = "t" * 60 + FLAG
    assert _label(title) == "Resume " + title
    assert resume._names(_State("n" * 298 + FLAG), ["k"]) == "n" * 298 + FLAG


def test_names_in_one_cluster_wider_than_the_limit_keep_the_plain_cut():
    wide = "a" + "\u0301" * 400
    assert resume._names(_State(wide), ["k"]) == wide[:299] + "…"


def test_a_label_cluster_wider_than_the_limit_is_left_out_whole():
    # It starts after "Resume ", so it is dropped; the plain cut applies only at index 0.
    assert _label("a" + "\u0301" * 400) == "Resume …"


def test_an_accent_on_an_escaped_ampersand_at_the_names_cut_leaves_the_escape_whole():
    # The "&" is escaped to "&amp;" at 294..298 and its accent sits at 299, so the
    # character crosses the cut: the cut lands before the escape, not inside it.
    assert resume._names(_State("n" * 294 + "&\u0301" + "m" * 20), ["k"]) == "n" * 294 + "…"


def test_a_names_cut_inside_an_escape_lands_before_it():
    for raw in ("&", "<", ">"):
        assert resume._names(_State("n" * 296 + raw + "m" * 20), ["k"]) == "n" * 296 + "…"


def test_an_escape_at_the_start_of_one_over_wide_character_is_not_cut_inside():
    # "&" plus 400 accents escapes to "&amp;" plus the accents, one character wider
    # than the limit whose escape starts at index 0: nothing of it fits.
    assert resume._names(_State("&" + "\u0301" * 400), ["k"]) == "…"


def test_an_escape_that_ends_before_the_names_cut_is_kept_whole():
    out = resume._names(_State("n" * 294 + "&" + "m" * 20), ["k"])
    assert out == "n" * 294 + "&amp;" + "…"


def test_several_sessions_are_counted_not_named():
    assert resume._label("Stop", _State("whatever"), ["a", "b"]) == "Stop 2 sessions"
