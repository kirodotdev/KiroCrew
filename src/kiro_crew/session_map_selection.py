"""Whom a conversation belongs to and what it runs as: its owning app and a thread's overrides.

``owning_app`` (:data:`OWNING_APP_FIELD`) names the app an app-keyed conversation was opened
under. An app's agent turns (``ctx.turns``) run on sessions keyed ``<app>-<id>``, and an app
name may contain ``-``, so a key alone does not say whose it is: ``review-followup-x`` is both
app ``review``'s id ``followup-x`` and app ``review-followup``'s id ``x``. The field is written
once, beside the session id, when an allocation that names its app records that id
(``session_allocation_parts.get_or_create``), and :mod:`kiro_crew.apps.agent_turn_sdk` refuses a
turn on a key whose entry names another app. An entry without it predates the field; the SDK
decides which app such an entry is and stamps it (:func:`stamp_app_owner`). The per-thread agent
and project overrides a channel command records live here too. New work on what a conversation
is recorded as belonging to, or running as, goes here.

Each function here whose first parameter is ``self`` is a ``SessionMap`` method: the class
binds it by name, so it reads and writes the map's own state on the instance, and a patch of
the method on the class or on an instance reaches every caller.

Instance fields written: none.

Instance fields read: ``_data``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.messaging.link import canonical_key
from kiro_crew.session_map_store import _guarded

if TYPE_CHECKING:
    from kiro_crew.session_map import SessionMap

#: The entry field naming the app the conversation's session was opened under. Absent on an
#: entry written before the field existed, or by an allocation that names no app.
OWNING_APP_FIELD = "owning_app"
#: What :func:`app_owner` answers for a field holding anything but a string: it matches no app
#: name, so such an entry is no app's to claim.
UNREADABLE_OWNER = "<unreadable>"


def app_owner(self: SessionMap, key: str) -> str | None:
    """The app *key*'s entry is recorded as belonging to; ``""`` when it names none.

    ``None`` when the map holds no entry for *key*. Resolved through the same alias folds as
    :meth:`SessionMap.get`. An in-memory probe: no disk I/O, nothing pruned or saved.
    """
    _matched, entry = self._resolve_alias(key)
    if not entry:
        return None
    owner = entry.get(OWNING_APP_FIELD)
    if owner is None or owner == "":
        return ""
    return owner if isinstance(owner, str) else UNREADABLE_OWNER


@_guarded
def stamp_app_owner(self: SessionMap, key: str, app: str) -> bool:
    """Record *app* as the owner of *key*'s entry unless it names one; whether *app* owns it.

    Written once: an entry another app owns is left as it is, and so is a missing entry (there
    is nothing to own yet) or an empty *app*. Which app may claim an entry that names none is
    the caller's decision, made before it calls this.
    """
    if not app:
        return False
    _matched, entry = self._resolve_alias(key)
    if not entry:
        return False
    owner = entry.get(OWNING_APP_FIELD)
    if owner not in (None, ""):
        return owner == app
    entry[OWNING_APP_FIELD] = app
    self._save()
    return True


# Per-thread overrides set by a channel's ``!agent`` / ``!project`` commands. Stored on the
# session entry so they survive a gateway restart and go when the entry does.


@_guarded
def set_agent_override(self: SessionMap, key: str, agent: str | None) -> None:
    """Set (or clear, when *agent* is falsy) the per-thread agent override."""
    key = canonical_key(key)
    if agent:
        self._ensure_entry(key)["agent_override"] = agent
    else:
        entry = self._data.get(key)
        if not entry or "agent_override" not in entry:
            return
        entry.pop("agent_override", None)
    self._save()


def get_agent_override(self: SessionMap, key: str) -> str | None:
    """Return the per-thread agent override for *key*, or None."""
    entry = self._data.get(canonical_key(key))
    return entry.get("agent_override") if entry else None


@_guarded
def set_project_override(self: SessionMap, key: str, project: str | None) -> None:
    """Set (or clear, when *project* is falsy) the per-thread project dir."""
    key = canonical_key(key)
    if project:
        self._ensure_entry(key)["project_override"] = project
    else:
        entry = self._data.get(key)
        if not entry or "project_override" not in entry:
            return
        entry.pop("project_override", None)
    self._save()


def get_project_override(self: SessionMap, key: str) -> str | None:
    """Return the per-thread project-dir override for *key*, or None."""
    entry = self._data.get(canonical_key(key))
    return entry.get("project_override") if entry else None
