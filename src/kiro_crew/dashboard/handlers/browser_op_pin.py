"""Pin one browser op to the browser whose mapped host names its gate judged.

The browser maps some listed host names to loopback itself
(``HarnessSupervisor.loopback_names``), so a URL check is only true for the browser
that was up when it ran. ``browser_ops.build_context`` gets both halves from here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness.supervisor import BrowserRestarted


def pin_to_judged_browser(
    supervisor: Any, call: Callable[..., Awaitable[Any]]
) -> tuple[Callable[[], frozenset[str]], Callable[..., Awaitable[Any]]]:
    """Return ``(names, helper)`` for one op.

    ``names()`` answers the running browser's mapped names and records that browser
    the first time. It is read at the check, not at bind time: the op may wait on
    its chat window's lock while the browser restarts onto another set. ``helper`` sends every
    later call to that same browser, so a restart between the check and the request
    refuses the op (:class:`BrowserRestarted`) instead of sending it.
    """
    judged: list[Any] = []

    def names() -> frozenset[str]:
        binding = getattr(supervisor, "loopback_binding", None)
        if callable(binding):
            relay, mapped = binding()
            if relay is None:
                # The op's bind brought the browser up; none now means it stopped
                # since, and the next one may map names this check never saw.
                raise BrowserRestarted("the browser stopped during the op; its gate is stale")
        else:
            relay, mapped = None, getattr(supervisor, "loopback_names", frozenset())
        if not judged:
            judged.append(relay)
        elif judged[0] is not relay:
            raise BrowserRestarted("the browser restarted during the op; its gate is stale")
        return mapped

    async def helper(name: str, **kwargs: Any) -> Any:
        if judged and judged[0] is not None:
            kwargs.setdefault("relay", judged[0])
        return await call(name, **kwargs)

    return names, helper


def other_contexts(hub: Any, supervisor: Any, session_key: str) -> list[str]:
    """Every per-chat browser context on the browser *session_key*'s op runs on, except its own.

    Read from the relay the op's bind pinned (``LiveHub.bound_relay``), else the live
    one; none when no browser is up. ``browser_ops.build_context`` hands it to the
    ``cdp`` op, which refuses a command that names one (``OpContext.other_contexts``).
    """
    relay = hub.bound_relay(session_key) or getattr(supervisor, "relay", None)
    if relay is None:
        return []
    own = relay.session_context(session_key)
    return [c for c in relay.session_context_ids() if c != own]
