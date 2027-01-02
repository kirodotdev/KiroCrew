"""The apps a fast desktop run may find named in a request: the open ones and the installed."""

from __future__ import annotations

import asyncio
import time
from typing import Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use import dispatch_pool, enable_state, policy, service
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import AppRef

#: How long a list that was made ahead still serves. An app that closed meanwhile is found gone by
#: the call that is for it, and one that was opened stands on the list as an installed one.
LIST_SECS = 30.0


def known(listed: "Sequence[AppRef]" = ()) -> "tuple[AppName, ...]":
    """BLOCKING. Open apps first, then installed ones that are not open. *listed*: the open ones,
    where they were listed just now.

    Empty while Computer Use is off, without a desktop session, or when the windows cannot
    be listed. An app the target policy refuses is left out.
    """
    state = enable_state.load_state()
    svc = service.get_shared_service()
    if not enable_state.is_enabled(state) or svc.session_refusal() is not None:
        return ()
    cfg = enable_state.load_policy_config(state)
    verify = svc.anchor_verifier()
    out = [
        AppName(ref.name, ref.bundle_id, running=True, pid=ref.pid)
        for ref in listed or svc.list_apps()
        if ref.name and policy.check_app(ref, cfg, verify_anchor=verify) is None
    ]
    open_names = {app.name.casefold() for app in out}
    out += [AppName(name) for name in _installed() if name.casefold() not in open_names]
    return tuple(out)


class Listing:
    """:func:`known`, asked as the panel opens: it can take a second, which no request has to
    wait for then. Used on the event loop only."""

    def __init__(self) -> None:
        self._asked: "asyncio.Future[tuple[AppName, ...]] | None" = None
        self._at = 0.0

    def begin(self, listed: "Sequence[AppRef]" = ()) -> None:
        """List the apps now, or from *listed* (:func:`known`). One list is made at a time."""
        if self._asked is not None and not self._asked.done():
            return
        self._at = time.monotonic()
        self._asked = asyncio.ensure_future(
            dispatch_pool.run_dispatch(lambda: known(listed), tuple)
        )

    async def get(self) -> "tuple[AppName, ...]":
        """The list: the kept one, or where that is old or empty one made now."""
        kept = self._asked
        empty = kept is None or kept.done() and (bool(kept.exception()) or not kept.result())
        if empty or time.monotonic() - self._at > LIST_SECS:
            self.begin()
        assert self._asked is not None
        return await asyncio.shield(self._asked)

    async def take(self) -> "tuple[AppName, ...]":
        """The list for one request. That one may open an app, so the next has its own."""
        found = await self.get()
        self._asked = None
        return found


def _installed() -> "tuple[str, ...]":
    if not platform_compat.IS_MACOS:
        return ()
    from kiro_crew.computer_use import launch_macos

    return tuple(app.name for app in launch_macos.installed_apps())


__all__ = ["LIST_SECS", "Listing", "known"]
