"""A turn of the owner's remote credential, told by its session key alone, and what it may not do.

It takes the Bot's approval mode, Trust and YOLO as every turn of the owner's does, and leaves no
work behind: that would run on after a revoke. The key needs no live session, so a late request is
refused as well.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Final

from kiro_crew.channel_dispatch_verbs import CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS

logger = logging.getLogger(__name__)

#: What the turn route names such a turn's session: this, and the hex of its ``resp_`` id.
SLOT_PREFIX: Final = "resp-r-"
CODE: Final = "remote_credential_caller"
_NAME: Final = re.compile(re.escape(SLOT_PREFIX) + r"[0-9a-f]{32}")

#: The tools that do, or wake another session: every verb a channel agent may not call, and
#: these (``test_remote_turn.py`` sorts every built-in tool).
LEAVES_WORK: Final = frozenset(CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS) | frozenset(
    "monitor_start monitor_watch monitor_update resource_subscribe"
    " cron_add cron_update cron_resume cron_trigger cron_secret_request"
    " session_create session_fork session_send session_broadcast session_continue session_retry"
    " session_revive session_run_queued session_queue session_adopt session_handoff"
    " session_reload session_end_wait session_set_note work_dispatch work_report set_goal"
    " set_check_ins schedule subscribe".split()
)


def is_turn(session_key: Any) -> bool:
    """Whether *session_key* (a session's or its slot's) is of such a turn: the whole name the
    turn route makes, since a person's chat may start with the same letters."""
    return _NAME.fullmatch(str(session_key or "").removeprefix("dashboard:")) is not None


#: The slot names of the chats that run one API turn: ``POST /v1/responses`` and a
#: schedule's run (``resp-``, ``resp-g-`` for a grant), a Bot's wake (``resp-w``,
#: ``resp-g-w``) and ``POST /v1/chat/completions`` (``oai-chatcmpl-``), each with a hex id.
#: The id is asked for because a person's own chat may start with the same letters.
_ONE_TURN_NAME: Final = re.compile(r"(?:resp-(?:g-)?w?|oai-chatcmpl-)[0-9a-f]{8,}")


def is_one_turn(session_key: str) -> bool:
    """Whether *session_key* (a session's or its slot's) is of a chat that runs one API turn,
    a remote credential's included. No later request gets the same key."""
    name = session_key.removeprefix("dashboard:")
    return _ONE_TURN_NAME.fullmatch(name) is not None or is_turn(name)


def tool_refusal(name: str, session_key: str) -> str:
    """The answer to a call of tool *name* from such a turn that may not make it, or ``""``."""
    if name not in LEAVES_WORK or not is_turn(session_key):
        return ""
    return f"Error: a remote credential's turn cannot start work that outlives it [{CODE}]"


#: What a Bot that the credential woke, a worker of it and their sub-agents may call all the
#: same: the credential's end stops what these start (``dashboard.remote_woken``).
ENDS_WITH_THE_BOT: Final = frozenset(
    "spawn_run spawn_sub_agents spawn_continue spawn_steer session_create session_fork"
    " session_send session_broadcast session_continue session_retry session_revive"
    " session_run_queued session_queue session_adopt session_reload session_end_wait"
    " session_set_note work_dispatch work_report".split()
)


def _gateway_holds_a_record() -> bool | None:
    """Whether the gateway says it holds a record of a remote credential, in any status;
    ``None`` when it does not say."""
    from kiro_crew import mcp_core

    try:
        answer: Any = mcp_core._get("/api/crew-api/remote-credential-record", session_key="")
        held = answer.get("held")
    except Exception:  # noqa: BLE001 - no answer is an answer the caller refuses on
        logger.warning("could not ask whether a remote credential is on record", exc_info=True)
        return None
    return held if isinstance(held, bool) else None


#: The sessions of which the gateway last said that they neither are nor work for a Bot.
_no_bot: set[str] = set()  # process-cache-ok: each answer of the gateway sets it again


def _gateway_limits(session_key: str) -> bool | None:
    """Whether the gateway says that *session_key* may leave no work behind; ``None`` when it
    does not say. A gateway older than the question wakes no Bot. With no gateway only a chat that
    it called no Bot's before is free: a woken Bot still runs while the gateway restarts."""
    from kiro_crew import mcp_core

    try:
        answer: Any = mcp_core._get(
            "/api/crew-api/remote-credential-record", session_key=session_key
        )
        if answer.get("refused") is True:
            return False if session_key in _no_bot else None
        if "held" in answer:
            return False
        if isinstance(limits := answer.get("limited"), bool):
            free = not limits and answer.get("bot") is False
            (_no_bot.add if free else _no_bot.discard)(session_key)
            return limits
    except Exception:  # noqa: BLE001 - no answer is an answer the caller refuses on
        logger.warning("could not ask what a session may start", exc_info=True)
    return None


def woken_refusal(name: str) -> str:
    """The answer to a call of tool *name* from a Bot that a remote credential woke, a worker
    of it or a sub-agent of these, when what it starts would outlast the credential; or ``""``.
    The gateway refuses its own routes as well (``dashboard.card_send``)."""
    if name not in LEAVES_WORK or name in ENDS_WITH_THE_BOT:
        return ""
    from kiro_crew import mcp_core

    caller, _ = mcp_core.require_strict_session_key("")
    if not caller or (limits := _gateway_limits(caller)) is False:
        return ""
    if limits is None:
        return (
            "Error: the Kiro Crew gateway did not answer, so nothing was saved. It may be"
            f" restarting. Try again in a minute, in this same chat [{CODE}]"
        )
    return (
        "Error: a remote credential woke this Bot, so it cannot start work that outlasts the"
        f" credential [{CODE}]"
    )


def unidentified_refusal(name: str) -> str:
    """The answer to a call of tool *name* that names no session and may not be made, or ``""``.

    Such a call can be a remote credential's turn, so one that would leave work is made only
    when the gateway says it holds no record of a remote credential, an ended one included.
    Anything else it answers, or no answer, refuses. The key is the strict one, the key
    ``register_hook`` writes under; a call that has one asks the gateway nothing.
    """
    if name not in LEAVES_WORK:
        return ""
    # Deferred: this module is a leaf the gateway reads too.
    from kiro_crew import mcp_core

    # Its refusal text is not used: the one below says why this call is refused.
    caller, _ = mcp_core.require_strict_session_key("")
    if caller:
        return ""
    held = _gateway_holds_a_record()
    if held is False:
        return ""
    why = (
        "this gateway has a remote credential on record"
        if held is True
        else "the gateway did not say whether it has a remote credential on record"
    )
    return f"Error: this call names no session and {why}, so it cannot start work [{CODE}]"
