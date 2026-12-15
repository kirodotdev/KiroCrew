"""A SKIP/KEEP verdict with a reason after a dash or a full-width mark is a verdict.

``label_guard.is_verdict_reply`` reads a verdict-plus-reason line by the
separator after the control word. An en or em dash or a horizontal bar with a
space before or after it, the doubled em dash or bar a zh/ja reply writes with
no space, and the full-width marks and the ideographic comma and full stop
separate like their ASCII forms. So a SKIP or KEEP line is never stored as the
session title, and a SKIP line, the only verdict the other prompts teach, is
never stored as the channel conversation name or the session summary.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.chat_title import _validate_title_reply
from kiro_crew.dashboard.handlers.sessions_parts import summaries
from kiro_crew.history import ConversationLog
from kiro_crew.label_guard import is_verdict_reply
from kiro_crew.messaging.auto_title import clean_title

_VERDICTS = [
    pytest.param("SKIP — just greetings so far", id="em-dash"),
    pytest.param("SKIP – too vague", id="en-dash"),
    pytest.param("skip— greetings only", id="em-dash-spaced-after"),
    pytest.param("KEEP — the title still fits", id="keep-em-dash"),
    pytest.param("SKIP ― 挨拶のみ", id="horizontal-bar"),
    pytest.param("SKIP——仅为问候", id="doubled-em-dash"),
    pytest.param("SKIP――挨拶のみ", id="doubled-horizontal-bar"),
    pytest.param("KEEP——标题仍然合适", id="keep-doubled-em-dash"),
    pytest.param("SKIP：仅为问候", id="fullwidth-colon"),
    pytest.param("SKIP，话题不清楚", id="fullwidth-comma"),
    pytest.param("SKIP；仅为问候", id="fullwidth-semicolon"),
    pytest.param("SKIP！仅为问候", id="fullwidth-exclamation"),
    pytest.param("SKIP？话题不清楚", id="fullwidth-question"),
    pytest.param("SKIP（仅为问候）", id="fullwidth-paren"),
    pytest.param("SKIP、挨拶のみ", id="ideographic-comma"),
    pytest.param("SKIP。仅为问候", id="ideographic-stop"),
    pytest.param("SKIP．挨拶のみ", id="fullwidth-stop"),
    pytest.param("KEEP：标题仍然合适", id="keep-fullwidth-colon"),
]


@pytest.mark.parametrize("reply", _VERDICTS)
def test_verdict_with_reason_is_no_title(reply):
    assert is_verdict_reply(reply, ("SKIP", "KEEP"))
    assert _validate_title_reply(reply) == ""


@pytest.mark.parametrize(
    "reply", [p for p in _VERDICTS if not p.values[0].upper().startswith("KEEP")]
)
def test_verdict_with_reason_is_no_channel_name(reply):
    # The channel namer teaches SKIP only.
    assert clean_title(reply) == ""


async def _summarize(tmp_path, monkeypatch, reply: str) -> tuple[str, str | None]:
    """Run ``_summarize_one`` on a greeting-only chat whose model reply is *reply*."""
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat", "user", "hi")
    log.append("chat", "assistant", "hello! how can I help?")

    async def _reply(*_args, **_kwargs):
        return reply

    monkeypatch.setattr(summaries, "run_bg_oneliner", _reply)
    state = SimpleNamespace(conversation_log=log, sessions=SimpleNamespace())
    out = await summaries._summarize_one(state, "chat")
    return out, log.get_cached_summary("chat")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param("SKIP — just greetings so far", id="em-dash"),
        pytest.param("SKIP——仅为问候", id="doubled-em-dash"),
        pytest.param("SKIP：仅为问候", id="fullwidth-colon"),
        pytest.param("SKIP。仅为问候。", id="ideographic-stop"),
    ],
)
async def test_verdict_with_reason_is_not_served_or_cached_as_summary(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == ("", None)


@pytest.mark.parametrize(
    "label",
    [
        "KEEP-ALIVE header bug",
        "SKIP and KEEP handling",
        "Keep–alive timer",
        "SKIP—ALIVE flag",
        "SKIP―ALIVE flag",
        "SKIP.md parser fix",
    ],
)
def test_a_label_opening_with_the_word_survives(label):
    assert not is_verdict_reply(label, ("SKIP", "KEEP"))
    assert _validate_title_reply(label) == label
