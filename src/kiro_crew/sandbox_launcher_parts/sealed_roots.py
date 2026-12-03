"""The checks the namespace launcher runs once its masks are placed and its stage retired.

One of the launcher program's parts (see :mod:`kiro_crew.sandbox_launcher_parts`). Below its
marker line this file is the program's text from ``confirm_sealed_roots`` to
``confirm_crew_home_aliases``: confirming every sealed root is its read-only stand-in with its
windows intact, the mount report a test can ask for, and the crew-home alias check after the
masks. A new check that runs after ``place_masks`` and before the exec lockdown goes here.
"""

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.sandbox_launcher_program import (
        _reach_stand_in,
    )


# -- the launcher program continues below this line --
def confirm_sealed_roots(launch):
    """Refuse unless every sealed root is its read-only stand-in, with its windows, and no writable path reaches it.

    Runs after :func:`retire_stand_in_stage`, once nothing else mounts or detaches, so no
    later step can change what it confirms. Ordering, the hold and the re-attach keep each
    root sealed around its windows on top of every mask that contains it, and
    :func:`_close_stand_in_source` closes a stand-in's own entry on a host-visible root;
    this is the check that refuses when any of them was defeated, for instance by a link
    swapped and put back while the containment spellings were read.

    Each such root a mask was placed on is opened by its name, following links, as the
    child will reach it (:func:`_reach_stand_in`). It must be the stand-in this spawn
    mounted there, on a read-only mount, and each window bound under it must still be the
    directory staged for that window. Then the stand-in's own host path
    (``stand_in_sources``) must give no writable way in: its entry was covered, and the
    path, if it still reaches the stand-in (a stage that did not detach, or a host root),
    is read-only. Any mismatch ends the spawn: a write there would succeed and be lost with
    the namespace.
    """
    for _root in launch.seal_windowed_masks:
        _root = _root.rstrip("/")
        _want = launch.masked_names.get(_root)
        if _want is None:
            continue
        _fd = _reach_stand_in(_root, _want)
        if _fd is None:
            sys.exit(
                "sandbox: BLOCKED -- the sealed root %s is not the sealed stand-in this spawn "
                "mounted there now that every mask is placed, so a later mask or another "
                "process covered it and a write under it would be lost. Lower agent.sandbox "
                "to run without this control deliberately." % _root
            )
        try:
            _read_only = bool(os.fstatvfs(_fd).f_flag & os.ST_RDONLY)
        except OSError as exc:
            sys.exit(
                "sandbox: BLOCKED -- cannot read the mount flags of the sealed root %s (%s), "
                "so its seal could not be confirmed. Lower agent.sandbox to run without this "
                "control deliberately." % (_root, exc)
            )
        finally:
            os.close(_fd)
        if not _read_only:
            sys.exit(
                "sandbox: BLOCKED -- the sealed root %s is not on a read-only mount now that "
                "every mask is placed, so a write under it would succeed and be lost. Lower "
                "agent.sandbox to run without this control deliberately." % _root
            )
        for _window in sorted(launch.bound_windows):
            if not _window.startswith(_root + "/"):
                continue
            _window_st = None
            try:
                _window_st = os.stat(_window)
            except OSError as exc:
                _why = exc.strerror
            else:
                _why = "it is a different object"
            if (
                _window_st is None
                or (_window_st.st_dev, _window_st.st_ino) != launch.staged_window_ids[_window]
            ):
                sys.exit(
                    "sandbox: BLOCKED -- the window %s under the sealed root %s is not the "
                    "directory this spawn bound there (%s), so the agent's own writes there "
                    "would be lost. Lower agent.sandbox to run without this control "
                    "deliberately." % (_window, _root, _why)
                )
        _confirm_no_writable_source(launch, _root, _want)


def _confirm_no_writable_source(launch, root, stand_in_id):
    """Refuse when the stand-in of the sealed root *root* is still writable through its own host path."""
    _recorded = launch.stand_in_sources.get(root)
    if _recorded is None or _recorded[1] == "open":
        sys.exit(
            "sandbox: BLOCKED -- the stand-in of the sealed root %s was made at %s and that "
            "entry was not closed, so it is a writable second path to the root and a write "
            "there would be lost. Lower agent.sandbox to run without this control "
            "deliberately." % (root, _recorded[0] if _recorded else "an unrecorded path")
        )
    _source = _recorded[0]
    _fd = _reach_stand_in(_source, stand_in_id)
    if _fd is None:
        return
    try:
        _read_only = bool(os.fstatvfs(_fd).f_flag & os.ST_RDONLY)
    except OSError as exc:
        sys.exit(
            "sandbox: BLOCKED -- cannot read the mount flags of %s, where this spawn made the "
            "stand-in of the sealed root %s (%s), so it could not be confirmed read-only. "
            "Lower agent.sandbox to run without this control deliberately." % (_source, root, exc)
        )
    finally:
        os.close(_fd)
    if not _read_only:
        sys.exit(
            "sandbox: BLOCKED -- %s, where this spawn made the stand-in of the sealed root %s, "
            "still reaches it on a writable mount, so a write there would be lost. Lower "
            "agent.sandbox to run without this control deliberately." % (_source, root)
        )


def report_mount_view(launch):
    """Write to stderr what the sealed roots, their windows and the stand-ins' places reach.

    For the real-kernel tests: it runs only when the environment sets
    ``KIROCREW_SANDBOX_MOUNT_REPORT=1``, and reads and decides nothing otherwise.
    :func:`run_child` calls it once the mounts are built or as a stage refuses, so one
    failed run shows, from inside this namespace, which mount each path reaches. The paths
    are each sealed root and each window under it, each sealed stand-in's own entry, the
    directory holding that entry (the stage, or the stand-in root when the stage was
    refused) and the directory above it. Each path gets a line with its ``statvfs`` flags
    and ``stat`` identity, followed by every ``/proc/self/mountinfo`` line whose mount point
    is one of the paths, above one or below one.
    """
    if launch.environ.get("KIROCREW_SANDBOX_MOUNT_REPORT") != "1":
        return
    _paths = []
    for _root in sorted(launch.seal_windowed_masks):
        _root = _root.rstrip("/")
        _paths.append(_root)
        _paths.extend(w for w in sorted(launch.private_dirs) if w.startswith(_root + "/"))
        _recorded = launch.stand_in_sources.get(_root)
        if _recorded is not None:
            _entry = _recorded[0]
            _paths.extend(
                (_entry, os.path.dirname(_entry), os.path.dirname(os.path.dirname(_entry)))
            )
    if launch.stand_in_stage is not None:
        _paths.append(launch.stand_in_stage[1])
    _paths = list(dict.fromkeys(os.path.normpath(p) for p in _paths))
    _lines = []
    for _path in _paths:
        try:
            _flags = os.statvfs(_path).f_flag
            _st = os.stat(_path)
        except OSError as exc:
            _seen = "errno %s (%s)" % (exc.errno, exc.strerror)
        else:
            _bits = (
                ("ro", os.ST_RDONLY),
                ("nosuid", os.ST_NOSUID),
                ("nodev", os.ST_NODEV),
                ("noexec", os.ST_NOEXEC),
            )
            _names = [name for name, bit in _bits if _flags & bit]
            _seen = "statvfs %s, dev:ino %d:%d" % (",".join(_names) or "rw", _st.st_dev, _st.st_ino)
        _lines.append("sandbox mount report -- %s: %s" % (_path, _seen))
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as fh:
            _mounts = fh.read().splitlines()
    except OSError as exc:
        _mounts = []
        _lines.append("sandbox mount report -- /proc/self/mountinfo: %s" % exc.strerror)
    for _line in _mounts:
        _fields = _line.split(" ")
        if len(_fields) < 5:
            continue
        _point = _fields[4]
        for _escaped, _char in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
            _point = _point.replace(_escaped, _char)
        _above = _point.rstrip("/") + "/"
        if any(p == _point or p.startswith(_above) or _point.startswith(p + "/") for p in _paths):
            _lines.append("sandbox mount report -- mountinfo %s" % _line)
    sys.stderr.write("".join(line + "\n" for line in _lines))
    sys.stderr.flush()


def confirm_crew_home_aliases(launch):
    """Refuse unless every crew-home alias still names the data home now that the masks are placed.

    The pre-mount check ran BEFORE the hiding mounts, and a writer who re-aims the home
    link between that read and the mounts leaves the alias reaching the original data
    home while every folded rule landed on the canonical spelling. Every hiding mount is
    placed by now, so each alias is resolved once more and must still name the canonical
    path: the masks sit on that path's entries, and an alias whose components lead there
    reads them exactly as the canonical does. Resolution again, not identity -- a second
    mount of the data home would match by ``(st_dev, st_ino)`` while carrying none of the
    masks. The canonical is resolved too: it is the passes' spelling, not a resolved one.
    """
    for _alias, _canonical, _alias_dev, _alias_ino in launch.crew_home_aliases:
        try:
            _canonical_resolved = os.path.realpath(_canonical, strict=True)
            _alias_resolved = os.path.realpath(_alias, strict=True)
        except OSError as _alias_exc:
            sys.exit(
                "sandbox: BLOCKED -- %s reached the data home %s when this spawn was "
                "prepared and cannot be read back after masking (%s), so the folded "
                "rules cannot be confirmed to cover what the alias reaches. Lower "
                "agent.sandbox to run without this control deliberately."
                % (_alias, _canonical, _alias_exc)
            )
        if _alias_resolved != _canonical_resolved:
            sys.exit(
                "sandbox: BLOCKED -- %s reached the data home %s when this spawn was "
                "prepared and resolves to %s now that the masks are placed, so the "
                "rules folded onto the data home leave what the alias reaches "
                "unmasked. Another process re-aimed that name while this sandbox was "
                "being built. Lower agent.sandbox to run without this control "
                "deliberately." % (_alias, _canonical, _alias_resolved)
            )
