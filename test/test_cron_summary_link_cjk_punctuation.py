"""A cron run summary ends a link at a fullwidth mark that follows it.

CJK prose puts a mark such as 。 or （ right after a URL, with no space between.
The summary cut keeps whole links, so it must read where each one ends: a link
that runs on into the sentence after it is stored as a dead address, and two
links in one sentence read as one.
"""

from __future__ import annotations

import pytest

from kiro_crew.cron_history import _unique_urls, truncate_summary
from kiro_crew.dashboard.source_providers.links import (
    _SOURCE_URL_STOP_CHARS,
    _ends_source_url,
)

PR = "https://github.com/acme/widgets/pull/57"
ISSUE = "https://github.com/acme/widgets/issues/58"
WIKI = "https://example.com/wiki/Foo_(bar)"

MARKS = {
    "ideographic-full-stop": "。",
    "ideographic-comma": "、",
    "fullwidth-comma": "，",
    "fullwidth-paren": "（",
    "fullwidth-colon": "：",
    "corner-bracket": "」",
}


@pytest.mark.parametrize("mark", list(MARKS.values()), ids=list(MARKS))
def test_two_links_in_one_cjk_sentence_stay_two(mark):
    text = f"已提交 {PR}{mark}已合并，请查看{ISSUE}（已关闭）"

    assert _unique_urls(text) == [PR, ISSUE]


@pytest.mark.parametrize("mark", list(MARKS.values()), ids=list(MARKS))
def test_the_cut_summary_keeps_the_bare_link(mark):
    text = "巡检" + "详情略。" * 60 + f"\n已提交{PR}{mark}已合并，结果良好，没有任何失败的检查"

    out = truncate_summary(text, 90)

    assert len(out) <= 90
    assert PR in out.splitlines()
    assert _unique_urls(out) == [PR]


def test_a_link_longer_than_the_budget_once_glued_is_still_kept():
    # Glued to its sentence the run is longer than the cap and would be dropped whole.
    text = "巡检完成。\n" * 20 + f"结果{PR}。" + "已合并" * 40

    out = truncate_summary(text, 60)

    assert PR in out.splitlines()


def test_a_no_break_space_ends_the_link():
    # The pattern stops at every Unicode space already; this pins it.
    assert _unique_urls(f"见 {PR}\u00a0已合并，{ISSUE}\u3000完成") == [PR, ISSUE]


def test_an_ellipsis_after_a_cut_link_does_not_end_it():
    # A row cut with ``text[:n] + "…"`` inside the number must not name pull/43.
    cut = "https://github.com/acme/widgets/pull/43"
    for ellipsis in ("…", "‥"):
        assert _unique_urls(f"见 {cut}{ellipsis}") == [cut + ellipsis]


_ASCII = [
    "opened " + PR + ". merged, see (" + WIKI + ") and HTTPS://example.com/a.b,c:d/ done",
    "scan" + " detail." * 40 + "\nopened " + PR + ", then " + WIKI + ". all checks green",
    "step one.\n" * 30 + "result: " + PR + "/files?x=1 (closed)",
]

#: What the summary cut gives for each ASCII text above, read from the unchanged rule.
_ASCII_EXPECTED = [
    (
        [PR, WIKI, "HTTPS://example.com/a.b,c:d/"],
        f"opened\n...\n{PR}\n{WIKI}\nHTTPS://example.com/a.b,c:d/\n done",
        "opened\n...\nHTTPS://example.com/a.b,c:d/\n done",
    ),
    (
        [PR, WIKI],
        f"scan detail. detail. de\n...\n{PR}\n{WIKI}\n all checks green",
        f"sca\n...\n{WIKI}\n all checks green",
    ),
    (
        [PR + "/files?x=1"],
        "step one.\n" * 5 + f"step\n...\n: {PR}/files?x=1 (closed)",
        f"...\n{PR}/files?x=1\nlosed)",
    ),
]


@pytest.mark.parametrize(("text", "expected"), list(zip(_ASCII, _ASCII_EXPECTED)))
def test_ascii_summaries_are_cut_as_before(text, expected):
    urls, at_120, at_60 = expected

    assert _unique_urls(text) == urls
    assert truncate_summary(text, 120) == at_120
    assert truncate_summary(text, 60) == at_60


_ENDS = [*MARKS.values(), "\u00a0", "\u3000", "—", "·"]
_RUNS_ON = ["…", "‥", "已", "é", "ｱ", "a", "Z", "0", "/", ".", "!", *_SOURCE_URL_STOP_CHARS]


def test_the_cron_rule_is_the_source_link_rule():
    # Imported here so the tests above still reach their assertions without it.
    from kiro_crew.url_token_end import ends_url_at

    assert [char for char in _ENDS if not ends_url_at(char)] == []
    assert [char for char in _RUNS_ON if ends_url_at(char)] == []
    for char in _ENDS + _RUNS_ON:
        in_stop_set = char in _SOURCE_URL_STOP_CHARS
        assert _ends_source_url(char, _SOURCE_URL_STOP_CHARS) is (
            in_stop_set or ends_url_at(char)
        ), repr(char)
