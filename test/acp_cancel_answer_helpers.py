"""A fake runtime's answer to ``session/cancel``, as kiro-cli and KAS give it.

A dedicated ``*_helpers.py`` imported by bare name, per the repo convention: no
``test_*`` module imports another. The engine closes the open ``session/prompt``
with ``stopReason: cancelled`` when it gets a cancel, and a tool stall waits for
that answer before it ends the turn on the tool stall.
"""

from __future__ import annotations

import inspect
from typing import Any

from kiro_crew.acp.types import JsonRpcMessage


def answer_cancels(rt: Any, queue: Any, req_id: int) -> None:
    """Make *rt*'s ``send_notification`` mock answer each cancel on *queue*.

    What the mock did before (its ``side_effect``) still runs first, so a test
    that records the cancel or makes it fail keeps doing so; a failed cancel
    reaches no engine and is not answered.
    """
    mock = rt.send_notification
    prior = mock.side_effect
    if getattr(prior, "answers_cancels", False):
        return

    async def _send(method: str, *args: Any, **kwargs: Any) -> None:
        if isinstance(prior, BaseException) or (
            isinstance(prior, type) and issubclass(prior, BaseException)
        ):
            raise prior
        if prior is not None:
            result = prior(method, *args, **kwargs)
            if inspect.isawaitable(result):
                await result
        if method == "session/cancel":
            queue.put_nowait(JsonRpcMessage(id=req_id, result={"stopReason": "cancelled"}))

    _send.answers_cancels = True  # type: ignore[attr-defined]
    mock.side_effect = _send
