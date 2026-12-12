"""The two per-session readers ``DashboardState`` wires into chat runtime sharing.

``_share_principal`` answers who a session's process is shared for
(``set_share_principal_reader``); ``_share_tree_placement`` answers its session
tree's root and whether that placement is verified, which the scratch resume
checks (``set_share_tree_placement_reader``). Both read the state's live slots
only. ``state_parts.dashboard_state`` imports both by name.
"""

from __future__ import annotations

from typing import Any


def _share_tree_placement(state: Any, session_key: str) -> tuple[str, bool]:
    """The session key of *session_key*'s tree root, over this gateway's live slots.

    The provider hands a session key (``dashboard:chat-...``) while the slots, the
    creator edges and the persisted lineage are all keyed by slot name, so the key
    is folded to its slot name before the walk and the root slot is mapped back to
    the session key its turns run on (the member record is read by that key). The
    flag is :func:`crew_mode.share_tree_placement`'s verdict on the walk. No I/O.
    """
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for, effective_session_key
    from kiro_crew.dashboard.session_control_parts.crew_filing import _frame_parents
    from kiro_crew.dashboard.state import _normalize_slot_key

    slot_key = _normalize_slot_key(session_key)
    root, verified = crew_mode.share_tree_placement(
        state._slots,
        slot_key,
        _frame_parents(state),
        settled=crew_mode.lineage_is_settled(),
    )
    if root == slot_key:
        return session_key, verified
    root_slot = state._slots.get(root)
    if root_slot is not None:
        return effective_session_key(root_slot), verified
    return _history_key_for(root), verified


def _share_principal(state: Any, session_key: str) -> Any:
    """The principal this gateway stamped as *session_key*'s slot creator, or Unknown.

    A ``cron:`` key answers for its job's owner tab (``person_owner_key``).

    The provider hands a session key (``dashboard:chat-...``) while the slots are
    keyed by slot name, so the key is folded to its slot name first. A creator
    restored from disk is not read (``live_slot_creator``): the metadata line it
    comes from is agent-editable. Whether that
    principal may share is not decided here: ``share_principal_of`` asks the one
    judgement, ``shared_crew.attribution.individual_principal_id``. No I/O.
    """
    from kiro_crew.dashboard.state import _normalize_slot_key
    from kiro_crew.shared_crew.attribution import live_slot_creator
    from kiro_crew.shared_crew.contracts import Principal

    if session_key.startswith("cron:"):
        # A cron run is its job's owner's: the tab ``cron_add`` saw as a live person's.
        crons = getattr(state, "crons", None)
        job = crons.get_job(session_key.split(":")[1]) if crons is not None else None
        owner = getattr(job, "person_owner_key", "") or ""
        if not owner or owner.startswith("cron:"):
            return Principal.unknown()
        return _share_principal(state, owner)
    slot = state._slots.get(_normalize_slot_key(session_key))
    return Principal.unknown() if slot is None else live_slot_creator(slot)
