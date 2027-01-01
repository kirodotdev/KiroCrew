"""A prompt refused because another engine process holds the session (fabric-only).

KAS lets one process at a time write a session. It loads a session that another process
holds and then refuses its prompts, before it stores the message or asks a model. So the
same message can be sent again and runs once. A hold ends when its process closes the
session or ends, or 135 seconds after the process last renewed it.

This is the one place that knows the refusal. The chat's engine keeps its loaded copy and
reads the newer transcript when it takes the next prompt, so nothing is loaded again. When
the holder is an engine of this gateway the session is closed there, and the surface's
next send is taken. Any other holder is named to the person and waited for
(``dashboard.chat_recovery_fabric``).
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.abandoned_load_fabric import close_beside
from kiro_crew.acp.error_frames import raw_error_detail
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.platform_compat_ancestry import process_ancestry
from kiro_crew.runtime_ownership import table
from kiro_crew.taskq.dependency import KIND_DEPENDENCY_UNAVAILABLE, DependencySignal

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

ERROR_TYPE = "SessionHeldElsewhereError"

#: The engine names a program, its pid, or neither. The same error about another session
#: of a workflow starts with other words.
_HELD = re.compile(
    r"This session is loaded in another program"
    r"(?:, (?P<name>.+?))?(?: \(pid (?P<pid>\d+)\))?, which "
)


class SessionHeldElsewhere(AcpError):
    """Another program runs the session, and nothing of the message was taken.

    Waited for as a lost connection is: the same message goes again within the recovery
    window. No other model clears it, and it says nothing against the conversation, so the
    surfaces read ``held_elsewhere`` before they swap a model or start a new conversation.
    """

    held_elsewhere = True

    def __init__(
        self, session_id: str, holder: str, error: dict[str, Any], *, closing: bool = False
    ) -> None:
        code = error.get("code")
        super().__init__(
            f"This chat is open in another program{holder}, and only one program at a time "
            "can run it. Close it there, then send your message again.",
            transient=True,
            code=code if isinstance(code, int) else None,
            user_worded=True,
        )
        #: ``" (node, pid 4242)"``, ``" (pid 4242)"`` or ``""``: the same in every language.
        self.holder = holder
        #: Whether an engine of this gateway is closing it there. Then there is nobody to
        #: name, and a later send is taken.
        self.closing = closing
        self.raw_detail = raw_error_detail(error)
        self.connection_failure, self.throttle, self.server_error = True, False, False
        # Without a scope of its own it would hold back every session of the provider.
        self.dependency_signal = DependencySignal(
            KIND_DEPENDENCY_UNAVAILABLE, f"session:{session_id}", source="held_elsewhere"
        )


async def raise_if_held(handle: AcpSessionHandle, error: Any) -> None:
    """Raise :class:`SessionHeldElsewhere` when *error*, the answer to *handle*'s prompt, is
    that refusal. Not once the turn showed anything, because its prompt was taken then."""
    kas = handle._runtime.acp_backend == ACP_BACKEND_KAS
    if not kas or not isinstance(error, dict):
        return
    data, stats = error.get("data"), handle.last_prompt_stats
    if not isinstance(data, dict) or data.get("errorType") != ERROR_TYPE:
        return
    held = _HELD.match(str(error.get("message")))
    if held is None or stats.text_chunks or stats.thinking_chunks or stats.tool_calls:
        return
    name, pid = held["name"], held["pid"]
    closing = pid is not None and await _close_there(handle, int(pid))
    holder = f" ({name + ', ' if name else ''}pid {pid})" if pid else ""
    raise SessionHeldElsewhere(handle.session_id, holder, error, closing=closing)


async def _close_there(handle: AcpSessionHandle, pid: int) -> bool:
    """Start closing the session on the engine of this gateway that *pid* belongs to.

    The ownership table knows the sandbox's process, and the engine is below it. A turn
    that runs there is not cut off: a later send finds it ended. False when it is none of
    ours or runs a turn, and when the close asked for at the prompt before this one has
    ended: a program that engine started is below it too, and no close there frees it.
    """
    turn = handle._prompt_starts
    asked, closing = handle.__dict__.get("_asked_to_close", (None, None))
    if asked == (pid, turn - 1) and closing.done():
        return False
    try:
        chain = await asyncio.to_thread(process_ancestry, pid)
    except OSError:
        return False  # it ended, or it is not a process of this host
    sid = handle.session_id
    for entry in table()._entries:
        engine: Any = entry.runtime
        if (
            engine.pid in chain
            and engine is not handle._runtime
            and sid not in engine._turn_active_sessions
        ):
            closing = close_beside(engine, sid, handle._session_key or "")
            handle.__dict__["_asked_to_close"] = ((pid, turn), closing)
            return True
    return False
