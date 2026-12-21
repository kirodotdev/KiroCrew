"""A session's earlier native session ids, so a record that names one still finds its key.

A key's ``sid`` changes whenever its conversation moves to another native session: a rewind
forks the session, and a discard or a provider switch clears the pointer before the next cold
start maps a new one. Something recorded elsewhere against the id the key held at the time,
such as a Kiro Agent workflow run, whose parent is the chat's session when the run started,
would then name no key at all. So :meth:`SessionMap.set` keeps the id it replaces (the
mapped one, or the one a clear stashed in ``discarded_sid``) in ``previous_sids``, newest
first and at most :data:`MAX_PREVIOUS_SIDS`, when that id was a Kiro Agent session's, and
:func:`sids_by_key` answers every key's ids, the mapped one first. Nothing resumes an
earlier id; the list is only for finding the key.

Each function here whose first parameter is ``self`` is a ``SessionMap`` method: the class
binds it by name, so it reads the map's own state on the instance, and a patch of the method
on the class or on an instance reaches every caller.

Instance fields written: none.

Instance fields read: ``_data``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS
from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
from kiro_crew.session_map_store import _guarded

if TYPE_CHECKING:
    from kiro_crew.session_map import SessionMap

#: An entry's earlier native session ids, newest first.
PREVIOUS_SIDS_FIELD = "previous_sids"

#: The ``provider`` labels of the harnesses with their own workflow engine: only their
#: sessions parent a workflow run, so only their entries keep earlier ids.
_RUN_PARENT_PROVIDERS = frozenset(
    provider_label_for_backend(b) for b in ACP_BACKENDS_NATIVE_WORKFLOWS
)

#: How many earlier ids an entry keeps; the oldest goes first.
MAX_PREVIOUS_SIDS = 8


def _previous(entry: dict) -> list[str]:
    kept = entry.get(PREVIOUS_SIDS_FIELD)
    if not isinstance(kept, list):
        return []
    return [sid for sid in kept if isinstance(sid, str) and sid]


def note_replaced_sid(entry: dict, sid: str) -> None:
    """Keep *entry*'s current id, or the one a clear dropped, when *sid* replaces it.

    Called by :meth:`SessionMap.set` under the map lock, before it writes *sid* and its
    provider, so the entry's ``provider`` still names the session being replaced; an
    id is kept only when that is Kiro Agent's. A ``provider`` that is not a string (a
    hand-edited or damaged map file) names no harness, so nothing is kept and the save
    goes on. The list is rebound, never changed in place, so a lock-free reader sees the
    old list or the new one.
    """
    provider = entry.get("provider")
    if not isinstance(provider, str) or provider not in _RUN_PARENT_PROVIDERS:
        return
    old = entry.get("sid") or entry.get("discarded_sid")
    if not isinstance(old, str) or not old or old == sid:
        return
    kept = [earlier for earlier in _previous(entry) if earlier not in (old, sid)]
    entry[PREVIOUS_SIDS_FIELD] = [old, *kept][:MAX_PREVIOUS_SIDS]


def _entry_sids(entry: dict) -> tuple[str, ...]:
    ids: list[str] = []
    for sid in (entry.get("sid"), entry.get("discarded_sid"), *_previous(entry)):
        if isinstance(sid, str) and sid and sid not in ids:
            ids.append(sid)
    return tuple(ids)


@_guarded
def sids_by_key(self: SessionMap) -> dict[str, tuple[str, ...]]:
    """Every key's native session ids, newest first: the mapped one, then the earlier ones.

    The one a clear dropped (``discarded_sid``) counts as the newest earlier id, so a
    key waiting for its next cold start still answers it. A key with no id at all is
    left out.
    """
    return {
        key: ids
        for key, entry in self._data.items()
        if isinstance(entry, dict) and (ids := _entry_sids(entry))
    }
