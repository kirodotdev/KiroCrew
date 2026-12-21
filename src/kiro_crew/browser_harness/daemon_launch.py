"""Start Harness's daemon with the relay URL kept out of every exec environment.

Run BY THE VENV'S INTERPRETER (``<prefix>/bin/python -I <this file>``), on Linux,
like ``helper_worker.py`` and for the same reasons: no ``kiro_crew`` import, and
``-I`` keeps this directory off ``sys.path`` so ``browser_harness`` resolves to the
venv's.

The relay URL carries the relay's only credential. An exec environment is readable
through ``/proc/<pid>/environ`` by any process of the same user while the process is
dumpable, so the URL arrives as one line on stdin instead: this process first makes
itself non-dumpable (its ``/proc`` entries become root-owned; it stops if it cannot),
then reads the line, sets it in its own ``os.environ`` (which ``/proc`` does not
show) and runs the daemon in the same process, so the daemon's pid is this one.
"""

from __future__ import annotations

import ctypes
import os
import runpy
import sys

#: The variable Harness resolves the relay from (``env.CDP_URL_ENV``).
CDP_URL_ENV = "BU_CDP_URL"

_PR_SET_DUMPABLE = 4


def main() -> int:
    if ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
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
