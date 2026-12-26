"""Dependency ledger — reference-counted tracking for app dependencies.

Tracks which apps installed which external dependencies (capability-manager
MCP servers, skills, agents) so that uninstall can safely clean up dependencies
that no app references any more.

All reads/writes use ``fcntl.flock()`` for concurrency safety, consistent
with KiroCrew's existing file locking patterns.  Read-modify-write cycles
hold a single exclusive lock across the entire operation to prevent lost
updates.

Storage: ``~/.kiro/crew/dependency-ledger.json``
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Iterator

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE

logger = logging.getLogger(__name__)


def _ledger_path() -> Path:
    return config_dir() / "dependency-ledger.json"


#: Key namespace for capability-manager-provided dependencies.
CAPABILITY_KEY_PREFIX = "capability"

#: Pre-rename namespace, still read so ledgers written by older builds resolve.
_LEGACY_KEY_PREFIX = "aim"

#: Every capability dependency type a manifest may declare, in emit order.
#: Single source of truth — ``dependencies.py`` derives its installable subset
#: from this rather than re-spelling the tuple.
CAPABILITY_DEP_TYPES = ("mcp", "skills", "agents")

#: Types the ``CapabilityManager`` seam exposes NO install/uninstall op for, so
#: KiroCrew can neither install nor clean them up. Their ledger rows must SURVIVE
#: an uninstall: deleting the row for something we cannot actually remove would
#: leave the installed package on disk with no record that anything referenced it
#: (an untraceable orphan). Ownership is dropped instead, so the dep reads as
#: user-installed and a future uninstall op — or the user — can still reclaim it.
CAPABILITY_UNCLEANABLE_TYPES = ("agents",)


def _is_uncleanable(dep_type: str) -> bool:
    """True when *dep_type* has no cleanup operation, so its ledger row must be
    preserved. Accepts a bare type (``agents``) or any prefixed spelling,
    canonical or legacy, since ledger rows carry whichever was written."""
    base = dep_type.split(".")[-1] if "." in dep_type else dep_type
    return base in CAPABILITY_UNCLEANABLE_TYPES


def capability_dep_key(dep_type: str, dep_id: str) -> str:
    """Ledger key for a capability dependency (``capability/<type>/<id>``)."""
    return f"{CAPABILITY_KEY_PREFIX}/{dep_type}/{dep_id}"


def capability_dep_id(dep_key: str) -> str:
    """The manager's id in *dep_key*; the id itself may hold a "/" (``acme/tools``)."""
    return dep_key.split("/", 2)[-1]


def capability_dep_type(dep_type: str) -> str:
    """Ledger ``type`` value for a capability dependency (``capability.<type>``)."""
    return f"{CAPABILITY_KEY_PREFIX}.{dep_type}"


def canonical_dep_key(dep_key: str) -> str:
    """Normalize a caller-supplied dependency key to the canonical prefix.

    Client-supplied keys (an uninstall request's ``keep_specific``) may carry the
    pre-rename prefix: a dashboard session that loaded its uninstall preview from
    an OLDER build echoes those ids straight back. Classification emits canonical
    ids, so an un-normalized legacy key would silently miss the ``keep`` membership
    test and delete a dependency the user explicitly chose to keep. Idempotent for
    already-canonical keys, and leaves unrelated strings untouched.

    Non-string input is returned unchanged rather than raising: callers sanitize
    at their own boundary, but this is consumed mid-uninstall (after the
    onUninstall script and deregistration have run), so raising here would leave
    an app partially uninstalled instead of failing cleanly.
    """
    if not isinstance(dep_key, str):
        return dep_key
    prefix = f"{_LEGACY_KEY_PREFIX}/"
    if dep_key.startswith(prefix):
        return f"{CAPABILITY_KEY_PREFIX}/{dep_key[len(prefix):]}"
    return dep_key


def declared_capability_keys(deps_data: dict[str, Any]) -> list[str]:
    """Ledger keys for every capability dependency declared in a raw manifest dict.

    Reads the ``capabilities`` wire key, falling back to the deprecated ``aim``
    alias (see :class:`kiro_crew.apps.manifest.Dependencies`).  Shared by the
    uninstall-preview and uninstall paths so both derive identical keys.
    """
    raw = deps_data.get("capabilities")
    if not isinstance(raw, dict):
        raw = deps_data.get("aim")
    if not isinstance(raw, dict):
        return []
    keys: list[str] = []
    for dep_type in CAPABILITY_DEP_TYPES:
        entries = raw.get(dep_type)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            dep_id = entry.get("id") if isinstance(entry, dict) else entry
            if not dep_id:
                continue
            keys.append(capability_dep_key(dep_type, str(dep_id)))
    return keys


def _legacy_key(dep_key: str) -> str | None:
    """The pre-rename spelling of *dep_key*, or ``None`` if it has none.

    Lets a ledger written by an older build keep resolving after the rename
    without a migration pass: lookups fall back to the legacy key, and writes
    reuse whichever spelling already exists.
    """
    if dep_key.startswith(f"{CAPABILITY_KEY_PREFIX}/"):
        return f"{_LEGACY_KEY_PREFIX}/{dep_key[len(CAPABILITY_KEY_PREFIX) + 1:]}"
    return None


def _resolve_key(ledger: dict[str, Any], dep_key: str) -> str:
    """Return the key *dep_key* is actually stored under in *ledger*.

    Prefers the canonical key; falls back to the legacy spelling only when the
    canonical one is absent and the legacy one is present, then to a key that differs
    only in case: to a manager that ignores case, that is the same dependency.
    """
    if dep_key in ledger:
        return dep_key
    legacy = _legacy_key(dep_key)
    if legacy is not None and legacy in ledger:
        return legacy
    folded = dep_key.casefold()
    return next((k for k in ledger if canonical_dep_key(k).casefold() == folded), dep_key)


@dataclass
class LedgerEntry:
    """A single dependency tracked in the ledger."""

    installedBy: list[str] = field(default_factory=list)  # noqa: N815
    installedAt: str = ""  # noqa: N815
    #: ``"capability.mcp"`` | ``"capability.skills"`` | ``"capability.agents"``
    #: (legacy ledgers may carry the pre-rename ``"aim.*"`` spelling).
    type: str = ""
    #: Was it on the machine before an app installed it? ``None``: not known, the
    #: row is from a build that does not write this key.
    preexisting: bool | None = None
    #: Set, to a new value each time, when a person keeps the dependency at an uninstall
    #: or installs it from the dashboard.
    #: The row then stays with no owner, so an install that began before the keep sees it.
    kept: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "installedBy": self.installedBy,
            "installedAt": self.installedAt,
            "type": self.type,
        }
        if self.preexisting is not None:
            data["preexisting"] = self.preexisting
        if self.kept is not None:
            data["kept"] = self.kept
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LedgerEntry:
        preexisting = data.get("preexisting")
        kept = data.get("kept")
        return cls(
            installedBy=list(data.get("installedBy", [])),
            installedAt=str(data.get("installedAt", "")),
            type=str(data.get("type", "")),
            preexisting=preexisting if isinstance(preexisting, bool) else None,
            kept=kept if isinstance(kept, str) else None,
        )


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@contextmanager
def _locked_ledger(*, exclusive: bool = True) -> Iterator[None]:
    """Acquire a lock on the ledger for the duration of the block.

    Uses the same ``.lock`` sidecar file for both shared and exclusive
    locks so that readers and writers coordinate properly.
    """
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    lock_path.touch(mode=OWNER_ONLY_FILE_MODE, exist_ok=True)
    # "r+" (not "r"): Windows msvcrt.locking requires write access on the fd —
    # a read-only handle fails with EACCES and platform_compat.file_lock
    # swallows it (best-effort), silently degrading this to a no-op.
    with open(lock_path, "r+") as lf:
        with platform_compat.file_lock(lf.fileno(), exclusive=exclusive):
            yield


def _read_ledger_unlocked(*, strict: bool = False) -> dict[str, Any]:
    """The ledger (caller holds the lock); ``{}`` when missing, undecodable or not
    an object, and when unreadable unless *strict*, where the ``OSError`` propagates.
    """
    try:
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        if strict and isinstance(exc, OSError):
            raise
        logger.warning("Failed to read dependency ledger: %s", exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("Failed to read dependency ledger: not a JSON object")
        return {}
    return data


def _write_ledger_unlocked(data: dict[str, Any]) -> None:
    """Write the ledger file without acquiring a lock (caller must hold lock)."""
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(data, indent=2) + "\n")


def _read_ledger(*, strict: bool = False) -> dict[str, Any]:
    """Read the ledger file with a shared lock."""
    with _locked_ledger(exclusive=False):
        return _read_ledger_unlocked(strict=strict)


def kept_marks(*, strict: bool = False) -> dict[str, str]:
    """The ``kept`` mark of each marked row, for an install to pass to :func:`record_install`.

    Read them BEFORE listing what is installed: a mark that is new by the time the
    install is recorded then means the person kept the dependency in between.
    """
    return {
        canonical_dep_key(key): raw["kept"]
        for key, raw in _read_ledger(strict=strict).items()
        if isinstance(raw, dict) and raw.get("kept")
    }


def record_install(
    dep_key: str,
    app_name: str,
    dep_type: str,
    *,
    preexisting: bool | None = None,
    kept_before: str | None = None,
) -> bool:
    """Record that an app installed a dependency; True once it is written.

    If the dependency is already in the ledger (installed by another app),
    appends the current app to ``installedBy`` (no duplicates). A ledger that
    cannot be read is left as it is, records nothing and returns False.

    *preexisting* says whether the dependency was there before this install. ``False``
    lands on the row, whatever an earlier owner found, because the app's install created
    it. The exception is a row whose ``kept`` mark is not *kept_before*, the one it had
    when the install began: a dependency kept meanwhile is the person's. An older mark
    ends with ``False``, since the person removed what they had kept. ``True`` lands
    only on a new row, because on an owned one the dependency may be there thanks to
    that owner. A row that spells the id in another case only gains the owner: a manager
    that tells the two apart has two dependencies.
    """
    with _locked_ledger():
        try:
            ledger = _read_ledger_unlocked(strict=True)
        except OSError as exc:
            logger.warning("Dependency ledger unreadable, %s not recorded: %s", dep_key, exc)
            return False
        # Reuse the legacy spelling when that is where the entry already lives,
        # so an older ledger accrues refcounts in one place instead of splitting
        # across two keys for the same dependency.
        key = _resolve_key(ledger, dep_key)
        entry = ledger.get(key)
        if entry:
            installed_by = entry.get("installedBy", [])
            if app_name not in installed_by:
                installed_by.append(app_name)
                entry["installedBy"] = installed_by
            same_spelling = canonical_dep_key(key) == dep_key
            if preexisting is False and same_spelling and entry.get("kept") in (None, kept_before):
                entry["preexisting"] = False
                entry.pop("kept", None)
        else:
            ledger[key] = LedgerEntry([app_name], _now_iso(), dep_type, preexisting).to_dict()
        _write_ledger_unlocked(ledger)
    logger.debug("Ledger: recorded %s install of %s", app_name, dep_key)
    return True


def record_person_install(dep_key: str, dep_type: str) -> None:
    """Record that the person installed a dependency themselves, so no app's uninstall removes it.

    Marks its row ``kept``, in whatever case an app spelled the id. With no row it writes one
    with no owner: an uninstall that let go of the row may still be about to remove the
    dependency, and reads the ledger again first. Raises when the ledger is unreadable.
    """
    with _locked_ledger():
        ledger = _read_ledger_unlocked(strict=True)
        same = [k for k in ledger if canonical_dep_key(k).casefold() == dep_key.casefold()]
        for key in same or [dep_key]:
            row = ledger.setdefault(key, LedgerEntry([], _now_iso(), dep_type).to_dict())
            row.update(preexisting=True, kept=uuid.uuid4().hex)
        _write_ledger_unlocked(ledger)


def record_person_uninstall(dep_key: str) -> None:
    """Drop the row :func:`record_person_install` wrote, once the person removed the dependency.

    A row that an app is on stays, for that app.
    """
    with _locked_ledger():
        ledger = _read_ledger_unlocked(strict=True)
        gone = [
            key
            for key, row in ledger.items()
            if canonical_dep_key(key) == dep_key and row.get("kept") and not row.get("installedBy")
        ]
        for key in gone:
            del ledger[key]
        if gone:
            _write_ledger_unlocked(ledger)


def record_uninstall(dep_key: str, app_name: str) -> None:
    """Remove an app's reference to a dependency.

    If the ``installedBy`` list becomes empty, the entry is deleted entirely, unless a
    person kept the dependency.
    """
    with _locked_ledger():
        ledger = _read_ledger_unlocked()
        key = _resolve_key(ledger, dep_key)
        entry = ledger.get(key)
        if not entry:
            return
        installed_by = entry.get("installedBy", [])
        if app_name in installed_by:
            installed_by.remove(app_name)
        if not installed_by and not entry.get("kept"):
            del ledger[key]
        else:
            entry["installedBy"] = installed_by
        _write_ledger_unlocked(ledger)
    logger.debug("Ledger: recorded %s uninstall of %s", app_name, dep_key)


def get_entry(dep_key: str, *, strict: bool = False) -> LedgerEntry | None:
    """Get a single dependency's ledger entry, or None (*strict*: an unreadable
    ledger raises its ``OSError`` instead of reading as no entry).

    Falls back to the pre-rename key spelling so entries written by an older
    build remain visible.
    """
    ledger = _read_ledger(strict=strict)
    raw = ledger.get(_resolve_key(ledger, dep_key))
    if not raw:
        return None
    return LedgerEntry.from_dict(raw)


def list_by_app(app_name: str) -> list[tuple[str, LedgerEntry]]:
    """List all dependencies installed by a specific app."""
    ledger = _read_ledger()
    result: list[tuple[str, LedgerEntry]] = []
    for key, raw in ledger.items():
        entry = LedgerEntry.from_dict(raw)
        if app_name in entry.installedBy:
            result.append((key, entry))
    return result


def classify_for_uninstall(
    app_name: str,
    declared_deps: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Classify dependencies for uninstall preview (read-only).

    Used by the preview endpoint to show the user what will happen.
    Uses a shared lock — safe for read-only display purposes.

    For the actual uninstall, use :func:`classify_and_clean_for_uninstall`
    which holds an exclusive lock across classify + ledger update.
    """
    ledger = _read_ledger()
    return _classify_deps(app_name, declared_deps, ledger)


def classify_and_clean_for_uninstall(
    app_name: str,
    declared_deps: list[str],
    keep_specific: list[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Classify dependencies and update the ledger atomically.

    Holds an exclusive lock across the entire read → classify → write
    cycle to prevent TOCTOU races when two apps sharing a dependency
    are uninstalled concurrently.

    - Removable deps not in *keep_specific* have their ledger entry deleted,
      EXCEPT uncleanable types (see :data:`CAPABILITY_UNCLEANABLE_TYPES`), which
      only lose this app's ownership — dropping the row for a dependency no
      cleanup op can remove would orphan the installed package untraceably.
    - Shared deps, and deps that were there before this app, have the current app
      removed from ``installedBy``.
    - Other user-installed deps are untouched.
    - A dep in *keep_specific*, in any case, that this app owned keeps its row, marked
      ``kept``.

    Returns the same classification dict as :func:`classify_for_uninstall`. A
    ledger that cannot be read is left as it is and every dep classifies as
    user-installed, so nothing is removed.
    """
    keep = {k.casefold() for k in keep_specific or []}
    with _locked_ledger():
        try:
            ledger = _read_ledger_unlocked(strict=True)
        except OSError as exc:
            logger.warning(
                "Dependency ledger unreadable, %s removes no dependency: %s", app_name, exc
            )
            return _classify_deps(app_name, declared_deps, {})
        result = _classify_deps(app_name, declared_deps, ledger)
        # Looked up before any row goes: a repeated id would then find another app's row.
        rows = {dep_key: _resolve_key(ledger, dep_key) for dep_key in declared_deps}

        # Update ledger for removable deps
        for dep in result["removable"]:
            dep_key = rows[dep["id"]]
            uncleanable = _is_uncleanable(str(dep.get("type", "")))
            kept = dep["id"].casefold() in keep
            if kept or uncleanable:
                # Either the user chose to keep this dep, or nothing can clean it
                # up. Drop this app's ownership so it classifies as
                # "user installed" next time (no orphaned reference).
                _drop_owner(ledger, dep_key, app_name, kept=kept)
                continue
            ledger.pop(dep_key, None)

        # Update ledger for deps that stay installed (remove this app's reference)
        for dep in result["shared"] + result["userInstalled"]:
            kept = dep["id"].casefold() in keep
            _drop_owner(ledger, rows[dep["id"]], app_name, kept=kept)

        _write_ledger_unlocked(ledger)
    return result


def _drop_owner(ledger: dict[str, Any], dep_key: str, app_name: str, *, kept: bool) -> bool:
    """Take *app_name* off a row and prune the row when nobody is left; True if it was on it.

    With *kept*, the person keeps the dependency: no later uninstall removes it, neither
    by another owner nor by an app whose install is running now. The row stays for that.
    An ownerless row of an uncleanable type stays, unless the dependency was there first:
    Kiro Crew cannot remove that package, so the row is the only record of its install.
    """
    entry = ledger.get(dep_key)
    owners = entry.get("installedBy") if isinstance(entry, dict) else None
    if not isinstance(entry, dict) or not isinstance(owners, list) or app_name not in owners:
        return False
    owners.remove(app_name)
    uncleanable = _is_uncleanable(str(entry.get("type", "")))
    if kept and not uncleanable:
        entry["preexisting"] = True
        entry["kept"] = uuid.uuid4().hex
    elif not owners and (
        entry.get("preexisting") is True if uncleanable else not entry.get("kept")
    ):
        del ledger[dep_key]
    return True


def release_dependencies(app_name: str, keep: Collection[str] | None = None) -> str | None:
    """Drop *app_name* from every row it still owns, once the app is gone.

    An owner left behind would make a dependency the app's again after a reinstall, and
    the person may have replaced it by then. Every row counts, not only what the manifest
    declares now: an earlier version may have declared more. *keep* names what the person
    keeps, in any case (``None``: all of it), which then stays when any other app that
    uses it goes, even one being installed now. Never raises; returns a warning when the
    ledger could not be updated.
    """
    names = None if keep is None else {k.casefold() for k in keep}
    try:
        with _locked_ledger():
            ledger = _read_ledger_unlocked(strict=True)
            dropped = [
                _drop_owner(
                    ledger,
                    key,
                    app_name,
                    kept=names is None or canonical_dep_key(key).casefold() in names,
                )
                for key in list(ledger)
            ]
            if any(dropped):
                _write_ledger_unlocked(ledger)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Dependencies of %s not released: %s", app_name, exc)
        return (
            f"The dependency ledger could not be updated ({exc}), so if {app_name} is "
            f"installed again, uninstalling it may remove dependencies that stay installed now."
        )
    return None


def _was_there_before(dep_key: str, entry: LedgerEntry) -> bool:
    """True when removing *entry*'s dependency could take something the person had.

    A row that does not say is removable, except under an id holding a "/": builds
    that write no ``preexisting`` never uninstall such an id, so the row may record a
    dependency the person installed. Uncleanable types reach no uninstall op.
    """
    if entry.preexisting is None:
        return "/" in capability_dep_id(dep_key) and not _is_uncleanable(entry.type)
    return entry.preexisting


def _classify_deps(
    app_name: str,
    declared_deps: list[str],
    ledger: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """Pure classification logic (no I/O, no locking)."""
    removable: list[dict[str, Any]] = []
    shared: list[dict[str, Any]] = []
    user_installed: list[dict[str, Any]] = []

    for dep_key in declared_deps:
        key = _resolve_key(ledger, dep_key)
        raw = ledger.get(key)
        if not raw:
            user_installed.append({
                "id": dep_key,
                "type": "",
                "reason": "Installed by user (not tracked)",
            })
            continue
        entry = LedgerEntry.from_dict(raw)
        if app_name not in entry.installedBy:
            user_installed.append({
                "id": dep_key,
                "type": entry.type,
                "reason": "Not installed by this app",
            })
            continue
        others = [a for a in entry.installedBy if a != app_name]
        if others:
            shared.append({
                "id": dep_key,
                "type": entry.type,
                "usedBy": others,
                "reason": f"Also used by {', '.join(others)}",
            })
        # A row in another case is no proof that an app installed this spelling.
        elif canonical_dep_key(key) != dep_key or _was_there_before(dep_key, entry):
            user_installed.append({
                "id": dep_key,
                "type": entry.type,
                "reason": "May have been installed before this app",
            })
        else:
            removable.append({
                "id": dep_key,
                "type": entry.type,
                "reason": "Only used by this app",
            })

    return {
        "removable": removable,
        "shared": shared,
        "userInstalled": user_installed,
    }
