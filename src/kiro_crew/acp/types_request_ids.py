"""The cap on the request ids one turn carries, and the merge of two attempts' ids.

``kiro_crew.acp.types`` stays the import path for both names.
"""

from __future__ import annotations

#: Bounds on the request ids one turn carries (``kas_wire.turn_request_ids``).
MAX_TURN_REQUEST_IDS = 256


def merge_request_ids(left: object, right: object) -> tuple[tuple[str, ...], int]:
    """*left*'s request ids, then *right*'s new ones, capped, and how many the cap cut.

    The union two attempts of one turn report: each attempt's frame lists only
    the requests it made, and a frame replayed into a later attempt repeats ids
    already counted. A side that is not a tuple of strings adds nothing. The
    count is the distinct ids left out at ``MAX_TURN_REQUEST_IDS``. Never raises.
    """
    out: list[str] = []
    cut: set[str] = set()
    for side in (left, right):
        if not isinstance(side, tuple):
            continue
        for rid in side:
            if not isinstance(rid, str) or rid in out:
                continue
            if len(out) < MAX_TURN_REQUEST_IDS:
                out.append(rid)
            else:
                cut.add(rid)
    return tuple(out), len(cut)
