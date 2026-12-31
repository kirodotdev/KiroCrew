"""The memory graph's layout build child, tied to the gateway that started it.

``python -m kiro_crew.memory_graph_build_child build <store.db> <out> <gateway pid> <token>`` runs
:func:`kiro_crew.memory_graph_layout.build_sidecar` and files the build's own
time in the output's meta; only :func:`kiro_crew.memory_graph_layout.spawn_rebuild`
starts it, on every platform.

Its stdin is a pipe whose only writer is the gateway, as for the embedding child
(:mod:`kiro_crew.embeddings_child`). The kernel closes that writer when the
gateway ends for any reason (a stop, a crash, a kill) and on an in-place restart
(the gateway's end is close-on-exec), and the child then reads EOF and exits. A
second watcher, the embedding child's own parent test, exits it when the gateway
whose pid it was given is gone; it compares against that pid, not against the
parent it finds at start, so a gateway that died before the child's first look is
seen at its first check. The end-of-file watcher starts first, before any import;
the parent watcher starts before the layout code and numpy are imported and
before the store is opened.

On Windows no thread reads the pipe: a read left waiting on its handle there
holds up other calls on the same handle, and the build stalled behind it. The
parent watcher alone ties the child there, at its next poll, an in-place restart
included: there it starts a new gateway process and ends the old one.

The worst case: one build child left behind, finishing the one build it was
started for, then exiting 0 (10.9 s for 23,015 memories of short text, 19.1 s at
600 characters and 47.7 s at 2,500, three runs each on one core; longer for a
larger store), with a peak of 287 MB to 394 MB on those stores. Nobody adopts its
result, and the next build's start tries to remove its work file. It happens only
while a forked copy of the gateway that has not yet closed its descriptors holds
the pipe's write end across an in-place restart, which keeps the pid the child
was given, so neither watcher fires; on Windows, while the watcher cannot prove
the gateway's pid gone, as when the gateway's creation token or that of the
process at its pid cannot be read. A watcher's exit is :data:`OWNER_GONE_EXIT`,
never 0, and only a live gateway adopts a build, after exit 0 on its own process
handle (:meth:`kiro_crew.memory_graph_service.StoreGraph._finish_build`), so what
such a child leaves is never served.
"""

from __future__ import annotations

import functools
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

#: Exit status when the gateway that started the build is gone: never 0, so the
#: half-written output is never adopted.
OWNER_GONE_EXIT = 3


def _exit_at_eof() -> None:
    """Read the pipe until its writer, the gateway, closes it; then exit.

    The raw descriptor, not ``sys.stdin``: a daemon thread blocked inside the
    buffered reader holds its lock, and the interpreter aborts at a normal exit
    when it cannot take that lock. A read error ends the watch the same way.
    """
    try:
        while os.read(0, 4096):
            pass
    finally:
        os._exit(OWNER_GONE_EXIT)


def _exit_when_parent_gone(parent: int, gone: Callable[[int], bool], poll: float) -> None:
    while not gone(parent):
        time.sleep(poll)
    os._exit(OWNER_GONE_EXIT)


def main(argv: Sequence[str]) -> int:
    """Run one build. Exit status: 2 on a bad command line (returned, before any
    thread starts), :data:`OWNER_GONE_EXIT` from a watcher, 1 when anything after
    the first watcher raises, 0 after the build.

    Once the first watcher runs, every way out is :func:`os._exit`, never
    the interpreter's shutdown, so no watcher blocked in a read holds up the exit.
    Every file the build writes is committed and closed when
    :func:`~kiro_crew.memory_graph_layout.file_build_seconds` returns, and stdout
    and stderr are ``DEVNULL``, so nothing is lost.
    """
    if len(argv) not in (4, 5) or argv[0] != "build" or not argv[3].isdigit():
        return 2
    # An older gateway passes no creation token, so that form watches liveness only.
    # Either form keeps the gateway's own pid, so one already gone is seen at the
    # first check, which a pid read here would miss.
    parent = int(argv[3])
    started = (argv[4] or None) if len(argv) == 5 else None
    # Needs only os: armed before any import. Not on Windows, where the parent
    # watcher alone ties the child (the module's docstring says why).
    if sys.platform != "win32":
        threading.Thread(target=_exit_at_eof, name="kc-graph-build-eof", daemon=True).start()
    # os._exit and not platform_compat.hard_exit: hard_exit also cancels the
    # gateway's managed-venv apply, which this child never runs.
    try:
        # Imported here, on the main thread, before the parent watcher starts: a
        # watcher importing it while the main thread imports the layout could race.
        from kiro_crew.embeddings_child import _PARENT_POLL_SECS, _parent_gone

        gone = functools.partial(_parent_gone, started=started)
        threading.Thread(
            target=_exit_when_parent_gone,
            args=(parent, gone, _PARENT_POLL_SECS),
            name="kc-graph-build-parent",
            daemon=True,
        ).start()
        # After the watchers: two small modules, then the first status write, so
        # the tab's first building answer carries a share.
        from kiro_crew import memory_graph_redact
        from kiro_crew.memory_graph_progress import PHASE_LOAD, BuildProgress, progress_path

        # The filed build time covers the load below too.
        t0 = time.perf_counter()
        out = Path(argv[2])
        # Progress goes to this attempt's own status file, named after its work
        # file. The child removes it when the build returns or raises; a
        # watcher's exit (os._exit) skips this, and the gateway then removes it
        # with the work file (memory_graph_service._remove_output).
        progress = BuildProgress(progress_path(out))
        try:
            # The load phase: the redaction chain (seconds on a cold disk),
            # counted in the files its identity reads, then its modules' and
            # numpy's import in one step at the end. Done here and not inside
            # the titles phase, where the bar would stand still for it.
            progress.phase(PHASE_LOAD, total=len(memory_graph_redact.chain_files()))
            memory_graph_redact.warm(progress.advance)
            from kiro_crew import memory_graph_layout as gl

            progress.end()
            gl.build_sidecar(Path(argv[1]), out, progress)
            gl.file_build_seconds(out, round(time.perf_counter() - t0, 3))
        finally:
            progress.remove()
    except BaseException:
        os._exit(1)
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
