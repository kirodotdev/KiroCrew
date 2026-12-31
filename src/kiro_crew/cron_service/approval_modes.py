"""The approval modes a scheduled job may hold, and how each spelling is stored.

A job offers the chat picker's modes. The stored values stay what older builds
wrote, so a job saved before keeps its exact behaviour:

======================  ===============  =====================================
Accepted spelling       Stored           What a run does
======================  ===============  =====================================
``""`` ``default``      ``""``           every tool call that the gate does not
``normal``                               settle asks on the cron approval card
``trust_reads``         ``trust_reads``  read-only calls run, the rest ask
``reads``
``trust`` ``auto``      ``auto``         every call runs (the job's Trust)
======================  ===============  =====================================

``approve_for_me`` is refused: KAS approves on a person's behalf only on a slot a
person drives (``dashboard.approve_for_me``), and a job's run has nobody there.

Both granted modes (:data:`GRANT_MODES`) are a grant like ``auto`` always was: only
the owner may set one, an installed policy that denies the matching session mode
refuses it at write and withholds it at fire, and the store vouches it
(``auto_vouch``).
"""

from __future__ import annotations

import re

#: Stored value of a job's Trust (the historical spelling).
TRUST = "auto"
#: Stored value of a job's Reads.
READS = "trust_reads"
#: Stored value of Normal (the historical "default").
NORMAL = ""
#: The stored values that approve a call without asking.
GRANT_MODES: frozenset[str] = frozenset({TRUST, READS})
#: The chat mode a job may never hold.
APPROVE_FOR_ME = "approve_for_me"
#: The error code a write of :data:`APPROVE_FOR_ME` is refused with.
APPROVE_FOR_ME_REFUSED = "job_approve_for_me_unsupported"
APPROVE_FOR_ME_MESSAGE = (
    "approval_mode 'approve_for_me' is not available for a scheduled job: it needs "
    "you at the dashboard. Use normal, trust_reads or trust."
)

_ALIASES: dict[str, str] = {
    "": NORMAL,
    "default": NORMAL,
    "normal": NORMAL,
    "trust_reads": READS,
    "reads": READS,
    "trust": TRUST,
    "auto": TRUST,
}
#: Every spelling a writer may send (the tool schemas and the CLI list these).
ACCEPTED_SPELLINGS: tuple[str, ...] = tuple(_ALIASES)
#: What a writer's schema lets through: every spelling, plus ``approve_for_me``
#: so the store refuses it by its code rather than as an unknown value.
SCHEMA_VALUES: tuple[str, ...] = (*ACCEPTED_SPELLINGS, APPROVE_FOR_ME)
#: :data:`SCHEMA_VALUES` as the pattern a tool schema checks a string against.
SCHEMA_PATTERN = re.compile("^(" + "|".join(re.escape(m) for m in SCHEMA_VALUES) + ")$")

#: The session mode the policy is asked about for each granted stored value.
_SESSION_MODE: dict[str, str] = {TRUST: "trust", READS: "trust_reads"}


class ApproveForMeRefused(ValueError):
    """A job write asked for ``approve_for_me``."""

    code = APPROVE_FOR_ME_REFUSED

    def __init__(self) -> None:
        super().__init__(f"{APPROVE_FOR_ME_MESSAGE} (code: {APPROVE_FOR_ME_REFUSED})")


def normalize(value: object) -> str:
    """The stored value for *value*; raises ``ValueError`` on anything else."""
    # None is refused like any non-string: an explicit null in an update is no
    # reset (``""`` or ``normal`` is), so it cannot silently drop a grant.
    if not isinstance(value, str):
        raise ValueError(f"Invalid approval_mode: {value!r}")
    if value == APPROVE_FOR_ME:
        raise ApproveForMeRefused()
    try:
        return _ALIASES[value]
    except KeyError:
        raise ValueError(f"Invalid approval_mode: {value!r}") from None


def write_refusal(value: object) -> dict[str, str] | None:
    """The 400 body a route answers a write of *value* with, or ``None`` when valid."""
    try:
        normalize(value)
    except ApproveForMeRefused:
        return {"error": APPROVE_FOR_ME_MESSAGE, "code": APPROVE_FOR_ME_REFUSED}
    except ValueError:
        return {"error": "invalid approval_mode", "code": "invalid_approval_mode"}
    return None


def is_grant(stored: object) -> bool:
    """Whether the stored value *stored* approves calls without asking.

    Any non-string (a hand-edited record's list or object) is no grant, and never
    raises: the store's vouch check calls this on raw records.
    """
    return isinstance(stored, str) and stored in GRANT_MODES


def requests_grant(value: object) -> bool:
    """Whether a writer's *value* (any accepted spelling) would store a grant.

    An owner-only check asks this before the write: an unknown spelling is no
    grant here, and the write itself refuses it.
    """
    try:
        return is_grant(normalize(value))
    except ValueError:
        return False


def session_mode(stored: str) -> str:
    """The session approval mode the policy is asked about for *stored*."""
    return _SESSION_MODE.get(stored, "normal")
