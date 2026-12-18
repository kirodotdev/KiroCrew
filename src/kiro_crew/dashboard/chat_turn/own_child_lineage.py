"""Who created a live session, and whether a conductor may write into its own children.

``_vouched_creator_of`` reads a session's gateway-vouched creator and
``_conductor_own_child_verbs_enabled`` reads ``agent.conductor_own_child_verbs``.
The own-child approval rules in ``tool_approval`` (``_targets_own_child``,
``_conductor_own_child_call``) call them; they moved here to keep that file under
the line cap.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger


def _vouched_creator_of(target: str, slots: Mapping[str, Any]) -> str:
    """The slot that created live slot *target*, by gateway-vouched lineage only, or ``""``.

    The settled session tree's parent edge first (the crew log's own record, which
    an adoption moves and a ``session_release`` clears); with no settled tree, the
    birth stamp ``_created_by`` ONLY when ``_lineage_minted`` says THIS process
    stamped it at ``session_create`` time. Never the saved ``created_by`` a restore
    reads back from transcript metadata: that file is editable by an agent's file
    tools, and the slot list's display stamp (``crew_mode.live_stamps``) falls back
    to it, so a display rule cannot be the proof an approval exemption rests on.
    """
    from kiro_crew import crew_mode

    if crew_mode.lineage_is_settled():
        tracked = crew_mode.persisted_tree_slots()
        if tracked is not None and target in tracked:
            return crew_mode.persisted_parents().get(target, "")
    child = slots.get(target)
    if child is None or not bool(getattr(child, "_lineage_minted", False)):
        return ""
    return str(getattr(child, "_created_by", "") or "")


def _conductor_own_child_verbs_enabled() -> bool:
    """``agent.conductor_own_child_verbs``, failing CLOSED (prompt) when config
    cannot be read or the ``agent`` section was discarded, as
    ``member_dispatch_enabled`` does for its own default-on switch."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        logger.warning("conductor_own_child_verbs: config read failed — prompting", exc_info=True)
        return False
    if cfg.degraded_sections & {DEGRADED_WHOLE_CONFIG, "agent"}:
        return False
    return bool(cfg.agent.conductor_own_child_verbs)
