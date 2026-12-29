"""A generated title keeps a CJK mark pair that sits INSIDE the name.

``chat_title._clean_title`` trims the quotes and the final stop a model wraps a
title in (``label_guard.TITLE_WRAP_CHARS``). Trimming each end on its own also
takes one half of a pair the title holds as part of its name: a zh title that
opens with a book title, "《三体》读后感", was stored as "三体》读后感", and one
that ends with it, "阅读《三体》", as "阅读《三体". The tests drive the reply
through the two generation entry points every dashboard title runs through
(the first title and its refresh; "Regenerate title" and the fork pass use the
first) and through the shared validator.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import chat_title

# Each paired mark the title may hold, at the front and at the end of the name.
KEPT_PAIRS = [
    ("《三体》读后感", "《三体》读后感"),
    ("阅读《三体》", "阅读《三体》"),
    ("阅读《三体》。", "阅读《三体》"),
    ("“《三体》读后感”", "《三体》读后感"),
    ("「設定」画面の修正", "「設定」画面の修正"),
    ("「設定」画面の修正。", "「設定」画面の修正"),
    ("画面「設定」", "画面「設定」"),
    ("『鬼滅の刃』の感想", "『鬼滅の刃』の感想"),
    ("感想『鬼滅の刃』", "感想『鬼滅の刃』"),
    ("《三体》与《球状闪电》对比", "《三体》与《球状闪电》对比"),
    ("《三体》与《球状闪电》", "《三体》与《球状闪电》"),
    ("《三体》与《球状闪电》。", "《三体》与《球状闪电》"),
    ("「設定」と「表示」", "「設定」と「表示」"),
    ("阅读「《三体》」", "阅读「《三体》」"),
    ("「《三体》读后感」", "《三体》读后感"),
]

# What the pin already does and must keep doing: a whole-title wrapper, ASCII
# and curly quotes (the trim the channel titler shares, pinned by
# test_label_apology_refusal.py; a single curly closer doubles as an
# apostrophe), a final stop and an empty or all-quote reply.
UNCHANGED = [
    ("“Dune” book review", "Dune” book review"),
    ("“I’m Sorry” song meaning", "I’m Sorry” song meaning"),
    ("《三体》", "三体"),
    ("「修复会话标题语言」", "修复会话标题语言"),
    ("“修复会话标题语言”", "修复会话标题语言"),
    ("『チャットタイトル』", "チャットタイトル"),
    ("修复会话标题语言。", "修复会话标题语言"),
    ('"Kiro Crew launch blog"', "Kiro Crew launch blog"),
    ("'Tis the season", "Tis the season"),
    ("‘Python’s GIL’", "Python’s GIL"),
    ("Fix v1.2.", "Fix v1.2"),
    ('"""', ""),
    ("“”", ""),
    ("。", ""),
    ("", ""),
]


@pytest.mark.parametrize(("raw", "expected"), KEPT_PAIRS + UNCHANGED)
def test_clean_title_keeps_a_pair_inside_the_name(raw: str, expected: str) -> None:
    assert chat_title._clean_title(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), KEPT_PAIRS)
def test_validated_reply_keeps_the_pair(raw: str, expected: str) -> None:
    assert chat_title._validate_title_reply(raw) == expected


@pytest.mark.parametrize("raw", ["“SKIP”", "「SKIP」", "《KEEP》", '"SKIP"'])
def test_a_quoted_verdict_is_still_no_title(raw: str) -> None:
    assert chat_title._validate_title_reply(raw) == ""


def _settings(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    async def _fake_oneliner(_sessions, _prompt, **_kw):
        return reply

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    monkeypatch.setattr(
        chat_title,
        "_title_call_settings",
        lambda: replace(chat_title._UNCONFIGURED_TITLE_CALL, ui_language="zh-CN"),
    )


_MESSAGES = [
    {"role": "user", "content": "帮我写一篇《三体》的读后感"},
    {"role": "assistant", "content": "好的，下面是一篇读后感的提纲。"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "expected"), KEPT_PAIRS)
async def test_first_title_keeps_the_pair(monkeypatch, raw: str, expected: str) -> None:
    _settings(monkeypatch, raw)
    state = SimpleNamespace(sessions=SimpleNamespace())

    assert await chat_title._generate_title_via_kiro(state, _MESSAGES) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "expected"), KEPT_PAIRS)
async def test_refreshed_title_keeps_the_pair(monkeypatch, raw: str, expected: str) -> None:
    _settings(monkeypatch, raw)
    state = SimpleNamespace(sessions=SimpleNamespace())

    title = await chat_title._generate_refreshed_title(state, _MESSAGES, "读书笔记")
    assert title == expected
