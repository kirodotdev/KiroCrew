"""The Windows profiles a WSL host mounts, each one more home for the path floor.

WSL mounts each Windows drive through DrvFs with the Windows user's access, so a
Windows profile's credential stores and a native install's data home are files a Linux
process can open. ``paths_targets`` anchors the read+write floor's entries under each
profile listed here, as it does under ``$HOME``; on each drive but the fixed one, that
drive's own listing job resolves them, so a build reads nothing there. A change to which
folders count as such a home goes here.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the resolver in
``paths_resolver``, below it.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import suppress
from typing import Any

from .paths_resolver import (
    _PATH_RESOLVE_REBUILD_TIMEOUT_SECS,
    PathResolutionStalled,
    StallCause,
    _child_budget,
    _stall_prefix,
    path_resolve_executor,
)

#: The Windows system drive's user folders at WSL's default automount root (the one
#: ``chat_folders_paths`` assumes too), listed beside every drive the mount table names.
_WSL_WINDOWS_USERS = "/mnt/c/Users"
#: The mount table that names each Windows drive WSL mounts, wherever it mounts it.
_MOUNTINFO = "/proc/self/mountinfo"

_WSL_LISTING_LOCK = threading.Lock()
#: ``(profile, the folder it resolves to)`` of each profile a listing found.
_Profiles = tuple[tuple[str, str], ...]
#: ``(profile, the folder it resolves to, ((floor entry, its real path under that folder or
#: None), ...))`` of each profile a drive's listing found (:func:`_anchored_under`).
_Anchors = tuple[tuple[str, str, tuple[tuple[str, str | None], ...]], ...]
#: A drive's answer: the anchors it gives, and whether its users folder is fenced.
_Answer = tuple[_Anchors, bool]
#: ``key -> (job, not waited for, the drive's answer before the job)`` of the last job per
#: key: the mount table read's under the table's path, each users folder listing's under
#: ``(folder, devices)``. Keyed on each call's own paths, and a done job is started again.
_wsl_listing: dict[object, tuple[Future[Any], bool, _Answer]]
_wsl_listing = {}  # process-cache-ok: per users folder named, newest set's slot and any in flight
#: The casefolded spelling of each users folder a build has fenced, only ever added to: one
#: whose entries a target set does not spell under :data:`_ANY_PROFILE` means nothing to it.
_wsl_fences: set[str] = set()  # process-cache-ok: inert spellings, bounded by the table's folders
#: The segment a fenced users folder's floor entries are spelled under in place of a profile's
#: name, which no listing gave (:func:`_wsl_drive_targets`). No path holds a NUL byte, so only
#: :func:`_wsl_fence_spellings` spells a path under one.
_ANY_PROFILE = "\0"


def _wsl_windows_profiles() -> tuple[_Profiles, _Anchors, tuple[str, ...]]:
    """Each Windows profile folder in the fixed ``_WSL_WINDOWS_USERS`` with the folder it
    resolves to (a profile that is not a link resolves to itself), the anchors every other
    drive's answer gives (:func:`_anchored_under`), and each users folder that is fenced;
    three ``()`` off WSL.

    Each users folder of :func:`_wsl_users_folders` but the fixed one is listed by its own
    job on a thread of its own (:func:`_started`), and the first listing under each key is
    waited for until one deadline: ``_PATH_RESOLVE_REBUILD_TIMEOUT_SECS`` from the call, or
    the resolution deadline when one is armed and comes first. A folder is answered by the
    newest of its listings that has finished (:func:`_folded`), and is fenced (and joins
    :func:`_wsl_fenced_folders`) while it has none, or that one failed for a reason other
    than a missing folder. A listing that misses the deadline stays the one in flight for
    its folder and is not waited for again; the first call after it finishes lists the
    folder again without waiting for that listing: the folder's newest finished listing
    decides while the new one runs. So a wedged or slow drive holds one thread, costs one
    deadline each time the table records a new device set for its folder, and leaves every
    other folder's answer as it is. The inline gate
    reads the mount table and lists the fixed folder on the calling thread, as it reads
    ``$HOME``; under a deadline each of those is a resolver-pool job waited for until the
    resolution deadline. A fixed listing that misses it raises :class:`PathResolutionStalled`,
    at once for later calls until it returns, as before; a table read that misses it is read
    as a missing table, so the call lists the fixed folder alone, as for a table that cannot
    be read (:func:`_wsl_users_folders`). Each build of the target set lists the fixed
    folder again, so a profile created there since the last build joins the next one, and on
    another drive the first build that takes a listing made after it; a fixed folder that
    cannot be read gives that build no profile from it.
    """
    # Call-time: sandbox_probe load-imports the sandbox tier lists, which import this package.
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return (), (), ()
    fixed = (_WSL_WINDOWS_USERS, None)
    armed = getattr(_child_budget, "deadline", None)
    deadline = time.monotonic() + _PATH_RESOLVE_REBUILD_TIMEOUT_SECS
    listing: Future[Any] | None = None
    if armed is None:  # the inline gate: a /proc read, not a drive
        folders = _wsl_users_folders()
    else:
        deadline = min(deadline, armed)
        listings = _answered(
            {_MOUNTINFO: (_wsl_users_folders,), fixed: (_profiles_under, *fixed)}, armed
        )
        table, listing = listings[_MOUNTINFO], listings[fixed]
        if listing is None:
            cause = StallCause.INLINE_TIMEOUT
            raise PathResolutionStalled(fixed[0], _stall_prefix(fixed[0]), cause=cause)
        folders = table.result() if table is not None else dict([fixed])
    added = [folder for folder in folders.items() if folder != fixed]
    answers = _answered({f: (_anchored_under, *f) for f in added}, deadline, carry=True)
    profiles: _Profiles = ()
    with suppress(OSError):
        profiles = listing.result() if listing is not None else _profiles_under(*fixed)
    fenced = tuple(folder[0] for folder in added if answers[folder][1])
    with _WSL_LISTING_LOCK:
        _wsl_fences.update(u.casefold() for u in fenced)
    return profiles, tuple(a for folder in added for a in answers[folder][0]), fenced


def _wsl_fenced_folders() -> frozenset[str]:
    """The casefolded spelling of every users folder a build has fenced so far."""
    with _WSL_LISTING_LOCK:
        return frozenset(_wsl_fences)


def _wsl_drive_targets(
    anchors: _Anchors, fenced: tuple[str, ...], entries: list[str]
) -> tuple[set[str], bool]:
    """The targets other drives' answers give a build that anchors *entries*: each entry
    under each profile and as its listing resolved it, and each entry under each *fenced*
    users folder with :data:`_ANY_PROFILE` for the profile (a path that spelling names is a
    stall, not a match: :func:`_wsl_fence_spellings`), casefolded; and whether any resolved
    entry differs from its spelling, as a build resolving it would report. Lexical: nothing
    on those drives is read here.
    """
    from .paths_lists import _leaf_segments  # call-time: one more name the facade would serve

    wanted = set(entries)
    targets = {
        os.path.join(u, _ANY_PROFILE, *_leaf_segments(d)).casefold() for u in fenced for d in wanted
    }
    differed = False
    for p, real, reals in anchors:
        for d, resolved in reals:
            if d in wanted:
                full, under = (os.path.join(root, *_leaf_segments(d)) for root in (p, real))
                targets |= {full.casefold(), (resolved or under).casefold()}
                spelled = os.path.normcase(os.path.normpath(under))
                differed |= os.path.normcase(os.path.normpath(resolved or under)) != spelled
    return targets, differed


def _wsl_fence_spellings(cand_cf: str, fences: frozenset[str]) -> list[tuple[str, str]]:
    """``(users folder, spelling)`` for each users folder of *fences* with casefolded *cand_cf*
    in one of its profiles: *cand_cf* with that profile's name spelled :data:`_ANY_PROFILE`.

    So a fence names a floor entry's spelling in any profile of its folder, and every other
    path there (a project, an agents folder, the profile folder itself) is decided as usual.
    """
    found = []
    for folder in fences:
        if cand_cf.startswith(folder + os.sep):
            _, sep, rest = cand_cf[len(folder) + 1 :].partition(os.sep)
            found.append((folder, os.path.join(folder, _ANY_PROFILE, *([rest] if sep else []))))
    return found


def _answered(
    jobs: dict[object, tuple[Any, ...]], deadline: float, *, carry: bool = False
) -> dict[object, Any]:
    """Each of *jobs*' futures once it has finished by *deadline*, else ``None``; under *carry*
    each key's answer instead (:func:`_folded`), the one before its job while that runs.

    *jobs* maps a slot key to ``(function, *args)``, and every job is started before any
    is waited for: on the resolver pool, or under *carry* on a thread of its own. A key's
    job stays in its slot while it runs, so it is never started twice; one that misses a
    deadline is marked, and later calls do not wait for it. A finished one is started
    afresh, unmarked, or under *carry* marked, so its answer decides while the job runs and
    only a key's first listing is waited for. A *carry* key with no listing of its own starts
    from its users folder's last answer under another key, fenced. Under *carry* a finished
    slot is dropped only once this call has given its folder a slot under another key. A job
    that cannot be started (no thread can be created, or the interpreter is shutting down)
    does not answer; a *carry* key then answers as while its job runs: its finished job's
    answer or its users folder's last anchors, fenced.
    """

    def _folder(key: object) -> object:  # a drive listing's key is ``(folder, devices)``
        return key[0] if isinstance(key, tuple) and isinstance(key[1], frozenset) else None

    unstarted: dict[object, _Answer] = {}
    with _WSL_LISTING_LOCK:
        for key, call in jobs.items():
            slot = _wsl_listing.get(key)
            if slot is not None and not slot[0].done():
                continue
            answer: _Answer = _folded(slot) if carry and slot is not None else ((), True)
            if carry and slot is None:
                lent = [s for k, s in _wsl_listing.items() if _folder(k) == _folder(key)]
                last = max(reversed(lent), key=lambda s: s[0].done(), default=None)
                if last is not None:
                    answer = ((_folded(last) if last[0].done() else last[2])[0], True)
            try:
                job = _started(*call) if carry else path_resolve_executor().submit(*call)
            except RuntimeError:  # no thread can be started
                if carry:
                    unstarted[key] = answer
                else:
                    _wsl_listing.pop(key, None)
                continue
            _wsl_listing.pop(key, None)
            # A *carry* key whose listing finished before is decided by its answer meanwhile.
            _wsl_listing[key] = (job, carry and slot is not None, answer)
        named = {_folder(k) for k in jobs if k in _wsl_listing} if carry else set()
        for key in [k for k, s in _wsl_listing.items() if s[0].done() and k not in jobs]:
            if _folder(key) in named:
                del _wsl_listing[key]
        slots = {key: _wsl_listing.get(key) for key in jobs}
    answered: dict[object, Any] = {}
    for key, slot in slots.items():
        answered[key] = unstarted.get(key, ((), True)) if carry else None
        if slot is None:
            continue
        try:
            # ``exception`` waits without raising the job's own error, a TimeoutError included.
            slot[0].exception(timeout=0.0 if slot[1] else max(0.0, deadline - time.monotonic()))
        except FuturesTimeoutError:
            with _WSL_LISTING_LOCK:
                if _wsl_listing.get(key) is slot:
                    _wsl_listing[key] = (slot[0], True, slot[2])
            if carry:
                answered[key] = slot[2]
        else:
            answered[key] = _folded(slot) if carry else slot[0]
    return answered


def _folded(slot: tuple[Future[Any], bool, _Answer]) -> _Answer:
    """The answer *slot*'s finished job gives after the answer before it: the anchors it
    returned, unfenced; none, unfenced, when the users folder is missing; else the anchors
    before it, fenced."""
    error = slot[0].exception()
    if error is None:
        return slot[0].result(), False
    if isinstance(error, (FileNotFoundError, NotADirectoryError)):
        return (), False
    return slot[2][0], True


def _started(function: Callable[..., Any], *args: Any) -> Future[Any]:
    """*function* called with *args* on a daemon thread of its own, as a future.

    Not the resolver pool: a listing waits for no free pool worker, so a pool held by other
    work cannot make a healthy drive read as not answering.
    """
    job: Future[Any] = Future()
    job.set_running_or_notify_cancel()

    def _run() -> None:
        try:
            result = function(*args)
        except BaseException as exc:  # handed to the waiter, as a pool worker hands it
            job.set_exception(exc)
        else:
            job.set_result(result)

    threading.Thread(target=_run, name="kirocrew-wsl-profiles", daemon=True).start()
    return job


def _anchored_under(users: str, devs: frozenset[int] | None) -> _Anchors:
    """Each profile :func:`_profiles_under` finds in *users*, the folder it resolves to, and
    the real path of each floor and publish-artifact parent entry under that folder
    (``None`` where it cannot be resolved). A drive's listing job runs this, so those
    entries are resolved on that job's thread, in this process, and no build reads them.
    """
    # Call-time: a name bound here at module level would be one more the facade serves.
    from .paths_lists import _KEYSTONE_ARTIFACT_PARENTS, _SENSITIVE_HOME_DIRS, _leaf_segments
    from .paths_resolver import _realpaths_or_none

    entries = _SENSITIVE_HOME_DIRS + _KEYSTONE_ARTIFACT_PARENTS
    profiles = _profiles_under(users, devs)
    unders = [os.path.join(real, *_leaf_segments(d)) for _, real in profiles for d in entries]
    reals = iter(_realpaths_or_none(unders))
    return tuple((p, real, tuple((d, next(reals)) for d in entries)) for p, real in profiles)


def _wsl_users_folders() -> dict[str, frozenset[int] | None]:
    """The ``Users`` folder of each Windows drive WSL mounts at its root, and the fixed one.

    WSL mounts a drive through DrvFs (type ``drvfs`` on WSL 1, ``9p`` with an
    ``aname=drvfs;...`` option on WSL 2) from its bare drive (``C:`` or ``C:\\``), at a
    point the automount root and the drive letter decide. The bare drive is read from the
    source or, on WSL 2, from the ``path=`` member of the ``aname=drvfs`` option (some
    builds write the source as ``drvfs``). A drive's subfolder, a bind of
    one and a UNC share mounted the same way are no drive and are never listed. Each
    folder maps to the devices the table records for the drives mounted at that point
    (several when drives are stacked there); the fixed one has none. A table that cannot be
    read is read as a missing one: the fixed folder alone, which is all that is protected
    until a read succeeds.
    """
    # Call-time: only a WSL host reads the table, through the launcher's one decoder.
    from kiro_crew.sandbox_launcher_program import _unescape_mount_point

    devs: dict[str, set[int]] = {}
    try:
        with open(_MOUNTINFO, "rb") as fh:
            rows = [line.split() for line in fh.read().splitlines()]
    except OSError:  # no procfs, or a table that cannot be read: the fixed folder alone
        rows = []
    for row in rows:
        # Fields: id, parent, dev, root, mount point, options, tags..., "-", type, source, options.
        tail = row[row.index(b"-", 6) + 1 :] if b"-" in row[6:] else []
        if len(tail) < 3 or row[3] != b"/":
            continue
        fstype, drive = tail[0], tail[1]
        aname = [o.split(b";") for o in tail[2].split(b",") if o.split(b";")[0] == b"aname=drvfs"]
        drvfs = fstype == b"drvfs" or (fstype == b"9p" and bool(aname))
        if fstype == b"9p" and aname:  # WSL 2: ``path=`` names the drive; a source may be ``drvfs``
            drive = next((m[5:] for m in aname[0][1:] if m.startswith(b"path=")), drive)
        drive = _unescape_mount_point(drive)
        major, _, minor = row[2].partition(b":")
        bare = drive[:1].isalpha() and drive[1:] in (b":", b":\\")
        if drvfs and bare and major.isdigit() and minor.isdigit():
            users = os.path.join(os.fsdecode(_unescape_mount_point(row[4])), "Users")
            devs.setdefault(users, set()).add(os.makedev(int(major), int(minor)))
    folders: dict[str, frozenset[int] | None] = {u: frozenset(d) for u, d in devs.items()}
    folders[_WSL_WINDOWS_USERS] = None
    return dict(sorted(folders.items()))


def _profiles_under(users: str, devs: frozenset[int] | None) -> _Profiles:
    """Every folder directly in *users*, a link to one included, and the folder it resolves to.

    A failed listing raises. DrvFs reports an NTFS junction as a link, so a profile moved
    with ``mklink /J`` is a link here. A link that does not reach a folder, or one that
    cannot be read, is no profile. A link is resolved here once, so the floor resolves its
    entries under the folder it reaches and not through the link one entry at a time:
    Windows' own ``All Users`` and ``Default User`` are links, and resolving each entry
    through them would read the mount once per entry and set ``resolution_differed`` on
    every build. So a link repointed after a build is seen at the next listing (within the
    adaptive expiry while the drive answers); changing an entry of ``C:\\Users`` takes Windows
    administrator rights.
    A *users* on none of the devices *devs* names (another file system over the drive) holds
    no profile.
    """
    if devs is not None and os.stat(users).st_dev not in devs:
        return ()
    found: list[tuple[str, str]] = []
    with os.scandir(users) as entries:
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                found.append((e.path, e.path))
            elif e.is_symlink():
                try:
                    # ``os.path.isdir`` follows the link and answers False instead of raising.
                    if os.path.isdir(e.path):
                        found.append((e.path, os.path.realpath(e.path)))
                except (OSError, RecursionError):
                    continue
    return tuple(sorted(found))
