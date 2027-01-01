"""Send every remembered claim and agent binding to a daemon, retrying what it refuses.

A daemon that has bound its socket can still refuse or reset frames for a while.
``GatewayManager._replay_bindings_when_ready`` (scheduled by ``_spawn_once``, the
one replay path) calls :func:`until_delivered` once the socket is up. The first
pass names every remembered session; each later pass names the tokens the one
before could not deliver plus the sessions that appeared since, read from the
caches as it sends, so a session that ended meanwhile is not named again. Passes
are spaced by a doubling backoff and end ``GIVE_UP_SECS`` after the first. One
INFO line records the delivery and one WARNING the give-up; a session still
missing its frame then sends its own on its next turn.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from kiro_crew.mcp_gateway import claim

logger = logging.getLogger(__name__)

RETRY_FIRST_SECS = 0.5
RETRY_MAX_SECS = 5.0
GIVE_UP_SECS = 60.0


async def until_delivered(socket_path: str) -> None:
    loop = asyncio.get_running_loop()
    give_up_at = loop.time() + GIVE_UP_SECS
    delay = RETRY_FIRST_SECS
    # Tokens a pass has named, and the ones it failed to deliver. A session that
    # appears while the daemon still refuses has sent its own frame into the same
    # refusal, so the next pass names it along with the failures.
    claims_seen: set[str] = set()
    bindings_seen: set[str] = set()
    claims_failed: set[str] = set()
    bindings_failed: set[str] = set()
    first = True
    claims_sent = bindings_sent = 0
    while True:
        claims_now = claim.remembered_claim_tokens()
        claims_named = None if first else claims_failed | (claims_now - claims_seen)
        claims_seen = claims_now
        claims_failed = set()
        # Claims first, as a turn's own re-push sends them: a stub that
        # reconnects is refused until a claim names its token.
        claims_sent += await claim.replay_claims(
            socket_path, tokens=claims_named, failed=claims_failed
        )
        bindings_now = claim.remembered_binding_tokens()
        bindings_named = None if first else bindings_failed | (bindings_now - bindings_seen)
        bindings_seen = bindings_now
        bindings_failed = set()
        bindings_sent += await claim.replay_agent_bindings(
            socket_path, tokens=bindings_named, failed=bindings_failed
        )
        first = False
        if not claims_failed and not bindings_failed:
            logger.info(
                "mcp-gateway: replayed %d claims and %d agent bindings to %s",
                claims_sent,
                bindings_sent,
                socket_path,
            )
            return
        if loop.time() + delay > give_up_at:
            logger.warning(
                "mcp-gateway: gave up replaying to %s after %.0fs: %d claims and "
                "%d agent bindings not delivered; each session sends its own on its next turn",
                socket_path,
                GIVE_UP_SECS,
                len(claims_failed),
                len(bindings_failed),
            )
            return
        await asyncio.sleep(delay)
        delay = min(delay * 2, RETRY_MAX_SECS)
