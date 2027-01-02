"""What each working grant gives, as the last record this process read or wrote says.

:mod:`kiro_crew.dashboard.local_authorization` keeps it here beside its other in-memory
state, so a check that runs under a transport's write lock can tell, without the record,
that a grant ran out or gives something else than it did (``crew_api_grant_turn.standing``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

#: When a grant runs out, and its :data:`FIELDS`.
Given = tuple[float, list[Any]]
#: The fields of a grant that say which turns it may run. A token refresh changes none.
FIELDS: Final = (
    "kind",
    "app",
    "install",
    "scopes",
    "bots",
    "bot_member_ids",
    "bots_chat_terms",
    "workspace_roots",
)
#: Per record path, what each grant that works gives. Set only from the record.
GIVEN: dict[str, dict[str, Given]] = {}


def given_by(grant: Mapping[str, Any]) -> Given:
    """What *grant*, a grant that works, gives."""
    ends = min(grant["refresh_expires_at"], grant["expires_at"])
    return ends, [grant.get(field) for field in FIELDS]
