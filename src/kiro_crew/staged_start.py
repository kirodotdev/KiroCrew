"""The staged start: the page and the sessions first, then everything else.

A plain ``kirocrew gateway`` opens its listener before it has loaded most of itself
(:mod:`kiro_crew.dashboard.first_stage`), loads the rest one module at a time, the open chats
first (:mod:`kiro_crew.gateway_imports`), and then runs the start every other gateway runs, which
takes the listener over. :func:`wanted` and :func:`fits` say which starts are plain; the
steps before the event loop are the same for both and stay in :mod:`kiro_crew.gateway_entry`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import signal
import sys
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any

from kiro_crew import boot_image, edition, platform_compat, shutdown_event, update_next_start
from kiro_crew.platform.context import PROFILE_STANDALONE, installed_context

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard.first_stage import FirstStage


def wanted(args: argparse.Namespace, *, live_target: bool) -> bool:
    """Whether the start *args* asks for may be a staged one, before anything of the data
    home is read. :func:`fits` has the last word.

    Not one that serves no page (``--headless``, ``--slack-only``), that fills its home from
    a fixture (``--seed``), a live target's or the LTS edition's, or that has no boot image
    and so no order to import by (``KIROCREW_BOOT_IMAGE=0``).
    """
    return not (
        args.headless
        or args.slack_only
        or args.seed is not None
        or live_target
        or edition.is_lts()
        or not boot_image.knows_the_order()
    )


def fits(cfg: KiroCrewConfig) -> bool:
    """Whether a start that :func:`wanted` allows is plain with *cfg*, its data home and the
    platform this process composed.

    Not one with a companion edition, whose own checks and routes a request may be for, that
    begins with an update a person armed, that is told which address to serve
    (``KIROCREW_BIND``), or that serves other machines (an entry port, the Shared Crew
    preview, a managed proxy). A variable counts as well when only the home's ``.env`` sets
    it, which :mod:`kiro_crew.gateway_entry` puts into the environment further down.
    """
    from kiro_crew.config.loader_credentials import read_env_credentials_raw
    from kiro_crew.dashboard.urls import _ENV_BIND, is_local_only
    from kiro_crew.shared_crew.preview import PREVIEW_ENV, preview_enabled

    context = installed_context()
    if context is None or context.profile != PROFILE_STANDALONE:
        return False
    told = {**read_env_credentials_raw(), **os.environ}
    return not (
        cfg.dashboard.entry_port
        or told.get(_ENV_BIND, "").strip()
        or told.get(PREVIEW_ENV) == "1"
        or preview_enabled()
        or not is_local_only("", True)
        or update_next_start.read().armed
    )


async def run(cfg: KiroCrewConfig, gw_kwargs: dict[str, Any], *, began: float) -> None:
    """What ``asyncio.run`` runs for a staged start, in place of ``cli_server._gateway``.

    *began* is when the process began (``time.monotonic``). Does not return: the process
    ends here when the start is stopped or fails before the gateway handles that itself, and
    in the gateway's own way out after that. A gateway that fails while it starts raises
    what it raised.
    """
    from kiro_crew.dashboard.first_stage import FirstStage

    asked = gw_kwargs["port_override"]
    stage = FirstStage(
        cfg,
        port=None if asked is None else 0 if asked == "auto" else int(asked),
        no_open=gw_kwargs["no_open"],
        began=began,
    )
    _stop_on_signals()
    failed: BaseException | None = None
    try:
        await _unless_stopped(stage, _start(stage, gw_kwargs))
    except BaseException as error:
        # Ctrl+C cancels this task (``asyncio.Runner``): a stop like any other, and one the
        # person chose.
        this = asyncio.current_task()
        if isinstance(error, asyncio.CancelledError) and this and this.cancelling():
            await _note_ctrl_c()
        else:
            failed = error
    await stage.close()
    if failed is not None and stage.gateway_stops_itself:
        raise failed
    await _leave(stage.exit_code() or _status_of(failed))


async def _note_ctrl_c() -> None:
    """The approval modes a person had given end with a stop they chose, as in the gateway's
    own Ctrl+C (``exit_path``). Never raises."""
    with contextlib.suppress(Exception):
        from kiro_crew import kept_grants

        await asyncio.to_thread(kept_grants.mark_user_stop, "ctrl_c")


def _status_of(failed: BaseException | None) -> int:
    """Say what ended the start and return the exit status it stands for, as the interpreter
    does with an exception nobody catches."""
    if failed is None:
        return 0
    if not isinstance(failed, SystemExit):
        sys.excepthook(type(failed), failed, failed.__traceback__)
        return 1
    if failed.code is None or isinstance(failed.code, int):
        return failed.code or 0
    print(failed.code, file=sys.stderr)
    return 1


async def _leave(status: int) -> None:
    """End the process now, as the gateway's own way out does (``exit_path``).

    The interpreter's own end waits for every worker thread. One that waits for a slow disk,
    or for a browser to open, would keep the gateway lock and the installed files with it,
    and the next start would be refused.
    """
    from kiro_crew.cli_logging import drain_log_queue_before_hard_exit
    from kiro_crew.sel import flush_audit_queue_before_hard_exit

    if "kiro_crew.crew_log.emit" in sys.modules:  # else nothing has been queued
        from kiro_crew.pre_exec_stops import drain_queued_writes

        await drain_queued_writes(occasion="exit")
    await flush_audit_queue_before_hard_exit()
    await drain_log_queue_before_hard_exit()
    platform_compat.hard_exit(status)


async def _start(stage: FirstStage, gw_kwargs: dict[str, Any]) -> None:
    from kiro_crew.env import git_build_info
    from kiro_crew.gateway_early_start import start_early
    from kiro_crew.gateway_imports import CHATS_MODULE, import_the_rest
    from kiro_crew.numpy_blas_pool import load_numpy_single_threaded

    await stage.begin()
    # No await in between: nothing of this process starts a child while numpy loads, which
    # would inherit the pool size meant for this process alone.
    load_numpy_single_threaded()
    # Two children, whose answers are asked for further down.
    early = start_early(git_build_info)
    stopped = shutdown_event.is_set
    left = await import_the_rest(stage.give_way, stopped, until=CHATS_MODULE)
    if stopped():
        return
    await stage.open_chats()
    await import_the_rest(stage.give_way, stopped, left=left)
    if stopped():
        return  # the import statements below would load what is left first
    await stage.read_frame_origins()
    from kiro_crew.cli_server import _gateway
    from kiro_crew.dashboard.state import set_build_info

    set_build_info(await asyncio.wrap_future(early.build_info))
    await _gateway(**gw_kwargs, mise_env=early.mise, listener=stage)


async def _unless_stopped(stage: FirstStage, start: Coroutine[Any, Any, None]) -> None:
    """Run *start*, and end it when a stop comes before the gateway handles one itself
    (``slack.gateway_runtime.start_stop``)."""
    running = asyncio.ensure_future(_leaving(start))
    asked = asyncio.ensure_future(shutdown_event.wait())
    try:
        await asyncio.wait({running, asked}, return_when=asyncio.FIRST_COMPLETED)
        if not running.done() and not stage.gateway_stops_itself:
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running
            return
        leaving = await running
        if leaving is not None:
            raise leaving
    except asyncio.CancelledError:
        running.cancel()
        await asyncio.wait({running})
        raise
    finally:
        asked.cancel()


async def _leaving(start: Coroutine[Any, Any, None]) -> SystemExit | None:
    """Await *start*; the ``SystemExit`` it ends with, if any. One that leaves a task of its
    own ends the loop at once, before the start's own cleanup."""
    try:
        await start
    except SystemExit as leaving:
        return leaving
    return None


def _stop_on_signals() -> None:
    """Have a SIGTERM, and a terminal that closes, end the start in order, so nothing it
    published outlives it. The gateway puts its own handlers in the place of these once it
    runs. Windows has neither signal. A hangup that is ignored (``nohup``) stays so."""
    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
        loop.add_signal_handler(signal.SIGTERM, shutdown_event.set)
        if signal.getsignal(platform_compat.SIGHUP) is signal.SIG_DFL:
            loop.add_signal_handler(platform_compat.SIGHUP, shutdown_event.set)
