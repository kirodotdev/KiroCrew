"""The session summary trims the same wrap characters as the chat titles.

``_summarize_one`` takes the first line of the model's reply, trims the quotes
and the final stop it wraps the line in, and only then asks whether the reply
is the ``SKIP`` verdict. A reply in a CJK or curly-quote language keeps its
quotes under an ASCII-only trim, so a quoted ``SKIP`` reads as a summary and is
cached for the session.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.handlers.sessions_parts import summaries
from kiro_crew.history import ConversationLog

_BARE = "Fix login page bug"


async def _summarize(tmp_path, monkeypatch, reply: str) -> tuple[str, str | None]:
    """Run ``_summarize_one`` on a one-message chat whose model reply is *reply*."""
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat", "user", "the login page throws on submit")
    log.append("chat", "assistant", "fixed the handler")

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
        pytest.param("\u201cSKIP\u201d", id="curly-double"),
        pytest.param("\u2018SKIP\u2019", id="curly-single"),
        pytest.param("\u300cSKIP\u300d\u3002", id="cjk-corner-and-stop"),
    ],
)
async def test_wide_quoted_skip_is_a_verdict(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == ("", None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(f"\u201c{_BARE}\u201d", id="curly"),
        pytest.param(f"\u300c{_BARE}\u300d\u3002", id="cjk-corner-and-stop"),
        pytest.param(f"\u300a{_BARE}\u300b", id="cjk-angle"),
        pytest.param(f"{_BARE}\u3002", id="cjk-stop"),
        pytest.param(f"'{_BARE}'.", id="ascii-single-then-period"),
    ],
)
async def test_wide_wrap_is_trimmed_from_the_summary(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == (_BARE, _BARE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(f'"{_BARE}"', _BARE, id="double"),
        pytest.param(f"{_BARE}.", _BARE, id="period"),
        pytest.param("SKIP", "", id="bare-skip"),
        pytest.param('"SKIP"', "", id="ascii-skip"),
        pytest.param(f'"{_BARE}"\n\nExtra line.', _BARE, id="first-line-only"),
    ],
)
async def test_ascii_replies_behave_as_before(tmp_path, monkeypatch, reply, expected):
    out, cached = await _summarize(tmp_path, monkeypatch, reply)
    assert out == expected
    assert cached == (expected or None)
