"""The Kiro profiles an approved company or organization sign-in is offered.

The browser sign-ins read them in their listener task (:class:`ProfileListed`), so the tab
and the dashboard say the same; the device sign-in reads them in its poll.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import aiohttp

from kiro_crew.auth.login import control_plane, portal
from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_CODE
from kiro_crew.auth.store import KasToken
from kiro_crew.auth.whoami import recorded_start_url


def choice_answer(
    profiles: list[control_plane.KiroProfile], selected: str, hidden: int = 0
) -> dict[str, Any]:
    """The ``choose_profile`` poll answer: the profiles offered, token-free.

    *hidden* counts the listed ones left out because the sign-in was made with a code.
    """
    return {
        "status": "choose_profile",
        "profiles": [
            {"arn": p.arn, "name": p.profile_name, "region": _profile_region(p.arn)}
            for p in profiles
        ],
        "selected": selected,
        **({"hidden_profiles": hidden} if hidden else {}),
    }


def choice_expired() -> dict[str, Any]:
    """The poll answer when the pick's time ran out. Coded: a new code cannot help."""
    return {"status": "expired", "code": "profile_choice_expired"}


def _profile_region(arn: str) -> str:
    try:
        return control_plane.profile_region(arn)
    except control_plane.ControlPlaneError:
        return ""


def lookup_failure(err: control_plane.ControlPlaneError) -> dict[str, Any]:
    """The terminal poll answer of a Company SSO sign-in whose profiles Kiro did not list."""
    if isinstance(err, control_plane.ControlPlaneBlocked):
        return {"status": "error", "code": ORGANIZATION_BLOCKED_CODE}
    throttled = isinstance(err, control_plane.ControlPlaneThrottled)
    answer: dict[str, Any] = {
        "status": "error",
        "code": "profile_lookup_throttled" if throttled else "profile_lookup_failed",
    }
    if err.status is not None:
        # What Kiro answered, for the card and the CLI to show: the HTTP
        # status and the error type, a bare name. Never the body.
        answer["refusal"] = {"status": err.status}
        if err.kind:
            answer["refusal"]["type"] = err.kind
    return answer


def lookup_context(token: KasToken) -> str:
    """The start URL, region and control planes behind *token*'s profile lookup, for logs.

    All three are configuration, not credentials; the token itself never appears here.
    """
    start_url, region = recorded_start_url(token) or "(none)", token.region or ""
    hosts = ", ".join(control_plane.control_plane_urls(region))
    return f"start URL {start_url}, region {region}, control planes asked: {hosts}"


@dataclass
class ProfileListed:
    """What a company or organization sign-in's task read when it listed its profiles."""

    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    # The store's sign-in generation read at approval, before the lookup.
    signin_gen: str = ""
    # The pick's deadline, counted from approval as an IdC wait is.
    choice_deadline: datetime | None = None
    # The listing answered and held no profile: nothing is stored.
    no_profile: bool = False
    # Kiro did not list a company sign-in's profiles: nothing is stored.
    failure: control_plane.ControlPlaneError | None = None

    async def read(
        self,
        token: KasToken,
        *,
        region: str,
        session: aiohttp.ClientSession,
        viewer_cps_url: str,
        token_type: str = "",
    ) -> None:
        """List *token*'s profiles; the only one goes on the token.

        No profile, or several, leave the token without one, for the poll to answer.
        """
        listing = await control_plane.list_available_profiles(
            token.access_token,
            region=region,
            session=session,
            viewer_cps_url=viewer_cps_url,
            token_type=token_type,
        )
        if len(listing.profiles) == 1:
            token.profile_arn = listing.profiles[0].arn
        else:
            self.profiles = listing.profiles
            self.no_profile = not listing.profiles

    def signed_in_page(self, token: KasToken) -> str:
        """The tab's words for *token*, true whether or not the poll then saves it."""
        if token.profile_arn:
            return portal.APPROVED_PAGE
        if self.failure is not None:
            return portal.NOT_SIGNED_IN_PAGE
        # Several profiles: the dashboard still asks which one.
        return portal.NO_PROFILE_PAGE if self.no_profile else portal.CHOOSE_PROFILE_PAGE
