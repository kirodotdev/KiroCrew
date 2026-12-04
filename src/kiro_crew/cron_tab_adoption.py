"""Owner-gated adoption of pre-upgrade cron tabs (finding R6-2).

A tab a cron opened BEFORE the witness fix shipped carries a ``cron:<id>`` creator
stamp on its transcript but has no record in :mod:`kiro_crew.cron_slot_witness`, so
it is HELD: fenced on restore and refused on reopen, treated exactly as a forged
stamp would be. A genuine pre-upgrade stamp and a forged one are indistinguishable
on disk -- that sameness IS finding R6-2 -- so nothing auto-trusts them; an
automatic vouch at startup would be an opening a planted cron could drive.

The OWNER adopts the genuine ones deliberately. :func:`held_cron_tabs` lists the
held tabs and :func:`adopt_cron_tabs` writes their witnesses. Both are host-side:
the witness leaf is masked in every sandbox, so an in-sandbox caller writes only a
lost stand-in and the real witnesses are untouched. The CLI (``kirocrew cron``
``adopt-tabs``) refuses an in-sandbox caller outright, and the dashboard route is
owner-only. A held tab stays an ordinary person tab until adopted, with its history
untouched; adopting one only writes the gateway's witness for its existing stamp.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_CRON_PREFIX = "cron:"

#: The fewest held tabs an owner notice names before it summarises the rest.
_NOTICE_NAME_LIMIT = 5


@dataclass(frozen=True)
class HeldCronTab:
    """A pre-upgrade cron tab awaiting the owner's adoption."""

    slot_key: str
    cron_key: str
    title: str
    created_at: str


def held_cron_tabs(log: Any) -> list[HeldCronTab]:
    """Every persisted tab whose creator is a ``cron:`` key with no witness yet.

    Read-only. A session whose metadata cannot be read is skipped (it cannot be
    adopted without a readable ``cron:`` stamp anyway). Blocking file IO.
    """
    if log is None:
        return []
    from kiro_crew import cron_slot_witness
    from kiro_crew.dashboard.session_control_parts.caller_access import UNATTENDED_SLOT_PREFIXES
    from kiro_crew.dashboard.slot_persistence.restore_inputs import _recent_session_slot_name

    try:
        sessions = log.list_sessions_indexed()
    except Exception:
        logger.debug("held cron-tab scan: sessions unreadable", exc_info=True)
        return []
    held: list[HeldCronTab] = []
    for session in sessions:
        history_key = str(session.get("key", ""))
        slot_key = _recent_session_slot_name(history_key)
        if not slot_key:
            continue
        if slot_key.casefold().startswith(UNATTENDED_SLOT_PREFIXES):
            # A gateway job/run tab (``cron-``/``workflow-``): no cron chat route opens
            # one, so a ``cron:`` stamp here is not a genuine pre-upgrade tab. Never
            # list or adopt it, or a planted stamp on it could be handed a witness by
            # a bulk `adopt-tabs` and then have its fence lifted (R6-2).
            continue
        try:
            meta, readable = log.get_metadata_status(history_key)
        except Exception:
            logger.debug("held cron-tab scan: metadata unreadable for %s", history_key)
            continue
        if not readable:
            continue
        created_by = str(meta.get("created_by") or "")
        if not created_by.startswith(_CRON_PREFIX):
            continue
        if cron_slot_witness.witnessed_cron_creator(slot_key):
            continue
        held.append(
            HeldCronTab(
                slot_key=slot_key,
                cron_key=created_by,
                title=str(meta.get("title") or slot_key),
                created_at=str(meta.get("created_at") or ""),
            )
        )
    return held


def adopt_cron_tabs(log: Any, slot_keys: "list[str] | None" = None) -> list[str]:
    """Write the witness for each held tab named in *slot_keys* (all held when ``None``).

    Returns the slot keys actually adopted (whose witness now reads back). Only a tab
    this process finds HELD is written -- the cron key comes from the tab's own
    persisted stamp, never from the caller -- so this cannot mint a witness for a slot
    that is not already stamped by a cron. Host-side; blocking file IO.
    """
    from kiro_crew import cron_slot_witness
    from kiro_crew.dashboard.state import _normalize_slot_key

    # A caller names a tab the way `--list` shows it (a display name such as
    # "Cron: nightly report"); fold each to the persisted slot key so the by-name
    # lookup matches, as the chat routes fold a requested slot name.
    want = None if slot_keys is None else {_normalize_slot_key(str(k)) for k in slot_keys}
    adopted: list[str] = []
    for tab in held_cron_tabs(log):
        if want is not None and tab.slot_key not in want:
            continue
        cron_slot_witness.record_cron_slot_creator(tab.slot_key, tab.cron_key)
        if cron_slot_witness.witnessed_cron_creator(tab.slot_key) == tab.cron_key:
            adopted.append(tab.slot_key)
    return adopted


def announce_held_cron_tabs(state: Any, held: "list[HeldCronTab]") -> None:
    """Tell the owner, via one bell note, which cron tabs are held and how to keep them.

    Informational only: the fence holds whether or not the owner acts. Never raises.
    """
    if not held:
        return
    count = len(held)
    names = ", ".join(tab.title for tab in held[:_NOTICE_NAME_LIMIT])
    if count > _NOTICE_NAME_LIMIT:
        names += f", +{count - _NOTICE_NAME_LIMIT} more"
    try:
        state.notify(
            "agent",
            f"{count} scheduled-job tab(s) need your confirmation",
            (
                f"After the update, {count} tab(s) a scheduled job opened are held until "
                f"you confirm them: {names}. They behave as ordinary tabs until then. "
                "Keep them as scheduled-job tabs from the host with "
                "`kirocrew cron adopt-tabs`, or leave them as they are."
            ),
            meta={"kind": "cron_tab_adoption", "count": count},
        )
    except Exception:
        logger.debug("could not announce held cron tabs", exc_info=True)
