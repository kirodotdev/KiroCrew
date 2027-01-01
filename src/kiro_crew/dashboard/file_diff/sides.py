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
with reason ``unsafe_repo_driver``, and so is a git older than 2.32
(``require_git``). The working file is opened only through the checked no-follow
open (``_open_checked_file``).
"""

from __future__ import annotations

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
    #: The git object id of a side read from git, else "".
    oid: str = ""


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


#: The oldest git the engine runs. Its hardened env relies on ``GIT_CONFIG_COUNT`` (git
#: 2.31) to pin what a read may execute and on ``GIT_CONFIG_GLOBAL`` (git 2.32) to hide the
#: user's own config: an older git ignores both and reads what they hide.
MIN_GIT_VERSION = (2, 32)
_GIT_VERSION_RE = re.compile(r"git version (\d+)\.(\d+)")


def require_git(cwd: str, *, env: Mapping[str, str], deadline: float) -> None:
    """Refuse a git older than :data:`MIN_GIT_VERSION`, before any repository command.

    The answer is ``unsafe_repo_driver`` with detail ``git_too_old``: the file cannot be
    compared here, since the pins that keep a read from running a program would not hold.
    A version that cannot be read is too old.
    """
    rc, out = _git_text(["version"], cwd=cwd, env=env, deadline=deadline)
    if rc != 0:
        raise DiffRefusal("not_git", "git_unavailable")
    found = _GIT_VERSION_RE.match(out)
    version = (int(found[1]), int(found[2])) if found else (0, 0)
    if version < MIN_GIT_VERSION:
        raise DiffRefusal("unsafe_repo_driver", "git_too_old")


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
    require_git(cwd, env=env, deadline=deadline)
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
        checked = files._open_checked_file(
            path, tool_name="file_diff", log_open_failure=False, space_variant=False
        )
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


#: The share of what is left of the diff's deadline the clean-checkout shortcut may use.
#: Any failure inside it (a timeout, an error, a warning) drops the shortcut, never the diff.
_SHORTCUT_SHARE = 0.5

#: The attributes that say how git converts a file as it reads it in.
_CLEAN_ATTRS = ("text", "crlf", "eol", "working-tree-encoding", "ident", "filter")

#: The ``text`` and ``crlf`` values git acts on, as an attributes line spells them. Any
#: other string is no rule to git, so it is left out, as git leaves it out.
_CRLF_SPELLINGS = {"set": "{0}", "unset": "-{0}", "auto": "{0}=auto", "input": "{0}=input"}

#: A ``working-tree-encoding`` name the probe's attributes line may hold: no space, quote
#: or control byte, so the line holds this one value and nothing else.
_ENCODING_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}")

#: The variables that say which global and system config files git reads.
_OPERATOR_CONFIG_VARS = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")


def _with_operator(env: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    """*env* with each of *names* as the operator's own environment has it (or unset)."""
    out = {k: v for k, v in env.items() if k not in names}
    out.update({k: os.environ[k] for k in names if k in os.environ})
    return out


def _operator_config(
    repo: Repo, key: str, kind: str, *, env: Mapping[str, str], deadline: float, scope: str = ""
) -> str | None:
    """*key* as the operator's own git reads it, else None.

    The engine env hides global and system config from every git call. This read of
    one fixed key (``config --get`` starts no program) follows the operator's own
    ``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_SYSTEM`` and ``GIT_CONFIG_NOSYSTEM``, or git's
    defaults when they are unset; nothing else of that env reaches another call.
    """
    args = ["config", *([scope] if scope else []), f"--type={kind}", "--get", key]
    rc, value = _git_text(
        args,
        cwd=repo.cwd,
        env=_with_operator(env, _OPERATOR_CONFIG_VARS),
        deadline=deadline,
        path=kind == "path",
    )
    return value if rc == 0 and value else None


def _user_attributes_in_play(repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether an attributes file outside the repository could convert this file.

    ``core.attributesFile`` set in the global, system, local or worktree config (git
    follows includes), or the default ``$XDG_CONFIG_HOME/git/attributes`` file when none
    is set. The probe pins the attributes file to the null device, so it cannot read
    such a file; the shortcut is not taken, and the file stays ``modified``.
    """
    rc, out = _git_text(
        ["config", "--show-scope", "--get-all", "core.attributesFile"],
        cwd=repo.cwd,
        env=_with_operator(env, _OPERATOR_CONFIG_VARS),
        deadline=deadline,
    )
    if rc == 0 and any(not line.startswith("command") for line in out.splitlines()):
        return True
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.exists(os.path.join(xdg, "git", "attributes"))


def _clean_attrs(repo: Repo, *, env: Mapping[str, str], deadline: float) -> dict[str, str] | None:
    """``check-attr``'s values of :data:`_CLEAN_ATTRS` for the file, else None."""
    name = os.path.basename(repo.rel)  # git reads the path below the folder it runs in
    code, out = _git_text(
        ["check-attr", *_CLEAN_ATTRS, "--", name],
        cwd=repo.cwd,
        env=_with_operator(env, ("GIT_ATTR_NOSYSTEM",)),
        deadline=deadline,
    )
    if code != 0:
        return None
    attrs: dict[str, str] = {}
    for line in out.splitlines():
        # ``<path>: <attribute>: <value>``; the path may hold ``: `` itself, so read from the end.
        parts = line.rsplit(": ", 2)
        if len(parts) == 3:
            attrs[parts[1]] = parts[2]
    return attrs


def _git_reads_text(repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether git's own reading of the attributes is a forced ``text`` rule.

    ``check-attr`` prints ``set`` both for the boolean and for the spelled-out string,
    which git takes for no rule at all. ``ls-files --eol`` prints the rule git acts on.
    """
    rc, out = _git_text(
        ["ls-files", "--eol", "-z", "--", f":(top,literal){repo.rel}"],
        cwd=repo.cwd,
        env=_with_operator(env, ("GIT_ATTR_NOSYSTEM",)),
        deadline=deadline,
    )
    entries = [e for e in out.split("\0") if e]
    if rc != 0 or len(entries) != 1:
        return False
    rule = entries[0].partition("\t")[0].partition("attr/")[2].split()
    return rule[:1] == ["text"]


def _holds_cr(path: Path, *, deadline: float) -> bool:
    """Whether the file at *path* holds a carriage return anywhere."""
    with safe_open.open_read(path) as fh:
        while True:
            remaining(deadline)
            chunk = fh.read(_COPY_CHUNK)
            if not chunk:
                return False
            if b"\r" in chunk:
                return True


def _index_holds_base(base: Side, repo: Repo, *, env: Mapping[str, str], deadline: float) -> bool:
    """Whether the index holds the base blob itself, and that blob holds no CR.

    Under an ``auto`` rule git keeps a CRLF its index entry already holds (its
    ``has_crlf_in_index`` rule). The staged base is the one index blob read here, so
    anything else (another blob, no entry, conflict stages) gives no answer.
    """
    rc, out = _git_text(
        ["ls-files", "--stage", "-z", "--", f":(top,literal){repo.rel}"],
        cwd=repo.cwd,
        env=env,
        deadline=deadline,
    )
    entries = [e.split(None, 3) for e in out.split("\0") if e]
    if rc != 0 or len(entries) != 1 or entries[0][1:3] != [base.oid, "0"]:
        return False
    return base.raw is not None and not _holds_cr(base.raw, deadline=deadline)


def _object_id(
    path: Path, line: str | None, autocrlf: str, *, staging: Path, deadline: float
) -> str | None:
    """The blob id git gives the file at *path* as it reads it in, else None.

    Run in the diff's staging folder, outside every repository, with *line* (the
    line-ending and encoding attributes, for the name ``file``) as the only attributes
    there are: no ``filter`` reaches it, so no driver starts. Without *line* the bytes
    are hashed as they are. Any warning or error gives no answer.
    """
    args = ["-c", "core.safecrlf=false", "-c", f"core.autocrlf={autocrlf}"]
    if line is None:
        args += ["hash-object", "--no-filters", "--", str(path)]
    else:
        rules = staging / "clean.attributes"
        safe_open.write_bytes(rules, f"/file {line}\n".encode("ascii"))
        args = ["-c", f"core.attributesFile={rules}", *args]
        args += ["hash-object", "--path=file", "--", str(path)]
    env = {**git_env(), "GIT_CEILING_DIRECTORIES": str(staging.parent), "GIT_ATTR_NOSYSTEM": "1"}
    r = run_git(
        args,
        cwd=str(staging),
        env=env,
        deadline=deadline,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    oid = (r.stdout or "").strip()
    if r.returncode != 0 or (r.stderr or "").strip() or not _OID_RE.fullmatch(oid):
        return None
    return oid


def _clean_line(attrs: Mapping[str, str]) -> tuple[str, str] | None:
    """``(line, decides)``: the attributes line git's reading comes to, else None.

    *decides* says what sets the line-ending rule: ``"auto"`` (``text=auto``, git's own
    detection), ``"config"`` (no attribute, so ``core.autocrlf``), else ``"attributes"``.
    None when an encoding value cannot be written as it was read.
    """
    words = []
    rule = ""
    for key in ("text", "crlf"):  # git reads ``text`` first, then the legacy ``crlf``
        value = attrs.get(key, "unspecified")
        if value in _CRLF_SPELLINGS:
            words.append(_CRLF_SPELLINGS[value].format(key))
            rule = rule or value
    eol = attrs.get("eol", "unspecified")
    if eol in ("crlf", "lf"):
        words.append(f"eol={eol}")
    encoding = attrs.get("working-tree-encoding", "unspecified")
    if encoding not in ("unspecified", "unset"):
        if encoding == "set" or not _ENCODING_RE.fullmatch(encoding):
            return None  # the boolean names no encoding, and a stray value is no name
        words.append(f"working-tree-encoding={encoding}")
    if rule == "auto":
        return " ".join(words), "auto"
    if rule or eol in ("crlf", "lf"):  # an ``eol`` alone implies ``text``
        return " ".join(words), "attributes"
    return " ".join(words), "config"


def worktree_matches_base(
    base: Side, work: Path, repo: Repo, *, env: Mapping[str, str], deadline: float
) -> bool:
    """Whether the work file *work* is the staged *base* once git's clean conversion is applied.

    A clean ``eol=crlf`` checkout holds CRLF where its blob holds LF, and a file with a
    ``working-tree-encoding`` holds that encoding where its blob holds UTF-8. The answer
    is git's own: ``hash-object`` of the staged copy, read in with the line-ending and
    encoding attributes git reports for the path, against the staged base's own id. It
    runs under its own share of the deadline, and any failure is "no": the file stays
    ``modified`` and the diff goes on.
    """
    now = time.monotonic()
    left = deadline - now
    if left <= 0 or base.raw is None:
        return False
    try:
        return _matches_once_read_in(
            base, base.raw, work, repo, env=env, deadline=now + left * _SHORTCUT_SHARE
        )
    except (DiffRefusal, OSError):
        return False


def _matches_once_read_in(
    base: Side, raw: Path, work: Path, repo: Repo, *, env: Mapping[str, str], deadline: float
) -> bool:
    if _user_attributes_in_play(repo, env=env, deadline=deadline):
        return False
    attrs = _clean_attrs(repo, env=env, deadline=deadline)
    found = None if attrs is None else _clean_line(attrs)
    if attrs is None or found is None:
        return False
    if (
        attrs.get("ident", "unspecified") != "unspecified"
        or attrs.get("filter", "unspecified") != "unspecified"
    ):
        return False  # a conversion the probe does not apply: ident expansion, a filter driver
    line, decides = found
    if "set" in (attrs.get("text"), attrs.get("crlf")) and not _git_reads_text(
        repo, env=env, deadline=deadline
    ):
        return False  # spelled out as the string ``set``, which git reads as no rule
    value = _operator_config(repo, "core.autocrlf", "bool-or-str", env=env, deadline=deadline)
    # ``--type=bool-or-str`` folds ``yes``, ``on``, ``1`` and a valueless key to ``true``.
    autocrlf = (value or "").strip().lower()
    autocrlf = autocrlf if autocrlf in ("true", "input") else "false"
    if not line and autocrlf == "false":
        return False  # nothing converts: the bytes already differ
    auto = decides == "auto" or (decides == "config" and autocrlf != "false")
    if auto and not _index_holds_base(base, repo, env=env, deadline=deadline):
        return False
    want = _object_id(raw, None, autocrlf, staging=work.parent, deadline=deadline)
    got = _object_id(work, line, autocrlf, staging=work.parent, deadline=deadline)
    return want is not None and want == got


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
    return Side(exists=True, raw=dst, size=size, sha256=sha, mode=mode, oid=oid)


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
