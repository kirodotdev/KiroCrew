from __future__ import annotations

import logging
import os
import subprocess as subprocess_mod

from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness import strands_readback
from kiro_crew.acp.mask_child_run import STDERR_DISCARDED, ChildOutputRefused
from kiro_crew.platform.context import redact_via_context

logger = logging.getLogger("kiro_crew.acp.client")


def _os_error_text(exc: OSError) -> str:
    if not isinstance(exc.errno, int) or not exc.errno:
        return ""
    try:
        return os.strerror(exc.errno)
    except (ValueError, OverflowError):
        return ""


def _stderr_tail(stderr: object) -> str:
    if not isinstance(stderr, str):
        return ""
    return strands_readback.stderr_tail(stderr.encode("utf-8"), redact=redact_via_context)


def stderr_detail(detail: str, stderr: object) -> str:
    if stderr == STDERR_DISCARDED:
        return f"{detail}: {STDERR_DISCARDED}"
    return launch_mod._readback_detail_with_diagnosis(detail, stderr)


def version_check_outcome(
    harness: str,
    exc: BaseException,
    elapsed_s: float,
    *,
    cwd: str | None = None,
    record_stderr: bool = False,
) -> str:
    if isinstance(exc, subprocess_mod.TimeoutExpired):
        outcome = f"timed out after {exc.timeout:g}s"
        detail = outcome
    elif isinstance(exc, subprocess_mod.CalledProcessError):
        if exc.returncode < 0:
            outcome = f"killed by signal {-exc.returncode}"
        else:
            outcome = f"exited {exc.returncode}"
        detail = stderr_detail(outcome, exc.stderr)
        quoted = record_stderr and exc.stderr != STDERR_DISCARDED
        recognised = launch_mod._readback_stderr_diagnosis(exc.stderr)
        tail = _stderr_tail(exc.stderr) if quoted and not recognised else ""
        if tail:
            detail = f"{detail}; stderr tail: {tail}"
    elif isinstance(exc, OSError):
        outcome = "could not start"
        os_text = _os_error_text(exc)
        if (
            isinstance(exc, (FileNotFoundError, NotADirectoryError))
            and cwd is not None
            and not os.path.isdir(cwd)
        ):
            missing = "its working directory is missing or not a directory"
            os_text = f"{os_text}; {missing}" if os_text else missing
        detail = f"{outcome}: {os_text}" if os_text else outcome
    elif isinstance(exc, ChildOutputRefused):
        outcome = str(exc)
        detail = outcome
    else:
        outcome = "did not complete"
        detail = f"{outcome} ({type(exc).__name__})"
    logger.warning("%s version check failed after %.1fs: %s", harness, elapsed_s, detail)
    return outcome
