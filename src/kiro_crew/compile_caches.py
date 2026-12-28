"""Start the background builds of the compiled code later starts load.

Called once by the gateway, past ``KIROCREW_READY`` (no-new-work-on-gateway-boot-path).
Neither build delays anything or raises, and the exit and restart paths end both.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from kiro_crew import boot_image_refresh, opt2_pycache
from kiro_crew.executors import subprocess_executor
from kiro_crew.pre_exec_stops import register_pre_exec_stop


def start(background: set[asyncio.Task[Any]]) -> None:
    """Schedule both builds as tracked tasks in *background*."""
    from kiro_crew.agent import refresh_opt2_pycache  # circular import

    # The ``-OO`` chat servers' opt-2 bytecode.
    _track(
        background,
        "opt2-pycache-fill",
        asyncio.to_thread(refresh_opt2_pycache),
        opt2_pycache.stop_fill,
    )
    # The gateway's own modules, in one file for its next start.
    _track(
        background,
        "boot-image-build",
        boot_image_refresh.refresh_after_start(),
        boot_image_refresh.stop,
    )


def _track(
    background: set[asyncio.Task[Any]],
    name: str,
    work: Coroutine[Any, Any, None],
    stop: Callable[[], None],
) -> None:
    async def stop_off_the_loop() -> None:
        # It waits for a spawn in progress, and on Windows for the child's tree to be gone.
        await asyncio.get_running_loop().run_in_executor(subprocess_executor(), stop)

    unregister = register_pre_exec_stop(name, stop_off_the_loop)
    task = asyncio.create_task(work, name=name)
    background.add(task)
    task.add_done_callback(background.discard)
    task.add_done_callback(lambda _task: unregister())
