"""One scratch folder per chat on a shared Kiro engine (fabric-only).

An engine is one process with one environment. If every chat on it read the one
``$KIROCREW_SCRATCH`` its founder was given, two chats that picked the same name
(``run.log``, a clone) would overwrite each other. So each chat gets ``chat-<digest>``
inside that same directory. The directory is the window the sandbox already mounts for the
process, so nothing new is mounted, masked or refused, and its owner marker, its place in
the tree index and its sweep stay per process.

The value reaches the agent's shell through ``_meta.kiro.shellEnvironment`` on
``session/new`` and ``session/load``, which the Kiro engine applies to each command of
that session and of its native sub-agents. ``TMPDIR`` stays the process's.

A ``spawn_run`` sub-agent, on either kind of process, and a workflow step on its chat's
process use the folder of the chat that started them, and the sessions of one Task Runner
run (planner, steps, reviewer, lesson) use the run's (:func:`follow_parent`). The name is a
digest of the chat's or run's key, so a chat resumed on its recorded directory finds its
files again. A chat resumed on a directory it worked in before it had a folder there (the
fabric was off) stays on that directory: a file at its folder's name says so from then on.
A chat placed on another process brings its files (:func:`_bring_files`): a restart hands a
directory several chats worked in back to none of them, and a process a chat joins does not
mount the one it had alone, so without the move a restart would empty its folder.
A session with no key (the ``_bg`` runtime's one-liners, the knowledge pool's workers, a
sign-in mint) stays on the process's directory, which they share as before.

Known limit: the engine does not hand the value to a command its separate process tool
(``control_bash_process``) starts, in the sessions that have that tool. Such a command sees
the value the process was launched with, the starting chat's. A command the shell tool
puts in the background has the session's own value.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import hashlib
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import agent_scratch
from kiro_crew import agent_scratch_trees_fabric as trees_fabric
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.aws_vend.helper import CONFIG_DIR_NAME

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

logger = logging.getLogger(__name__)

SCRATCH_ENV = "KIROCREW_SCRATCH"

#: Sub-agent or step key -> the session it works for, and session key -> the folders it was
#: last given, newest last. Bounded: an evicted parent costs an old child its parent's
#: folder, an evicted folder only makes :func:`binding` answer the process's directory.
_PARENTS: "OrderedDict[str, str]" = OrderedDict()
_FOLDERS: "OrderedDict[str, tuple[Path, ...]]" = OrderedDict()
#: Session key -> the directory it was recorded in when it resumed, and whether that
#: directory was its session tree's alone (:func:`note_earlier`): from the resume to the
#: move of the same start.
_EARLIER: "OrderedDict[str, tuple[Path, bool]]" = OrderedDict()
#: What a process keeps at the top of its directory: never a chat's own file.
_PROCESS_ENTRIES = frozenset(
    {agent_scratch.OWNER_FILENAME, agent_scratch.KIRO_CLI_LOG_SUBDIR, CONFIG_DIR_NAME}
)
#: The names :func:`_folder` gives.
_FOLDER_NAME = re.compile(r"chat-[0-9a-f]{12}")
_KEPT_MAX = 8192
_LOCK = threading.Lock()
#: One chat's files move at a time; taken before :data:`_LOCK`.
_MOVE_LOCK = threading.Lock()
#: What the host says of a name that is taken.
_TAKEN = frozenset({errno.EEXIST, errno.ENOTEMPTY, errno.ENOTDIR, errno.EISDIR})
#: Most names tried for one directory's files in a chat's folder.
_MAX_EARLIER = 1000
#: Folders remembered per session: two starts of one chat can each be given one.
_FOLDERS_PER_KEY = 4
#: How long a directory with files a chat is still owed is kept from the scratch sweep.
_OWED_HOLD_SECS = 7 * 24 * 3600.0
#: Most parent hops followed: a sub-agent of a sub-agent of a chat is two.
_MAX_HOPS = 16


def keep(table: "OrderedDict[str, Any]", key: str, value: Any) -> None:
    """Put *value* in *table* as its newest entry; past the bound the oldest goes."""
    with _LOCK:
        table.pop(key, None)
        table[key] = value
        while len(table) > _KEPT_MAX:
            table.popitem(last=False)


def follow_parent(child_key: str, parent_key: str) -> None:
    """*child_key* works in *parent_key*'s folder, on whichever process it is placed."""
    if child_key and parent_key and child_key != parent_key:
        keep(_PARENTS, child_key, parent_key)


def top_of(parents: "OrderedDict[str, str]", session_key: str) -> str:
    """The top of *session_key*'s chain in *parents* (child key -> parent key)."""
    key, seen = session_key, {session_key}
    with _LOCK:
        for _ in range(_MAX_HOPS):
            parent = parents.get(key)
            if not parent or parent in seen:
                break
            seen.add(parent)
            key = parent
    return key


def _folder(window: Path, owner: str) -> Path:
    digest = hashlib.sha256(owner.encode("utf-8", "replace")).hexdigest()[:12]
    return window / f"chat-{digest}"


def note_earlier(session_key: str, tree: Path, *, alone: bool) -> None:
    """*session_key* resumes and was recorded in *tree*; *alone*: no other chat worked there."""
    keep(_EARLIER, session_key, (tree, alone))


def note_owners(tree: Path, owners: frozenset[str]) -> None:
    """Record *tree* for each of *owners* that has a folder there, on disk. Blocking.

    Asked before their bindings to *tree* are weighed: a directory of two session trees is
    unbound from all of them at the first one's resume, and the others still have to find
    their folders in it.
    """
    with_folder = [k for k in owners if agent_scratch._is_plain_dir(_folder(tree, k))]
    if not with_folder or tree.parent != agent_scratch.scratch_root():
        return
    trees_fabric.set_places({(key, tree.name): trees_fabric.Place() for key in with_folder})


def _in_use(session_key: str, tree: Path, window: Path, loose: bool) -> bool:
    """Whether a session of this chat, or one working for it, may be using *tree* now.

    Judged by the live processes *tree*'s owner marker names, less those of *window*: one
    this gateway placed sessions on is in use while one of the chat's is there, and one it
    has no record of is a sub-agent's own process while the chat has a sub-agent. A second
    start of the chat at this moment makes an unplaced process, or this one, its too. The top
    of *tree* (*loose*) is also where every session of its process keeps temporary files.
    """
    from kiro_crew import runtime_ownership

    table = cast("FabricRuntimeOwnership", runtime_ownership.table())
    with _LOCK:
        unplaced_is_its = session_key in _PARENTS.values()
    unplaced_is_its = unplaced_is_its or table.session_starts(session_key) > 1
    try:
        pids = set(agent_scratch._read_owner_pids(tree / agent_scratch.OWNER_FILENAME))
    except (OSError, ValueError, agent_scratch.ScratchBoundaryError):
        return unplaced_is_its
    try:
        pids -= set(agent_scratch._read_owner_pids(window / agent_scratch.OWNER_FILENAME)) - {
            os.getpid()
        }
    except (OSError, ValueError, agent_scratch.ScratchBoundaryError):
        pass
    for pid in pids:
        if pid == os.getpid():  # a process is being launched on *tree*
            if unplaced_is_its:
                return True
            continue
        if not agent_scratch._pgroup_alive(pid):
            continue
        placed = table.keys_of_pid(pid)
        keys = (placed or frozenset()) | runtime_ownership.RUNTIME_TENANCY.tenant_keys_on_pid(pid)
        if (loose and keys) or any(top_of(_PARENTS, key) == session_key for key in keys):
            return True
        if placed is None and not keys and unplaced_is_its:
            return True
    return False


def _bring_files(session_key: str, window: Path, folder: Path) -> None:
    """Move *session_key*'s files from every other directory that holds some into *folder*.

    Those are the ones recorded for it (``agent_scratch_trees_fabric.Place``), the ones it
    had a folder in since the gateway started, and the one it resumed from. Its own folder
    there goes over whole; a directory it had alone from before it had a folder (the
    fabric was off) gives its entries, less the process's own. Each directory is recorded
    before the first rename out of it and until the last one is done, so a move that was
    interrupted, failed, or was put off because a session still uses the directory
    (:func:`_in_use`) is finished by the chat's next start. Every move is a rename that
    follows no link, onto a name nothing has yet (:func:`_onto_free_name`). Blocking.
    """
    root = agent_scratch.scratch_root()
    if window.parent != root:
        return
    with _MOVE_LOCK:
        with _LOCK:
            opened = _FOLDERS.get(session_key, ())
            earlier = _EARLIER.pop(session_key, None)
        if os.path.lexists(folder) and not agent_scratch._is_plain_dir(folder):
            return  # it works in *window* itself, or a link was planted at the name
        places = trees_fabric.places_of(session_key)
        for one in opened:
            places.setdefault(one.parent.name, trees_fabric.Place())
        if earlier is not None and earlier[0].parent == root:
            tree, alone = earlier
            known = places.get(tree.name, trees_fabric.Place())
            alone = alone and not agent_scratch._is_plain_dir(tree / folder.name)
            places[tree.name] = known._replace(loose=known.loose or alone)
        places.pop(window.name, None)
        left = {
            name: place
            for name, place in places.items()
            if agent_scratch._is_plain_dir(root / name)
            and (place.loose or agent_scratch._is_plain_dir(root / name / folder.name))
        }
        if not left:
            return
        before = {(session_key, name): place for name, place in left.items()}
        trees_fabric.set_places({**before, (session_key, window.name): trees_fabric.Place()})
        after: dict[tuple[str, str], trees_fabric.Place | None] = {}
        for name, place in left.items():
            try:
                if _in_use(session_key, root / name, window, place.loose):
                    raise BlockingIOError(errno.EBUSY, "a session still uses it")
                own = root / name / folder.name
                if agent_scratch._is_plain_dir(own):
                    _onto_free_name(folder, name, functools.partial(_rename_whole, own))
                if place.loose:
                    _move_loose(root / name, folder)
                after[(session_key, name)] = None
            except OSError:
                owed = place.owed_since or time.time()
                after[(session_key, name)] = place._replace(owed_since=owed)
                logger.warning(
                    "agent-scratch: session %s could not bring all its files from %r; its "
                    "next start tries again",
                    session_key,
                    name,
                    exc_info=True,
                )
        trees_fabric.set_places(after)


def _held(path: Path | str, inside: int | None = None) -> int | None:
    """A descriptor on directory *path*, never through a link; None on Windows, which has no
    such form, and no sandbox."""
    if os.rename not in os.supports_dir_fd:
        return None
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=inside)


def _onto_free_name(folder: Path, tree: str, make: Callable[[Path, int | None], None]) -> Path:
    """*make*'s result on the first of *folder*, ``earlier-<tree>`` in it, ``-2``, ... it can
    take. *make* gets the path, and the descriptor of *folder* its last part is under, and
    fails where something is there: the host's own answer, so nothing is ever replaced."""
    make_in: int | None = None
    try:
        for n in range(_MAX_EARLIER):
            to = folder if n == 0 else folder / (f"earlier-{tree}" + (f"-{n}" if n > 1 else ""))
            if n == 1:
                make_in = _held(folder)
            try:
                make(to, make_in)
                return to
            except OSError as exc:
                if exc.errno not in _TAKEN and not (os.name == "nt" and os.path.lexists(to)):
                    raise
        raise FileExistsError(errno.EEXIST, "no free name for a chat's earlier files", str(folder))
    finally:
        if make_in is not None:
            os.close(make_in)


def _rename_whole(own: Path, to: Path, inside: int | None) -> None:
    """A folder replaces at most an empty one: the host refuses any other name in use."""
    if inside is None:
        rename_with_retry(own, to)
    else:
        os.rename(own, to.name, dst_dir_fd=inside)  # rename-ok: POSIX only


def _make_dir(to: Path, inside: int | None) -> None:
    os.mkdir(to if inside is None else to.name, 0o700, dir_fd=inside)


def _move_loose(tree: Path, folder: Path) -> None:
    """Move *tree*'s entries that are its chat's into a directory made for them, so none can
    meet a name in use. One that cannot move does not stop the others; the first such error
    is raised at the end."""
    names = [
        n for n in os.listdir(tree) if n not in _PROCESS_ENTRIES and not _FOLDER_NAME.fullmatch(n)
    ]
    if not names:
        return
    to = _onto_free_name(folder, tree.name, _make_dir)
    parent = src = dst = None
    failed: OSError | None = None
    try:
        parent = _held(to.parent)
        dst = _held(to.name, parent)
        src = _held(tree)
        for name in names:
            try:
                if dst is None:
                    rename_with_retry(tree / name, to / name)
                else:
                    os.rename(name, name, src_dir_fd=src, dst_dir_fd=dst)  # rename-ok: POSIX only
            except OSError as exc:
                failed = failed or exc
        if failed is not None:
            with contextlib.suppress(OSError):
                os.rmdir(to)  # only when nothing moved
            raise failed
    finally:
        for fd in (parent, src, dst):
            if fd is not None:
                os.close(fd)


async def sweep_scratch(sessions: Any) -> None:
    """The hourly scratch sweep, after the directories chats come back to are marked in use.

    Those of the sessions the idle sweep hibernated, until the idle timeout has passed for
    them (``session_hibernate.expire_hibernated``), and those a move is still owed from,
    for :data:`_OWED_HOLD_SECS`. The process of either has ended, which is all the sweep
    judges by. Raises, with nothing swept, when they cannot be told or marked.
    """
    state = None if sessions is None else sessions._cleanup_boundary().state
    keys = frozenset(() if state is None else state.hibernated)
    await asyncio.to_thread(_hold_then_sweep, keys)


def _hold_then_sweep(keys: frozenset[str]) -> None:
    for tree in trees_fabric.held_trees(keys, time.time() - _OWED_HOLD_SECS):
        if agent_scratch.shared_scratch_window(tree) is None and os.path.lexists(tree):
            raise OSError(f"could not mark {tree.name!r} in use")
    agent_scratch.sweep_dead_scratch()


def open_folder(
    session_key: str, window: Path | None, backend: str, *, recorded: bool = False
) -> Path | None:
    """*session_key*'s folder inside *window*, or None to stay on *window* itself.

    Only a Kiro engine session makes one, because only that engine takes a value per
    session. A session of another harness still uses the one its parent chat made. A child
    whose parent has none stays on *window*, where the parent works too. *recorded*: the
    session was recorded in the *window* it gets, so with no folder there its files are in
    *window* itself, and it stays. Blocking.
    """
    if not isinstance(window, Path) or not session_key:
        return None
    owner = top_of(_PARENTS, session_key)  # the chat or run whose folder this session uses
    folder = _folder(window, owner)
    with _LOCK:
        split = owner == session_key or owner in _FOLDERS
    if backend == ACP_BACKEND_KAS and owner == session_key and not recorded:
        _bring_files(session_key, window, folder)
    if backend == ACP_BACKEND_KAS and split:
        # One level, no parents: the agent can write in *window*, so a link planted at this
        # name must fail the check below, never be followed, and a window that is gone must
        # not be built back.
        try:
            if recorded and owner == session_key:
                os.close(os.open(folder, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            else:
                os.mkdir(folder, 0o700)
        except OSError as exc:
            # Windows answers "permission denied" to an exclusive create over a folder.
            if not isinstance(exc, FileExistsError) and not os.path.lexists(folder):
                logger.warning(
                    "agent-scratch: no folder of its own for session %s; it uses the process's",
                    session_key,
                    exc_info=True,
                )
                return None
    if not agent_scratch._is_plain_dir(folder):
        if recorded and owner == session_key and window.parent == agent_scratch.scratch_root():
            # Said on disk before another chat can join the process: the binding alone would
            # not say later whose the files at the top of *window* are.
            trees_fabric.set_places({(owner, window.name): trees_fabric.Place(loose=True)})
        return None
    with _LOCK:
        earlier = tuple(f for f in _FOLDERS.get(session_key, ()) if f != folder)
    keep(_FOLDERS, session_key, (*earlier, folder)[-_FOLDERS_PER_KEY:])
    return folder


def binding(session_key: str, window: str) -> str:
    """The ``$KIROCREW_SCRATCH`` *session_key*'s shell has on a process that mounts *window*."""
    with _LOCK:
        folders = _FOLDERS.get(session_key, ())
    return next((str(f) for f in reversed(folders) if str(f.parent) == window), window)


def _roots(cwd: str) -> set[str]:
    """Folders that together hold every directory a command can run in.

    The engine picks the variables of the deepest listed folder that contains the
    command's directory: the root on POSIX, each drive in use on Windows.
    """
    return {Path(p).anchor for p in (cwd, os.getcwd(), str(Path.home())) if Path(p).anchor}


async def with_session_scratch(
    runtime: Any, params: dict[str, Any], session_key: str
) -> dict[str, Any]:
    """*params* of a ``session/new`` or ``session/load`` with the session's scratch directory.

    Its own folder, or the process's directory where it stays on that: named too, because
    the process's own environment holds the folder of the chat that started it. Unchanged
    for another harness, a session with no key yet, a session whose shell runs on another
    machine, and a process with no scratch directory. The caller's dicts are not mutated.
    """
    folder = None
    if runtime.acp_backend == ACP_BACKEND_KAS and not getattr(runtime, "_remote_workspace", None):
        window = getattr(runtime, "work_scratch_dir", None)
        if session_key and isinstance(window, Path):
            folder = await asyncio.to_thread(open_folder, session_key, window, ACP_BACKEND_KAS)
            folder = folder or window
    if folder is None:
        return params
    meta = dict(params.get("_meta") or {})
    kiro = dict(meta.get("kiro") or {})
    kiro["shellEnvironment"] = {
        root: {SCRATCH_ENV: str(folder)} for root in sorted(_roots(str(params.get("cwd") or "")))
    }
    return {**params, "_meta": {**meta, "kiro": kiro}}
