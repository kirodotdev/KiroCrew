"""Copy-vs-link classification for promoting a file into the artifact library.

Promoting a file to an artifact has two defensible outcomes:

``copy``
    Snapshot the bytes into artifact storage and forget the path. Correct for
    *disposable* files — a download, a scratch file in the temp dir, something
    on the Desktop. The original can be deleted tomorrow without hollowing out
    the artifact.

``link``
    Record the path as a live pointer (:attr:`Artifact.source_path`) so the
    artifact and the file stay one document — editing either shows up in the
    other. Correct for files that live in a *real project*, where the file, not
    the artifact, is the thing under version control.

This module holds that decision and nothing else: :func:`classify_source` is a
pure function over a path plus a caller-supplied list of project roots, so the
ordering rules below are unit-testable without a store, a session, or a running
gateway.

Why the verdict carries a *root*
--------------------------------
A ``link`` verdict returns the directory that authorises later reads of the
file. :class:`~kiro_crew.artifacts.ArtifactStore` re-validates ``source_path``
containment on **every** read (a symlink swap after the fact must not escape),
and its default roots are the user's home dir plus the data home. A project at
``/workplace/user/repo`` is outside both, so a linked project file would be
refused on read — and the store would silently fall back to its stale snapshot.
Recording the authorising root on the artifact (``source_root``) is what makes
an out-of-home link actually work. It has to be recorded at create time because
the store has no session — and therefore no notion of "the current project" —
at read time.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

from kiro_crew.platform_compat_trust import (
    _FOLDERID_DESKTOP,
    _FOLDERID_DOWNLOADS,
    windows_known_folder,
)
from kiro_crew.security import is_sensitive_path

logger = logging.getLogger(__name__)

#: Verdicts returned by :func:`classify_source`.
COPY = "copy"
LINK = "link"

#: Bound on the parent walk when looking for a git repository root: a fixed cap
#: so a pathological path can't turn classification into an unbounded stat
#: storm.
PROJECT_ROOT_WALK_LIMIT = 40

#: Filenames whose presence marks a directory as a PROJECT ROOT.
#:
#: Not all projects are git repositories, so ``.git`` alone is too narrow — a
#: checked-out-from-a-tarball tree, a Brazil package, or a plain notes+Makefile
#: directory is still a project the user expects to link.
#:
#: Every entry is deliberately a path INSIDE the directory being authorized, and
#: that is the security property, not an accident. A remote nomination (a list in
#: our own agent-writable data home naming an arbitrary root) let one writable
#: file authorize reads anywhere; a marker inside the candidate root requires
#: write access to that very directory, which is not an escalation over reading
#: it. ``is_sensitive_path`` still applies on top, and ``source_path`` must still
#: resolve inside the returned root.
PROJECT_ROOT_MARKERS: frozenset[str] = frozenset(
    {
        # version control
        ".git", ".hg", ".svn", ".bzr",
        # language / build manifests
        "package.json", "pyproject.toml", "setup.py", "setup.cfg",
        "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
        "settings.gradle", "Gemfile", "composer.json", "CMakeLists.txt",
        "Makefile",
        # workspace / tooling roots
        ".kiro", ".vscode", ".idea", ".editorconfig",
    }
)


def project_root_marker(directory: str) -> str | None:
    """Return the marker naming *directory* a project root, or ``None``.

    ``os.path.exists`` rather than ``isdir``/``isfile`` because the markers are a
    mix of both, and because a git *worktree*'s ``.git`` is a FILE (a gitdir
    pointer) — an ``isdir`` probe would miss every worktree.

    A FILESYSTEM ROOT is never a project root, however marked. A stray
    ``/Makefile`` (or ``C:\\Makefile``) would otherwise make ``/`` verifiable, and
    a forged artifact naming ``source_root="/"`` would then authorize reading any
    file the process can open — the whole-filesystem escape the marker rule
    exists to prevent. ``dirname(root) == root`` is the portable root test.
    """
    if os.path.dirname(directory) == directory:
        return None
    # A HOME directory is never a project root either. KiroCrew's OWN data home
    # is ``~/.kiro/crew``, so ``~/.kiro`` exists for every user -- which would
    # make the entire home directory a "project" and turn a loose ``~/notes.md``
    # into a LIVE link whose artifact edits overwrite the original. The same
    # applies to a stray ``~/Makefile`` or ``~/package.json``, so the home
    # directory is rejected wholesale rather than special-casing one marker.
    #
    # EVERY spelling is rejected, not just ``_home()``. The OS reports home
    # through several channels that do not always agree -- on Windows
    # ``expanduser`` reads ``USERPROFILE`` while ``HOME`` may say something else,
    # and a Windows profile really does ship markers (``.vscode``, ``.idea``).
    # Keying the rule to one accessor let a second, equally real home path be
    # walked into and authorize a link spanning the whole user profile.
    if _norm(directory) in _home_dirs():
        return None
    # DrvFs is case-insensitive and realpath keeps the case it was given, so a
    # Windows profile is matched ignoring case (``/mnt/c/users/alice``). ``lower``,
    # not ``casefold``: NTFS maps letters one to one, and ``ß`` is not ``ss`` there.
    if _is_wsl_profile(directory):
        return None
    for marker in PROJECT_ROOT_MARKERS:
        try:
            if os.path.exists(os.path.join(directory, marker)):
                return marker
        except OSError:  # pragma: no cover — defensive (ELOOP on a parent)
            return None
    return None


# ── Seams (monkeypatched in tests; never inlined) ──────────────────────────────


def _tempdir() -> str:
    """The system temp dir. Indirected so tests can point it somewhere narrow.

    Test fixtures live under the *real* temp dir, so a test that needs a
    non-disposable directory has to be able to move this.
    """
    return tempfile.gettempdir()


def _home() -> str:
    """The user's home dir. Indirected for the same reason as :func:`_tempdir`."""
    return os.path.expanduser("~")


def _is_wsl_profile(directory: str) -> bool:
    """Whether *directory* is a listed WSL Windows profile, ignoring case."""
    return _norm(directory).lower() in {_norm(p).lower() for p in _wsl_profile_dirs()}


def _home_dirs() -> set[str]:
    """Every normalized path the OS might call "the user's home directory".

    Union rather than a single accessor: see :func:`project_root_marker` for why
    one spelling is not enough. Unset/blank env vars are skipped; a failure to
    resolve any one channel must not lose the others.

    Each candidate is added both as spelled and resolved: the walk runs on the
    realpath, so a home reached through a symlink must match there too. A WSL
    Windows profile comes with its resolved folder already
    (:func:`_wsl_profile_dirs`), so it is not resolved again.
    """
    out: set[str] = set()
    candidates = [_home(), os.environ.get("USERPROFILE") or "", os.environ.get("HOME") or ""]
    try:
        candidates.append(str(Path.home()))
    except (OSError, RuntimeError):  # pragma: no cover -- no home resolvable
        pass
    for c in candidates:
        if not c:
            continue
        try:
            out.add(_norm(c))
            out.add(_norm(os.path.realpath(c)))
        except (OSError, ValueError):  # pragma: no cover -- defensive
            continue
    out.update(_norm(path) for path in _wsl_profile_dirs())
    return out


#: The WSL profiles one classification listed (:func:`_listing_profiles_once`), so the
#: walk's per-directory home checks share one listing.
_call_profiles = threading.local()  # process-cache-ok: per call, cleared when it returns


@contextlib.contextmanager
def _listing_profiles_once() -> Iterator[None]:
    """List the WSL profiles once for the classification run inside it.

    A listing that stalls (:class:`~kiro_crew.security.PathResolutionStalled`) is
    raised for the caller to refuse on: a profile that could not be listed must not
    pass as a project root.
    """
    if getattr(_call_profiles, "value", None) is not None:
        yield
        return
    _call_profiles.value = _list_wsl_profiles()
    try:
        yield
    finally:
        _call_profiles.value = None


def _wsl_profile_dirs() -> list[str]:
    """Each Windows profile a WSL host mounts, as listed and as resolved; ``[]`` off WSL."""
    listed: tuple[str, ...] | None = getattr(_call_profiles, "value", None)
    return list(listed if listed is not None else _list_wsl_profiles())


def _list_wsl_profiles() -> tuple[str, ...]:
    """Each Windows profile a WSL host mounts, as listed and as resolved; ``()`` off WSL.

    Under WSL the Windows profile (``/mnt/c/Users/<user>``) is a home that no channel
    of :func:`_home_dirs` names, and it ships markers (``.vscode``, ``.kiro``) as any
    profile does. The list is the path floor's own
    (``security.paths_wsl_profiles._wsl_windows_profiles``). Windows' own links
    (:data:`_WINDOWS_PROFILE_LINKS`) add only their own spelling. A
    listing that fails adds nothing, which leaves the home set as the other channels
    give it; a stall is raised.
    """
    from kiro_crew.security.paths_resolver import PathResolutionStalled
    from kiro_crew.security.paths_wsl_profiles import _wsl_windows_profiles

    try:
        profiles, anchors, _fenced = _wsl_windows_profiles()
    except PathResolutionStalled:
        raise
    except Exception:  # noqa: BLE001 - a failed listing must not fail a classification
        logger.debug("WSL Windows profiles could not be listed", exc_info=True)
        return ()
    pairs = [*profiles, *((profile, resolved) for profile, resolved, _entries in anchors)]
    out: list[str] = []
    for profile, resolved in pairs:
        out.append(profile)
        if resolved and os.path.basename(profile).casefold() not in _WINDOWS_PROFILE_LINKS:
            out.append(resolved)
    return tuple(path for path in out if path)


#: The links Windows itself puts in a users folder, which point at no profile
#: (``All Users`` → ``ProgramData``); a real profile moved with a junction keeps its
#: target.
_WINDOWS_PROFILE_LINKS = frozenset({"all users", "default user"})


# ── Path helpers ──────────────────────────────────────────────────────────────


def canonical_path(path: str) -> str:
    """Expand ``~`` and resolve symlinks/``..`` to an absolute real path.

    Classification must run on the canonical path: ``/tmp/x/../projects/f`` is
    not in the temp dir, and a symlink from a project into ``~/Downloads`` is
    still a download.
    """
    return os.path.realpath(os.path.expanduser(path))


def _norm(path: str) -> str:
    """Normalize for comparison (case-folded on Windows, no trailing sep)."""
    return os.path.normcase(os.path.normpath(path))


def _contains(root: str, child: str) -> bool:
    """True when *child* is *root* itself or lives underneath it.

    Deliberately string-only (both sides are already canonical) and
    exception-free: ``os.path.commonpath`` raises on Windows when the two paths
    sit on different drives, which is a legitimate "not contained" answer.
    """
    r = _norm(root)
    c = _norm(child)
    if not r:
        return False
    if c == r:
        return True
    return c.startswith(r.rstrip(os.sep) + os.sep)


def disposable_roots() -> list[str]:
    """Roots whose contents are treated as throwaway: temp dir, Downloads, Desktop
    (including a Windows Desktop or Downloads moved away from the profile).

    A file here is snapshotted, never linked — these directories get cleared by
    the OS, by a browser, or by the user without a second thought, and an
    artifact that quietly empties itself when that happens is worse than no
    artifact.
    """
    return _home_disposable_roots() + redirected_folder_roots()


def _home_disposable_roots() -> list[str]:
    home = _home()
    return [
        canonical_path(_tempdir()),
        canonical_path(os.path.join(home, "Downloads")),
        canonical_path(os.path.join(home, "Desktop")),
        # A WSL profile's folders are joined to the listed and resolved spellings
        # with no further lookup on its drive.
        *(
            os.path.join(profile, folder)
            for profile in _wsl_profile_dirs()
            for folder in ("Downloads", "Desktop")
        ),
    ]


def redirected_folder_roots(near: str = "") -> list[str]:
    """Windows Downloads and Desktop where the shell says they are, when moved.

    Asked after the home-based roots in :func:`classify_source`, so a save from a
    local folder never waits on this lookup. No answer adds nothing. The path is
    read without verifying it exists, and a folder on another drive or share than
    *near* is skipped before any filesystem call, so an offline share cannot stall
    a save that lives elsewhere.
    """
    roots = []
    for folder_id in (_FOLDERID_DOWNLOADS, _FOLDERID_DESKTOP):
        moved = windows_known_folder(folder_id, verify=False)
        if not moved:
            continue
        if near and _norm(os.path.splitdrive(moved)[0]) != _norm(os.path.splitdrive(near)[0]):
            continue
        roots.append(canonical_path(moved))
    return roots


def _project_root_above(resolved: str) -> str | None:
    """The nearest project root above a file, within :data:`PROJECT_ROOT_WALK_LIMIT`."""
    cur = os.path.dirname(resolved)
    for _ in range(PROJECT_ROOT_WALK_LIMIT):
        # NEAREST marker wins, so a package inside a monorepo links to the
        # package rather than the whole tree.
        if project_root_marker(cur) is not None:
            return cur
        if _is_wsl_profile(cur):
            # A loose file in a Windows profile: a marker above the profile (a drive
            # root's ``.editorconfig``) must not link the whole drive.
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def is_marked_file_in_redirected_folder(path: str) -> bool:
    """True for a file in a moved Desktop or Downloads that sits in a project.

    Such a file is copied, and the one-time read of it is authorized by the project
    root found above it, as it was before the folder counted as throwaway. A file
    there with no project above it is not authorized by this.
    """
    from kiro_crew.security.paths_resolver import PathResolutionStalled

    resolved = canonical_path(path)
    for root in redirected_folder_roots(resolved):
        if _contains(root, resolved):
            try:
                with _listing_profiles_once():
                    return _project_root_above(resolved) is not None
            except PathResolutionStalled:
                return False
    return False


# ── The decision ──────────────────────────────────────────────────────────────


def classify_source(path: str) -> tuple[str, str]:
    """Decide whether promoting *path* should copy its bytes or link to it.

    Returns ``(COPY, "")`` or ``(LINK, root)``, where *root* is the directory
    that authorises later reads of the file — stored on the artifact as
    ``source_root`` and added to the store's allowed-roots set.

    The order is STRICT; the first rule that matches wins:

    0. **Unusable input → copy.** Not a non-empty ``str``, not absolute after
       expansion, missing, not a regular file, or refused by
       :func:`~kiro_crew.security.is_sensitive_path`. Nothing here is
       link-worthy: a pointer we can't read is the exact failure this whole
       change exists to remove.
    1. **Disposable root → copy** (temp dir, ``~/Downloads``, ``~/Desktop``).
       This MUST precede the project walk: ``/tmp/scratch`` can perfectly well
       contain a project marker, and a throwaway clone in the temp dir is still
       throwaway.
    2. **Inside a project → link** with the project root, found by walking up at
       most :data:`PROJECT_ROOT_WALK_LIMIT` levels for any of
       :data:`PROJECT_ROOT_MARKERS`. The NEAREST marker wins, so a package inside
       a monorepo links to the package rather than the whole tree. Not every
       project is a git repository, which is why the marker set is broader than
       ``.git`` — see :data:`PROJECT_ROOT_MARKERS` for why every marker must live
       inside the directory it authorizes.
    3. **Otherwise → copy.** No project marker anywhere above it: treat the
       artifact as owning a snapshot of the bytes.

    Pure: never reads config or session state, so it is fully unit-testable.
    """
    from kiro_crew.security.paths_resolver import PathResolutionStalled

    try:
        with _listing_profiles_once():
            return _classify(path)
    except PathResolutionStalled:
        # The WSL profiles could not be listed in time: copy, as for any path whose
        # project root is not proven.
        return COPY, ""


def _classify(path: str) -> tuple[str, str]:
    """:func:`classify_source` with the WSL profiles listed once for its walk."""
    if not isinstance(path, str) or not path:
        return COPY, ""
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        # A relative path has no stable meaning once the artifact outlives the
        # cwd that produced it.
        return COPY, ""
    resolved = canonical_path(path)
    # is_sensitive_path is checked on the RESOLVED path so a benign-looking
    # symlink or `..` chain into ~/.aws can't be linked (the store would refuse
    # the read anyway — refusing here keeps the pointer from being recorded at
    # all).
    if is_sensitive_path(resolved):
        return COPY, ""
    try:
        if not os.path.isfile(resolved):
            return COPY, ""
    except OSError:  # pragma: no cover — defensive (ELOOP, EACCES on a parent)
        return COPY, ""

    # (1) Disposable first — before any repo detection.
    for root in _home_disposable_roots():
        if _contains(root, resolved):
            return COPY, ""
    for root in redirected_folder_roots(resolved):
        if _contains(root, resolved):
            return COPY, ""
    # A WSL profile's Downloads and Desktop, matched ignoring case as its home is.
    for profile in _wsl_profile_dirs():
        for folder in ("Downloads", "Desktop"):
            if _contains(os.path.join(profile, folder).lower(), resolved.lower()):
                return COPY, ""

    # (2) Bounded walk up to a git repository root.
    #
    # A registered-project branch deliberately does NOT sit here: the recents
    # list it would draw on lives in the agent-writable data home, so it would let
    # nominate its own authorizing root (write ["/"], then forge an artifact
    # naming source_root="/"). Whatever authorizes a LINK has to be re-verifiable
    # at read time from something the attacker cannot also write — see
    # is_verifiable_root. A project that is not a repo therefore COPIES, which is
    # a real capability, unlike a link that degrades to a stale snapshot.
    # Operator-configured publish.relocate_roots remains the escape hatch for a
    # shared tree that is not a git repository.
    project = _project_root_above(resolved)
    if project is not None:
        return LINK, project

    # (4) Nothing claims it.
    return COPY, ""


# ── Project-root assembly ─────────────────────────────────────────────────────


def is_verifiable_root(root: str) -> bool:
    """True when ``root`` is still an observable git repository root.

    ``source_root`` is PERSISTED on the artifact, and ``meta.json`` is inside the
    agent-writable data home — so the stored value is a HINT, never authority. A
    forged record naming ``source_root="/"`` with ``source_path="/etc/passwd"``
    would otherwise widen the store's read boundary to the whole filesystem.

    Re-deriving the authority at read time closes that: a root only authorizes a
    read while it independently looks like a project, which a metadata write
    cannot manufacture. ``.git`` is probed with ``os.path.exists`` because a git
    worktree's ``.git`` is a FILE (a gitdir pointer), not a directory.

    The trade is deliberate: a linked file in a project that is not a git repo
    (and is not otherwise inside an allowed root) degrades to serving its
    snapshot. That is visible rather than silent — ``source_missing`` is set —
    and a widened boundary is the worse failure.
    """
    if not root or not isinstance(root, str) or not root.strip():
        return False
    try:
        resolved = os.path.realpath(os.path.expanduser(root))
    except (OSError, ValueError):
        return False
    if not os.path.isdir(resolved):
        return False
    if is_sensitive_path(resolved):
        return False
    # Deliberately NOT rejecting disposable roots here. classify_source already
    # refuses to LINK anything under them (the disposable test runs before the
    # git walk), so a temp-dir repo never earns a recorded root in the first
    # place; and the escape this guards against is a forged root reaching
    # arbitrary system paths, not a read confined to the temp dir.
    # An observable git repository root is the ONLY proof accepted here, and it
    # must match what classify_source is willing to LINK so that create and read
    # never disagree.
    #
    # Registered-project membership was considered and REJECTED: the recents
    # list lives in the agent-writable data home, so an agent could write
    # ["/"] into it and then forge an artifact naming source_root="/" —
    # re-verification would rubber-stamp its own forged input and hand the store
    # read access to the whole filesystem. A proof has to be something the
    # attacker cannot also write; a `.git` directory on disk is, a JSON file in
    # our own data home is not.
    from kiro_crew.security.paths_resolver import PathResolutionStalled

    try:
        with _listing_profiles_once():
            return project_root_marker(resolved) is not None
    except PathResolutionStalled:
        # The WSL profiles could not be listed in time: no root is proven.
        return False
