"""Whom a conversation belongs to and what it runs as: its owning app and a thread's overrides.

``owning_app`` (:data:`OWNING_APP_FIELD`) names the app an app-keyed conversation was opened
under. An app's agent turns (``ctx.turns``) run on sessions keyed ``<app>-<id>``, and an app
name may contain ``-``, so a key alone does not say whose it is: ``review-followup-x`` is both
app ``review``'s id ``followup-x`` and app ``review-followup``'s id ``x``. The field is written
once, beside the session id, when an allocation that names its app records that id
(``session_allocation_parts.get_or_create``), and :mod:`kiro_crew.apps.agent_turn_sdk` refuses a
turn on a key whose entry names another app. The allocation itself refuses such a key too
(:func:`require_app_conversation`), before it reads the key's saved session id and again under its
registration lock before it records one. An entry without the field predates it; the SDK decides
which app such an entry is and claims it, on disk before the turn runs (:func:`claim_app_owner`).
The per-thread agent and project overrides a channel command records live here too. New work on
what a conversation is recorded as belonging to, or running as, goes here.

Each function here whose first parameter is ``self`` is a ``SessionMap`` method: the class
binds it by name, so it reads and writes the map's own state on the instance, and a patch of
the method on the class or on an instance reaches every caller.

Instance fields written: ``_pending_owner_claims``.

Instance fields read: ``_data``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.messaging.link import canonical_key
from kiro_crew.session_map_store import _MAP_LOCK, _guarded

if TYPE_CHECKING:
    from kiro_crew.session_map import SessionMap

#: The entry field naming the app the conversation's session was opened under. Absent on an
#: entry written before the field existed, or by an allocation that names no app.
OWNING_APP_FIELD = "owning_app"
#: What :func:`app_owner` answers for a field holding anything but a string: it matches no app
#: name, so such an entry is no app's to claim.
UNREADABLE_OWNER = "<unreadable>"
#: What :func:`app_owner` answers while :func:`claim_app_owner`'s write for the entry has not
#: landed: it matches no app name, so no reader takes a claim that is not saved yet as made.
PENDING_OWNER = "<claim pending>"


class AppConversationRefused(PermissionError):
    """An allocation for one app named a key whose saved conversation another app opened.

    Also raised when the map cannot say whose the key is. Raised before anything is
    written, so the entry is left as it was.
    """


# Named by the path callers import it from, as the facade's other moved names are.
AppConversationRefused.__module__ = "kiro_crew.session_map"


def app_owner(self: SessionMap, key: str) -> str | None:
    """The app *key*'s entry is recorded as belonging to; ``""`` when it names none.

    ``None`` when the map holds no entry for *key*. Resolved through the same alias folds as
    :meth:`SessionMap.get`. An in-memory probe: no disk I/O, nothing pruned or saved. Raises
    ``RuntimeError`` while the map file could not be read (:meth:`SessionMap.writes_refused`):
    the entries in memory are then not the file's, so no answer here would be the key's.
    While :func:`claim_app_owner` waits for its write, the entry answers :data:`PENDING_OWNER`.
    """
    if self.writes_refused():
        raise RuntimeError("the session map file could not be read, so no key's owner is known")
    matched, entry = self._resolve_alias(key)
    if not entry:
        return None
    if matched in self._pending_owner_claims:
        return PENDING_OWNER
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


async def claim_app_owner(self: SessionMap, key: str, app: str) -> bool:
    """Stamp *key*'s entry, which names no app, *app*'s, and land that on disk first.

    For an owner a caller decided rather than recorded beside a new session id (the
    agent-turn SDK's rule for an entry from before the field): the claim counts only once
    the file holds it, so a restart cannot hand the entry back unowned for another app to
    claim. Until then the entry answers :data:`PENDING_OWNER` to every reader, this app's
    other calls included, so none of them is let through on a claim that may still fail.
    True when *app* owns the entry, False when another app does, a claim is pending or there
    is none. A write that fails takes the stamp back, so the entry stays unowned for a later
    call to decide again, and raises. Raises as :func:`app_owner` does on an unread map.
    """
    owner = self.app_owner(key)
    if owner == app:
        return True
    if owner != "":
        return False
    with _MAP_LOCK:
        matched, entry = self._resolve_alias(key)
        if not entry or entry.get(OWNING_APP_FIELD) not in (None, ""):
            return False
        entry[OWNING_APP_FIELD] = app
        self._pending_owner_claims.add(matched)
        self._save()
    try:
        await self.aflush()
    except BaseException:
        with _MAP_LOCK:
            self._pending_owner_claims.discard(matched)
            if entry.get(OWNING_APP_FIELD) == app:
                entry.pop(OWNING_APP_FIELD, None)
                self._save()
        raise
    with _MAP_LOCK:
        self._pending_owner_claims.discard(matched)
    return True


def require_app_conversation(session_map: SessionMap, key: str, app: str) -> None:
    """Raise :class:`AppConversationRefused` unless *key*'s conversation may be *app*'s.

    For an allocation of one of *app*'s own keys (``<app>-<id>``): an entry another app owns
    is refused, and so is a map that cannot say (:func:`app_owner` raising). No entry, and an
    entry that names no app, pass: the agent-turn SDK has already decided an unowned entry
    before it allocates. Reads only; never writes the entry.
    """
    try:
        owner = session_map.app_owner(key)
    except Exception as exc:
        raise AppConversationRefused(
            f"whose session key {key!r} is could not be read from the session map"
        ) from exc
    if owner == PENDING_OWNER:
        raise AppConversationRefused(f"a claim on session key {key!r} is still being saved")
    if owner not in (None, "", app):
        raise AppConversationRefused(f"session key {key!r} belongs to another app")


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
