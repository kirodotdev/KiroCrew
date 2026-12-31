"""A forge reference glued to Chinese or Japanese text is still a reference.

Chinese and Japanese are written without spaces, so a person or a Bot types
``合并#12`` or ``修复PR12`` as often as ``合并 #12``. The spaced query reads ``#12``
as item 12 and finds every spelling of it (``pull/12`` in a link, ``pr 12`` in
prose) and never ``#120``. The glued query must find the same sessions: the search
splits the word into its Han or kana run and its ASCII run anyway.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import history_search, mcp_core
from kiro_crew.history import ConversationLog

_URL_ONLY = "已经合并了 https://github.com/o/r/pull/4411 ，测试通过"
_LONGER_NUMBER = "合并了 #44110 ，另一个改动"
_HASH = "合并了 #4411，测试通过"
_KANA_URL_ONLY = "マージしました https://github.com/o/r/pull/4411"


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


@pytest.fixture(autouse=True)
def _no_segmenter():
    # The character path, as a process with no dictionary answers; the gateway's
    # dictionary splits 合并 into one word, which does not change the reference.
    history_search.reset_cjk_segmenter_for_tests()
    yield
    history_search.reset_cjk_segmenter_for_tests()


def _seed(sessions) -> ConversationLog:
    sessions.mkdir(parents=True, exist_ok=True)
    log = ConversationLog(base_dir=sessions)
    for key, text in (
        ("dashboard_url-only", _URL_ONLY),
        ("dashboard_longer-number", _LONGER_NUMBER),
        ("dashboard_hash", _HASH),
        ("dashboard_kana-url-only", _KANA_URL_ONLY),
    ):
        log.append(key, "assistant", text)
        log.update_metadata(key, {"title": text[:2]})
    return log


_GLUED = [
    ("合并#4411", "合并 #4411"),
    ("合并PR4411", "合并 PR4411"),
    ("合并pr 4411", "合并 pr 4411"),
    ("PR#4411合并", "PR#4411 合并"),
    ("合并＃４４１１", "合并 #4411"),
    ("マージ#4411", "マージ #4411"),
]


@pytest.mark.parametrize(("query", "spaced"), _GLUED)
def test_the_search_finds_what_the_spaced_query_finds(tmp_path, query, spaced):
    log = _seed(tmp_path / "sessions")
    want = {row["key"] for row in log.search_sessions(spaced, 10)}
    assert "dashboard_longer-number" not in want, want
    assert "dashboard_url-only" in want or "dashboard_kana-url-only" in want, want

    glued = {row["key"] for row in log.search_sessions(query, 10)}

    assert glued == want, f"{query!r} found {sorted(glued)}, {spaced!r} {sorted(want)}"


@pytest.mark.parametrize(("query", "spaced"), _GLUED)
def test_the_glued_reference_is_one_needle_with_every_spelling(query, spaced):
    needles, _phrase, _floor = history_search.parse_search_query(query)
    want, _phrase, _floor = history_search.parse_search_query(spaced)

    refs = [n for n in needles if n.required and n.alts]
    assert [n.text for n in refs] == ["#4411"], [(n.text, n.alts) for n in needles]
    assert refs == [n for n in want if n.required and n.alts]
    assert refs[0].digit_bounded and "pull/4411" in refs[0].alts


def test_the_title_scope_parse_reads_the_glued_reference_too():
    # A title: filter parses its term with operators off.
    needles, _phrase, _floor = history_search.parse_search_query("合并#4411", operators=False)
    spaced, _phrase, _floor = history_search.parse_search_query("合并 #4411")

    assert needles == spaced


@pytest.mark.parametrize("query", ['修复pr "x" 4411', "修复pr -x 4411"])
def test_a_phrase_or_exclusion_still_ends_the_words_naming_a_reference(query):
    needles, _phrase, _floor = history_search.parse_search_query(query)

    assert not [n for n in needles if n.required and n.alts], needles
    assert {"pr", "4411"} <= {n.text for n in needles if n.required}


@pytest.mark.parametrize(
    ("query", "required"),
    [
        ("병합#4411", [("병합#4411", ())]),
        ("수정PR4411", [("수정pr4411", ())]),
        ('"合并#4411"', [("合并#4411", ())]),
        ("deploy -合并#4411", [("deploy", ())]),
    ],
)
def test_hangul_a_phrase_and_an_exclusion_read_as_typed(query, required):
    needles, _phrase, _floor = history_search.parse_search_query(query)

    assert [(n.text, n.alts) for n in needles if n.required] == required


def test_a_date_glued_to_its_characters_leaves_the_reference_its_slot():
    needles, _phrase, _floor = history_search.parse_search_query("2026年12月3日 #4411")

    ref = [n for n in needles if n.required and n.text == "#4411"]
    assert ref and "pull/4411" in ref[0].alts, needles
    assert {n.text for n in needles if n.required} >= {"2026", "12", "3", "年", "月", "日"}


@pytest.mark.parametrize(
    "link",
    ["https://github.com/o/r/pull/4411#评论", "https://github.com/o/r/pull/4411?q=合并"],
)
def test_a_link_the_parse_reads_whole_keeps_its_chinese_text_inside(link):
    # The anchor or the query string is part of the link, which already names
    # item 4411 as typed, so its Chinese text is not a term the search requires.
    needles, _phrase, _floor = history_search.parse_search_query(link)
    plain, _phrase, _floor = history_search.parse_search_query("https://github.com/o/r/pull/4411")

    assert needles == plain


def _han_ids(token: str):
    match = re.fullmatch(r"需求-(\d{3})", token)
    if match is None:
        return None
    return (token, (f"req/{match.group(1)}",))


@pytest.fixture
def han_provider():
    history_search.register_search_ref_resolver(_han_ids)
    yield
    history_search.reset_search_ref_resolver_for_tests()


def test_a_provider_id_holding_chinese_text_stays_one_reference(han_provider):
    needles, _phrase, _floor = history_search.parse_search_query("需求-123")

    assert [(n.text, n.alts) for n in needles if n.required] == [("需求-123", ("req/123",))]


def test_a_bots_search_finds_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path / "sessions")

    out = mcp_core._call_tool_inner("search_chat_history", {"query": "合并#4411"})

    assert "`dashboard_url-only`" in out, out
    assert "`dashboard_hash`" in out, out
    assert "`dashboard_longer-number`" not in out, out
