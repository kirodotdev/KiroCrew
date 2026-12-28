"""Which apps have a public id: the shipped built-ins and the apps installed from the store.

An app's public id is its name when that name is already public, so sending it
discloses nothing the operator chose. Two kinds of app qualify:

* a built-in the package ships, by the ``name`` in its ``app.json``
  (:func:`kiro_crew.apps.discovery.discover_builtin_apps`; an edition's own
  built-ins are not included);
* an app installed from the public store. Its install record says
  ``origin=registry``, a ``registry:<name>`` source, a non-empty ``sourceUrl``, an
  empty ``sourceRegistry`` and ``dev`` off (a dev-mode app serves edited code).
  ``install_from_registry`` writes exactly that for a row with no ``_registry``
  marker, the rows it also sends an install receipt for. A row from an
  owner-configured registry records that registry's id, so it is private.

An edition may name the apps of a registry it ships. Its
``AppsLoader.default_registries()`` row carries ``"appNamespace": "<namespace>"``, and
an app installed from that registry (the same record shape, with that registry's id
in ``sourceRegistry``) gets the public id ``<namespace>.<name>``. The namespace is read
only from the build's own row, never from ``config.json``, only for a row the build
pinned and still serves, and only when that registry's index lists the app at the
clone target its record names. An id that does not fit :data:`PUBLIC_ID_RE` stays private. App names
hold no ``.``, so a namespaced id never equals a built-in or store name. No row
declares a namespace in the public build, so nothing changes there.

The answer comes from the install record only, never from today's catalog, so it is
fixed when the app is installed: an app the store later delists keeps its id. A
reinstall from anywhere else rewrites the record, and that install is private.

shortcut: ``installed.json`` is writable from the app's own sandbox (see
:mod:`kiro_crew.apps.protected_app_state`), so an app's code can make its own record
look like a store install and have its own directory name sent. It can only name
itself, a name its code already holds. Move the origin into a ``member-records`` kind
if a count ever has to resist that.

The app event metrics (``kirocrew.app.event`` / ``.amount``) carry the app's own data,
so they alone also require the bundled seed or the cached catalog (no fetch) to list
the app at the clone target its record names. ``event_private`` names a store app
neither lists while the catalog cache reads and was written after the app's install;
``event_unknown`` names one the seed does not list while that cache (or one listing no
app, or one older than the install), or the seed itself, does not read. Both sets live in
memory with the scan: an unknown app's rows wait, and a move from private to listed
voids its old rows. The seed is read once, strictly, per scan. The edition's store rows
count as seed rows, ADD-only as in the store; a failed read of them counts as a failed
seed read.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The value rule the receiving metrics store applies to an ``Entity``.
PUBLIC_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

#: The ``default_registries()`` row key that names a registry's app namespace.
APP_NAMESPACE_KEY = "appNamespace"


class PublicAppIds(dict[str, str]):
    """:func:`public_app_ids`: app name -> version, plus :attr:`names`.

    ``names`` maps an app whose public id is not its own name to that id
    (``<namespace>.<name>``). It travels with the scan it came from, so a caller that
    labels from its own scan gets that scan's names too. ``unread`` names the apps whose
    install record (or registry rows, or their registry's index) could not be read this
    scan: whether they have a public id is unknown, not ``no``.
    """

    def __init__(
        self,
        ids: "dict[str, str]",
        names: "dict[str, str]",
        unread: "frozenset[str]" = frozenset(),
        event_private: "frozenset[str]" = frozenset(),
        event_unknown: "frozenset[str]" = frozenset(),
    ) -> None:
        super().__init__(ids)
        self.names = names
        self.unread = unread
        self.event_private = event_private
        self.event_unknown = event_unknown
        #: Set by ``feature_usage.refresh_public_app_ids`` before it publishes this map: the
        #: scan's unread apps (personal ones included) and whether its personal scan failed,
        #: so an answer about this scan reads them from it, not from a newer one.
        self.scan_unread: "frozenset[str] | None" = None
        self.personal_failed: "bool | None" = None


@dataclass(frozen=True)
class _NamedRegistry:
    """A registry the build named: its app namespace and the rows its index lists."""

    namespace: str
    #: ``(app name, clone target)`` of each row in the registry's cached index; ``None``
    #: when the index is missing or did not read, so its apps' names are unknown.
    listed: "tuple[tuple[str, str], ...] | None"


def edition_names_apps() -> bool:
    """True when a ``default_registries()`` row of the edition declares ``appNamespace``.

    A cheap read of the raw rows: it says whether names can exist at all, not
    whether an app has one. True when the rows cannot be read: a metric reader is
    built once, so one built during a failed read must still hide a name that a
    later refresh publishes (``destination_filter.hides_entity_names``). That costs a
    build whose rows name no namespace nothing: none of its app ids holds a ``.``, and
    the wrapper sends such an id as it is; a build whose rows name one hides the same
    names it would have hidden had they read.
    """
    from kiro_crew.platform import PlatformCompositionError, current_context, safe_context_call

    empty: list[dict[str, Any]] = []
    try:
        rows: Any = safe_context_call(
            lambda: current_context().apps_loader.default_registries(),
            fallback=empty,
            log_message="edition default_registries() unavailable",
        )
    except PlatformCompositionError:
        return False
    if rows is empty:  # the fallback itself: the rows did not read, which is not "none"
        return True
    if not rows or isinstance(rows, (str, bytes, dict)) or not hasattr(rows, "__iter__"):
        return False
    return any(isinstance(r, dict) and r.get(APP_NAMESPACE_KEY) for r in rows)


def _registry_namespaces() -> dict[str, _NamedRegistry]:
    """Registry identity key -> :class:`_NamedRegistry`, for each registry the build named.

    A key counts only when a pinned build row names a namespace AND the registry is
    served (``_effective_registries``): a name that an operator registry also
    claims is served by neither, so an app recorded from the operator's registry
    of that name is not named. Empty when the edition declares none. Raises when its
    rows cannot be read, so the caller holds its registry apps' names unknown: a
    failure here never names an app, and never makes one private. A named
    registry whose cached index is missing or does not read lists ``None``: its apps'
    names are unknown (:func:`_index_unread`), not private.
    """
    from kiro_crew.apps import registry as reg_mod
    from kiro_crew.apps.registry_pipeline.caches import (
        _external_registry_cache_identity,
        _read_external_registry_cache,
    )
    from kiro_crew.apps.registry_pipeline.git_targets import _entry_git_url
    from kiro_crew.platform import PlatformCompositionError, current_context, safe_context_call

    empty: list[dict[str, Any]] = []
    try:
        rows: Any = safe_context_call(
            lambda: current_context().apps_loader.default_registries(),
            fallback=empty,
            log_message="edition default_registries() unavailable",
        )
    except PlatformCompositionError:
        # No composed context in this process: no edition names any registry.
        return {}
    if rows is empty:  # the fallback itself: the rows did not read, which is not "none"
        raise LookupError("edition default_registries() unavailable")
    if not rows or isinstance(rows, (str, bytes, dict)) or not hasattr(rows, "__iter__"):
        return {}
    # The rows just read are the ones judged: a second read could fail into "none". Held
    # as a list, since a one-shot iterable is walked twice below.
    rows = list(rows)
    materialised = reg_mod._pinned_registries(rows)
    served = {
        reg_mod._registry_identity_key(r.name or r.repo)
        for r in reg_mod._effective_registries(materialised)
    }
    pinned = {
        key: reg
        for reg in materialised
        if (key := reg_mod._registry_identity_key(reg.name or reg.repo)) in served
    }
    # Each row's namespace binds to the pinned row it materialised into: same identity
    # (``name or repo``) AND the same repository and branch, read the way
    # ``_pinned_registries`` reads them. A row it rejected (a plaintext repo) names
    # other coordinates, so it cannot lend its namespace to a kept row of that name.
    found: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        namespace, name, repo, branch = (
            row.get(APP_NAMESPACE_KEY),
            row.get("name"),
            row.get("repo"),
            row.get("branch"),
        )
        if not (
            isinstance(namespace, str) and namespace and isinstance(repo, str) and repo.strip()
        ):
            continue
        name = name.strip() if isinstance(name, str) else ""
        key = reg_mod._registry_identity_key(name or repo.strip())
        reg = pinned.get(key)
        coords = (repo.strip(), branch if isinstance(branch, str) and branch else "main")
        if reg is not None and (reg.repo, reg.branch) == coords:
            found.setdefault(key, []).append(namespace)
    # Two rows naming one registry: which namespace applies is ambiguous, so neither.
    declared = {key: got[0] for key, got in found.items() if len(got) == 1}
    if not declared:
        return {}
    out: dict[str, _NamedRegistry] = {}
    for key, namespace in declared.items():
        reg = pinned[key]
        cached = _read_external_registry_cache(
            _external_registry_cache_identity(reg), ignore_ttl=True
        )
        listed = (
            None
            if cached is None
            else tuple(
                (entry["name"], _entry_git_url(entry))
                for entry in cached
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            )
        )
        out[key] = _NamedRegistry(namespace, listed)
    return out


def _namespaced_id(
    registry_id: str, app: str, url: str, namespaces: dict[str, _NamedRegistry]
) -> str | None:
    """``<namespace>.<app>`` for an app from a registry the build named, else None.

    The registry's index must list *app* at the clone target the install recorded,
    the rule ``update_status._pinned_claim`` applies: a record left from an earlier
    registry of the same name names another repository, and stays private.
    """
    from kiro_crew.apps import registry as reg_mod
    from kiro_crew.apps.registry_pipeline.git_targets import _same_git_target
    from kiro_crew.metrics.personal_app_ids import PERSONAL_NAMESPACE

    named = namespaces.get(reg_mod._registry_identity_key(registry_id))
    if named is None:
        return None
    # ``personal`` is the personal apps' own namespace: a registry may not use it.
    if named.namespace.split(".", 1)[0] == PERSONAL_NAMESPACE:
        return None
    if not any(
        name == app and _same_git_target(target, url) for name, target in named.listed or ()
    ):
        return None
    public = f"{named.namespace}.{app}"
    return public if PUBLIC_ID_RE.fullmatch(public) else None


def _index_unread(registry_id: str, namespaces: dict[str, _NamedRegistry]) -> bool:
    """Whether *registry_id* is a registry the build named whose index did not read: an app
    from it may have a public name, so it is unknown, not private."""
    from kiro_crew.apps import registry as reg_mod

    named = namespaces.get(reg_mod._registry_identity_key(registry_id))
    return named is not None and named.listed is None


def _maybe_app_folder(path: Path) -> bool:
    """Whether *path* is a folder, or cannot be told just now (a stat error other than a
    missing name: a lock, an access fault). ``Path.is_dir`` answers false for any error on
    Python 3.13+, and an app a scan leaves out reads private, whose inbox is deleted unread."""
    from kiro_crew.metrics import known_read

    found = known_read.stat(path)
    if not isinstance(found, known_read.Known):
        return True
    return found.value is not None and stat.S_ISDIR(found.value.st_mode)


def _record_there(path: Path) -> bool:
    """Whether an install record is at *path* (read or not): a file there, through a link
    too, or one that cannot be told, so a record a scan cannot stat is unread, not absent. A
    folder, another kind, or a link to nothing (or to itself) is no record: it never reads."""
    from kiro_crew.metrics import known_read

    found = known_read.stat(path, loop_is_nothing=True)
    if not isinstance(found, known_read.Known):
        return True
    return found.value is not None and stat.S_ISREG(found.value.st_mode)


@functools.cache
def _shipped_builtin_ids() -> tuple[tuple[str, str], ...]:
    """``(name, version)`` from each built-in ``app.json`` in this package. Read once per process."""
    from kiro_crew.apps.discovery import discover_builtin_apps

    return tuple(
        (app["name"], str(app.get("version") or ""))
        for app in discover_builtin_apps()
        if isinstance(app.get("name"), str)
    )


def _event_store_listing() -> tuple[list[dict[str, Any]], float | None]:
    """Store targets for event attribution, and when the catalog that lists them was
    written (``None``: an absent target is unknown, never private)."""
    from kiro_crew.apps import official_catalog
    from kiro_crew.apps.registry_pipeline import sources
    from kiro_crew.platform import PlatformCompositionError

    # Use one strict snapshot: the storefront loader re-reads and hides read failures.
    seed_known = True
    try:
        seed = json.loads(sources._REGISTRY_FILE.read_text(encoding="utf-8"))
        if not isinstance(seed, list) or any(not isinstance(row, dict) for row in seed):
            raise ValueError("unreadable app registry seed")
    except (OSError, ValueError):
        seed, seed_known = [], False
    # Edition rows join only under a read seed, ADD-only as in the store: a core row wins.
    edition: list[dict[str, Any]] = []
    if seed_known:
        try:
            core = {row.get("name") for row in seed}
            rows = sources.current_context().apps_loader.registry_rows()
            edition = [r for r in rows if isinstance(r, dict) and r.get("name") not in core]
        except PlatformCompositionError:
            pass  # no composed context in this process: the edition adds no rows
        except Exception:
            logger.debug("public app ids: edition registry rows unreadable", exc_info=True)
            seed_known = False
    # shortcut: the cache is agent-writable; attribution resists an app's sandbox, not
    # the agent. Use protected provenance if this must become an agent trust boundary.
    cached, stamp = official_catalog.cached_entries(checked=True)
    # A cache listing no app is no answer: a fetch caches a document before its check, and
    # rows with no usable clone target list none either.
    targets = _catalog_targets(cached)
    known = seed_known and stamp is not None and bool(targets)
    return seed + edition + targets, stamp if known else None


def _listed_after(installed_at: object, stamp: float) -> bool:
    """Whether the catalog written at *stamp* was written after this install: only then
    can its silence about the app be read as not listed. A CLI or default install never
    writes the cache, so an older cache is no answer; an unparsable time is none either."""
    if not isinstance(installed_at, str):
        return False
    try:
        when = datetime.fromisoformat(installed_at)
    except ValueError:
        return False
    when = when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)
    return stamp > when.timestamp()


def _catalog_targets(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each cached catalog app's name and clone target, as ``official_catalog.inventory``
    keeps them (an admissible name, a valid ``git`` source, the first row of a name),
    without building the storefront row or logging the rows it drops: this runs on every
    scan."""
    from kiro_crew.apps import official_catalog
    from kiro_crew.apps.manifest import app_name_error

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        name = entry["name"]
        if app_name_error(name) is not None or len(name) > official_catalog._MAX_NAME_LEN:
            continue
        coords = official_catalog._coordinates(entry.get("source"))
        if coords is None or name in seen:
            continue
        seen.add(name)
        rows.append({"name": name, "gitUrl": coords["url"]})
    return rows


def public_app_ids() -> PublicAppIds:
    """Every app on this machine with a public id, mapped to its version.

    A built-in's version is its shipped ``app.json``'s; a store install's is the one
    its install record names, as is that of an app from a registry the edition
    named, whose public id is in ``names``. Reads the install records: call off the
    loop.
    """
    from kiro_crew.apps.manager import (
        INSTALLED_META_FILENAME,
        InstalledRecordShapeError,
        _builtin_owns_install,
        _is_sidecar_entry,
        _read_installed,
        apps_dir,
    )
    from kiro_crew.apps.registry_pipeline.git_targets import _entry_git_url, _same_git_target
    from kiro_crew.apps.update_status import _recorded_source

    ids = dict(_shipped_builtin_ids())
    shipped = set(ids)  # a shipped built-in's public id is its app.json's, never the catalog's
    names: dict[str, str] = {}
    unread: set[str] = set()
    event_private: set[str] = set()
    event_unknown: set[str] = set()
    event_listing: tuple[list[dict[str, Any]], float | None] | None = None
    namespaces_unread = False
    # Read only when a record names a registry, so a machine with none never asks.
    namespaces: dict[str, _NamedRegistry] | None = None
    root = apps_dir()
    if not _maybe_app_folder(root):  # not there; one that cannot be told fails the scan
        return PublicAppIds(ids, names)
    for entry in root.iterdir():
        if _is_sidecar_entry(entry.name) or not _maybe_app_folder(entry):
            continue
        try:
            meta = _read_installed(entry.name, check_consent=False)
        except (InstalledRecordShapeError, OSError, ValueError) as exc:
            logger.debug("public app ids: skipping %s: %s", entry.name, exc)
            unread.add(entry.name)
            continue
        if meta is None:
            if _record_there(entry / INSTALLED_META_FILENAME):
                unread.add(entry.name)  # a record there that did not read
            continue
        if entry.name in shipped and not _builtin_owns_install(meta):
            # Any other install under a shipped name (local, dev, a registry's): its events
            # are its own, never the built-in's, until its own provenance names it below
            # (other app metrics keep the shipped id, as on main).
            event_private.add(entry.name)
        if meta.origin != "registry" or meta.dev:
            continue
        # The update check's own reading of a registry record: (sourceUrl, sourceRegistry).
        recorded = _recorded_source(
            {
                "source": meta.source,
                "sourceUrl": meta.sourceUrl,
                "sourceRegistry": meta.sourceRegistry,
            }
        )
        if recorded is None:
            continue
        if recorded[1] == "":
            ids[entry.name] = meta.version
            if event_listing is None:
                try:
                    event_listing = _event_store_listing()
                except Exception:
                    logger.debug("public app ids: event listing unreadable", exc_info=True)
                    event_listing = ([], None)
            rows, stamp = event_listing
            if any(
                row.get("name") == entry.name and _same_git_target(_entry_git_url(row), recorded[0])
                for row in rows
            ):
                event_private.discard(entry.name)  # listed: its own provenance names it
            elif stamp is None or not _listed_after(meta.installedAt, stamp):
                event_private.discard(entry.name)
                event_unknown.add(entry.name)
            else:
                event_private.add(entry.name)
            continue
        if namespaces is None:
            try:
                namespaces = _registry_namespaces()
            except Exception:  # a bad edition row must not stop the other apps' ids
                logger.debug("public app ids: registry namespaces unreadable", exc_info=True)
                namespaces, namespaces_unread = {}, True
        if namespaces_unread or _index_unread(recorded[1], namespaces):
            unread.add(entry.name)
            continue
        public = _namespaced_id(recorded[1], entry.name, recorded[0], namespaces)
        if public is not None:
            ids[entry.name] = meta.version
            names[entry.name] = public
            event_private.discard(entry.name)  # its registry names it, under its namespace
    return PublicAppIds(
        ids, names, frozenset(unread), frozenset(event_private), frozenset(event_unknown)
    )


async def count_install(name: str, via: str, *, was_installed: bool) -> None:
    """Count *name*'s registry install, after its provenance is on disk.

    A first install counts ``kirocrew.app.installed``; one over an installed app
    counts ``kirocrew.app.updated``. The public ids are re-read first, off the loop,
    and the count is labelled from that read, so it names an app this install just
    made public, at the version it just wrote. Never raises past a cancellation.
    """
    try:
        from kiro_crew.metrics.feature_usage import (
            record_app_installed,
            record_app_updated,
            refresh_public_app_ids,
        )

        # Labelled from this call's own scan: a concurrent refresh can swap the
        # shared map for an older scan while this one waits.
        ids = await asyncio.to_thread(refresh_public_app_ids)
        (record_app_updated if was_installed else record_app_installed)(name, via, ids)
    except Exception:  # recording never changes the install's result
        logger.debug("install count failed for %s", name, exc_info=True)
