"""Keep the boot image (:mod:`kiro_crew.boot_image`) current, once the saved chats are back.

:func:`refresh` waits until the start's own work is over, so the image also has what the
first minute loads, then hands the build to a low-priority child and puts its file in
place with one rename. A start the image already served writes nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import marshal
import os
import subprocess
import sys
import time
from pathlib import Path

from kiro_crew import boot_image, boot_prefetch
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.background_compile import BackgroundCompile, log_tail

logger = logging.getLogger(__name__)

#: From the last saved chat being back: the page has loaded and the deferred start work has run.
_SETTLE_SECS = 45.0
#: Upper bound on one build. The first one compiles about 5,000 files at low priority,
#: some 20 s of one core; a later one only the files that changed.
_BUILD_TIMEOUT_SECS = 600.0

_compile = BackgroundCompile("boot image build")


async def refresh_after_start() -> None:
    """Gateway only, a tracked task the start makes once the saved chats are back. Never raises."""
    await asyncio.sleep(_SETTLE_SECS)
    await asyncio.to_thread(refresh)


def stop() -> None:
    """The gateway is exiting or restarting: end a running build, start no other
    (:meth:`BackgroundCompile.stop`)."""
    _compile.stop()


def refresh(*, own_group: bool = True) -> None:
    """Build a new image when this start had to make too much itself. Blocks; never raises.

    *own_group* is :meth:`BackgroundCompile.run`'s.
    """
    try:
        request = boot_image.refresh_request()
        target = boot_image.writable_path()
        if request is not None and target is not None:
            _build(request, Path(target), own_group)
            if sys.platform == "win32":
                first = boot_image.modules_before_the_image()
                boot_prefetch.write_list(boot_prefetch.start_reads(target, first, ()))
    except (OSError, ValueError, subprocess.SubprocessError):
        logger.warning("boot image: not refreshed; starts load each module's file", exc_info=True)


def _drop_leftovers(target: Path) -> None:
    """Remove what a build left when its gateway was killed and its child ended with it.
    Older than any running build only."""
    oldest = time.time() - 2 * _BUILD_TIMEOUT_SECS
    for leftover in target.parent.glob(f"{target.name}.*.*"):
        with contextlib.suppress(OSError):
            if leftover.lstat().st_mtime < oldest:
                leftover.unlink()


def _child_environment() -> dict[str, str]:
    """This process's environment, with this very package first on the child's path: the
    child runs in another folder, where a relative ``PYTHONPATH`` names nothing or
    another checkout."""
    path = [boot_image._PACKAGE_PARENT, os.environ.get("PYTHONPATH", "")]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in path if p)}


def _build(request: dict[str, object], target: Path, own_group: bool = True) -> None:
    from kiro_crew.embeddings_child import parent_identity_argv

    folder = target.parent
    folder.mkdir(exist_ok=True)
    _drop_leftovers(target)
    staging = folder / f"{target.name}.{os.getpid()}.tmp"
    log = folder / f"{target.name}.{os.getpid()}.log"
    try:
        returncode = _compile.run(
            [
                sys.executable,
                *["-O"] * sys.flags.optimize,
                *("-s", "-P", "-m", "kiro_crew.boot_image_fill", str(staging)),
                *parent_identity_argv(),
            ],
            env=_child_environment(),
            cwd=str(folder),
            log=log,
            timeout=_BUILD_TIMEOUT_SECS,
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
            stdin=marshal.dumps(request),
            own_group=own_group,
        )
        if returncode != 0:
            if not _compile.stopping:  # the gateway's own exit ended it
                logger.warning(
                    "boot image: the build ended with %s: %s",
                    "a timeout" if returncode is None else f"exit {returncode}",
                    log_tail(log),
                )
            return
        replace_with_retry(staging, target)
        logger.info("boot image: written for the next start (%s)", log_tail(log))
    finally:
        for leftover in (staging, log):
            with contextlib.suppress(OSError):
                os.unlink(leftover)
