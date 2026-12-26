"""What ``restyle_as_owner`` tells the Bot when it hands back no rewrite.

A refusal can come after the provider answered: the answer repeated the owner's own
lines, the chat changed while the rewrite ran, the answer could not be redacted, or a
temporary backend error ended the stream after the prompt was sent. The text the Bot
reads then says that no rewritten text came back, never that no rewrite ran. Every text
here is synthetic.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    ADA,
    ANSWER,
    LINK,
    THREAD,
    _quiet_sel,
    _restyle,
    _save,
    _seed,
    _state,
    _thread,
    personal,
)

from kiro_crew import mcp_mate
from kiro_crew import member_writing_style_turn as turn
from kiro_crew.acp.client import AcpError

pytestmark = pytest.mark.usefixtures("ample_host_free_memory", "personal")

#: Wordings that say no rewrite ran, which is false once the provider answered.
_NO_REWRITE_RAN = ("nothing was rewritten", "could not run", "is not run", "runs no rewrite")


def test_the_tool_says_no_text_came_back_when_an_answer_was_withheld(monkeypatch):
    monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: (f"dashboard:{THREAD}", ""))
    monkeypatch.setattr(
        mcp_mate,
        "_post",
        lambda *_a, **_k: {
            "error": "the rewrite repeated the owner's own lines, so it is not handed back",
            "code": "writing_style_echo",
        },
    )
    out = mcp_mate._call_tool_inner("restyle_as_owner", {"text": "Dear Sam, a draft."})
    assert "writing_style_echo" in out
    assert "Keep your own draft; no rewritten text was returned." in out
    assert not any(claim in out for claim in _NO_REWRITE_RAN)


@pytest.mark.parametrize("change", ["link", "temporary", "answer-redaction", "transient"])
def test_a_refusal_after_the_answer_does_not_say_no_rewrite_ran(monkeypatch, change):
    from kiro_crew import platform

    _seed(ADA)
    _save()
    state = _state()
    slot = _thread(state)
    real_redact = platform.redact_via_context

    def fail_on_the_answer(text: str) -> str:
        if text == ANSWER:
            raise platform.PlatformCompositionError("composition failed")
        return real_redact(text)

    async def rewrite(*_args: Any, admit, prompt_gate, **_kwargs: Any) -> str:
        await admit()
        prompt_gate()
        if change == "link":
            state.sessions.link = LINK  # type: ignore[attr-defined]
        elif change == "temporary":
            slot.memory_mode = "temporary"
        elif change == "transient":
            raise AcpError("temporary backend error", transient=True)
        return ANSWER

    monkeypatch.setattr(turn, "restyle", rewrite)
    if change == "answer-redaction":
        monkeypatch.setattr(platform, "redact_via_context", fail_on_the_answer)
    status, body = _restyle(state)
    assert status in (409, 502) and ANSWER not in json.dumps(body)
    assert not any(claim in body["error"] for claim in _NO_REWRITE_RAN), body["error"]
