"""Which ``SKILL.md`` files exist for a root set, served without a walk on the caller's thread.

Three tiers answer ``SkillsLoader._iter``: the in-memory list, the same list
past its TTL with a re-walk queued, and the stored snapshot in the search index.
One daemon ``skill-catalog-refresh`` worker walks scopes serially; a generation
counter and the index epoch stop a walk that started before an invalidation from
publishing over it. Rows read back from the agent-writable index are admitted
here before they are served. The module also enumerates the configured roots in
precedence order, filters disabled apps' skills and released former built-ins'
packaged copies by owning app, expands an agent's ``skill://`` mapping into its
available entries through the same provider-root fence, and looks an enumerated
name up.

The tree walk itself (``skills_discovery._iter_skill_files``) and the trust verdict
that selects a scope (``skills_body_reads``) live outside this package. All state is the loader's; the structures a
background build publishes into are guarded by ``loader._catalog_lock``, except the
walk loaders of one root set share (``shared_walk``).
"""

from __future__ import annotations

import fnmatch
import functools
import glob as glob_module
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew.skill_runtime import scoped_memo, shared_walk, walked_origins

if TYPE_CHECKING:
    from kiro_crew.skill_search_index import SkillSearchIndex
    from kiro_crew.skills import SkillsLoader, _ScopedSkillEntry

logger = logging.getLogger("kiro_crew.skills")


def _disabled_app_names() -> frozenset[str]:
    """Installed apps that are currently DISABLED.

    Keeps a disabled app's bundled skills out of trigger matching.
    ``bridges`` registers each app skill under ``skills/<app>/<skill>`` (plus a
    flat link), so the first path segment names the owning app.

    Read once per matching pass rather than per skill: this runs on every
    message, and ``is_app_enabled`` reads a JSON file per call. Only each
    installed record is read, as ``list_apps`` reads it (the owner's disable
    applies, a damaged record is left out), and no ``app.json``. Failures return
    an EMPTY set on purpose — the gate then hides nothing, which keeps a
    transient read error from silently stripping an enabled app's skills.
    Deferred import: ``apps.manager`` is a higher layer than this module.
    """
    try:
        from kiro_crew.apps.manager import (
            InstalledRecordShapeError,
            _read_installed,
            _recorded_app_names,
            apps_dir,
        )

        disabled: set[str] = set()
        for name in _recorded_app_names(apps_dir()):
            try:
                meta = _read_installed(name, check_consent=False)
            except InstalledRecordShapeError:
                continue
            if meta is not None and meta.name and not meta.enabled:
                disabled.add(meta.name)
        return frozenset(disabled)
    except Exception:
        logger.debug("skills: could not read app enablement", exc_info=True)
        return frozenset()


def _released_app_names() -> frozenset[str]:
    """Former built-ins whose wheel copy is released (``builtin_adoption.builtin_released``).

    A packaged skill naming such an app in its ``app:`` frontmatter is the core's
    copy of a skill the adopted app now ships from its own repository, so the
    catalog withholds that copy (:func:`_hidden_by_app`). A failure returns an
    EMPTY set, for the same reason as :func:`_disabled_app_names`. Deferred
    import: ``apps`` is a higher layer than this module.
    """
    try:
        from kiro_crew.apps.builtin_adoption import released_builtin_names

        return released_builtin_names()
    except Exception:
        logger.debug("skills: could not read built-in adoption state", exc_info=True)
        return frozenset()


@functools.lru_cache(maxsize=None)
def _packaged_app_claims(packaged_root: str) -> dict[str, str]:
    """``{key: app}`` for each skill under *packaged_root* naming an app in its ``app:`` line.

    *packaged_root* is ``builtin_skills/``, whose copies the builtin sync installs
    under the same key. Cached for the process lifetime, keyed by the root: the
    installed package tree is immutable while running.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.skills_builtin_provenance import _packaged_skill_app

    try:
        claims = {
            key: _packaged_skill_app(path)
            for key, path in sk._iter_skill_files(Path(packaged_root))
        }
    except Exception:
        logger.debug("skills: could not read packaged skills' apps", exc_info=True)
        return {}
    return {key: app for key, app in claims.items() if app}


@functools.lru_cache(maxsize=None)
def _builtin_dir_app_name(pkg_dir: str) -> str | None:
    """The manifest name of the builtin app shipped in *pkg_dir*, or ``None``.

    A shipped builtin's package directory is named for its Python package
    (``my_app``) while the app registry keys on the manifest name
    (``my-app``), so the mapping must come from the manifest itself —
    the same source ``apps.discovery`` registers builtins from. Cached for the
    process lifetime: the installed package tree is immutable while running,
    and this is consulted from the per-message trigger-matching pass.
    """
    try:
        with open(os.path.join(pkg_dir, "app.json"), encoding="utf-8") as fh:
            name = json.load(fh).get("name")
        return name if isinstance(name, str) and name else None
    except Exception:
        return None


_GLOB_CHARS = "*?["
#: Catalog lists (one per scope) whose disabled-app filtering ``_iter_visible`` keeps,
#: and the most ``_scoped_entries`` keeps its per-list memo for.
_VISIBLE_MEMO_MAX = 16
#: Catalog rows each of those memos may hold in total; a single larger catalog is
#: filtered per read, uncached, and never truncated.
_VISIBLE_MEMO_MAX_ROWS = 32_768


def _literal_split(pattern: str) -> tuple[tuple[str, ...], int]:
    """*pattern*'s path parts and how many lead it before the first wildcard."""
    parts = Path(pattern).parts
    literal = 0
    while literal < len(parts) and not any(char in parts[literal] for char in _GLOB_CHARS):
        literal += 1
    return parts, literal


def _canonical_prefix(pattern: str, project_dir: str | Path | None = None) -> str | None:
    """The literal (wildcard-free) prefix of *pattern* resolved through symlinks.

    ``skills.extra_paths`` and edition roots are stored resolved, but
    ``expand_skill_uri`` expands ``~`` from ``$HOME`` as spelled, so a
    symlinked home names the same file through two paths.

    The prefix is resolved through ``validate_file_path``, which applies the
    Windows UNC gate before any resolution and refuses sensitive paths: a
    mapping glob comes from an agent spec, possibly a project's, so resolving
    it directly could open an SMB connection to a host the spec names. It asks
    the canonical gate, so a bulk caller off the event loop is answered inline
    rather than with one ``mc-pathres`` round trip per glob. A
    prefix inside *project_dir* is never resolved, because project paths are
    walked by descriptor and not canonicalized before consent. Returns None
    for a refused, project-local or wildcard-first pattern.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    parts, literal = _literal_split(pattern)
    if literal == 0:
        return None
    literal_prefix = str(Path(*parts[:literal]))
    try:
        if project_dir and sk._within_any(
            os.path.abspath(literal_prefix), (os.path.abspath(project_dir),)
        ):
            return None
        return sk.validate_file_path(literal_prefix, canonical_gate=True)
    except (OSError, ValueError):
        return None


def _project_prefix(pattern: str, project_dir: str | Path | None, project_key: str) -> str | None:
    """*pattern*'s literal prefix respelled under the trusted *project_key*.

    A workspace-relative mapping expands against *project_dir* as spelled,
    while the project tier is enumerated under its canonical trust key, so a
    project reached through a symlink names the same row through two paths.
    The swap is lexical: *project_key* is already the resolved form of
    *project_dir* and is set only once the project is trusted, so no project
    path is resolved here. Returns None outside a trusted project.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if not project_dir or not project_key:
        return None
    parts, literal = _literal_split(pattern)
    if literal == 0:
        return None
    literal_prefix = os.path.abspath(str(Path(*parts[:literal])))
    spelled = os.path.abspath(project_dir)
    if not sk._within_any(literal_prefix, (spelled,)):
        return None
    return os.path.normpath(os.path.join(project_key, os.path.relpath(literal_prefix, spelled)))


def _glob_with_prefix(pattern: str, head: str | None) -> str:
    """*pattern* with its literal prefix replaced by the resolved *head*.

    Only the literal prefix changes; the wildcard tail is kept as written so
    it still matches every entry it did before. *head* is glob-escaped, so a
    link target whose name holds ``*``, ``?`` or ``[`` matches only itself.
    A None *head* leaves *pattern* as written.
    """
    if head is None:
        return pattern
    parts, literal = _literal_split(pattern)
    return str(Path(glob_module.escape(head), *parts[literal:]))


def _canonical_glob(pattern: str, project_dir: str | Path | None = None) -> str:
    """*pattern* with its literal prefix resolved by :func:`_canonical_prefix`."""
    return _glob_with_prefix(pattern, _canonical_prefix(pattern, project_dir))


def _spelled_canonically(
    pattern: str,
    project_dir: str | Path | None,
    *,
    realpath: Callable[[str], str] | None = None,
) -> bool:
    """True when *pattern*'s literal prefix already resolves to itself (POSIX only).

    :func:`_canonical_glob` then returns *pattern* whether the sensitive-path gate
    admits the prefix or refuses it, so the gate can be skipped without changing
    the result. The ``realpath`` here is the one
    ``validate_file_path`` runs on the same thread. Windows, and any UNC-shaped
    prefix, always take the gate: ``realpath`` on a UNC prefix is the SMB probe the
    gate screens first. A project-local prefix is never resolved, as in
    :func:`_canonical_prefix`. Nothing is stored, so a prefix that later becomes
    a link is caught on the next call. A caller asking for many globs hands in its
    own *realpath*, which reads each shared folder once.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if os.name == "nt":
        return False
    parts, literal = _literal_split(pattern)
    if literal == 0:
        return False
    prefix = str(Path(*parts[:literal]))
    if sk.hooks_module.is_unc_shape(prefix):
        return False
    try:
        if project_dir and sk._within_any(os.path.abspath(prefix), (os.path.abspath(project_dir),)):
            return False
        real = (realpath or os.path.realpath)(os.path.expanduser(prefix))
        return _glob_with_prefix(pattern, real) == pattern
    except (OSError, ValueError):
        return False


def _canonical_spelling(pattern: str, project_dir: str | Path | None) -> str:
    """*pattern*'s canonical spelling: *pattern* itself when already canonical."""
    if _spelled_canonically(pattern, project_dir):
        return pattern
    return _canonical_glob(pattern, project_dir)


def _with_canonical_globs(
    globs: list[str],
    project_dir: str | Path | None = None,
    cache: dict[tuple[str, str], str] | None = None,
) -> list[str]:
    """*globs* plus each one's canonical spelling, original order first, no duplicates.

    *cache* memoises each glob's canonical spelling across the calls of one
    pass. The dashboard annotation calls this once per agent, and many agents
    name the same skill path, so a shared memo resolves each DISTINCT glob once
    (one ``realpath`` and at most one sensitive-path check) instead of once per
    mention. The spelling depends only on ``(glob, project_dir)`` and
    the filesystem at that moment, so the memo is a single pass's scratch
    space; omit it for a one-off call.
    """
    out = list(globs)
    scope = str(project_dir) if project_dir is not None else ""
    for glob in globs:
        if cache is None:
            canonical = _canonical_spelling(glob, project_dir)
        else:
            key = (glob, scope)
            hit = cache.get(key)
            if hit is None:
                hit = cache[key] = _canonical_spelling(glob, project_dir)
            canonical = hit
        if canonical not in out:
            out.append(canonical)
    return out


def _matches_any(path: str, globs: list[str], resolved: dict[str, str] | None = None) -> bool:
    """True if *path* matches any fnmatch glob in *globs*.

    Narrows the injected skills block to an agent template's
    ``skill://`` mapping. A symlinked skill dir is tried in resolved form too
    so a mapping written against the link target still matches the catalog's
    listed path. Callers comparing against resolved catalog paths pass the
    globs through :func:`_with_canonical_globs` so a glob spelled through a
    symlink (a symlinked ``$HOME``) matches as well.

    *resolved* memoises each path's resolved form (the path itself when it
    does not resolve) across the calls of one pass, as that function's cache
    does for globs: a caller matching one catalog against many resources
    resolves each path once, not once per resource. Omit it for a one-off call.
    """
    if not path:
        return False
    if any(fnmatch.fnmatch(path, g) for g in globs):
        return True
    real = resolved.get(path) if resolved is not None else None
    if real is None:
        try:
            real = str(Path(path).resolve(strict=True))
        except OSError:
            real = path
        if resolved is not None:
            resolved[path] = real
    return real != path and any(fnmatch.fnmatch(real, g) for g in globs)


def _iter(
    loader: SkillsLoader, project_dir: str | Path | None = None
) -> list[tuple[str, Path, str | None]]:
    """The first row per key of :func:`_iter_rows`: the unscoped catalog."""
    return _first_per_key(_iter_rows(loader, project_dir))


def _first_per_key(
    rows: list[tuple[str, Path, str | None]],
) -> list[tuple[str, Path, str | None]]:
    seen: set[str] = set()
    first: list[tuple[str, Path, str | None]] = []
    for row in rows:
        if row[0] not in seen:
            seen.add(row[0])
            first.append(row)
    return first


def _iter_rows(
    loader: SkillsLoader, project_dir: str | Path | None = None
) -> list[tuple[str, Path, str | None]]:
    """Return all ``(name, skill_file, within)`` triples without walking the tree.

    Rows are in precedence order and a key can repeat: an extra root's copy of
    a key an earlier root holds is kept, so a ``skill://`` mapping can select
    it. :func:`_iter` serves the first row per key to everything else.

    Local skills take precedence over extra paths, and both take precedence
    over a trusted project's own skills. Precedence is why enumeration ORDER is
    part of the answer and not an incidental detail of how it was produced.

    Three tiers, none of which walks on the calling thread:

    1. this loader's in-memory list, while it is inside
       ``_ITER_CACHE_TTL_SECS``;
    2. the same list past that deadline. Expiry SCHEDULES a re-walk; it never
       charges one to the caller that happened to arrive after it;
    3. the stored snapshot for this root set, adopted into tier 1. A restart,
       and every short-lived loader (the unsigned MCP fallback builds one per
       call), lands here rather than walking.

    Only a scope with no snapshot to serve waits, and then for at most
    ``_COLD_CATALOG_WAIT_SECS`` on a background build: a machine's first run,
    one whose index file was deleted, and the post-mutation cold window, where
    an invalidation has dropped the stored rows (or could not, and so stopped
    trusting them) or fenced a read that raced it. Past that the partial answer
    is served with the scope marked incomplete, so a caller can say "still
    discovering" instead of "no skills"; see :meth:`catalog_status`.

    A served list says only which files EXIST. Mapping scope, disabled apps,
    project consent and ``repo_scope`` are all applied live on top of it, and
    every body read re-checks confinement on the descriptor it opened — so no
    snapshot, however stale, can widen what a session reaches.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    key = loader._catalog_scope_key(project_dir)
    now = time.monotonic()
    with loader._catalog_lock:
        cached = loader._iter_cache.get(key)
        stale = cached is not None and now >= cached[0]
        # Captured BEFORE the stored read, the fence `_run_catalog_build` applies
        # to a walk; `_adopt_snapshot` refuses the rows if it has moved.
        generation = loader._catalog_generation
        trusted = _snapshot_trusted_locked(loader)
    if cached is not None:
        if stale:
            loader._request_catalog_refresh(key)
        return cached[1]

    snapshot = loader._load_catalog_snapshot(key) if trusted else None
    if snapshot is not None:
        served = loader._adopt_snapshot(key, snapshot, generation=generation)
        if served is not None:
            return served
        # Fenced: a mutation raced the read (its rows name what it removed, so
        # serving them would hand back a deleted skill), the loader closed, or the
        # epoch is unusable. The cold path below queues the re-walk itself and
        # waits on it (joining the mutation's own, when the scope was cached).
        logger.debug("skill catalog: the stored snapshot of %r was fenced", key or "<global>")

    with loader._catalog_lock:
        already_reported = key in loader._catalog_incomplete
    if already_reported:
        # "Still discovering" has already been delivered for this scope, so
        # charging every later turn the same budget would buy nothing and break
        # the rule that a subsequent turn never waits.
        loader._request_catalog_refresh(key)
        logger.debug("skill catalog: scope %r still building", key or "<global>")
        return []

    # Waiting on the WORKER rather than walking here is what bounds the cost:
    # the walk continues after the budget expires, so the wait buys a complete
    # answer when one is cheap and costs a fixed ceiling when it is not. The
    # loop is what makes the budget the only limit: a build can be FENCED by a
    # mutation that lands while it runs and then publishes nothing, and its
    # replacement is queued behind it — so waking on one build's completion is
    # not the same as the answer being ready.
    deadline = time.monotonic() + sk._COLD_CATALOG_WAIT_SECS
    while True:
        # Load-bearing: a fenced snapshot read lands here for a scope the mutation
        # did not have cached, so nothing else has queued its walk.
        done = loader._request_catalog_refresh(key)
        remaining = deadline - time.monotonic()
        if done is None or remaining <= 0:
            break
        done.wait(timeout=remaining)
        with loader._catalog_lock:
            cached = loader._iter_cache.get(key)
        if cached is not None:
            return cached[1]
    with loader._catalog_lock:
        cached = loader._iter_cache.get(key)
        if cached is not None:
            return cached[1]
        # The build is still running. Serve nothing, but RECORD that this is a
        # partial answer so no caller reports it as a complete "no skills".
        loader._catalog_incomplete.add(key)
    logger.debug("skill catalog: first build of scope %r still running", key or "<global>")
    return []


def _catalog_scope_key(loader: SkillsLoader, project_dir: str | Path | None) -> str:
    """The scope this request reads, as a string the snapshot layer can key on.

    ``_trusted_project_key`` answers ``""`` for "no trusted project", but a
    falsy answer of any shape means the same thing, and the two must not select
    DIFFERENT scopes — one would then be served a snapshot the other built. So
    the coercion happens once, here, rather than at each of the three call
    sites that would otherwise each have to remember it.
    """
    return loader._trusted_project_key(project_dir) or ""


def catalog_status(loader: SkillsLoader, project_dir: str | Path | None = None) -> str:
    """``"complete"`` or ``"building"`` for the scope *project_dir* selects.

    The distinction a caller cannot make from an empty result alone: a machine
    with no skills and a machine whose first discovery pass has not finished
    both enumerate to nothing. Search, list and directory callers use this to
    say which one it is rather than presenting a partial answer as the truth.
    """
    key = loader._catalog_scope_key(project_dir)
    with loader._catalog_lock:
        return "building" if key in loader._catalog_incomplete else "complete"


def _catalog_fingerprint_hint(
    loader: SkillsLoader, project_dir: str | Path | None
) -> dict[str, str]:
    """Stat fingerprints from the walk that produced this scope's list.

    Empty when this process has not walked the scope yet, which simply sends
    ``list_skills`` down its own stat path.
    """
    key = loader._catalog_scope_key(project_dir)
    with loader._catalog_lock:
        return loader._catalog_fingerprints.get(key, {})


def _catalog_scope_id(loader: SkillsLoader, project_key: str) -> str:
    """Stable identity of the ROOT SET a stored snapshot belongs to.

    The project key alone is not enough: two loaders can share it and still
    enumerate different trees (a different skills dir under a test
    ``KIROCREW_HOME``, a different ``skills.extra_paths``). Keying on the roots
    as well is what stops one configuration from being served another's
    snapshot. It is also what makes a revoked project grant unreachable rather
    than merely unused: withdrawing trust turns the project key back into ``""``
    (see ``_trusted_project_key``), which selects a DIFFERENT scope, so the rows
    naming that project's files cannot be read from. Digested rather than
    concatenated so the key stays bounded and holds no path text for an
    unrelated reader of the index file.
    """
    material = "\x00".join(
        [str(loader._dir), *(str(path) for path in loader._extra_paths), project_key]
    )
    return hashlib.sha256(material.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _snapshot_admitted_roots(loader: SkillsLoader) -> tuple[str, ...]:
    """Roots an unconfined row read off disk may legitimately name.

    The walk admits an unconfined path one of two ways: it came out of a walk
    of this loader's own roots, or ``validate_file_path`` resolved it — which
    may land on an app provider's tree, since an app symlinks its skills into
    the skills dir and the resolved target sits outside it by construction. A
    row read back from the index has neither guarantee, so it is held to the
    union of both: this loader's roots plus the same provider roots the mapping
    walker admits. Lexical, so screening a whole snapshot costs no syscalls.

    Memoised per catalog generation and root set, because every unvetted read
    checks against it: resolving each root per read would make a snapshot-served
    listing pay one ``realpath`` per root per row. Every invalidation, a
    root-set change included, moves the generation and so recomputes it.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    memo_key = (loader._catalog_generation, loader._dir, tuple(loader._extra_paths))
    memo = loader._admitted_roots_memo
    if memo is not None and memo[0] == memo_key:
        return memo[1]
    roots = (
        os.path.realpath(loader._dir),
        *(os.path.realpath(path) for path in loader._extra_paths),
        *sk._trusted_skill_roots(),
    )
    loader._admitted_roots_memo = (memo_key, roots)
    return roots


class _StoredCatalog(NamedTuple):
    """A screened stored enumeration, with the epoch the index read it at."""

    rows: list[tuple[str, Path, str | None]]
    built_at: float
    epoch: int


def _load_catalog_snapshot(loader: SkillsLoader, project_key: str) -> _StoredCatalog | None:
    """Read this scope's stored enumeration, or ``None`` when there is none.

    ``None`` and an empty row list are different answers: the second means this
    root set was walked and genuinely holds no skills, which must not be
    re-walked on every message just because the answer is nothing.

    No stat fingerprints come back with it, deliberately. They would record what
    a walk in some earlier process saw, and nothing here knows how long ago that
    was, so letting them stand in for metadata validation would make a new
    process serve a description for a file edited out of band since — the one
    thing a restart is expected to notice. A stored row may name a file; it may
    never vouch for its contents.

    The index file is an agent-WRITABLE crew-home leaf, so a stored row is not
    evidence that anything admitted the path it names. Two things therefore
    stand between a row and a read. Here, every unconfined row must name a path
    under :meth:`_snapshot_admitted_roots` or under this loader's own roots as
    the walk spelled them — lexical, so a whole snapshot is screened without a
    syscall — and a snapshot holding a row that fails is refused whole. Then,
    because lexical containment does not say where the file resolves now,
    ``_read_enumerated_skill_bytes`` checks each unconfined path
    before its first read: a stored row is never vetted
    (see :meth:`_vet_unconfined_path`).
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if loader._search_index is None or loader._closed:
        return None
    stored = loader._search_index.catalog_snapshot(loader._catalog_scope_id(project_key))
    if stored is None:
        return None
    own_roots = (loader._dir, *loader._extra_paths)
    # A walk names its files in the spelling of the root it walked, and a root
    # under a linked $HOME is not its own realpath. So the screen also admits
    # those spellings, lexically, or every row a walk stored is refused and a
    # restarted process serves no skills until a fresh walk finishes. This only
    # admits a row; the read still vets what it resolves to against the
    # resolved roots alone (see :meth:`_vet_unconfined_path`).
    admitted_roots = (
        *loader._snapshot_admitted_roots(),
        *(os.path.abspath(root) for root in own_roots),
    )
    provider_roots = sk._trusted_skill_roots()
    rows: list[tuple[str, Path, str | None]] = []
    for key, path, confine_root in stored.rows:
        absolute = os.path.abspath(path)
        if confine_root:
            # A confined row's root decides which directory its body is read
            # under, so taking the stored value on trust would let a forged row
            # name ANY project and have it read as a granted one. Only the
            # trusted project key that selected this scope is accepted, the path
            # must sit inside it, and the key must denote that path — the same
            # pair check the unconfined branch applies, for the same reason: the
            # mapping is matched on the path and the body delivered by the key.
            if (
                not project_key
                or confine_root != project_key
                or not sk._within_any(absolute, (project_key,))
                or os.path.abspath(Path(project_key) / ".kiro" / "skills" / key / sk._SKILL_FILE)
                != absolute
            ):
                logger.warning("skill catalog: refusing a stored row with a foreign root")
                return None
            rows.append((key, Path(path), confine_root))
            continue
        if not sk._within_any(absolute, admitted_roots):
            logger.warning("skill catalog: refusing a stored row outside every root")
            return None
        if not loader._key_denotes_path(key, absolute, own_roots, provider_roots):
            logger.warning("skill catalog: refusing a stored row whose key is not its path")
            return None
        rows.append((key, Path(path), None))
    return _StoredCatalog(rows, stored.built_at, stored.epoch)


def _vet_unconfined_path(loader: SkillsLoader, path: Path) -> bool:
    """May *path* be read unconfined? Fail-closed: anything not vetted is checked.

    ``True`` and free for a path the newest published walk returned, which is the
    normal case. Otherwise it is checked on terms never weaker than the walk's:
    ``validate_file_path`` (a representable path, the Windows UNC and link screens,
    not sensitive, through the thread-appropriate gate), then the walk's
    containment on what that resolved to, so the target must also sit inside one
    of :meth:`_snapshot_admitted_roots`, as a walked file must. The walk's own
    sensitivity check is not repeated: ``validate_file_path`` already made that
    decision on the same resolved path. A path it admits is remembered in the
    bounded ``_read_vetted`` so a repeated read costs nothing, unless an
    invalidation or a walk published while it was checked, since both empty that
    set; a refusal is not remembered, so a second attempt is checked, and refused,
    again. Membership is tested without the lock: the walk set is replaced whole,
    never mutated, and a missed entry only costs one more check.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    key = str(path)
    if key in loader._walk_vetted or key in loader._read_vetted:
        return True
    with loader._catalog_lock:
        generation = loader._catalog_generation
        walk_vetted = loader._walk_vetted
    resolved = sk.validate_file_path(key)
    if resolved is None or not sk._within_any(resolved, loader._snapshot_admitted_roots()):
        logger.warning("Refusing an unvetted skill path that does not admit: %s", path)
        return False
    with loader._catalog_lock:
        if generation == loader._catalog_generation and walk_vetted is loader._walk_vetted:
            loader._read_vetted[key] = None
            while len(loader._read_vetted) > sk._VETTED_READS_MAX:
                loader._read_vetted.popitem(last=False)
    return True


def _key_denotes_path(
    key: str, absolute: str, own_roots: tuple[Path, ...], provider_roots: tuple[str, ...]
) -> bool:
    """Does *key* name the skill that *absolute* holds?

    A stored row carries the key and the path as two independent fields, and they
    are consumed by DIFFERENT gates: an agent mapping is matched against the
    PATH (``_matches_any``), while the body is delivered by re-resolving the KEY
    (``load_skill``). A row that pairs one skill's key with another's path
    therefore passes a mapping admitting the second and serves the first — so the
    pair has to be checked, not just each half.

    Two shapes a walk can legitimately produce, both decided lexically:

    * the path IS what the key denotes under one of this loader's own roots, which
      is what the global tree and an in-root ``extra_paths`` entry record;
    * the path is an admitted PROVIDER target — an app symlinks its skills into
      the tree, so ``validate_file_path`` resolves the row out of the root it was
      named in — and the key's last segment still matches the directory holding
      the file.

    Anything else is refused, and the caller refuses the whole snapshot with it: a
    dropped row would leave a truncated catalog being served as a complete one.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if not key:
        return False
    for root in own_roots:
        if os.path.abspath(root / key / sk._SKILL_FILE) == absolute:
            return True
    return sk._within_any(absolute, provider_roots) and (
        os.path.basename(os.path.dirname(absolute)) == key.rsplit("/", 1)[-1]
    )


def _snapshot_trusted_locked(loader: SkillsLoader) -> bool:
    """May the stored snapshot be served? The caller holds ``_catalog_lock``.

    Only while every invalidation on THIS loader has had its drop land (the
    watermark is per loader, so another loader's failed drop does not turn this
    one's tier off):
    ``_snapshot_clean_generation`` is the newest generation a committed drop
    covers, carried along by a root-set change (``_retire_root_set``), which
    stales no stored row. An invalidation moves ``_catalog_generation`` before it drops, so the
    tier is off while that drop runs and stays off if it fails, until a later drop
    lands: another invalidation's, or the next build's, which folds it into its
    own store (``store_catalog(drop_first=True)``).
    """
    return loader._snapshot_clean_generation == loader._catalog_generation


def _advance_clean_locked(loader: SkillsLoader, target: int) -> None:
    """Record a committed drop as covering generations up to *target*; lock held.

    *target* must be read BEFORE the drop: every invalidation up to it had already
    changed the tree, so the drop covers it, while one that moves the generation
    later can change the tree after the drop committed and stays uncovered.
    """
    loader._snapshot_clean_generation = max(loader._snapshot_clean_generation, target)


def _publish_locked(
    loader: SkillsLoader,
    project_key: str,
    rows: list[tuple[str, Path, str | None]],
    *,
    since: float | None = None,
) -> None:
    """Serve *rows* as *project_key*'s list for a TTL. The caller holds ``_catalog_lock``.

    The TTL runs from *since* when given (when the shared walk that read the rows
    started), else from now.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    start = time.monotonic() if since is None else since
    loader._iter_cache[project_key] = (start + sk._ITER_CACHE_TTL_SECS, rows)
    loader._catalog_incomplete.discard(project_key)


def _adopt_snapshot(
    loader: SkillsLoader, project_key: str, snapshot: _StoredCatalog, *, generation: int
) -> list[tuple[str, Path, str | None]] | None:
    """Serve a stored enumeration for *project_key*, or ``None`` when it is fenced.

    It only fills a MISS: a list already cached (a walk that published while the
    stored read ran) is the fresher answer and is returned instead. Otherwise the
    rows are refused when this loader closed or moved its generation since
    *generation*. ``_iter`` read them only while every drop had landed, and the
    watermark never passes the generation, so an unchanged generation means that
    still holds. Then they are published and the index epoch is re-read AFTER: a
    different or unreadable value means a ``drop_catalog`` from another loader or
    process committed after the stored read, and the rows are retracted. Re-read
    before publishing instead, a drop landing between the two would leave them
    cached for a whole TTL.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    with loader._catalog_lock:
        cached = loader._iter_cache.get(project_key)
        if cached is not None:
            return cached[1]
        if loader._closed or generation != loader._catalog_generation:
            return None
        _publish_locked(loader, project_key, snapshot.rows)
        published = loader._iter_cache[project_key]
        index = loader._search_index
    if index is None or index.catalog_epoch() != snapshot.epoch:
        with loader._catalog_lock:
            if loader._iter_cache.get(project_key) is published:
                del loader._iter_cache[project_key]
        return None
    if time.time() - snapshot.built_at >= sk._CATALOG_REVALIDATE_AFTER_SECS:
        loader._request_catalog_refresh(project_key)
    return snapshot.rows


def _request_catalog_refresh(loader: SkillsLoader, project_key: str) -> threading.Event | None:
    """Queue one background walk of *project_key*'s roots; join any in flight.

    Returns the event that build sets on completion, so the cold path can wait
    on it with a budget. ``None`` means no build could be started — a closed
    loader, or a host that refused the thread — and the caller must then live
    with what it already has rather than walking on the request path.
    """
    with loader._catalog_lock:
        if loader._closed:
            return None
        existing = loader._catalog_refreshes.get(project_key)
        if existing is not None and not existing[0].is_set():
            if existing[1] != loader._catalog_generation:
                # The build in flight was queued before a mutation, so it is
                # already fenced and will publish nothing. Queue the current
                # generation behind it, or the caller waits out its budget on an
                # answer that never lands and the next turn pays cold discovery.
                loader._catalog_pending[project_key] = loader._catalog_generation
                loader._catalog_wakeup.set()
            return existing[0]
        done = threading.Event()
        loader._catalog_refreshes[project_key] = (done, loader._catalog_generation)
        loader._catalog_pending[project_key] = loader._catalog_generation
        if loader._catalog_worker is None or not loader._catalog_worker.is_alive():
            # Started on first NEED, not in __init__: a loader whose every call
            # is served from a snapshot never starts a thread, which is what
            # keeps the short-lived MCP fallback cheap. DAEMON because a build
            # is deliberately abandonable, and `concurrent.futures` joins its
            # non-daemon workers at interpreter exit — which would make a walk
            # this design moved off the request path delay process exit instead
            # of being dropped.
            try:
                worker = threading.Thread(
                    target=copy_context().run,
                    args=(loader._catalog_worker_loop,),
                    name="skill-catalog-refresh",
                    daemon=True,
                )
                worker.start()
            except RuntimeError:  # pragma: no cover — host refused a thread
                logger.debug("skill catalog: refresh worker unavailable", exc_info=True)
                loader._catalog_refreshes.pop(project_key, None)
                loader._catalog_pending.pop(project_key, None)
                return None
            loader._catalog_worker = worker
    loader._catalog_wakeup.set()
    return done


def _catalog_worker_loop(loader: SkillsLoader) -> None:
    """Drain queued scopes one at a time until this loader closes.

    Serial by construction: several sessions in different trusted projects all
    enumerate the same global tree, so running their builds concurrently would
    multiply that one corpus's filesystem work by the session count.
    """
    while True:
        prune: tuple[tuple[str, ...], int] | None = None
        with loader._catalog_lock:
            if loader._closed:
                return
            if loader._catalog_pending:
                project_key, generation = loader._catalog_pending.popitem()
            elif loader._prune_job is not None:
                # Idle: one batch of the metadata prune, then the queue again.
                prune, loader._prune_job = loader._prune_job, None
                loader._metadata_pruning = True
                index = loader._search_index
                project_key, generation = "", -1
            else:
                # Cleared under the same lock the producer sets it under, and
                # only after observing an empty queue, so a scope queued in
                # between cannot lose its wakeup.
                loader._catalog_wakeup.clear()
                project_key, generation = "", -1
        if prune is not None:
            _run_prune_batch(loader, index, *prune)
            continue
        if generation < 0:
            loader._catalog_wakeup.wait()
            continue
        loader._run_catalog_build(project_key, generation)


def _run_prune_batch(
    loader: SkillsLoader, index: SkillSearchIndex | None, roots: tuple[str, ...], after: int
) -> None:
    """Run one metadata-prune batch past rowid *after* and queue the next one.

    ``_metadata_pruning`` holds the index handle for the batch, so a ``close()``
    that lands meanwhile leaves shutting it down to here, as it does for a build.
    """
    following: int | None = None
    try:
        if index is not None:
            _, following = index.prune_metadata_batch(
                functools.partial(_prune_probe_path, roots), after
            )
    except Exception:  # noqa: BLE001 — a failed prune must not kill the worker
        logger.warning("skill catalog: metadata prune failed", exc_info=True)
    finally:
        with loader._catalog_lock:
            loader._metadata_pruning = False
            # A newer build's job replaces this one's remainder.
            if following is not None and not loader._closed and loader._prune_job is None:
                loader._prune_job = (roots, following)
            index_to_close = loader._search_index if loader._closed else None
        if index_to_close is not None:
            index_to_close.close()


def _run_catalog_build(loader: SkillsLoader, project_key: str, generation: int) -> None:
    """Walk *project_key*'s roots off the request path and publish the result.

    A revalidation (the scope's list is still held) may instead
    reuse another loader's walk of the same root set (``shared_walk.claim``). Failure
    is logged and dropped: a scope keeps serving whatever it had, which is
    strictly better than failing a turn over a tree that could not be read this
    once.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    walk: shared_walk.SharedWalk | None = None
    shared: shared_walk.WalkResult | None = None
    try:
        with loader._catalog_lock:
            if loader._closed:
                return
            # The handle is READ under the same lock that claims it. Reading it
            # first and claiming second leaves a gap in which `close()` sees no
            # build in flight, closes the index, and latches it unusable — the
            # walk then finishes and persists nothing, which is the one thing the
            # handover exists to prevent.
            index = loader._search_index
            loader._catalog_building = True
        # An edition root replaced since the last walk retires this generation, so
        # this walk has nothing to publish: queue this scope over the new roots.
        if loader._refresh_edition_paths():
            loader._request_catalog_refresh(project_key)
            return
        # Both captured BEFORE the walk. The epoch is the cross-process half of
        # the generation check: `store_catalog` refuses a write whose epoch has
        # moved. The scope is captured because `skills.extra_paths` can be
        # reconfigured while the walk runs, and a scope id computed afterwards
        # would file rows walked over the OLD root set under the NEW root set's
        # key — publishing a catalog that names neither configuration's tree.
        epoch = index.catalog_epoch() if index is not None else None
        scope_id = loader._catalog_scope_id(project_key)
        with loader._catalog_lock:
            # Only a revalidation joins. A cold build, a rebuild after an
            # invalidation and a build that owes a failed drop (its store lands
            # it) walk themselves.
            may_join = (
                project_key in loader._iter_cache
                and loader._snapshot_clean_generation >= generation
            )
        walk, shared = shared_walk.claim(
            scope_id, epoch, time.monotonic(), sk._ITER_CACHE_TTL_SECS, may_join=may_join
        )
        while walk is None:
            # The walk this build waited for published nothing. Claim again only
            # while this build is still wanted, as at its start, and under the
            # epoch as it is now: that walk's store may have moved it, and this
            # build has walked nothing yet.
            with loader._catalog_lock:
                if loader._closed or generation != loader._catalog_generation:
                    return
            epoch = index.catalog_epoch() if index is not None else None
            walk, shared = shared_walk.claim(
                scope_id, epoch, time.monotonic(), sk._ITER_CACHE_TTL_SECS, may_join=may_join
            )
        if shared is None:
            rows = loader._iter_uncached(project_key or None)
            fingerprints = loader._catalog_fingerprints_for(rows)
            shipped = walked_origins.shipped_files(fingerprints)
            # PERSIST BEFORE PUBLISHING. The store is where a cross-process
            # invalidation is detected: `"stale"` means another process recorded a
            # mutation while this walk ran, so these rows must not be served either.
            # `"unavailable"` is the opposite case — the rows are fine and only the
            # database is missing (a read-only home), and refusing to serve them
            # would make every turn re-walk.
            #
            # Under the drop lock, which an invalidation holds across its own drop: a
            # mutation that overtakes the check below therefore drops AFTER this store
            # and deletes its rows, rather than dropping first and having them land
            # on top.
            with loader._catalog_drop_lock:
                with loader._catalog_lock:
                    if generation != loader._catalog_generation:
                        # A mutation landed while this walk ran. Its drop can have
                        # FAILED, leaving the epoch unmoved, so the store below would
                        # accept these pre-mutation rows under a fresh build time;
                        # neither persist nor publish them.
                        return
                    # A drop no invalidation could land goes into this store's own
                    # transaction. As a write of its own it would refuse these rows
                    # (it moves the epoch) or, after them, delete them.
                    drop_first = loader._snapshot_clean_generation < generation
                outcome = (
                    index.store_catalog(
                        scope_id,
                        [(name, str(path), within or "") for name, path, within in rows],
                        epoch=epoch,
                        drop_first=drop_first,
                    )
                    if index is not None
                    else "unavailable"
                )
                if outcome == "stored" and drop_first:
                    with loader._catalog_lock:
                        _advance_clean_locked(loader, generation)
            if outcome == "stale":
                logger.debug("skill catalog: another process invalidated mid-walk; dropping")
                return
            # Shared only when a plain store checked the epoch the walk was claimed
            # under (or there is no usable database): a store that could not run,
            # a busy one included, says nothing about a drop another process
            # commits next, and one that landed an owed drop filed the rows under
            # an epoch no joiner read.
            shareable = (outcome == "stored" and not drop_first) or epoch is None
        else:
            # The walk's own loader already stored these rows under this scope id
            # in the same index, in a store checked against the epoch this build
            # read (or it read no epoch either and stored nothing). Storing them
            # again would only date them later than the walk.
            rows, fingerprints, shipped = shared
            shareable = False  # it is shared already
        origins = walked_origins.walked_origins(loader, fingerprints, shipped)
        reused: tuple[float, list[tuple[str, Path, str | None]]] | None = None
        with loader._catalog_lock:
            if loader._closed or generation != loader._catalog_generation:
                # A mutation landed while this walk ran, so its answer predates
                # a change already known. Publishing it would resurrect the
                # pre-change list and undo the invalidation. The rows stay
                # PERSISTED when only `_closed` stopped the publish: they
                # describe the tree this walk saw, and a host served only by
                # short-lived loaders converges on nothing else.
                return
            if scope_id != loader._catalog_scope_id(project_key):
                logger.debug("skill catalog: root set changed mid-walk; dropping the result")
                return
            # The walk's generation, compared at publish: an invalidation on any
            # loader since the walk started means the walk may predate it, so its
            # own loader does not share it. A reuser is fenced as `_adopt_snapshot` is.
            current = shared_walk.is_current(walk)
            # A walk REPLACES whatever is cached: it read the live tree, so unlike
            # a stored snapshot it is never the staler answer. That, the
            # fingerprints and the paths it vets are why it does not go through
            # `_adopt_snapshot`. A reused walk's TTL runs from when it started.
            if shared is None:
                _publish_locked(loader, project_key, rows)
            else:
                _publish_locked(loader, project_key, list(rows), since=walk.started)
                reused = loader._iter_cache[project_key]
            if shared is None and current and shareable:
                walk.result = (rows, fingerprints, shipped)
            loader._catalog_fingerprints[project_key] = fingerprints
            loader._walked_origins = origins
            # Exactly the paths THIS walk returned are vetted, replacing every
            # earlier walk's set and every path a check admitted: a row the newest
            # walk rejected, or a skill deleted since, is checked again if a reader
            # still holding an older list reads it. Replaced whole so a lock-free
            # reader never sees it change.
            loader._walk_vetted = frozenset(
                str(path) for _name, path, within in rows if within is None
            )
            loader._read_vetted.clear()
            if index is not None and (shared is not None or outcome == "stored"):
                # After this loader's own store, or after reusing a walk another
                # loader stored: that loader may close before its own prune runs,
                # and the prune keys on a file being absent, not on this walk.
                # The prune waits in `_prune_job` until the worker has no build
                # queued, so neither a waiter nor another scope waits on its stats.
                # Only a SKILL.md under this loader's own or an app provider's roots
                # is checked: other loaders' rows share this file and are not ours to
                # drop. A walked row keeps the root's own spelling, which the
                # resolved admitted roots miss when the skills dir is reached
                # through a link.
                roots = (
                    *loader._snapshot_admitted_roots(),
                    str(loader._dir),
                    *(str(path) for path in loader._extra_paths),
                )
                loader._prune_job = (roots, 0)
        # Another process's drop moves the index epoch but not the process
        # generation, so a reuser re-reads the epoch AFTER publishing, as
        # `_adopt_snapshot` does: a drop committed any time before that read is
        # seen. A moved epoch makes the list due at once, as a "stale" store
        # leaves a held list: its rows stay served and the next read queues a
        # build, which claims under the epoch as it is then.
        # Only while this loader's generation is unmoved since the publish: an
        # invalidation since then retracts the list itself, by identity, so a
        # swapped entry would escape it.
        if reused is not None and (index.catalog_epoch() if index is not None else None) != epoch:
            logger.debug("skill catalog: another process invalidated the reused walk; expiring")
            with loader._catalog_lock:
                if (
                    not loader._closed
                    and generation == loader._catalog_generation
                    and loader._iter_cache.get(project_key) is reused
                ):
                    loader._iter_cache[project_key] = (walk.started, reused[1])
    except Exception:  # noqa: BLE001 — a failed walk must not kill the worker
        logger.warning("skill catalog: background walk failed", exc_info=True)
    finally:
        with loader._catalog_lock:
            loader._catalog_building = False
            entry = loader._catalog_refreshes.pop(project_key, None)
            # The handle was held for this build; a close that arrived while it
            # ran deferred shutting it down to here.
            index_to_close = loader._search_index if loader._closed else None
        if entry is not None:
            entry[0].set()
        if walk is not None and shared is None:
            walk.done.set()
        if index_to_close is not None:
            index_to_close.close()


def _prune_probe_path(roots: tuple[str, ...], path: str) -> str | None:
    """The path the metadata prune may stat for a stored row, or ``None`` to keep it.

    The row must name a ``SKILL.md`` under *roots* with no ``..`` part (lexical, no
    syscall), since ``_within_any`` compares text and ``root/../x`` would pass it.
    It then goes through ``validate_file_path``, the screen discovery uses, which
    refuses a Windows UNC share or a link whose target leads to one before
    anything resolves it. The canonical path it returns is the one probed, and it
    must itself sit under *roots*, so a link cannot carry the probe outside them.
    A refused path keeps its row.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if os.path.basename(path) != "SKILL.md" or ".." in Path(path).parts:
        return None
    if not sk._within_any(path, roots):
        return None
    resolved = sk.validate_file_path(path)
    if resolved is None or not sk._within_any(resolved, roots):
        return None
    return resolved


def _land_invalidation_drop(loader: SkillsLoader, generation: int) -> None:
    """Drop the stored catalog for the invalidation at *generation*.

    Under ``_catalog_drop_lock``, the lock a build holds across its store, so a
    drop and a store never interleave. Skipped when a drop that landed meanwhile
    (another invalidation's, or a build's ``drop_first``) already covers
    *generation*: a second one would only delete rows stored since and refuse
    every walk in flight in other processes.
    """
    with loader._catalog_drop_lock:
        with loader._catalog_lock:
            if loader._snapshot_clean_generation >= generation:
                return
            target = loader._catalog_generation
            index = loader._search_index
        if index is None or index.drop_catalog():
            with loader._catalog_lock:
                _advance_clean_locked(loader, target)


def _catalog_fingerprints_for(
    rows: list[tuple[str, Path, str | None]],
) -> dict[str, str]:
    """Stat each unconfined row once, so ``list_skills`` need not stat again.

    Confined project rows are deliberately absent: their cache token comes from
    bytes the no-link reader admitted, never from a path stat, and recording one
    here would reintroduce the probe that confinement exists to prevent.
    """
    fingerprints: dict[str, str] = {}
    for _name, path, within in rows:
        if within is not None:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        fingerprints[str(path)] = (
            f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"
        )
    return fingerprints


def _get_disabled_app_names(loader: SkillsLoader) -> frozenset[str]:
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    now = time.monotonic()
    if loader._disabled_apps_cache is not None and now < loader._disabled_apps_cache[0]:
        return loader._disabled_apps_cache[1]
    disabled = _disabled_app_names()
    loader._disabled_apps_cache = (now + sk._ITER_CACHE_TTL_SECS, disabled)
    return disabled


def _get_released_app_names(
    loader: SkillsLoader, rows: list[tuple[str, Path, str | None]]
) -> frozenset[str]:
    """The released apps (:func:`_released_app_names`) whose packaged copy *rows* hold.

    Asked only when a row's key is a packaged skill naming an app, so a catalog
    holding no such copy reads no adoption state. A key whose copy the package does
    not ship takes its app from ``skills_builtin_provenance._recorded_skill_apps``, so
    a host's installed copy stays withheld. The released set is kept for the catalog
    TTL, like the disabled set.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.skills_builtin_provenance import _recorded_skill_apps

    claims, recorded = _packaged_app_claims(str(sk._BUILTIN_SKILLS_DIR)), _recorded_skill_apps()
    owners = {claims.get(k) or recorded[k] for k, _p, _w in rows if k in claims or k in recorded}
    if not owners:
        return frozenset()
    now = time.monotonic()
    if loader._released_apps_cache is not None and now < loader._released_apps_cache[0]:
        return loader._released_apps_cache[1] & owners
    released = _released_app_names()
    loader._released_apps_cache = (now + sk._ITER_CACHE_TTL_SECS, released)
    return released & owners


def _prime_gate_frontmatter(loader: SkillsLoader, rows: list[tuple[str, Path, str | None]]) -> None:
    """Cache each flat row's saved metadata as its frontmatter, as ``list_skills`` does.

    Until a walk vets the stored rows, the gate's read of a flat row's ``app:`` line
    pays :func:`_vet_unconfined_path`; a saved row whose stat fingerprint still
    matches answers it instead, as it answers every gate pass after the listing.
    """
    if loader._search_index is None:
        return
    answered = (loader._fm_cache, loader._walk_vetted)
    unread = [
        (key, path)
        for key, path, within in rows
        if within is None and "/" not in key and not any(str(path) in a for a in answered)
    ]
    if not unread:
        return
    saved = loader._search_index.metadata_snapshot()
    for key, path in unread:
        stored = saved.get(str(path))
        if stored is None or stored[1].get("_catalog_key") != key:
            continue
        try:
            st = path.stat()
        except (OSError, ValueError):
            continue
        if stored[0] == f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}":
            loader._fm_cache[str(path)] = (st.st_mtime, stored[1])


def _hidden_by_app(
    loader: SkillsLoader,
    row: tuple[str, Path, str | None],
    disabled: frozenset[str],
    released: frozenset[str],
) -> bool:
    """Whether an app gate withholds catalog *row*: its app is disabled, or it is a released copy.

    A released copy is a skill whose owner comes ONLY from its ``app:`` frontmatter
    (the shape of a packaged ``builtin_skills/`` copy, see :func:`_owning_app`)
    naming an app in *released*. The adopted app's own registrations resolve
    through their path and stay visible, so an enabled app keeps exactly one copy
    of each skill, and an uninstalled one keeps none.
    """
    if not released:
        return bool(disabled) and loader._owning_app(*row) in disabled
    owner, from_frontmatter = _owner_and_source(loader, *row)
    return owner is not None and (owner in disabled or (from_frontmatter and owner in released))


def _iter_visible(
    loader: SkillsLoader, project_dir: str | Path | None = None
) -> list[tuple[str, Path, str | None]]:
    """Return the first ``(name, skill_file, within)`` per key, minus app-gated skills.

    The gate is :func:`_hidden_by_app`. ``_owning_app`` resolves real paths, so
    filtering the whole catalog costs a ``realpath`` walk per skill, and
    context assembly asks several times a turn. ``_iter_rows`` hands back the SAME
    cached list until the catalog is rebuilt, so the filtered rows are kept against
    that list object and the disabled and released sets and reused while all three
    are unchanged. A flat skill can also name its app in an
    ``app:`` frontmatter line; an out-of-band edit of that line is seen when the
    catalog next revalidates (``_CATALOG_REVALIDATE_AFTER_SECS``) and publishes a
    new list. A retargeted link is seen on the next read: the kept rows are served
    only while every flat row considered by the gate still resolves to the file it
    did when they were filtered (:func:`_visible_identities`). While an app is
    disabled or released, a Windows or UNC-shaped row that identity screen
    refuses stays out of frontmatter priming, the app gate, and the visible
    result; with neither, the rows are served unfiltered.
    """
    disabled_apps = loader._get_disabled_app_names()
    if not disabled_apps:
        served = loader._iter(project_dir)
        if not _get_released_app_names(loader, served):
            return served
    rows = _iter_rows(loader, project_dir)
    released_apps = _get_released_app_names(loader, rows)
    gates = (disabled_apps, released_apps)
    memo = loader._visible_memo.get(id(rows))
    if memo is not None and memo[0] is rows and memo[1] == gates:
        if _visible_identities(memo[2]) == memo[4]:
            return memo[3]
    first = _first_per_key(rows)
    # Taken before priming and the gate run, so a refused Windows or UNC-shaped
    # row cannot trigger a path read. A retarget landing during the filter is
    # seen as a change on the next read rather than stored as the kept answer.
    identities = _visible_identities(first)
    screened = [
        row
        for row, identity in zip(first, identities, strict=True)
        if identity != _REFUSED_VISIBLE_IDENTITY
    ]
    _prime_gate_frontmatter(loader, screened)
    if len(rows) > _VISIBLE_MEMO_MAX_ROWS:
        return [r for r in screened if not _hidden_by_app(loader, r, disabled_apps, released_apps)]
    visible = [
        row for row in screened if not _hidden_by_app(loader, row, disabled_apps, released_apps)
    ]
    # Holding `rows` keeps its id from being reused while the entry lives; a
    # rebuilt catalog is a new list, so a stale entry is never matched. Only the
    # lists `_iter` still serves are kept (a superseded generation is dropped
    # here), and the rows the memo holds stay within `_VISIBLE_MEMO_MAX_ROWS`.
    # Readers on several threads share the memo, so it is replaced whole rather
    # than edited in place.
    with loader._catalog_lock:
        live = {id(entry[1]) for entry in loader._iter_cache.values()}
    kept: dict = {}
    held = len(rows)
    for key, entry in list(loader._visible_memo.items()):
        if key in live and key != id(rows) and len(kept) < _VISIBLE_MEMO_MAX - 1:
            if held + len(entry[0]) <= _VISIBLE_MEMO_MAX_ROWS:
                kept[key] = entry
                held += len(entry[0])
    kept[id(rows)] = (rows, gates, first, visible, identities)
    loader._visible_memo = kept
    return visible


_REFUSED_VISIBLE_IDENTITY: tuple[()] = ()
_VisibleIdentity = tuple[int, int, int] | tuple[()] | None


def _visible_identities(
    rows: list[tuple[str, Path, str | None]],
) -> tuple[_VisibleIdentity, ...]:
    """The identity of the ``SKILL.md`` each flat operator row resolves to.

    A flat row's app gate is decided from ``realpath`` of its ``SKILL.md``, so a
    link anywhere on that path retargeted to another app's skill must be seen
    before the kept rows are served again. A retarget makes the path name another
    file, so the followed ``stat`` answers another device and inode; the change
    time also tells a file created in a freed inode from the one it replaced. One
    ``stat`` per row costs far less than the ``realpath`` walk the gate takes.
    Windows and UNC-shaped paths pass through the link and network-path screen
    before the followed stat, judged by the canonical gate so a worker thread's
    read makes no ``mc-pathres`` submission. Any decline, including a check
    that did not complete, has its own identity: the row is kept out of the
    gate for this read, and the next read screens it again, so an admitted path
    invalidates the memo. Namespaced rows keep ``None``,
    since their owner is the key's first segment and no path is read; so do
    project rows, whose tree is never probed before consent.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    identities: list[_VisibleIdentity] = []
    for name, skill_file, within in rows:
        if within is not None or "/" in name:
            identities.append(None)
            continue
        stat_path: str | Path = skill_file
        try:
            if os.name == "nt" or sk.hooks_module.is_unc_shape(str(skill_file)):
                screened = sk.hooks_module.screen_file_path(
                    str(skill_file), canonical_gate=True, classify_sensitive=True
                )
                if not isinstance(screened, str):
                    identities.append(_REFUSED_VISIBLE_IDENTITY)
                    continue
                stat_path = screened
            st = os.stat(stat_path)
        except (OSError, ValueError):
            identities.append(None)
            continue
        identities.append((st.st_dev, st.st_ino, st.st_ctime_ns))
    return tuple(identities)


def _alias_selected(
    entries: list[_ScopedSkillEntry],
    selected: list[_ScopedSkillEntry],
    only: list[str],
    heads: dict[str, str | None],
    canonicals: dict[str, str],
    loader_roots: list[Path],
    real_roots: list[str],
) -> list[_ScopedSkillEntry]:
    """Catalog rows a mapping names through a second link to the same skill.

    An app skill is linked twice under the skills directory, at
    ``<app>/<skill>`` and usually at a flat ``<skill>``, and the catalog walk
    keeps only the spelling it reaches first. For a skill whose name sorts
    before the app's that is the flat link, which ``<app>/*/SKILL.md`` alone
    does not match. A row the globs missed is still selected when the path one level
    under the mapping's literal prefix, named like the row's directory,
    matches the mapping and resolves to the row's target. Only prefixes inside
    a loader-owned root, spelled or validated and resolved, are tried: the
    catalog walk already resolved those links, and a project tree is never
    resolved before consent.
    """
    roots = (*(os.path.abspath(root) for root in loader_roots), *real_roots)
    candidates = _alias_candidates(only, heads, canonicals, roots)
    if not candidates:
        return []
    taken = {id(entry) for entry in selected}
    # A confined project row is never resolved: its path may be a swapped
    # link or junction, and project paths stay lexical.
    return [
        entry
        for entry in entries
        if id(entry) not in taken
        and entry.project_root is None
        and _alias_hit(Path(entry[1]), candidates)
    ]


def _alias_candidates(
    only: list[str],
    heads: dict[str, str | None],
    canonicals: dict[str, str],
    roots: tuple[str, ...],
) -> list[tuple[Path, list[str]]]:
    """``(prefix, globs)`` for each ``<prefix>/*/SKILL.md`` mapping inside *roots*."""
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    candidates: list[tuple[Path, list[str]]] = []
    for pattern in only:
        parts, literal = _literal_split(pattern)
        if literal == 0 or literal != len(parts) - 2 or parts[-1] != "SKILL.md":
            continue
        globs = list(dict.fromkeys([pattern, canonicals[pattern]]))
        for prefix in dict.fromkeys([str(Path(*parts[:literal])), heads[pattern]]):
            if prefix and sk._within_any(os.path.abspath(prefix), roots):
                candidates.append((Path(prefix), globs))
    return candidates


def _alias_hit(
    path: Path,
    candidates: list[tuple[Path, list[str]]],
    *,
    realpath: Callable[[str], str] | None = None,
    lexists: Callable[[str], bool] | None = None,
) -> bool:
    """True when ``<prefix>/<leaf>/SKILL.md`` matches and resolves to *path*'s target.

    A caller matching many paths hands in its own *realpath* and *lexists*, which read each
    shared folder once.
    """
    realpath = realpath or os.path.realpath
    lexists = lexists or os.path.lexists
    target: str | None = None
    for base, globs in candidates:
        alias = base / path.parent.name / "SKILL.md"
        if not any(fnmatch.fnmatch(str(alias), g) for g in globs):
            continue
        if not lexists(str(alias)):
            continue
        if target is None:
            target = os.path.normcase(realpath(str(path)))
        if os.path.normcase(realpath(str(alias))) == target:
            return True
    return False


def _alias_roots(loader_roots: list[Path]) -> tuple[str, ...]:
    """*loader_roots* spelled and resolved: the fence :func:`_alias_matches` checks.

    Resolving a root goes through the sensitive-path gate (a pooled IPC call), so a
    caller matching many paths against the same roots computes this once and
    passes it as ``roots=``.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    return (
        *(os.path.abspath(root) for root in loader_roots),
        *(real for root in loader_roots if (real := sk.validate_file_path(str(root)))),
    )


def _alias_matches(
    path: Path,
    globs: list[str],
    loader_roots: list[Path],
    *,
    roots: tuple[str, ...] | None = None,
) -> bool:
    """The :func:`_alias_selected` rule for one operator-owned path outside the catalog.

    Readers that match a listed path against already-expanded globs call this so a
    skill listed under its flat link still matches ``<app>/*/SKILL.md``. Both
    *path* and the prefix must sit inside *loader_roots*, spelled or resolved.
    *roots* is :func:`_alias_roots` of *loader_roots*, when the caller already has it.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if roots is None:
        roots = _alias_roots(loader_roots)
    if not sk._within_any(os.path.abspath(path), roots):
        # A path outside the roots (a project row) is never resolved.
        return False
    heads: dict[str, str | None] = dict.fromkeys(globs)
    candidates = _alias_candidates(globs, heads, {g: g for g in globs}, roots)
    return bool(candidates) and _alias_hit(path, candidates)


def _scoped_entries(
    loader: SkillsLoader,
    project_dir: str | Path | None,
    only: list[str] | None,
) -> list[_ScopedSkillEntry]:
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if only == []:
        return []
    if only is None:
        # A session that maps nothing does not take another agent's own skills.
        owned = loader._agent_owned_keys(project_dir)
        return [
            sk._ScopedSkillEntry(*entry)
            for entry in loader._iter_visible(project_dir)
            if entry[0] not in owned
        ]
    # Mappings select among every copy of a key, then the first selected copy
    # per key is served: a mapping names the file it wants even where another
    # root's copy wins the unscoped catalog.
    disabled = loader._get_disabled_app_names()
    rows = _iter_rows(loader, project_dir)
    released = _get_released_app_names(loader, rows)
    winners: dict[str, Path] = {}
    for key, path, _within in rows:
        winners.setdefault(key, path)
    admitted_copy_roots = loader._snapshot_admitted_roots()
    memo = scoped_memo.scoped_list_memo(
        loader, rows, max_lists=_VISIBLE_MEMO_MAX, max_rows=_VISIBLE_MEMO_MAX_ROWS
    )
    gates = (disabled, released)
    kept_gate = memo.gated if memo is not None else None
    if kept_gate is not None and kept_gate[0] == gates:
        gated = kept_gate[1]
        selection_gates: scoped_memo.AppGates | None = gates
    else:
        selection_gates = None
        if disabled or released:
            _prime_gate_frontmatter(loader, rows)
        gated = [row for row in rows if not _hidden_by_app(loader, row, disabled, released)]
        if memo is not None:
            memo.gated = (gates, gated)
    entries = [sk._ScopedSkillEntry(*row) for row in gated]
    match_inputs = scoped_memo.mapping_match_inputs(loader, only, project_dir)
    heads, canonicals, globs = match_inputs
    loader_roots = [loader._dir, *loader._extra_paths]
    # Compared both as spelled and resolved: ``skills.extra_paths`` roots
    # are stored resolved while a ``~`` mapping may name them through a
    # symlink. Only loader-owned roots are resolved, through the same
    # UNC-gated fence as the glob prefix; the project root stays lexical
    # because a project path is never canonicalized before consent.
    real_roots = [real for root in loader_roots if (real := sk.validate_file_path(str(root)))]
    resolved = memo.resolved if memo is not None else None
    matched = [entry for entry in entries if _matches_any(str(entry.path), globs, resolved)]
    aliased = _alias_selected(entries, matched, only, heads, canonicals, loader_roots, real_roots)
    chosen = {id(entry) for entry in (*matched, *aliased)}
    selected: list[_ScopedSkillEntry] = []
    selected_keys: set[str] = set()
    for entry in scoped_memo.live_mapped_candidates(
        loader,
        entries,
        chosen,
        only,
        project_dir,
        selection_gates,
        match_inputs,
        loader_roots,
        real_roots,
    ):
        if entry.key in selected_keys:
            continue
        if entry.project_root is None and entry.path != winners[entry.key]:
            # A key read resolves to the winning copy, so a selected losing
            # copy is read by its own path, fenced to the narrowest admitted
            # root that holds it.
            target = sk.validate_file_path(str(entry.path))
            if target is None:
                continue
            admitted = max(
                (root for root in admitted_copy_roots if sk._within_any(target, (root,))),
                key=len,
                default=None,
            )
            if admitted is None:
                continue
            entry = entry._replace(mapping_root=admitted)
        selected_keys.add(entry.key)
        selected.append(entry)
    known = {os.path.normcase(os.path.abspath(entry[1])) for entry in entries}
    catalog_roots = list(loader_roots)
    if project_dir:
        catalog_roots.append(Path(project_dir) / ".kiro" / "skills")
    # An ancestor glob must not descend through a catalog's filtered
    # rows or probe a project skills junction before consent admission.
    excluded = tuple(
        dict.fromkeys([*(os.path.abspath(path) for path in catalog_roots), *real_roots])
    )
    # Mapping paths are spec-owned, never caller-supplied read keys. Walk the
    # literal prefix through the same provider/sensitive-path fence as the
    # global catalog; do not use glob's unconstrained link traversal.
    for pattern in only:
        canonical = canonicals[pattern]
        prefix = Path(pattern)
        while any(char in str(prefix) for char in _GLOB_CHARS):
            prefix = prefix.parent
        head = heads[pattern]
        real_prefix = Path(head) if head is not None else prefix
        if any(
            sk._within_any(os.path.abspath(prefix), (os.path.abspath(root),))
            for root in catalog_roots
        ) or sk._within_any(str(real_prefix), tuple(real_roots)):
            # The rows above already applied disabled apps, project consent
            # and per-key copy choice. A mapping must not re-admit a filtered row.
            continue
        root = prefix.parent if prefix.name == "SKILL.md" else prefix
        if not root.is_absolute() or sk.validate_file_path(str(root)) is None:
            continue
        admitted_roots = (os.path.realpath(root), *sk._trusted_skill_roots())
        for _name, path in sk._iter_skill_files(root, exclude_roots=excluded):
            identity = os.path.normcase(os.path.abspath(path))
            if identity in known or not _matches_any(str(path), [pattern, canonical]):
                continue
            target = os.path.realpath(path)
            admitted_root = next(
                (candidate for candidate in admitted_roots if sk._within_any(target, (candidate,))),
                None,
            )
            if admitted_root is None:
                continue
            known.add(identity)
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
            selected.append(
                sk._ScopedSkillEntry(
                    f"mapped/{digest}/{path.parent.name}", path, None, admitted_root
                )
            )
    return selected


def _iter_uncached(
    loader: SkillsLoader, project_key: str | None = None
) -> list[tuple[str, Path, str | None]]:
    """Walk the skills dir, extra paths, and an already-canonical project root.

    This function performs no trust check of its own. The loading path passes
    a key confirmed by ``_trusted_project_key``; the catalog path uses it only
    to determine which confined names a later grant could admit. Callers must
    never pass a raw caller-supplied path.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    # Unconfined (None): the global tree may legitimately hold app-registered
    # symlinks resolving into a provider root outside it.
    #
    # warn_outside_links: this is the catalog base walk, the one surface that
    # can say a direct-child link in the skills dir was dropped from the whole
    # catalog, so it is the only caller that turns the outside-root warning on.
    # It passes the resolved ``skills.extra_paths`` as extra_path_roots: a link
    # whose target is under one of those loads through the extra-path walk
    # below, so it must not warn — the operator already followed the advice.
    # Admission and containment are unchanged; only the warning is affected.
    _extra_real = tuple(os.path.realpath(path) for path in loader._extra_paths)
    results: list[tuple[str, Path, str | None]] = [
        (name, path, None)
        for name, path in sk._iter_skill_files(
            loader._dir, warn_outside_links=True, extra_path_roots=_extra_real
        )
    ]
    seen = {name for name, _, _ in results}
    # A root listed twice, or linked into the skills dir, yields one copy twice;
    # only distinct copies are kept, compared in the resolved form used below.
    # canonical_gate: this walk runs on a worker thread, where the gate judges
    # the realpath it computed inline instead of queueing on mc-pathres; on the
    # event loop the same keyword keeps the bounded gate.
    kept = {
        (name, sk.validate_file_path(str(path), canonical_gate=True) or str(path))
        for name, path, _ in results
    }
    # Extra paths keep the provider-root allowance (unconfined); only the project
    # root is confined — see _iter_skill_files.
    for extra in loader._extra_paths:
        for name, skill_file in sk._iter_skill_files(extra, confine_to=None):
            # Route through hooks validation (resolves symlinks + sensitive
            # check) so files read later during trigger matching are vetted.
            resolved = sk.validate_file_path(str(skill_file), canonical_gate=True)
            if resolved is None:
                continue
            # The vetted root travels WITH the item. Containment is only
            # knowable here, and a side map keyed on the path string kept
            # going wrong: the key could disagree with the value handed out,
            # and a miss read unconfined. Carried in the tuple, neither is
            # expressible.
            if (name, resolved) in kept:
                continue
            kept.add((name, resolved))
            results.append((name, Path(resolved), None))
            seen.add(name)
    if project_key:
        results.extend(_project_rows(project_key, seen))
    return results


def _project_rows(project_key: str, held: set[str]) -> list[tuple[str, Path, str | None]]:
    """The project root's rows, each confined to *project_key*, whose names *held* lacks.

    Appended LAST so a repository cannot shadow a same-named skill the operator
    installed globally: *held* is every name an earlier root holds. The confined
    walker opens the project root and every descendant component relative to
    no-follow directory handles; no path probe occurs before that confinement.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    names = set(held)
    rows: list[tuple[str, Path, str | None]] = []
    project_root = Path(project_key) / ".kiro" / "skills"
    for name, skill_file in sk._iter_skill_files(project_root, confine_to=(project_key,)):
        if name in names:
            # A project copy never sits behind an operator-installed
            # one, so it is not kept for a mapping to select.
            continue
        # The descriptor-anchored walker already admitted this
        # lexical name. Resolving it here would reintroduce the
        # link-swap/UNC probe the walk exists to prevent. Reads are
        # re-confined at their own descriptor-pinned choke point.
        rows.append((name, skill_file, project_key))
        names.add(name)
    return rows


def _project_catalog_rows(
    loader: SkillsLoader, project_key: str
) -> list[tuple[str, Path, str | None]]:
    """The rows :func:`_iter_uncached` would end with for *project_key*: the project's own.

    Which project skills an operator-installed skill shadows depends only on the
    names the skills dir and the extra paths hold, which is the global scope's
    catalog. Once this loader holds that catalog in memory (the list
    ``list_skills`` serves beside these rows), only the project root is walked;
    until then the whole walk runs, as for any uncached read.
    """
    with loader._catalog_lock:
        cached = loader._iter_cache.get(loader._catalog_scope_key(None))
    if cached is None:
        return [row for row in loader._iter_uncached(project_key) if row[2] == project_key]
    return _project_rows(project_key, {name for name, _path, _within in cached[1]})


def _invalidate_iter_cache(loader: SkillsLoader) -> None:
    """Drop cached skill state so a just-written mutation is visible now.

    Called by create/update/delete/refresh. Clears both the skill-file list
    cache AND the mtime-keyed frontmatter cache: an in-place ``update_skill``
    can overwrite a file within the same filesystem mtime tick as the prior
    read, so keying the frontmatter cache on mtime alone would return the
    stale parse. Dropping it here keeps the mutator's edit immediately
    reflected in ``list_skills`` / ``get_triggered_skills``.

    The stored snapshot goes too, and both generation counters move. Each is
    required for a different race: leaving the snapshot would let the next
    process serve the pre-mutation list, and leaving the generations alone would
    let a walk already in flight publish its pre-mutation answer on top of this
    clear — an invalidation a background refresh silently undoes. The in-process
    counter covers this loader's own worker; the index's epoch, which
    ``drop_catalog`` bumps, covers a walk running in another process.

    The order is generation, drop, then the list. The generation moves first so
    the snapshot tier is off while the drop runs; ``_snapshot_clean_generation``
    catches up only once a drop has landed, and a failed drop leaves it behind
    until a later one lands. The frontmatter cache, the checked paths, the stat
    fingerprints and the "still building" marks go before the drop, since the
    mutation already changed what they describe; a mark a cold read sets while
    the drop waits describes the post-mutation tree, so it survives. Only the
    list keeps being served while the drop waits, and the lists cached before it
    are cleared even when the drop raises. A list a post-mutation walk published
    during the wait is kept, since it already describes the changed tree.

    Emptying the list rather than serving the pre-mutation one is what makes the
    mutator's edit visible as soon as the mutation returns. A turn that reads on
    this loader while the drop waits is served the list it already had: that read
    is ordered before the mutation, which has not returned yet. Emptying it is
    also why the re-walk is QUEUED here instead of waiting for the next turn to
    demand it: on a tree whose walk outlasts ``_COLD_CATALOG_WAIT_SECS`` the next
    turn would otherwise re-enter the cold path, and starting the walk now bounds
    that window to the walk's own duration.
    """
    loader._disabled_apps_cache = None
    loader._released_apps_cache = None
    loader._visible_memo.clear()
    loader._scoped_memo.clear()
    loader._shipped_root_memo.clear()
    loader._budget_realpath_memo.clear()
    with loader._catalog_lock:
        # Moved BEFORE the drop: it fences every walk already in flight, and it
        # turns the snapshot tier off (`_snapshot_trusted_locked`) until the drop
        # lands, since the stored rows are the pre-mutation ones until then. The
        # process-wide one stops other loaders reusing a walk that predates it.
        loader._catalog_generation += 1
        generation = loader._catalog_generation
        shared_walk.move_generation()
        # A mutation can change what a path a check admitted now holds, so those
        # are checked again. The walk set stays: the re-walk queued below
        # replaces it, and it is what a walk itself vouched for.
        loader._read_vetted.clear()
        # Cleared here, with the generation, so a cold read that serves a
        # partial answer while the drop waits keeps its "still building" mark.
        loader._catalog_fingerprints = {}
        loader._walked_origins = walked_origins.NOTHING_WALKED
        loader._catalog_incomplete.clear()
        listed = dict(loader._iter_cache)
    loader._fm_cache.clear()
    try:
        _land_invalidation_drop(loader, generation)
    finally:
        with loader._catalog_lock:
            # The lists go AFTER the drop, so a turn on this loader keeps being
            # served while the drop waits on the database: a re-walk queued sooner
            # would wait on the same index lock anyway. Only the entries cached
            # before it: one a walk published since is post-mutation already.
            scopes = [
                scope for scope, entry in listed.items() if loader._iter_cache.get(scope) is entry
            ]
            for scope in scopes:
                del loader._iter_cache[scope]
    for scope in scopes:
        loader._request_catalog_refresh(scope)


def _retire_root_set(loader: SkillsLoader) -> None:
    """Retire this loader's lists after its root set changed; keep what is stored.

    No file changed, and the stored rows are filed by root set
    (``_catalog_scope_id``): the old set's stay under its own key and are never
    read for the new one. So unlike ``_invalidate_iter_cache`` nothing is dropped
    and the snapshot tier stays on if it was on, which lets the new set's stored
    rows serve at once. The generation still moves, fencing a walk or a stored read
    in flight over the old roots. As after a mutation, the paths a check admitted
    are checked again, and the walk set stays until the re-walk queued for each
    emptied scope replaces it.
    """
    loader._visible_memo.clear()
    loader._scoped_memo.clear()
    with loader._catalog_lock:
        trusted = _snapshot_trusted_locked(loader)
        loader._catalog_generation += 1
        if trusted:
            loader._snapshot_clean_generation = loader._catalog_generation
        loader._read_vetted.clear()
        loader._catalog_fingerprints = {}
        loader._walked_origins = walked_origins.NOTHING_WALKED
        loader._catalog_incomplete.clear()
        scopes = list(loader._iter_cache)
        loader._iter_cache.clear()
    for scope in scopes:
        loader._request_catalog_refresh(scope)


def _owner_roots(loader: SkillsLoader) -> tuple[Path, Path]:
    """The resolved apps and builtins roots, kept for the catalog TTL like the app sets.

    Keyed on the apps root as spelled, so a moved data home is never answered stale.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.apps.manager import apps_dir

    spelled = str(apps_dir())
    now = time.monotonic()
    cached = loader._owner_roots_cache
    if cached is not None and now < cached[0] and cached[1] == spelled:
        return cached[2]
    package = Path(os.path.realpath(sk._INSTALLED_PACKAGE_DIR))
    roots = (Path(os.path.realpath(spelled)), package / "apps" / "builtins")
    loader._owner_roots_cache = (now + sk._ITER_CACHE_TTL_SECS, spelled, roots)
    return roots


def _owning_app(
    loader: SkillsLoader, name: str, skill_file: Path, within: str | None = None
) -> str | None:
    """The app whose bundle this skill came from, or ``None``.

    Two shapes have to resolve to the same owner, because ``bridges``
    registers every app skill twice and either registration can be the one
    this walk kept (see ``_iter_skill_files``'s ``seen_real`` note):

    * the namespaced ``skills/<app>/<skill>`` directory — the first segment
      of ``name`` IS the app;
    * the flat ``skills/<skill>`` link, whose name says nothing — so the
      real path is consulted. An externally installed app resolves under
      the data home's apps root, where the directory name IS the app name.
      A shipped BUILTIN resolves inside the package tree
      (``…/apps/builtins/<pkg dir>/skills/…``), and its package directory
      (``my_app``) is not its app name (``my-app``) —
      the manifest in that directory is the authoritative mapping (see
      ``apps.discovery``).

    Path-shaped, not manifest-keyed, on purpose: it must answer for a
    third-party app just as well as a builtin, and the registration layout
    is the one thing every app shares.

    A skill whose path names no app may name one itself in an ``app:``
    frontmatter line. An app's skill shipped in ``builtin_skills/`` needs it:
    the builtin sync copies it into the skills directory, so neither shape
    above sees it. The line can only withhold the skill that carries it. A
    confined project skill (*within* set) belongs to its repository, so its
    frontmatter is not read here.
    """
    return _owner_and_source(loader, name, skill_file, within)[0]


def _owner_and_source(
    loader: SkillsLoader, name: str, skill_file: Path, within: str | None = None
) -> tuple[str | None, bool]:
    """:func:`_owning_app`, and whether the owner came ONLY from the ``app:`` frontmatter line."""
    head = name.split("/", 1)[0]
    if head != name:
        return head, False
    try:
        real = Path(os.path.realpath(skill_file))
        root, builtins_root = _owner_roots(loader)
        if real.is_relative_to(root):
            # <apps root>/<app>/... — the segment directly under the root.
            return real.relative_to(root).parts[0], False
        if real.is_relative_to(builtins_root):
            pkg_dir = builtins_root / real.relative_to(builtins_root).parts[0]
            return _builtin_dir_app_name(str(pkg_dir)), False
    except Exception:
        return None, False
    if within is not None:
        return None, False
    meta = loader._readable_frontmatter(skill_file, within=None) or {}
    return meta.get("app", "").strip() or None, True


def _resolve_path(
    loader: SkillsLoader, name: str, project_dir: str | Path | None = None
) -> Path | None:
    """Return the ``SKILL.md`` path for an enumerated skill *name*.

    Allowlist-only, like ``resolve_dollar_skills``: the path comes from the
    enumeration rather than being constructed from *name*, so a crafted
    name cannot escape the skill roots.

    Prefer :meth:`_resolve_path_and_root` when the path will be READ — the
    root a path is confined to is decided by the enumeration, and a caller
    that only has the path would have to guess it.
    """
    resolved = loader._resolve_path_and_root(name, project_dir)
    return resolved[0] if resolved else None


def _resolve_path_and_root(
    loader: SkillsLoader, name: str, project_dir: str | Path | None = None
) -> tuple[Path, str | None] | None:
    """The enumerated path for *name* PLUS the root it is confined to.

    The enumeration is the only place containment is knowable, so it is also
    the only place that may answer this. Handing both back together is what
    stops a reader from inventing a root, or from reading with none.
    """
    for candidate, skill_file, within in loader._iter(project_dir):
        if candidate == name:
            return skill_file, within
    return None
