"""What the owner is told the memory recall scope means, in one place.

``POST /v1/crew/memory/recall`` (``crew_api_memory``) searches the user's Global
memory for an app that holds ``memory:read`` and whose grant has the Global memory
switch on. Pure data: no import of another Kiro Crew module, so
``local_authorization`` can read it for the consent text.
"""

from __future__ import annotations

from typing import Final

#: The scope a delegated credential needs to recall.
SCOPE: Final = "memory:read"
#: The entitlement that lets the owner turn on a grant's Global memory switch.
ENTITLEMENT: Final = "memory.global"
#: The grant's Global memory switch, as the decision body and the grant name it.
SWITCH: Final = "memory_global"
#: Sent with a grant request that asks for :data:`SCOPE`. The request limit it names is
#: ``crew_api_auth.REQUESTS_PER_MINUTE``.
NOTICE: Final = (
    f"With {SCOPE} and the Global memory switch on, this app can search your Global "
    "memory and read the facts and short conversation summaries that match. A fact or "
    "summary that holds a credential, including one inside a link, is withheld whole; "
    "other text and links come back as stored. It never reads a Bot's private memory, "
    "your lessons "
    "or your memory files, and it cannot add, change or delete anything. The switch is "
    f"off unless you turn it on when you approve, and it needs the entitlement {ENTITLEMENT}. "
    "Under this approval the app can search at most 600 times a minute. You can pause "
    "the app or revoke it at any time."
)
