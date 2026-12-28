"""Which process is the engine of a runtime the gateway started.

The registry loopback site (:mod:`kiro_crew.dashboard.registry_loopback_site`)
authenticates a caller by process, not by a secret: the catalog entry it is
reached through is shared by every user of the account and may carry no
credential, and the engine strips the client's own headers. So the site asks
the kernel which process owns the connection
(``platform_compat.get_tcp_peer_pid``) and serves it only when that process is
the engine of a recorded runtime. Only an exact pid match counts: a child of
the engine (a shell tool, a plugin) has a pid of its own and is refused.

The gateway records the process it started, which is not always the engine.
:func:`engine_pid` finds the engine below it.
"""

from __future__ import annotations

import ntpath
import os

#: The executable a KAS engine runs under: Crew's bundle and kiro-cli both start it on node.
ENGINE_EXE_NAMES = frozenset({"node"})
#: The same on Windows, compared without case as the file system does.
_WINDOWS_ENGINE_EXE_NAMES = frozenset({"node.exe"})
#: Processes :func:`engine_pid` reads before it gives up. Only launchers and their
#: helpers sit above an engine: 8 where kiro-cli is itself two shims and a sandbox.
_ENGINE_WALK_CAP = 64


def engine_pid(recorded: int) -> int:
    """The engine process of the runtime the gateway started as pid *recorded*.

    *recorded* is the engine only when nothing sits in between. Under Crew's
    Linux sandbox launcher it is the launcher, which forks and waits; on the
    kiro-cli relay it is kiro-cli; a host's own kiro-cli shims add more. The
    engine is the one ``node`` process below those. The walk goes down from
    *recorded* and stops at every ``node`` process, so it never reads anything
    an engine started, whatever that calls itself.

    Answers *recorded* unless exactly one is found: no engine below it, two
    side by side, or a host that will not list another process's children or
    executable (a Linux kernel without the per-task ``children`` files). The
    site then serves *recorded* alone, so a runtime whose engine is a child
    there stays refused. Windows walks a proven tree instead
    (:func:`_windows_engine_pid`).
    """
    from kiro_crew import platform_compat  # noqa: PLC0415

    if platform_compat.IS_WINDOWS:
        return _windows_engine_pid(recorded)
    engines: list[int] = []
    queue = [recorded]
    read = 0
    while queue and read < _ENGINE_WALK_CAP:
        read += 1
        pid = queue.pop()
        exe = platform_compat.process_executable_path(pid) or ""
        if os.path.basename(exe) in ENGINE_EXE_NAMES:
            engines.append(pid)
        else:
            queue += platform_compat._direct_child_pids_for_identity_walk(pid, None) or ()
    return engines[0] if not queue and len(engines) == 1 else recorded


def _windows_engine_pid(recorded: int) -> int:
    """:func:`engine_pid` on Windows, from a tree whose every edge is proven.

    Toolhelp's parent pids are only numbers, and Windows reuses a pid soon after
    its process ends, so a process can name a parent it never had. The tree is
    therefore read through ``_windows_process_descendant_identities``: two
    snapshots, every edge and start id the same in both, and each child created
    after its parent. A process with a stale parent fails that order and is not
    in the tree. Each executable is the kernel's image path, read while a handle
    holds the process whose start id the walk proved
    (``windows_process_image_path``).

    The walk is the one above: down from *recorded*, stopping at every
    ``node.exe``. It answers *recorded* whenever any of it is not proven: an
    unreadable snapshot or image, or a process that could sit between
    *recorded* and an engine and whose place in the tree is unproven. Only a
    process proven to be below the engine found is ignored when unproven: the
    walk never reads below an engine on any platform.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415

    def is_engine(pid: int, start_id: str | None) -> bool | None:
        path = platform_compat.windows_process_image_path(pid, start_id or "")
        if path is None:
            return None
        return ntpath.basename(path).lower() in _WINDOWS_ENGINE_EXE_NAMES

    unproven: list[tuple[int, ...]] = []
    tree = platform_compat._windows_process_descendant_identities(
        recorded, inconclusive_chains=unproven
    )
    if tree is None and not unproven:
        return recorded
    recorded_is_engine = is_engine(recorded, platform_compat.get_process_start_id(recorded))
    if recorded_is_engine is not False:
        return recorded
    children: dict[int, list[tuple[int, str]]] = {}
    for row in tree or ():
        children.setdefault(row.ppid, []).append((row.pid, row.start_time))
    engines: list[int] = []
    queue = list(children.get(recorded, ()))
    read = 0
    while queue and read < _ENGINE_WALK_CAP:
        read += 1
        pid, start_id = queue.pop()
        found = is_engine(pid, start_id)
        if found is None:
            return recorded
        if found:
            engines.append(pid)
        else:
            queue += children.get(pid, ())
    if queue or len(engines) != 1:
        return recorded
    (engine,) = engines
    # A chain names its process first and *recorded* last; one that passes
    # through the engine is below it.
    if any(engine not in chain[1:] for chain in unproven):
        return recorded
    return engine
