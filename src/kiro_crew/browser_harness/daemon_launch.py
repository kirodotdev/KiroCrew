"""Start Harness's daemon with the relay URL kept out of every exec environment.

Run BY THE VENV'S INTERPRETER (``<prefix>/bin/python -I <this file>``), on Linux and
macOS, like ``helper_worker.py`` and for the same reasons: no ``kiro_crew`` import, and
``-I`` keeps this directory off ``sys.path`` so ``browser_harness`` resolves to the
venv's.

The relay URL carries the relay's only credential. An exec environment is readable by
any process of the same user (``/proc/<pid>/environ`` on Linux while the process is
dumpable, ``ps eww`` / ``KERN_PROCARGS2`` on macOS), so the URL arrives as one line on
stdin instead. On Linux this process first makes itself non-dumpable (its ``/proc``
entries become root-owned; it stops if it cannot). macOS has no ``PR_SET_DUMPABLE``,
so the step is skipped there: the URL is out of the exec environment, but this
launcher does nothing more to guard the process's memory. Then it reads the line, sets
it in its own ``os.environ`` (which neither ``/proc`` nor ``ps`` shows) and runs the
daemon in the same process, so the daemon's pid is this one.
"""

from __future__ import annotations

import ctypes
import os
import runpy
import sys

#: The variable Harness resolves the relay from (``env.CDP_URL_ENV``).
CDP_URL_ENV = "BU_CDP_URL"

_PR_SET_DUMPABLE = 4

#: ``PR_SET_DUMPABLE`` is a Linux ``prctl``; elsewhere the libc has no such symbol.
_IS_LINUX = sys.platform == "linux"


def main() -> int:
    if _IS_LINUX and ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        sys.stderr.write("daemon_launch: could not make this process non-dumpable\n")
        return 1
    url = sys.stdin.readline().strip()
    if not url:
        # Without it Harness would look for the person's own Chrome instead.
        sys.stderr.write("daemon_launch: no relay URL on stdin\n")
        return 1
    os.environ[CDP_URL_ENV] = url
    runpy.run_module("browser_harness.daemon", run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
