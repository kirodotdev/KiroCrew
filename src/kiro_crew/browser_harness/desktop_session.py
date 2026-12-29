"""The Linux desktop a gateway started outside the login can still reach.

The installed system service inherits no login environment, so its own environment
names no display while the person sits at one. The user's systemd manager knows the
live session (``platform_compat._user_manager_desktop_session``); discovery, the
launch of a windowed Kiro's Chromium and the supervisor's reuse of a running browser
all read it here. Every call can spawn ``systemctl`` for up to 2 s: run them off the
event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.browser_harness import install
from kiro_crew.service.common import systemctl_user_env

if TYPE_CHECKING:
    from kiro_crew.browser_harness.supervisor import HarnessHandle, HarnessSupervisor

#: The display variables a Linux desktop session carries. Absent both, there is no
#: window to show a headed browser in.
_DISPLAY_ENVS: tuple[str, ...] = ("DISPLAY", "WAYLAND_DISPLAY")
#: What a client needs beside the display: where a Wayland socket name resolves, and
#: the session bus.
_RUNTIME_ENVS: tuple[str, ...] = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


_login_ignored: ContextVar[bool] = ContextVar("browser_login_ignored", default=False)


@contextlib.contextmanager
def login_ignored() -> Iterator[None]:
    """For the startup install and warm: no desktop session is found, here or in a task
    or thread started here, so a login cannot leave out the fallback Chromium, nor open a
    window or Chrome's Allow sheet."""
    token = _login_ignored.set(True)
    try:
        yield
    finally:
        _login_ignored.reset(token)


def names_display(env: Mapping[str, str]) -> bool:
    return any(env.get(name, "").strip() for name in _DISPLAY_ENVS)


def _is_socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def live_display_names(env: Mapping[str, str]) -> dict[str, str]:
    """*env* without a local display name whose socket is gone, so a stale name is no display.

    The checks are ``platform_compat``'s, the ones that filter the user manager's session.
    A remote ``host:N`` name is kept unchecked. shortcut: a leftover socket file still
    counts, ``unix:N`` is read as remote and an abstract X socket is not tried; upgrade
    to a connect if one bites.
    """
    out = dict(env)
    x = env.get("DISPLAY", "").strip()
    number = platform_compat._x11_display_number(x)
    if number is not None and not platform_compat._x11_display_is_live(number):
        del out["DISPLAY"]
        out.pop("XAUTHORITY", None)  # the cookie of the login that has ended
    wayland = env.get("WAYLAND_DISPLAY", "").strip()
    if os.path.isabs(wayland):
        stale = not _is_socket(wayland)
    else:
        stale = platform_compat._is_wayland_socket_name(wayland) and (
            not platform_compat._wayland_display_is_live(wayland)
        )
    if stale:
        del out["WAYLAND_DISPLAY"]
    return out


def with_session(env: Mapping[str, str], recheck_absent: bool = False) -> dict[str, str]:
    """*env*, plus the live desktop session's variables when it names no display.

    Only variables *env* lacks or leaves empty are filled in. With no live session
    (a headless host, or any host but Linux) it is a plain copy. *recheck_absent* does
    not take a kept "no session" for an answer.
    """
    env = live_display_names(env)
    out = dict(env)
    if names_display(env) or _login_ignored.get():
        return out
    session = platform_compat._user_manager_desktop_session(recheck_absent=recheck_absent)
    if session:
        runtime = systemctl_user_env()
        session = {**{k: runtime[k] for k in _RUNTIME_ENVS if runtime.get(k)}, **session}
        out.update({k: v for k, v in session.items() if not env.get(k)})
    return out


async def launch_env(env: Mapping[str, str], windowed: bool) -> dict[str, str]:
    """What Kiro's Chromium is started with: a window needs the session's display."""
    return await asyncio.to_thread(with_session, env) if windowed else dict(env)


async def outgrown(sup: HarnessSupervisor, handle: HarnessHandle | None) -> bool:
    """Whether *sup*'s unused headless browser predates the login that brought a desktop.

    A service starts at boot and warms headless Chromium before anyone signs in; kept,
    it would be the browser until the gateway restarts. A browser any chat window has a
    worker, tab or context in, or is making one in, is never outgrown, and neither is one
    whose gateway names a display itself.

    A chat keeps the browser it begins on, so a kept "no session" is asked again here,
    also with no *handle*: the start that follows then reads the new answer.
    """

    def in_use(handle: HarnessHandle) -> bool:
        relay = handle.relay
        held = handle.workers or relay.agent_targets() or relay.session_context_ids()
        # A call takes its owner lock as ``ensure()`` hands it the browser, never before:
        # the request asking now is not counted, one still starting its worker is.
        return bool(held or sup._owner_locks) or relay.opening()

    if handle and (not handle.choice.headless or in_use(handle)):
        return False

    def windowed_now() -> bool:
        env = sup._env()
        # The stat of a named socket can block, so it runs here, off the event loop.
        if names_display(live_display_names(env)):
            return False
        if not names_display(with_session(env, recheck_absent=True)) or handle is None:
            return False
        choice = sup._choose(install.install_state(sup.home))
        return choice is not None and not choice.headless

    # ``in_use`` again after the await: a chat can have begun to use the browser during it.
    return await asyncio.to_thread(windowed_now) and handle is not None and not in_use(handle)
