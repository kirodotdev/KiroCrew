"""``sessions_find`` finds a session by its words in any script.

The table: the field that holds the words, the script, where in the text they stand, and
whether the person says one word or a loose description. Beside the session asked for
stand neighbours that share one common character or a part of a word with it: a loose
match may list one, never first. Every row runs with the gateway's Chinese dictionary and
without it (kana, Thai and a host that cannot load it have none).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any, NamedTuple

import pytest
from chat_test_helpers import shown_session

from kiro_crew import history_search_query, history_words
from kiro_crew.dashboard import desktop_agent_sessions_find as daf
from kiro_crew.dashboard import desktop_agent_sessions_words as words
from kiro_crew.dashboard.desktop_agent_sessions import Entry
from kiro_crew.history import ConversationLog


class Script(NamedTuple):
    start: str
    middle: str
    end: str
    one: str
    loose: str
    neighbours: tuple[str, ...]


SCRIPTS = {
    "simplified Chinese": Script(
        "登录页面改版计划",
        "修复登录页面跳转",
        "重做登录页面",
        "登录",
        "那个改登录页面的会话",
        ("登山计划", "页岩报告", "会议记录", "录音整理"),
    ),
    "traditional Chinese": Script(
        "登入頁面改版計畫",
        "修復登入頁面跳轉",
        "重做登入頁面",
        "登入",
        "那個改登入頁面的會話",
        ("登山計畫", "入門教學", "會議記錄", "頁岩報告"),
    ),
    "Japanese": Script(
        "ログイン画面の改修計画",
        "新しいログイン画面を直す",
        "壊れたログイン画面",
        "ログイン",
        "昨日直したログイン画面のセッション",
        ("画像の整理", "ログの保存期間", "会議のメモ", "直近の予定"),
    ),
    "Korean": Script(
        "로그인 페이지 개편 계획",
        "새 로그인페이지 수정",
        "깨진 로그인 페이지",
        "로그인",
        "로그인 페이지를 고치던 그 세션",
        ("로그 보관 기간", "인사 평가", "페인트 색상", "이 주의 할 일"),
    ),
    "Thai": Script(
        "หน้าเข้าสู่ระบบใหม่",
        "แก้หน้าเข้าสู่ระบบด่วน",
        "ปรับหน้าเข้าสู่ระบบ",
        "เข้าสู่ระบบ",
        "เซสชันที่แก้หน้าเข้าสู่ระบบนั้น",
        ("ระบบบัญชี", "หน้าร้อนนี้", "เข้าพรรษา", "ที่พักเชียงใหม่"),
    ),
    "mixed": Script(
        "login页面改版计划",
        "修复login页面跳转",
        "重做login页面",
        "login",
        "那个修login页面的会话",
        ("logo设计", "页岩报告", "修车预约", "会议记录"),
    ),
    "full-width": Script(
        "ｌｏｇｉｎ２０ page plan",
        "new ＬＯＧＩＮ２０ page",
        "broken page ｌｏｇｉｎ２０",
        "login20",
        "the session about the ｌｏｇｉｎ２０ page",
        ("log rotation", "page count", "20 invoices", "２０ blog posts"),
    ),
    "English": Script(
        "Login page redesign",
        "Fix login page jump",
        "Broken login page",
        "login",
        "the session where I was fixing the login page",
        ("Logo design", "Page count", "Blog in progress", "Where to eat"),
    ),
}
FIELDS = ("title", "folder", "tag", "summary", "chat")
PLACES = ("start", "middle", "end")


@pytest.fixture(params=["dictionary", "no dictionary"])
def dictionary(request) -> Iterator[bool]:
    has = request.param == "dictionary"
    if has:
        pytest.importorskip("rjieba")
        history_search_query.register_cjk_segmenter(history_words.segment_runs)
    yield has
    history_search_query.reset_cjk_segmenter_for_tests()


def _entry(slot: str, **fields: Any) -> Entry:
    base = {"title": f"#{slot[-1]}", "state": "idle", "last_activity": "", "folder": "", "tags": ()}
    return Entry(slot=slot, identity=slot, file=f"dashboard_{slot}", **{**base, **fields})


def _roster(log: ConversationLog, field: str, texts: list[str]) -> list[Entry]:
    entries = []
    for i, text in enumerate(texts):
        slot = f"s{i}"
        if field == "chat":
            log.append(f"dashboard:{slot}", "user", text)
            entries.append(_entry(slot))
        else:
            entries.append(
                _entry(
                    slot,
                    **{field if field != "tag" else "tags": text if field != "tag" else (text,)},
                )
            )
    return entries


@pytest.mark.parametrize("ask", ["one", "loose"])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("field", FIELDS)
def test_the_session_is_found_and_no_neighbour_wins(
    tmp_path, dictionary, field, script, place, ask
) -> None:
    row = SCRIPTS[script]
    log = ConversationLog(base_dir=tmp_path)
    # The neighbours first, so a tie would not hide behind the order.
    entries = _roster(log, field, [*row.neighbours, getattr(row, place)])
    target = entries[-1].slot

    out = asyncio.run(daf.find(log, entries, getattr(row, ask)))

    found = [shown_session(m) for m in out["matches"]]
    assert found[:1] == [target], out["say"]
    if ask == "one":
        assert found == [target], "a part of the word is not the word"


@pytest.mark.parametrize(
    "ask", ["那个会话", "那個會話", "あのセッション", "그 세션을", "เซสชันนั้น"]
)
def test_words_that_only_frame_the_question_name_no_session(dictionary, ask) -> None:
    # Beside a name they are dropped; alone they are kept as they stand.
    assert [word.text for word in words.ask_words(f"{ask} login")] == ["login"]
    assert words.ask_words(ask)


def test_a_lone_character_does_not_outweigh_a_word(tmp_path, dictionary) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["修改头像", "重做登录页面"])
    out = asyncio.run(daf.find(log, entries, "那个 改 登录页面 的会话"))
    assert [shown_session(m) for m in out["matches"]] == ["s1", "s0"]


def test_the_iteration_mark_belongs_to_its_name(dictionary) -> None:
    assert [word.text for word in words.ask_words("佐々木")] == ["佐々木"]


def test_the_framing_words_do_not_outweigh_the_one_that_matters(tmp_path, dictionary) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["那个会话的会话管理", "我的聊天对话", "登录页面"])
    out = asyncio.run(daf.find(log, entries, "找到那个关于登录的会话"))
    assert [shown_session(m) for m in out["matches"]] == ["s2"]


def test_a_long_sentence_without_spaces_is_not_one_word_and_its_cut_is_said(
    tmp_path, dictionary
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    ask = (
        "上周我们修改数据库备份脚本然后更新服务器证书最后测试支付接口"
        "并且整理客户反馈邮件安排季度会议准备财务报表检查网络设备"
    )
    entries = _roster(log, "title", ["午饭吃什么", "更新服务器证书"])
    out = asyncio.run(daf.find(log, entries, ask))
    if dictionary:
        assert shown_session(out["matches"][0]) == "s1"
        assert "Only 12 words of the query were matched. Left out: " in out["hint"]


def test_a_reason_and_the_line_show_the_texts_own_letters(tmp_path, dictionary) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = [
        _entry("s0", title="周一", tags=("ＬＯＧＩＮ页面",)),
        _entry("s1", title="修复“登录”页面"),
    ]
    (tag,) = asyncio.run(daf.find(log, entries, "login"))["matches"]
    assert tag["reason"] == "Its tag has the word ＬＯＧＩＮ."
    assert asyncio.run(daf.find(log, entries, "“登录”"))["say"].endswith(
        'Nearest: "修复“登录”页面".'
    )


def test_one_character_is_a_word_and_the_chats_are_said_to_be_left_out(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["报税材料", "午饭"])
    out = asyncio.run(daf.find(log, entries, "税"))
    assert [shown_session(m) for m in out["matches"]] == ["s0"]
    assert "one character is too short" in out["hint"]


@pytest.mark.parametrize(
    "ask, name",
    [
        ("佐々木", "佐々木さんの依頼"),
        ("さくら", "さくらの準備"),
        ("한글", "한글 문서"),
        # A word with a particle the text does not have, and one after a long lead-in.
        ("결제를", "결제 오류"),
        ("先週みんなで長く相談した決済画面", "決済画面"),
    ],
)
def test_a_word_is_found_as_its_script_writes_it(tmp_path, dictionary, ask, name) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["佐藤さん", "한국 여행", name])
    out = asyncio.run(daf.find(log, entries, ask))
    assert shown_session(out["matches"][0]) == "s2"


# ── terms with a sign in them, and lone characters ──

#: The term, a text that holds it, and near neighbours: its letters apart, or inside a word.
SIGNED = {
    "R&D": ("The R&D budget", ("rows and dates", "side R, side D", "card board", "BR&DX notes")),
    "1.2.3": ("Release 1.2.3 notes", ("1 of 2 in 3 parts", "build 11.2.34", "3 then 2 then 1")),
    "C++": ("Fix the C++ crash", ("Fix the C crash", "c + plus", "misc stuff")),
    "C#": ("A C# service", ("A C service", "misc#4 item", "sharp c")),
    "A/B": ("The A/B test", ("data/bin cleanup", "a plan, b plan", "absent")),
    "v2": ("Ship v2 today", ("Ship v20 today", "mov2 files", "v and 2")),
    "Q3": ("Our Q3 goals", ("Our Q30 codes", "q or 3", "seq3 data")),
    "x": ("The x axis", ("extra boxes", "max value", "xx rows")),
    "5": ("Phase 5 plan", ("room 500", "the 15th", "v5 notes")),
    "税": ("税务申报", ("午饭", "会议")),
}
#: Too short for the chats to be searched for: found in a title, a folder, a tag, a summary.
LONE = ("x", "5", "税")


@pytest.mark.parametrize("ask", ["{}", "the session about {} last week"])
@pytest.mark.parametrize("term", SIGNED)
@pytest.mark.parametrize("field", FIELDS)
def test_a_term_with_a_sign_is_one_word_as_it_is_written(tmp_path, field, term, ask) -> None:
    text, neighbours = SIGNED[term]
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, field, [*neighbours, text])

    out = asyncio.run(daf.find(log, entries, ask.format(term)))

    searched = "one character is too short" not in out.get("hint", "")
    assert searched is (term not in LONE or ask != "{}"), "the hint says whether a search ran"
    if field == "chat" and term in LONE:
        assert out["matches"] == [], "one character is in nearly every chat"
        return
    found = [shown_session(m) for m in out["matches"]]
    # A chat with a text like it comes after the one that has it.
    assert found[:1] == [entries[-1].slot] and (field == "chat" or len(found) == 1)


@pytest.mark.parametrize("ask", ["R&D", "A/B", "v2"])
def test_letters_apart_do_not_hide_the_hint_to_the_closed_chats(tmp_path, ask) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "chat", ["read the board, a bad day, v20", "data/bin and mov2"])
    out = asyncio.run(daf.find(log, entries, ask))
    assert all(m["reason"] == daf.CHAT_REASON for m in out["matches"])
    assert not out["say"].startswith("Found") and out["hint"] == daf.OLDER_CHATS_HINT


@pytest.mark.parametrize(
    "ask, text",
    [
        ("sign-in", "Fix the sign in page"),
        ("login-page", "Login page redesign"),
        ("(R&D)", "The R&D budget"),
        ("修复C++崩溃", "C++崩溃"),
        ("login,", "Login page"),
        ("Ｃ＋＋", "C++ crash"),
    ],
)
@pytest.mark.parametrize("field", ["title", "chat"])
def test_a_sign_does_not_make_a_plain_word_strict(tmp_path, field, ask, text) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, field, ["Groceries", text])
    out = asyncio.run(daf.find(log, entries, ask))
    assert [shown_session(m) for m in out["matches"]] == ["s1"]


def test_a_chat_that_has_a_word_only_inside_others_ranks_last(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "chat", ["the weekly report", "which port is open", "ports to open"])
    out = asyncio.run(daf.find(log, entries, "port"))
    assert shown_session(out["matches"][-1]) == "s0" and len(out["matches"]) == 3
