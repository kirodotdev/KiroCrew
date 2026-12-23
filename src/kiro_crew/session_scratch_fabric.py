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
A session with no key (the ``_bg`` runtime's one-liners, the knowledge pool's workers, a
sign-in mint) stays on the process's directory, which they share as before.

Known limit: the engine does not hand the value to a command its separate process tool
(``control_bash_process``) starts, in the sessions that have that tool. Such a command sees
the value the process was launched with, the starting chat's. A command the shell tool
puts in the background has the session's own value.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from kiro_crew import agent_scratch
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

logger = logging.getLogger(__name__)

SCRATCH_ENV = "KIROCREW_SCRATCH"

#: Sub-agent or step key -> the session it works for, and session key -> the folder it was
#: given. Bounded: an evicted parent costs an old child its parent's folder, an evicted
#: folder only makes :func:`binding` answer the process's directory.
_PARENTS: "OrderedDict[str, str]" = OrderedDict()
_FOLDERS: "OrderedDict[str, Path]" = OrderedDict()
_KEPT_MAX = 8192
_LOCK = threading.Lock()
#: Most parent hops followed: a sub-agent of a sub-agent of a chat is two.
_MAX_HOPS = 16


def _keep(table: "OrderedDict[str, Any]", key: str, value: Any) -> None:
    with _LOCK:
        table.pop(key, None)
        table[key] = value
        while len(table) > _KEPT_MAX:
            table.popitem(last=False)


def follow_parent(child_key: str, parent_key: str) -> None:
    """*child_key* works in *parent_key*'s folder, on whichever process it is placed."""
    if child_key and parent_key and child_key != parent_key:
        _keep(_PARENTS, child_key, parent_key)


def _owner(session_key: str) -> str:
    """The chat or run whose folder *session_key* uses: the top of its parent chain."""
    key = session_key
    with _LOCK:
        for _ in range(_MAX_HOPS):
            parent = _PARENTS.get(key)
            if not parent or parent == session_key:
                break
            key = parent
    return key


def _folder(window: Path, owner: str) -> Path:
    digest = hashlib.sha256(owner.encode("utf-8", "replace")).hexdigest()[:12]
    return window / f"chat-{digest}"


def open_folder(
    session_key: str, window: Path | None, backend: str, *, recorded: bool = False
) -> Path | None:
    """*session_key*'s folder inside *window*, or None to stay on *window* itself.

    Only a Kiro engine session makes one, because only that engine takes a value per
    session. A session of another harness still uses the one its parent chat made. A child
    whose parent has none stays on *window*, where the parent works too. *recorded*: a
    process starts for the session on the *window* it was recorded in, so with no folder
    there its files are in *window* itself, and it stays. Blocking.
    """
    if not isinstance(window, Path) or not session_key:
        return None
    owner = _owner(session_key)
    folder = _folder(window, owner)
    with _LOCK:
        split = owner == session_key or owner in _FOLDERS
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
        return None
    _keep(_FOLDERS, session_key, folder)
    return folder


def binding(session_key: str, window: str) -> str:
    """The ``$KIROCREW_SCRATCH`` *session_key*'s shell has on a process that mounts *window*."""
    with _LOCK:
        folder = _FOLDERS.get(session_key)
    return str(folder) if folder is not None and str(folder.parent) == window else window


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
