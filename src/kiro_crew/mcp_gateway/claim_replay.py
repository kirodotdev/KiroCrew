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

from kiro_crew.mcp_gateway import claim

logger = logging.getLogger(__name__)

RETRY_FIRST_SECS = 0.5
RETRY_MAX_SECS = 5.0
GIVE_UP_SECS = 60.0


def _to_name(now: dict, seen: dict, failed: set[str]) -> set[str]:
    """Tokens the next pass names: the failures, and every session new or re-keyed since."""
    return failed | {token for token, frame in now.items() if seen.get(token) is not frame}


async def until_delivered(socket_path: str) -> None:
    loop = asyncio.get_running_loop()
    give_up_at = loop.time() + GIVE_UP_SECS
    delay = RETRY_FIRST_SECS
    # What each pass named, and the tokens it failed to deliver. A session that
    # appears or re-keys while the daemon still refuses has sent its own frame
    # into the same refusal, so the next pass names it with the failures.
    claims_seen: dict = {}
    bindings_seen: dict = {}
    claims_failed: set[str] = set()
    bindings_failed: set[str] = set()
    first = True
    claims_sent = bindings_sent = 0
    while True:
        claims_now = claim.remembered_claims()
        claims_named = None if first else _to_name(claims_now, claims_seen, claims_failed)
        claims_seen, claims_failed = claims_now, set()
        # Claims first, as a turn's own re-push sends them: a stub that
        # reconnects is refused until a claim names its token.
        claims_sent += await claim.replay_claims(
            socket_path, tokens=claims_named, failed=claims_failed
        )
        bindings_now = claim.remembered_bindings()
        bindings_named = None if first else _to_name(bindings_now, bindings_seen, bindings_failed)
        bindings_seen, bindings_failed = bindings_now, set()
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
        remaining = give_up_at - loop.time()
        if remaining <= 0:
            logger.warning(
                "mcp-gateway: gave up replaying to %s after %.0fs: %d claims and "
                "%d agent bindings not delivered; each session sends its own on its next turn",
                socket_path,
                GIVE_UP_SECS,
                len(claims_failed),
                len(bindings_failed),
            )
            return
        # The last wait ends at the deadline, so the window gets a final pass.
        await asyncio.sleep(min(delay, remaining))
        delay = min(delay * 2, RETRY_MAX_SECS)
