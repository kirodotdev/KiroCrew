"""Whether the Kiro profile a refused chat used is gone, asked of the control plane once.

Kiro refuses a chat on a deleted profile with the words it uses for any other refusal. The
sign-in's own profile list tells them apart: the profile in use is not in it.

Import it only when it is needed: ``kiro_crew.auth`` pulls the ``cryptography`` wheel.
"""

from __future__ import annotations

import asyncio
import logging

import aiohttp

from kiro_crew.acp.kas_host_auth import token_digest
from kiro_crew.auth.login import control_plane
from kiro_crew.auth.login.endpoints import BUILDER_ID_REGION
from kiro_crew.auth.refresh import HTTP_TIMEOUT
from kiro_crew.auth.store import KasToken, TokenStore

logger = logging.getLogger(__name__)

#: How long the turn's error may wait for the list.
CHECK_TIMEOUT_SECS = 10.0


async def profile_gone(store: TokenStore, served_digest: str | None) -> bool:
    """Whether the profile of the sign-in in *store* is proven gone.

    Asked only for a sign-in whose profile can be changed and whose stored token is the one
    the engine was served (*served_digest*). A list that failed, missed a host or is empty
    proves nothing. Never raises, and stores nothing.
    """
    from kiro_crew.auth.service import _profile_changeable, _relay_viewer_cps_url

    def _read() -> KasToken | None:
        token = store.resolve()
        return token if _profile_changeable(token) else None

    try:
        token = await asyncio.to_thread(_read)
        if token is None or not token.profile_arn:
            return False
        if served_digest != token_digest(token.access_token):
            return False
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            listing = await asyncio.wait_for(
                control_plane.list_available_profiles(
                    token.access_token,
                    region=token.region or BUILDER_ID_REGION,
                    session=session,
                    viewer_cps_url=await _relay_viewer_cps_url(),
                    token_type="EXTERNAL_IDP" if token.identity == "external_idp" else "",
                ),
                CHECK_TIMEOUT_SECS,
            )
    except Exception as exc:  # noqa: BLE001 - no proof keeps the turn's own error
        # Type only: a transport error can carry the resolver's text.
        logger.info("could not check the Kiro profile of a refused chat (%s)", type(exc).__name__)
        return False
    arns = {profile.arn for profile in listing.profiles}
    return bool(arns) and not listing.incomplete and token.profile_arn not in arns
