"""A reference typed after plain numbers still finds every spelling of its item.

A bare number (``502``) gains scoring-only spellings of pull request 502, and those
hints draw on the same three-expansion budget as a reference the query names. A hint
only ranks; a reference gates. So the references take the slots first and the hints
get what is left: ``502 503 504 pr 12`` gates on every spelling of item 12, as
``pr 12 502 503 504`` does, never on the letters ``pr`` and the digits alone.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import history_search, mcp_core
from kiro_crew.history import ConversationLog

_LINK_ONLY = "the 502 503 504 errors stopped after https://github.com/o/r/pull/4411 merged"


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


def _seed(sessions) -> ConversationLog:
    sessions.mkdir(parents=True, exist_ok=True)
    log = ConversationLog(base_dir=sessions)
    log.append("dashboard_link-only", "assistant", _LINK_ONLY)
    log.update_metadata("dashboard_link-only", {"title": "Gateway errors"})
    return log


@pytest.mark.parametrize(
    "query",
    [
        "502 503 504 #4411",
        "502 503 504 pr 4411",
        "502 503 504 https://github.com/o/r/pull/4411",
    ],
)
def test_word_order_does_not_change_what_the_search_finds(tmp_path, query):
    log = _seed(tmp_path / "sessions")
    ref_first = {row["key"] for row in log.search_sessions("#4411 502 503 504", 10)}
    assert ref_first == {"dashboard_link-only"}, ref_first

    numbers_first = {row["key"] for row in log.search_sessions(query, 10)}

    assert numbers_first == ref_first, f"{query!r} found {sorted(numbers_first)}"


@pytest.mark.parametrize("query", ["502 503 504 #4411", "#4411 502 503 504"])
def test_the_reference_keeps_its_spellings_and_the_cap_holds(query):
    needles, _phrase, _floor = history_search.parse_search_query(query)

    ref = [n for n in needles if n.required and n.text == "#4411"]
    assert ref and "pull/4411" in ref[0].alts and ref[0].digit_bounded, needles
    expanded = {n.text for n in needles if n.alts}
    assert expanded == {"#4411", "#502", "#503"}, expanded
    assert len(expanded) == history_search._SEARCH_MAX_FORGE_REFS


@pytest.mark.parametrize("query", ["4411 #4411 #5 #6 #7", "#4411 4411 #5 #6 #7"])
def test_a_number_also_named_as_a_reference_spends_one_slot(query):
    needles, _phrase, _floor = history_search.parse_search_query(query)

    assert {n.text for n in needles if n.alts} == {"#4411", "#5", "#6"}, needles
    assert [(n.text, n.alts) for n in needles if n.text == "#7"] == [("#7", ())]


def _ref_ids(token: str):
    match = re.fullmatch(r"ref-(\d{3,9})", token)
    if match is None:
        return None
    return (token, (f"items/{token}",))


@pytest.fixture
def ref_provider():
    history_search.register_search_ref_resolver(_ref_ids)
    yield
    history_search.reset_search_ref_resolver_for_tests()


def test_a_provider_reference_after_three_numbers_keeps_its_spellings(ref_provider):
    needles, _phrase, _floor = history_search.parse_search_query("502 503 504 ref-111")

    ref = [n for n in needles if n.text == "ref-111"]
    assert ref and ref[0].required and ref[0].alts == ("items/ref-111",), needles
    assert {n.text for n in needles if n.alts} == {"ref-111", "#502", "#503"}


def test_a_bots_search_finds_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path / "sessions")

    out = mcp_core._call_tool_inner("search_chat_history", {"query": "502 503 504 #4411"})

    assert "`dashboard_link-only`" in out, out
