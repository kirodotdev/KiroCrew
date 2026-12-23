"""The owner's decisions about each installed app, kept where the app cannot write them.

An app's own directory (``apps/<name>/``) is writable from the sandbox its code runs in,
and the directory itself can be renamed aside and recreated. So nothing there can carry
a decision only the owner may make. Two such decisions live here instead, under
``<data home>/member-records/``, which the OS sandbox masks in every mode and the agent
file tools refuse (:mod:`kiro_crew.member_records`):

* ``app-grants/<app>.json`` -- which of the app's declared staged permission entries
  (``permissions.api``, ``permissions.events`` and the point families) the owner
  approved. ``manager_records`` reads and writes it through
  ``_read_approved_grants`` / ``_write_approved_grants``. Beside it,
  ``app-grants/<app>.agent-tools-revoked.json`` names the ``agentTools`` the owner
  turned off on the app's page; only the owner's revoke and turn-on write it. And
  ``app-grants/<app>.owner-held.json`` names the entries of a built-in's set only its
  owner approves that they approved on the install's trust card or the app's page
  (``apps.builtin_owner_held``); only the owner's install consent or approval on the
  app's page writes it, and a failed uninstall, install or approval puts back the text
  it read before (:func:`owner_held_snapshot`). And
  ``app-grants/<app>.declared-before.json`` names every staged entry a version of the
  app put in place declared, so an update approves only an entry no earlier version
  declared (``manager_records._approved_grants_after_update``): an entry the owner left
  waiting stays waiting when a later version drops it and the next one brings it back.
  Each install, update and registration writes it as it puts its version in place
  (:func:`record_declared`), and an update reads only it, never ``app.json``; it only
  grows, and an uninstall removes it.
* ``app-disabled/<app>`` -- present while the owner's disable of the app stands. Every
  read of an app's ``installed.json`` reports the app disabled while it exists, whatever
  the file says; only the owner-authenticated enable and an uninstall remove it.
* ``app-startup/<app>.json`` -- the owner's approval of the app's ``ui.startup`` module
  (``apps.startup_modules``), which lets that code run in every dashboard tab.

A third record is a choice of the owner's that the app must not undo:

* ``app-crons-deleted/<app>.json`` -- the names of the app's manifest cron jobs the
  owner deleted. Registration skips them, so a deleted job stays deleted across
  gateway starts and app updates. The owner's disable of the app, and an uninstall,
  remove the record, so the next enable registers every declared job again.
* ``app-browser-sites/<app>.json`` -- the owner's own edits of the pages the app's
  agent may browse (``apps/browser_sites.py``): sites the owner added, sites the
  owner turned off, and declared sites the owner removed. Only the owner's dashboard
  route writes it, and an uninstall removes it.

It also keeps one credential: ``app-secrets/<app>``, the app's gateway secret (the
app-token exchange and the proxy signature both use it). Only the gateway writes it,
and an app's backend receives it from the gateway at spawn, so no sandboxed process
reads it from disk.

And one bound: ``app-token-floors/<app>``, the latest ``iat`` an app token for the name
was stamped with ahead of the clock. A record ``manager_records`` creates for the name,
and every write of it that leaves the app disabled, starts its token cutoff past it, so
such a token dies at an uninstall or a disable as an ordinary one does, even after the
app lowers the cutoff in its own record. Only the gateway's app-token mints write it,
and nothing removes it.

Inside a sandbox the directory is masked, so a read there finds no record: an
approved set reads as empty, no disable is seen and no secret is found. Authorization
is decided in the gateway, which reads them all.

This module imports nothing from the ``apps.manager`` family, so its lowest owner can
call it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
from collections.abc import Iterator
from pathlib import Path

from kiro_crew import member_records
from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform_lock_compat import acquire_lock, open_create_or_existing, release_lock

logger = logging.getLogger(__name__)

#: Record kinds under ``member-records/``; all are in ``member_records.RECORD_KINDS``.
APP_GRANTS_KIND = "app-grants"
APP_DISABLED_KIND = "app-disabled"
APP_SECRETS_KIND = "app-secrets"
APP_CRONS_DELETED_KIND = "app-crons-deleted"
APP_BROWSER_SITES_KIND = "app-browser-sites"
APP_STARTUP_KIND = "app-startup"
APP_TOKEN_FLOORS_KIND = "app-token-floors"

#: Written in ``app-grants/`` once every app's set has been carried over from the app
#: tree. Once it exists a missing record means nothing is approved.
GRANTS_IMPORT_MARKER = ".imported-from-app-tree"
#: Held from the import's marker check to its marker write, across threads and processes.
_GRANTS_IMPORT_LOCK = ".importing"


def _record_path(kind: str, app_name: str, suffix: str) -> Path:
    """``member-records/<kind>/<app><suffix>``, containment-checked. Raises ``ValueError``."""
    if not isinstance(app_name, str) or not APP_NAME_RE.fullmatch(app_name):
        raise ValueError(f"unsafe app name: {app_name!r}")
    root = member_records.records_dir(kind).resolve()
    target = (root / f"{app_name}{suffix}").resolve()
    if target.parent != root:
        raise ValueError(f"app name {app_name!r} escapes {root}")
    return target


def grants_path(app_name: str) -> Path:
    """Where *app_name*'s approved set lives. Raises ``ValueError`` for an unsafe name."""
    return _record_path(APP_GRANTS_KIND, app_name, ".json")


def grants_imported() -> bool:
    """Whether the one-time carry-over from the app trees has finished."""
    return (member_records.records_dir(APP_GRANTS_KIND) / GRANTS_IMPORT_MARKER).is_file()


def mark_grants_imported() -> None:
    directory = member_records.records_dir(APP_GRANTS_KIND)
    mkdirs_owner_only(directory)
    atomic_write(directory / GRANTS_IMPORT_MARKER, "1\n")


@contextlib.contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on the sidecar *path*, in any thread or process."""
    mkdirs_owner_only(path.parent)
    fd = open_create_or_existing(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        acquire_lock(fd, exclusive=True)
        try:
            yield
        finally:
            release_lock(fd)
    finally:
        os.close(fd)


def grants_import_lock() -> contextlib.AbstractContextManager[None]:
    """Serialize the one-time import: one importer at a time, in any thread or process."""
    return _exclusive_lock(member_records.records_dir(APP_GRANTS_KIND) / _GRANTS_IMPORT_LOCK)


def grants_write_lock(app_name: str) -> contextlib.AbstractContextManager[None]:
    """Serialize every write of *app_name*'s set, in any thread or process.

    One lock per app, so a write of one app's set never waits on another app's (an
    install on the event loop takes a lock only once). Raises ``ValueError`` for an
    unsafe name.
    """
    return _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".lock"))


def memory_consent_lock() -> contextlib.AbstractContextManager[None]:
    """Serialize every rewrite of the memory egress consent record, in any process.

    The record itself sits in the config directory and is rewritten in place, so the
    lock is a sidecar here, where no sandboxed process can hold it.
    """
    return _exclusive_lock(member_records.records_dir(APP_GRANTS_KIND) / ".memory-consent.lock")


def write_grants_text(app_name: str, text: str | None) -> None:
    """Store *app_name*'s set as *text*; ``None`` removes it.

    Holds :func:`grants_write_lock`, so every write of one app's set is serialized,
    across threads and processes, with a reader's one-time fix of a legacy set
    (``manager_records._freeze_declared``). A caller already holding it, or the
    import (every writer waits for the import to finish first), uses
    :func:`write_grants_text_locked`.
    """
    with grants_write_lock(app_name):
        write_grants_text_locked(app_name, text)


def write_grants_text_locked(app_name: str, text: str | None) -> None:
    """:func:`write_grants_text` for a caller that holds :func:`grants_write_lock`."""
    path = grants_path(app_name)
    if text is None:
        path.unlink(missing_ok=True)
        return
    mkdirs_owner_only(path.parent)
    atomic_write(path, text)


def read_grants_text(app_name: str) -> str | None:
    """The stored set's text, or ``None`` when there is none. Other read faults raise."""
    try:
        return grants_path(app_name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def write_startup_text(app_name: str, text: str | None) -> None:
    """Store *app_name*'s startup-module approval as *text*; ``None`` removes it."""
    path = _record_path(APP_STARTUP_KIND, app_name, ".json")
    if text is None:
        path.unlink(missing_ok=True)
        return
    mkdirs_owner_only(path.parent)
    atomic_write(path, text)


def read_startup_text(app_name: str) -> str | None:
    """The stored startup approval's text, or ``None`` when there is none. Other faults raise."""
    try:
        return _record_path(APP_STARTUP_KIND, app_name, ".json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _disabled_path(app_name: str) -> Path:
    return _record_path(APP_DISABLED_KIND, app_name, "")


def owner_disabled(app_name: str) -> bool:
    """Whether the owner's disable of *app_name* stands.

    A name this store cannot hold has no record. A record that cannot be checked for
    any other reason reads as standing, so a fault never turns an app back on.
    """
    try:
        path = _disabled_path(app_name)
    except ValueError:
        return False
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def set_owner_disabled(app_name: str, disabled: bool) -> None:
    """Record, or end, the owner's disable of *app_name*.

    A disable is synced to disk before this returns, its folder's entry included (the
    folder may be created here), so a power loss cannot turn the app back on.
    """
    path = _disabled_path(app_name)
    if disabled:
        mkdirs_owner_only(path.parent)
        atomic_write(path, "1\n", fsync=True)
        fsync_dir(path.parent)
        fsync_dir(path.parent.parent)
    else:
        path.unlink(missing_ok=True)
    from kiro_crew.apps.hidden_sessions import request_hiding_refresh

    request_hiding_refresh()


def _deleted_crons_path(app_name: str) -> Path:
    return _record_path(APP_CRONS_DELETED_KIND, app_name, ".json")


def _read_deleted_crons(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    names = data.get("deleted") if isinstance(data, dict) else None
    if not isinstance(names, list):
        raise ValueError(f"{path} does not hold a list of deleted cron jobs")
    return [n for n in names if isinstance(n, str)]


def deleted_app_crons(app_name: str) -> frozenset[str]:
    """The names of *app_name*'s manifest cron jobs the owner deleted.

    A record that cannot be read is logged and reads as empty, so a fault brings
    a deleted job back rather than losing one the owner still wants.
    """
    try:
        return frozenset(_read_deleted_crons(_deleted_crons_path(app_name)))
    except (OSError, ValueError):
        logger.warning("could not read the deleted cron jobs of %s", app_name, exc_info=True)
        return frozenset()


def _deleted_crons_lock(app_name: str) -> contextlib.AbstractContextManager[None]:
    """Serialize every write of *app_name*'s deleted-job record, in any thread or process."""
    return _exclusive_lock(_record_path(APP_CRONS_DELETED_KIND, app_name, ".lock"))


def remember_deleted_app_cron(app_name: str, job_name: str) -> None:
    """Record that the owner deleted *app_name*'s manifest cron job *job_name*.

    Raises ``OSError``/``ValueError`` when the record cannot be read or written.
    """
    path = _deleted_crons_path(app_name)
    with _deleted_crons_lock(app_name):
        names = _read_deleted_crons(path)
        if job_name in names:
            return
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"deleted": sorted([*names, job_name])}) + "\n")


def forget_deleted_app_crons(app_name: str) -> None:
    """Drop every deleted-job record of *app_name*, so its next enable registers them all.

    Holds the lock :func:`remember_deleted_app_cron` holds, so a record write that
    read the names before this drop cannot write them back after it.
    """
    with _deleted_crons_lock(app_name):
        _deleted_crons_path(app_name).unlink(missing_ok=True)


#: The keys of an ``app-browser-sites`` record, each a list of site entries.
OWNER_SITE_KEYS = ("added", "disabled", "removed")


def _owner_sites_path(app_name: str) -> Path:
    return _record_path(APP_BROWSER_SITES_KIND, app_name, ".json")


def read_owner_browser_sites(app_name: str, installed_at: str) -> dict[str, list[str]]:
    """The owner's own edits of *app_name*'s browsing sites; empty lists when none.

    The record names the install it belongs to (the install record's ``installedAt``).
    That value comes from the app's own ``installed.json``, which the app's sandboxed
    code can rewrite, so a mismatch only ever narrows: the record's ``added`` sites
    are dropped, and its ``disabled`` and ``removed`` sites stay in force. A fresh
    install and a new registration under the name delete the record outright.

    Raises ``OSError``/``ValueError`` when the record cannot be read, so a reader
    that grants from it fails closed instead of reading a damaged record as "no
    site disabled".
    """
    empty: dict[str, list[str]] = {key: [] for key in OWNER_SITE_KEYS}
    try:
        data = json.loads(_owner_sites_path(app_name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    if not isinstance(data, dict):
        raise ValueError("an app's browser sites record is not an object")
    same_install = data.get("installedAt") == installed_at
    out: dict[str, list[str]] = {}
    for key in OWNER_SITE_KEYS:
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise ValueError(f"an app's browser sites record has a bad {key!r}")
        out[key] = list(dict.fromkeys(e for e in entries if isinstance(e, str) and e))
    if not same_install:
        out["added"] = []
    return out


@contextlib.contextmanager
def owner_browser_sites_update(app_name: str, installed_at: str) -> Iterator[dict[str, list[str]]]:
    """Read, let the caller edit, then store *app_name*'s record, under one lock.

    *installed_at* is the install the caller checked; the record is stored for it.
    The caller edits the yielded mapping in place; it is written when the block
    leaves without raising.
    """
    path = _owner_sites_path(app_name)
    with _exclusive_lock(_record_path(APP_BROWSER_SITES_KIND, app_name, ".lock")):
        record = read_owner_browser_sites(app_name, installed_at)
        yield record
        mkdirs_owner_only(path.parent)
        body: dict[str, object] = {"installedAt": installed_at}
        body.update({key: list(dict.fromkeys(record.get(key, []))) for key in OWNER_SITE_KEYS})
        atomic_write(path, json.dumps(body, indent=2) + "\n")


def forget_owner_browser_sites(app_name: str) -> None:
    """Drop *app_name*'s record, for an uninstall: a later app under the name starts clean."""
    with _exclusive_lock(_record_path(APP_BROWSER_SITES_KIND, app_name, ".lock")):
        _owner_sites_path(app_name).unlink(missing_ok=True)


def _revoked_tools_path(app_name: str) -> Path:
    return _record_path(APP_GRANTS_KIND, app_name, ".agent-tools-revoked.json")


def _revoked_tools_lock(app_name: str) -> contextlib.AbstractContextManager[None]:
    return _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".agent-tools-revoked.lock"))


def read_revoked_agent_tools(app_name: str) -> frozenset[str]:
    """The ``agentTools`` tool names the owner turned off on the app's page.

    Kept by name, beside the approved set, so a revoked tool stays off when an update
    changes its entry, until the owner turns it on. Raises ``OSError``/``ValueError``
    when the record cannot be read, so a caller that approves from it fails closed.
    """
    try:
        data = json.loads(_revoked_tools_path(app_name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()
    names = data.get("revoked") if isinstance(data, dict) else None
    if not isinstance(names, list):
        raise ValueError("an app's revoked agent tools record is not a list")
    return frozenset(n for n in names if isinstance(n, str) and n)


def revoked_agent_tools_or_none(app_name: str) -> frozenset[str] | None:
    """:func:`read_revoked_agent_tools`, or None when the record cannot be read.

    None, not an empty set: each caller then treats every tool as off, so an
    unreadable list approves, offers and counts no tool.
    """
    try:
        return read_revoked_agent_tools(app_name)
    except (OSError, ValueError):
        logger.warning("Could not read an app's revoked agent tools; treating every tool as off")
        return None


def update_revoked_agent_tools(
    app_name: str, *, add: frozenset[str] = frozenset(), remove: frozenset[str] = frozenset()
) -> None:
    """Add and remove names in *app_name*'s revoked list, under one lock.

    Only the owner's revoke and the owner's turn-on call this. Raises
    ``OSError``/``ValueError`` when the record cannot be read or written.
    """
    path = _revoked_tools_path(app_name)
    with _revoked_tools_lock(app_name):
        names = (read_revoked_agent_tools(app_name) | add) - remove
        if not names:
            path.unlink(missing_ok=True)
            return
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"revoked": sorted(names)}) + "\n")


def _read_revoked_text(app_name: str) -> str | None:
    try:
        return _revoked_tools_path(app_name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write_revoked_text(app_name: str, text: str | None) -> None:
    path = _revoked_tools_path(app_name)
    with _revoked_tools_lock(app_name):
        if text is None:
            path.unlink(missing_ok=True)
            return
        mkdirs_owner_only(path.parent)
        atomic_write(path, text)


def revoked_tools_snapshot(app_name: str) -> str | None:
    """The revoked record's text, including absence, before an owner change."""
    return _read_revoked_text(app_name)


def restore_revoked_tools(app_name: str, text: str | None) -> None:
    """Put back a revoked record after a failed grants write; log a restore failure."""
    try:
        _write_revoked_text(app_name, text)
    except (OSError, ValueError):
        logger.warning("Could not restore an app's revoked agent tools", exc_info=True)


AppSnapshot = tuple[str | None, bool, str | None, str | None, str | None, str | None]


def snapshot_app(app_name: str) -> AppSnapshot:
    """Every record of *app_name*, for :func:`restore_app` after a failed uninstall."""
    return (
        read_grants_text(app_name),
        owner_disabled(app_name),
        read_startup_text(app_name),
        _read_revoked_text(app_name),
        owner_held_snapshot(app_name),
        _declared_before_snapshot(app_name),
    )


def restore_app(app_name: str, snapshot: AppSnapshot) -> None:
    """Put back what :func:`snapshot_app` read; the disable first, so a fault keeps it."""
    grants_text, disabled, startup_text, revoked_text, held_text, before_text = snapshot
    set_owner_disabled(app_name, disabled)
    # Before the set, as every write of it: a held entry the set stores counts only
    # once this names it again.
    restore_owner_held(app_name, held_text)
    write_grants_text(app_name, grants_text)
    write_startup_text(app_name, startup_text)
    _write_revoked_text(app_name, revoked_text)
    # Last: a fault here leaves every approval above put back.
    _write_declared_before_text(app_name, before_text)


def _owner_held_path(app_name: str) -> Path:
    return _record_path(APP_GRANTS_KIND, app_name, ".owner-held.json")


def read_owner_held_consent(app_name: str) -> dict[str, frozenset[str]]:
    """The entries, by family, of *app_name*'s set only its owner approves that they approved.

    Raises ``OSError``/``ValueError`` when the record cannot be read, so a caller that
    approves from it fails closed (``apps.builtin_owner_held``).
    """
    try:
        data = json.loads(_owner_held_path(app_name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("an app's owner-held approvals record is not a mapping")
    return {
        family: frozenset(e for e in entries if isinstance(e, str))
        for family, entries in data.items()
        if isinstance(entries, list)
    }


def add_owner_held_consent(
    app_name: str,
    entries: dict[str, frozenset[str]],
    *,
    replace: bool = False,
    keep: dict[str, frozenset[str]] | None = None,
) -> None:
    """Add *entries* to *app_name*'s owner-held approvals, under one lock.

    ``replace`` makes them the whole record instead, and with none removes it: a fresh
    install, which no earlier approval under the name covers. A family *keep* names
    keeps only those of its earlier entries, so a record of approvals a later set no
    longer stores does not grow. Only the owner's install consent and approval on the
    app's page call this. Raises ``OSError``/``ValueError`` when the record cannot be
    read or written.
    """
    path = _owner_held_path(app_name)
    if replace and not any(entries.values()):
        path.unlink(missing_ok=True)
        return
    with _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".owner-held.lock")):
        held = {} if replace else dict(read_owner_held_consent(app_name))
        for family, kept in (keep or {}).items():
            held[family] = held.get(family, frozenset()) & kept
        merged = {
            f: sorted(held.get(f, frozenset()) | entries.get(f, frozenset()))
            for f in {*held, *entries}
        }
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({f: e for f, e in sorted(merged.items()) if e}) + "\n")


def owner_held_snapshot(app_name: str) -> str | None:
    """The owner-held record's text, including absence, before a write a failure undoes."""
    try:
        return _owner_held_path(app_name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def restore_owner_held(app_name: str, text: str | None) -> None:
    """Put back what :func:`owner_held_snapshot` read; ``None`` removes a record written since.

    Raises ``OSError``/``ValueError`` when the record cannot be written.
    """
    path = _owner_held_path(app_name)
    if text is None:
        path.unlink(missing_ok=True)
        return
    with _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".owner-held.lock")):
        mkdirs_owner_only(path.parent)
        atomic_write(path, text)


def _declared_before_path(app_name: str) -> Path:
    return _record_path(APP_GRANTS_KIND, app_name, ".declared-before.json")


def _read_optional_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write_declared_before_text(app_name: str, text: str | None) -> None:
    path = _declared_before_path(app_name)
    if text is None:
        path.unlink(missing_ok=True)
        return
    with _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".declared-before.lock")):
        mkdirs_owner_only(path.parent)
        atomic_write(path, text)


HISTORY_INCOMPLETE = "historyIncomplete"
"""The record key naming what is lost. ``HISTORY_LOST`` under it: what earlier versions
declared is unknown (no manifest to seed from, or a record that does not parse), so no
update approves an added entry. A family name under it: that family went past
``MAX_DECLARED_ENTRIES``, so an update holds what that family adds."""

HISTORY_LOST = "true"

_INCOMPLETE: dict[str, frozenset[str]] = {HISTORY_INCOMPLETE: frozenset({HISTORY_LOST})}


def _declared_before_snapshot(app_name: str) -> str | None:
    """The record's text, to put back later; one that is not UTF-8 is put back as the
    incomplete mark, so no damaged bytes ever stop an uninstall or a rollback."""
    try:
        return _read_optional_text(_declared_before_path(app_name))
    except ValueError:
        return json.dumps({HISTORY_INCOMPLETE: [HISTORY_LOST]}) + "\n"


def _parse_declared(text: str) -> dict[str, frozenset[str]]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("an app's declared-before record is not a mapping")
    # Any other shape names nothing for sure, so it fails and reads as incomplete.
    for entries in data.values():
        if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
            raise ValueError("an app's declared-before record has a malformed family")
    return {family: frozenset(entries) for family, entries in data.items()}


def read_declared_before(app_name: str) -> dict[str, frozenset[str]]:
    """The staged entries, by family, that every version of *app_name* put in place declared.

    Entries are stored as :func:`declared_key` gives them. Empty when nothing wrote the
    record yet. A record that does not parse reads as ``HISTORY_INCOMPLETE``. Raises
    ``OSError`` when it cannot be read.
    """
    try:
        text = _read_optional_text(_declared_before_path(app_name))
        return {} if text is None else _parse_declared(text)
    except ValueError:  # UnicodeDecodeError included
        return dict(_INCOMPLETE)


MAX_DECLARED_ENTRIES = 2_000
"""Most entries the record keeps in one family, over every version (the strings come
from manifests)."""

MAX_DECLARED_ENTRY_CHARS = 512
"""Longest entry the record keeps as it is; a longer one is kept as its digest. Part of
the record's format with :func:`declared_key`: changing either needs a migration of
stored records, or a stored digest no longer matches its entry and that entry would be
approved."""


def declared_key(entry: str) -> str:
    """How the record stores and compares *entry*: as it is, or as ``sha256:<hex>`` when
    it is longer than ``MAX_DECLARED_ENTRY_CHARS``, so a long valid entry in a routine
    family (a ``messageActions`` or ``linkPreviewTextPatterns`` entry) keeps its history
    in a bounded record."""
    if len(entry) <= MAX_DECLARED_ENTRY_CHARS:
        return entry
    return "sha256:" + hashlib.sha256(entry.encode("utf-8", "surrogatepass")).hexdigest()


def declared_before(app_name: str, seed: dict[str, list[str]] | None) -> dict[str, frozenset[str]]:
    """What the versions before this update declared, read from the record only.

    The record names what each install, update and registration put in place
    (:func:`record_declared`), never the agent-writable ``app.json``. Only an app put
    in place before the record existed has none: *seed* (its replaced manifest's
    entries, every waiting one among them) stands in once, and ``None`` (that manifest
    unreadable) reads as ``HISTORY_INCOMPLETE``. Writes nothing.
    """
    try:
        missing = _read_optional_text(_declared_before_path(app_name)) is None
    except ValueError:  # not UTF-8: read_declared_before marks it incomplete
        missing = False
    if not missing:
        return read_declared_before(app_name)
    if seed is None:
        return dict(_INCOMPLETE)
    return {f: frozenset(declared_key(x) for x in e) for f, e in seed.items() if e}


def record_declared(
    app_name: str, before: dict[str, frozenset[str]], entries: dict[str, list[str]]
) -> str | None:
    """Write *before* and the version now put in place's *entries* into the record.

    Called as the version is put in place. The record only grows, each entry stored as
    :func:`declared_key` gives it, up to ``MAX_DECLARED_ENTRIES`` per family: past that,
    what is stored stays, the rest is left out and the family's name goes under
    ``HISTORY_INCOMPLETE``, so later updates hold what that family adds for the owner
    and still approve the others. Returns the text it replaced, for
    :func:`restore_declared_before` when that version is rolled back. Raises
    ``OSError`` when it cannot be read or written.
    """
    path = _declared_before_path(app_name)
    with _exclusive_lock(_record_path(APP_GRANTS_KIND, app_name, ".declared-before.lock")):
        prior_text = _declared_before_snapshot(app_name)
        seen = read_declared_before(app_name)
        merged: dict[str, set[str]] = {f: set(e) for f, e in seen.items()}
        marks = merged.setdefault(HISTORY_INCOMPLETE, set())
        for part in (before, entries):
            for family, values in part.items():
                if family == HISTORY_INCOMPLETE:
                    marks.update(values)
                    continue
                stored = merged.setdefault(family, set())
                for key in sorted({declared_key(value) for value in values} - stored):
                    if len(stored) >= MAX_DECLARED_ENTRIES:
                        if family not in marks:  # logged once, when the family is marked
                            logger.warning(
                                "App %s: %s declares more than %d grant entries; its "
                                "later updates hold what that family adds for the owner",
                                app_name,
                                family,
                                MAX_DECLARED_ENTRIES,
                            )
                        marks.add(family)
                        break
                    stored.add(key)
        mkdirs_owner_only(path.parent)
        atomic_write(
            path, json.dumps({f: sorted(e) for f, e in sorted(merged.items()) if e}) + "\n"
        )
    return prior_text


def restore_declared_before(app_name: str, text: str | None) -> None:
    """Put back the text :func:`record_declared` returned."""
    _write_declared_before_text(app_name, text)


def forget_grants(app_name: str) -> None:
    """Remove the approved set, the startup approval, the revoked tools and the owner-held
    approvals, for an uninstall.

    A later app under the name starts clean. The disable record stays until the
    uninstall commits (``uninstall_app`` removes it then), so the app is never
    re-enabled while its tree is still on disk.
    """
    with contextlib.suppress(ValueError):
        write_grants_text(app_name, None)
        _record_path(APP_STARTUP_KIND, app_name, ".json").unlink(missing_ok=True)
        _write_revoked_text(app_name, None)
        _owner_held_path(app_name).unlink(missing_ok=True)
        _declared_before_path(app_name).unlink(missing_ok=True)


def secret_path(app_name: str) -> Path:
    """Where *app_name*'s gateway secret lives. Raises ``ValueError`` for an unsafe name."""
    return _record_path(APP_SECRETS_KIND, app_name, "")


def read_secret(app_name: str) -> str | None:
    """The stored secret, or ``None`` when there is none. Other read faults raise."""
    try:
        return secret_path(app_name).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def write_secret(app_name: str, secret: str) -> None:
    """Store *app_name*'s secret, owner-only, replacing any earlier one."""
    path = secret_path(app_name)
    mkdirs_owner_only(path.parent)
    atomic_write(path, secret, restrict_to_owner=True)


def _token_floor_path(app_name: str) -> Path:
    return _record_path(APP_TOKEN_FLOORS_KIND, app_name, "")


def token_floor(app_name: str) -> float:
    """The latest ``iat`` an app token for *app_name* was stamped with ahead of the clock,
    or 0 when none was. A name this store cannot hold has none. Any other fault but a
    missing record raises, a value that is not a finite number included."""
    try:
        path = _token_floor_path(app_name)
    except ValueError:
        return 0.0
    try:
        value = float(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0.0
    if not math.isfinite(value):
        raise ValueError(f"the app token floor of {app_name!r} is not a finite number")
    return value


def raise_token_floor(app_name: str, floor: float) -> None:
    """Record *floor* as *app_name*'s token floor, unless a later one stands. Raises on a
    fault, so the caller stamps no ``iat`` past the clock that is not recorded."""
    path = _token_floor_path(app_name)
    with _exclusive_lock(_record_path(APP_TOKEN_FLOORS_KIND, app_name, ".lock")):
        if token_floor(app_name) < floor:
            atomic_write(path, f"{floor!r}\n", restrict_to_owner=True)
