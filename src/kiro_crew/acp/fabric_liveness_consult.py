"""The offloaded consult with the runtime fabric on: reruns after a shared walk.

Loaded only with the runtime fabric on, from :func:`kiro_crew.acp.liveness.consult_offloaded`.
Main's guard runs one consult on one worker. Here a consult that finds the shared
walk it needs (:mod:`kiro_crew.acp.fabric_liveness_proc`) running on another thread
raises :class:`~kiro_crew.acp.fabric_liveness_proc.WalkInFlight` instead of holding
its worker; the walk's end is awaited on the loop and the consult runs again.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Executor
from typing import Any, Callable

from kiro_crew.acp import liveness
from kiro_crew.acp.fabric_liveness_proc import WalkInFlight, after_walk_since
from kiro_crew.acp.liveness import VERDICT_UNKNOWN


async def _rerun_after_walks(
    loop: asyncio.AbstractEventLoop,
    first: asyncio.Future[tuple[str, str]],
    executor_factory: Callable[[], Executor],
    call: Callable[..., tuple[str, str]],
    args: tuple[Any, ...],
) -> tuple[str, str]:
    """The consult's verdict. While a shared walk it needs runs on another thread,
    wait for that walk here on the event loop, holding no worker, then run it again.

    A walk that started after the consult's ``newer_than`` (``joinable``) answers the
    rerun with its own sample, whatever its age (``fabric_liveness_proc.after_walk_since``),
    so a subtree is walked once however many consults asked for it. One that started
    too early is only waited for: the rerun then starts or joins a newer walk. So a
    consult defers at most twice while its ``newer_than`` is before it first ran
    (once on a too-early walk, once on the next walk, which started after that one
    ended, so after the consult first ran); see ``acp-client.md`` for the bound
    otherwise.
    """
    current = first
    while True:
        try:
            return await current
        except WalkInFlight as exc:
            waited = exc.done if exc.joinable else None
            too_early = None if exc.joinable else exc.done
            ended: asyncio.Future[None] = loop.create_future()

            def _set(ended: asyncio.Future[None] = ended) -> None:
                if not ended.done():
                    ended.set_result(None)

            def _wake() -> None:
                try:
                    loop.call_soon_threadsafe(_set)
                except RuntimeError:  # the loop closed; nobody awaits any more
                    pass

            exc.done.add_callback(_wake)
            await ended
        current = loop.run_in_executor(
            executor_factory(), after_walk_since, waited, too_early, call, *args
        )


async def consult_on_liveness_pool(
    holder: liveness.ConsultFutureHolder,
    call: Callable[..., tuple[str, str]],
    args: tuple[Any, ...],
    *,
    log_label: str = "liveness consult",
) -> tuple[str, str]:
    """``liveness.consult_offloaded``'s on branch: every consult on the consults' own
    pool (``executors_fabric.liveness_executor``, read at call time), whichever caller asks."""
    from kiro_crew.executors_fabric import liveness_executor  # noqa: PLC0415

    return await consult_offloaded_on(
        holder, call, args, executor_factory=liveness_executor, log_label=log_label
    )


async def consult_offloaded_on(
    holder: liveness.ConsultFutureHolder,
    call: Callable[..., tuple[str, str]],
    args: tuple[Any, ...],
    *,
    executor_factory: Callable[[], Executor],
    log_label: str = "liveness consult",
) -> tuple[str, str]:
    """:func:`kiro_crew.acp.liveness.consult_offloaded` with the fabric on.

    The same guard (one outstanding consult per holder, submission inside it,
    exception retrieval at submission, any failure UNKNOWN), and the tracked future
    is the whole consult, including the reruns of :func:`_rerun_after_walks`.
    """
    prior = holder._consult_future
    if prior is not None:
        if not prior.done():
            return VERDICT_UNKNOWN, "prior consult still in flight"
        liveness._consume_future_exception(prior)

    try:
        loop = asyncio.get_running_loop()
        first = loop.run_in_executor(executor_factory(), call, *args)
        future = asyncio.ensure_future(
            _rerun_after_walks(loop, first, executor_factory, call, args)
        )
        future.add_done_callback(liveness._consume_future_exception)
        holder._consult_future = future
        return await asyncio.wait_for(
            asyncio.shield(future), timeout=liveness.OFFLOADED_CONSULT_TIMEOUT_SECS
        )
    except Exception:
        liveness.logger.debug("%s failed/timed out", log_label, exc_info=True)
        return VERDICT_UNKNOWN, "oracle offload error"
