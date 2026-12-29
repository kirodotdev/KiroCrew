"""The hint a turn gets when KAS refuses a shell command it could not parse."""

from __future__ import annotations

import pytest

from kiro_crew.shell_parse_hint import SHELL_PARSE_HINT, ShellParseHint, is_shell_parse_refusal

# KAS's refusal as a dashboard turn receives it (formatShellParseErrorReason).
_REFUSAL = (
    "Output:\nTool call denied: Kiro could not parse this shell command to check it "
    "against the user's permissions. It was not run.\n"
    "Parse error at position 266: in ${(k)M}\n"
    "The same command will be denied again, even if it is valid shell. Rewrite the "
    "command based on the error and try again. If it is still rejected after a few "
    "rewrites, tell the user the command could not be checked.\n\nExit Code: -1"
)


def test_a_shell_refusal_draws_the_hint_until_it_is_sent() -> None:
    hint = ShellParseHint()
    assert hint.hint_for("ok", is_shell=True) == ""
    assert hint.hint_for(None, is_shell=True) == ""
    assert hint.hint_for(_REFUSAL, is_shell=True) == SHELL_PARSE_HINT
    # Not sent yet (a steer that failed): the next refusal still draws it.
    assert hint.hint_for(_REFUSAL, is_shell=True) == SHELL_PARSE_HINT
    hint.mark_sent()
    assert hint.hint_for(_REFUSAL, is_shell=True) == ""


def test_only_a_shell_result_that_starts_with_the_refusal_counts() -> None:
    hint = ShellParseHint()
    assert hint.hint_for(_REFUSAL, is_shell=False) == ""
    quoted = "line 1: log says\n" + _REFUSAL
    assert not is_shell_parse_refusal(quoted)
    assert hint.hint_for(quoted, is_shell=True) == ""
    assert is_shell_parse_refusal(_REFUSAL.removeprefix("Output:\n"))


def test_the_hint_names_zsh_forms_and_no_script_to_run() -> None:
    for part in ("${(P)name}", "${(s:,:)var}", "position", "file tool", "tell the user"):
        assert part in SHELL_PARSE_HINT
    # bash reads ** under globstar; and a script to run would hide its body
    # from the permission check.
    assert "**" not in SHELL_PARSE_HINT
    assert "run the file" not in SHELL_PARSE_HINT


def test_another_refusal_draws_no_hint() -> None:
    other = "Tool call denied: Kiro could not check this call against the permission rules."
    assert ShellParseHint().hint_for(other, is_shell=True) == ""


def _kas_shell_frames(outputs: list[str], kind: str = "execute") -> list[dict]:
    frames: list[dict] = []
    for i, out in enumerate(outputs):
        cid = f"kas-shell-{i}"
        args = {"command": f"for k in ${{(k)M}}; do echo $k; done # {i}"}
        frames += [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": cid,
                "title": "Running: for k in ...",
                "kind": kind,
                "status": "pending",
                "rawInput": args,
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": cid,
                "status": "failed" if kind == "execute" else "completed",
                "rawInput": args,
                "content": [{"type": "content", "content": {"type": "text", "text": out}}],
            },
        ]
    return frames


async def _kas_turn_steers(outputs: list[str], kind: str = "execute") -> list[str]:
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp._dispatch import parse_session_update
    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_TEXT_CHUNK,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    caches: dict = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
        "tool_kind_cache": {},
    }
    events: list = []
    for frame in _kas_shell_frames(outputs, kind):
        events += parse_session_update(frame, harness_backend=ACP_BACKEND_KAS, **caches)
    events += [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events))
    return [c.args[0] for c in record.calls("steer")]


class TestAKasTurn:
    @pytest.mark.asyncio
    async def test_two_parse_refusals_steer_the_hint_once(self) -> None:
        steers = await _kas_turn_steers([_REFUSAL, _REFUSAL.replace("266", "12")])
        assert steers.count(SHELL_PARSE_HINT) == 1

    @pytest.mark.asyncio
    async def test_a_plain_failure_steers_no_hint(self) -> None:
        steers = await _kas_turn_steers(["Output:\nboom\n\nExit Code: 1"])
        assert SHELL_PARSE_HINT not in steers

    @pytest.mark.asyncio
    async def test_a_file_read_that_holds_the_refusal_steers_no_hint(self) -> None:
        steers = await _kas_turn_steers([_REFUSAL], kind="read")
        assert SHELL_PARSE_HINT not in steers
