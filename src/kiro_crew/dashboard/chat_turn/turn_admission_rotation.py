"""The compaction method a dashboard turn reports, narrowed to ``native`` for a
session the coordinator would not rotate (``_rotation_method_for_session``). The
configured method itself is ``session_compaction_methods.configured_rotation_method``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.compaction_seed import supports_seed

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _rotation_method_for_session(turn: _ChatTurn, method: str) -> str:
    """*method* when the coordinator would rotate the session this turn holds, else ``""``.

    Read after the session claim, once ``turn.client`` is final. The coordinator
    answers whether a threshold compaction of this key and backend reaches its
    method ladder (``SessionManager.reaches_method_ladder``): it compacts a
    Claude backend in place, and leaves a harness-managed backend (KAS) at the
    global threshold to summarize on its own. It also hands a key the dashboard
    seed writer does not support (a cron, hook, subagent or other linked
    session) to ``native``. Such a session always runs ``native``, so its replay
    and its mid-turn notice stay ``native``'s. A verdict that cannot be read
    takes ``native`` too: this read never ends a turn.
    """
    if not method:
        return ""
    try:
        on_ladder = turn.state.sessions.reaches_method_ladder(turn.session_key, turn.client)
    except Exception:
        logger.warning(
            "reaches_method_ladder failed for %s; the turn reports native",
            turn.session_key,
            exc_info=True,
        )
        return ""
    # `is not True`: only the manager's own verdict counts, never a truthy stand-in.
    if on_ladder is not True:
        return ""
    if not supports_seed(turn.state, turn.session_key):
        return ""
    return method
