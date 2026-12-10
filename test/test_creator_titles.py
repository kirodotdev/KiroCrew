"""The title kept for a closed session is cut on a whole character, never inside one."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import creator_titles

_LIMIT = creator_titles._MAX_TITLE_CHARS
_FLAG = "\U0001f1fa\U0001f1f8"
_THAI = "\u0e01\u0e49"
_HINDI = "\u0915\u093f"
_ACCENT = "e\u0301"
_ZWJ_FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"


def _stored(title: str) -> str | None:
    creator_titles.remember(["k"], title, placeholder="")
    return creator_titles.last_known(["k"])


@pytest.mark.parametrize(
    "cluster",
    [_FLAG, _THAI, _HINDI, _ACCENT, _ZWJ_FAMILY],
    ids=["flag", "thai", "hindi", "accent", "zwj"],
)
def test_a_cluster_across_the_cut_is_left_out_whole(cluster: str) -> None:
    # The cluster starts one character before the cut, so a plain slice ends on its first half.
    title = "t" * (_LIMIT - 2) + cluster + "u" * 20

    assert _stored(title) == "t" * (_LIMIT - 2) + "…"


def test_a_cluster_that_ends_at_the_cut_is_kept_whole() -> None:
    title = "t" * (_LIMIT - 3) + _FLAG + "u" * 20

    assert _stored(title) == "t" * (_LIMIT - 3) + _FLAG + "…"


def test_a_cluster_that_starts_at_the_cut_is_cut_before_it() -> None:
    title = "t" * (_LIMIT - 1) + _FLAG + "u" * 20

    assert _stored(title) == "t" * (_LIMIT - 1) + "…"


def test_one_cluster_wider_than_the_limit_keeps_the_plain_cut() -> None:
    title = "a" + "\u0301" * (_LIMIT + 20)

    assert _stored(title) == title[: _LIMIT - 1] + "…"


def test_a_title_within_the_limit_is_stored_as_given_after_strip() -> None:
    title = "t" * (_LIMIT - 1) + _FLAG[0]

    assert len(title) == _LIMIT
    assert _stored(f"  {title}\n") == title


def test_an_ascii_title_over_the_limit_is_cut_as_before() -> None:
    plain = "t" * 300
    spaced = "t" * (_LIMIT - 3) + "  " + "u" * 40

    assert _stored(plain) == plain[: _LIMIT - 1] + "…"
    assert _stored(spaced) == spaced[: _LIMIT - 1].rstrip() + "…"


def test_blank_non_string_and_placeholder_titles_are_ignored() -> None:
    creator_titles.remember(["k"], "Kept", placeholder="New Session")
    for ignored in ("", "   ", None, 7, "New Session"):
        creator_titles.remember(["k"], ignored, placeholder="New Session")

    assert creator_titles.last_known(["k"]) == "Kept"
