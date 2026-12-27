"""Computer Use's place in the gateway's startup and cleanup, for both entrypoints.

The dashboard server and the headless API entrypoint each call :func:`register` once,
before the app's signal lists freeze. It registers the display hold's release
(:mod:`.display_awake`) on cleanup and before an in-place restart and, on Linux, the
private desktop's hooks, so a new Computer Use hook lands here rather than in each
entrypoint.

A graceful shutdown releases the display hold through ``on_cleanup``. An in-place
restart's ``exec`` skips every cleanup hook while keeping the pid, which the display
helper follows, so the same release is registered with :mod:`kiro_crew.pre_exec_stops`
too; the cleanup hook unregisters it.

The private desktop's hooks are in-memory wiring and never import
:mod:`.private_desktop`. Startup marks this process as the gateway (:func:`in_gateway`)
and adds the pre-exec stop, the keystone save listener and the sandbox config
subscription; each of those reaches the owner only once one was made. The owner opens
its folder and starts its thread on its first use, never at startup, so a gateway that
never uses the private desktop pays nothing for it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from typing import Any

from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use.types import PLATFORM_LINUX

logger = logging.getLogger(__name__)

#: The display hold's entry in :mod:`kiro_crew.pre_exec_stops`.
DISPLAY_HOLD_PRE_EXEC_NAME = "Computer Use display hold"
#: The private desktop's module, looked up in ``sys.modules`` and never imported here.
PRIVATE_DESKTOP_MODULE = "kiro_crew.computer_use.private_desktop"
#: The private desktop's entry in :mod:`kiro_crew.pre_exec_stops`.
PRIVATE_DESKTOP_PRE_EXEC_NAME = "Computer Use private desktop"
#: The config paths whose change reads the private desktop's running predicate again.
SANDBOX_CONFIG_PATHS = ("agent.sandbox", "agent.sandbox_allow_unsandboxed_exec")
#: The name of that live config subscription.
SANDBOX_SUBSCRIPTION = "private-desktop-sandbox"

_gateway = False


def in_gateway() -> bool:
    """Whether this process is a gateway past its startup and not yet stopping.

    Only then may the private desktop's owner start its thread.
    """
    return _gateway


def _set_gateway(value: bool) -> None:
    global _gateway
    _gateway = value


def _private_desktop(name: str, *args: Any, **kwargs: Any) -> None:
    """Call *name* of the private desktop's module when it was loaded; nothing otherwise.

    An owner exists only in a process that loaded the module, so one not loaded has
    nothing to stop or read again.
    """
    function = getattr(sys.modules.get(PRIVATE_DESKTOP_MODULE), name, None)
    if function is not None:
        function(*args, **kwargs)


def _on_keystone_save(_state: dict) -> None:
    _private_desktop("on_keystone_save")


def _on_sandbox_change(_change: Any) -> None:
    _private_desktop("on_sandbox_change")


async def _stop_private_desktop(*, forget: bool = False) -> None:
    """End this gateway's claim on the private desktop and stop it, if one was made."""
    _set_gateway(False)
    await asyncio.to_thread(_private_desktop, "shutdown_shared", forget=forget)


def _register_private_desktop(app: Any) -> None:
    from kiro_crew.computer_use import enable_state
    from kiro_crew.config import live
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    holder: dict[str, Callable[[], None]] = {}

    async def _startup(_app: Any) -> None:
        _set_gateway(True)
        holder["pre_exec"] = register_pre_exec_stop(
            PRIVATE_DESKTOP_PRE_EXEC_NAME, _stop_private_desktop
        )
        holder["saved"] = enable_state.add_save_listener(_on_keystone_save)
        holder["sandbox"] = live.subscribe(
            *SANDBOX_CONFIG_PATHS, callback=_on_sandbox_change, name=SANDBOX_SUBSCRIPTION
        ).cancel

    async def _cleanup(_app: Any) -> None:
        for key in ("pre_exec", "saved", "sandbox"):
            unregister = holder.pop(key, None)
            if unregister is not None:
                unregister()
        await _stop_private_desktop(forget=True)

    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)


async def _release_display_hold() -> None:
    from kiro_crew.computer_use import display_awake

    try:
        await asyncio.to_thread(display_awake.stop_shared)
    except Exception:  # noqa: BLE001 - a release that fails must not block shutdown
        logger.debug("computer-use display-awake stop failed", exc_info=True)


def _register_display_hold(app: Any) -> None:
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    holder: dict[str, Callable[[], None]] = {}

    async def _startup(_app: Any) -> None:
        holder["pre_exec"] = register_pre_exec_stop(
            DISPLAY_HOLD_PRE_EXEC_NAME, _release_display_hold
        )

    async def _cleanup(_app: Any) -> None:
        unregister = holder.pop("pre_exec", None)
        if unregister is not None:
            unregister()
        await _release_display_hold()

    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)


def register(app: Any) -> None:
    """Register every Computer Use startup, cleanup and pre-restart hook on *app*."""
    _register_display_hold(app)
    if backend_mod.platform_id_for_current_os() == PLATFORM_LINUX:
        _register_private_desktop(app)
