from __future__ import annotations

import logging
import os
import subprocess as subprocess_mod

from kiro_crew.acp import launch as launch_mod

logger = logging.getLogger("kiro_crew.acp.client")


def _os_error_text(exc: OSError) -> str:
    if not isinstance(exc.errno, int) or not exc.errno:
        return ""
    try:
        return os.strerror(exc.errno)
    except (ValueError, OverflowError):
        return ""


def version_check_outcome(harness: str, exc: BaseException, elapsed_s: float) -> str:
    if isinstance(exc, subprocess_mod.TimeoutExpired):
        outcome = f"timed out after {exc.timeout:g}s"
        detail = outcome
    elif isinstance(exc, subprocess_mod.CalledProcessError):
        if exc.returncode < 0:
            outcome = f"killed by signal {-exc.returncode}"
        else:
            outcome = f"exited {exc.returncode}"
        detail = launch_mod._readback_detail_with_diagnosis(outcome, exc.stderr)
    elif isinstance(exc, OSError):
        outcome = "could not start"
        os_text = _os_error_text(exc)
        detail = f"{outcome}: {os_text}" if os_text else outcome
    else:
        outcome = "did not complete"
        detail = f"{outcome} ({type(exc).__name__})"
    logger.warning("%s version check failed after %.1fs: %s", harness, elapsed_s, detail)
    return outcome
