"""The on-disk caches under ``cache/app-manifests``: identity, paths, reads, writes.

Two caches share the directory. Per-app ``app.json`` files live in ``by-source/``,
keyed by the row's full source coordinates and garbage-collected on write. External
registry indexes live at the root, keyed by the registry's ``name|repo|branch``
identity and stored credential-free, together with the migration off the older
name-keyed and credential-bearing filenames. Every cached index entry passes the
registry's name and subdirectory gates on every read.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.registry_pipeline import _FACADE, _facade
from kiro_crew.apps.registry_pipeline.gh_credential import _github_https_repo
from kiro_crew.apps.registry_pipeline.git_targets import (
    _FETCH_CAUSE_OTHER,
    _GH_FETCH_CAUSES,
    _REGISTRY_FETCH_CAUSES,
    _entry_git_url,
    _git_url_host,
    _normalize_git_target,
    _public_registry_name,
    _strip_git_target_userinfo,
)
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.pinned_fs import PinnedPathRefusal, open_pinned_descendant_dir

logger = logging.getLogger(_FACADE)


# Manifest cache: fetched app.json files from repos
def _manifest_cache_dir() -> Path:
    return config_dir() / "cache" / "app-manifests"


_MANIFEST_CACHE_TTL = 24 * 60 * 60

#: TTL for the NEGATIVE manifest cache: a short-lived marker that a listing-time
#: ``app.json`` fetch FAILED, so the next listing returns the bare entry instead
#: of re-cloning. Much shorter than the success TTL because a failure is usually
#: transient (an unreachable host, a repo not pushed yet): an hour stops the
#: per-listing retry of every failing source and still picks up a fixed source
#: on the first listing after it lapses. A registry refresh expires the marker
#: at once, so an explicit refresh always retries.
_MANIFEST_NEGATIVE_CACHE_TTL = 60 * 60


#: Subdirectory of :func:`_manifest_cache_dir` holding the source-keyed
#: manifest files. Registry INDEX caches live at the dir root; keeping the
#: manifest files in a subdirectory separates the two by something an external
#: index cannot spell in an app name (``_safe_cache_stem`` returns plain names
#: byte-identical, so a name-prefix convention would be imitable — an app
#: literally named ``_registry_x`` must not be able to place its manifest
#: outside the garbage collector's reach).
_MANIFEST_SOURCE_SUBDIR = "by-source"


#: How far past its TTL a cache file's mtime is pushed by
#: :func:`_expire_cache_file`. The GC grace below is derived from this so
#: expiry (which deliberately preserves the file) and reclamation (which
#: deletes it) can never collide however this slack changes.
_CACHE_EXPIRY_BACKDATE_SLACK = 3600


def _safe_cache_stem(name: str) -> str:
    """Map an arbitrary registry/app name to a filesystem-safe cache stem.

    Pure-safe names (``[A-Za-z0-9_.\\-]``, no ``..``) are returned byte-identical
    so existing caches stay valid. Any name carrying disallowed characters —
    crucially path separators or ``..`` traversal supplied by an external
    registry entry (e.g. ``../../config``) — is slugified AND disambiguated with
    a short stable hash of the ORIGINAL name, so the derived path can never
    escape ``_manifest_cache_dir()`` nor collide with another name.
    """
    if ".." not in name and re.match(r"^[A-Za-z0-9_.\-]+$", name):
        return name
    slug = re.sub(r"[^A-Za-z0-9_\-]+", "-", name).strip("-") or "app"
    digest = sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def _manifest_source_coordinates(entry: dict[str, Any]) -> tuple[str, str, str, str]:
    """The full source coordinates a cached manifest's identity is scoped to.

    Returns ``(origin, ref, subdirectory, name)`` where *origin* is the
    normalized, credential-free clone URL (:func:`_normalize_git_target`
    strips userinfo, so a token in a configured URL never reaches a cache
    file name or key material), *ref* is the effective ref — always the
    configured branch, plus the pinned commit when the row carries one — and
    *subdirectory*/*name* are the entry's remaining coordinates.

    The branch is folded in even when a commit is present: the listing fetch
    resolves non-catalog rows by BRANCH (their pins are data fidelity, not
    authorization), so a ref that kept only the commit would hold the cache
    path fixed across an operator's branch change — the exact reuse this
    identity exists to rule out. The pin is folded in as well so a
    republished pin is a miss rather than a stale hit.

    Every value an external index controls degrades to a safe default when it
    is not a string: the coordinates feed a cache KEY, so a malformed value
    must produce a distinct-but-harmless identity, never a crash.
    """
    name = entry.get("name", "")
    if not isinstance(name, str):
        name = ""
    git_url = _entry_git_url(entry)
    origin = _normalize_git_target(git_url) if git_url else ""
    commit = entry.get("commit")
    branch = entry.get("branch", "main")
    if not isinstance(branch, str) or not branch:
        branch = "main"
    ref = f"branch:{branch}"
    if isinstance(commit, str) and commit:
        ref = f"{ref}|commit:{commit}"
    subdirectory = entry.get("subdirectory", "")
    if not isinstance(subdirectory, str):
        subdirectory = ""
    return origin, ref, subdirectory, name


def _manifest_cache_path(entry: dict[str, Any]) -> Path:
    """Cache file for *entry*'s fetched ``app.json``, keyed on SOURCE IDENTITY.

    The stem sanitizes the name so a hostile/traversal entry name from an
    external registry can never resolve outside the manifest cache dir (read,
    write, AND expiry all go through here, so they stay mutually consistent).
    The digest folds the full source coordinates — normalized credential-free
    origin, effective branch/pinned commit, repository subdirectory, and app
    name — into the identity, so changing the configured branch is a cache
    MISS by construction and two same-name apps from different repositories
    can never share (or poison) each other's cached metadata. Name-keyed
    caching could not establish provenance: a listing configured for branch
    ``dev`` happily reused a manifest resolved earlier from ``main``.
    """
    origin, ref, subdirectory, name = _manifest_source_coordinates(entry)
    # json.dumps gives each coordinate an escaped, delimited slot, so a value
    # containing a would-be separator can never make two different coordinate
    # tuples serialize to the same key material.
    material = json.dumps([origin, ref, subdirectory, name])
    digest = sha256(material.encode("utf-8")).hexdigest()[:16]
    return (
        _manifest_cache_dir() / _MANIFEST_SOURCE_SUBDIR / f"{_safe_cache_stem(name)}-{digest}.json"
    )


def _read_manifest_cache(
    entry: dict[str, Any], *, ignore_ttl: bool = False
) -> dict[str, Any] | None:
    """Read cached app.json for a registry entry's exact source coordinates.

    Returns None if missing or stale — and, because the path is derived from
    the entry's full source identity, also None whenever the branch, pinned
    commit, repository, or subdirectory differ from what was cached, so a
    failed fetch can never silently fall back to another source's manifest.
    *ignore_ttl* returns a stale copy too: the listing serves it for a row whose
    fetch has not finished within the listing's budget.
    """
    path = _manifest_cache_path(entry)
    if not path.is_file():
        return None
    try:
        age = time.time() - path.stat().st_mtime
        if age > _MANIFEST_CACHE_TTL and not ignore_ttl:
            return None  # stale
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
        return None


#: Extra age beyond the largest TTL before a cache file is reclaimed. Derived
#: from the expiry backdate slack so a file :func:`_expire_cache_file` just
#: backdated (whose whole point is surviving its expiry) is never GC-eligible
#: in the same breath, whatever value the slack takes.
_MANIFEST_CACHE_GC_GRACE = _CACHE_EXPIRY_BACKDATE_SLACK + 2 * 86400


def _gc_manifest_cache_dir() -> None:
    """Best-effort reclamation of manifest cache files nothing can read anymore.

    Coordinate-keyed cache files are orphaned whenever a row's branch, pin,
    repository, or subdirectory changes: the new coordinates write a NEW file
    and no reader ever derives the old path again. An untrusted index that
    churns its coordinates every refresh would otherwise grow the cache dir
    without bound. Reclaim is age-based and read-invisible: only files older
    than every TTL plus a grace window are removed, and ``_read_manifest_cache``
    already answers ``None`` for anything past ``_MANIFEST_CACHE_TTL`` (the only
    read past the TTL is the store-art prewarm's batch ranking,
    ``_stale_row_art_present``, which never serves the manifest and ranks a row
    whose file is gone as cold, its pre-ranking order), so deleting them changes no
    read result. Only the ``by-source/`` subdirectory is scanned: registry
    index caches live at the cache-dir ROOT, so the boundary between "GC may
    reclaim" and "GC never touches" is structural — an index cannot spell a
    directory into an app name, where a name-prefix convention (skip
    ``_registry_*``) would be imitable and hand a hostile index files the
    sweep never reclaims. Runs on the write path because writes are the only
    way the directory grows, which bounds it by construction.
    """
    cutoff = (
        time.time()
        - max(_MANIFEST_CACHE_TTL, _EXTERNAL_REGISTRY_CACHE_TTL)
        - _MANIFEST_CACHE_GC_GRACE
    )
    try:
        entries = list((_manifest_cache_dir() / _MANIFEST_SOURCE_SUBDIR).iterdir())
    except OSError:
        return
    for path in entries:
        if not path.name.endswith(".json"):
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


#: The blob cache root the owner-tier store-art prewarm fills. Defined HERE and
#: imported by ``store_art`` (which sits ABOVE this module in the facade's layer
#: order, so it may import down into caches without a cycle), because this GC reclaims
#: exactly what that prewarm writes: one derivation, one owner, so the sweep root and
#: the publish root cannot drift. ``store_art`` holds the SAME object by importing it,
#: which the facade's one-namespace rule requires of every module that holds a name.
def _blob_cache_dir() -> Path:
    return config_dir() / "cache" / "blobs"


#: Age beyond which a blob-cache file with no fresh manifest referencing it is
#: reclaimed. A live row's file stays young two ways: the owner-tier prewarm REWRITES
#: every live row's declared art on each fresh index fetch (at most ``_REWARM_AGE`` =
#: ``_MANIFEST_CACHE_TTL`` minus ``_EXTERNAL_REGISTRY_CACHE_TTL`` apart), and the blob
#: proxy's read path TOUCHES a served file's mtime on every serve — so mtime is the
#: later of last-rewrite and last-serve. The cutoff below (largest TTL plus this grace)
#: is comfortably wider than the rewrite interval, so a file still referenced by a fresh
#: manifest is never reclaimed while it is being kept warm, and an index-tier blob the
#: prewarm never rewrites also survives for as long as it is still being served; only a
#: file that is neither rewritten by an index-driven ``branch``/``gitUrl`` change or a
#: delisted row NOR served — whose new coordinates write a DIFFERENT
#: ``<repo_key>/<branch>/<path>`` and whose old bytes no reader ever derives again —
#: ages past it.
_BLOB_CACHE_GC_GRACE = _MANIFEST_CACHE_GC_GRACE


#: Directory entries one :func:`_gc_blob_cache_dir` call will examine before it stops
#: and leaves the rest to the next call. Every entry the streamed walk looks at —
#: directory or file — debits this budget BEFORE the entry is dispatched on type, so a
#: single directory with more children than the budget is never fully listed. The sweep
#: runs inline on the manifest-cache write path (a listing/refresh already doing IO), so
#: it is bounded per call rather than walking an arbitrarily large tree in one pass; a
#: tree bigger than this drains over successive writes, each of which is frequent enough
#: on an active gateway.
_BLOB_CACHE_GC_MAX_ENTRIES = 4096

#: How deep below ``cache/blobs`` the sweep descends before it leaves a subtree alone
#: (logged once). The prewarm writes each asset at ``<repo_key>/<branch>/<declared
#: path...>/<file>``, so a legitimate tree is only as deep as an asset path plus the two
#: key/branch levels; a store card's art lives a handful of directories down. Sixteen is
#: far above any real layout while bounding recursion so an agent-writable tree cannot be
#: nested arbitrarily deep to drive the sweep into unbounded recursion. A chain deeper
#: than this is left in place for a later sweep rather than descended, the same
#: leave-it-for-next-time discipline as the entry budget.
_BLOB_CACHE_GC_MAX_DEPTH = 16


#: Process-once guard for the depth-ceiling notice. A set mutated in place, not a
#: rebound flag: the facade's one namespace forbids a module-level ``global`` rebind,
#: and the sweep runs on every manifest-cache write, so a plain per-call
#: ``logger.warning`` would spam. Emptied only by process restart.
_BLOB_CACHE_GC_DEPTH_LOGGED: set[bool] = set()


def _log_blob_gc_depth_ceiling() -> None:
    """Warn once per process that a blob-cache subtree is deeper than the sweep walks."""
    if True in _BLOB_CACHE_GC_DEPTH_LOGGED:
        return
    _BLOB_CACHE_GC_DEPTH_LOGGED.add(True)
    logger.warning(
        "A blob-cache subtree is nested deeper than %d directories; the reclaim sweep "
        "leaves it alone rather than recursing without bound.",
        _BLOB_CACHE_GC_MAX_DEPTH,
    )


def _gc_blob_cache_dir() -> None:
    """Best-effort age-based reclamation of orphaned blob-cache files.

    The owner-tier store-art prewarm writes each declared asset of every owner-tier
    row to ``cache/blobs/<repo_key>/<branch>/<path>`` on each fresh fetch. Nothing
    else reclaims that tree: an index-driven ``branch``/``gitUrl`` change or a
    delisted row writes the asset under a NEW ``<repo_key>/<branch>`` and no reader
    ever derives the old path again, so without this the old bytes (up to
    ``_ART_MAX_BYTES`` per asset) live forever.

    Reclaim is age-based. The prewarm re-publishes a live row's assets on every fresh
    index fetch, and the blob proxy's read path touches a served file's mtime, so a
    file stays young by being REWRITTEN or by being SERVED — mtime is the later of the
    two, and only a file that is neither ages out. Only regular files older than every
    TTL plus ``_BLOB_CACHE_GC_GRACE`` (wider than the rewrite interval) are removed,
    then empty directories are pruned bottom-up.

    The walk pins every component against a symlink swap rather than resolving it: the
    blob cache root and the tree it grows are agent-writable, so ``cache/blobs`` (or
    any component beneath it) can be replaced with a symlink to an outside directory
    between the check and the ``unlink``. A by-path ``resolve``/``os.walk`` would then
    delete regular files in the link target. The root chain is opened through
    :func:`pinned_fs.open_pinned_descendant_dir`, which on a platform that can pin
    yields the pinned ``cache/blobs`` descriptor after refusing a link at ``config_dir``,
    ``cache`` or ``blobs`` (a linked or reparse-point ROOT is refused, so a swapped
    ``cache/blobs`` is never entered and nothing in the link target is touched), and on
    a platform that cannot pin ``lstat``-refuses a link at every one of those
    components and yields ``None`` for the by-name sweep. From there each subdirectory
    is opened ``O_NOFOLLOW`` relative to its parent fd (a link is refused, not
    descended) and every removal is ``dir_fd``-relative so no component is re-resolved
    by name; the by-name fallback ``lstat``-refuses a link at each child.

    Either way the sweep never follows a symlink, never acts outside the pinned root,
    tolerates per-entry ``OSError``, examines at most ``_BLOB_CACHE_GC_MAX_ENTRIES``
    entries in one call (debited BEFORE each entry is dispatched on type, so one
    oversized directory is never fully listed) and descends at most
    ``_BLOB_CACHE_GC_MAX_DEPTH`` directories deep (a deeper chain is left for a later
    sweep, logged once). The remainder is left for later writes, with no drain
    guarantee: a stable live prefix that fills the entry budget on every call can keep
    an expired tail from ever being reached (starvation is possible, not ruled out).
    A missing ``cache/blobs`` is a silent no-op. Runs on that write path — the only way
    the tree grows — which bounds it by construction, the same discipline as
    ``_gc_manifest_cache_dir``.
    """
    cutoff = (
        time.time() - max(_MANIFEST_CACHE_TTL, _EXTERNAL_REGISTRY_CACHE_TTL) - _BLOB_CACHE_GC_GRACE
    )
    # A mutable counter (not a rebound int): the facade's one namespace forbids a
    # ``global``/``nonlocal`` rebind, so the entry budget is carried in a list.
    budget = [_BLOB_CACHE_GC_MAX_ENTRIES]
    try:
        with open_pinned_descendant_dir(
            config_dir(), ("cache", "blobs"), what="blob cache root"
        ) as leaf:
            if leaf is not None:
                _gc_blob_cache_sweep_fd(leaf, cutoff, budget, depth=0)
            else:
                _gc_blob_cache_sweep_lstat(_blob_cache_dir(), cutoff, budget, depth=0)
    except PinnedPathRefusal:
        # A linked/reparse-point/non-directory component on the way to ``cache/blobs``,
        # or a missing root (nothing to sweep): the refusal the one primitive raises
        # for a chain it cannot pin.
        return


def _gc_blob_cache_sweep_fd(dir_fd: int, cutoff: float, budget: list[int], *, depth: int) -> None:
    """Sweep one directory (by fd), descending only into real subdirectories.

    The ``os.scandir`` iterator is consumed lazily and every entry — directory or file
    — debits *budget* BEFORE it is dispatched on type, so a directory with more entries
    than the remaining budget is not fully listed. Files older than *cutoff* are
    unlinked ``dir_fd``-relative; each subdirectory is opened ``O_DIRECTORY|O_NOFOLLOW``
    relative to this fd (a link raises rather than being followed) and swept when
    *depth* is below :data:`_BLOB_CACHE_GC_MAX_DEPTH`, then ``rmdir``-ed if it emptied.
    A subtree at or past that depth is left alone (logged once) rather than recursed.
    """
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
    try:
        it = os.scandir(dir_fd)
    except OSError:
        return
    try:
        for item in it:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            try:
                st = item.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if depth + 1 >= _BLOB_CACHE_GC_MAX_DEPTH:
                    # Deeper than the ceiling: leave it for a later sweep rather than
                    # recursing without bound into an agent-writable tree.
                    _log_blob_gc_depth_ceiling()
                    continue
                try:
                    child_fd = os.open(item.name, dir_flags, dir_fd=dir_fd)
                except OSError:
                    # A symlinked directory (refused by O_NOFOLLOW) or unopenable
                    # child; do not follow or remove it.
                    continue
                try:
                    _gc_blob_cache_sweep_fd(child_fd, cutoff, budget, depth=depth + 1)
                finally:
                    try:
                        os.close(child_fd)
                    except OSError:
                        pass
                # Prune the child if it emptied. rmdir refuses a non-empty dir and
                # never removes a symlink (that would need unlink), so a link left in
                # place is not torn down here.
                try:
                    os.rmdir(item.name, dir_fd=dir_fd)
                except OSError:
                    pass
                continue
            # Only plain files age out; a symlink or other special file is never
            # followed or removed.
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_mtime < cutoff:
                try:
                    os.unlink(item.name, dir_fd=dir_fd)
                except OSError:
                    continue
    finally:
        it.close()


def _gc_blob_cache_sweep_lstat(
    current: Path, cutoff: float, budget: list[int], *, depth: int
) -> None:
    """Windows fallback: sweep one directory by name, ``lstat``-refusing a linked child.

    The root itself was already ``lstat``-refused by ``open_pinned_descendant_dir``'s
    by-name arm. As in the ``dir_fd`` sweep, every entry debits *budget* BEFORE it is
    dispatched on type (streamed via ``os.scandir`` rather than a materialised list),
    and a subtree at or past :data:`_BLOB_CACHE_GC_MAX_DEPTH` is left alone.
    """
    try:
        it = os.scandir(current)
    except OSError:
        return
    try:
        for entry in it:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            child = Path(entry.path)
            try:
                cst = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            reparse_tag: Any = getattr(cst, "st_reparse_tag", 0)
            if stat.S_ISLNK(cst.st_mode) or reparse_tag:
                # Never follow or remove a link/reparse point at any component.
                continue
            if stat.S_ISDIR(cst.st_mode):
                if depth + 1 >= _BLOB_CACHE_GC_MAX_DEPTH:
                    _log_blob_gc_depth_ceiling()
                    continue
                _gc_blob_cache_sweep_lstat(child, cutoff, budget, depth=depth + 1)
                try:
                    child.rmdir()
                except OSError:
                    pass
                continue
            if not stat.S_ISREG(cst.st_mode):
                continue
            if cst.st_mtime < cutoff:
                try:
                    child.unlink()
                except OSError:
                    continue
    finally:
        it.close()


def _write_manifest_cache(entry: dict[str, Any], data: dict[str, Any]) -> bool:
    """Write app.json to the manifest cache (atomic), keyed on source identity.

    Returns whether the manifest was persisted. A caller that publishes derived
    artefacts (the store-art prewarm) checks this first: art must never land for a
    manifest that is not on disk, or the row would read warm with a bare listing.
    """
    path = _manifest_cache_path(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = True
    try:
        atomic_write(
            path,
            json.dumps(data, indent=2) + "\n",
        )
    except OSError as exc:
        written = False
        logger.warning("Failed to cache manifest for %s: %s", entry.get("name", ""), exc)
    _gc_manifest_cache_dir()
    _gc_blob_cache_dir()
    return written


def _manifest_negative_cache_path(entry: dict[str, Any]) -> Path:
    """Negative-cache marker for *entry*, keyed on the SAME source coordinates.

    Derived from :func:`_manifest_cache_path`, so the marker shares the success
    cache's identity exactly (normalized credential-free origin, effective
    branch/pinned commit, repository subdirectory, app name): a row configured
    for another branch, repository or subdirectory never reads another row's
    marker. The ``.miss`` infix keeps the marker and a manifest for the same
    coordinates in separate files, and the ``.json`` suffix inside
    ``by-source/`` keeps it in :func:`_gc_manifest_cache_dir`'s sweep and in
    reach of :func:`_expire_cache_file`.
    """
    success_path = _manifest_cache_path(entry)
    return success_path.with_name(success_path.name[: -len(".json")] + ".miss.json")


def _installed_manifest_cache_path(entry: dict[str, Any]) -> Path:
    """Cache of the INSTALLED checkout's app.json for *entry*, beside the source's.

    Same source identity as :func:`_manifest_cache_path`, with an ``.installed``
    infix: the listing reads an installed app's display info from its own
    checkout, which names the installed version, and that answer must not sit
    in the source's cache file, which the listing's ``version``, the update
    status and the store-art prewarm's warm check all read as what the source
    publishes. The ``.json`` suffix keeps it in the GC sweep and in reach of
    :func:`_expire_cache_file`.
    """
    success_path = _manifest_cache_path(entry)
    return success_path.with_name(success_path.name[: -len(".json")] + ".installed.json")


def _read_installed_manifest_cache(
    entry: dict[str, Any], *, ignore_ttl: bool = False
) -> dict[str, Any] | None:
    """The cached installed-checkout app.json for *entry*, or None if missing or stale.

    *ignore_ttl* returns a stale copy too, as ``_read_manifest_cache`` does.
    """
    path = _installed_manifest_cache_path(entry)
    try:
        if time.time() - path.stat().st_mtime > _MANIFEST_CACHE_TTL and not ignore_ttl:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _write_installed_manifest_cache(entry: dict[str, Any], data: dict[str, Any]) -> None:
    """Cache the installed checkout's app.json for *entry* (best-effort)."""
    path = _installed_manifest_cache_path(entry)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(data, indent=2) + "\n")
    except OSError as exc:
        logger.warning("Failed to cache installed manifest for %s: %s", entry.get("name", ""), exc)
    _gc_manifest_cache_dir()


def _read_manifest_negative_cache(entry: dict[str, Any]) -> bool:
    """Whether a fresh failure marker exists for *entry*'s source coordinates.

    The marker carries no payload; its age is its mtime. A missing, expired or
    unreadable marker answers ``False``, so the caller fetches as if no
    negative cache existed.
    """
    try:
        age = time.time() - _manifest_negative_cache_path(entry).stat().st_mtime
    except OSError:
        return False
    return age <= _MANIFEST_NEGATIVE_CACHE_TTL


def _write_manifest_negative_cache(entry: dict[str, Any]) -> None:
    """Record that *entry*'s listing-time manifest fetch failed (best-effort).

    A write failure only means the next listing fetches again.
    """
    path = _manifest_negative_cache_path(entry)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, "")
    except OSError as exc:
        logger.warning(
            "Failed to write negative manifest cache for %s: %s",
            entry.get("name", ""),
            exc,
        )
    _gc_manifest_cache_dir()


# Past this age the marker reads as absent: each budget cancel renews it, so a row no
# budget has cancelled for a day ranks as cold or stale again, in index order.
_PREWARM_BUDGET_MARK_TTL = 24 * 60 * 60


def _prewarm_budget_mark_path(entry: dict[str, Any]) -> Path:
    """Marker that the store-art prewarm's batch budget cancelled *entry*'s clone.

    Same source identity as :func:`_manifest_cache_path`, with a
    ``.budget-cancelled`` infix; the ``.json`` suffix inside ``by-source/``
    keeps it in :func:`_gc_manifest_cache_dir`'s sweep.
    """
    success_path = _manifest_cache_path(entry)
    return success_path.with_name(success_path.name[: -len(".json")] + ".budget-cancelled.json")


def _read_prewarm_budget_mark(entry: dict[str, Any]) -> float | None:
    """When the budget last cancelled *entry*, or None if unmarked, expired or unreadable.

    The marker carries no payload; its age is its mtime.
    """
    try:
        marked_at = _prewarm_budget_mark_path(entry).stat().st_mtime
    except OSError:
        return None
    return marked_at if time.time() - marked_at <= _PREWARM_BUDGET_MARK_TTL else None


def _write_prewarm_budget_mark(entry: dict[str, Any]) -> None:
    """Mark *entry* as budget-cancelled (best-effort); a rewrite refreshes the mtime."""
    path = _prewarm_budget_mark_path(entry)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, "")
    except OSError as exc:
        logger.debug("Failed to write prewarm budget mark for %s: %s", entry.get("name", ""), exc)


def _clear_prewarm_budget_mark(entry: dict[str, Any]) -> None:
    """Drop *entry*'s prewarm budget mark (best-effort)."""
    try:
        _prewarm_budget_mark_path(entry).unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("Failed to clear prewarm budget mark for %s: %s", entry.get("name", ""), exc)


_EXTERNAL_REGISTRY_CACHE_TTL = 60 * 60


def _credential_free_external_registry_value(value: Any) -> Any:
    """Recursively sanitize URI-shaped strings before a row is retained."""
    if isinstance(value, str):
        candidate = value.strip()
        if "://" in candidate:
            return _strip_git_target_userinfo(candidate)
        return value
    if isinstance(value, list):
        return [_credential_free_external_registry_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _credential_free_external_registry_value(item) for key, item in value.items()}
    return value


def _credential_free_external_registry_entries(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [_credential_free_external_registry_value(entry) for entry in entries]


def _external_registry_cache_identity(reg: Any) -> str:
    """Stable cache identity for one configured registry source.

    A display name is not provenance: operators may repoint the same name to a
    different repository or branch. Include the normalized credential-free
    source coordinates so stale-fallback readers cannot answer from the old
    source after that change.

    ``branch`` is read defensively: registry objects reaching this helper are
    duck-typed and may not carry the attribute at all. An absent branch, a
    ``None`` branch, and an empty-string branch all mean "the source's default
    branch" and share one identity component (the empty string), which can
    never collide with a real branch because a configured branch is always a
    non-empty string.
    """
    name = _public_registry_name(reg)
    repo = _normalize_git_target(reg.repo)
    branch = str(getattr(reg, "branch", "") or "")
    return f"{name}|{repo}|{branch}"


def _external_registry_cache_path_for_identity(name: str, *, slug_cap: int | None = None) -> Path:

    # Pure-safe names map to the historical byte-identical path (no hash
    # suffix). A coordinate identity from _external_registry_cache_identity
    # always contains "|", so live index caches always take the slug+digest
    # form; the byte-identical branch remains load-bearing for LEGACY path
    # computation (_legacy_external_registry_cache_path and the name-keyed
    # cleanup need to derive exactly the file an older release wrote). Names
    # carrying disallowed characters are slugified AND disambiguated with a
    # stable hash of the ORIGINAL name.
    #
    # ``slug_cap`` bounds the human-readable prefix for CURRENT identity
    # paths. An URL-derived name repeats much of the repo URL, and an
    # over-long path makes every cache write fail, silently disabling the
    # stale-fallback and the failed-fetch marker. The budget is the whole
    # path, not the name: Windows with long paths off allows 259 characters.
    # Under the default data home (the user's profile folder, then
    # ``.kiro\crew``), everything but the slug in the marker path takes 128
    # characters plus the user name: the drive and profile folder, the data
    # home, ``\cache\app-manifests\_registry_``, the digest and
    # ``.failed.json``. An 80-character slug keeps the index and the marker
    # path within 259 for a user name of up to 51 characters, and the file
    # name well under the 255-byte name limit. A capped prefix uses the FULL
    # SHA-256 digest so truncation cannot reduce collision resistance. The
    # DEFAULT is uncapped and keeps the historical eight-hex digest: that is
    # the byte-identical derivation every previous release used, and legacy
    # cleanup must keep deriving exactly those paths — changing its digest or
    # capping its slug would miss an existing legacy artifact.
    if re.match(r"^[A-Za-z0-9_\-]+$", name):
        safe = name
    else:
        slug = re.sub(r"[^A-Za-z0-9_\-]+", "-", name).strip("-") or "registry"
        full_digest = sha256(name.encode("utf-8")).hexdigest()
        if slug_cap is not None:
            slug = slug[:slug_cap].strip("-") or "registry"
            digest = full_digest
        else:
            digest = full_digest[:8]
        safe = f"{slug}-{digest}"
    return _manifest_cache_dir() / f"_registry_{safe}.json"


def _external_registry_cache_path(name: str) -> Path:
    safe_name = _credential_free_external_registry_value(name)
    return _external_registry_cache_path_for_identity(safe_name, slug_cap=80)


def _legacy_external_registry_cache_path(name: str) -> Path:
    """The pre-hardening path, used only to remove an exact legacy artifact."""
    return _external_registry_cache_path_for_identity(name)


def _remove_legacy_credential_registry_cache(name: str) -> None:
    """Best-effort removal of a cache whose old filename exposed URL userinfo."""
    legacy_path = _legacy_external_registry_cache_path(name)
    safe_path = _external_registry_cache_path(name)
    if legacy_path == safe_path:
        return
    try:
        legacy_path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Failed to remove a legacy credential-bearing registry cache")


def _remove_legacy_name_keyed_registry_cache(reg: Any) -> None:
    """Best-effort removal of caches written under the pre-identity key.

    Before the cache identity included source coordinates, the index cache
    was keyed on ``reg.name or reg.repo`` alone. No reader derives that path
    any more, so the file is reclaimed here rather than left behind — in BOTH
    filename forms: the sanitized one a recent release wrote, and the raw one
    an older release wrote, whose filename can embed URL userinfo when the
    display name is a credential-bearing URL. Runs before the fetch so the
    credential-bearing artifact is removed even when the registry is
    unreachable. Both derivations are deliberately UNCAPPED
    (``slug_cap=None``): previous releases wrote uncapped slugs, and a capped
    derivation would miss any legacy file whose slug ran past the cap.
    """
    legacy_name = str(getattr(reg, "name", "") or "") or reg.repo
    current_path = _external_registry_cache_path(_external_registry_cache_identity(reg))
    for legacy_path in (
        _external_registry_cache_path_for_identity(
            _credential_free_external_registry_value(legacy_name)
        ),
        _legacy_external_registry_cache_path(legacy_name),
    ):
        if legacy_path == current_path:
            continue
        try:
            legacy_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Failed to remove a legacy name-keyed registry cache")


def _read_external_registry_cache(
    name: str,
    *,
    ignore_ttl: bool = False,
) -> list[dict[str, Any]] | None:
    """Read cached external registry entries. Returns None if missing or stale.

    When *ignore_ttl* is True, returns data regardless of age — used by
    synchronous callers that cannot refresh the cache themselves.
    """
    _remove_legacy_credential_registry_cache(name)
    path = _external_registry_cache_path(name)
    if not path.is_file():
        return None
    try:
        original_stat = path.stat()
        is_stale = time.time() - original_stat.st_mtime > _EXTERNAL_REGISTRY_CACHE_TTL
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return None
        sanitized_data = _credential_free_external_registry_value(data)
        if sanitized_data != data:
            # Named registries keep the same cache path across this migration.
            # Rewrite their legacy payload in place so the secret is not merely
            # hidden from this read while remaining durable on disk. Preserve
            # the original timestamps so cleaning an expired cache cannot make
            # it appear fresh and bypass the TTL-driven network refresh.
            try:
                atomic_write(path, json.dumps(sanitized_data, indent=2) + "\n")
                os.utime(
                    path,
                    ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
                )
            except OSError:
                # If migration cannot be completed, remove the old artifact
                # rather than leave credential-bearing JSON durable on disk.
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Failed to remove a credential-bearing legacy registry cache")
        data = sanitized_data
        if is_stale and not ignore_ttl:
            return None
        # Path-safety gate on EVERY cache read, stale-fallback reads included: the
        # name and subdirectory gates live in the facade (see
        # ``registry._admit_cached_index_entries``), reached at call time.
        return _facade()._admit_cached_index_entries(data)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
        return None


def _write_external_registry_cache(name: str, entries: list[dict[str, Any]]) -> None:
    """Write external registry entries to cache."""
    _remove_legacy_credential_registry_cache(name)
    _manifest_cache_dir().mkdir(parents=True, exist_ok=True)
    try:
        atomic_write(
            _external_registry_cache_path(name),
            json.dumps(_credential_free_external_registry_entries(entries), indent=2) + "\n",
        )
    except OSError:
        logger.warning("Failed to cache external registry")


#: How long a listing holds back from fetching a registry index again after that
#: fetch failed. In that window the listing serves the stale index cache, or no
#: rows when there is none, instead of a new clone. An unreachable host otherwise
#: costs every listing past ``_EXTERNAL_REGISTRY_CACHE_TTL`` one more clone that
#: fails: about 1.2 s for a forge that refuses the ssh sign-in. Refresh calls the
#: fetch directly and does not read the marker, so the user can retry at once.
_EXTERNAL_REGISTRY_FAILURE_TTL = 10 * 60

#: How far in the future a failed-fetch marker's mtime may sit and still count.
#: The writer stamps the marker with its own ``time.time()``, so the reader
#: compares one clock with itself. What can still put the stamp ahead is the
#: filesystem rounding it up (FAT keeps two-second mtimes) or a clock stepped back
#: between the write and the read. Anything further ahead is not a marker this
#: code wrote, so it reads as absent.
_EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK = 60  # seconds


def _external_registry_failure_path(name: str) -> Path:
    """The failed-fetch marker beside the index cache for identity *name*.

    The cache filename stem allows only ``[A-Za-z0-9_-]``, so no identity's
    cache can be named like another identity's ``.failed.json`` marker.
    """
    cache_path = _external_registry_cache_path(name)
    return cache_path.with_name(cache_path.name[: -len(".json")] + ".failed.json")


def _read_external_registry_failure(name: str) -> bool:
    """Whether the latest index fetch for identity *name* failed in the window.

    The marker's age is its mtime. A missing or unreadable marker, one older than
    the window, and one dated more than ``_EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK``
    in the future all answer ``False``, so a planted marker can hold a fetch back
    for one window plus that slack at most.
    """
    try:
        age = time.time() - _external_registry_failure_path(name).stat().st_mtime
    except OSError:
        return False
    return -_EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK <= age <= _EXTERNAL_REGISTRY_FAILURE_TTL


#: The most a failed-fetch marker is read: its payload is one short cause.
_EXTERNAL_REGISTRY_FAILURE_MAX_BYTES = 256


def _read_external_registry_failure_cause(name: str) -> str | None:
    """Why the latest index fetch for identity *name* failed, or ``None`` when it did not.

    Read whatever the marker's age, unlike the listing's window: the marker
    stands from a failed fetch until a successful one removes it, so an old one
    still says the latest fetch failed. A marker dated more than
    ``_EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK`` in the future, a link and anything
    but a regular file read as absent. The cache directory is open to the agent,
    so the open never follows a link nor waits on a FIFO and the read is bounded.
    A cause outside ``_REGISTRY_FETCH_CAUSES``, including one that is not a
    string, an oversized marker and an empty one read as ``other``.
    """
    try:
        fd = platform_compat.open_file_no_reparse(
            _external_registry_failure_path(name), nonblocking=True, links_only=True
        )
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        raw = b""
        if info.st_size <= _EXTERNAL_REGISTRY_FAILURE_MAX_BYTES:
            raw = os.read(fd, _EXTERNAL_REGISTRY_FAILURE_MAX_BYTES)
    except OSError:
        return None
    finally:
        os.close(fd)
    if info.st_mtime - time.time() > _EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK:
        return None
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        payload = None
    cause = payload.get("cause") if isinstance(payload, dict) else None
    # A string first: a list or a dict is unhashable, and a set lookup raises on it.
    if isinstance(cause, str) and cause in _REGISTRY_FETCH_CAUSES:
        return cause
    return _FETCH_CAUSE_OTHER


def _external_registry_fetch_status(reg: Any) -> dict[str, Any] | None:
    """Why *reg*'s latest index fetch failed, as the dashboard shows it, or ``None``.

    ``{"ok": False, "cause", "host", "cached"}`` (plus ``repo``, ``owner/repo``, for a
    ``gh_*`` cause) while the registry's failed-fetch
    marker stands (see :func:`_read_external_registry_failure_cause`). ``cached``
    says whether the index cache of an earlier successful fetch still reads as
    one, through the same reader the listing serves its rows from: a cache file
    that does not parse as a list adds no rows, so it reads as not cached. ``host``
    is the configured URL's host and is left out when it has none. Blocking: reads
    the marker and the cache.
    """
    identity = _external_registry_cache_identity(reg)
    cause = _read_external_registry_failure_cause(identity)
    if cause is None:
        return None
    status: dict[str, Any] = {
        "ok": False,
        "cause": cause,
        "cached": _read_external_registry_cache(identity, ignore_ttl=True) is not None,
    }
    host = _git_url_host(reg.repo)
    if host:
        status["host"] = host
    if cause in _GH_FETCH_CAUSES:
        # The sentence for a gh cause names the repository the sign-in must read.
        github_repo = _github_https_repo(reg.repo)
        if github_repo:
            status["repo"] = github_repo
    return status


def _write_external_registry_failure(name: str, cause: str = _FETCH_CAUSE_OTHER) -> None:
    """Record that the index fetch for identity *name* failed, and why (best-effort).

    The marker holds ``{"cause": ...}``, one of ``_REGISTRY_FETCH_CAUSES``, so a
    listing the marker holds back, and a restarted gateway, can still say why.
    Its mtime is set to this process's ``time.time()`` at the failure, not left
    to the filesystem: the filesystem's stamp comes from another clock (a coarser
    one on Windows, the file server's on a network data home), and the reader
    measures the marker's age with ``time.time()``. A write failure only means
    the next listing fetches again.
    """
    path = _external_registry_failure_path(name)
    failed_at = time.time()
    if cause not in _REGISTRY_FETCH_CAUSES:
        cause = _FETCH_CAUSE_OTHER
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps({"cause": cause}) + "\n")
        # A link planted at the name after the write must not have its TARGET's
        # time changed. Windows has no ``follow_symlinks=False`` for ``utime``.
        if os.utime in os.supports_follow_symlinks:
            os.utime(path, (failed_at, failed_at), follow_symlinks=False)
        else:
            os.utime(path, (failed_at, failed_at))
    except OSError:
        logger.warning("Failed to record an external registry fetch failure")


def _clear_external_registry_failure(name: str) -> None:
    """Drop the failed-fetch marker for identity *name* after a fetch succeeds."""
    try:
        _external_registry_failure_path(name).unlink(missing_ok=True)
    except OSError:
        logger.warning("Failed to clear an external registry fetch failure")


def _expire_cache_file(path: Path) -> None:
    """Backdate a cache file's mtime so it reads as stale (best-effort).

    Preferred over unlinking: a subsequent read treats the file as expired and
    refetches, but the data survives on disk as a stale-fallback if that
    refetch fails — so a refresh during a forge/network blip degrades to
    "slightly stale" instead of "apps vanished". Missing file is a no-op.

    Defense-in-depth: the resolved path must stay inside the manifest cache
    dir; anything else (a traversal-derived path) is ignored rather than
    touched. In practice ``_manifest_cache_path`` already sanitizes names, so
    this only guards against future callers.
    """
    try:
        cache_dir = _manifest_cache_dir().resolve()
        resolved = path.resolve()
        if cache_dir not in resolved.parents:
            logger.warning("Refusing to expire cache file outside cache dir: %s", path)
            return
        past = (
            time.time()
            - max(_MANIFEST_CACHE_TTL, _EXTERNAL_REGISTRY_CACHE_TTL)
            - _CACHE_EXPIRY_BACKDATE_SLACK
        )
        os.utime(resolved, (past, past))
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.debug("Failed to expire cache file %s: %s", path, exc)
