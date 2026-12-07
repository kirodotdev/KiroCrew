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
    compacts a Claude backend in place (its Claude arm, through the same
    ``kiro_crew.session._is_claude_backend`` predicate) and hands a key the
    dashboard seed writer does not support (a cron, hook, subagent or other
    linked session) to ``native``. Such a session always runs ``native``, so its
    replay and its mid-turn notice stay ``native``'s.
    """
    if not method:
        return ""
    # Read through the module at call time, as the coordinator's dependency
    # does, so both answer with the same predicate (and the same patch).
    from kiro_crew import session as _session_module

    if _session_module._is_claude_backend(turn.client):
        return ""
    if not supports_seed(turn.state, turn.session_key):
        return ""
    return method
