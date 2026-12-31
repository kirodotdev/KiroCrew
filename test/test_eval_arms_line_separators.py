"""Arm output is JSON Lines: a line ends at ``\\n`` only, never at U+2028, U+2029 or U+0085."""

from __future__ import annotations

import json

import pytest

from kiro_crew.eval.arms import ARMS, Caps

CAPS = Caps(timeout_s=60, credits=1, usd=1)  # flake-ok: a cap rendered into argv, never waited on
SEPARATORS = ["\u2028", "\u2029", "\u0085"]


def _stream(*objs: dict) -> str:
    # Claude Code prints with JSON.stringify, which leaves these characters unescaped.
    return "\n".join(json.dumps(o, ensure_ascii=False) for o in objs) + "\n"


@pytest.mark.parametrize("sep", SEPARATORS)
def test_claude_result_line_with_a_unicode_line_separator_is_still_the_result(sep):
    text = _stream(
        {"type": "system", "subtype": "init"},
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": 0.5,
            "result": f"done{sep}ok",
        },
    )
    out = ARMS["claude-code"].parse(0, text)
    assert (out.status, out.cost) == ("done", 0.5)


@pytest.mark.parametrize("sep", SEPARATORS)
def test_crew_payload_with_a_unicode_line_separator_is_still_the_payload(sep):
    payload = {"status": "done", "asks": 0, "credits": 2.0, "error": f"a{sep}b"}
    out = ARMS["crew-chat"].parse(0, json.dumps(payload, ensure_ascii=False) + "\n")
    assert (out.status, out.cost) == ("done", 2.0)


@pytest.mark.parametrize("sep", SEPARATORS)
def test_claude_followup_finds_the_session_past_a_unicode_line_separator(
    sep, monkeypatch, tmp_path
):
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    previous = _stream(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": f"x{sep}y"}]}},
        {"type": "result", "subtype": "success", "session_id": "s-1", "result": f"p{sep}q"},
    )
    argv = ARMS["claude-code"].followup_argv("r2", previous, "/repo", CAPS, "", ["Read"])
    assert argv[argv.index("--resume") + 1] == "s-1"
