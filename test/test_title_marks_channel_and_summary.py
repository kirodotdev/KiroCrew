"""The channel conversation name and the session summary keep a CJK mark pair inside them.

Both trim ``label_guard.TITLE_WRAP_CHARS`` from the ends of a model's reply, as
the dashboard chat title does, and keep a pair the reply holds as part of its
name: a channel conversation the model names "《三体》读后感" is stored as
"《三体》读后感", and a past session summarised as "阅读《三体》" shows
"阅读《三体》" in the Older-sessions pane, the same marks the dashboard title keeps.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.handlers.sessions_parts import summaries
from kiro_crew.history import ConversationLog
from kiro_crew.messaging.auto_title import clean_title

# A pair the reply holds as part of its name: at the front, at the end, before a
# final stop, twice, and inside a pair or quotes that wrap the whole reply.
KEPT = [
    ("《三体》读后感", "《三体》读后感"),
    ("阅读《三体》", "阅读《三体》"),
    ("阅读《三体》。", "阅读《三体》"),
    ("「設定」画面の修正", "「設定」画面の修正"),
    ("画面「設定」", "画面「設定」"),
    ("『鬼滅の刃』の感想", "『鬼滅の刃』の感想"),
    ("《三体》与《球状闪电》", "《三体》与《球状闪电》"),
    ("「《三体》读后感」", "《三体》读后感"),
    ("“《三体》读后感”", "《三体》读后感"),
    ("映画『君の名は。』", "映画『君の名は。』"),
    ('《"三体"》读后感', '《"三体"》读后感'),
]

# What both already did and keep doing: a pair that wraps the whole reply comes
# off, as do a final stop and ASCII or curly quotes.
UNCHANGED = [
    ("《三体》", "三体"),
    ("「修复会话标题语言」", "修复会话标题语言"),
    ("『チャットタイトル』", "チャットタイトル"),
    ("修复会话标题语言。", "修复会话标题语言"),
    ("“Dune” book review", "Dune” book review"),
    ("'Tis the season", "Tis the season"),
    ("Fix login bug", "Fix login bug"),
]


@pytest.mark.parametrize(("reply", "name"), KEPT + UNCHANGED)
def test_the_channel_name_keeps_a_pair_inside_it(reply, name):
    assert clean_title(reply) == name


@pytest.mark.parametrize(("reply", "_name"), KEPT + UNCHANGED)
def test_the_channel_name_keeps_the_marks_the_dashboard_title_keeps(reply, _name):
    assert clean_title(reply) == chat_title._clean_title(reply)


async def _summarize(tmp_path, monkeypatch, reply: str) -> tuple[str, str | None]:
    """Run ``_summarize_one`` on a two-message chat whose model reply is *reply*."""
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat", "user", "what did you make of the book")
    log.append("chat", "assistant", "a summary of the first volume")

    async def _reply(*_args, **_kwargs):
        return reply

    monkeypatch.setattr(summaries, "run_bg_oneliner", _reply)
    state = SimpleNamespace(conversation_log=log, sessions=SimpleNamespace())
    out = await summaries._summarize_one(state, "chat")
    return out, log.get_cached_summary("chat")


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "summary"), KEPT + UNCHANGED)
async def test_the_summary_keeps_a_pair_inside_it(tmp_path, monkeypatch, reply, summary):
    assert await _summarize(tmp_path, monkeypatch, reply) == (summary, summary)


# A verdict the model wraps in a mark pair is still a verdict, not a name.
VERDICTS = ["「SKIP：挨拶のみ」と判断", "「SKIP」"]


@pytest.mark.parametrize("reply", VERDICTS)
def test_a_wrapped_verdict_is_not_a_channel_name(reply):
    assert clean_title(reply) == ""


@pytest.mark.parametrize("reply", VERDICTS)
def test_a_wrapped_verdict_is_not_a_dashboard_title(reply):
    assert chat_title._validate_title_reply(reply) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", VERDICTS)
async def test_a_wrapped_verdict_is_not_a_summary(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == ("", None)


# A refusal that opens inside a mark pair: the kept opening mark must not hide it.
REFUSALS = [
    "「I cannot access that link」 — no browser available",
    "《I'm sorry, but I cannot》 open the page",
]


@pytest.mark.parametrize("reply", REFUSALS)
def test_a_refusal_that_opens_with_a_mark_is_not_a_channel_name(reply):
    assert clean_title(reply) == ""


@pytest.mark.parametrize("reply", REFUSALS)
def test_a_refusal_that_opens_with_a_mark_is_not_a_dashboard_title(reply):
    assert chat_title._validate_title_reply(reply) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", REFUSALS)
async def test_a_refusal_that_opens_with_a_mark_is_not_a_summary(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == ("", None)
