"""The Bots a request or a grant of local authorization names: which one each name is, and
whether a list of names is well formed.

Callers import them from :mod:`kiro_crew.dashboard.local_authorization`.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.crew_teams import TEAM_MEMBERS_MAX
from kiro_crew.dashboard.local_authorization_errors import AuthError

# The chosen bound for one request and one decision equals TEAM_MEMBERS_MAX (500),
# the largest Bot list the product keeps elsewhere.
MAX_REQUESTED_BOTS = TEAM_MEMBERS_MAX


def bot_identities(config: Any) -> dict[str, str | None]:
    """Which Bot each name is, in one read of *config*: each Bot a turn can name, in
    config order, with the member id its record holds. ``""`` is a Bot that has none
    and ``None`` a record whose member id is not text; neither is ever in a grant's
    range."""
    from kiro_crew.members import is_dispatchable_member_name  # deferred: loads the Bots' stores

    ids: dict[str, str | None] = {}
    for name, agent in config.agents.items():
        if is_dispatchable_member_name(name):
            member_id = getattr(agent, "member_id", "")
            ids[name] = member_id if isinstance(member_id, str) else None
    return ids


def validate_bots(bots: list[str]) -> None:
    """Validate exact model ids by the Bot name rule, without reading any roster."""
    from kiro_crew.members import (  # deferred: loads the Bots' stores
        MEMBER_NAME_MAX_CHARS,
        is_dispatchable_member_name,
    )

    if (
        len(bots) > MAX_REQUESTED_BOTS
        or len(set(bots)) != len(bots)
        or not all(
            len(bot) <= MEMBER_NAME_MAX_CHARS and is_dispatchable_member_name(bot) for bot in bots
        )
    ):
        raise AuthError("invalid_request", "bots is malformed")
