"""Stage the two sides of one diff as raw files: the base and the file itself.

A base is ``head`` (the file at git ``HEAD``), ``index`` (its staged copy),
``ref:<rev>`` (the file at a commit) or ``snapshot`` (the newest change a chat's
transcript records). Every side is copied into the diff's private staging
directory, hashed on the way, before anything reads it again, so a file that
changes mid-computation cannot give the two halves of one diff different
contents.

Git runs with the dashboard's hardened argv (``-c diff.textconv=``,
``core.attributesFile=/dev/null``, ``core.fsmonitor=``, ``--no-textconv``) and
``git_command_env()``. A repository whose own config names a program a read
could execute (``repo_exec_driver_reason``) is refused before the first read,
with reason ``unsafe_repo_driver``. The working file is opened only through
the checked no-follow open (``_open_checked_file``).
"""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import os
import re
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.file_diff import safe_open
from kiro_crew.git_worktree_scope import git_path_output

#: The largest side the engine reads, in bytes: memory and disk protection only.
HARD_CAP_BYTES = 2 * 1024 * 1024 * 1024
_COPY_CHUNK = 1 << 20

#: The prefix every git call carries.
GIT_HARDENED: tuple[str, ...] = (
    "git",
    "-c",
    "diff.textconv=",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "core.fsmonitor=",
)

#: A ``ref:<rev>`` revision: a branch, tag, commit or ``HEAD~2``, in any script
#: (``feature/café``). Never a leading ``-``, so it cannot be read as an option;
#: no whitespace, control character, ``:`` (a path inside a tree) or backslash,
#: none of which a ref name holds. ``rev-parse --verify`` judges the rest.
_REV_RE = re.compile(r"[^\s:\\\x00-\x1f\x7f-][^\s:\\\x00-\x1f\x7f]{0,254}")
_OID_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class DiffRefusal(Exception):
    """A diff that cannot be computed, with the ``FileDiffReason`` the viewer shows."""

    def __init__(self, reason: str, detail: str = "", *, http_status: int = 200) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail
        self.http_status = http_status


@dataclass
class Side:
    """One staged side. ``raw`` is None when the side does not exist or is over the cap."""

    exists: bool
    raw: Path | None
    size: int
    sha256: str
    over_cap: bool = False
    #: The git file mode (``100644``, ``100755``), or "" when none applies (a
    #: missing side, a recorded snapshot, a repository that ignores the bit).
    mode: str = ""
    #: What the side was read from, when that names more than the served bytes
    #: do: a stored capture's id is made of the text before capture-time
    #: redaction, so two ids that differ are two different files even when
    #: both stored (masked) copies hold the same bytes. "" when none applies.
    source_id: str = ""
    #: Set on the working side when git itself finds the file equal to the base
    #: (an ``eol=crlf`` checkout holds other bytes than the blob it came from).
    same_as_base: bool = False
    #: Set on the working side of a file git ignores that the base does not hold: git
    #: reports no change for it, so it is no addition (see :func:`path_is_ignored`).
    ignored: bool = False


def _files() -> Any:
    from kiro_crew.dashboard.handlers import files

    return files


def remaining(deadline: float) -> float:
    """Seconds left before *deadline*; refuses with ``timeout`` once none are."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise DiffRefusal("timeout")
    return left


#: Pathspec modes a caller's shell may export. Each call here sets its own
#: exact match (``--literal-pathspecs`` or ``:(top,literal)``), and git refuses the
#: literal mode beside the glob or icase one, or reads the magic as a name.
_PATHSPEC_MODES = (
    "GIT_LITERAL_PATHSPECS",
    "GIT_GLOB_PATHSPECS",
    "GIT_NOGLOB_PATHSPECS",
    "GIT_ICASE_PATHSPECS",
)


def git_env() -> dict[str, str]:
    """The environment every git call of the engine runs with."""
    env = {**_files().git_command_env(), "GIT_ATTR_NOSYSTEM": "1"}
    for mode in _PATHSPEC_MODES:
        env.pop(mode, None)
    return env


def run_git(
    args: list[str], *, cwd: str, env: Mapping[str, str], deadline: float, **kwargs: Any
) -> subprocess.CompletedProcess[Any]:
    """One hardened git call, bounded by *deadline*: ``timeout`` once it passes."""
    try:
        return _files().platform_compat.run_killing_tree_on_timeout(
            [*GIT_HARDENED, *args],
            cwd=cwd,
            env=dict(env),
            timeout=remaining(deadline),
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise DiffRefusal("timeout") from exc
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise DiffRefusal("not_git", "git_unavailable") from exc


def _git_text(
    args: list[str], *, cwd: str, env: Mapping[str, str], deadline: float, path: bool = False
) -> tuple[int, str]:
    """git's exit code and its answer; a *path* answer keeps its own whitespace.

    An object id, type or size is stripped. A path (``--show-toplevel``) loses
    only git's line terminator, since a folder name may begin or end in a space.
    """
    r = run_git(
        args,
        cwd=cwd,
        env=env,
        deadline=deadline,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = r.stdout or ""
    return r.returncode, (git_path_output(out) if path else out.strip())


@dataclass(frozen=True)
class Repo:
    """The work tree the file is in, as git discovered it from the file's folder."""

    cwd: str
    rel: str


def _nearest_existing_dir(path: str) -> str:
    """The closest ancestor directory of *path* that exists now.

    A file deleted together with its folder still has a committed side, so git
    is asked from the first folder above it that is still there.
    """
    cwd = os.path.dirname(path)
    while not os.path.isdir(cwd):
        parent = os.path.dirname(cwd)
        if parent == cwd:
            break
        cwd = parent
    return cwd


def repo_of(path: str, *, env: Mapping[str, str], deadline: float) -> Repo:
    """The repository *path* belongs to; refuses with ``not_git`` or ``unsafe_repo_driver``.

    Discovery starts at the nearest folder that exists (:func:`_nearest_existing_dir`);
    the path git reads stays *path* relative to the work tree. git prints its
    toplevel resolved, so the relative path is taken from the resolved folder
    plus the part of *path* below it: a folder reached through a link still
    names the file inside the repository. The tail is not resolved; a link
    there is the open's to refuse.
    """
    cwd = _nearest_existing_dir(path)
    rc, top = _git_text(
        ["rev-parse", "--show-toplevel"], cwd=cwd, env=env, deadline=deadline, path=True
    )
    if rc != 0 or not top:
        raise DiffRefusal("not_git")
    reason = _files().repo_exec_driver_reason(cwd, git="git")
    if reason:
        raise DiffRefusal("unsafe_repo_driver", reason)
    resolved = os.path.join(os.path.realpath(cwd), os.path.relpath(path, cwd))
    # Revision paths take forward slashes only.
    rel = os.path.relpath(resolved, os.path.realpath(top)).replace(os.sep, "/")
    return Repo(cwd=cwd, rel=rel)


def resolve_ref(rev: str, repo: Repo, *, env: Mapping[str, str], deadline: float) -> str:
    """The commit id *rev* names. Refuses an option-shaped or unknown one with ``base_missing``."""
    if not _REV_RE.fullmatch(rev) or ".." in rev:
        raise DiffRefusal("base_missing", "invalid_ref")
    rc, oid = _git_text(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    if rc != 0 or not _OID_RE.fullmatch(oid):
        raise DiffRefusal("base_missing", "unknown_ref")
    return oid


class _Sink:
    """Copy bytes into *dst* (or nowhere, past the cap) while hashing them.

    A source that grows past *cap* (:data:`HARD_CAP_BYTES` unless the caller's
    budget is smaller) while it is copied (a log still being written) stops
    being kept the moment the next chunk would pass the cap: the partial copy is
    removed and only the hash goes on, so a growing file never fills the data
    home before the size check after it.
    """

    def __init__(self, dst: Path | None, cap: int) -> None:
        self.hash = hashlib.sha256()
        self.size = 0
        self.over = False
        self._cap = cap
        self._dst = dst
        self._fh = safe_open.open_write(dst) if dst is not None else None

    def write(self, data: bytes) -> None:
        self.hash.update(data)
        self.size += len(data)
        if self.size > self._cap:
            self.over = True
            self._drop()
        if self._fh is not None:
            self._fh.write(data)

    def _drop(self) -> None:
        if self._fh is None:
            return
        self._fh.close()
        self._fh = None
        if self._dst is not None:
            with contextlib.suppress(FileNotFoundError):
                self._dst.unlink()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()


#: The deadline a diff gets once one side's size is known; see ``_widen``.
DeadlineFor = Callable[[int], float]


def _widen(deadline: float, deadline_for: DeadlineFor | None, size: int) -> float:
    """*deadline*, pushed out to what a side of *size* bytes is allowed.

    The first deadline is sized from the working file alone, so a large base
    (a big committed blob, a big recorded before-side) learns its own budget
    here, once its size is read and before its bytes are copied.
    """
    return deadline if deadline_for is None else max(deadline, deadline_for(size))


def _cap(limit: int | None) -> int:
    """The most a side may hold: :data:`HARD_CAP_BYTES`, or less when *limit* is."""
    return HARD_CAP_BYTES if limit is None else min(HARD_CAP_BYTES, max(0, limit))


def _copy_fd(
    src: Any, dst: Path | None, *, deadline: float, limit: int | None = None
) -> tuple[int, str, bool]:
    """``(size, sha256, over)``: *over* when the copy passed the cap and *dst* was removed.

    The read stops at the first chunk that passes the cap: an over-cap side is
    only ever reported as too large, so reading and hashing the rest of a huge
    or endless file would spend the whole deadline for a digest nobody uses.
    Its size is the bytes read so far and its digest is empty.
    """
    sink = _Sink(dst, _cap(limit))
    try:
        while not sink.over:
            remaining(deadline)
            data = src.read(_COPY_CHUNK)
            if not data:
                break
            sink.write(data)
    finally:
        sink.close()
    return sink.size, "" if sink.over else sink.hash.hexdigest(), sink.over


def stage_working(
    path: str,
    dst: Path,
    *,
    deadline: float,
    deadline_for: DeadlineFor | None = None,
    limit: int | None = None,
) -> Side:
    """The file on disk, copied to *dst* through the checked no-follow open.

    A missing file is a side that does not exist. A sensitive path refuses with
    HTTP 403; a symlink swapped in after the path was checked, a held or an
    unreadable file refuse with ``unreadable``. A file over *limit* (the disk the
    cache budget leaves this side, see :func:`_cap`) is over the cap, unread.
    """
    files = _files()
    try:
        checked = files._open_checked_file(path, tool_name="file_diff", log_open_failure=False)
    except files._PathProbeBusy:
        # The sensitive-path resolver could not verify the path in time: nothing is
        # read, and the viewer's retry asks again, as the other file routes do.
        raise DiffRefusal("unreadable", "path_probe_busy") from None
    if isinstance(checked, files._OpenDenied):
        if checked.code == "not_found":
            return Side(exists=False, raw=None, size=0, sha256="")
        if checked.code == "sensitive_path":
            raise DiffRefusal("unreadable", "sensitive_path", http_status=403)
        raise DiffRefusal("unreadable", checked.code)
    with checked.file as fh:
        mode = _working_mode(os.fstat(fh.fileno()).st_mode)
        if checked.size > _cap(limit):
            return Side(
                exists=True, raw=None, size=checked.size, sha256="", over_cap=True, mode=mode
            )
        deadline = _widen(deadline, deadline_for, checked.size)
        size, sha, over = _copy_fd(fh, dst, deadline=deadline, limit=limit)
        if over:
            # The copy stopped early, so its count is a prefix: the size shown is the file's.
            size = max(size, os.fstat(fh.fileno()).st_size)
    return Side(
        exists=True, raw=None if over else dst, size=size, sha256=sha, over_cap=over, mode=mode
    )


def _working_mode(st_mode: int) -> str:
    """The git mode a working file of *st_mode* would be staged with.

    Windows has no executable bit to read, so it is "" there, and a mode change
    is never reported.
    """
    if os.name == "nt":
        return ""
    return "100755" if st_mode & 0o100 else "100644"


def honours_file_mode(repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether *repo* records the executable bit (``core.fileMode``, true by default)."""
    rc, value = _git_text(
        ["config", "--type=bool", "--get", "core.fileMode"],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    return rc != 0 or value != "false"


#: What git's automatic detection counts as binary beside a NUL or a lone carriage
#: return: control bytes other than backspace, tab, form feed and escape (and the
#: line ends), and DEL, outnumbering printable ones 128 to 1 (``convert.c``).
_AUTO_NONPRINTABLE = bytes([*(c for c in range(32) if c not in (8, 9, 10, 12, 13, 27)), 127])


#: The most the ignore probe may take, a small share of the diff's own deadline.
_IGNORE_PROBE_SECS = 3.0


def path_is_ignored(repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether git ignores this untracked file (``check-ignore``: exit 0 when it does).

    A tracked path is never reported ignored, and the read starts no program. An answer
    that is not a plain yes (an error, a timeout of the call) is "no", so a file stays
    listed as an addition rather than vanishing.

    Whether the path is in the index is asked first with a literal ``ls-files``, and
    ``check-ignore`` then runs with ``--no-index``: without it git also matches the
    argument against the index as a pathspec, so an untracked file named ``*.md`` beside
    a tracked ``README.md`` would be answered "not ignored".
    """
    # Read as a path below the folder git runs in. ``./`` keeps a name that starts with
    # ``:`` from being read as pathspec magic: ``check-ignore`` refuses
    # ``--literal-pathspecs``, and ``--`` does not stop it.
    name = "./" + os.path.basename(repo.rel)
    # Its own short budget inside the diff's, a quarter of what is left at most: a stall
    # here must leave time for the diff, so with little time left it is skipped.
    now = time.monotonic()
    left = deadline - now
    if left <= 0:
        return False
    probe_deadline = now + min(_IGNORE_PROBE_SECS, left / 4)
    try:
        rc, listed = _git_text(
            ["ls-files", "-z", "--", f":(top,literal){repo.rel}"],
            cwd=repo.cwd,
            env=env,
            deadline=probe_deadline,
        )
        if rc != 0 or listed:
            return False  # in the index (or unreadable): git never ignores a tracked path
        rc, _ = _git_text(
            ["check-ignore", "-q", "--no-index", "--", name],
            cwd=repo.cwd,
            env=env,
            deadline=probe_deadline,
        )
    except DiffRefusal:
        return False  # an optional probe: a stall must not fail a diff that has its own deadline
    return rc == 0


def _clean_rule(
    repo: Repo, *, env: Mapping[str, str], deadline: float
) -> tuple[str | None, str | None]:
    """``(eol, encoding)``: how git converts this file when it reads it in.

    *encoding* is the ``working-tree-encoding`` attribute, which git decodes to UTF-8 first.
    *eol* is how the attributes make git convert CRLF to LF after that: ``"always"`` when
    they FORCE it, ``"auto"`` when only what git takes for text is converted, else None.
    In git's order: the ``text`` attribute (set converts, unset does
    not, ``auto`` converts text), else the legacy ``crlf`` attribute the same way, else an
    ``eol`` attribute of ``crlf`` or ``lf`` (it implies ``text``), else ``core.autocrlf``
    of ``true`` or ``input`` (``auto``). :func:`_converted_sha256` takes git's automatic detection
    for ``"auto"`` (a NUL, a lone carriage return, or mostly control bytes leave a file
    alone), so a file it declines stays ``modified``. A CRLF the index already holds is
    not read. Only attributes and configuration are read: no filter driver is started.
    """
    name = os.path.basename(repo.rel)  # git reads the path below the folder it runs in
    code, out = _git_text(
        ["check-attr", "text", "crlf", "eol", "working-tree-encoding", "--", name],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    if code != 0:
        return None, None
    attrs: dict[str, str] = {}
    for line in out.splitlines():
        # ``<path>: <attribute>: <value>``; the path may hold ``: `` itself, so read from the end.
        parts = line.rsplit(": ", 2)
        if len(parts) == 3:
            attrs[parts[1]] = parts[2]
    encoding = attrs.get("working-tree-encoding", "unspecified")
    enc = None if encoding in ("unspecified", "unset", "set") else encoding
    for key in ("text", "crlf"):
        value = attrs.get(key, "unspecified")
        if value in ("set", "input"):
            return "always", enc
        if value == "auto":
            return "auto", enc  # converts only what git takes for text
        if value != "unspecified":
            return None, enc
    if attrs.get("eol", "unspecified") in ("crlf", "lf"):
        return "always", enc
    # The user's own setting (``git config --global core.autocrlf true``) is the usual
    # way to set it, and the engine's env hides global and system config from every
    # git call. This one read of a fixed key sees them: ``config --get`` runs no
    # program, and all a planted value can do is read a file's CRLF as git would.
    # ``--type=bool-or-str`` folds ``yes``, ``on``, ``1`` and a valueless key to ``true``.
    own = {k: v for k, v in env.items() if k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
    rc, autocrlf = _git_text(
        ["config", "--type=bool-or-str", "--get", "core.autocrlf"],
        cwd=repo.cwd,
        env=own,
        deadline=deadline,
    )
    if rc == 0 and autocrlf.strip().lower() in ("true", "input"):
        return "auto", enc
    return None, enc


#: The ``working-tree-encoding`` names read as a Python codec: only those whose decoding git's
#: iconv and Python agree on, byte for byte (checked against git for every byte value), and
#: whose decoder holds at most a few bytes between reads. The Unicode encodings with an
#: explicit byte order, ISO-8859-1 and ISO-8859-15 (every byte is one character), and ASCII
#: (both refuse a byte over 0x7f). A legacy multi-byte table (Shift JIS maps ``0x5c``
#: apart), a code page with unassigned bytes, not checked on every iconv (CP1252), a stateful one
#: (UTF-7) or a name with no counterpart (``UTF-16LE-BOM``) leaves the file `modified`.
_WORKING_TREE_CODECS = {
    "UTF-8": "utf-8",
    "UTF-16LE": "utf-16-le",
    "UTF-16BE": "utf-16-be",
    "UTF-32LE": "utf-32-le",
    "UTF-32BE": "utf-32-be",
    "ISO-8859-1": "latin-1",
    "ISO8859-1": "latin-1",
    "ISO_8859-1": "latin-1",
    "LATIN1": "latin-1",
    "ISO-8859-15": "iso8859-15",
    "US-ASCII": "ascii",
    "ASCII": "ascii",
}


def _text_encoding(name: str) -> str | None:
    """The Python codec for git's ``working-tree-encoding`` *name*, else None."""
    return _WORKING_TREE_CODECS.get(name.strip().upper())


def _converted_sha256(
    work: Path,
    *,
    deadline: float,
    auto: bool = False,
    fold: bool = True,
    encoding: str | None = None,
) -> str | None:
    """The SHA-256 of *work* as git would store it: decoded to UTF-8, then CRLF read as LF.

    With *encoding* (a Python codec for a ``working-tree-encoding``), the bytes are decoded
    first, as git does; bytes it cannot decode leave the file alone (None). Without *fold*
    the line endings are kept. With *fold* every CRLF becomes LF and nothing else changes, a
    NUL or a lone carriage return included (a forced ``text`` rule converts them as data).
    With *auto*, None for a file git's detection takes for binary: one that holds a NUL, a
    carriage return that ends no CRLF, or control bytes that outnumber printable ones.
    """
    decoder = codecs.getincrementaldecoder(encoding)("strict") if encoding else None
    digest = hashlib.sha256()
    held = b""  # a trailing CR waits for the next byte, which says whether it ends a CRLF
    printable = nonprintable = 0
    last = -1
    with safe_open.open_read(work) as fh:
        while True:
            remaining(deadline)
            raw = fh.read(1 << 20)
            chunk = raw
            if decoder is not None:
                try:
                    # At the end the flush may hold the last characters, so it is hashed too.
                    chunk = decoder.decode(raw, final=not raw).encode("utf-8")
                except UnicodeError:
                    return None
            if fold:
                data = held + chunk
                held = b"\r" if data.endswith(b"\r") else b""
                chunk = (data[:-1] if held else data).replace(b"\r\n", b"\n")
                if auto:
                    if b"\0" in chunk or b"\r" in chunk:
                        return None
                    if chunk:
                        last = chunk[-1]
                    bad = len(chunk) - len(chunk.translate(None, _AUTO_NONPRINTABLE))
                    nonprintable += bad
                    printable += len(chunk) - chunk.count(b"\n") - bad
            digest.update(chunk)
            if not raw:
                break
    if held:
        if auto:
            return None
        digest.update(held)
    if auto and last == 0x1A:
        nonprintable -= 1  # git does not count a final DOS end-of-file mark
    if auto and (printable >> 7) < nonprintable:
        return None
    return digest.hexdigest()


def worktree_matches_base(
    base_sha256: str, work: Path, repo: Repo, *, env: Mapping[str, str], deadline: float
) -> bool:
    """Whether the work file *work* is the staged base once git's clean conversion is applied.

    A clean ``eol=crlf`` checkout holds CRLF where its blob holds LF, and a file with a
    ``working-tree-encoding`` holds that encoding where its blob holds UTF-8. The comparison
    is made on the bytes already staged (the base's SHA-256 is of the blob read once), reads
    only attributes and configuration, and starts no git filter driver.
    """
    eol, encoding = _clean_rule(repo, env=env, deadline=deadline)
    if encoding is not None:
        encoding = _text_encoding(encoding)
        if encoding is None:
            return False  # no codec of that name: the file stays `modified`
    if eol is None and encoding is None:
        return False
    digest = _converted_sha256(
        work, deadline=deadline, auto=eol == "auto", fold=eol is not None, encoding=encoding
    )
    return digest == base_sha256


def _path_absent(spec: str, repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether ``<treeish>:<rel>`` failed to resolve because the path is not in that tree.

    An unborn HEAD (a repository with no commit yet) holds nothing; a HEAD that
    names a commit git cannot read does not prove absence. Otherwise
    ``ls-tree`` lists the path: it answers nothing for a path that is not there,
    and fails when a tree on the way cannot be read. Absence is only ever git's
    own answer: a probe that fails any other way proves nothing.
    """
    treeish, _, rel = spec.partition(":")
    rc, _oid = _git_text(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{treeish}^{{commit}}"],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    if rc != 0:
        if treeish != "HEAD":
            return False
        # Unborn only when HEAD names no object at all; a HEAD that names a
        # commit git cannot read is no proof the file is absent.
        rc, _oid = _git_text(
            ["rev-parse", "--verify", "--quiet", "--end-of-options", "HEAD"],
            cwd=repo.cwd,
            env=env,
            deadline=deadline,
        )
        # Exit 1 is the quiet "no such revision"; any other failure is git's own.
        return rc == 1
    # Literal: as a pathspec, a name that starts with ``:`` names another file.
    rc, listed = _git_text(
        [
            "--literal-pathspecs",
            "ls-tree",
            "-z",
            "--full-tree",
            "--end-of-options",
            treeish,
            "--",
            rel,
        ],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    return rc == 0 and not listed.strip("\0")


def _unmerged(rel: str, repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether the index holds conflict stages (1 to 3) for *rel*, read from the top."""
    rc, out = _git_text(
        ["ls-files", "--stage", "-z", "--", f":(top,literal){rel}"],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    if rc != 0:
        # An index git cannot read is no proof the file has no staged copy.
        raise DiffRefusal("unreadable", "git_index_unreadable")
    for entry in out.split("\0"):
        fields = entry.split(None, 3)
        if len(fields) >= 3 and fields[2] in ("1", "2", "3"):
            return True
    return False


def _git_mode(spec: str, oid: str, repo: Repo, *, env: Mapping[str, str], deadline: float) -> str:
    """The mode git records for the blob *spec* names (``<rev>:<rel>`` or ``:0:<rel>``)."""
    # *rel* is relative to the top of the work tree, while git runs from the
    # file's own folder: ``--full-tree`` and ``:(top)`` read it from the top.
    if spec.startswith(":0:"):
        treeish, rel = "", spec[3:]
    else:
        treeish, _, rel = spec.partition(":")
    if treeish:
        args = ["--literal-pathspecs", "ls-tree", "-z", "--full-tree"]
        args += ["--end-of-options", treeish, "--", rel]
    else:
        args = ["ls-files", "--stage", "-z", "--", f":(top,literal){rel}"]
    rc, out = _git_text(args, cwd=repo.cwd, env=env, deadline=deadline)
    if rc != 0:
        return ""
    for entry in out.split("\0"):
        fields = entry.split(None, 3)
        if len(fields) >= 3 and oid in fields[1:3] and fields[0].isdigit():
            return fields[0]
    return ""


def stage_git(
    spec: str,
    repo: Repo,
    dst: Path,
    *,
    env: Mapping[str, str],
    deadline: float,
    deadline_for: DeadlineFor | None = None,
    limit: int | None = None,
) -> Side:
    """The blob *spec* (``HEAD:<rel>``, ``:0:<rel>``, ``<oid>:<rel>``) names, copied to *dst*.

    A spec that names no blob (the file is not in that commit or the index, or a
    repository with no commit yet) is a side that does not exist. A blob over
    *limit* (see :func:`_cap`) is over the cap, unread.
    """
    # ``<rev>:<path>^{blob}`` would read ``^{blob}`` as part of the path, so the
    # object's type is asked for separately.
    rc, oid = _git_text(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", spec],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    if rc != 0 or not _OID_RE.fullmatch(oid):
        if spec.startswith(":0:") and _unmerged(spec[3:], repo, env=env, deadline=deadline):
            # A file mid-merge has conflict stages and no stage 0: there is no
            # one staged copy to compare with, which is not the same as no file.
            raise DiffRefusal("base_missing", "unmerged")
        if not spec.startswith(":0:") and not _path_absent(spec, repo, env=env, deadline=deadline):
            # The tree the path lives in could not be read (a partial clone that
            # could not fetch it, a corrupt object): no proof the file is absent.
            raise DiffRefusal("unreadable", "git_tree_unreadable")
        return Side(exists=False, raw=None, size=0, sha256="")
    rc, obj_type = _git_text(["cat-file", "-t", oid], cwd=repo.cwd, env=env, deadline=deadline)
    if rc != 0:
        # The path names an object git cannot read: never an empty base.
        raise DiffRefusal("unreadable", "git_object_unreadable")
    if obj_type != "blob":
        return Side(exists=False, raw=None, size=0, sha256="")
    rc, size_text = _git_text(["cat-file", "-s", oid], cwd=repo.cwd, env=env, deadline=deadline)
    if rc != 0 or not size_text.isdigit():
        # No size, so nothing is staged: the blob could be past the cap.
        raise DiffRefusal("unreadable", "git_object_unreadable")
    if int(size_text) > _cap(limit):
        # Not read at all: the git object id is no SHA-256 of the bytes.
        return Side(exists=True, raw=None, size=int(size_text), sha256="", over_cap=True)
    deadline = _widen(deadline, deadline_for, int(size_text))
    with safe_open.open_write(dst) as fh:
        r = run_git(
            ["show", "--no-textconv", oid],
            cwd=repo.cwd,
            env=env,
            deadline=deadline,
            stdout=fh,
            stderr=subprocess.DEVNULL,
        )
    if r.returncode != 0:
        raise DiffRefusal("unreadable", "git_show_failed")
    with safe_open.open_read(dst) as fh:
        size, sha, cut = _copy_fd(fh, None, deadline=deadline, limit=limit)
        if cut:
            size = max(size, os.fstat(fh.fileno()).st_size)
    if cut or size > _cap(limit):
        return Side(exists=True, raw=None, size=size, sha256=sha, over_cap=True)
    mode = _git_mode(spec, oid, repo, env=env, deadline=deadline)
    return Side(exists=True, raw=dst, size=size, sha256=sha, mode=mode)


#: What every redaction tag starts with (``[REDACTED: credential]`` and the others).
_MASK_PREFIX = b"[REDACTED"


def stage_text(text: str, dst: Path) -> Side:
    """A side the transcript holds inline."""
    data = text.encode("utf-8", errors="surrogatepass")
    safe_open.write_bytes(dst, data)
    # A transcript side was masked when it was recorded, and the text before the
    # mask is gone: two equal sides that hold a mask cannot show the file was not
    # edited, so each is its own source. A side with no mask is what the file held.
    source = f"masked:{dst.name}" if _MASK_PREFIX in data else ""
    return Side(
        # An empty text is a missing file, the way a record spells a deleted or an
        # unreadable one, unless the record says the file was read and was empty
        # (``session_files.ExistingEmptyText``).
        exists=bool(data) or bool(getattr(text, "existing_empty", False)),
        raw=dst,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        source_id=source,
    )


#: ``session_files.snapshot_sides`` reasons that mean the change has no whole
#: sides to diff; ``snapshot_expired`` is told apart so the viewer can say so.
_SNAPSHOT_BASE_MISSING = frozenset({"not_edited", "still_changing", "no_snapshot"})


def _stage_snapshot_file(
    value: Path | str | None,
    dst: Path,
    *,
    deadline: float,
    deadline_for: DeadlineFor | None = None,
) -> Side:
    """One side ``snapshot_sides`` answered: a stored side on disk, the record's
    whole inline text, or None (absent).

    Inline text is written straight into this diff's staging directory. A stored blob is opened without following a link and must be a regular,
    single-link file, the shape ``blob_store.open_blob`` checked by name; anything
    else, or a blob pruned since, reads as expired.
    """
    if value is None:
        return Side(exists=False, raw=None, size=0, sha256="")
    if isinstance(value, str):
        return stage_text(value, dst)
    try:
        fh = safe_open.open_read(value, single_link=True)
    except OSError as exc:
        raise DiffRefusal("snapshot_expired") from exc
    with fh:
        deadline = _widen(deadline, deadline_for, os.fstat(fh.fileno()).st_size)
        size, sha, over = _copy_fd(fh, dst, deadline=deadline)
        if over:
            size = max(size, os.fstat(fh.fileno()).st_size)
    return Side(
        exists=True,
        raw=None if over else dst,
        size=size,
        sha256=sha,
        over_cap=over,
        source_id=value.name,
    )


def sources_differ(old: Side, new: Side) -> bool:
    """Whether the two sides are known to come from different files (both ids known, and different)."""
    return bool(old.source_id and new.source_id and old.source_id != new.source_id)


def stage_snapshot(
    change: Mapping[str, Any],
    staging: Path,
    *,
    deadline: float,
    deadline_for: DeadlineFor | None = None,
) -> tuple[Side, Side]:
    """``(before, after)`` of one recorded change, through ``session_files.snapshot_sides``.

    *change* locates the change: ``slot_key``, ``path`` and the dashboard
    ``state``, plus the record the job was admitted for (``change``), so a later
    edit of the same file never answers under this job. That helper owns how a
    recorded change maps to its whole sides
    (the record's own pair or the ``blob_store`` copies) and answers
    ``(before, after, reason)``; any reason but ``ok`` refuses the diff.
    """
    from kiro_crew.dashboard import session_files

    before, after, reason = session_files.snapshot_sides(
        str(change.get("slot_key", "")),
        str(change.get("path", "")),
        state=change["state"],
        change=change.get("change"),
    )
    if reason == "snapshot_expired":
        raise DiffRefusal("snapshot_expired")
    if reason == "snapshot_storing":
        # The summary route starts no job while a side is being stored, so this
        # is a capture queued after the job began: a retry finds it written.
        raise DiffRefusal("timeout")
    if reason != "ok":
        raise DiffRefusal("base_missing", reason if reason in _SNAPSHOT_BASE_MISSING else "")
    old = _stage_snapshot_file(
        before, staging / "old.raw", deadline=deadline, deadline_for=deadline_for
    )
    deadline = _widen(deadline, deadline_for, old.size)  # the before side's budget holds
    new = _stage_snapshot_file(
        after, staging / "new.raw", deadline=deadline, deadline_for=deadline_for
    )
    return old, new
