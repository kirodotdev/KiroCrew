"""The reasoning effort a turn in a Bot's thread runs at, by who started it.

A Bot's thread is ONE session, and a session's effort is resolved once, when it
is allocated (``KiroCrewConfig.resolve_session_effort``). Its turns are not one
kind, though: a person's message is rare, while worker reports, work-ledger wakes,
heartbeats and patrols arrive all day. Without this, every one of them runs at
the Bot's (or the global) effort. Here a turn no person sent runs at
``agent.role_efforts.bot_background`` when that is set, and the next person's
turn goes back to the session's own level. With it unset nothing is pushed, so
the thread behaves as on main; ``agent.role_efforts.background``, the level of
the background worker agents, never reaches a Bot's chat.

The push is live only (``AcpProvider.apply_turn_effort``): the effort picker, a
respawn and a reset still see the Bot's level.

shortcut: a person's message steered into a running background turn finishes at
the background level; it gets its own level only on a turn it opens. A card a
person clicks runs at the background level too, since ``chat_send`` starts its
turn with ``_directive_user_origin`` false (``card_origin``). Upgrade if steered
human messages or card sends turn out to need the Bot's level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.config.sections_agent_fields import BOT_BACKGROUND_ROLE
from kiro_crew.dashboard.slot_ownership import is_member_thread

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import KiroCrewConfig, logger
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _background_effort() -> str:
    """``agent.role_efforts.bot_background``, or ``""`` when unset or unreadable."""
    try:
        return KiroCrewConfig.load().agent.resolve_effort(BOT_BACKGROUND_ROLE)
    except Exception:
        logger.warning("turn effort: could not read agent.role_efforts", exc_info=True)
        return ""


async def apply_turn_kind_effort(turn: _ChatTurn) -> None:
    """Put a Bot thread's session on the level this turn's kind runs at, before its prompt.

    A turn the agent started and an observed KAS turn send no prompt and are left
    alone. A slash command a person sent puts the session's own level back: off the
    Kiro CLI it goes out as a prompt (``AcpProvider.stream_command``), so it runs at
    the level the session holds. One no person sent is left alone, so the background
    level is never pushed onto a command. A ``/prompts get`` command sends its prompt
    from the nested turn it opens, which carries the command's origin, so that
    turn is the one set here. Called after the fallback restore and model routing,
    which can re-apply a stored level, and before ``begin_turn``. Never fails the
    turn: a push that cannot run leaves the session on the level it holds.
    """
    if (
        (turn.is_slash and not turn._directive_user_origin)
        or turn._agent_started
        or turn._kas_observe
        or not is_member_thread(turn.slot)
    ):
        return
    level = "" if turn._directive_user_origin else _background_effort()
    try:
        if await turn.client.apply_turn_effort(level) and level:
            turn._applied_turn_effort = level
    except Exception:
        logger.warning(
            "turn effort: could not apply %r on %s",
            level or "the session's own",
            turn.session_key,
            exc_info=True,
        )
