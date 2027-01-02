"""``upload {ref, path, via}``: give a page local files.

``path`` is one entry or a list of up to :data:`UPLOAD_MAX_FILES`. An entry is the
absolute path of a file, of a folder, or a glob pattern (``*``, ``?``, ``[``) over
files; a leading ``~/`` is the user's home. ``via`` says how the page takes them:

* ``input`` (the default): *ref* is a visible, enabled ``<input type=file>`` (the
  walker's ``fileInput``), set with CDP ``DOM.setFileInputFiles``
  (``helper_worker._local_set_files``), which fires the page's own ``input`` and
  ``change`` events;
* ``chooser``: *ref* is clicked with file-chooser interception on, and the chooser
  the click opens is answered (``helper_worker._local_chooser_files``), for a button
  over a hidden input or an input the page makes on the fly;
* ``drop``: the files are dropped on *ref* (``helper_worker._local_drop_files``),
  for a drop zone with no input.

Neither of the last two delivers into a frame from another page: a chooser that
opens in one, or a drop point over one, is ``frame_refused``. ``input`` does, by the
field's own frame ref (:func:`_give_frame`), and the files are then for that frame's
site: the card names it, and a site grant or an Allow counts for it, not for the page
around it (:func:`frame_of`).

A folder goes to a drop zone, where the page gets its files under their paths inside
it, or to a folder field (``webkitdirectory``, the walker's ``directory``), where each
file's ``webkitRelativePath`` is ``<folder>/<path inside>``; a plain field and a
chooser refuse one (``_fits``). The browser lists the staged folder into the field
itself, and a field whose own ``input`` event never fires is
``folder_field_unsupported``, nothing reported sent. A glob gives its matching files,
as if each were listed.

The gateway and the browser run outside the agent's sandbox, so the chat's own side
expands the entries and reads the files (:func:`pack`), and what it cannot open is not
sent. Each file is read with ``hooks.open_file_nolink`` (one descriptor, refused unless
it is a regular file with one link whose OPENED real path is outside every sensitive
location) into a sealed copy (``upload_copy``). The gateway puts that copy in a staging
leaf the agent cannot read or write (``OpContext.upload_dir``, under the hidden IPC
leaf), and the browser gets the staged files. Before the read, :func:`_check_path` names
the refusal: absolute, the shared path screen, one regular file by ``lstat`` (not a
link, a folder or a device), at most :data:`UPLOAD_MAX_BYTES`.

The one file the gateway reads itself is in a folder the strict sandbox hides, once the
person allowed it on a card that says so (:func:`_files`).

Inside a folder or a glob's matches, dot entries, links and anything not a
regular file are skipped (counted in ``skipped``), never followed; a protected file
or folder refuses the whole call, naming that folder, never a child of it. With no
card (a person's act site grant, or a chat that trusts all tools or that YOLO
reaches: ``OpContext.upload_strict``) a path in the strict
sandbox's hidden folders answers ``needs_card``, and the route asks on the card. One call is at most :data:`UPLOAD_MAX_TREE_FILES` files and
:data:`UPLOAD_MAX_BYTES` together, and a folder walk reads at most
:data:`UPLOAD_MAX_WALK` entries. Two delivered names that differ only by case are
refused. A list stays under ``path`` so the tool gate's path keystone, which reads
every string under ``path``, judges each entry before the card.

Every attempt that reaches the path check writes one SEL row per file (per entry
when it is refused before expansion): the path, the size and an outcome word, never
the content. ``ops._upload`` reaches this module by a call-time import.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import glob
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew import browser_host_trust
from kiro_crew.browser_harness import frame_check
from kiro_crew.browser_harness import ops as _ops
from kiro_crew.browser_harness import pointer_ops, upload_copy
from kiro_crew.browser_harness.daemon_line import expression_fits
from kiro_crew.browser_harness.frames import FrameOps, split_frame_ref
from kiro_crew.mcp_sent_file import NOT_OPENED_HINT, not_copied_hint
from kiro_crew.platform_compat import lstat_is_name_surrogate

logger = logging.getLogger(__name__)

#: Largest total one ``upload`` sends. The browser reads the files itself, so the bound is
#: the copy that is made on the way (``upload_copy``): the chat's side has
#: ``mcp_sent_file._COPY_TIMEOUT_SECS`` (20 s) to read and seal it, which 200 MiB meets on a
#: disk that gives 10 MiB/s, and for a moment it stands on the disk three times.
#: shortcut: one fixed cap; make it a setting if real apps need larger files.
UPLOAD_MAX_BYTES = 200 * 1024 * 1024
#: Most entries in ``path``: as many as the files one call sends at most.
UPLOAD_MAX_FILES = 100
#: Most files one call sends once folders and globs are expanded
#: (``helper_worker._MAX_FILES`` is the same, kept equal by a test).
UPLOAD_MAX_TREE_FILES = 100
#: Most folder entries one call walks, files and folders together.
UPLOAD_MAX_WALK = 10_000
#: Deepest folder one call walks into. Far past a real project tree, and well inside
#: the stack of every recursive step the staged copy later meets (``shutil.rmtree``).
UPLOAD_MAX_DEPTH = 64
#: Staged copies kept for the page to read when its form submits: the newest
#: :data:`UPLOAD_KEEP`, none older than :data:`UPLOAD_KEEP_S`. Those older than
#: :data:`UPLOAD_FRESH_S` are together at most :data:`UPLOAD_KEEP_BYTES`, what 20 uploads of
#: 25 MiB took before one could be larger. A younger one has its form open or is still on its
#: way to the page: it is neither dropped nor counted for its size.
UPLOAD_KEEP = 20
UPLOAD_KEEP_BYTES = 500 * 1024 * 1024
UPLOAD_KEEP_S = 24 * 3600
UPLOAD_FRESH_S = 600
#: The three ways a page takes files.
VIAS = ("input", "chooser", "drop")


class _PathRefused(Exception):
    def __init__(self, code: str, error: str) -> None:
        super().__init__(code)
        self.code = code
        self.error = error


@dataclass
class _Group:
    """One thing the browser is handed: a file, or a folder of files.

    *name* is what the page sees at the top; *files* is ``(source, path under the
    group)``, the path being ``name`` itself for a file.
    """

    name: str
    folder: bool
    files: list[tuple[str, str]] = field(default_factory=list)
    #: Each file's size in the chat's copy; empty when the gateway reads the files.
    sizes: list[int] = field(default_factory=list)


def _audit(path: str, size: int | None, outcome: str) -> None:
    """SEL row: the path, its size and an outcome word. Never the file's content."""
    try:
        from kiro_crew.sel import sel

        resource = f"path={path}" + (f" size={size}" if size is not None else "")
        sel().log_api_access(
            caller="browser",
            operation="browser.upload",
            outcome=outcome,
            source="browser",
            resources=resource,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the op
        logger.debug("browser upload audit failed", exc_info=True)


_REFUSED_TEXT = (
    "{} is a protected location, has another hard link or changed while it was checked; "
    "it is not uploaded"
)
_ALONE_HINT = "Upload files from a folder the sandbox hides in a call of their own."
_ENTRIES_TEXT = f"`path` is one absolute path or a list of 1 to {UPLOAD_MAX_FILES}"


def _too_large() -> _PathRefused:
    return _PathRefused(
        "file_too_large", f"the files come to more than {UPLOAD_MAX_BYTES // 2**20} MiB"
    )


def _not_copied(token: str) -> _PathRefused:
    """The gateway has no copy it can use for *token*, which says nothing about the files."""
    return _PathRefused(
        "not_copied", f"the files could not be copied for the upload. {not_copied_hint(token)}"
    )


#: The refusal an upload with no card answers for a strict-hidden path: the op
#: route turns it into the person's card (``browser_ops.run_browser_op``).
NEEDS_CARD = "needs_card"


def _folded(path: str) -> str:
    return os.path.normcase(path).casefold()


#: The kernel's own views: ``/proc/self/environ`` is a regular-looking file that holds
#: the gateway's environment. Never sent without a card.
_PSEUDO_FS: tuple[str, ...] = () if os.name == "nt" else ("/proc", "/sys", "/dev")

#: gh's and gcloud's Windows folders, under ``%APPDATA%`` when it is an absolute path.
_APPDATA_HIDDEN: tuple[str, ...] = ("GitHub CLI", "gcloud")


def _real_text(path: str) -> str | None:
    """*path*, which an open descriptor named, in the one spelling the folder check
    compares; ``None`` when its text alone cannot place it. Never touches the disk."""
    from kiro_crew import hooks

    if os.sep == "\\":
        path = path.replace("/", "\\")
        if path[:8].upper() == "\\\\?\\UNC\\":
            path = "\\\\" + path[8:]
        path = hooks._fold_extended_length_local(path)
        if path[:4] in ("\\\\?\\", "\\\\.\\") or not os.path.splitdrive(path)[0]:
            return None
    return path if os.path.isabs(path) and ".." not in path.split(os.sep) else None


def _strict_hidden(path: str, *, real: bool = False) -> bool:
    """Whether *path* is in a folder the strict sandbox hides (``strict_dirs()``), in
    gh's or gcloud's Windows folder (:data:`_APPDATA_HIDDEN`), or in a kernel pseudo
    file system (:data:`_PSEUDO_FS`).

    The floor's own sensitive list fences only some files of those folders (a
    ``~/.config/gh`` token, a ``~/.docker`` or ``~/.kube`` file beside the config),
    and the card is the person's check on the rest; an upload with no card has none.
    Both sides are taken as spelled and as resolved (a home that is itself a link,
    a link on the way), and compared without case, as the floor compares. The
    strict list is the platform seam's, so an edition that hides more refuses more.
    *real* is a path an open descriptor already named: it is compared as text and never
    resolved, since on Windows resolving a share's path opens a connection to that host.
    One its text cannot place (:func:`_real_text`) counts as hidden.
    """
    from kiro_crew.sandbox_tiers import _sandbox_policy

    home = os.path.expanduser("~")
    if real:
        text = _real_text(path)
        if text is None:
            return True
        # Not ``abspath``: Windows' own rewrites a name such as ``NUL`` to the device.
        seen = {_folded(os.path.normpath(text))}
    else:
        seen = {_folded(os.path.abspath(path)), _folded(os.path.realpath(path))}
    roots = [os.path.join(home, rel) for rel in _sandbox_policy().strict_dirs()]
    appdata = os.environ.get("APPDATA", "")
    if os.path.isabs(appdata):
        roots += [os.path.join(appdata, leaf) for leaf in _APPDATA_HIDDEN]
    for root in [*roots, *_PSEUDO_FS]:
        for base in {_folded(os.path.abspath(root)), _folded(os.path.realpath(root))}:
            if any(c == base or c.startswith(base + os.sep) for c in seen):
                return True
    return False


def _needs_card(path: str) -> _PathRefused:
    return _PathRefused(
        NEEDS_CARD,
        f"{path} is in a folder the agent's sandbox hides, so a site grant does not cover it; "
        "the user is asked on a card",
    )


def _screen(path: str, *, strict: bool = False) -> None:
    """The shared path screen, before any probe of the disk: on Windows an ``lstat``
    of a UNC path would already open a connection to that host. *strict* (an upload
    with no card) also refuses the strict sandbox's hidden folders."""
    from kiro_crew import hooks

    if hooks.validate_file_path(path) is None:
        raise _PathRefused(
            "path_refused", f"{path} is a protected or network location; it is not uploaded"
        )
    if strict and _strict_hidden(path):
        raise _needs_card(path)


def _check_path(path: Any, *, strict: bool = False) -> str:
    """The path as given, once :func:`os.lstat` finds one regular file there.

    Only the refusal WORD comes from here: the decision on what is copied is
    ``hooks.safe_copy_file_nolink``'s, made again on the descriptor it opens. A
    folder is ``path_not_file`` on every OS because ``lstat`` judges it before any
    open (on Windows ``os.open`` on a folder fails with ``EACCES``).
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _PathRefused("bad_path", "upload needs `path`: the absolute path of a file")
    if not os.path.isabs(path):
        raise _PathRefused("bad_path", f"`path` must be absolute: {path!r}")
    _screen(path, strict=strict)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise _PathRefused("path_missing", f"no file at {path}") from None
    except (OSError, ValueError):
        raise _PathRefused("path_unreadable", f"{path} could not be read") from None
    if stat.S_ISLNK(info.st_mode):
        raise _PathRefused("path_symlink", f"{path} is a link; give the file itself")
    if stat.S_ISDIR(info.st_mode):
        raise _PathRefused("path_not_file", f"{path} is a folder")
    if not stat.S_ISREG(info.st_mode):
        raise _PathRefused("path_not_file", f"{path} is not a regular file")
    if info.st_size > UPLOAD_MAX_BYTES:
        raise _PathRefused(
            "file_too_large", f"{path} is {info.st_size} bytes; the limit is {UPLOAD_MAX_BYTES}"
        )
    if not os.access(path, os.R_OK):
        raise _PathRefused("path_unreadable", f"{path} could not be read")
    return path


def _entry_path(entry: Any) -> str:
    """*entry* with a leading ``~`` expanded; refused unless it is then absolute."""
    if not isinstance(entry, str) or not entry or "\x00" in entry:
        raise _PathRefused("bad_path", "each `path` entry is an absolute path or a glob")
    path = os.path.expanduser(entry) if entry.startswith("~") else entry
    if not os.path.isabs(path):
        raise _PathRefused("bad_path", f"`path` must be absolute: {entry!r}")
    return path


class _Walk:
    """One call's expansion: what it found, what it skipped, and its caps.

    Folders and globs share it, so both follow one rule: a dot entry, a link (or a
    Windows junction) and anything not a regular file or folder is skipped and
    counted, never followed; every folder is screened before it is listed, so a
    refusal names that folder and never a child of it; at most
    :data:`UPLOAD_MAX_WALK` entries are read, :data:`UPLOAD_MAX_TREE_FILES` files
    kept and :data:`UPLOAD_MAX_BYTES` counted (by ``lstat``, before any copy).
    """

    def __init__(self, strict: bool, read_allowed: Callable[[str], bool]) -> None:
        self.strict = strict
        self.read_allowed = read_allowed
        self.seen = 0
        self.skipped = 0
        self.files = 0
        self.bytes = 0

    def _allowed(self, path: str) -> None:
        """Refuse *path*, naming nothing, unless this session may read it.

        Asked before any other check of *path*, so no later refusal can name a file
        or folder (or its size) under a path the policy denies.
        """
        if not self.read_allowed(path):
            raise _PathRefused(
                "path_refused", "the policy does not let this session read part of what was named"
            )

    def keep(self, path: str) -> str:
        """Check *path* as one file and count it against the caps."""
        self._allowed(path)
        _check_path(path, strict=self.strict)
        self.files += 1
        if self.files > UPLOAD_MAX_TREE_FILES:
            raise _PathRefused(
                "too_many_files", f"that is more than {UPLOAD_MAX_TREE_FILES} files; pick fewer"
            )
        try:
            self.bytes += os.lstat(path).st_size
        except OSError:
            # Gone or swapped since the check above.
            raise _PathRefused("path_missing", f"no file at {path}") from None
        if self.bytes > UPLOAD_MAX_BYTES:
            raise _too_large()
        return path

    def _listing(self, folder: str) -> list[str]:
        """The names in *folder*, sorted, once it passes the policy and the screen."""
        self._allowed(folder)
        _screen(folder, strict=self.strict)
        names: list[str] = []
        try:
            with os.scandir(folder) as listing:
                for entry in listing:
                    # Charged as read, so a huge folder stops here, not after a full listing.
                    self.seen += 1
                    if self.seen > UPLOAD_MAX_WALK:
                        raise _PathRefused(
                            "too_many_files", f"that reads more than {UPLOAD_MAX_WALK} entries"
                        )
                    names.append(entry.name)
        except OSError:
            raise _PathRefused("path_unreadable", f"{folder} could not be read") from None
        return sorted(names)

    def collect(
        self, folder: str, rel: str, segments: list[str] | None, out: list[tuple[str, str]]
    ) -> None:
        """Add the files under *folder* (every one, or those *segments* match) to *out*.

        Depth-first in name order, on a stack of its own rather than Python's, at most
        :data:`UPLOAD_MAX_DEPTH` folders deep.
        """
        stack = [(folder, rel, segments, iter(self._listing(folder)))]
        while stack:
            here, here_rel, here_segments, names = stack[-1]
            name = next(names, None)
            if name is None:
                stack.pop()
                continue
            if here_segments is not None and not fnmatch.fnmatchcase(name, here_segments[0]):
                continue
            full = os.path.join(here, name)
            try:
                info = os.lstat(full)
            except OSError:
                self.skipped += 1
                continue
            mode = info.st_mode
            if name.startswith(".") or stat.S_ISLNK(mode) or lstat_is_name_surrogate(info):
                self.skipped += 1
                continue
            deeper = here_segments is not None and len(here_segments) > 1
            if stat.S_ISDIR(mode):
                if here_segments is None or deeper:
                    self._allowed(full)
                    if len(stack) >= UPLOAD_MAX_DEPTH:
                        raise _PathRefused(
                            "too_deep", f"{full} is more than {UPLOAD_MAX_DEPTH} folders deep"
                        )
                    rest = None if here_segments is None else here_segments[1:]
                    sub_rel = os.path.join(here_rel, name)
                    stack.append((full, sub_rel, rest, iter(self._listing(full))))
                else:
                    self.skipped += 1  # a folder a glob's last part matched
            elif not stat.S_ISREG(mode):
                self.skipped += 1
            elif not deeper:
                out.append((self.keep(full), os.path.join(here_rel, name)))


def _climbs_after_a_pattern(path: str) -> bool:
    """Whether a ``..`` part follows a part with ``*``, ``?`` or ``[`` in *path*.

    Such a ``..`` cancels a pattern part (Windows folds ``x*\\..`` away as it opens
    a path), so the walk would list a folder the card never showed. A ``..`` that
    follows only literal parts names a real folder and is left alone.
    """
    seen_magic = False
    for part in re.split(r"[\\/]", path):
        if part == ".." and seen_magic:
            return True
        seen_magic = seen_magic or glob.has_magic(part)
    return False


def _glob_parts(pattern: str) -> tuple[str, list[str]]:
    """The fixed folder a glob starts from, and the patterns of the parts after it."""
    # On Windows ``normpath`` turns ``C:/Users/u/*.png`` into one separator, and the
    # drive and root stay one anchor, so ``C:/*.png`` starts at ``C:\``, not ``C:``.
    # Windows folds ``..`` the same way when it opens a path. POSIX does not: there
    # ``link/..`` is the link target's parent, so the prefix is kept as written.
    norm = os.path.normpath(pattern) if os.name == "nt" else pattern
    drive, rest = os.path.splitdrive(norm)
    anchor = drive + (os.sep if rest.startswith(os.sep) else "")
    parts = [part for part in rest.split(os.sep) if part and part != "."]
    fixed: list[str] = []
    while parts and not glob.has_magic(parts[0]):
        fixed.append(parts.pop(0))
    if not parts:
        raise _PathRefused("bad_path", "the pattern names no file; give the folder itself")
    if any(part == "**" for part in parts):
        raise _PathRefused("bad_path", "`**` is not supported; give a folder to send it all")
    return os.path.join(anchor, *fixed) if fixed else (anchor or os.sep), parts


def _folder_root(path: str) -> None:
    """Refuse *path* as a place to list unless it is a real folder, not a link."""
    _screen(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise _PathRefused("path_missing", f"nothing at {path}") from None
    except (OSError, ValueError):
        raise _PathRefused("path_unreadable", f"{path} could not be read") from None
    if stat.S_ISLNK(info.st_mode) or lstat_is_name_surrogate(info):
        raise _PathRefused("path_symlink", f"{path} is a link; give the folder itself")
    if not stat.S_ISDIR(info.st_mode):
        raise _PathRefused("path_not_file", f"{path} is not a folder")


def expand(
    entries: list[Any],
    *,
    strict: bool = False,
    read_allowed: Callable[[str], bool] = lambda _path: True,
) -> tuple[list[_Group], int]:
    """The groups *entries* name, and how many folder or glob entries were skipped.

    *strict* is an upload with no card (:func:`_strict_hidden`). Raises
    :class:`_PathRefused` before anything is copied.
    """
    walk = _Walk(strict, read_allowed)
    groups: list[_Group] = []
    for entry in entries:
        path = _entry_path(entry)
        if _climbs_after_a_pattern(path) and (os.name == "nt" or not os.path.lexists(path)):
            # Before the literal check on Windows: it folds ``x*\..`` away when it opens
            # a path, leaving a folder the card never showed. POSIX resolves ``..`` on
            # the real folder, so an existing ``exports [2026]/../a.pdf`` is that file.
            raise _PathRefused(
                "bad_path", "a pattern may not climb with `..`; give the folder itself"
            )
        _screen(path, strict=strict)
        # A path that exists is taken as itself: a file named ``photo [1].png`` is
        # that file, never the pattern its brackets spell.
        if glob.has_magic(path) and not os.path.lexists(path):
            top, segments = _glob_parts(path)
            _folder_root(top)
            found: list[tuple[str, str]] = []
            walk.collect(top, "", segments, found)
            if not found:
                raise _PathRefused("no_match", f"no file matches {entry}")
            groups.extend(_Group(Path(src).name, False, [(src, "")]) for src, _rel in found)
            continue
        try:
            info = os.lstat(path)
        except OSError:
            info = None  # the file check below names the refusal
        if info is not None and lstat_is_name_surrogate(info):
            raise _PathRefused("path_symlink", f"{path} is a link; give the folder itself")
        if info is not None and stat.S_ISDIR(info.st_mode):
            name = os.path.basename(os.path.normpath(path)) or "folder"
            files: list[tuple[str, str]] = []
            walk.collect(path, name, None, files)
            if not files:
                raise _PathRefused("no_match", f"{entry} holds no file to send")
            # The staging disk may be case-insensitive or normalize Unicode where the
            # source is not: one copy would then replace another, or two folders merge.
            if _aliased(rel for _src, rel in files):
                raise _PathRefused(
                    "duplicate_name", f"{entry} holds two files whose names differ only by case"
                )
            groups.append(_Group(name, True, files))
            continue
        checked = walk.keep(path)
        groups.append(_Group(Path(checked).name or "upload", False, [(checked, "")]))
    # Compared without case, so the page never sees two things under one name.
    names = [g.name.casefold() for g in groups]
    if len(set(names)) != len(names):
        raise _PathRefused("duplicate_name", "two of the files or folders have the same name")
    return groups, walk.skipped


def _aliased(rels: Any) -> bool:
    """Whether two of the paths *rels*, or two of their folders, are one name once
    case and Unicode are folded."""
    seen: dict[str, str] = {}
    for rel in rels:
        parts = Path(rel).parts
        for end in range(1, len(parts) + 1):
            spelled = os.path.join(*parts[:end])
            folded = unicodedata.normalize("NFC", spelled).casefold()
            if seen.setdefault(folded, spelled) != spelled:
                return True
    return False


def _owner_only_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    try:
        # 0o700 is owner-only, the tightest mode a directory the owner reads can have.
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(directory, 0o700)
    except OSError:  # pragma: no cover - Windows ACLs
        pass


def prune_by_size(upload_dir: Path) -> None:
    """After a copy reached its page: the copies kept are bounded by size too."""
    _prune(upload_dir, time.time(), staging=False)


def prune_behind(upload_dir: Path) -> None:
    """Now, and again once the newest copy is too old to be kept for its open form alone.
    After an upload, and as the gateway starts, since the timer ends with the one before."""
    loop = asyncio.get_running_loop()

    def prune() -> None:
        loop.run_in_executor(None, prune_by_size, upload_dir)

    prune()
    loop.call_later(UPLOAD_FRESH_S + 1, prune)


def _prune(upload_dir: Path, now: float, *, staging: bool = True) -> None:
    """Drop staged copies past :data:`UPLOAD_KEEP_S`, then all but the newest few, by count
    and by size. *staging*: before a copy is made, which needs one place and keeps every
    earlier copy whatever its size, as the copy may fail."""
    try:
        entries = sorted(
            (p for p in upload_dir.iterdir() if p.is_dir() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    total = 0
    for index, entry in enumerate(entries):
        try:
            age = now - entry.stat().st_mtime
            if not staging and age > UPLOAD_FRESH_S:
                found = (f.lstat() for f in entry.rglob("*"))
                total += sum(f.st_size for f in found if stat.S_ISREG(f.st_mode))
            full = index >= UPLOAD_KEEP - staging or total > UPLOAD_KEEP_BYTES
            # shortcut: a form left unsubmitted past the later uploads that fill either
            # bound loses its copy.
            if full or age > UPLOAD_KEEP_S:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


@dataclass
class Staged:
    """What :func:`stage` made: the paths the browser gets, and each file's copy."""

    folder: Path
    deliver: list[Path]
    #: ``(source as given, copy, size)`` per file.
    files: list[tuple[str, Path, int]]
    has_folder: bool


def _pour(path: str, write: Callable[[bytes], object], room: int) -> tuple[int, str]:
    """Write the file at *path* in pieces, at most *room* bytes: its size, and the real
    path of the file that was opened."""
    from kiro_crew import hooks

    opened = hooks.open_file_nolink(path, links_only=True)
    if opened is None:
        raise _PathRefused("path_refused", _REFUSED_TEXT.format(path))
    size = 0
    try:
        while chunk := os.read(opened[0], 1 << 20):
            size += len(chunk)
            if size > room:
                raise _too_large()
            write(chunk)
    finally:
        os.close(opened[0])
    return size, opened[1]


def pack(token: str, args: dict[str, Any]) -> None:
    """In the chat: seal a copy of the files *args* names, or the refusal, under *token*."""
    asked: list[str] = []
    opened: list[str] = []

    def note(path: str) -> bool:
        asked.append(path)
        return True

    def pour(write: Callable[[bytes], object]) -> dict[str, Any]:
        try:
            entries = _entries(args)
            if entries is None:
                raise _PathRefused("bad_path", _ENTRIES_TEXT)
            # The policy is the gateway's to ask, of every path the walk looked at.
            groups, skipped = expand(entries, read_allowed=note)
            room = UPLOAD_MAX_BYTES
            for group in groups:
                for source, _rel in group.files:
                    size, real = _pour(source, write, room)
                    group.sizes.append(size)
                    opened.append(real)
                    room -= size
        except _PathRefused as exc:
            return {"code": exc.code, "error": exc.error, "asked": asked}
        listed = {"groups": [asdict(g) for g in groups], "skipped": skipped}
        return {**listed, "asked": asked, "opened": opened}

    upload_copy.write(token, pour)


def _groups(listed: dict[str, Any]) -> list[_Group]:
    """The groups in a chat's list. ``ValueError`` unless each name stays in its folder."""
    groups = [_Group(**group) for group in listed["groups"]]
    sizes = [size for group in groups for size in group.sizes]
    if not groups or len(sizes) > UPLOAD_MAX_TREE_FILES or sum(sizes) > UPLOAD_MAX_BYTES:
        raise ValueError("no files, or too many")
    for group in groups:
        for (source, rel), size in zip(group.files, group.sizes, strict=True):
            parts = Path(rel if group.folder else group.name).parts
            if (
                parts[:1] != (group.name,)
                or ".." in parts
                or Path(group.name).anchor
                or not (group.folder or rel == "")
                or len(parts) > UPLOAD_MAX_DEPTH + 1
                or "\0" in source + rel + group.name
                or type(size) is not int
                or size < 0
            ):
                raise ValueError("a file has no usable name")
        if not group.files or not (group.folder or len(group.files) == 1):
            raise ValueError("a group has the wrong files")
    return groups


def _from_chat(ctx: _ops.OpContext, strict: bool) -> tuple[list[_Group], int]:
    """What the chat's copy holds, as :func:`expand` answers it, or the chat's refusal."""
    from cryptography.exceptions import InvalidTag

    walk = _Walk(False, ctx.read_allowed)
    try:
        listed = upload_copy.read_list(ctx.upload_copy)
        for path in listed["asked"]:
            walk._allowed(str(path))
        if "code" in listed:
            code, error = str(listed["code"]), str(listed["error"])
            if code in ("path_missing", "path_unreadable"):
                error += f". {NOT_OPENED_HINT}"
            raise _PathRefused(code, error)
        groups, skipped = _groups(listed), int(listed["skipped"])
        opened = [str(path) for path in listed["opened"]]
    except (OSError, ValueError, TypeError, KeyError, InvalidTag) as exc:
        logger.warning("a chat's copy of an upload was refused (%s)", type(exc).__name__)
        raise _not_copied(ctx.upload_copy) from exc
    for group in groups:
        for source, _rel in group.files:
            walk._allowed(source)
            _screen(source, strict=strict)
    # Asked of the files the chat opened too: a parent folder swapped for a link and back
    # leaves the name as it was, and the card is still owed.
    for path in opened if strict else ():
        if _strict_hidden(path, real=True):
            raise _needs_card(path)
    return groups, skipped


def _hidden(entry: Any) -> bool:
    """Whether *entry* is in a folder the strict sandbox hides."""
    try:
        _screen(_entry_path(entry), strict=True)
    except _PathRefused as exc:
        return exc.code == NEEDS_CARD
    return False


def _files(ctx: _ops.OpContext, entries: list[Any], *, strict: bool) -> tuple[list[_Group], int]:
    """The files *entries* name, as the chat read them.

    A file the chat cannot open is refused, unless it is in a folder the strict sandbox
    hides: that one goes on the person's card, and the gateway reads it once allowed.
    """
    try:
        groups, skipped = _from_chat(ctx, strict)
    except _PathRefused as refused:
        hidden = [_hidden(entry) for entry in entries]
        if refused.code == NEEDS_CARD or not any(hidden):
            raise
        if not all(hidden):
            raise _PathRefused(refused.code, f"{refused.error} {_ALONE_HINT}") from None
        groups, skipped = expand(entries, strict=strict, read_allowed=ctx.read_allowed)
        if not all(_strict_hidden(source) for group in groups for source, _rel in group.files):
            raise
    # The browser is handed every copy's path in one request (:func:`stage` makes them).
    copies = (f"{ctx.upload_dir}/{'0' * 16}/{i}/{group.name}" for i, group in enumerate(groups))
    if not expression_fits('", "'.join(copies)):
        raise _PathRefused(
            "too_many_files", "the names of these files are too long for one call; send fewer"
        )
    return groups, skipped


def stage(
    groups: list[_Group], upload_dir: Path, *, now: float | None = None, token: str = ""
) -> Staged:
    """Put every file of *groups* in ONE fresh owner-only folder under *upload_dir*.

    Each group gets a folder of its own, so two names the disk treats as one (case,
    Unicode normalization, a trailing dot) never replace each other; a folder group
    keeps its layout under its own name. The files come from the chat's copy (*token*).
    A group with no sizes is a hidden one the person allowed: the gateway copies it with
    ``hooks.safe_copy_file_nolink``, read through one descriptor it judged. Together the
    files are at most :data:`UPLOAD_MAX_BYTES`. Raises :class:`_PathRefused` and leaves
    nothing staged.
    """
    from cryptography.exceptions import InvalidTag

    from kiro_crew import hooks

    _owner_only_dir(upload_dir)
    # By size only once a copy reached its page (:func:`prune_by_size`): a failed one keeps
    # every earlier copy.
    _prune(upload_dir, time.time() if now is None else now)
    folder = upload_dir / secrets.token_hex(8)
    _owner_only_dir(folder)
    deliver: list[Path] = []
    files: list[tuple[str, Path, int]] = []
    total = 0
    try:
        for index, group in enumerate(groups):
            own = folder / str(index)
            _owner_only_dir(own)
            for position, (source, rel) in enumerate(group.files):
                target = own / (rel or group.name)
                _owner_only_dir(target.parent)
                if group.sizes:
                    files.append((source, target, group.sizes[position]))
                    continue
                copy = hooks.safe_copy_file_nolink(
                    source,
                    str(target.parent),
                    links_only=True,
                    # Judged again on the descriptor it opened: a parent folder
                    # swapped for a link after the walk cannot lead out of the
                    # hidden folders the person allowed.
                    refuse=lambda opened: not _strict_hidden(opened),
                )
                if copy is None:
                    raise _PathRefused("path_refused", _REFUSED_TEXT.format(source))
                size = os.stat(copy).st_size
                total += size
                # shortcut: the helper copies the whole file, so one that grows past the
                # cap after the lstat is refused only once copied; add a byte limit to
                # the helper if that disk use matters.
                if total > UPLOAD_MAX_BYTES:
                    raise _too_large()
                os.replace(copy, target)
                files.append((source, target, size))
            deliver.append(own / group.name)
        if any(group.sizes for group in groups):
            try:
                # An Allow is for the sizes its card listed. Another call's copy may hold
                # the same names at other sizes, and would be cut in the wrong places.
                if _groups(upload_copy.read_list(token)) != groups:
                    raise ValueError("the copy holds other files than the ones allowed")
                upload_copy.read_files(token, [(target, size) for _src, target, size in files])
            except (OSError, ValueError, TypeError, KeyError, InvalidTag) as exc:
                logger.warning("a chat's copy of an upload was refused (%s)", type(exc).__name__)
                raise _not_copied(token) from exc
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return Staged(folder, deliver, files, any(g.folder for g in groups))


#: How many file names the card lists before it counts the rest.
CARD_NAMES = 5
#: The longest file name the card lists whole; a longer one is cut with "...".
_CARD_NAME_MAX = 60


def card_preview(
    args: dict[str, Any], ctx: _ops.OpContext
) -> tuple[list[_Group], int] | dict[str, Any]:
    """The files the card shows for *args*, as the op would send them; or the refusal.

    The person allows exactly this list, and the op sends it as it is
    (``OpContext.upload_groups``), so a file added to a folder after the card is
    never sent. Blocking: call it off the event loop.
    """
    entries = _entries(args)
    if entries is None:
        return _ops.refusal("bad_path", _ENTRIES_TEXT)
    try:
        return _files(ctx, entries, strict=False)
    except _PathRefused as exc:
        for entry in entries:
            _audit(entry if isinstance(entry, str) else "", None, exc.code)
        return _ops.refusal(exc.code, exc.error)


def _still_allowed(groups: list[_Group], read_allowed: Callable[[str], bool]) -> None:
    """Refuse, naming nothing, unless the policy still lets this caller read every file."""
    walk = _Walk(False, read_allowed)
    for group in groups:
        for src, _rel in group.files:
            walk._allowed(src)


def card_summary(groups: list[_Group]) -> str:
    """One card line: how many files go, their size, and the first names."""
    names: list[str] = []
    total = 0
    for group in groups:
        total += sum(group.sizes)
        for src, rel in group.files:
            names.append(rel or group.name)
            if group.sizes:
                continue
            try:
                total += os.lstat(src).st_size
            except OSError:
                pass  # the copy checks it again and names the refusal
    shown = [n if len(n) <= _CARD_NAME_MAX else n[: _CARD_NAME_MAX - 3] + "..." for n in names]
    listed = ", ".join(shown[:CARD_NAMES])
    more = len(names) - CARD_NAMES
    if more > 0:
        listed += f" and {more} more"
    count = "1 file" if len(names) == 1 else f"{len(names)} files"
    return f"Sends {count}, {_size(total)}: {listed}"


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024**2:.1f} MB"


def _entries(args: dict[str, Any]) -> list[Any] | None:
    """``path``: one entry, or a list of 1 to :data:`UPLOAD_MAX_FILES`; ``None`` otherwise.

    A list stays under ``path`` (never a key of its own) so the tool gate's path
    keystone, which reads every string under ``path`` at any depth, judges each entry
    before the card, as it judges one.
    """
    path = args.get("path")
    if isinstance(path, list):
        return path if 1 <= len(path) <= UPLOAD_MAX_FILES else None
    return [path]


#: A delivery the helper refused: the refusal the agent gets.
_DELIVERY_REFUSALS: dict[str, tuple[str, str]] = {
    "no_chooser": (
        "no_chooser",
        "the click opened no file picker; is this the right button, or a drop zone (via: drop)?",
    ),
    "not_multiple": ("not_multiple", "the file picker takes one file"),
    "frame_refused": (
        "frame_refused",
        "that point is inside a frame from another page, where a file picker or a drop does "
        "not go; for a [file] field in that frame give its own ref, with no `via`",
    ),
    "not_folder_input": (
        "not_folder_input",
        "this file field takes files, not a folder; give a glob like <folder>/* for its files",
    ),
    "folder_field_unsupported": (
        "folder_field_unsupported",
        "the browser left the folder field empty: give it one folder, or drop the files "
        "on the page's drop zone (via: drop)",
    ),
}


#: A frame with no http(s) site (``about:srcdoc``, ``data:``): no card can name who gets the files.
_NO_SITE = (
    "frame_refused",
    "that frame has no site of its own, so nothing says who would get the files",
)


async def frame_of(ctx: _ops.OpContext, args: dict[str, Any]) -> str | dict[str, Any] | None:
    """The address of the cross-origin frame the ``ref`` of *args* is in, which is where the
    files go; ``None`` for a field of the page itself; or the refusal of that frame."""
    framed = split_frame_ref(args.get("ref"))
    if framed is None:
        return None
    if args.get("via", "input") != "input":
        return _ops.refusal(
            "bad_ref",
            "a file picker or a drop zone in a frame from another site is not supported; give "
            "the ref of the frame's own [file] field, with no `via`",
        )
    frames = ctx.frames()
    url = str(await frames.url_for_ref(framed[0])) if frames is not None else ""
    if frames is None or not url:
        return _ops.refusal(
            "ref_stale", f"ref {args['ref']} is not on the current page; re-snapshot"
        )
    return await _refuse_frame(ctx, url, frames.frame_of(framed[0])) or url


async def _refuse_frame(
    ctx: _ops.OpContext, url: str, frame: str, loader: str = ""
) -> dict[str, Any] | None:
    """The refusal of files for the frame *frame*, which is at *url* now, or ``None``: with
    *loader*, for that document of it only.

    The browser's record of where a document came from can miss one that loaded before the
    relay was on its frame. So a site this computer cannot look up is refused here.
    """
    host = browser_host_trust.page_host(url)
    if not host:
        return _ops.refusal(*_NO_SITE)
    if ctx.approved_host and host != ctx.approved_host:
        return browser_host_trust.scope_changed(ctx.approved_host)
    if await _ops.url_passes(ctx, url, found=True) and not await ctx.landing_inward(
        url, "", frame, loader
    ):
        return None
    return _ops.refusal(
        "frame_refused",
        f"that frame is on {host}, which this browser may not open or this computer cannot "
        "look up, so it gets no file",
    )


async def _landing(
    ctx: _ops.OpContext, via: str, ref: str, found: dict[str, Any]
) -> dict[str, Any] | None:
    """The refusal of files that would now go to a page the session may not use, or ``None``.
    The receiving document is recorded in *found* for the worker."""
    if not ctx.sites and not (ctx.approved_host and via == "drop"):
        return None
    if via == "input":
        where = frame_check._where(ctx, ref)
        if not where:
            return _ops.refusal("ref_stale", "the file field is not on the current page")
        return await frame_check._refuse_landing(ctx, found, **where)
    # _target already rounded the point for a site-bound session.
    point = (int(found["x"]), int(found["y"]))
    refused = await frame_check._refuse_landing(ctx, found, points=[point])
    if (
        ctx.approved_host
        and via == "drop"  # a picker's own page is judged once it opens
        and not refused
        and browser_host_trust.page_host(found["judged"][0]) != ctx.approved_host
    ):
        return browser_host_trust.scope_changed(ctx.approved_host)
    return refused


async def _target(ctx: _ops.OpContext, via: str, ref: str, args: dict[str, Any]) -> dict[str, Any]:
    """What *ref* (or, for a chooser or a drop, the ``x``, ``y`` point) is for *via*:
    ``{"ok": True, ...}`` or a refusal."""
    if via != "input":
        # A drop zone is often a plain element the snapshot gives no ref: the point,
        # in the same pixels ``click`` takes, is checked by the helper's own hit test.
        point = await pointer_ops.point(ctx, args, "ref", "x", "y")
        if isinstance(point, dict):
            return point
        aimed = await frame_check.aim(ctx, point)  # before a file is read
        if isinstance(aimed, dict):
            return aimed
        return {"ok": True, "x": aimed[0][0], "y": aimed[0][1]}
    if refused := await frame_check.refuse_refs(ctx, ref):
        return refused
    found = await _ops._page(ctx, "fileInput", ref)
    code = found.get("code") if isinstance(found, dict) else None
    if isinstance(found, dict) and found.get("ok"):
        return found
    if code == "not_file_input":
        return _ops.refusal(
            "not_file_input",
            f"ref {ref} is not an <input type=file>; for a button that opens a file "
            "picker use via: chooser, for a drop zone via: drop",
        )
    if code in ("disabled", "not_visible"):
        return _ops.refusal(code, f"the file input {ref} is {code.replace('_', ' ')}")
    return _ops.refusal("ref_stale", f"ref {ref} is not on the current page; re-snapshot")


def _fits(via: str, found: dict[str, Any], groups: list[_Group]) -> dict[str, Any] | None:
    """Refuse a set of files the target cannot take, before anything is copied."""
    has_folder = any(g.folder for g in groups)
    if via == "drop":
        return None
    if has_folder and len(groups) > 1:
        return _ops.refusal("not_multiple", "a file field takes one folder, on its own")
    if via == "chooser":
        if has_folder:
            # The chooser's input is never read back, so a folder the browser left
            # out of it would be reported sent; the field's own set reads it back.
            return _ops.refusal(
                "not_folder_input",
                "a file picker takes files here, not a folder: drop the folder on the "
                "page's drop zone (via: drop), or give a glob like <folder>/*",
            )
        return None  # the chooser's own mode is known only once it opens
    if has_folder and not found.get("directory"):
        return _ops.refusal(*_DELIVERY_REFUSALS["not_folder_input"])
    if len(groups) > 1 and not found.get("multiple"):
        return _ops.refusal("not_multiple", "the file input takes one file")
    return None


async def _give_frame(
    frames: FrameOps,
    framed: tuple[int, str],
    files: list[str],
    refuse: Callable[[str, str, str], Awaitable[dict[str, Any] | None]],
) -> dict[str, Any]:
    """Give the visible file field *framed* (a frame's tag and its own ref) the staged *files*.

    The field is held before *refuse* judges the frame's address, so a frame that goes
    to another page takes the field with it and that page gets no file. A frame or a
    field that is gone is ``{"ok": False}``. Nothing is awaited once the field has the
    files: a takeover that cut such a wait short would drop the copy the form still needs.
    """
    from kiro_crew.browser_harness.relay import CdpError, _page_of

    tag, local_ref = framed
    frame_id = frames.frame_of(tag)
    where = await frames.where(frame_id) if frame_id else None
    if where is None:
        return {"ok": False}
    session, world = where
    script = f"{frames.walker}.fileInput({json.dumps(local_ref)}, true)"
    obj = None
    root = ""
    try:
        out = await frames._send(
            "Runtime.evaluate", {"expression": script, "contextId": world}, session
        )
        found = out.get("result") or {}
        obj = found.get("objectId")
        if found.get("subtype") != "node" or not obj:
            return {"ok": False}
        root = await frames.field_root(session, obj)
        url, owner, loader = await frames.field_document(session, root)
        if not (url and owner and loader):
            return {"ok": False}
        if (refused := await refuse(url, owner, loader)) is not None:
            return refused
        now, stands, loaded = await frames.field_document(session, root)
        if (stands, loaded, _page_of(now)) != (owner, loader, _page_of(url)):
            return {"ok": False}
        if not await frames.field_matches(session, obj, root, url):
            return {"ok": False}
        await frames._send("DOM.setFileInputFiles", {"files": files, "objectId": obj}, session)
        obj = None  # freed with its document, as its root is
    except CdpError:  # the frame's document, and the field with it, is gone
        return {"ok": False}
    finally:
        for held in (root, obj) if obj else ():
            if held:
                with contextlib.suppress(Exception):  # gone with its document: nothing to free
                    await frames._send("Runtime.releaseObject", {"objectId": held}, session)
    return {"ok": True}


async def _deliver(
    ctx: _ops.OpContext, via: str, ref: str, found: dict[str, Any], staged: Staged
) -> Any:
    files = [str(path) for path in staged.deliver]
    if via == "chooser" and (ctx.sites or ctx.approved_host):
        # The picker's input can be in another page than the button that opened it.
        picker = await ctx.helper("chooser_files", x=found["x"], y=found["y"])
        opened = picker.get("opened") if isinstance(picker, dict) else None
        if not opened:
            return picker
        if (
            ctx.approved_host
            and browser_host_trust.page_host(opened["address"]) != ctx.approved_host
        ):
            return browser_host_trust.scope_changed(ctx.approved_host)
        if refused := await frame_check.chooser_address_refusal(
            ctx, opened["address"], opened["frame"], opened.get("loader")
        ):
            return refused
        if len(files) > 1 and opened["mode"] != "selectMultiple":
            return {"ok": False, "code": "not_multiple"}
        return await ctx.helper("chooser_files", files=files, opened=opened)
    if via == "chooser":
        return await ctx.helper("chooser_files", x=found["x"], y=found["y"], files=files)
    if via == "drop":
        return await ctx.helper(
            "drop_files", x=found["x"], y=found["y"], files=files, judged=found.get("judged")
        )
    if (framed := split_frame_ref(ref)) is not None:
        frames = ctx.frames()
        if frames is None:
            return {"ok": False}
        return await _give_frame(
            frames, framed, files, lambda url, owner, loader: _refuse_frame(ctx, url, owner, loader)
        )
    return await ctx.helper(
        "set_files",
        expression=f"{_ops.WALKER_SOURCE}.fileInput({json.dumps(ref)}, true)",
        files=files,
        judged=found.get("judged"),
    )


async def run(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """Give the page checked copies of the files *path* names, by way of *via*."""
    via = args.get("via", "input")
    if via not in VIAS:
        return _ops.refusal("bad_via", f"`via` is one of {', '.join(VIAS)}")
    raw_ref = args.get("ref")
    ref = ""
    if raw_ref is not None or via == "input":
        if not _ops._is_ref(raw_ref):
            return _ops.refusal(
                "bad_ref",
                f"not a valid ref: {raw_ref!r}; call snapshot first (a chooser or a drop "
                "also takes `x`,`y` pixels instead)",
            )
        ref = str(raw_ref)
    frame = await frame_of(ctx, args)
    if isinstance(frame, dict):
        return frame
    entries = _entries(args)
    if entries is None:
        return _ops.refusal("bad_path", _ENTRIES_TEXT)
    if ctx.upload_dir is None:
        return _ops.refusal("not_available", "upload is not available on this gateway")
    found = await _target(ctx, via, ref, args)
    if not found.get("ok"):
        return found
    where = ref or f"({found['x']:g}, {found['y']:g})"
    if via == "input" and len(entries) > 1 and not found.get("multiple"):
        # Before any file is read: the field's own answer decides it.
        return _ops.refusal("not_multiple", "the file input takes one file")
    if frame is not None and found.get("directory"):
        # The browser lists a folder only for the tab in front, read back by the helper.
        return _ops.refusal(
            "folder_field_unsupported", "a folder field in a frame from another site is not filled"
        )
    shown = [p if isinstance(p, str) else "" for p in entries]
    upload_dir = ctx.upload_dir
    try:
        # The list the person allowed on the card, as it was then; with no card
        # (an act grant), the chat's own list.
        if ctx.upload_groups is not None:
            groups, skipped = ctx.upload_groups
            # The same files, asked of the policy again: it may have changed while the
            # card waited.
            await asyncio.to_thread(_still_allowed, groups, ctx.read_allowed)
        else:
            groups, skipped = await asyncio.to_thread(
                _files, ctx, entries, strict=ctx.upload_strict
            )
    except _PathRefused as exc:
        for path in shown:
            _audit(path, None, exc.code)
        return _ops.refusal(exc.code, exc.error)
    unfit = _fits(via, found, groups)
    if unfit is not None:
        for path in shown:
            _audit(path, None, str(unfit.get("code")))
        return unfit
    try:
        staged = await asyncio.to_thread(stage, groups, upload_dir, token=ctx.upload_copy)
    except _PathRefused as exc:
        for path in shown:
            _audit(path, None, exc.code)
        return _ops.refusal(exc.code, exc.error)
    names = ", ".join(path.name for path in staged.deliver)
    refused = None
    try:
        if ctx.approved_host and frame is None:  # a frame's is judged as the files go
            # Staging takes a while; a chooser or a drop acts on whatever page is there.
            refused = await browser_host_trust.recheck(
                ctx.approved_host, "upload", args, ctx.helper
            )
        refused = refused or await _landing(ctx, via, ref, found)
        if refused is None:
            await _ops._step(ctx, f"Upload {names} to {where}"[:120])
            result = await _deliver(ctx, via, ref, found, staged)
            if isinstance(result, dict) and "error" in result:
                refused = result
    except BaseException:
        # Off the loop and not awaited: a folder tree can be large, and a cancelled
        # op must still unwind at once.
        asyncio.get_running_loop().run_in_executor(None, _drop_staged, staged.folder)
        _audit_all(staged, "browser_error")
        raise
    if refused is not None:
        await asyncio.to_thread(_drop_staged, staged.folder)
        _audit_all(staged, str(refused.get("code")))
        return refused
    if not isinstance(result, dict) or not result.get("ok"):
        await asyncio.to_thread(_drop_staged, staged.folder)
        code = result.get("code") if isinstance(result, dict) else None
        code, error = _DELIVERY_REFUSALS.get(
            str(code), ("ref_stale", f"{where} is not on the current page; re-snapshot")
        )
        _audit_all(staged, code)
        return _ops.refusal(code, error)
    _audit_all(staged, "ok")
    # Not awaited: the page has its files, and a slow disk must not make that a timeout.
    prune_behind(upload_dir)
    out: dict[str, Any] = (
        {"ok": True, "ref": ref} if ref else {"ok": True, "at": [found["x"], found["y"]]}
    )
    if len(staged.files) == 1 and not staged.has_folder:
        out.update(file=staged.files[0][1].name, size=staged.files[0][2])
    else:
        # Each copy sits under its group's own numbered folder; the page sees the rest.
        out["files"] = [
            {"file": Path(*copy.relative_to(staged.folder).parts[1:]).as_posix(), "size": size}
            for _source, copy, size in staged.files
        ]
    if skipped:
        out["skipped"] = skipped
    return out


def _drop_staged(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def _audit_all(staged: Staged, outcome: str) -> None:
    for source, _copy, size in staged.files:
        _audit(source, size, outcome)
