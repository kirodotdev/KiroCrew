"""What a bounded call into one of the shared pools raises when its time runs out.

``kiro_crew.executors`` imports every name here and stays the import path.
"""

from __future__ import annotations

import asyncio


class CronQueueTimeout(asyncio.TimeoutError):
    """A cron job never got a worker slot before its queue budget ran out.

    Subclasses :class:`asyncio.TimeoutError` on purpose: a caller that has not
    been taught about the queue phase still lands in its existing timeout
    handling rather than raising something nothing catches.  Callers that DO
    distinguish the two must order ``except CronQueueTimeout`` first.
    """

    def __init__(self, waited: float) -> None:
        # Short waits get decimals: `:.0f` would show a 0.3s wait as "queued 0s",
        # which reads as "did not wait at all".
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        super().__init__(f"queued {shown}s, never ran")
        self.waited = waited


class CronGateTimeout(CronQueueTimeout):
    """A fire-time gate exhausted its own EXECUTION bound without a verdict.

    Subclasses :class:`CronQueueTimeout` deliberately.  The gate's two bounds
    mean the same thing to a caller -- no verdict was reached, so the run never
    got to its dispatch decision -- and the callers already translate
    ``CronQueueTimeout`` into the ``run_never_started`` retention marker.  Making
    this a subclass is what reaches that handler WITHOUT widening it to every
    :class:`asyncio.TimeoutError`, which would also swallow
    :class:`CronGateWorkTimeout` below and retain a job that did reach its
    decision.
    """

    def __init__(self, waited: float) -> None:
        shown = f"{waited:.2f}" if waited < 10 else f"{waited:.0f}"
        # Deliberately NOT the "queued ..., never ran" wording: this call DID get
        # a worker, so reporting it as queued would misdescribe the fault.
        Exception.__init__(self, f"ran {shown}s without a verdict")
        self.waited = waited


class CronGateWorkTimeout(asyncio.TimeoutError):
    """The gate's own work raised a timeout -- it reached its work and failed there.

    Still an :class:`asyncio.TimeoutError` so any caller that already handles
    timeouts is unaffected, but deliberately NOT a :class:`CronQueueTimeout`: the
    gate got a worker and ran, so this is a failed dispatch DECISION, not a run
    that never started.  Marking it never-started would retain a job whose gate
    did execute, which is the opposite error to the one
    :class:`CronGateTimeout` fixes.
    """


class EmbedAdmissionTimeout(asyncio.TimeoutError):
    """The memory-admission semaphore did not free a slot within a caller's deadline.

    Raised by :func:`acquire_embed_admission` and a bounded :func:`run_in_embed_pool`
    when a pre-prompt build a person is waiting on (the dashboard's, a chat channel's)
    could not enter the embed pool in time, so the caller can surface its message, a
    retryable reply, instead of waiting unbounded. Subclasses
    :class:`asyncio.TimeoutError` so a caller that only handles timeouts catches it.
    """
