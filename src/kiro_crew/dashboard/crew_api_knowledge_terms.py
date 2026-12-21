"""What the owner is told the knowledge search scope means, in one place.

``POST /v1/crew/knowledge/search`` (``crew_api_knowledge``) searches the user's
knowledge library for an app that holds ``knowledge:read``. Pure data: no import of
another Kiro Crew module, so ``local_authorization`` can read it for the consent text.
"""

from __future__ import annotations

from typing import Final

#: The scope a delegated credential needs to search.
SCOPE: Final = "knowledge:read"
#: Sent with a grant request that asks for :data:`SCOPE`. The remote-source sentence is
#: there because a search queries every remote source in the library on each call
#: (``bedrock_kb.augment_with_remote``); the grant's request limit
#: (``crew_api_auth.REQUESTS_PER_MINUTE``, the number below) slows a loop, no more.
NOTICE: Final = (
    f"With {SCOPE} this app can search your knowledge library and read the title and a "
    "short excerpt of each match. It cannot add, change or delete anything there. Each "
    "search also queries every remote source you added, such as an Amazon Bedrock "
    "knowledge base, and those queries can be billed to the cloud account the source "
    "uses. Under this approval the app can search at most 600 times a minute. You can "
    "pause the app or revoke it at any time."
)
