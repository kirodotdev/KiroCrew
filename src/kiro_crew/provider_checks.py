"""Shared parts of asking an edition's provider whether it can run now.

An edition registers providers on its platform context (speech providers, decision
models), and each one answers a ``check()`` that core calls from a settings read.
Core treats every such answer the same way: the call is bounded, whatever comes
back is coerced to a well-formed value, text is one bounded line, and an action
survives only when it is a sign-in step with a label. ``kiro_crew.speech_providers``
and ``kiro_crew.decision_models`` both read these helpers, so the two seams cannot
drift apart on what a check may return.

Imports nothing beyond the platform contract, so both callers stay cheap to load.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from kiro_crew.platform.interfaces import PROVIDER_ACTION_LOGIN, ProviderAction


def one_line(value: object, limit: int = 200) -> Optional[str]:
    """*value* as a short one-line string, or ``None`` when it is not a usable one."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def coerce_action(action: object) -> Optional[ProviderAction]:
    """Keep an ``action`` only when it is a sign-in step with a label."""
    if action is None:
        return None
    kind = getattr(action, "kind", None)
    label = one_line(getattr(action, "label", None), 80)
    if kind != PROVIDER_ACTION_LOGIN or label is None:
        return None
    return ProviderAction(kind=PROVIDER_ACTION_LOGIN, label=label)


def let_go(task: "asyncio.Future[Any]") -> None:
    """Cancel *task* without waiting for it. What it still raises is taken and dropped: the
    loop would log it with its text, which may be what a person said."""
    task.add_done_callback(lambda late: late.cancelled() or late.exception())
    task.cancel()


async def bounded(
    make: "Callable[[], Any]", timeout: float, *, what: str = "the provider's call"
) -> Any:
    """Await ``make()`` on this loop for at most *timeout* seconds.

    The wait is ``asyncio.wait``, not ``wait_for``: on a timeout the provider's
    task is cancelled and the caller gets :class:`asyncio.TimeoutError` at once,
    even when the provider ignores or delays the cancellation. *what* names the
    call in the error raised when the provider cancels itself.
    """
    task: "asyncio.Future[Any]" = asyncio.ensure_future(make())
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
    except BaseException:
        let_go(task)
        raise
    if not done:
        let_go(task)
        raise asyncio.TimeoutError
    if task.cancelled():
        # The provider cancelled itself; the caller was not cancelled, so this is
        # a failure of the call, not a cancel to pass on.
        raise RuntimeError(f"{what} was cancelled")
    return task.result()
