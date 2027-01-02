"""Whether a Kiro profile's organization turned off sign-in with a code.

A company sign-in made with a code is kept off such a profile here: before the only
profile is taken, before a choice is offered, and when the stored sign-in's profile is
changed. A browser sign-in is never filtered.

Two settings can say it. The profile's own effective setting, read per profile from the
control plane that listed it, wins when it is set. When it is missing or cannot
be read, the mark the profile list carried (``KiroProfile.code_sign_in_off``) stands.
"""

from __future__ import annotations

import asyncio
import json
import logging

import aiohttp

from kiro_crew.auth.login import control_plane
from kiro_crew.auth.store import KasToken
from kiro_crew.dashboard.upstream_read import read_capped_response
from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

#: ``KasToken.extra`` key of a company sign-in made with a code. A renewal keeps it.
#: Absent on a browser sign-in, and on one stored before the mark existed.
CODE_SIGN_IN_EXTRA_KEY = "signed_in_with_code"
#: The code every surface gets when no profile is left; each says it in its own words.
CODE_SIGN_IN_OFF_CODE = "device_code_sign_in_off"
#: The gateway's own words for a profile change, which the dashboard translates.
CODE_SIGN_IN_OFF_CHANGE_TEXT = (
    "You can't change your Kiro profile because your organization turned off sign-in with a "
    "code. Ask your admin to turn it on."
)

_SETTING = "device_code_sign_in.enabled"
# One read may hold the approved sign-in this long; the list's mark then stands.
READ_TIMEOUT_SECS = 10.0
# The policy fetch's own cap for this answer; a longer one counts as unreadable.
_MAX_ANSWER_BYTES = 2 * 1024 * 1024


async def usable_profiles(
    token: KasToken,
    listing: control_plane.ProfileListing,
    *,
    session: aiohttp.ClientSession,
) -> list[control_plane.KiroProfile]:
    """Listed profiles without those *token* may not use because it was made with a code.

    All of them for any other sign-in. Never raises.
    """
    profiles = listing.profiles
    if token.extra.get(CODE_SIGN_IN_EXTRA_KEY) is not True:
        return profiles
    settings = await asyncio.gather(
        *(_setting(token, p.arn, session, listing.viewer_cps_url) for p in profiles)
    )
    kept = [
        profile
        for profile, enabled in zip(profiles, settings)
        if (not profile.code_sign_in_off if enabled is None else enabled)
    ]
    if len(kept) < len(profiles):
        logger.info(
            "%d of %d Kiro profiles turned off sign-in with a code",
            len(profiles) - len(kept),
            len(profiles),
        )
    return kept


async def _setting(
    token: KasToken, arn: str, session: aiohttp.ClientSession, viewer_cps_url: str
) -> bool | None:
    """The effective setting of the profile *arn*, or ``None`` when unset or unreadable."""
    try:
        return await asyncio.wait_for(
            _read_setting(token, arn, session, viewer_cps_url), READ_TIMEOUT_SECS
        )
    except Exception as err:  # noqa: BLE001 - unreadable, whatever failed: the list's mark stands
        # Type only: the message can carry the answer or the resolver's text.
        logger.warning("could not read a profile's sign-in setting (%s)", type(err).__name__)
        return None


async def _read_setting(
    token: KasToken, arn: str, session: aiohttp.ClientSession, viewer_cps_url: str
) -> bool | None:
    url = viewer_cps_url or control_plane.control_plane_url(control_plane.profile_region(arn))
    body, headers = control_plane.effective_settings_call(
        token.access_token,
        arn,
        token_type="EXTERNAL_IDP" if token.identity == "external_idp" else "",
    )
    proxy = await asyncio.to_thread(resolve_proxy, url)
    async with session.post(
        url,
        json=body,
        headers=headers,
        proxy=proxy,
        allow_redirects=False,
    ) as resp:
        if resp.status != 200:
            logger.warning("a profile's sign-in setting answered HTTP %s", resp.status)
            return None
        raw = await read_capped_response(resp, _MAX_ANSWER_BYTES)
    if len(raw) > _MAX_ANSWER_BYTES:
        raise ValueError("answer too long")
    return await asyncio.to_thread(_enabled, raw)


def _enabled(raw: bytes) -> bool | None:
    """The setting in an effective-settings answer, or ``None`` when it is not set there."""
    # Imported here: the policy modules load the platform package.
    from kiro_crew.platform.enterprise_policy_fetch import parse_envelope

    for entry in parse_envelope(raw)[3]:
        if entry.get("key") == _SETTING:
            value = json.loads(entry["value"])
            return value if isinstance(value, bool) else None
    return None
