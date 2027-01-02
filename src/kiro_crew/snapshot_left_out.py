"""Files an app's redacted copy goes without, and why a Replace can stop because of them.

A file whose content cannot be checked for credentials, such as a picture, stays out of the
copy an app gets (:func:`take_out`), and the copy's manifest names it. A Replace from such a
copy would clear the live file and put nothing in its place, so it stops while the home still
has one (:func:`why_not_replace`). :func:`_report_redacted_bundle` tells the person who
restores such a copy what is not in it.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.pinned_fs import omits_wanted_data
from kiro_crew.snapshot_archive import _safe_name
from kiro_crew.snapshot_components import (
    _AGENT_CONFIG_NAMES,
    _facade,
    archive_member_path,
    is_named_workspace_tree,
)

#: The longest path that any system has: that of Windows.
_LONGEST_NAME = 32_767
#: What a file manager keeps in a folder it has shown, and makes again, as it spells them: an
#: app can have a ``thumbs.db`` of its own.
_VIEW_FILES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini", "Desktop.ini"})
#: What SQLite keeps beside an open database.
_DATABASE_SIDECARS = ("-wal", "-shm", "-journal")
_SQLITE_HEADER = b"SQLite format 3\0"

#: What making and restoring a bundle with ``config`` says of the webhook store: no
#: component carries its connections, their tokens or the watches kept beside them.
EVENT_SOURCES_LEFT_OUT = (
    "Webhook connections and watches (webhooks/) are not in the bundle. On a new machine, "
    "make them again and give each program that posts to one its new token, and its new "
    "signing secret if the connection asks for signatures."
)


@dataclass
class LeftOut:
    """The paths one copy goes without. A folder that could not be read is one path, and
    stands for everything in it: nobody knows how many files that is."""

    names: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.names)

    def as_manifest_entry(self) -> dict[str, Any]:
        return {"left_out_names": sorted(self.names)} if self.names else {}


def bot_files_left_out(*, restoring: bool) -> str:
    """That no component carries what each Bot was given: those files are outside the data
    home (``config.paths.mate_agents_dir``). Said by both commands wherever ``config``, which
    carries the Bots themselves, rides."""
    if restoring:
        return (
            "the tools, MCP servers and skills that each Bot was given, and the approvals you "
            "took back, are not included in this restore. Set them again for each Bot."
        )
    return (
        "The tools, MCP servers and skills that each Bot was given, and the approvals you took "
        "back, are not in this bundle. On another machine, set them again for each Bot."
    )


def _is_sqlite(path: Path) -> bool:
    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
        with os.fdopen(fd, "rb") as file:
            return file.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    except OSError:  # a link, or gone
        return False


def take_out(stage: Path, rels: Iterable[str], left_out: LeftOut) -> None:
    """Remove the files *rels* from *stage* and name them in *left_out*.

    A link is removed itself, never what it names. The log beside a SQLite file goes with it,
    whatever its extension: a log is of no use without its database.
    """
    for rel in rels:
        if not os.path.lexists(stage / rel):
            continue  # went with its database
        logs = _DATABASE_SIDECARS if _is_sqlite(stage / rel) else ()
        for name in (rel, *(rel + tail for tail in logs)):
            path = stage / name
            if os.path.lexists(path) and (path.is_symlink() or not path.is_dir()):
                path.unlink()
                left_out.names.append(name)


def _manifest(snap: Path) -> dict[str, Any]:
    try:
        data = json.loads((snap / "MANIFEST.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def lost_in_staging(stage: Path) -> list[str]:
    """What the build of *stage* was asked to carry and could not, such as a file that it may
    not read. Such a file can still be there: a database rides as a plain copy then. A folder
    there proves nothing, it can be empty."""
    skipped = _manifest(stage).get("skipped")
    entries = [e for e in skipped if isinstance(e, dict)] if isinstance(skipped, list) else []
    paths = {str(e.get("path")) for e in entries if omits_wanted_data(str(e.get("reason")))}
    return sorted(p for p in paths if not os.path.isfile(stage / archive_member_path(p)))


def _redaction_entry(snap: Path) -> dict[str, Any]:
    """What the manifest of the bundle at *snap* says about its redaction, or nothing."""
    info = _manifest(snap).get("redaction")
    return info if isinstance(info, dict) else {}


def read_left_out(snap: Path) -> list[str]:
    """The files that the bundle at *snap* says it goes without.

    The manifest can come from anywhere: a name that is no plain relative path is dropped, a
    manifest that cannot be read names nothing, and no more names count than an archive can
    have members.
    """
    names = _redaction_entry(snap).get("left_out_names")
    limit = _facade()._MAX_ARCHIVE_MEMBERS
    listed = names[:limit] if isinstance(names, list) else []
    return [n for n in listed if isinstance(n, str) and _is_plain(n)]


def brings_no_memory(snap: Path) -> bool:
    """Whether the bundle at *snap* lost its last memory file, or never had one, when files
    were taken out of it."""
    return _redaction_entry(snap).get("without_memory") is True


def never_missed(name: str) -> bool:
    """Whether a Replace cannot lose the file *name*, a path in the home, and a restore brings
    none: a file manager's own, which the system makes again, or an agent setting in a
    workspace, which a restore takes from no bundle and a Replace puts back from the home
    (``snapshot_agent_config``)."""
    first, *rest = PurePosixPath(name).parts
    if name.rpartition("/")[2] in _VIEW_FILES:
        return True
    return (first == "workspace" or is_named_workspace_tree(first)) and any(
        part.casefold() in _AGENT_CONFIG_NAMES for part in rest
    )


def _is_plain(name: str) -> bool:
    if len(name) > _LONGEST_NAME:
        return False  # before it is taken apart
    path = PurePosixPath(name)
    return (
        bool(path.parts)
        and not path.is_absolute()
        and ".." not in path.parts
        and "\0" not in name
        and path.as_posix() == name
    )


def _is_in(home: Path, name: str, path: str) -> bool:
    """Whether *name* is *path* of *home* or lies in it, by what the file system finds there:
    on a volume that ignores case ``workspace/Knowledge`` can be ``workspace/knowledge``."""
    head = PurePosixPath(*PurePosixPath(name).parts[: len(PurePosixPath(path).parts)])
    if head.as_posix() == path:
        return True
    try:
        return os.path.samestat(os.lstat(home / head), os.lstat(home / path))
    except OSError:
        return False


def _brings(snap: Path, path: str) -> bool:
    """Whether the bundle has the file *path* in this very spelling: on a volume that ignores
    case ``travel-journal`` of another machine is not the log of ``Travel``."""
    folder = snap
    try:
        for part in PurePosixPath(path).parts:
            if part not in os.listdir(folder):
                return False
            folder = folder / part
    except OSError:
        return False
    return folder.is_file()


def why_not_replace(snap: Path, home: Path, paths: Iterable[str]) -> str:
    """Why a Replace of *paths*, trees or files, from the bundle at *snap* would lose
    files, or ``""``.

    The bundle names files that it goes without, and *home* still has one of them: whatever
    the file system finds at that path counts, a link too, but not a file that a Replace cannot
    lose (:func:`never_missed`). A name that no Windows file has is not looked up there: it
    could name a share or a drive.
    """
    cleared = list(paths)
    here: dict[str, None] = {}
    for name in read_left_out(snap):
        if platform_compat.IS_WINDOWS and ("\\" in name or ":" in name):
            continue
        # A folder with the name of a file manager's file is somebody's own.
        own = name.rpartition("/")[2] in _VIEW_FILES and os.path.isdir(home / name)
        if never_missed(name) and not own:
            continue
        # A database's log can hold rows that the database does not (``-shm`` holds none). No
        # bundle names it, so it is looked for beside each name, also when the database itself
        # is moved already. A folder is no log, and a file that only ends like one can be in
        # the bundle.
        for tail in ("", "-wal", "-journal"):
            path = name + tail
            try:
                folder = stat.S_ISDIR(os.lstat(home / path).st_mode)
            except (OSError, ValueError):  # not there, or a name that no file has
                continue
            if tail and (folder or _brings(snap, path)):
                continue
            if any(_is_in(home, path, p) for p in cleared):
                here[path] = None
    if not here:
        return ""
    more = f" (+{len(here) - 12} more)" if len(here) > 12 else ""
    return (
        f"This backup goes without {len(here)} path(s) that this home still has, a folder with "
        "everything in it: "
        + ", ".join(_safe_name(n) for n in list(here)[:12])
        + f"{more}. A replace would remove them. Nothing has been changed. Close the programs "
        "that use them, move all of them out of the home, run the replace again, and put them back."
    )


def _report_redacted_bundle(snap: Path) -> None:
    """Tell the operator up front that this bundle's credentials are inert.

    A redacted bundle is structurally sound — the databases open, the JSON parses, the
    trees are complete — so nothing downstream refuses it, and that is deliberate. What it
    is NOT is a bundle you can restore and walk away from: the fields that authenticate
    have been replaced. Saying so here is the difference between an operator who re-enters
    a token and one who spends an evening debugging a bot that will never connect.
    """
    mf = snap / "MANIFEST.json"
    if not mf.is_file():
        return
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    info = data.get("redaction") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not info.get("redacted"):
        return

    print("🛡️  This bundle was REDACTED before it left its host.")
    reps = info.get("replacements")
    if isinstance(reps, dict) and reps:
        total = sum(v for v in reps.values() if isinstance(v, int))
        print(f"   {total} value(s) were replaced across {len(reps)} path(s):")
        for rel, n in sorted(reps.items())[:12]:
            # BOTH halves come out of a manifest this host did not write, so both are
            # escaped. Filtering non-integers while SUMMING does not make the count safe
            # to PRINT: a crafted value here is what repaints the report the operator is
            # reading to decide whether the upload can be trusted.
            print(f"     {_safe_name(rel)}: {_safe_name(str(n))}")
    dropped = info.get("dropped")
    if isinstance(dropped, list) and dropped:
        print(
            "   Left out entirely: " + ", ".join(_safe_name(d) for d in sorted(map(str, dropped)))
        )
    if names := read_left_out(snap):
        print(
            f"   {_safe_name(str(len(names)))} path(s) could not be read or checked for "
            "credentials and are not in this copy, a folder with everything in it:"
        )
        for name in names[:12]:
            print(f"     {_safe_name(name)}")
        if len(names) > 12:
            print(f"     (+{_safe_name(str(len(names) - 12))} more)")
        print("   A replace stops while this home still has one of them in a folder it clears.")
    without_memory = brings_no_memory(snap)
    if without_memory:
        print("   This copy brings no memory.")
    rebuild = info.get("indexes_needing_rebuild")
    if isinstance(rebuild, list) and rebuild:
        print(
            "   Search index(es) absent and will need rebuilding: "
            + ", ".join(_safe_name(d) for d in sorted(map(str, rebuild)))
        )
    kept = "settings" if without_memory else "memory and settings"
    print(
        "   Your " + kept + " restore normally; anything that AUTHENTICATES does not. "
        "Re-enter those credentials after restoring."
    )
