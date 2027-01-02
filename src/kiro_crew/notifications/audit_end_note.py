"""One bell note when the end of the security log is missing (``kiro_crew.audit_end``).

One note per loss. Once a person confirms the loss, or a later one takes its place, its note
is marked read. Until the gateway has looked at the log, no note is touched.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import audit_end
from kiro_crew.notifications import settings_notes

#: Internal note key. Underscore-prefixed, so a pushed note's meta can never set it.
NOTE_KEY = "_audit_end"
_KIND = "audit-end"
_TOLD_ATTR = "_audit_end_told"


async def publish(state: Any) -> None:
    """Raise the note for a missing end, and close it once that is confirmed."""
    looked, missing = audit_end.known()
    if not looked:
        return
    current = missing.hash if missing is not None else ""
    notes = [
        (note, record)
        for note in getattr(state, "_notification_log", ())
        if isinstance(record := note.get(NOTE_KEY), dict)
    ]
    for note, record in notes:
        if not record.get("resolved") and record.get("entry") != current:
            await state.ack_notification(
                note.get("ts"), fields={NOTE_KEY: {**record, "resolved": True}}
            )
    # Kept apart from the log too: the owner can delete the note, and it must not ring again.
    told = getattr(state, _TOLD_ATTR, "") == current
    if missing is not None and not told:
        if not any(r.get("entry") == current and not r.get("resolved") for _note, r in notes):
            await settings_notes.push(
                state,
                _KIND,
                {NOTE_KEY: {"entry": current, "resolved": False}},
                group_key=_KIND,
                title=audit_end.TITLE,
                body=audit_end.detail(missing),
                url="/settings/security/posture",
                waits_on_person=True,
            )
    setattr(state, _TOLD_ATTR, current)
    await settings_notes.save_again(state, _KIND)
