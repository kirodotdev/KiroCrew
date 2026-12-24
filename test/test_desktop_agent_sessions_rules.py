"""How ``sessions_find`` reads an ask, as two tables.

``TITLES`` is the one rule for ``Found`` (``desktop_agent_sessions_words.is_whole``): the title
has the words as they were asked, whole and in their order. Only then may the agent open the
session without a question. Its values:

* ``yes``: ``Found``.
* ``near``: listed, but nothing matches exactly and it is only named as the nearest.
* ``no``: not listed.

``PLACES`` asks for a text in a title, in the summary, folder and tags, and in a chat: outside
the title a match is never more than ``near``.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from chat_test_helpers import shown_session
from test_desktop_agent_sessions_locales import _roster

from kiro_crew.dashboard import desktop_agent_sessions_find as daf
from kiro_crew.dashboard import desktop_agent_sessions_words as words
from kiro_crew.history import ConversationLog
from kiro_crew.history_search import SearchRows

NEAREST = "Nothing matches exactly. Nearest: "

#: ask, text, in a title, in another field, in a chat
PLACES = [
    ("port", "which port", "yes", "near", "near"),
    ("port", "open ports", "near", "near", "near"),
    ("ports", "which port", "near", "near", "near"),
    ("port", "weekly report", "no", "no", "near"),
    ("log", "the login page", "near", "near", "near"),
    ("invoces", "Send the invoices", "near", "near", "no"),
    ("ui", "the ui kit", "yes", "near", "near"),
    ("ui", "build guide", "no", "no", "near"),
    ("sign-in", "the sign in page", "near", "near", "near"),
    ("login-page", "the page after login", "near", "near", "near"),
    ("node.js", "move to node.js", "yes", "near", "near"),
    ("पानी", "पानी की टंकी", "yes", "near", "near"),
    ("पानी", "पानीदार चाकू", "no", "no", "near"),
    ("יָד", "יָדית הדלת", "no", "no", "near"),
    ("4411", "order 4411", "yes", "near", "near"),
    ("4411", "order 44110", "no", "no", "near"),
    ("12345", "ticket 12346", "no", "no", "no"),
    ("v2", "ship v2", "yes", "near", "near"),
    ("v2", "ship v20", "no", "no", "near"),
    ("v2", "ship v3", "no", "no", "no"),
    ("2.3", "Release 1.2.3", "near", "near", "near"),
    ("gpt-4", "move to gpt-4o", "no", "no", "near"),
    ("R&D", "the R&D budget", "yes", "near", "near"),
    ("R&D", "side R, side D", "no", "no", "no"),
    ("C++", "the C++ crash", "yes", "near", "near"),
    ("C++", "the C crash", "no", "no", "no"),
    ("PR 12", "see #12", "near", "near", "near"),
    ("登录", "修复登录页面跳转", "near", "near", "near"),
    ("登录", "录音整理", "no", "no", "no"),
    ("ログイン", "新しいログイン画面", "near", "near", "near"),
    ("로그인", "새 로그인페이지", "near", "near", "near"),
    ("เข้าสู่ระบบ", "แก้หน้าเข้าสู่ระบบด่วน", "near", "near", "near"),
    ("修复v2", "修复 v2 版本", "near", "near", "near"),
]

#: ask, title, what is said of it
TITLES = [
    ("42", "Error 42", "yes"),
    ("42", "Error 42.", "near"),
    ("42", "Cases 42, 43", "near"),
    ("42", "Costs $42", "near"),
    ("42", "See #42", "near"),
    ("#42", "Error 42", "near"),
    ("42", "PR-42 merged", "near"),
    ("42", "Error 142", "no"),
    ("42", "Error 420", "no"),
    ("42", "The 42nd run", "no"),
    ("42", "Ship v42", "no"),
    ("42", "Took 42.5 s", "near"),
    ("2.3", "Release 2.3.", "near"),
    ("2.3", "Release 1.2.3", "near"),
    ("1.2", "Release 1.2.3", "near"),
    ("v2", "Ship v2", "yes"),
    ("v2", "Ship v20", "no"),
    ("v2", "Ship v2.1", "near"),
    ("-42", "Error -42", "yes"),
    ("-42", "Error (-42)", "near"),
    ("-42", "code=-42", "near"),
    ("-42", "Error 42", "near"),
    ("-42", "Error +42", "near"),
    ("-42", "Move to gpt-42", "near"),
    ("+42", "Error +42", "yes"),
    ("+42", "Error 42", "near"),
    ("+42", "Error -42", "near"),
    ("42", "Error -42", "near"),
    ("42", "Error +42", "near"),
    ("-1", "Ratio -1.5", "near"),
    ("exit code -1", "Exit code -1", "yes"),
    ("exit code -1", "Exit code 1", "near"),
    ("错误-42", "错误 -42 修复", "near"),
    ("错误-42", "错误 42 修复", "near"),
    ("2020-12-22", "Since 2020-12-22.", "near"),
    ("2020-12-22", "Since 2020-12-23", "no"),
    ("gpt-6", "Move to gpt-6", "yes"),
    ("gpt-6", "Move to gpt-5", "no"),
    ("gpt-6", "Move to gpt-60", "no"),
    ("a-1", "Plan a-1", "yes"),
    ("a-1", "Plan b-1", "no"),
    ("go to login", "Login page", "near"),
    ("go to login", "Go", "no"),
    ("show me the session about login", "Login page", "near"),
    ("Go", "Go", "yes"),
    ("go", "Go basics", "yes"),
    ("Go", "Google login", "no"),
    ("the session about Go", "Go", "near"),
    ("open the session about Go runtime", "Go runtime", "near"),
    ("open the session about Go runtime", "Python runtime", "near"),
    ("Open", "Open", "yes"),
    ("my session", "My session", "yes"),
    ("this one", "Groceries", "no"),
    ("打开", "打开", "yes"),
    ("打开登录", "登录页面", "near"),
    ("チャット", "チャット", "yes"),
    ("채팅", "채팅", "yes"),
    ("แชท", "แชท", "yes"),
    ("-", "Groceries", "no"),
    # New rows of the rule.
    ("42", "Budget 42,000", "near"),
    ("42,000", "Budget 42,000", "yes"),
    ("42", "Result \u221242", "near"),
    ("\u221242", "Result 42", "near"),
    ("\u221242", "Result \u221242", "yes"),
    ("42", "श्रेणी42", "near"),
    ("๑๒", "ใบแจ้งหนี้ ๑๒๓", "near"),
    ("第1章", "第1章の下書き", "near"),
    ("第1章", "第1章", "yes"),
    ("登录", "修复 登录 页面", "yes"),
    ("修复v2", "修复v2.1", "near"),
    ("版本1.2", "版本1.2.1", "near"),
    ("threshold .5", "Threshold 5", "near"),
    ("SQL数据库", "NoSQL数据库", "near"),
    ("2章", "第12章の下書き", "near"),
    ("Go runtime", "Go runtime", "yes"),
    ("Go runtime", "The Go runtime notes", "yes"),
    ("Go runtime", "Python runtime", "near"),
    ("Go runtime", "Runtime of Go", "near"),
    ("Go runtime", "Go fast runtime", "near"),
    ("open source", "Source maps", "near"),
    ("the login page", "Login page", "near"),
    ("open the session about the login page", "Login page", "near"),
    ('open the session about "Open Source"', "Source maps", "near"),
    ("take me to the 'Login page' session", "Login page", "near"),
    ("“Login page”", "Login page!", "near"),
    ("ＬＯＧＩＮ page", "Login page", "yes"),
    (
        "one two three four five six seven eight nine ten eleven twelve 1.0",
        "one two three four five six seven eight nine ten eleven twelve 2.0",
        "near",
    ),
    (
        "one two three four five six seven eight nine ten eleven twelve 1.0",
        "one two three four five six seven eight nine ten eleven twelve 1.0",
        "yes",
    ),
]


def _said(out: dict) -> str:
    if out["say"].startswith("Found "):
        return "yes"
    return "near" if out["say"].startswith(NEAREST) else "no"


@pytest.mark.parametrize("ask, title, want", TITLES)
def test_a_session_is_the_one_when_its_title_has_the_words_as_asked(
    tmp_path, ask, title, want
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    out = asyncio.run(daf.find(log, _roster(log, "title", ["Weekend", title]), ask))
    assert (_said(out), [shown_session(m) for m in out["matches"]]) == (
        want,
        [] if want == "no" else ["s1"],
    )
    assert words.is_whole(ask, title) is (want == "yes")
    # The closed chats are named while no session is the one.
    assert (daf.OLDER_CHATS_HINT in out.get("hint", "") or ask == "-") is (want != "yes")


@pytest.mark.parametrize("ask, text, title, field, chat", PLACES)
def test_a_match_outside_the_title_is_only_near(tmp_path, ask, text, title, field, chat) -> None:
    said = {}
    for place in ("title", "summary", "folder", "tag", "chat"):
        log = ConversationLog(base_dir=tmp_path / place)
        out = asyncio.run(daf.find(log, _roster(log, place, ["groceries", text]), ask))
        said[place] = _said(out)
        assert [shown_session(m) for m in out["matches"]] == ([] if said[place] == "no" else ["s1"])
    assert said == {"title": title, "summary": field, "folder": field, "tag": field, "chat": chat}
    if chat == "near":
        assert out["matches"][0]["reason"] == daf.CHAT_REASON


def test_the_one_comes_before_a_stronger_part_of_the_ask(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["Python runtime", "Go runtime", "Runtime runtime"])
    # The words of the first are in more of its fields.
    entries[0] = replace(
        entries[0], folder="runtime", tags=("runtime",), last_activity="2026-12-02"
    )
    out = asyncio.run(daf.find(log, entries, "Go runtime"))
    assert shown_session(out["matches"][0]) == "s1" and 'Best: "Go runtime".' in out["say"]


def test_a_chat_close_in_meaning_is_named_as_the_nearest(monkeypatch, tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    (entry,) = _roster(log, "chat", ["the v3 upgrade"])
    row = {"key": entry.file, "title": "", "match": "meaning", "snippet": "the v3 upgrade"}
    monkeypatch.setattr(daf, "_content_hits", lambda *_a: SearchRows([dict(row)]))
    out = asyncio.run(daf.find(log, [entry], "v2"))
    assert [m["reason"] for m in out["matches"]] == ["The chat is close in meaning."]
    assert out["say"].startswith(NEAREST)
