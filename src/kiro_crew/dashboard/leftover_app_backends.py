"""Whether an app backend an earlier gateway started may still run.

Such a backend holds its app's secret and passes for the local owner's process, and this
start has not yet decided whether its app may run at all. The start ends every one of them
before the whole application answers (``apps.backend_runtime.startup.vet_enabled_apps``, by
way of ``stale_reap``). A staged start answers earlier, so it asks here first and gives
nobody a sign-in or a signed-in answer until then (``dashboard/first_stage.py``).

The question alone, from the record those backends leave: it ends nothing, and it does not
load the app backends.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: ``apps.backend_runtime.pidfile``'s file, pinned to it by ``test_leftover_app_backends``.
PIDFILE = "app_backends.pids.json"


def may_run(home: Path) -> bool:
    """Whether the record in *home* names a backend that may still run. BLOCKING.

    A record that cannot be read is a yes: it may name one.
    """
    try:
        rows = json.loads((home / PIDFILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        logger.warning("%s could not be read; nobody signs in before the apps are vetted", PIDFILE)
        return True
    if not isinstance(rows, dict):
        return True
    return any(_row_may_run(row) for row in rows.values())


def _row_may_run(row: Any) -> bool:
    try:
        pid = int(row["pid"])
    except (KeyError, TypeError, ValueError):
        return False  # names no process
    if pid <= 0:
        return False
    if platform_compat.pid_liveness(pid) == platform_compat.PID_DEAD:
        # Its group outlives a backend that ended; Windows has no such group.
        return not platform_compat.IS_WINDOWS and platform_compat.pgroup_exists(pid)
    started = platform_compat.process_start_time(pid)
    # Another start time is another process under a number used again.
    return started is None or not row.get("start_time") or started == row["start_time"]
