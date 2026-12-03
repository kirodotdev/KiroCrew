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

import os

#: The executable a KAS engine runs under: Crew's bundle and kiro-cli both start it on node.
ENGINE_EXE_NAMES = frozenset({"node"})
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
    executable (Windows; a Linux kernel without the per-task ``children``
    files). The site then serves *recorded* alone, so a runtime whose engine is
    a child there stays refused.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415

    # shortcut: Windows has no child list or executable path here, so the relay
    # stays refused there; read both from a Toolhelp snapshot when it is needed.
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
