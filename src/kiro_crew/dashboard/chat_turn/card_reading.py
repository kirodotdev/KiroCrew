"""A chat card's reading of a shell command, and asking again when its script changed."""

from __future__ import annotations

from typing import Any

from kiro_crew.approval_reading.analyzer import files_run
from kiro_crew.approval_reading.gateway import Watch, keep_reading, reading_args, watched
from kiro_crew.dashboard.effective_mode import MODE_NORMAL, effective_chat_mode
from kiro_crew.sel import sel

#: What the chat and a Slack copy of the card say about a press that ran nothing.
ASKS_AGAIN = "Nothing ran: a script changed after the card read it, so it is asking again."


def open_reading(
    turn: Any,
    event: Any,
    perm_meta: dict[str, str],
    override: bool,
    soft: bool,
    changed: list[dict[str, str]] | None,
) -> tuple[Watch | None, bool]:
    """Start the reading of *event*'s command and name it on *perm_meta*.

    Returns the watch on its script files, and whether the command runs one.
    No gate or grant reads the reading.
    """
    call = reading_args(event)
    if not call:
        return None, False
    if override:
        why = "deny_override"
    elif soft:
        why = "soft_confirm"
    elif turn._web_ask or turn._bot_limit_held:
        why = "rule"
    elif effective_chat_mode(turn.state, turn.slot, turn).mode == MODE_NORMAL:
        why = "yolo_off"
    else:
        why = "unknown"
    ident = keep_reading(
        call["shell_command"],
        cwd=call["shell_cwd"],
        why=why,
        run_cwd=call["shell_run_cwd"],
        changed=changed,
    )
    if not ident:
        return None, False
    perm_meta["reading_id"] = ident
    runs_a_script = bool(files_run(call["shell_command"], call["shell_run_cwd"]))
    if runs_a_script:
        perm_meta["runs_script"] = "1"
    return watched(ident), runs_a_script


async def ask_again(turn: Any, event: Any, changed: list[dict[str, str]], prompt: Any) -> Any:
    """Run nothing for this yes, and put the call to *prompt* (the card) again."""
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=turn.slot.agent or "kirocrew",
        source="dashboard",
        tool_name="approval_decision",
        tool_kind=event.tool_kind,
        outcome="rejected",
        request_id=event.request_id,
        metadata={"reason": "script_changed"},
    )
    turn.slot.append("system", ASKS_AGAIN, "msg msg-info")
    return await prompt(turn, event, changed)
