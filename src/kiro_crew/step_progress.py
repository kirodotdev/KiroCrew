"""Progress lines for a long child step whose own output never reaches the terminal.

``kirocrew update`` runs ``npm ci``, ``npm run build`` and the new release's KAS
engine install as children whose output goes to a file, and each can run for
minutes. These helpers let the step say, every :data:`PROGRESS_SECS`, that it is
still running and for how long, so the update never looks stuck.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Optional

#: How often a running step says it is still running.
PROGRESS_SECS = 30

#: Called with the whole seconds a step has run so far.
Progress = Callable[[int], None]


def wait_reporting(wait: Callable[..., object], timeout: int, progress: Optional[Progress]) -> None:
    """``wait(timeout=timeout)``, calling ``progress(seconds waited)`` every :data:`PROGRESS_SECS`.

    The wait is taken in slices that add up to ``timeout``, so the budget is the
    single wait's and running it out still raises ``TimeoutExpired``.
    """
    if progress is None:
        wait(timeout=timeout)
        return
    waited = 0
    while True:
        part = min(PROGRESS_SECS, timeout - waited)
        try:
            wait(timeout=part)
            return
        except subprocess.TimeoutExpired:
            waited += part
            if waited >= timeout:
                raise
        progress(waited)


def still_running(
    step: str, log: Callable[[str], None], log_path: Optional[Path] = None
) -> Progress:
    """A :data:`Progress` that logs how long ``step`` has run, and where its output goes."""
    where = f" (output in {log_path})" if log_path is not None else ""

    def _report(secs: int) -> None:
        log(f"Still running {step}: {secs // 60}m{secs % 60:02d}s so far{where}")

    return _report
