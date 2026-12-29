"""Per-process scratch containment for spawned agent (kiro-cli) processes.

Agent sessions have no designated scratch location, so their working residue
-- repository clones, pytest basetemps, probe scripts, screenshots -- lands
in the shared system temp dir, where nothing ties it to the session that made
it and the OS tmp reaper deletes by AGE, killing long-lived in-flight work
while leaving everything younger to accumulate.

Each spawned agent process gets ``<data home>/scratch/<token8>/`` and
the ``TMPDIR``/``TMP``/``TEMP`` triple plus ``KIROCREW_SCRATCH`` pointing at
it, so ``tempfile`` users, pytest basetemps, shell ``mktemp``, and
prompt-guided work products all land somewhere OWNED. On real disk (the data
home), deliberately not tmpfs: agent residue can be large and must not
occupy RAM.

Reclamation is keyed on PROCESS liveness, never on file age:

* Allocation writes a PROVISIONAL owner pid atomically with the directory
  (and fails the allocation otherwise); the spawner replaces it with the
  child's pid right after spawn. There is no general per-teardown sweep --
  agent processes die many ways (clean shutdown, kill escalation, crash,
  gateway restart with survivors), and the positive liveness signal below
  covers every death path by construction. One exception: a Codex runtime's
  private-state directory, which no other process mounts, is reclaimed by its
  own kill once that confirmed the tree dead, through the sweep's one-directory
  mode with no idle wait; every other death is left to the sweep.
* The gateway sweeps hourly (first pass an hour after start -- never on the
  boot path). A directory is reclaimed only when its recorded owner's process
  GROUP is dead AND the whole tree has been idle past the grace window AND,
  on Linux, no live process outside those groups still uses it
  (:mod:`kiro_crew.agent_scratch_users`); a directory with a live owner is
  never touched (agent processes can outlive a gateway restart), an ownerless
  directory is deleted in place only once its repositories' work is saved, and a
  garbled owner file is left for a human. A reclaimed directory that holds a git repository keeps only its work:
  the unpushed commits and uncommitted changes of each repository are saved in
  ``<data home>/rescue`` (:mod:`kiro_crew.agent_scratch_rescue`) and the tree is
  deleted. A tree whose work cannot be saved that way, and an ownerless one
  with an allocator's name under the default root that nothing has written to
  for :data:`_UNOWNED_IDLE_SECONDS` and that holds no repository, is moved into
  the quarantine (:data:`QUARANTINE_DIRNAME`) rather than deleted, stripped
  there of what tools rebuild (package installs, virtual environments, caches,
  pytest basetemps), and deleted from there only after
  :data:`QUARANTINE_TTL_SECONDS`.

The WORK directory follows the session tree, not the process. The scratch
root is masked for every sandboxed process and each spawn is handed back only
its own directory as a private window -- so on their own, a dedicated subagent
process and a companion runtime could not read a brief the parent staged under
``$KIROCREW_SCRATCH``, and a runtime recycled for age or RSS would hand the
sessions it took over an empty directory mid-task. Both therefore receive the
tree's existing directory as a SECOND window (:func:`shared_scratch_window`)
and ``KIROCREW_SCRATCH`` names it (:func:`scratch_env`'s ``shared``), while
the temp triple and the kiro-cli log stay on the process's own directory.
Every process that mounts a tree it did not allocate ADDS itself to the
tree's owner marker (:func:`adopt_owner`) -- a child beside its parent, a
successor beside the predecessor it replaces -- and the sweep keeps a
directory while ANY named pgroup lives. A dead owner over a live user is how
the sweep comes to delete work in progress; naming every user is what rules
it out whichever process dies first (a parent that crashes under its
dedicated children, a successor that fails beside a draining predecessor).

kiro-cli's own log rides along. The CLI writes ``kiro-log/kiro-chat.log`` (plus
``mcp.log`` / ``lsp.log`` beside it) under ``$XDG_RUNTIME_DIR`` when that is
set, else ``$TMPDIR`` -- ONE file per machine, unlinked by whichever process
starts next once it passes 10 MiB. Every long-lived kiro-cli then keeps
writing into its own unlinked inode, which ``du`` cannot see and nothing
frees until the process exits; on Linux the runtime dir is a RAM-backed
tmpfs, so a host running many concurrent agents fills it and systemd stops
creating transient scopes. :func:`scratch_env` therefore pins
``KIRO_CHAT_LOG_FILE`` into this process's OWN scratch directory (the same
place the ``TMPDIR`` fallback already puts it on macOS), so the log is
per-process, on disk, and reclaimed with the directory. kiro-cli never
bounds a log while running, so :func:`cap_kiro_cli_logs` rotates any that
outgrows :data:`KIRO_CLI_LOG_CAP_BYTES` in place. The pin is set only where
that cap can run (:data:`_CAN_CAP_LOGS`): a pinned log nothing bounds is
worse than the CLI's own 10 MiB unlink, so Windows keeps kiro-cli's default
location until the cap runs there.

Sweep hygiene follows the house rules of :mod:`kiro_crew.agents_janitor`:
``os.lstat`` classification, symlinks never followed, deletion only for
direct children of the managed root, per-entry fail-open.

The WRITE side is bound by the same rule, and has to be: a spawned agent OWNS
its scratch directory -- it is that process's own ``TMPDIR`` (:func:`scratch_env`)
-- while the gateway that records the owner marker inside it runs UNSANDBOXED.
So the managed root and the marker are both link-checked before anything is
created or written through them, and the marker is installed by rename instead
of by truncating a name the child can point somewhere else.
"""

from __future__ import annotations

import calendar
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Iterable, MutableMapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from kiro_crew import agent_scratch_users, platform_compat
from kiro_crew.agent_scratch_tool_caches import rebuilt_output
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import (
    config_dir,
    demote_scratch_root_override,
    scratch_root_owner_refusal,
    scratch_root_writer_refusal,
    valid_scratch_root_override,
)
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform_compat_links import strip_extended_length_prefix
from kiro_crew.work_root import _activity_time

if TYPE_CHECKING:
    from kiro_crew.agent_scratch_rescue import Plan as _RescuePlan

logger = logging.getLogger(__name__)

_SUBDIR = "scratch"

#: Owner-pid marker written by the spawner right after the child starts.
OWNER_FILENAME = ".owner"

#: What :func:`record_owner` did. A spawner has to tell a write that could not
#: HAPPEN from one that was REFUSED: the first is hygiene lost (a full disk) and
#: the agent still runs, the second is a live child steering an unsandboxed
#: gateway write and the spawn must not continue. ``"stale"`` is the third
#: don't-continue case and is nobody's fault: the write failed AND the marker it
#: left behind could not be cleared, so the directory still names the gateway.
OwnerOutcome = Literal["recorded", "unwritable", "refused", "stale", "garbled"]

#: A directory younger than this with no ``.owner`` yet is mid-spawn, not an
#: orphan: allocation happens before the child pid exists. Anything older
#: with no owner belongs to a spawn that never completed.
_UNOWNED_GRACE_SECONDS = 3600.0
#: How long nothing may write to a tree with no ``.owner`` before the sweep
#: moves it into the quarantine. With no owner there is no liveness to read,
#: and a failed owner update leaves a live process's tree unowned on purpose
#: (:func:`adopt_owner`), so only a quiet spell far past a session's ends it.
_UNOWNED_IDLE_SECONDS = 7 * 24 * 3600.0

#: The sweep's holding area, a directory of the managed root. A dead, idle tree
#: that holds a git repository whose work :mod:`agent_scratch_rescue` could not
#: save is moved here instead of being deleted: a dead owner says the PROCESS
#: ended, not that the work in a clone is saved. An ownerless tree
#: with an allocator's name (:data:`_ALLOCATED_NAME`) comes here too, after
#: :data:`_UNOWNED_IDLE_SECONDS` with no write. Inside the
#: root, the move is a rename on one filesystem (no copy that can fail halfway),
#: and the quarantined tree stays as masked from sandboxed processes as the root
#: is. No allocated name can collide with it: those are eight hex characters.
QUARANTINE_DIRNAME = ".quarantine"
#: Where a save keeps git's temporary files: inside the scratch root, so as masked
#: from every sandboxed process as the root is. Its name is no allocator's, so the
#: sweep leaves it alone.
RESCUE_TMP_DIRNAME = ".rescue-tmp"
#: How long a quarantined tree is kept, counted from its move. Long enough for a
#: user to notice the log line and recover the work; bounded so that kept trees
#: do not fill the disk.
QUARANTINE_TTL_SECONDS = 14 * 24 * 3600.0
#: A quarantined tree is named ``<UTC move time>-<its scratch name>``; the time
#: is what the expiry reads, and stripping it gives back the original name.
_QUARANTINE_STAMP = "%Y%m%dT%H%M%SZ"
_QUARANTINED_NAME = re.compile(r"(\d{8}T\d{6}Z)-(.+)")
#: The longest a young quarantined tree whose top folder is unchanged goes
#: without a full strip walk (:func:`_strip_unless_unchanged`).
_STRIP_RECHECK_SECONDS = 24 * 3600.0
#: A top folder changed this recently is not marked: a second change in the
#: same timestamp tick would leave its times as they were.
_STRIP_MARK_SETTLE_SECONDS = 2.0
#: Each young quarantined tree whose last strip was complete: its top folder's
#: (device, inode, mtime_ns, ctime_ns) read before that walk, and the walk's sweep time.
_STRIPPED_TREES: dict[str, tuple[tuple[int, int, int, int], float]] = {}
#: How long after a kept tree's live user was named in a WARNING the sweep names
#: it again at that level: about once a day while the tree is held, not on every
#: hourly sweep (the sweeps between log it at DEBUG).
_KEPT_REWARN_SECONDS = 24 * 3600.0
#: Each tree the sweep keeps for a live user it does not own: that user's pid,
#: its start id (so a recycled pid reads as a new user) and the sweep time of its
#: last WARNING (:func:`_log_kept`). Dropped when a sweep finds no live user of
#: the tree, and at the end of each full sweep once the tree is gone or the pid
#: has exited (:func:`_forget_kept`).
_KEPT_WARNED: dict[str, tuple[int, str | None, float]] = {}
#: A name :func:`allocate_scratch` gives (eight hex characters) or gave in older
#: releases (``<label>-<8 hex>``). Only such an ownerless tree is the sweep's to move.
#: In the older form the token must hold a letter, so a dated folder
#: (``backup-20261105``) never reads as one.
_ALLOCATED_NAME = re.compile(r"[0-9a-f]{8}|[A-Za-z0-9._-]{1,40}-(?=[0-9]*[a-f])[0-9a-f]{8}")
#: The entries git looks for in a git directory, plus the one a linked
#: worktree's directory carries. Any two of them in one directory make it a
#: repository for the sweep (:func:`holds_git_repository`).
_GIT_DIR_ENTRIES = ("HEAD", "objects", "refs", "commondir")
#: Names tools write at the top of a scratch tree, which is the session's TMPDIR:
#: telemetry spools and the AWS credential handout. Not work, so not a reason to keep
#: the tree whole; they are deleted with it.
_TOOL_TEMP = re.compile(r"mcs-telemetry-.*\.log|toolbox-telemetry-.*|aws-handout")
#: What git itself keeps at the top of a bare repository; anything else there is
#: not saved by the rescue, so it keeps the tree whole.
_BARE_NAMES = frozenset(
    {
        "HEAD",
        "config",
        "description",
        "hooks",
        "info",
        "objects",
        "refs",
        "packed-refs",
        "logs",
        "worktrees",
        "modules",
        "branches",
        "shallow",
        "FETCH_HEAD",
        "ORIG_HEAD",
        "commondir",
        "index",
        "COMMIT_EDITMSG",
        "gc.log",
        "config.worktree",
        "lfs",
    }
)
#: Directories a tool rebuilds from the work itself: package installs, bytecode
#: and tool caches. The sweep neither looks for repositories inside them nor
#: keeps them in the quarantine (:func:`_regenerable`).
_REGENERABLE_DIRNAMES = frozenset(
    {"node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox"}
)
#: The file every Python virtual environment holds at its top.
_VENV_MARKER = "pyvenv.cfg"
#: pytest's per-user basetemp, made directly under ``$TMPDIR`` -- which is the
#: scratch directory. Test suites ``git init`` throwaway repositories there by
#: the hundred, so it is judged only at the top of a scratch tree, where pytest
#: puts it, and never as a name deeper down.
_BASETEMP_PREFIX = "pytest-of-"

#: kiro-cli's log directory INSIDE a scratch dir, and the files it writes there.
#: The chat log MUST keep its default name: kiro-cli places ``mcp.log`` and
#: ``lsp.log`` beside the chat log only when it is named ``kiro-chat.log``.
KIRO_CLI_LOG_SUBDIR = "kiro-log"
KIRO_CLI_CHAT_LOG_NAME = "kiro-chat.log"
KIRO_CLI_LOG_NAMES = (KIRO_CLI_CHAT_LOG_NAME, "mcp.log", "lsp.log")
#: kiro-cli's own override for the chat log path.
KIRO_CHAT_LOG_FILE_ENV = "KIRO_CHAT_LOG_FILE"
#: A live kiro-cli log larger than this is rotated in place. At the CLI's
#: default level a process writes a few KiB a minute; ``KIRO_LOG_LEVEL=debug``
#: writes ~40 MiB a minute, and the cap exists for that setting.
KIRO_CLI_LOG_CAP_BYTES = 64 * 1024 * 1024
#: Newest bytes preserved in ``<name>.1`` when a log is rotated.
KIRO_CLI_LOG_KEEP_BYTES = 8 * 1024 * 1024
#: How often the gateway runs :func:`cap_kiro_cli_logs`. Bounds the overshoot
#: past the cap to ``interval x write rate``.
KIRO_CLI_LOG_CAP_INTERVAL_SECONDS = 300

#: The cap needs ``openat``-style descriptor-relative opens and ``O_NOFOLLOW``
#: to act on a directory the SUBJECT process owns; without them it does nothing.
_CAN_CAP_LOGS = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "pread")
    and os.open in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
)


class ScratchBoundaryError(Exception):
    """A scratch path is a link, so writing through it would leave the boundary.

    Deliberately NOT an ``OSError``. Every write site here carries an ``except
    OSError`` branch meaning "the write did not happen, and the grace-window
    rule covers an unowned dir", and a planted link is not a failed write, so
    it must not read as one.

    The same event has two right answers, which is why the two raise sites are
    handled differently:

    * from :func:`allocate_scratch` no child exists yet, and scratch is hygiene
      rather than a spawn prerequisite -- the spawners catch this beside
      ``OSError`` and spawn with inherited temp.
    * from :func:`record_owner` a child is already LIVE and is aiming an
      unsandboxed gateway write at a path of its own choosing -- the spawners'
      live-process guard reaps it, which stops the attempt instead of declining
      one write of it.
    """


class SharedScratchJoinError(ScratchBoundaryError):
    """A live process could not JOIN the owner marker of a tree it INHERITED.

    Raised by the spawners at their :func:`adopt_owner` site only -- never for
    the process's own directory -- so a caller that inherits on behalf of a
    slot (``session_background.get_bg_session``) can tell "the inherited tree
    is unjoinable" apart from "this process's own marker was tampered with":
    the first is grounds to abandon the inherit and spawn again on a fresh
    tree, the second says nothing about the inherited tree, which still holds
    the sessions' staged work and must be kept for the next attempt.
    """


def scratch_root() -> Path:
    """The managed root: ``KIROCREW_SCRATCH_ROOT`` if set and safe, else
    ``<data home>/scratch``.

    The override points the bulky, disposable scratch tree at an explicit
    directory independent of ``KIROCREW_HOME`` -- its reason to exist is the
    Windows case where staged self-update installers under scratch fill the
    system drive. An override naming a filesystem/drive root or a known
    system directory is refused by :func:`valid_scratch_root_override` and
    logged once, falling back to ``config_dir()/scratch`` -- the same
    ignore-and-fall-back contract :func:`config_dir` applies to an unsafe
    ``KIROCREW_HOME``. ``KIROCREW_SCRATCH`` (no ``_ROOT``) is unrelated: it is an
    OUTPUT written by :func:`scratch_env` to tell child processes where their
    scratch is, and setting it changes nothing here.

    The override is used AS the managed root, so the subdirectory the sweep and
    allocator operate on is the overridden path itself. :func:`valid_scratch_root_override`
    resolves and validates the override ONCE and pins it for the process lifetime, and it
    is honoured on Windows ONLY (refused with a logged reason on every other platform,
    falling back to ``config_dir()/scratch``). It also REJECTS a symlinked or junctioned
    override name, a crew home, the workspace, a system directory, and an unresolvable path,
    falling back the same way. The link/junction refusal in :func:`allocate_scratch` still
    fires on a link planted at an allocation BELOW that resolved root, exactly as it does
    under the default location.
    """
    override = valid_scratch_root_override()
    if override is not None:
        return override
    # A set-but-refused override logs its reason once per distinct value when the override
    # pin is computed (see ``config.paths._resolve_scratch_root_override``); here we only
    # fall back to the guarded default root.
    return config_dir() / _SUBDIR


def _refuse_unless_root_answers(root: Path) -> None:
    """Refuse an allocation whose data home or *root* does not answer within the
    sensitive-path resolver's bound, rather than hold its spawn on a hung share.

    A hung data home raises :class:`~kiro_crew.sandbox_seals.SandboxCeilingUnsealable`, not
    an ``OSError``: the spawn reads the data home again right after, so running without
    scratch would only move the hang there. A hung *root* alone raises
    :class:`TimeoutError`, so the allocation fails like a failed write and its spawn runs
    with the inherited temp folder."""
    # Call-time imports: the sandbox and security modules load after this one.
    from kiro_crew.sandbox_roots_answer import refuse_unless_paths_answer
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable

    refuse_unless_paths_answer([str(config_dir())])
    try:
        refuse_unless_paths_answer([str(root)])
    except SandboxCeilingUnsealable as exc:
        raise TimeoutError(str(exc)) from exc


def _refuse_linked(path: Path, what: str) -> None:
    """Refuse *path* when it is a symlink or a Windows directory junction.

    :func:`platform_compat.is_link_or_junction`, never ``os.path.islink``:
    ``islink`` reports False for a junction, so an ``islink``-only guard would
    leave the one platform without ``O_NOFOLLOW`` following exactly the link
    the other two refuse.

    *what* is the path SHAPE for the log -- a managed-root or marker name plus
    the allocation's own ``<token8>`` basename. Never the target: which
    file a planted link names is the attacker's input, and nothing an operator
    can act on.
    """
    if not platform_compat.is_link_or_junction(path):
        return
    logger.warning("agent-scratch: refusing to write through a linked %s", what)
    raise ScratchBoundaryError(f"agent scratch {what} is a link")


def _write_owner_marker(directory: Path, pids: "int | Iterable[int]") -> None:
    """Install *pids* as *directory*'s owner marker, never following a link.

    One pid per line. A single owner is the ordinary shape; a successor that
    adopts a tree APPENDS itself (:func:`adopt_owner`), so a marker can name
    the draining predecessor and the live successor at once and the sweep keeps
    the directory while ANY of them lives.

    Two independent guards, because neither does the other's job:

    * an ``lstat`` REFUSAL on the directory and on the marker, so a planted
      link is a reported boundary event the caller can act on;
    * an ATOMIC INSTALL -- :func:`kiro_crew.atomic_write.atomic_write` stages
      the bytes in an ``O_EXCL`` temp beside the marker and moves it on with
      ``os.replace``, which does not follow the final component on any
      platform. A link planted in the window after the lstat therefore
      replaces the LINK, and its target keeps its contents; the previous
      ``Path.write_text`` opened ``O_WRONLY|O_CREAT|O_TRUNC`` by name and
      truncated that target instead.

    The directory must also already BE a directory, for the reason given at
    that check: the atomic install would otherwise create one.

    What is left is an ANCESTOR swapped between the lstat and the staging open.
    Closing that needs descriptor-relative traversal, which Windows does not
    expose -- ``atomic_write._refuse_linked_parent`` documents the same
    residual window for secret writes -- so an lstat refusal plus a
    non-following install is the portable ceiling here, not a chosen floor.
    """
    _refuse_linked(directory, f"scratch dir {directory.name!r}")
    if not _is_plain_dir(directory):
        # Absent, or replaced by a file. NOT an attack signal -- the allocation
        # can simply be gone -- but it still must not reach the write:
        # ``atomic_write`` does ``mkdir(parents=True, exist_ok=True)`` on the
        # parent, which ``Path.write_text`` never did, so an absent directory
        # would be built back. That resurrects a dir nothing allocated, and if
        # the managed root had been swapped for a link since the allocation
        # checked it, builds that tree under the link's target. An ``OSError``
        # lands in the fail-open branch, where a write that could not happen
        # belongs.
        raise NotADirectoryError(f"agent scratch dir is not a directory: {directory.name}")
    marker = directory / OWNER_FILENAME
    _refuse_linked(marker, f"{OWNER_FILENAME} in {directory.name!r}")
    if isinstance(pids, int):
        pids = (pids,)
    atomic_write(marker, "\n".join(str(pid) for pid in pids))


#: Largest owner marker this module will read. Pids are at most 11 bytes each
#: and a tree names its LIVE users only (:func:`adopt_owner` prunes the dead),
#: so a real marker is a few hundred bytes; anything past this is not a marker
#: this code wrote. The marker sits inside a directory the agent process owns
#: and writes, so an unbounded read here would hand that process the
#: gateway's memory (a marker replaced with a link to ``/dev/zero``, or simply
#: a huge regular file).
_OWNER_MARKER_MAX_BYTES = 4096

#: Largest pid a marker may name: the C ``int`` the kernel's pid_t is on every
#: supported platform. ``os.killpg`` raises ``OverflowError`` -- not
#: ``OSError`` -- past it, so a marker naming a bigger number would escape the
#: liveness probe's error handling instead of reading as dead.
_PID_MAX = 2**31 - 1


def _read_owner_pids(marker: Path) -> tuple[int, ...]:
    """The pids a marker names, one per line, read as a BOUNDED regular file.

    The marker lives in the agent's own directory, so it is read the way the
    log cap reads the agent's logs: lstat-refused when it is a link
    (:class:`ScratchBoundaryError`), opened ``O_NOFOLLOW`` where the platform
    has it so a link planted after the lstat is not followed either, opened
    ``O_NONBLOCK`` so a FIFO planted there cannot park the reader, checked
    with ``fstat`` to be a regular file no larger than
    :data:`_OWNER_MARKER_MAX_BYTES`, and read only that far. Anything else --
    absent (``OSError``), not regular, oversized, not integers, or an integer no
    process can have (``ValueError``: non-positive or past :data:`_PID_MAX`) --
    is not a marker this code wrote, and the callers treat it as absence of
    evidence, never as a pid.
    """
    _refuse_linked(marker, f"{OWNER_FILENAME} in {marker.parent.name!r}")
    # O_NONBLOCK: a FIFO planted at the marker's name passes the link check and
    # O_NOFOLLOW, and a blocking O_RDONLY open of a FIFO with no writer never
    # returns -- from the sweep or from a spawn's adopt, on an executor thread.
    # Non-blocking, the open returns at once and the fstat below rejects it as
    # not a regular file; for a regular file the flag changes nothing.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(marker, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("owner marker is not a regular file")
        if info.st_size > _OWNER_MARKER_MAX_BYTES:
            raise ValueError("owner marker is larger than any this module writes")
        # To EOF, not one read: a short read would hand back a PREFIX of the
        # marker, and a prefix that names only dead pids reads as a dead owner
        # over the live one the tail names -- the deletion this marker exists to
        # prevent. Bounded by the cap, so a file that grows under the read
        # cannot be read without end.
        chunks: list[bytes] = []
        remaining = _OWNER_MARKER_MAX_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > _OWNER_MARKER_MAX_BYTES:
        raise ValueError("owner marker is larger than any this module writes")
    pids = tuple(int(line) for line in data.decode("utf-8").split() if line)
    if not pids:
        raise ValueError("empty owner marker")
    if any(pid < 1 or pid > _PID_MAX for pid in pids):
        raise ValueError("owner marker names a pid no process can have")
    return pids


def _discard_owner_marker(directory: Path) -> bool:
    """Remove *directory*'s owner marker after a FAILED update; did it go?

    ``atomic_write`` stages into a temp and moves it on, so a write that never
    completed leaves the PREVIOUS marker byte-for-byte intact. On the update
    path those previous bytes are the provisional pid of the SPAWNING gateway,
    and a stale owner is worse than none: the gateway exits, its pgroup goes
    dead, and the next boot sweep reads dead-owner-plus-idle on a directory
    whose real owner -- the child, spawned ``start_new_session=True`` -- is
    still alive holding it. An UNOWNED dir is kept until nothing has written
    to it for :data:`_UNOWNED_IDLE_SECONDS`, so removing the marker is what
    keeps that child's temp dir.

    ``os.unlink`` removes a link itself and never follows one, but the marker
    is still lstat-refused first, matching :func:`_refuse_linked`'s rule that
    nothing here acts on a path the child has turned into a link.

    False means the stale marker SURVIVED -- a Windows file lock on the marker
    is the reachable case, since deleting a file another process holds open is
    refused there. The caller must not treat that as hygiene lost: the
    directory still names a pid that dies with the gateway, which is the whole
    condition this discard exists to prevent.
    """
    marker = directory / OWNER_FILENAME
    if platform_compat.is_link_or_junction(marker):
        logger.warning(
            "agent-scratch: refusing to discard a linked %s in %r",
            OWNER_FILENAME,
            directory.name,
        )
        return False
    try:
        os.unlink(marker)
    except FileNotFoundError:
        return True  # never installed, or already gone
    except OSError:
        logger.debug(
            "agent-scratch: could not discard owner marker for %r", directory.name, exc_info=True
        )
        return False
    return True


def allocate_scratch(label: str) -> Path:
    """Create and return a fresh scratch dir for ONE agent process.

    *label* is a human attribution hint (a session key or ``runtime``), written
    to the debug log and never into the name: the directory is named by its
    random token alone, which makes it unique and its sweep single-owner. The
    name stays short because the MCP servers an agent starts inherit it as their
    temp dir, and one that binds a Unix socket below it needs the room
    (``sun_path`` is 104 bytes on macOS, 108 on Linux and Windows).

    A PROVISIONAL owner (the spawning process) is recorded inside the same
    allocation step: deletion is permitted only for owned-and-dead-and-idle
    directories, so a dir that cannot get an owner must not exist at all --
    if the owner write fails (ENOSPC, inode exhaustion), the dir is removed
    and the failure propagates, degrading the spawn to inherited temp.
    :func:`record_owner` later replaces the provisional pid with the child's.

    Raises :class:`ScratchBoundaryError` when the managed root is a link, and
    :class:`~kiro_crew.sandbox_seals.SandboxCeilingUnsealable` when the data home does
    not answer (:func:`_refuse_unless_root_answers`).
    """
    root = scratch_root()
    # Decide whether THIS root is a relocated override from ``root`` ALONE -- a single read of
    # the pin, inside ``scratch_root()`` -- never a second ``valid_scratch_root_override()``.
    # A concurrent allocation that refuses its own owner re-check calls
    # ``demote_scratch_root_override`` (clearing the pin); a second read here could then return
    # ``None`` AFTER ``scratch_root()`` already handed us the override as ``root``, and the
    # adoption checks would be skipped on a foreign-created directory. Comparing ``root`` to the
    # guarded default (the same expression ``scratch_root()`` falls back to) is independent of
    # the pin's later state: any non-default root -- which only a relocated override produces --
    # always gets the owner/lock/writer checks, failing safe even if the pin changes again.
    is_relocated_root = root != config_dir() / _SUBDIR
    _refuse_unless_root_answers(root)
    # Twice around the mkdir, which is both the step a pre-planted link
    # subverts and the moment one could win the race with the first check:
    # ``mkdir(parents=True, exist_ok=True)`` SUCCEEDS on a link to a directory,
    # so without this every allocation -- and the sweep's ``shutil.rmtree``
    # target -- lands under whatever that link names. Only the ``scratch``
    # component is judged, never the data home above it: reaching a home
    # directory through a link is ordinary, and refusing it would break every
    # spawn on such a host rather than protect it.
    _refuse_linked(root, f"managed root {_SUBDIR!r}")
    mkdirs_owner_only(root)
    _refuse_linked(root, f"managed root {_SUBDIR!r}")
    # When the root is a relocated override (``KIROCREW_SCRATCH_ROOT``), lock it to the
    # owner. The default root inherits the owner-only ACL ``ensure_data_home`` sets on the
    # data home, but an override points at an arbitrary directory whose ACL is whatever its
    # parent gives it -- and the ``mode=0o700`` above is ignored on Windows, so without this
    # a relocated root on e.g. ``D:\`` keeps the drive's default ACL (Authenticated Users
    # Modify) and another local user could read or replace this session's scratch.
    #
    # The validator refuses a relocated root the current user does not own, but it does so
    # on the resolved value and CACHES the result (keyed on the raw env string). When the
    # root does not exist yet at validation time -- the boot sweep calls ``scratch_root()``
    # before any ``mkdir`` -- the validator has nothing to check and the cached accept pins.
    # In the window before this allocation, another local user on a shared drive can create
    # the override path and own it; the ``mkdir(exist_ok=True)`` above then adopts THEIR
    # directory, and ``restrict_dir_to_owner`` only rewrites the access list -- it never
    # changes the owner -- so tightening it would cement the foreign owner's control over
    # every session's scratch. So re-run the owner decision HERE, on the created directory,
    # before tightening: :func:`config.paths.scratch_root_owner_refusal` is the SAME helper
    # the validator uses, so the two cannot drift. On refusal (foreign, or an owner that
    # cannot be read) fall back fail-closed to the guarded default root
    # (``config_dir()/scratch``), which carries the data home's owner-only ACL -- the same
    # outcome the validator produces for an EXISTING foreign root.
    if is_relocated_root:

        def _fall_back_to_default(refusal: str) -> Path:
            # Demote the pin so ``scratch_root()`` -- which the sweep (:func:`sweep_dead_scratch`),
            # the log cap (:func:`cap_kiro_cli_logs`) and the shared-window join all read --
            # returns the SAME guarded default this allocation now falls back to. The pin was
            # computed while the root was absent (a cached accept), so without this it keeps
            # returning the refused override and those readers operate on the foreign-owned
            # directory while allocations land in the default. See
            # :func:`config.paths.demote_scratch_root_override`.
            demote_scratch_root_override(refusal)
            fallback = config_dir() / _SUBDIR
            _refuse_linked(fallback, f"managed root {_SUBDIR!r}")
            mkdirs_owner_only(fallback)
            _refuse_linked(fallback, f"managed root {_SUBDIR!r}")
            return fallback

        # Two-step adoption of a relocated root. FIRST decide the OWNER only
        # (:func:`scratch_root_owner_refusal`): accept the current user, or
        # ``BUILTIN\Administrators`` when this token is itself an admin (an elevated creator);
        # refuse SYSTEM, TrustedInstaller, any other owner, and an unreadable owner.
        owner_refusal = scratch_root_owner_refusal(root)
        if owner_refusal is not None:
            root = _fall_back_to_default(owner_refusal)
        else:
            # THEN lock it owner-only. ``restrict_dir_to_owner`` is the same helper the data
            # home uses; a no-op-shaped owner-only tighten on POSIX, an owner-only ACL on
            # Windows -- which also removes the inherited ``Authenticated Users: Modify`` ACE a
            # secondary-drive directory starts with. It is fail-loud (raises ``OSError`` when
            # the ACL cannot be rewritten); a lock we cannot complete leaves the inherited
            # replaceable-writer ACE in place, so treat it like the owner and writer refusals
            # and fall back fail-closed to the guarded default rather than letting the error
            # abort every spawn while the override is set.
            try:
                platform_compat.restrict_dir_to_owner(root)
            except OSError as exc:
                root = _fall_back_to_default(f"owner-only lock failed: {exc}")
            else:
                # FINALLY, AFTER the lock, run the writer check: the inherited replaceable-writer
                # ACE is gone now, so the documented ``D:\kirocrew-scratch`` case passes; if a
                # foreign writer somehow survives the lock, fall back fail-closed to the default.
                writer_refusal = scratch_root_writer_refusal(root)
                if writer_refusal is not None:
                    root = _fall_back_to_default(writer_refusal)
    path = root / secrets.token_hex(4)
    # No ``exist_ok``: ``mkdir`` never follows the final component, so this
    # already fails on anything sitting at the name, a link included.
    platform_compat.mkdir_with_user_entry(path)
    try:
        _write_owner_marker(path, os.getpid())
    except (OSError, ScratchBoundaryError):
        shutil.rmtree(path, ignore_errors=True)
        raise
    logger.debug("agent-scratch: allocated %r for %r", path.name, label)
    return path


def record_owner(path: Path, pid: int) -> OwnerOutcome:
    """Record the spawned child's pid so the boot sweep can check liveness.

    Reports which of four things happened, because a spawner must act on two
    of them and must not act on the other two:

    * ``"recorded"`` -- the marker now names *pid*.
    * ``"unwritable"`` -- an ``OSError``, and still fail-open: scratch is
      hygiene, an unowned dir is covered by the grace-window rule, and failing
      a spawn because the disk is full would stop the agent for a reason that
      is not a security one. The stale marker is DISCARDED first, so the
      directory really is unowned rather than still labelled with the
      provisional gateway pid (see :func:`_discard_owner_marker`).
    * ``"stale"`` -- the write failed AND the discard could not clear what it
      left, so the directory still names the gateway. The spawners fail the
      spawn on this exactly as they do on a refusal, for a different reason:
      not an attack, but a marker that will read as a dead owner over a live
      child, which is how the sweep comes to delete work in progress. Reaping
      the child is recoverable; deleting its temp dir later is not.
    * ``"refused"`` -- the directory or the marker is a LINK. The child is live
      by now and owns this directory, so a link there is it steering this
      unsandboxed gateway write. Nothing is written, and the spawners fail the
      spawn on it, reaping the child rather than leaving it running with one
      declined write behind it.

    A refusal is REPORTED rather than raised for two reasons. It keeps this
    callable from a caller that cannot absorb an exception without leaking the
    process it is recording, and it keeps the two "did not write" answers
    distinguishable: an exception for one beside a silent return for the other
    collapses them at every call site that already catches ``OSError``.
    """
    try:
        _write_owner_marker(path, pid)
    except ScratchBoundaryError:
        return "refused"  # already logged at warning by _refuse_linked
    except OSError:
        # Fail-open: the sweep never deletes an UNOWNED dir in place, so a
        # failed write leaves one that is kept until a week passes with no
        # write, and then only moved into the quarantine -- but only once the
        # provisional marker is gone, because a failed atomic write leaves the
        # gateway's pid in place and a STALE owner reads as dead to the sweep
        # while the child it names is still running.
        logger.debug("agent-scratch: could not record owner for %r", path.name, exc_info=True)
        if not _discard_owner_marker(path):
            logger.warning(
                "agent-scratch: %r still names this gateway after a failed owner update",
                path.name,
            )
            return "stale"
        return "unwritable"
    return "recorded"


#: Serializes read-modify-write of a marker across the gateway's executor
#: threads: two children of one parent spawn concurrently and both adopt the
#: same tree, and an unlocked append would drop one of them from the marker.
_ADOPT_LOCK = threading.Lock()


def adopt_owner(path: Path, pid: int) -> OwnerOutcome:
    """ADD *pid* to *path*'s owner marker, keeping every LIVE pid already named.

    For every process that mounts a tree it did not allocate: a dedicated
    subagent process or companion runtime beside its parent, a successor
    runtime beside the predecessor it replaces. Replacing the marker
    (:func:`record_owner`) would be wrong in both directions -- a child or a
    successor that then fails leaves a dead pid over a tree its parent or
    predecessor still writes, and a marker that keeps naming only the
    allocator lets that process's exit read as dead-owner over live users.
    Naming EVERY user keeps the directory exactly as long as any of them runs
    (:func:`sweep_dead_scratch` keeps a dir while ANY recorded pgroup lives).

    Pids whose process group is already dead are dropped on the way, so a tree
    that chains through many recycles carries a bounded marker rather than
    every pid it ever had. The read-modify-write is serialized with
    :data:`_ADOPT_LOCK` -- concurrent adopters of one tree are ordinary
    (siblings of one fan-out), and an unlocked append would lose one.

    The marker is read through :func:`_read_owner_pids` -- lstat-refused when
    linked, opened without following, bounded -- because it sits in a
    directory the agent process writes. An ABSENT marker is left absent and
    reported ``"recorded"``: an unowned tree leaves the root only after
    :data:`_UNOWNED_IDLE_SECONDS` with no write, and then for the quarantine,
    while a marker naming only *pid* would make the allocator's tree
    reclaimable the hour after *pid* exits. A marker that is not one this
    module wrote (garbled, oversized, not a regular file) is ``"garbled"``
    without a write: the sweep skips such a tree for good, so
    mounting it risks a leak and never a deletion, and the spawner proceeds
    with a warning -- a fatal answer here would let anything that can write
    the tree (every agent process it is mounted into) veto every later spawn
    on it. Only a planted LINK is ``"refused"``: that one steers a gateway
    write, and the spawn must not carry on.

    Other outcomes as for :func:`record_owner`, with one deliberate asymmetry on
    the failure side. ``"unwritable"`` still discards the marker first: a tree whose
    marker names only the predecessor would be swept the hour after that process
    exits while the successor is using it, and an UNOWNED tree is never deleted
    in place -- a move a human can undo beats a deletion nobody can.
    ``"stale"`` (the discard failed too) is then the don't-continue case the
    spawner reaps on, exactly as it does for its own directory.
    """
    marker = path / OWNER_FILENAME
    try:
        with _ADOPT_LOCK:
            try:
                existing = _read_owner_pids(marker)
            except FileNotFoundError:
                # UNOWNED: the sweep leaves it in place until a week passes
                # with no write, and writing a marker naming only *pid* would
                # make the tree reclaimable the hour after *pid* exits while
                # the process that allocated it may still be using it.
                logger.debug("agent-scratch: %r is unowned; nothing to join", path.name)
                return "recorded"
            except ValueError:
                # Not a marker this module wrote (garbled, oversized, not a
                # regular file): nothing is written over it, and the tree is
                # one the sweep skips for good (it reads the same ValueError),
                # so the join is unnecessary for safety and the spawner may
                # proceed. Distinct from a planted link because a garbled
                # marker steers nothing -- it only leaks.
                logger.warning(
                    "agent-scratch: %s in %r is not a marker this module wrote; the tree "
                    "is left as-is and will not be swept",
                    OWNER_FILENAME,
                    path.name,
                )
                return "garbled"
            live = tuple(p for p in existing if p != pid and _pgroup_alive(p))
            _write_owner_marker(path, (*live, pid))
    except ScratchBoundaryError:
        return "refused"
    except OSError:
        logger.debug("agent-scratch: could not adopt owner for %r", path.name, exc_info=True)
        if not _discard_owner_marker(path):
            logger.warning(
                "agent-scratch: %r still names only its previous owner after a failed adoption",
                path.name,
            )
            return "stale"
        return "unwritable"
    return "recorded"


#: Serializes the sweep's final look-and-delete against a spawn's
#: validate-and-touch (:func:`shared_scratch_window`), so neither can interleave
#: the other's two steps: the sweep never removes a tree a spawn has just marked
#: active, and a spawn never marks a tree the sweep is already removing. Held
#: across lstat/utime, the rescue's publish and worktree removal, and the rmtree;
#: never across marker I/O or the git that saves the work.
_SWEEP_LOCK = threading.Lock()


def shared_scratch_window(path: Path | None) -> Path | None:
    """The scratch dir another process of the same session tree may be handed, or None.

    A path this returns is marked ACTIVE for the sweep's grace window (its
    directory mtime is refreshed under :data:`_SWEEP_LOCK`): the spawner mounts
    it next and its new user cannot be in the owner marker before the process
    exists, while the allocator may already be dead and the tree idle -- the
    crash-recovery case -- and an hourly sweep landing between the mount and
    the adoption would otherwise delete it. The sweep's own rule (a tree with
    a fresh mtime is in use, whoever owns it) then holds the tree for the hour
    a spawn needs seconds of; nothing has to be released, and a second heir
    validating the same tree simply refreshes it again.

    Returns *path* when it is a plain directory directly under the managed
    root; None (and a debug line) for anything else -- absent, a link, a file,
    or a path outside the root -- so the spawner falls back to the child's own
    directory alone. Fail-open in the same sense as the rest of this module:
    losing the shared window costs the child visibility, not the spawn.
    """
    if path is None:
        return None
    root = scratch_root()
    if path.parent != root:
        logger.debug("agent-scratch: shared window %r is not under the managed root", path.name)
        return None
    # The lstat and the touch are one step under the sweep lock, so the sweep
    # cannot remove the tree between "it exists" and "it is active".
    with _SWEEP_LOCK:
        if platform_compat.is_link_or_junction(path) or not _is_plain_dir(path):
            logger.debug("agent-scratch: shared window %r is gone or not a plain dir", path.name)
            return None
        try:
            if os.utime in os.supports_follow_symlinks:
                os.utime(path, None, follow_symlinks=False)
            else:
                os.utime(path, None)  # lstat above already refused a link
        except OSError:
            # No refresh means no hold. That only matters for a tree the sweep
            # could take: a readable marker naming only dead pids, or none. A
            # tree with a live owner is never swept whatever its mtime, and a
            # garbled marker is never swept either, so those are handed out as
            # before. The dead-owner and unowned trees are exactly what the hold
            # protects -- without it the sweep may take the tree from under the
            # mount, so the window is refused and the spawn falls back to its
            # own directory: visibility lost, not files.
            if _sweep_could_reclaim(path):
                logger.warning(
                    "agent-scratch: could not refresh shared window %r, which has no live "
                    "owner; not mounting a tree the sweep may reclaim",
                    path.name,
                    exc_info=True,
                )
                return None
            logger.debug(
                "agent-scratch: could not touch shared window %r", path.name, exc_info=True
            )
    return path


def _sweep_could_reclaim(path: Path) -> bool:
    """Would :func:`sweep_dead_scratch` judge *path* reclaimable on its owner alone?

    True for a readable marker naming no live process group, and for an absent
    one, since under the default root the sweep moves an unowned allocated tree
    into the quarantine after :data:`_UNOWNED_IDLE_SECONDS` with no write. Linked,
    garbled or oversized markers are the cases the sweep skips for good (never
    delete on evidence the subject controls), so they read as False.
    """
    try:
        pids = _read_owner_pids(path / OWNER_FILENAME)
    except FileNotFoundError:
        return True
    except (OSError, ValueError, ScratchBoundaryError):
        return False
    return not any(_pgroup_alive(pid) for pid in pids)


def scratch_env(path: Path, *, shared: Path | None = None) -> dict[str, str]:
    """Env exports pointing a child's temp, scratch AND kiro-cli log at *path*.

    ``TMPDIR``/``TMP``/``TEMP`` cover ``tempfile`` and shell ``mktemp`` on
    both platforms; ``KIROCREW_SCRATCH`` is the prompt-visible name for
    deliberate work products (clones, logs, screenshots).
    ``KIRO_CHAT_LOG_FILE`` pins kiro-cli's log to ``<path>/kiro-log/kiro-chat.log``
    so it is per-process (see the module docstring), but only where
    :func:`cap_kiro_cli_logs` can bound it (:data:`_CAN_CAP_LOGS`); elsewhere
    (Windows) the key is omitted and kiro-cli keeps its default location. Where
    set, it overrides any inherited value, because an inherited value names a
    path SHARED with other processes, which is the failure this exists to prevent.

    Per-process is per RUNTIME and not per session: one process can serve several
    sessions, so their conversations interleave in one log and
    :func:`cap_kiro_cli_logs` truncating it drops records belonging to all of
    them. Splitting the log per session is not reachable from here -- kiro-cli
    reads this variable once at startup and holds the file open in append mode
    for the life of the process, so a session that joins a running process cannot
    be given a file of its own, and no value written here reaches it. Bounding
    the loss, not dividing the log, is what this layer can do.

    *shared* is the session tree's work directory when this process is not
    the tree's first (see :func:`shared_scratch_window`): ``KIROCREW_SCRATCH``
    then names THAT directory, so a subagent and its parent -- or a recycled
    runtime's successor and the sessions it took over -- read and write one
    place under one name. The temp triple and the log stay on *path*: temp
    files are per-process by construction, and two live processes appending
    to one kiro-cli log is exactly the sharing the pin exists to prevent.
    """
    value = str(path)
    env = {
        "TMPDIR": value,
        "TMP": value,
        "TEMP": value,
        "KIROCREW_SCRATCH": str(shared) if shared is not None else value,
    }
    if _CAN_CAP_LOGS:
        env[KIRO_CHAT_LOG_FILE_ENV] = str(path / KIRO_CLI_LOG_SUBDIR / KIRO_CLI_CHAT_LOG_NAME)
    return env


#: Every key :func:`scratch_env` can write. The same set is what a child must
#: never INHERIT: each names a directory under the managed root, and only the
#: process the marker names may rely on that directory staying.
SCRATCH_ENV_KEYS = ("TMPDIR", "TMP", "TEMP", "KIROCREW_SCRATCH", KIRO_CHAT_LOG_FILE_ENV)

#: Exports a spawner sets BESIDE :func:`scratch_env` that name an allocation under the
#: managed root too: a Codex runtime's private SQLite home (``CODEX_SQLITE_HOME``,
#: ``acp.codex_sqlite.SQLITE_HOME_ENV``), handed to that one process. An inherited
#: value reads as the operator's choice, so every later Codex runtime would get it.
_ALLOCATED_ENV_KEYS = ("CODEX_SQLITE_HOME",)


def drop_inherited_scratch_env(env: MutableMapping[str, str]) -> tuple[str, ...]:
    """Remove from *env* every scratch export that names a tree under the managed root.

    The gateway's own environment can carry the whole :func:`scratch_env` set
    of whichever agent shell started it -- a restart run from inside a session
    hands the gateway that session's ``TMPDIR``/``TMP``/``TEMP``,
    ``KIROCREW_SCRATCH`` and ``KIRO_CHAT_LOG_FILE``. Those name a directory
    owned by a pid this gateway is not, which the hourly sweep reclaims once
    that owner is dead and the tree idle; a child that inherits them names a
    dead path for its whole life. A spawn whose own allocation succeeds
    overwrites every key (:func:`scratch_env`); one whose allocation FAILS
    spawns "with inherited temp", and without this step the inherited temp is
    that dead tree: ``tempfile`` raises ``ENOENT`` and npm spins. The cron
    child has the same guard on the same keys
    (``cron_script_child_env._clean_cron_env``).

    Dropped, not re-pointed: with the key absent the child falls to its own
    platform default (``/tmp``, ``%SystemRoot%\\Temp``), the same place a spawn
    with no inherited temp already lands, and nothing here has to know what
    the platform default is. A value OUTSIDE the managed root is the operator's
    own temp directory and is kept: it is the right inheritance when scratch
    cannot be allocated. Lexical, like every other path rule on a scratch
    name; the root itself counts as under it. The same rule covers the private
    allocations a spawner names beside that set (:data:`_ALLOCATED_ENV_KEYS`).
    Mutates *env*; returns the keys dropped, in :data:`SCRATCH_ENV_KEYS` order,
    then :data:`_ALLOCATED_ENV_KEYS` order.
    """
    root = scratch_root()
    dropped: list[str] = []
    for key in (*SCRATCH_ENV_KEYS, *_ALLOCATED_ENV_KEYS):
        value = env.get(key)
        if not value:
            continue
        path = Path(value)
        if path == root or root in path.parents:
            del env[key]
            dropped.append(key)
            continue
        # The key only, never the value. Whether the value would count as under
        # the root once both sides lose ``\\?\`` tells a spelling miss from the
        # operator's own temp directory.
        plain = Path(strip_extended_length_prefix(value))
        plain_root = Path(strip_extended_length_prefix(str(root)))
        logger.debug(
            "scratch env kept: key=%s under_root=False equal_after_prefix_strip=%s",
            key,
            plain == plain_root or plain_root in plain.parents,
        )
    return tuple(dropped)


def drop_own_inherited_scratch_env() -> None:
    """At gateway start: :func:`drop_inherited_scratch_env` on this process's own environment.

    ``tempfile`` caches its default directory once per process, so after a drop the
    cache is cleared and re-resolved past the tree, instead of every ``tempfile`` write
    in the gateway raising ``ENOENT`` once the sweep reclaims it. A dropped temp key is
    re-pointed at that default rather than left unset, as ``_clean_cron_env`` does for a
    cron child: a native Windows child with no ``TMP``/``TEMP`` puts its temp files in
    the user's profile directory. A host with no usable temp directory keeps them unset.
    """
    dropped = drop_inherited_scratch_env(os.environ)
    if not dropped:
        return
    logger.info("agent-scratch: dropped inherited %s naming the scratch root", ", ".join(dropped))
    tempfile.tempdir = None
    try:
        temp = tempfile.gettempdir()
    except OSError:
        return
    for key in dropped:
        if key in ("TMPDIR", "TMP", "TEMP"):
            os.environ[key] = temp


def cap_kiro_cli_logs(
    *,
    cap_bytes: int = KIRO_CLI_LOG_CAP_BYTES,
    keep_bytes: int = KIRO_CLI_LOG_KEEP_BYTES,
) -> int:
    """Periodic: rotate in place every kiro-cli log under scratch past *cap_bytes*.

    kiro-cli holds each log open in append mode for the life of the process
    and checks size only at startup, so an outside bound has to act on the
    OPEN file: the newest *keep_bytes* are copied to ``<name>.1`` and the log
    is truncated to zero. ``O_APPEND`` makes the writer's next record land at
    the new end, so no hole is created. Records written between the tail copy
    and the truncate are lost; this is a diagnostic log, and losing a few
    lines beats losing the disk. One log can hold the conversations of every
    session the process serves (see :func:`scratch_env`), so the loss is not
    confined to one of them and the warning below can name none: raising the cap
    is the only lever here that reduces it.

    Every scratch directory is OWNED by a sandboxed agent process while this
    runs unsandboxed, so nothing here trusts a name the agent controls: the
    ``kiro-log`` directory is opened ``O_NOFOLLOW`` and every member is opened
    relative to that descriptor, also ``O_NOFOLLOW``; a member is acted on only
    if the fstat of the descriptor actually opened shows a regular file with a
    single link owned by this uid (a planted hard link would otherwise truncate
    the file it points at); the rotated copy is created ``O_EXCL`` after
    unlinking the old name, never written through an existing entry. Per-entry
    fail-open. Platforms without descriptor-relative opens do nothing.

    Returns the number of logs rotated.
    """
    if not _CAN_CAP_LOGS:
        return 0
    root = scratch_root()
    if platform_compat.is_link_or_junction(root):
        logger.warning("agent-scratch: managed root %r is a link; skipping log cap", _SUBDIR)
        return 0
    try:
        entries = list(os.scandir(root))
    except FileNotFoundError:
        return 0
    except OSError:
        logger.debug("agent-scratch: could not list %s; skipping log cap", root, exc_info=True)
        return 0
    rotated = 0
    for entry in entries:
        child = root / entry.name  # name-composed: cannot escape the root
        if not _is_plain_dir(child):
            continue
        rotated += _cap_log_dir(child / KIRO_CLI_LOG_SUBDIR, cap_bytes, keep_bytes)
    if rotated:
        hint = ""
        if os.environ.get("KIRO_LOG_LEVEL", "").lower() in ("debug", "trace"):
            hint = "; KIRO_LOG_LEVEL=%s in the gateway environment is the likely cause" % (
                os.environ["KIRO_LOG_LEVEL"],
            )
        logger.warning(
            "agent-scratch: rotated %d kiro-cli log(s) larger than %d MiB%s",
            rotated,
            cap_bytes // (1024 * 1024),
            hint,
        )
    return rotated


def _cap_log_dir(log_dir: Path, cap_bytes: int, keep_bytes: int) -> int:
    """Rotate the oversized members of one ``kiro-log`` directory; see the caller."""
    try:
        dir_fd = os.open(log_dir, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError:
        # Absent (the CLI has not logged yet), or a link (ELOOP) -- never followed.
        return 0
    try:
        return sum(
            1
            for name in KIRO_CLI_LOG_NAMES
            if _rotate_in_place(dir_fd, name, cap_bytes, keep_bytes)
        )
    finally:
        os.close(dir_fd)


def _rotate_in_place(dir_fd: int, name: str, cap_bytes: int, keep_bytes: int) -> bool:
    """Tail-copy then truncate ``name`` (relative to *dir_fd*) when it exceeds the cap."""
    try:
        fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError:
        return False  # absent, a link, or unopenable: nothing to bound
    try:
        info = os.fstat(fd)
        # Judge the descriptor we hold, not the name: a regular file, with the
        # one link kiro-cli gave it, owned by us. Anything else was planted.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            return False
        if info.st_size <= cap_bytes:
            return False
        keep = min(keep_bytes, info.st_size)
        try:
            tail = os.pread(fd, keep, info.st_size - keep)
            _write_rotated(dir_fd, name + ".1", tail)
        except OSError:
            # The copy is a courtesy; the truncate is the bound. A full disk is
            # exactly when the copy fails and the truncate matters most.
            logger.debug("agent-scratch: could not keep a tail of %s", name, exc_info=True)
        os.ftruncate(fd, 0)
        return True
    except OSError:
        logger.debug("agent-scratch: could not rotate %s", name, exc_info=True)
        return False
    finally:
        os.close(fd)


def _write_rotated(dir_fd: int, name: str, data: bytes) -> None:
    """Replace ``name`` under *dir_fd* with *data*, never writing through an existing entry."""
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    # O_EXCL after the unlink: an entry re-planted in between (a link, a hard
    # link) makes this fail with EEXIST instead of being written through.
    fd = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=dir_fd,
    )
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    finally:
        os.close(fd)


def _is_plain_dir(path: Path) -> bool:
    """A real directory: not a symlink, not a Windows junction, not a file, not absent.

    ``lstat`` reports a junction as a directory, so a name-surrogate reparse
    tag is checked too (:func:`platform_compat.lstat_is_name_surrogate`).
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info)


def _pgroup_alive(pid: int) -> bool:
    """Whether any member of *pid*'s PROCESS GROUP is still alive.

    The recorded owner is the launcher pid, and both spawn chokepoints use
    ``start_new_session=True`` -- so the launcher's pid IS the group id and
    ordinary descendants keep it even after the launcher exits. Probing the
    GROUP (:func:`platform_compat.pgroup_exists`) is therefore the
    tree-faithful liveness signal: a live child holding an open file
    descriptor produces no directory-mtime evidence at all, while the group
    probe still sees it. A descendant that setsid()s OUT of the group evades
    this probe -- and equally evades ``kill_process_tree`` -- and the
    escaped-children reaper reaches it only when it was recorded or walked
    before it was reparented. One that outlives its runtime that way can still
    hold the runtime's own directory as its ``TMPDIR``, so the sweep asks the
    process table as well (:func:`agent_scratch_users.scratch_users`) before
    it reclaims a tree this probe calls dead.
    """
    if pid <= 0:
        return False
    return platform_compat.pgroup_exists(pid)


def _tree_newest_mtime(root: Path, fallback: float) -> float:
    """The newest mtime anywhere in *root*'s tree (lstat, symlinks never followed).

    A live process writing through an already-open file descriptor never
    touches the top DIRECTORY's mtime, but every write refreshes the FILE's
    own mtime -- so tree-newest is the faithful idle signal on every
    platform, and the only one available on Windows (no process groups).
    Fail-safe: an unreadable entry returns *fallback* (reads as active, the
    sweep keeps the dir). *fallback* is the sweep's clock, and each entry is
    read through :func:`~kiro_crew.work_root._activity_time` against it, so an
    mtime ``utime`` set far ahead does not count as a write.

    Deliberately UNCAPPED: an entry cap that bails to *fallback* turns every
    tree larger than the cap into a permanently active-looking one, so a
    dead owner that wrote enough entries could never be reclaimed and
    repeated runs would exhaust storage. The walk runs off the event loop
    (``asyncio.to_thread``) on an hourly cadence, and its size is bounded
    by what one runtime wrote into its OWN scratch dir, so a full metadata
    walk is the right trade (see ``mcp_gateway.backend_tmp``).

    A Windows junction is not descended either. ``lstat`` reports a junction
    as a plain directory, so testing ``S_ISDIR`` alone walks into its target:
    a tree outside scratch, or, once a test deletes that target, nothing --
    and the ``scandir`` of a dangling junction raises, which pinned every
    tree holding one as active for good. The junction's own mtime still
    counts, like a symlink's.
    """
    newest = 0.0
    try:
        newest = _activity_time(os.lstat(root), fallback, root)
        stack = [root]
        while stack:
            current = stack.pop()
            for entry in os.scandir(current):
                info = os.lstat(entry.path)
                newest = max(newest, _activity_time(info, fallback, entry.path))
                # lstat: symlinks never descend, nor do Windows junctions.
                if stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info):
                    stack.append(Path(entry.path))
    except (OSError, ValueError):  # ValueError: a Windows path over 32,767 characters
        return fallback
    return newest


def _restore_owner_after_partial_delete(child: Path, pids: tuple[int, ...]) -> None:
    """Put the owner marker back over a tree the sweep could not fully remove.

    ``rmtree`` reaches the marker long before a file it cannot delete (a name
    that sorts first, beside a file still held open), so a partial delete leaves
    a tree with no marker -- and an ownerless tree waits
    :data:`_UNOWNED_IDLE_SECONDS` for the quarantine, so the leftover would stay
    on disk that long. Writing back the same dead pids restores exactly the
    evidence the sweep already judged. The rewrite and the deletions refresh the
    tree's mtime, so the retry comes once the grace window has passed again.
    Best effort: a failure here is logged, never raised.
    """
    logger.warning("agent-scratch: could not fully remove %r; will retry", child.name)
    try:
        if os.path.lexists(child):
            _write_owner_marker(child, pids)
    except (OSError, ScratchBoundaryError):
        logger.warning("agent-scratch: could not restore the owner of %r", child.name)


def quarantine_dir() -> Path:
    """Where the sweep moves a dead, idle tree whose work it could not save on its own."""
    return scratch_root() / QUARANTINE_DIRNAME


def _rescue():  # noqa: ANN202 -- the module
    """:mod:`agent_scratch_rescue`, loaded on first use: a process that never sweeps
    (an MCP helper that imports this module) does not load it."""
    from kiro_crew import agent_scratch_rescue

    return agent_scratch_rescue


def rescue_dir() -> Path:
    """Where the sweep saves the work of a dead tree (:mod:`agent_scratch_rescue`).

    In the data home, never under the scratch root, so no sandbox tier masks it.
    """
    return config_dir() / _rescue().RESCUE_DIRNAME


#: Quarantined trees whose work could not be saved in this process: kept whole and not
#: tried again on every sweep (a gateway restart tries once more).
_UNSAVEABLE: set[str] = set()


def _rescue_cap() -> int:
    """The rescue directory's size cap in bytes, read live (``agent.scratch_rescue_cap_gb``)."""
    try:
        from kiro_crew.config import KiroCrewConfig

        value: object = KiroCrewConfig.load().agent.scratch_rescue_cap_gb
    except Exception:
        logger.debug("agent-scratch: cannot read scratch_rescue_cap_gb", exc_info=True)
        value = _rescue().DEFAULT_RESCUE_CAP_GB
    return _rescue().cap_bytes(value)


def _cap_left(cap: int, now: float) -> int:
    """What the entries this sweep already saved leave of *cap* for the next one."""
    return max(0, cap - _rescue().saved_this_sweep(rescue_dir(), now))


def _repositories(tree: Path, loose: list[Path] | None = None) -> list[tuple[Path, bool]]:
    """Every repository :func:`holds_git_repository` counts in *tree*, as ``(path, bare)``.

    The same walk: ``path`` holds a ``.git`` entry, or is itself a git directory (bare).
    Into *loose* go the files the walk sees outside every checkout (not the owner
    marker or kiro-cli's log folder): git saves none of them.
    Raises ``OSError`` or ``ValueError`` when the tree cannot be listed.
    """
    found: list[tuple[Path, bool]] = []
    files: list[Path] = []
    unsaved: list[Path] = []  # inside a bare repository: loose wherever it sits
    stack = [tree]
    while stack:
        current = stack.pop()
        if _is_git_directory(current):
            found.append((current, True))
            # Its bundle holds only its own refs: a name git does not keep here, or a
            # repository anywhere below (a checkout in `hooks/`), would go unsaved.
            for name in os.listdir(current):
                inner = current / name  # name-composed: cannot escape the tree
                if name not in _BARE_NAMES or (
                    name != "objects"
                    and _is_plain_dir(inner)
                    and _search(inner, basetemp_at_top=False)
                ):
                    unsaved.append(inner)
            continue
        for entry in os.scandir(current):
            path = current / entry.name  # name-composed: cannot escape the tree
            is_dir = _is_plain_dir(path)
            if entry.name == ".git":
                if not is_dir or any(name != "objects" for name in os.listdir(path)):
                    found.append((current, False))
                continue
            top_level = current == tree
            if not is_dir:
                if not (top_level and entry.name == OWNER_FILENAME):
                    files.append(path)
                continue
            if _searched_venv(path, top_level=top_level) or not _regenerable(
                path, top_level=top_level
            ):
                stack.append(path)
    if loose is not None:
        checkouts = [path for path, bare in found if not bare]
        # Tool spools at the top and kiro-cli's logs are not work. A repository under
        # such a name was still found above, so its work is saved.
        spools = [tree / KIRO_CLI_LOG_SUBDIR]
        spools += [tree / n for n in os.listdir(tree) if _TOOL_TEMP.fullmatch(n)]
        loose.extend(unsaved)
        loose.extend(
            f
            for f in files
            if f not in spools
            and not any(s in f.parents for s in spools)
            and not any(c in f.parents for c in checkouts)
        )
    return found


def _plan_rescue(tree: Path, cap: int, moved_from: Path | None = None) -> _RescuePlan | None:
    """Save the work of the repositories in *tree*; None (logged) when it cannot be."""
    try:
        loose: list[Path] = []
        try:
            repositories = _repositories(tree, loose)
        except (OSError, ValueError) as exc:
            raise _rescue().RescueFailed(f"could not list it: {exc}") from exc
        if loose:
            raise _rescue().RescueFailed(
                f"{len(loose)} file(s) outside every repository, such as {loose[0]}"
            )
        try:
            return _rescue().save_work(
                tree,
                repositories,
                rescue_root=rescue_dir(),
                cap=cap,
                tmp_root=scratch_root() / RESCUE_TMP_DIRNAME,
                moved_from=moved_from,
            )
        except (OSError, ValueError) as exc:  # a full disk; a NUL in a name
            raise _rescue().RescueFailed(str(exc)) from exc
    except _rescue().RescueFailed as exc:
        logger.warning(
            "agent-scratch: could not save only the work of %s (%s); keeping it whole", tree, exc
        )
        return None


def holds_git_repository(tree: Path) -> bool:
    """Whether *tree* holds a git repository anywhere in it, or might.

    The answer decides whether the sweep may delete a dead, idle tree at once,
    so every doubt answers True. A repository is:

    * an entry named ``.git`` that is a file or a link (a separate git
      directory, a submodule, a linked worktree), whatever it names;
    * a ``.git`` directory holding anything but ``objects``;
    * any other directory, *tree* included, holding at least two of
      :data:`_GIT_DIR_ENTRIES`, each of any kind, so a bare repository counts
      even when its object store or refs are a link.

    A ``.git`` directory holding only ``objects`` is residue git does not open,
    such as the read-only object files a partial delete strands on Windows.
    A regenerable subtree (:func:`_regenerable`) is not searched: the
    repositories test suites create in a pytest basetemp, or a package manager
    leaves in ``node_modules`` or a native build in its output (the dependency
    clones of SwiftPM and Xcode), are not work, and a tree whose only
    repositories sit in such subtrees is deleted at once.
    Entries are read with ``lstat``; no link is followed or descended into and
    no git runs. The one file ever opened is a ``CACHEDIR.TAG``, read safely
    (:mod:`agent_scratch_tool_caches`); the rest goes by name and kind. A tree
    that cannot be listed answers True.
    """
    return _search(tree, basetemp_at_top=True)


def _search(tree: Path, *, basetemp_at_top: bool) -> bool:
    """Search once per directory; only a scratch root permits top-level basetemps."""
    stack = [tree]
    try:
        while stack:
            current = stack.pop()
            if _is_git_directory(current):
                return True
            for entry in os.scandir(current):
                path = current / entry.name  # name-composed: cannot escape the tree
                is_dir = _is_plain_dir(path)
                if entry.name == ".git":
                    if not is_dir or any(name != "objects" for name in os.listdir(path)):
                        return True
                    continue
                if not is_dir:
                    continue
                top_level = basetemp_at_top and current == tree
                # Search venvs in place, without resetting the scratch root or
                # searching nested venvs again through _regenerable.
                if _searched_venv(path, top_level=top_level) or not _regenerable(
                    path, top_level=top_level
                ):
                    stack.append(path)
    except (OSError, ValueError):
        return True
    return False


def _searched_venv(path: Path, *, top_level: bool) -> bool:
    """Whether :func:`_regenerable` judges *path* by searching it: a venv that is not a repository.

    A regenerable name wins over the venv marker, and a venv that is itself a
    repository is never regenerable, so neither is searched as a venv.
    """
    if _regenerable_name(path.name, top_level=top_level) or rebuilt_output(path):
        return False
    if not _is_regular_file(path / _VENV_MARKER):
        return False
    return not (os.path.lexists(path / ".git") or _is_git_directory(path))


def _is_git_directory(path: Path) -> bool:
    """Whether *path* holds at least two of :data:`_GIT_DIR_ENTRIES`, of any kind."""
    return sum(os.path.lexists(path / name) for name in _GIT_DIR_ENTRIES) >= 2


def _regenerable(path: Path, *, top_level: bool) -> bool:
    """Whether the plain directory *path* holds only what a tool rebuilds.

    That is a directory named in :data:`_REGENERABLE_DIRNAMES`, native build
    output or a tool cache (:mod:`agent_scratch_tool_caches`), a Python virtual
    environment (a directory holding a REGULAR file named
    :data:`_VENV_MARKER`), or -- when *top_level*, a direct child of a scratch
    tree -- a pytest basetemp named ``pytest-of-*``. A directory named
    ``.venv`` that holds no such file is somebody's work, not a venv.

    A directory that is itself a repository -- one holding a ``.git`` entry,
    or a git directory -- is never regenerable, whatever its name: a clone
    called ``node_modules`` holds work like any other. A venv is judged by
    what it holds, not by a name a tool gave it, so it is regenerable only
    when no repository sits anywhere below it either: a venv used as a
    project folder, or the clones ``pip install -e git+...`` puts in its
    ``src``, keep it whole.
    """
    named = _regenerable_name(path.name, top_level=top_level) or rebuilt_output(path)
    if not (named or _is_regular_file(path / _VENV_MARKER)):
        return False
    if os.path.lexists(path / ".git") or _is_git_directory(path):
        return False
    return named or not _search(path, basetemp_at_top=False)


def _regenerable_name(name: str, *, top_level: bool) -> bool:
    """Whether *name* alone marks a regenerable directory (see :func:`_regenerable`)."""
    return name in _REGENERABLE_DIRNAMES or (top_level and name.startswith(_BASETEMP_PREFIX))


def _is_regular_file(path: Path) -> bool:
    """A regular file, read with ``lstat``: a link named like one is not."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _strip_regenerable(tree: Path) -> bool:
    """Delete the regenerable subtrees of the quarantined *tree*, in place.

    The quarantine keeps a tree for the repositories in it; package installs,
    virtual environments, caches, pytest basetemps and native build output
    beside them are rebuilt
    from the work and can be most of its size. Only a tree the sweep moved
    into the quarantine reaches here, so nothing else is using it. Running it
    again on a stripped tree changes nothing.

    The walk reads entries with ``lstat``, composes every path from names
    under *tree*, and never enters a ``.git`` entry or a git directory. A
    link or junction is neither removed nor followed, whatever its name: it
    holds no bytes of its own. Each entry fails open: one that cannot be read or removed is
    logged and skipped, and the next sweep tries again.

    Returns True when every folder was listed, every entry was read, and nothing was removed.
    """
    stripped = 0
    unread = False
    failed: list[str] = []
    stack = [tree]
    while stack:
        current = stack.pop()
        try:
            if _is_git_directory(current):
                continue
            names = [entry.name for entry in os.scandir(current)]
        except (OSError, ValueError):  # ValueError: a Windows path over 32,767 characters
            logger.debug("agent-scratch: could not list %s", current, exc_info=True)
            unread = True
            continue
        top_level = current == tree
        for name in names:
            if name == ".git":
                continue
            path = current / name  # name-composed: cannot escape the tree
            try:
                info = os.lstat(path)
            except (OSError, ValueError):
                unread = True
                continue
            # A link (a junction too) holds no bytes of its own: kept, never followed.
            if not stat.S_ISDIR(info.st_mode) or platform_compat.lstat_is_name_surrogate(info):
                continue
            try:
                if not _regenerable(path, top_level=top_level):
                    stack.append(path)
                elif platform_compat.rmtree_force(
                    path, failures=failed, expect=(info.st_dev, info.st_ino)
                ):
                    stripped += 1
            except ValueError:  # a path below this entry is too long for Windows
                failed.append(str(path))
    if failed:
        # One line per tree per sweep: a stuck tree can hold thousands of entries.
        logger.warning(
            "agent-scratch: could not remove %d entries under %s; will retry", len(failed), tree
        )
    if stripped:
        logger.info("agent-scratch: removed %d rebuildable dir(s) from %s", stripped, tree)
    return not (unread or failed or stripped)


def _strip_unless_unchanged(tree: Path, now: float) -> None:
    """Strip the quarantined *tree* unless its top folder is unchanged since a complete strip.

    The invariant: a young quarantined tree is walked in full at least once per
    :data:`_STRIP_RECHECK_SECONDS` of sweep time, and on the first sweep after
    its top folder changes (an entry added, removed or renamed there, or its
    times set), after a strip that removed something or could not read or remove
    an entry, and after the gateway starts. A change below the top folder moves
    none of the times the mark holds, so it is stripped on the next full walk, within that
    period plus one sweep. Nothing works in the quarantine, so changes there
    are rare and a full walk of an unchanged tree removes nothing.

    The mark is read before the walk, so a change during it is seen next
    sweep. A top folder changed within :data:`_STRIP_MARK_SETTLE_SECONDS` is
    not marked, since a second change in the same timestamp tick would leave
    its times as they were.
    """
    key = str(tree)
    try:
        info = os.lstat(tree)
    except OSError:
        _STRIPPED_TREES.pop(key, None)
        return
    mark = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
    held = _STRIPPED_TREES.pop(key, None)
    if held is not None and held[0] == mark and 0 <= now - held[1] < _STRIP_RECHECK_SECONDS:
        _STRIPPED_TREES[key] = held
        return
    settled = time.time() - max(info.st_mtime, info.st_ctime) >= _STRIP_MARK_SETTLE_SECONDS
    if _strip_regenerable(tree) and settled:
        _STRIPPED_TREES[key] = (mark, now)


def _quarantine(child: Path, now: float, why: str) -> Path | None:
    """Move *child* into the quarantine instead of deleting it; return where, or None to keep it.

    Called under :data:`_SWEEP_LOCK`, after the sweep's final look. The move is
    one ``rename`` inside the managed root and never a copy: the tree is either
    still where it was or whole in the quarantine, and its files keep their
    contents, modes and times. Anything that stops the move -- a quarantine
    that cannot be made, one that is not a plain directory, a name already
    taken, a rename that fails (a quarantine on another filesystem included) --
    leaves the tree where it is, logged, for the next sweep: a tree sent here is
    never deleted from the root.

    Each move logs one WARNING line (the gateway's default level) naming where
    the tree went, *why* (the reason clause, such as ``"it holds a git
    repository"``) and when it is deleted from there. The same sweep's
    quarantine pass (:func:`_expire_quarantine`) then strips it, outside the lock.
    """
    holding = quarantine_dir()
    target = holding / f"{time.strftime(_QUARANTINE_STAMP, time.gmtime(now))}-{child.name}"
    try:
        platform_compat.mkdir_with_user_entry(holding)
    except FileExistsError:
        pass
    except OSError:
        logger.warning(
            "agent-scratch: keeping %s in place: %s and the quarantine %s could not be created",
            child,
            why,
            holding,
            exc_info=True,
        )
        return None
    if not _is_plain_dir(holding) or os.path.lexists(target):
        logger.warning(
            "agent-scratch: keeping %s in place: %s and %s cannot receive it", child, why, target
        )
        return None
    try:
        os.rename(child, target)
    except OSError:
        logger.warning(
            "agent-scratch: keeping %s in place: %s and could not be moved to %s",
            child,
            why,
            target,
            exc_info=True,
        )
        return None
    expires = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now + QUARANTINE_TTL_SECONDS))
    logger.warning(
        "agent-scratch: moved %s to %s instead of deleting it, because %s; it is "
        "deleted after %s, so move it out of the quarantine before then to keep it; "
        "for each linked git worktree in it, or of a repository in it, run "
        "`git -C <repository> worktree repair <worktree>` with their current paths",
        child.name,
        target,
        why,
        expires,
    )
    return target


def _quarantined_at(name: str) -> float | None:
    """The move time a quarantined tree's name records, or None for any other name."""
    match = _QUARANTINED_NAME.fullmatch(name)
    if match is None:
        return None
    try:
        return float(calendar.timegm(time.strptime(match.group(1), _QUARANTINE_STAMP)))
    except ValueError:
        return None


def _expire_quarantine(now: float, cap: int | None = None) -> int:
    """Convert, strip or delete each quarantined tree; remove the quarantine once empty.

    A tree older than :data:`QUARANTINE_TTL_SECONDS` is deleted. A younger one that
    holds a git repository and has had no write for the grace window is converted:
    its work is saved in :func:`rescue_dir` and the tree is deleted, as the sweep does
    for a tree still in the root (:func:`_plan_rescue`); the git paths a moved tree
    recorded are read against its old place. A tree whose work cannot be saved that way
    stays, as before, and is not tried again in this process (:data:`_UNSAVEABLE`). A
    tree that stays is stripped of its regenerable subtrees
    (:func:`_strip_regenerable`): a tree the sweep has just moved here, and on
    a later sweep one whose strip was cut short, that was quarantined before
    the strip existed, or that changed (:func:`_strip_unless_unchanged` says
    when an unchanged tree is walked again). This runs outside :data:`_SWEEP_LOCK`, since
    deleting a large install takes a while and no spawn joins a tree here.

    Only a plain directory whose name this module wrote is judged, and one
    that something wrote into within the grace window is kept until it has
    been idle that long. Only a write defers the delete: reading or copying
    files out of a tree leaves its mtimes alone, so the way to keep a tree
    past its date is to move it out of the quarantine. Anything else in the
    quarantine is left for a human. A partial delete is retried on a later
    sweep.

    Returns the number of trees deleted.
    """
    if cap is None:
        cap = _rescue_cap()  # `agent.scratch_rescue_cap_gb`, read live
    holding = quarantine_dir()
    if not _is_plain_dir(holding):
        _UNSAVEABLE.clear()
        return 0
    try:
        entries = list(os.scandir(holding))
    except OSError:
        logger.debug("agent-scratch: could not list %s", holding, exc_info=True)
        return 0
    expired = 0
    _UNSAVEABLE.intersection_update(entry.name for entry in entries)  # gone: forgotten
    young: set[str] = set()
    for entry in entries:
        path = holding / entry.name  # name-composed: cannot escape the quarantine
        moved_at = _quarantined_at(entry.name)
        if moved_at is None or not _is_plain_dir(path):
            continue
        if now - moved_at < QUARANTINE_TTL_SECONDS:
            if _convert_quarantined(path, entry.name, now, cap):
                expired += 1
                continue
            young.add(str(path))
            _strip_unless_unchanged(path, now)
            continue
        if now - _tree_newest_mtime(path, fallback=now) < _UNOWNED_GRACE_SECONDS:
            continue
        failed: list[str] = []
        if not platform_compat.rmtree_force(path, failures=failed):
            logger.warning(
                "agent-scratch: could not remove %d entries under %s; will retry",
                len(failed),
                path,
            )
            continue
        logger.warning("agent-scratch: deleted %s, whose quarantine expired", path)
        expired += 1
    for key in _STRIPPED_TREES.keys() - young:
        _STRIPPED_TREES.pop(key, None)
    try:
        os.rmdir(holding)  # only when empty: nothing is left that needs it
    except OSError:
        pass
    return expired


def _convert_quarantined(path: Path, name: str, now: float, cap: int) -> bool:
    """Save the work of the quarantined tree *path* and delete it; False keeps it."""
    match = _QUARANTINED_NAME.fullmatch(name)
    if match is None or name in _UNSAVEABLE:
        return False
    newest = _tree_newest_mtime(path, fallback=now)
    if now - newest < _UNOWNED_GRACE_SECONDS:
        return False  # someone is working in it
    if not holds_git_repository(path):
        return False  # an ownerless tree with no repository: kept whole, as before
    original = match.group(2)
    plan = _plan_rescue(path, _cap_left(cap, now), moved_from=scratch_root() / original)
    if plan is not None and (
        _tree_newest_mtime(path, fallback=now) > newest or not _rescue().still_fresh(plan)
    ):
        _rescue().discard(plan)  # written while git read it: next sweep
        return False
    if (
        plan is None
        or _rescue().finish(path, plan, original, now, rescue_dir(), repair=True) != "deleted"
    ):
        _UNSAVEABLE.add(name)
        return False
    return True


def _log_kept(name: str, user: int, owned: bool, now: float) -> None:
    """Log that the sweep keeps tree *name* because live pid *user* still uses it.

    A WARNING the first time the sweep keeps it for *user*, and again once
    :data:`_KEPT_REWARN_SECONDS` have passed; DEBUG on the hourly sweeps
    between, which would otherwise repeat the line for as long as the user
    lives. A new user of the tree (another pid, or the same pid with another
    start id), or a clock set back past the last WARNING, warns at once.
    """
    started = platform_compat.get_process_start_id(user)
    last = _KEPT_WARNED.get(name)
    quiet = (
        last is not None
        and last[:2] == (user, started)
        and 0 <= now - last[2] < _KEPT_REWARN_SECONDS
    )
    if not quiet:
        _KEPT_WARNED[name] = (user, started, now)
    logger.log(
        logging.DEBUG if quiet else logging.WARNING,
        "agent-scratch: keeping %r: %s, but live pid %d still uses it",
        name,
        "its owners are dead" if owned else "it has no owner record",
        user,
    )


def _forget_kept(listed: set[str]) -> None:
    """Drop each :data:`_KEPT_WARNED` entry whose tree is not in *listed* or whose pid exited."""
    for name, (user, _, _) in list(_KEPT_WARNED.items()):
        if name not in listed or not platform_compat.pid_exists(user):
            _KEPT_WARNED.pop(name, None)


def sweep_dead_scratch(now: float | None = None, *, only: str | None = None) -> int:
    """Periodic sweep: remove directories whose owner is DEAD and content IDLE.

    Deletion needs BOTH signals, because each alone is an unfaithful proxy
    for "no process is using this":

    * A dir ANY of whose recorded owner pids is alive is never touched -- agent
      processes can outlive a gateway restart, so a fresh gateway must not
      clear wholesale, and a tree a successor adopted names its draining
      predecessor beside it (:func:`adopt_owner`).
    * A dead owner with a FRESH mtime reads as still-in-use and is kept:
      the recorded owner is the launcher pid, and descendants can outlive
      it while still writing (``tempfile`` creates entries directly under
      ``$TMPDIR``, keeping the dir mtime fresh).
    * A dead owner over a LIVE USER the marker does not name is kept, however
      idle: a process outside every named group whose exec-time scratch
      exports, working directory or an open descriptor name a path inside the
      tree (:func:`agent_scratch_users.scratch_users`, Linux only). A tool
      that daemonized out of a runtime and outlived it is such a user, and a
      runtime swap leaves one holding the dead runtime's own directory as its
      ``TMPDIR``. Each such tree logs a WARNING naming it and the pid on the
      first sweep that keeps it for that pid, then about once a day while it
      stays kept, and DEBUG on the sweeps between (:func:`_log_kept`).
    * A dir with NO owner record is never deleted in place unless its git work
      was saved first (the repository case below). Allocation writes
      a provisional owner atomically-with-creation and fails otherwise, so an
      ownerless dir is one a failed owner update left (:func:`adopt_owner`),
      or a state this code did not produce -- deleting on absence of evidence
      is how live work gets lost. With no liveness to read, only
      :data:`_UNOWNED_IDLE_SECONDS` with no write ends it: it is moved into
      the quarantine, like a repository below. That holds only for a name
      :func:`allocate_scratch` gives (:data:`_ALLOCATED_NAME`) under the
      default root: any other name, and any dir under a
      ``KIROCREW_SCRATCH_ROOT`` override, can be the operator's own folder or
      clone, so an ownerless one there is never touched.
    * A garbled owner file is left for a human.
    * A dead, idle dir that holds a git repository keeps its work: before the
      final look, :func:`_plan_rescue` saves each repository's commits no
      remote-tracking ref has and its uncommitted changes, and under the lock
      :func:`agent_scratch_rescue.finish` publishes them in :func:`rescue_dir`, removes the
      linked worktrees through their repositories and deletes the tree. A dead
      owner says the PROCESS ended, not that the work is saved. When the work
      cannot be saved that way the tree is moved into the quarantine
      (:func:`_quarantine`) and deleted from there once
      :data:`QUARANTINE_TTL_SECONDS` have passed (:func:`_expire_quarantine`).
      What the quarantine keeps is the work: the moved tree loses its package
      installs, virtual environments, caches and pytest basetemps
      (:func:`_strip_regenerable`), and repositories found only inside those
      do not count (:func:`holds_git_repository`).

    Returns the number of directories deleted, from the root or the quarantine;
    a tree moved into the quarantine is not counted. *only* names one direct child to
    judge alone, with no owned-dir idle wait and no quarantine expiry (a Codex kill).
    """
    root = scratch_root()
    if platform_compat.is_link_or_junction(root):
        # "name-composed: cannot escape the root" holds only while the root is
        # real: a link aims every rmtree at another tree. Report, sweep nothing.
        logger.warning("agent-scratch: managed root %r is a link; skipping sweep", _SUBDIR)
        return 0
    try:
        entries = [e for e in os.scandir(root) if only is None or e.name == only]
    except FileNotFoundError:
        if only is None:  # saved work still expires with no scratch root
            _rescue().enforce_limits(
                rescue_dir(), time.time() if now is None else now, _rescue_cap()
            )
        return 0
    except OSError:
        logger.debug("agent-scratch: could not list %s; skipping sweep", root, exc_info=True)
        return 0
    reference = time.time() if now is None else now
    relocated = root != config_dir() / _SUBDIR
    cap: int | None = None  # read once, when the first tree with a repository needs it
    removed = 0
    users: dict[str, int] | None = None
    grace = 0.0 if only else _UNOWNED_GRACE_SECONDS  # an owned dir's idle wait
    for entry in entries:
        if entry.name == QUARANTINE_DIRNAME:
            continue  # the sweep's own holding area: expired below, never swept
        child = root / entry.name  # name-composed: cannot escape the root
        if not _is_plain_dir(child):
            continue  # symlinks and stray files are never swept
        marker = child / OWNER_FILENAME
        try:
            # A live owner keeps the tree whatever its files say, and the walk below
            # reads every one of them. The owner is asked again after the walk.
            if not platform_compat.is_link_or_junction(marker) and any(
                _pgroup_alive(pid) for pid in _read_owner_pids(marker)
            ):
                continue
        except (OSError, ValueError, ScratchBoundaryError):
            pass  # no owner to ask here: the tree is judged after the walk
        try:
            idle = reference - _tree_newest_mtime(child, fallback=reference)
        except OSError:
            continue
        if idle < grace:
            continue  # recently active anywhere in the tree, whoever owns it
        if platform_compat.is_link_or_junction(marker):
            # A LINK where the marker belongs: ``read_text`` follows it, so the
            # process being judged could name a dead pid and have its own live
            # tree destroyed. Like the garbled rule below, never delete on
            # evidence the subject controls; unreclaimable is the safe failure.
            logger.warning(
                "agent-scratch: %r has a linked %s; not judging its owner",
                entry.name,
                OWNER_FILENAME,
            )
            continue
        try:
            pids = _read_owner_pids(marker)
        except FileNotFoundError:
            if relocated:
                continue  # an override root can hold the operator's own folders
            if not _ALLOCATED_NAME.fullmatch(entry.name):
                continue  # not an allocator's name: made by hand or by another tool
            pids = ()  # unowned: no liveness to read, so only a long idle ends it
        except (OSError, ValueError, ScratchBoundaryError):
            # Garbled, oversized or linked: never delete on evidence the
            # subject controls.
            continue
        quiet_for = _UNOWNED_IDLE_SECONDS if not pids else grace
        if idle < quiet_for:
            continue
        if any(_pgroup_alive(pid) for pid in pids):
            # A tree adopted by a successor names its predecessor too; either
            # one alive is a live user.
            continue
        if users is None:
            # One process-table read per sweep, once some tree is otherwise reclaimable.
            users = agent_scratch_users.scratch_users(root, SCRATCH_ENV_KEYS)
        user = users.get(entry.name)
        if user is not None:
            _log_kept(entry.name, user, bool(pids), reference)
            continue
        _KEPT_WARNED.pop(entry.name, None)  # no live user now: a later one is named afresh
        # Walked, and its work saved, before the lock (a large checkout lists
        # slowly, and git takes longer); a spawn that marks the tree active
        # meanwhile still wins at the final look under it.
        holds_git = holds_git_repository(child)
        plan = None
        if holds_git:
            if cap is None:
                cap = _rescue_cap()
            plan = _plan_rescue(child, _cap_left(cap, reference))
            # A write anywhere in the tree while git read it: what was saved may be
            # stale, so nothing is deleted this sweep.
            if plan is not None and (
                _tree_newest_mtime(child, fallback=reference) > reference - idle
                or not _rescue().still_fresh(plan)
            ):
                _rescue().discard(plan)
                continue
        with _SWEEP_LOCK:
            # Final look under the lock a spawn's validate-and-touch also
            # takes: a spawn that marked this tree active since the idle
            # reading above wins, and the tree is left for the next sweep.
            try:
                if reference - _activity_time(os.lstat(child), reference, child) < quiet_for:
                    if plan is not None:
                        _rescue().discard(plan)
                    continue
            except OSError:
                if plan is not None:
                    _rescue().discard(plan)
                continue
            why = "it has no owner record" if not pids else "it holds a git repository"
            if plan is not None:
                outcome = _rescue().finish(
                    child, plan, entry.name, reference, rescue_dir(), repair=False
                )
                if outcome == "deleted":
                    removed += 1
                elif outcome == "partial":
                    if pids:
                        _restore_owner_after_partial_delete(child, pids)
                else:
                    moved = _quarantine(child, reference, why)
                    if moved is not None:
                        _UNSAVEABLE.add(moved.name)
                continue
            if holds_git or not pids:
                moved = _quarantine(child, reference, why)
                if moved is not None and holds_git:
                    _UNSAVEABLE.add(moved.name)
                continue
            if not platform_compat.rmtree_force(child):
                _restore_owner_after_partial_delete(child, pids)
                continue
        removed += 1
    if only is not None:
        logger.debug("agent-scratch: removed %d dead dir(s) named %r at kill", removed, only)
        return removed
    _forget_kept({entry.name for entry in entries})
    if removed:
        logger.info("agent-scratch: sweep removed %d dead idle scratch dir(s)", removed)
    cap = _rescue_cap() if cap is None else cap
    removed += _expire_quarantine(reference, cap)
    _rescue().enforce_limits(rescue_dir(), reference, cap)
    return removed
