"""Privileged-intent grant probe for the Discord application.

The privileged Gateway intents (Message Content, Server Members, Presence) are
toggled in the Developer Portal, not in Kiro Crew's config. With Message Content
off, thread messages arrive empty (or the Gateway closes with 4014) and nothing
errors, so the probe reads the app's flags from ``GET /oauth2/applications/@me``.

Each intent has two flag bits: unlimited (app verified for 100+ servers) and
limited (unverified). Either means ON, so a grant decodes to a tri-state
(:data:`INTENT_ENABLED` / :data:`INTENT_LIMITED` / :data:`INTENT_DISABLED`);
reading the unlimited bit alone would report every small install as off.

Like :mod:`kiro_crew.slack.scope_probe`, it is read-only (one GET) and never
fatal: every failure returns :data:`INTENT_UNKNOWN` with a reason, because its
callers are ``kirocrew doctor`` and the Discord settings page
(``GET /api/discord/intents``). It owns its own :class:`aiohttp.ClientSession` on
the caller's loop and never borrows the live ``DiscordClient`` session.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, replace

import aiohttp

from kiro_crew.http_proxy import proxy_for_url

logger = logging.getLogger(__name__)

#: The app's own install record. Authenticated with the bot token; returns the
#: application object, whose ``flags`` field carries the intent grants.
APPLICATION_URL = "https://discord.com/api/v10/oauth2/applications/@me"

#: Bounded so a wedged connection cannot stall the doctor run.
PROBE_TIMEOUT_SECS = 8.0

# Tri-state values. "limited" is a GRANTED state: the intent is on and capped
# at 100 servers until the app is verified.
INTENT_ENABLED = "enabled"
INTENT_LIMITED = "limited"
INTENT_DISABLED = "disabled"
INTENT_UNKNOWN = "unknown"

#: The states in which Discord actually delivers the intent's data.
GRANTED_STATES = frozenset({INTENT_ENABLED, INTENT_LIMITED})

# Discord application flag bits, unlimited/limited per intent. The pairing is
# per intent, not positional: Presence owns the low pair, Server Members the
# middle one, and Message Content the high one, with unrelated flags (16, 17)
# sitting between the last two.
FLAG_GATEWAY_PRESENCE = 1 << 12
FLAG_GATEWAY_PRESENCE_LIMITED = 1 << 13
FLAG_GATEWAY_GUILD_MEMBERS = 1 << 14
FLAG_GATEWAY_GUILD_MEMBERS_LIMITED = 1 << 15
FLAG_GATEWAY_MESSAGE_CONTENT = 1 << 18
FLAG_GATEWAY_MESSAGE_CONTENT_LIMITED = 1 << 19

# An application id is a snowflake (digits only). It is remote input that ends
# up in a printed install URL, so anything else is dropped rather than shown.
_SNOWFLAKE_RE = re.compile(r"^[0-9]{15,25}$")


@dataclass(frozen=True)
class IntentGrants:
    """What Discord says the app's privileged intents are set to.

    Defaults are :data:`INTENT_UNKNOWN` so a failure path constructs a valid,
    honest result with no per-field bookkeeping, and ``known`` is False for it.
    ``error`` is a short reason (an exception type name or a status code), never
    a token and never a response body.
    """

    message_content: str = INTENT_UNKNOWN
    server_members: str = INTENT_UNKNOWN
    presence: str = INTENT_UNKNOWN
    application_id: str = ""
    error: str = ""

    @property
    def known(self) -> bool:
        """True when the probe decoded a real grant set."""
        return self.message_content != INTENT_UNKNOWN


def _tri_state(flags: int, unlimited: int, limited: int) -> str:
    """Decode one intent's bit pair. Either bit set means the toggle is on."""
    if flags & unlimited:
        return INTENT_ENABLED
    if flags & limited:
        return INTENT_LIMITED
    return INTENT_DISABLED


def decode_intent_flags(flags: object) -> IntentGrants:
    """Decode an application ``flags`` bitfield into the three tri-states.

    Anything that is not a non-negative integer (a missing key, a string, a
    bool, a float) decodes to all-unknown with a reason: a malformed bitfield
    must not be read as "every intent is off", which would tell the operator
    to enable a switch that may already be on.
    """
    if isinstance(flags, bool) or not isinstance(flags, int) or flags < 0:
        return IntentGrants(error="malformed intent flags")
    return IntentGrants(
        message_content=_tri_state(
            flags, FLAG_GATEWAY_MESSAGE_CONTENT, FLAG_GATEWAY_MESSAGE_CONTENT_LIMITED
        ),
        server_members=_tri_state(
            flags, FLAG_GATEWAY_GUILD_MEMBERS, FLAG_GATEWAY_GUILD_MEMBERS_LIMITED
        ),
        presence=_tri_state(flags, FLAG_GATEWAY_PRESENCE, FLAG_GATEWAY_PRESENCE_LIMITED),
    )


async def probe_intent_grants(token: str, *, timeout: float = PROBE_TIMEOUT_SECS) -> IntentGrants:
    """Read the app's privileged-intent grants from Discord. Never raises.

    Returns an :class:`IntentGrants` whose fields are :data:`INTENT_UNKNOWN`
    and whose ``error`` names the reason whenever the answer cannot be
    obtained. ``error`` carries only an exception type name or a status code:
    a response body can echo request material, and this call is authenticated
    with a bot token.
    """
    if not token:
        return IntentGrants(error="no bot token")
    try:
        # The bot's own proxy rule, so a host that reaches Discord only through
        # HTTPS_PROXY gets the same answer here as the running bot. Imported here:
        # the client module is heavy and only this call needs it.
        from kiro_crew.discord.client import _resolve_proxy

        # Reading the OS proxy settings blocks, so it runs off the loop.
        proxy = proxy_for_url(await asyncio.to_thread(_resolve_proxy), APPLICATION_URL)
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.get(
                APPLICATION_URL,
                headers={"Authorization": f"Bot {token}"},
                proxy=proxy,
            ) as resp:
                status = resp.status
                if status == 401:
                    return IntentGrants(error="Discord rejected the bot token (401)")
                if not 200 <= status < 300:
                    return IntentGrants(error=f"HTTP {status}")
                data = await resp.json(content_type=None)
    except Exception as exc:  # noqa: BLE001 - a diagnostic must always answer
        logger.debug("Discord intent probe failed: %s", type(exc).__name__)
        return IntentGrants(error=type(exc).__name__)
    if not isinstance(data, dict):
        return IntentGrants(error="unexpected response body")
    app_id = str(data.get("id", "") or "")
    return replace(
        decode_intent_flags(data.get("flags")),
        application_id=app_id if _SNOWFLAKE_RE.match(app_id) else "",
    )


#: How long :func:`cached_intent_grants` reuses an answer for the same token.
CACHE_TTL_SECS = 10.0

# One entry, keyed by a digest of the token so no token is held here. Reset per
# test by ``test/conftest_resets_discord.py::_forget_discord_intent_answers``.
_cache: dict[str, tuple[float, IntentGrants]] = {}

#: The cache's clock, a module name so a test can move it without touching ``time``.
_now = time.monotonic


async def cached_intent_grants(token: str) -> IntentGrants:
    """:func:`probe_intent_grants`, reusing an answer under :data:`CACHE_TTL_SECS` old.

    For the Settings page, which checks again each time its tab regains focus: a
    run of reads costs Discord one call, so a busy page cannot add up to Discord's
    invalid-request limit on a rejected token. Short, so turning the switch on in
    the Developer Portal shows by the time the user is back on the page.
    """
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    hit = _cache.get(key)
    if hit is not None and _now() - hit[0] < CACHE_TTL_SECS:
        return hit[1]
    grants = await probe_intent_grants(token)
    _cache.clear()  # one bot per gateway: keep only the newest answer
    _cache[key] = (_now(), grants)
    return grants
