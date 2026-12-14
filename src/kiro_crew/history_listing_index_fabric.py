"""``SessionListingIndex`` with the runtime fabric on: Runtime Fabric only.

Called from the index's seams after a switch read. With the fabric off the index
rebuilds both key maps whole on each pass and logs main's one warning.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.history_files import _safe_key

#: With the runtime fabric on, most bytes the index's rows may hold, as
#: ``history_listing_index._retained_bytes`` charges them. A typical row is charged
#: about 4.5 KB against about 2 KB of measured heap, so ``MAX_ROWS`` binds first, at
#: about 200 MB of real heap.
MAX_RETAINED_BYTES = 512 * 2**20

if TYPE_CHECKING:
    from kiro_crew.history_listing_index import SessionListingIndex

logger = logging.getLogger("kiro_crew.history_listing_index")


def log_on_again(base: str, transcripts: int) -> None:
    """The index for directory *base* was off and a build fit again."""
    logger.info("Session listing index on again for %s: %d transcripts", base, transcripts)


def move_key_maps(index: "SessionListingIndex", order: list[str]) -> None:
    """Edit the two key maps for only the names that came or went.

    Finding them takes one set of every name and two differences; a stem list's
    order is not read.
    """
    safe_of, by_safe, named = index._safe_of, index._by_safe, set(order)
    for stem in safe_of.keys() - named:
        safe = safe_of.pop(stem)
        by_safe[safe].remove(stem)
        if not by_safe[safe]:
            del by_safe[safe]
    for stem in named - safe_of.keys():
        safe_of[stem] = _safe_key(stem)
        by_safe.setdefault(safe_of[stem], []).append(stem)
