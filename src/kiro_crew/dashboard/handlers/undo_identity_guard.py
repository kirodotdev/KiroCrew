"""Request-scoped identity guard for a change card's crewmate Undo.

A card's Undo of ``crewmate.create`` (DELETE) or ``crewmate.update`` (PUT) is
addressed by name, so on its own it would hit a crewmate re-made under that name
since the apply. The card records the immutable ``member_id``, the parent puts it
on the request under the key below, and the route compares it with the live one
under the lock it writes under. This module holds only the key and the
comparison; an absent key leaves the route unchanged.
"""

from __future__ import annotations

from typing import Any

#: The error code and client message the armed Undo route returns on a mismatch,
#: identical to the schedule-create Undo guard so the dashboard renders one
#: outcome.
UNDO_IDENTITY_CHANGED_CODE = "changed_since_apply"
UNDO_IDENTITY_CHANGED_MESSAGE = "this changed after the card was applied; undo refused"

#: ``request[...]`` key the parent sets before dispatching the destructive
#: crewmate-create Undo step. Its value is the immutable ``member_id`` the card's
#: own ``POST /api/agents`` create response returned (the card's
#: ``after["member_id"]``). ``crew_removal.api_kirocrew_agent_delete`` re-reads
#: the live crew's ``member_id`` under the config deletion lock and refuses the
#: Undo delete when it differs, so an owner who deleted and recreated the same
#: name between apply and Undo keeps the replacement crewmate and its crew log.
REQ_CARD_UNDO_CREWMATE_EXPECT = "card_undo_crewmate_expect"

#: The value an Owner route arms when the Bot it resolved has no ``member_id``
#: (a legacy Bot): the write goes ahead only while the record still has none, so
#: a Bot re-made under the name since the read, which gets an id, is refused. It
#: is not a member id, and unlike ``""`` (a card that recorded none) it does not
#: refuse every write.
EXPECT_NO_MEMBER_ID = "\x00no-member-id"

#: ``request[...]`` key for the ``source`` the record must still hold when it is
#: written. Set beside the key above for an ``owner_remote`` credential alone, which
#: may write only the Bots it made: ``source`` can change while ``member_id`` stays.
REQ_CREWMATE_EXPECT_SOURCE = "crewmate_expect_source"

#: ``request[...]`` key for a callable the create, the update and the delete of a Bot run
#: under the lock on the config file, right before they change it. What it raises refuses
#: the write and reaches the caller of the route. Set for an ``owner_remote`` credential
#: alone (``crew_api_owner_bot_config.run_twin``), whose grant may end meanwhile.
REQ_CREWMATE_BEFORE_WRITE = "crewmate_before_write"


def identity_mismatch(expected: Any, current: Any) -> bool:
    """Whether a recorded identity and the live one disagree enough to refuse.

    Returns ``False`` — proceed with the delete — only when the two are a
    confident, exact match. ``None`` on either side is "no evidence", which must
    NOT clear the guard: a member_id the card never recorded, or one a locked
    read could not find now, cannot prove the on-disk crew is still the card's,
    so a mismatch is reported and the destructive step is refused rather than
    guessing.

    Lists compare element-wise after coercing each element to its own value, so a
    value carried through JSON (where it arrives as a list) matches a tuple read
    back live without the container type mattering.

    ``EXPECT_NO_MEMBER_ID`` matches only a live record with no id (``None``);
    the caller refuses a missing record itself.
    """
    if expected == EXPECT_NO_MEMBER_ID:
        return current is not None
    if expected is None or current is None:
        return True
    if isinstance(expected, (list, tuple)) and isinstance(current, (list, tuple)):
        return list(expected) != list(current)
    return expected != current
