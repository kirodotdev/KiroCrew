"""The shell commands an engine's death cut, for the turn that goes on after it.

The runtime records the commands its engine runs, and ends them once it sees the engine
die (``acp.tool_commands``). That record cannot tell later which commands those were: one
it ended and one that had finished by itself are both gone from it. So it is read as the
death is announced (:func:`note_death`), and a command that runs then is one the death
cuts. Each names its chat in its environment (``KIRO_SESSION_ID``).

Commands are recorded on Linux alone, so elsewhere no command is known to be cut.

A task step and a scheduled run start again in a new session, which shows the model no call
of the attempt before. What they are told holds for every command of that attempt
(:func:`cut_attempt`), on every platform. Fabric-only.
"""

from __future__ import annotations

import weakref
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.acp.session_tool_tree_fabric import Identity, shell_calls
from kiro_crew.session_memory_guard import linux_session_id

ONCE_ONLY = (
    "If the user asked for it to run only once, or a second run could do harm (a deploy, a "
    "message, a payment), do not run it again: say what happened and ask."
)
#: Said of a command when nobody knows what became of it.
END_UNKNOWN = (
    "may still be running, may have been stopped before its last step, or may have finished. "
    "Find out which, and which of its steps took effect, before you report on it or run it "
    f"again. {ONCE_ONLY}"
)
CUT_ATTEMPT_TEXT = (
    f"An earlier attempt at this work was cut off. Any command it had started {END_UNKNOWN}"
)

#: Dead runtime -> session id -> its commands that ran then. Gone with the runtime.
_running: "weakref.WeakKeyDictionary[Any, dict[str, list[Identity]]]" = weakref.WeakKeyDictionary()


def note_death(runtime: Any, _death: object) -> None:
    """Keep which commands *runtime* had running (a ``runtime_death`` listener)."""
    found: dict[str, list[Identity]] = {}
    for pid, start in getattr(runtime, "_tool_commands", {}).items():
        if session_id := linux_session_id(pid):  # none once it has ended
            found.setdefault(session_id, []).append((pid, start))
    _running[runtime] = found


def at_death(provider: Any) -> tuple[list[str], list[int]]:
    """The ids of the shell calls *provider*'s session had open when its engine died, and
    the processes of the commands it ran for them."""
    calls = shell_calls(provider)
    if calls is None:
        return [], []
    handle = getattr(provider, "_client", provider)._handle
    return [call_id for call_id, call in handle._tool_tracker.states() if call.is_shell], [
        pid
        for pid, start in _running.get(handle._runtime, {}).get(calls.session_id, [])
        # One from before the oldest open call is a job of a call that ended.
        if (platform_compat.process_start_boot_secs(int(start)) or 0.0) >= calls.since
    ]


def cut_attempt(provider: Any) -> str:
    """What the next attempt at the work of *provider*'s session is told: nothing when its
    engine died with no shell call open."""
    handle = getattr(getattr(provider, "_client", provider), "_handle", None)
    calls = handle._tool_tracker.states() if handle else ()
    return CUT_ATTEMPT_TEXT if any(call.is_shell for _id, call in calls) else ""
