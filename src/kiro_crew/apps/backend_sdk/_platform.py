"""The platform context the SDK's spawn, scrub and audit names run under (level 21).

Those names reach the gateway's sandbox chokepoint and its redaction, which read the
process's platform context: the edition's sandbox dirs, its credential patterns and
its governance ceiling. The gateway and an in-process app run with a booted context.
A spawned backend runs no boot, and on a profile other than standalone nothing would
answer there: each name would raise ``PlatformCompositionError`` in place of the
control. So the names resolve one here first, through
``platform.bootstrap.resolve_context_unbooted``: composed and checked by boot's own
steps, with none of boot's registrations, and with only the edition's policy slots
installed over the public defaults, so no edition credential provider reaches the
app's process. That context is composed again on the first call after one of the
policy's files changed, so a changed ceiling binds without a restart. This module is
not exported; there is no name for an app to call.
"""

from __future__ import annotations

import asyncio


def ensure_context() -> None:
    """Resolve the process's platform context, composing it if none is installed.

    Raises ``PlatformCompositionError`` where boot would refuse the first composition,
    so the calling name refuses before anything runs; a later rebuild that fails keeps
    the context in force. Blocking on its first call in an
    unbooted process and on the first call after a policy file changed:
    :func:`ensure_context_off_loop` is the event-loop form.
    """
    # Bound at call time: the composition root loads the edition's defaults, which a
    # spawned backend asking for a path check never needs.
    from kiro_crew.platform import bootstrap

    bootstrap.resolve_context_unbooted()


async def ensure_context_off_loop() -> None:
    """:func:`ensure_context` on a worker thread, for the SDK's async names."""
    await asyncio.to_thread(ensure_context)
