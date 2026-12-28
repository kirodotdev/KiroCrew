"""``sessions_find``: the session the person half remembers, over the panel's roster only.

``dashboard.desktop_agent_sessions_find``: the words of the ask against each session's
title, summary, folder and tags, merged with the dashboard's own content search on a
real ``ConversationLog``; the five best, each with a reason; snippets redacted.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from dataclasses import replace
from typing import Any

import pytest
from chat_test_helpers import shown_session

from kiro_crew.dashboard import desktop_agent_sessions_find as daf
from kiro_crew.dashboard import desktop_agent_sessions_words as words
from kiro_crew.dashboard.desktop_agent_sessions import Entry, Roster
from kiro_crew.history import ConversationLog
from kiro_crew.history_search import SearchRows
from kiro_crew.search_fold import fold_text
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import async_wait_until


def _entry(slot: str, title: str = "", **kw: Any) -> Entry:
    return Entry(
        slot=slot,
        title=title or slot,
        state=kw.get("state", "idle"),
        last_activity=kw.get("last", "2026-12-01T00:00:00"),
        folder=kw.get("folder", ""),
        tags=tuple(kw.get("tags", ())),
        summary=kw.get("summary", ""),
        file=f"dashboard_{slot}",
        identity=slot,
    )


def _find(log: Any, entries: list[Entry], query: str) -> dict[str, Any]:
    """The answer over *entries*; ``None`` is a log no chat is in, not a missing one."""
    return asyncio.run(daf.find(log or _EmptyLog(), entries, query))


class _EmptyLog:
    def search_sessions(self, q: str, limit: int, **_: Any) -> SearchRows:
        return SearchRows()


def _rows(*rows: dict[str, Any]) -> SearchRows:
    return SearchRows(rows)


# ── the words ──


def _asked(query: str) -> list[str]:
    return [word.text for word in words.ask_words(query)]


def test_the_ask_keeps_the_words_that_can_name_a_session() -> None:
    q = "Take me to the session that was fixing the login page, the LOGIN one"
    assert _asked(q) == ["fixing", "login", "page"]
    # They are kept only when the ask has no other.
    assert _asked("the session") == ["the", "session"]


@pytest.mark.parametrize(
    "word, stem", [("fixing", "fix"), ("logs", "log"), ("used", "used"), ("is", "is")]
)
def test_a_stem_drops_one_common_ending(word: str, stem: str) -> None:
    assert words.stem(word) == stem


def test_an_ask_without_a_word_finds_nothing_and_says_so() -> None:
    out = _find(None, [_entry("a", "Login page")], "?!")
    assert out["matches"] == [] and "few words" in out["say"]


# ── the field match ──


def test_a_search_that_fails_halfway_leaves_no_chat_in_the_answer(monkeypatch) -> None:
    entry = _entry("a", "Monday chat")
    key = entry.file

    def _hits(_log: Any, query: str, *_a: Any) -> SearchRows:
        if query == "login":
            raise OSError("index")
        return _rows({"key": key, "snippet": "the login page"})

    monkeypatch.setattr(daf, "_content_hits", _hits)
    out = _find(object(), [entry], "login page")
    assert out["matches"] == [] and "Not read: the chats' text." in out["say"]


def test_a_title_match_outranks_a_summary_match_and_folder_and_tag_count() -> None:
    entries = [
        _entry("by-summary", "Weekly notes", summary="Fix the login page"),
        _entry("by-title", "Fix login page"),
        _entry("by-folder", "Misc", folder="Login page work"),
        _entry("by-tag", "Other", tags=("login",)),
        _entry("none", "Groceries"),
    ]

    out = _find(None, entries, "fixing the login page")

    slots = [shown_session(m) for m in out["matches"]]
    assert slots[0] == "by-title"
    assert set(slots) == {"by-title", "by-summary", "by-folder", "by-tag"}
    reasons = {shown_session(m): m.get("reason") for m in out["matches"]}
    assert reasons["by-title"] is None, "the title shows its own match"
    assert reasons["by-summary"] == "Its summary has the words Fix, login and page."
    assert reasons["by-folder"] == "Its folder name has the words Login and page."
    assert reasons["by-tag"] == "Its tag has the word login."


def test_a_near_spelling_and_a_prefix_still_match() -> None:
    entries = [_entry("typo", "Logn page redesign"), _entry("pre", "Authentication flow")]
    out = _find(None, entries, "login authent")
    assert {shown_session(m) for m in out["matches"]} == {"typo", "pre"}


def test_a_reason_names_the_summarys_own_words_once_in_its_order() -> None:
    entries = [_entry("a", "Notes", summary="Login: LOGIN page, fixed")]
    (match,) = _find(None, entries, "fixing page logins login")["matches"]
    assert match["reason"] == "Its summary has the words Login, page and fixed."


@pytest.mark.parametrize(
    "tag", ["Straße Login Cafe\u0301", "Straße invoice ｶﾞ login", "Ｌｏｇｉｎ Straße", "ﬃ login"]
)
def test_a_reason_quotes_the_word_as_the_text_has_it(tag) -> None:
    (match,) = _find(None, [_entry("a", "Notes", tags=[tag])], "login")["matches"]
    word = next(w for w in tag.split() if fold_text(w) == "login")
    assert match["reason"] == f"Its tag has the word {word}."


def test_at_most_five_come_back_best_first_and_newest_breaks_a_tie() -> None:
    entries = [_entry(f"s{i}", "Login page", last=f"2026-12-0{i}T00:00:00") for i in range(1, 9)]
    out = _find(None, entries, "login page")
    assert [shown_session(m) for m in out["matches"]] == ["s8", "s7", "s6", "s5", "s4"]
    assert len(out["matches"]) == daf.FIND_MAX_MATCHES == 5
    assert out["say"] == '8 matches, the best 5 here. Best: "Login page".'


def test_a_title_match_carries_the_row_fields_and_no_reason() -> None:
    out = _find(None, [_entry("a", "Login page", summary="s", folder="f", tags=("t",))], "login")
    (match,) = out["matches"]
    assert set(match) == {
        "target", "title", "untitled", "state", "last_activity", "summary", "folder", "tags",
    }  # fmt: skip
    assert out["say"] == 'Found "Login page".'


@pytest.mark.parametrize(
    "query, hinted",
    [("login page", False), ("login page checkout", True), ("groceries", True)],
)
def test_no_match_or_a_weak_one_points_to_the_closed_chats(query, hinted) -> None:
    out = _find(None, [_entry("a", "Login page")], query)
    assert ("hint" in out) is hinted
    if hinted:
        assert out["hint"] == daf.OLDER_CHATS_HINT
        assert "search_chat_history" in out["hint"]


def test_a_tie_breaks_by_instant_not_by_the_stamps_text() -> None:
    entries = [
        _entry("newer-utc", "Login page", last="2026-12-01T09:00:00+00:00"),
        _entry("older-east", "Login page", last="2026-12-01T17:00:00+09:00"),
        _entry("undated", "Login page", last=""),
    ]
    out = _find(None, entries, "login page")
    assert [shown_session(m) for m in out["matches"]] == ["newer-utc", "older-east", "undated"]


def test_an_untitled_session_is_found_by_its_other_fields_and_named_without_a_title() -> None:
    # The sidebar shows it as untitled: no title words to match, and the spoken line
    # never says the gateway's placeholder.
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    untitled = Entry(
        slot="u", title="", state="idle", last_activity="", folder="", tags=("login",),
        summary="", untitled=True, identity="u",
    )  # fmt: skip

    assert _find(None, [untitled], "new session")["matches"] == []
    out = _find(None, [untitled], "login")
    assert [shown_session(m) for m in out["matches"]] == ["u"]
    assert out["say"] == "Nothing matches exactly. Nearest: an untitled session."
    assert NEW_SESSION_TITLE not in out["say"]


# ── the content search ──


def _seed(log: ConversationLog) -> None:
    log.append("dashboard:quiet", "user", "please look at why the login page fails after sso")
    log.append("dashboard:quiet", "assistant", f"fixed it, token {SAMPLE_SLACK_BOT_TOKEN} rotated")
    log.append("dashboard:loud", "user", "groceries for the weekend")
    log.append("dashboard:closed", "user", "the login page fix from last year")


def test_the_content_search_finds_a_session_by_what_was_said(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _seed(log)
    entries = [_entry("quiet", "Monday chat"), _entry("loud", "Weekend")]

    out = _find(log, entries, "fixing the login page")

    # What was said in a chat never makes it the one: only its title does.
    assert out["say"] == 'Nothing matches exactly. Nearest: "Monday chat".'
    (match,) = out["matches"]
    assert shown_session(match) == "quiet"
    assert match["reason"] == daf.CHAT_REASON
    assert "login" in match["snippet"].lower()
    assert len(match["snippet"]) <= daf.SUMMARY_MAX_CHARS


def test_a_miss_repeats_the_persons_words_on_one_line_and_cut() -> None:
    long = "the  one\nabout " + "invoices " * 12
    said = asyncio.run(daf.find(None, [], long))["say"]
    words = said.removeprefix('No open session matches "').split('"')[0]
    assert words.startswith("the one about invoices") and words.endswith("…")
    assert daf._SAID_QUERY_CHARS - 10 < len(words) <= daf._SAID_QUERY_CHARS


def test_a_transcript_outside_the_roster_is_never_answered(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _seed(log)
    out = _find(log, [_entry("loud", "Weekend")], "login page")
    assert out["matches"] == []
    assert out["say"] == 'No open session matches "login page".'


def test_left_out_transcripts_ahead_of_a_roster_match_do_not_push_it_out(tmp_path) -> None:
    # More desktop chats than the search's row cap mention the words more often, so
    # they rank first; the roster is filtered before the cap, so its match stays.
    log = ConversationLog(base_dir=tmp_path)
    for i in range(daf.CONTENT_ROWS + 5):
        for _ in range(4):
            log.append(f"dashboard:desk-{i}", "user", "the login page again, login page")
    log.append("dashboard:quiet", "user", "the login page broke")

    out = _find(log, [_entry("quiet", "Monday chat")], "login page")

    assert [shown_session(m) for m in out["matches"]] == ["quiet"]
    assert out["matches"][0]["reason"] == daf.CHAT_REASON


def test_the_search_is_narrowed_to_the_roster_before_it_counts_its_window(
    tmp_path, monkeypatch
) -> None:
    # Newer closed chats fill the scan window of a plain search; the roster's one chat,
    # the oldest file, is still read, and the meaning leg ranks the same narrowed window.
    from kiro_crew import history, history_vectors_search

    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 5)
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:quiet", "user", "the login page broke")
    for path in tmp_path.glob("*.jsonl"):
        os.utime(path, (1_000_000, 1_000_000))
    for i in range(8):
        log.append(f"dashboard:closed-{i}", "user", "the login page again, login page")
    windows: list[list[str]] = []
    monkeypatch.setattr(
        history_vectors_search,
        "meaning_route",
        lambda _p, _q, _n, window, *_a, **_k: windows.append([m["key"] for m in window]),
    )
    entry = _entry("quiet", "Monday chat")

    out = _find(log, [entry], "login page")

    assert [shown_session(m) for m in out["matches"]] == ["quiet"]
    assert out["say"] == 'Nothing matches exactly. Nearest: "Monday chat".'
    assert windows and all(w == [entry.file] for w in windows)


def test_chats_past_the_scan_window_are_counted_and_said(tmp_path, monkeypatch) -> None:
    from kiro_crew import history

    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 2)
    log = ConversationLog(base_dir=tmp_path)
    for i in range(5):
        log.append(f"dashboard:s{i}", "user", "groceries")
    entries = [_entry(f"s{i}", f"Chat {i}") for i in range(5)]
    entries[0] = replace(entries[0], summary_unread=True)

    out = _find(log, entries, "login page")

    said = "Not read: 1 summary and the text of 3 chats."
    assert out["say"] == f'No open session matches "login page" in what was read. {said}'
    assert out["hint"].startswith(f"{said} {daf.UNREAD_HINT}")
    assert out["hint"].endswith(daf.OLDER_CHATS_HINT)


def test_a_title_with_no_word_is_found_when_it_is_given_whole() -> None:
    entries = [_entry("rocket", "\U0001f680"), _entry("other", "\U0001f680\U0001f680 launch")]
    out = _find(None, entries, " \U0001f680 ")
    assert out["say"] == 'Found "\U0001f680".' and "hint" not in out
    (match,) = out["matches"]
    assert (
        shown_session(match) == "rocket" and "reason" not in match
    ), "no chat was found to hold it"
    missed = _find(None, entries, "\U0001f355")
    assert missed["say"] == "Say a few words the session was about."
    assert missed["hint"] == daf.OLDER_CHATS_HINT, "a closed chat can have that title"

    async def _gone(_entries: Any) -> Any:
        return Roster([])

    gone = asyncio.run(daf.find(_EmptyLog(), entries, "\U0001f680", still=_gone))
    assert gone["matches"] == [], "asked of the roster again, as every match is"


def test_more_matches_than_five_are_counted(monkeypatch) -> None:
    entries = [_entry(f"s{i}", "Login page") for i in range(8)]
    out = _find(None, entries, "login page")
    assert len(out["matches"]) == 5 and out["more"] == 3
    assert out["say"].startswith("8 matches, the best 5 here. Best:")

    # A search that filled its rows may have left more out.
    names = [e.file for e in entries]
    full = _rows(*({"key": names[i % 8], "snippet": "x"} for i in range(daf.CONTENT_ROWS)))
    monkeypatch.setattr(daf, "_content_hits", lambda log, q, scope, limit: full)
    assert _find(None, entries, "login page")["say"].startswith("At least 8 matches,")
    assert _find(None, entries, "page login")["say"] == (
        'Nothing matches exactly. Nearest: "Login page". At least 8 are near it.'
    )


def test_a_match_past_the_cut_of_a_shown_text_is_found() -> None:
    far = "x" * 200
    entries = [
        _entry("title", f"{far} payroll"),
        _entry("folder", "A", folder=f"{far} invoices"),
        _entry("tag", "B", tags=[f"t{i}" for i in range(12)] + ["refunds"]),
        replace(_entry("goal", "C", summary="Fix login"), goals="Fix login / Move the database"),
    ]
    asks = {"payroll": "title", "invoices": "folder", "refunds": "tag", "database": "goal"}
    for ask, slot in asks.items():
        assert [shown_session(m) for m in _find(None, entries, ask)["matches"]] == [slot], ask


@pytest.mark.parametrize(
    "extra, left_out", [("", "word12"), ("x ", "word12 and x"), ("x y ", "word12, x and y")]
)
def test_the_words_past_twelve_that_were_left_out_are_named(extra, left_out) -> None:
    ask = extra + " ".join(f"word{i}" for i in range(13))
    out = _find(None, [_entry("a", ask)], ask)
    said = f"Only 12 words of the query were matched. Left out: {left_out}."
    assert said in out["hint"]


def test_both_signals_are_scored_off_the_event_loop(monkeypatch) -> None:
    import threading

    seen: list[int] = []
    field_scores = daf._field_scores

    def _spy(*args: Any) -> Any:
        seen.append(threading.get_ident())
        return field_scores(*args)

    def _hits(log: Any, q: str, scope: Any, limit: int) -> SearchRows:
        seen.append(threading.get_ident())
        return _rows()

    monkeypatch.setattr(daf, "_field_scores", _spy)
    monkeypatch.setattr(daf, "_content_hits", _hits)

    out = _find(object(), [_entry("a", "Login page")], "login page")

    assert [shown_session(m) for m in out["matches"]] == ["a"]
    assert len(seen) >= 2 and threading.get_ident() not in seen


def test_a_snippet_is_redacted_as_the_search_route_redacts_it(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _seed(log)
    out = _find(log, [_entry("quiet", "Monday chat")], "rotated token")
    (match,) = out["matches"]
    assert "rotated" in match.get("snippet", "")
    assert SAMPLE_SLACK_BOT_TOKEN not in str(out)


def test_an_incognito_transcript_is_never_searched(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:secret", "user", "the login page plan")
    log.update_metadata("dashboard:secret", {"memory_mode": "incognito"})
    out = _find(log, [_entry("secret", "Private")], "login page")
    assert out["matches"] == []


@pytest.mark.parametrize("line", [{"memory_store": "mate-store"}, {"memory_mode": "incognito"}])
def test_a_chat_that_became_private_during_the_search_is_left_out(
    tmp_path, monkeypatch, line
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:quiet", "user", "the login page plan")
    entry = _entry("quiet", "Monday chat")
    assert _find(log, [entry], "login page")["matches"]
    ranked = log.search_sessions

    def _then_bound(*args: Any, **kw: Any) -> Any:
        rows = ranked(*args, **kw)
        log.update_metadata("dashboard:quiet", line)
        return rows

    monkeypatch.setattr(log, "search_sessions", _then_bound)
    assert _find(log, [entry], "login page")["matches"] == []


def test_a_file_whose_name_only_folds_to_a_sessions_is_another_chat(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:dashboard:quiet", "user", "the login page plan")
    assert _find(log, [_entry("quiet", "Monday chat")], "login page")["matches"] == []


def test_a_value_that_one_line_joins_to_its_label_is_redacted(tmp_path) -> None:
    # The search redacts the message as written, where the line break parts the two.
    log = ConversationLog(base_dir=tmp_path)
    log.append(
        "dashboard:quiet", "user", f"the login page used password =\n  {SAMPLE_AWS_SECRET} here"
    )
    (match,) = _find(log, [_entry("quiet", "Monday chat")], "login page")["matches"]
    assert "login page used password = [REDACTED" in match["snippet"]
    assert SAMPLE_AWS_SECRET not in str(match)


def test_every_tab_that_shows_a_transcript_has_its_match(monkeypatch) -> None:
    tabs = [replace(_entry(s, "Nightly"), file="chat-1") for s in ("w1", "w2")]
    best = _entry("best", "Nightly")
    text = {"snippet": "the sso login"}
    rows = [{"key": key, **text} for key in (best.file, "chat-1", "chat-1")]
    monkeypatch.setattr(daf, "_content_hits", lambda *_a: _rows(*rows))

    out = _find(None, [*tabs, best], "sso login")

    # Once for each tab: a second row of the transcript adds nothing.
    assert [shown_session(m) for m in out["matches"]] == ["best", "w1", "w2"]


def test_a_meaning_row_says_so(monkeypatch) -> None:
    entry = _entry("quiet", "Monday chat")
    key = entry.file
    rows = [{"key": key, "match": "meaning", "snippet": "sign in screen broke"}]
    monkeypatch.setattr(daf, "_content_hits", lambda log, q, scope, limit: _rows(*rows))

    out = _find(object(), [entry], "login page")

    assert out["matches"][0]["reason"] == "The chat is close in meaning."
    assert "hint" in out  # close in meaning is not every word


def test_single_words_are_searched_when_the_whole_ask_finds_too_little(monkeypatch) -> None:
    entry = _entry("quiet", "Monday chat")
    key = entry.file
    asked: list[str] = []

    def _hits(log: Any, q: str, scope: Any, limit: int) -> SearchRows:
        asked.append(q)
        return _rows({"key": key, "snippet": "about sso"}) if q == "login" else _rows()

    monkeypatch.setattr(daf, "_content_hits", _hits)

    out = _find(None, [entry], "fixing the login page with sso")

    assert asked[0] == "fix login page sso"
    assert "login" in asked and len(asked) <= 1 + 3
    assert shown_session(out["matches"][0]) == "quiet"


def test_a_content_search_fault_keeps_the_field_matches(monkeypatch) -> None:
    def _broken(log: Any, q: str, scope: Any, limit: int) -> SearchRows:
        raise OSError("index")

    monkeypatch.setattr(daf, "_content_hits", _broken)

    out = _find(object(), [_entry("a", "Login page")], "login page")

    assert [shown_session(m) for m in out["matches"]] == ["a"]
    assert out["say"] == 'Found "Login page". Not read: the chats\' text.'
    assert daf.UNREAD_HINT in out["hint"]


def test_a_short_word_is_searched_on_its_own_while_nothing_matched(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:quiet", "user", "the sso token")
    ask = "rotate every production certificate sso"
    out = _find(log, [_entry("quiet", "Monday chat")], ask)
    assert [shown_session(m) for m in out["matches"]] == ["quiet"]


# ── what was not read ──


def test_a_chat_whose_file_is_held_is_counted_and_said(tmp_path, monkeypatch) -> None:
    from kiro_crew.history import HistoryLockTimeout

    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:quiet", "user", "the login page broke")

    @contextlib.contextmanager
    def _held(key: str) -> Any:
        raise HistoryLockTimeout(key)
        yield

    monkeypatch.setattr(log, "_locked", _held)
    out = _find(log, [_entry("quiet", "Monday chat")], "login page")

    assert out["say"] == (
        'No open session matches "login page" in what was read. Not read: the text of 1 chat.'
    )


def test_a_meaning_index_still_being_built_is_said(monkeypatch) -> None:
    entry = _entry("a", "Login page")
    hits = SearchRows(semantic={"complete": False})
    monkeypatch.setattr(daf, "_content_hits", lambda *_a: hits)

    out = _find(object(), [entry], "login page")

    assert out["say"] == 'Found "Login page". Not read: the meaning of some chats.'


def test_a_miss_counts_what_the_roster_could_not_read_and_the_chats_one_character_skips() -> None:
    entries = [_entry("a", "Login page")]

    def _say(query: str, unreadable: int) -> str:
        return asyncio.run(daf.find(_EmptyLog(), entries, query, unreadable=unreadable))["say"]

    assert _say("invoices", 1) == (
        'No open session matches "invoices" in what was read. Not read: 1 session.'
    )
    assert _say("5", 2) == (
        'No open session matches "5" in what was read. Not read: 2 sessions and the chats\' text.'
    )
    assert _say("login page", 1) == 'Found "Login page".'


@pytest.mark.parametrize("first, last", [(0, 1), (1, 0), (1, 1)])
def test_a_session_that_the_last_read_could_not_read_counts_in_the_miss(first, last) -> None:
    async def _still(_entries: list[Entry]) -> Roster:
        return Roster([], unreadable=last)

    entries = [_entry("a", "Login page")]
    out = asyncio.run(daf.find(_EmptyLog(), entries, "login page", still=_still, unreadable=first))
    said = "Not read: 1 session."
    assert out["say"] == f'No open session matches "login page" in what was read. {said}'
    # A title would not find it either: nothing of that session was read.
    assert out["hint"] == f"{said} {daf.OLDER_CHATS_HINT}"


def test_a_session_unread_beside_a_chat_unread_keeps_the_hint_to_a_title() -> None:
    entries = [replace(_entry("a", "Login page"), summary_unread=True)]
    out = asyncio.run(daf.find(_EmptyLog(), entries, "invoices", unreadable=1))
    assert daf.UNREAD_HINT in out["hint"]


async def _first_left(entries: list[Entry]) -> Roster:
    return Roster(entries[1:])


def test_a_session_that_left_while_the_chats_were_read_is_not_answered(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = [_entry("a", "Login page"), _entry("b", "Login form")]
    out = asyncio.run(daf.find(log, entries, "login", still=_first_left))
    assert [shown_session(m) for m in out["matches"]] == ["b"]
    assert out["say"] == 'Found "Login form".'


@pytest.mark.parametrize("left, waits", [(None, daf.CONTENT_WAIT_S), (6.5, 6.5), (-1.0, 0.0)])
def test_a_find_waits_for_the_chats_as_long_as_the_summaries_left_it(
    monkeypatch, left, waits
) -> None:
    given: list[float] = []
    clock = [100.0]

    def _words(_query: str) -> list[Any]:
        clock[0] += 2  # loading the dictionary counts too
        return [daf.Word("login")]

    async def _scored(_log: Any, _entries: Any, _words: Any, _asks: Any, end: float) -> Any:
        given.append(end)
        return {}, daf._Coverage()

    async def _ask() -> None:
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
        await daf.find(None, [], "login page", within=left)

    monkeypatch.setattr(daf, "ask_words", _words)
    monkeypatch.setattr(daf, "_scored", _scored)
    asyncio.run(_ask())
    assert given == [100.0 + waits]


def test_finds_that_overlap_search_the_chats_one_after_the_other(monkeypatch) -> None:
    active, peak = 0, 0

    class _Log:
        def search_sessions(self, q: str, limit: int, **_: Any) -> SearchRows:
            return SearchRows()

    async def _inline(work: Any, *args: Any) -> Any:
        # Each search holds the loop's turn long enough for every other find to reach its own.
        nonlocal active, peak
        if work is not daf._with_content:
            return work(*args)
        active += 1
        peak = max(peak, active)
        for _ in range(20):
            await asyncio.sleep(0)
        active -= 1
        return work(*args)

    async def _asks() -> list[dict[str, Any]]:
        entries = [_entry("a", "Login page"), _entry("b", "Weekend")]
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "to_thread", _inline)
            return await asyncio.gather(
                *(daf.find(_Log(), entries, "login page") for _ in range(3))
            )

    answers = asyncio.run(_asks())

    assert peak == 1
    assert [a["say"] for a in answers] == ['Found "Login page".'] * 3
    assert all("hint" not in a for a in answers), "each find had the chats"


def test_a_first_search_that_takes_too_long_answers_without_the_chats(monkeypatch) -> None:
    # The chats have no index yet: the titles answer in time, the answer says that a second
    # try will search the chats, and the second try finds the search done.
    import threading

    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    release = threading.Event()

    class _Slow:
        def search_sessions(self, q: str, limit: int, **_: Any) -> SearchRows:
            # A find that waits for this search never gets to the release: it then fails.
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the find waited for the slow search"
            return SearchRows()

    entries = [_entry("a", "Login page"), _entry("b", "Weekend")]

    async def _asks() -> list[dict[str, Any]]:
        try:
            with monkeypatch.context() as patch:
                patch.setattr(daf, "CONTENT_WAIT_S", 0)
                first = await daf.find(_Slow(), entries, "login page")
                running = daf._running
                again = await daf.find(_Slow(), entries, "groceries")
            assert daf._running is running, "one first search runs at a time"
        finally:
            release.set()
        await async_wait_until(lambda: daf._running is None, describe=lambda: "it was kept")
        last = await daf.find(_Slow(), entries, "login page")
        return [first, again, last]

    first, again, last = asyncio.run(_asks())

    assert [shown_session(m) for m in first["matches"]] == ["a"]
    assert first["say"] == 'Found "Login page". Not read: the chats\' text.'
    assert daf.LATE_HINT in first["hint"] and "again in a minute" in first["hint"]
    assert again["matches"] == [] and daf.LATE_HINT in again["hint"]
    assert last["say"] == 'Found "Login page".' and "hint" not in last


def test_a_search_is_let_go_once_it_ends_and_a_newer_one_keeps_its_place(monkeypatch) -> None:
    async def _asks() -> None:
        loop = asyncio.get_running_loop()
        await daf.find(_EmptyLog(), [_entry("a", "Login page")], "login page")
        await asyncio.sleep(0)
        assert daf._running is None, "its result holds every session's texts"
        old, new = loop.create_future(), loop.create_future()
        monkeypatch.setattr(daf, "_running", new)
        daf._let_go(old)
        assert daf._running is new
        daf._let_go(new)
        assert daf._running is None

    asyncio.run(_asks())
