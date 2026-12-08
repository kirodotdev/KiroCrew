"""The dashboard's answer to whether a rotation compaction can re-seed a session.

The compaction coordinator owns no transcript, so it asks the surface through
``SessionManager.set_compaction_seed_probe`` before it projects a rotation: a
``soft`` successor is re-seeded from the dashboard transcript by its replay, and
nothing else re-seeds it. :func:`supports_seed` answers from the slot registry
alone, with no transcript read. Only a tab's own session and transcript key answer
``True``, so linked sessions and unbound channel-born tabs keep ``native``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.autonudge import is_channel_key
from kiro_crew.session_surface import dashboard_tab_name

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def _seed_slot(state: DashboardState, key: str) -> Any | None:
    """The slot whose transcript would re-seed *key*'s successor, or ``None``.

    The channel check comes first: a Slack or Discord conversation keeps its own
    session key even while a dashboard tab mirrors it. The tab is the one the
    dashboard published for *key* (``dashboard_tab_name``), else the routed slot
    key: a task-review tab is named ``task-review-<token>``, which no routing of
    its ``taskrunner:`` key spells. The slot's own session and transcript keys
    are then the positive allowlist: an ordinary dashboard tab owns its
    ``dashboard:<slot>`` key, and a task-review tab owns its minted
    ``taskrunner:`` key. An unbound channel-born tab runs under
    ``dashboard:<name>`` but writes the channel transcript; replaying its session
    key would not carry that history, so it keeps ``native``. Cron, hook,
    subagent, workflow and other linked sessions belong to their producer, so
    their displayed tab cannot authorize a rotation.
    """
    if is_channel_key(key):
        return None
    # circular import: chat_utils imports dashboard.state at module scope, and
    # state registers this writer, so module-scope imports here would close
    # state -> compaction_seed -> chat_utils -> state.
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key, slot_history_key
    from kiro_crew.dashboard.slot_ownership import own_session_key

    slot_key = dashboard_tab_name(key) or dashboard_slot_key(key)
    if not slot_key:
        return None
    slot = state.get_slot(slot_key)
    if slot is None or own_session_key(slot) != key or slot_history_key(slot) != key:
        return None
    return slot


def supports_seed(state: DashboardState, key: str) -> bool:
    """Whether this dashboard holds a transcript that re-seeds *key* (no transcript read)."""
    return _seed_slot(state, key) is not None
