"""Read the edition's decision models from the composed platform context.

The one place core reads ``PlatformContext.decision_models``. An edition adds an
entry to the Decision model list in Settings (``DecisionModelEntry``: an id, the
text the list shows, a place in the list, the provider that answers and a check
that says whether the entry is offered). With the default registry every answer
here is empty or ``None``, so a standalone install lists, stores and asks exactly
what it did before the seam existed.

An entry is named in ``decisions.provider.endpoint`` by the address
:func:`endpoint_for` builds, ``edition://<id>``. The provider route writes that
address from a registered id alone, so the owner's consent is recorded for the
entry itself and a consent given for another model never covers it. The host an
entry names in ``policy_endpoint`` is that entry's alone: :func:`blocks` stops an
address written by hand that names it, so a fleet policy that allows the host for
the entry allows nothing else there.

Core awaits an entry's ``check`` only on an owner's action in the Decisions
settings: when the owner opens them (:func:`refresh`), picks that entry or turns
consent on for it (:func:`check`). Never for a decision, never at start, and never
for an entry the fleet policy refuses (the callers ask the policy first). The last
answer is kept in memory with its time, and :func:`blocks` is the gate's
per-decision read of it: an entry whose last answer in this process was not
"offered" is not sent to, until a later check answers "offered" or
:data:`STOP_LAPSE_SECS` passed. With no answer, or one that lapsed, the pick
stands under its recorded consent and the fleet policy; the entry's provider is
the gate on each decision and refuses by raising when it does not know that the
entry is still allowed. The lapse is what keeps one slow or failed check from
turning a working entry off until the owner opens Settings again.

The list and an entry's own address are read through ``installed_context()``
(:func:`registered`): the no-context answer is "no registered entries", under
which such an address is never sent to. The host rule is not: "no entries" would
turn it off, so :func:`_claimed` reads them through ``current_context()`` and
stops the address when that read fails.

This module sits outside the ``decisions`` package and imports nothing from it at
module scope. Boot validates the registry (:func:`validate_registry`), and
importing that package would put the decision gate on every process's boot path,
so the ids an entry may not take are spelled here (:data:`RESERVED_IDS`). The rule
for an entry's model id is the gate's own, read from the leaf module
``decision_model_id`` that the gate's scrub reads too.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Iterable, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from kiro_crew.decision_model_id import is_model_id
from kiro_crew.platform.context import PlatformCompositionError, installed_context
from kiro_crew.platform.interfaces import (
    DECISION_MODEL_FIRST,
    DECISION_MODEL_HIDDEN,
    DECISION_MODEL_LAST,
    DECISION_MODEL_OFFERED,
    DECISION_MODEL_UNAVAILABLE,
    DecisionModelOffer,
)
from kiro_crew.provider_checks import bounded, coerce_action, one_line

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import DecisionModelEntry, DecisionModelRegistry

logger = logging.getLogger(__name__)

#: The scheme of the address the provider route writes for a registered entry.
ENDPOINT_SCHEME = "edition://"

#: Every id a registered entry may not take: the built-in models' allow-list ids
#: and the words the provider read answers for no model, a hand-written address
#: and Clef. Spelled here, not read from ``decisions.capability``, so boot does not
#: load the decisions package for an edition that registers an entry;
#: ``test_decisions_edition_entries.py`` pins the two against each other.
RESERVED_IDS = frozenset(
    {"jev", "plumb-4b", "strands-decider-2b", "laya", "sagemaker", "none", "clef", "custom"}
)

#: An entry id: a lowercase ASCII slug, matched whole, so no upper case, space or
#: invisible character can make an id look like a built-in one.
_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")

#: How long one entry's ``check()`` may take before it reads as hidden. The
#: Decisions settings wait for every entry's check, so one slow check must not
#: hold the page.
CHECK_TIMEOUT_SECS = 3.0

#: How long a not-available answer stops an entry. After it, the answer has lapsed:
#: the pick stands again and the entry's provider is the gate, as in a process
#: that never ran the check.
STOP_LAPSE_SECS = 600.0

#: The longest ``timeout_ms`` an entry may have written to the config: what the
#: slowest built-in model gets. A decision runs while a prompt is built, so an
#: entry cannot hold a turn longer than a built-in model can.
MAX_TIMEOUT_MS = 5000

#: The most requests an entry may declare it takes at once: the browser's realtime
#: loop keeps at most this many in flight to one provider, and a hosted built-in
#: model declares the same.
MAX_IN_FLIGHT = 8

_HIDDEN = DecisionModelOffer(DECISION_MODEL_HIDDEN)

#: The clock the answers are timed with, bound here so a test can set it.
_clock = time.monotonic


class _Answer(NamedTuple):
    """One entry's last answer: the offer, when it came, and which check gave it."""

    offer: DecisionModelOffer
    at: float
    seq: int


#: The last answer of each entry's check in this process, by entry id. Memory
#: only: a restart starts with no answer, which :func:`blocks` reads as "the pick
#: stands".
_offers: "dict[str, _Answer]" = {}

#: The number of the check that started last for each entry, by entry id: when
#: two checks of one entry overlap, only the one that started last may answer.
_started: "dict[str, int]" = {}

_check_numbers = itertools.count(1)


def _refuse(message: str) -> PlatformCompositionError:
    return PlatformCompositionError(f"decision model registry: {message}")


def _id_problem(entry_id: object, seen: "set[str]") -> Optional[str]:
    """Why *entry_id* cannot be registered, or ``None`` when it can."""
    if not isinstance(entry_id, str) or not _ID_RE.fullmatch(entry_id):
        return (
            f"id {entry_id!r} is not usable; an id is a lowercase slug of letters, "
            "digits or '-', at most 32 characters"
        )
    if entry_id in RESERVED_IDS:
        return (
            f"id {entry_id!r} is a built-in decision model; an edition may add "
            "models but never replace one"
        )
    if entry_id in seen:
        return f"id {entry_id!r} is registered twice"
    return None


def _https_host(value: object) -> bool:
    """Whether *value* is an ``https://`` address that names a host and no credential."""
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def validate_registry(registry: "DecisionModelRegistry") -> None:
    """Refuse a registry the picker could not list safely, at boot, fail-closed.

    Raises ``PlatformCompositionError`` when an entry's id is not a slug, is a
    built-in decision model's id or is registered twice; when its label,
    description or consent text is empty; when ``policy_endpoint`` is not an
    ``https://`` address with a host; when ``model``, ``position``,
    ``timeout_ms``, ``latency_ms`` or ``max_in_flight`` is out of range; when ``provider`` or ``check`` is not
    callable; or when the registry cannot be read at all. Imports nothing from the
    decisions package.
    """
    try:
        entries = tuple(registry.entries() or ())
    except PlatformCompositionError:
        raise
    except Exception as exc:
        raise _refuse(f"could not be read ({type(exc).__name__}: {exc})") from exc
    seen: "set[str]" = set()
    for entry in entries:
        entry_id = getattr(entry, "id", None)
        problem = _id_problem(entry_id, seen)
        if problem is not None:
            raise _refuse(problem)
        seen.add(str(entry_id))
        for field, limit in (("label", 80), ("description", 300), ("consent_text", 300)):
            if one_line(getattr(entry, field, None), limit) is None:
                raise _refuse(f"entry {entry_id!r} has no {field}")
        if not _https_host(getattr(entry, "policy_endpoint", None)):
            raise _refuse(
                f"entry {entry_id!r} policy_endpoint must be an https:// address that "
                "names the host a decision reaches"
            )
        # The rule the gate's scrub holds every model id to. An id that boot took and
        # the scrub refused could be picked and consented to, and no decision would
        # ever be sent with it.
        if not is_model_id(getattr(entry, "model", None)):
            raise _refuse(f"entry {entry_id!r} has no usable model id")
        if getattr(entry, "position", None) not in (DECISION_MODEL_FIRST, DECISION_MODEL_LAST):
            raise _refuse(
                f"entry {entry_id!r} position must be {DECISION_MODEL_FIRST!r} or "
                f"{DECISION_MODEL_LAST!r}"
            )
        timeout_ms = getattr(entry, "timeout_ms", None)
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= MAX_TIMEOUT_MS:
            raise _refuse(
                f"entry {entry_id!r} timeout_ms must be a whole number, 1-{MAX_TIMEOUT_MS}"
            )
        # The declared speed is what a caller paces itself by, so a value outside the
        # entry's own budget would promise answers its timeout cuts off. An entry that
        # declares none is one no caller paces itself by, whatever its budget.
        for name, most in (("latency_ms", timeout_ms), ("max_in_flight", MAX_IN_FLIGHT)):
            speed = getattr(entry, name, None)
            if speed is not None and (type(speed) is not int or not 1 <= speed <= most):
                raise _refuse(f"entry {entry_id!r} {name} must be a whole number, 1-{most}")
        for field in ("provider", "check"):
            if not callable(getattr(entry, field, None)):
                raise _refuse(f"entry {entry_id!r} {field} is not callable")


def registered() -> "Tuple[DecisionModelEntry, ...]":
    """The edition's entries, in registration order; empty with no context installed.

    Boot refuses a colliding or duplicate id. An entry with one is dropped here as
    well, so a registry that changes after boot still cannot name a built-in model.
    A registry that fails to answer reads as empty.
    """
    ctx = installed_context()
    if ctx is None:
        return ()
    try:
        return _entries_of(ctx)
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("decision model registry entries() failed; listing none", exc_info=True)
        return ()


def _entries_of(ctx: Any) -> "Tuple[DecisionModelEntry, ...]":
    """*ctx*'s entries without one whose id boot refuses. Raises what the registry raises.

    A context with no ``decision_models`` slot registers nothing: a composed
    ``PlatformContext`` always has the slot, so only a stand-in has none.
    """
    if not hasattr(ctx, "decision_models"):
        return ()
    entries = tuple(ctx.decision_models.entries() or ())
    seen: "set[str]" = set()
    kept = []
    for entry in entries:
        entry_id = getattr(entry, "id", None)
        if _id_problem(entry_id, seen) is None:
            seen.add(str(entry_id))
            kept.append(entry)
    return tuple(kept)


def get(entry_id: object) -> "Optional[DecisionModelEntry]":
    """The registered entry called *entry_id*, or ``None``."""
    if not isinstance(entry_id, str) or not entry_id:
        return None
    for entry in registered():
        if entry.id == entry_id:
            return entry
    return None


def endpoint_for(entry_id: str) -> str:
    """The address the provider route writes for the entry called *entry_id*."""
    return f"{ENDPOINT_SCHEME}{entry_id}"


def is_entry_endpoint(endpoint: object) -> bool:
    """Whether *endpoint* has the scheme of an entry's address, registered or not.

    The scheme alone decides, so a spelling that names no registered entry is
    still never sent to (:func:`blocks`). No registry read.
    """
    return isinstance(endpoint, str) and endpoint.strip().startswith(ENDPOINT_SCHEME)


def for_endpoint(endpoint: object) -> "Optional[DecisionModelEntry]":
    """The registered entry *endpoint* names, exactly, or ``None``."""
    if not is_entry_endpoint(endpoint):
        return None
    return get(str(endpoint).strip()[len(ENDPOINT_SCHEME) :])


def policy_endpoint(endpoint: object) -> str:
    """The address the ceiling's ``endpoints`` list is asked about for *endpoint*.

    ``LookupError`` when *endpoint* names no registered entry: a caller that
    cannot name the host denies.
    """
    entry = for_endpoint(endpoint)
    if entry is None:
        raise LookupError("no registered decision model for this address")
    return entry.policy_endpoint


def last_offer(entry_id: str) -> Optional[DecisionModelOffer]:
    """The last answer of that entry's check in this process, of any age, or ``None``.

    For the list, which draws what the last check said. Whether a decision is
    sent is :func:`standing_offer`'s answer.
    """
    answer = _offers.get(entry_id)
    return None if answer is None else answer.offer


def standing_offer(entry_id: str) -> Optional[DecisionModelOffer]:
    """The last answer while it still counts, or ``None``.

    An "offered" answer counts at any age: it stops nothing. A not-available
    answer counts for :data:`STOP_LAPSE_SECS`; after that it reads as no answer.
    """
    answer = _offers.get(entry_id)
    if answer is None:
        return None
    if answer.offer.state != DECISION_MODEL_OFFERED and (_clock() - answer.at >= STOP_LAPSE_SECS):
        return None
    return answer.offer


def _claimed(endpoint: object) -> bool:
    """Whether *endpoint* is written by hand and names a host a registered entry claims.

    The host an entry names in ``policy_endpoint`` is reachable through that entry
    alone. Asked for every reading of the host a client could make
    (``url_policy_hosts``), so a spelling cannot dodge it. "No model", the hosted
    default, a ``sagemaker://`` address and a loopback address are never such an
    address: they are a built-in model's, and an edition may not replace one.

    The entries come from ``current_context()``, not from :func:`registered`: with
    no context installed that peek answers "no entries", which would turn this
    rule off. With one installed the read is the same attribute read. With none,
    a standalone host composes its default once and keeps it; any other host
    raises on each call, and the address is stopped. A registry that raises stops
    it as well: the hosts it claims are not known.
    """
    if not isinstance(endpoint, str):
        return False
    from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    text = endpoint.strip()
    if text in ("", ENDPOINT_NONE, DECISION_PROVIDER_ENDPOINT_DEFAULT):
        return False
    # Imported here like the policy reads, so the rule and the policy that are
    # asked about one decision resolve the context through the same name.
    from kiro_crew.platform.context import current_context

    entries: "Optional[Tuple[DecisionModelEntry, ...]]"
    try:
        entries = _entries_of(current_context())
    except Exception as exc:
        logger.debug("decision model entries could not be read (%s)", type(exc).__name__)
        entries = None
    if entries == ():
        return False
    from kiro_crew.decisions.impl_sagemaker import is_sagemaker_endpoint
    from kiro_crew.decisions.local_models import is_loopback_endpoint
    from kiro_crew.platform.governance_parts.matching import url_policy_hosts

    if is_sagemaker_endpoint(text) or is_loopback_endpoint(text):
        return False
    if entries is None:
        return True
    hosts = {host for host in url_policy_hosts(text) if host}
    if not hosts:
        return False
    return any(hosts.intersection(url_policy_hosts(entry.policy_endpoint)) for entry in entries)


def blocks(endpoint: object) -> bool:
    """Whether a decision must not be sent to *endpoint*. Memory only, no check.

    True for an entry address that names no registered entry, and for a
    registered entry whose last check in this process answered anything but
    "offered" less than :data:`STOP_LAPSE_SECS` ago. With no answer yet (a fresh
    process), or a not-available answer that lapsed, the pick stands: the entry's
    provider is the gate on each decision. For any other address, true only when
    it is written by hand and names a host a registered entry claims; always
    false with nothing registered.
    """
    if not is_entry_endpoint(endpoint):
        return _claimed(endpoint)
    entry = for_endpoint(endpoint)
    if entry is None:
        return True
    offer = standing_offer(entry.id)
    return offer is not None and offer.state != DECISION_MODEL_OFFERED


def _coerce_offer(raw: object) -> DecisionModelOffer:
    """A well-formed offer from whatever ``check()`` returned. Fail-closed to hidden."""
    state = getattr(raw, "state", None)
    if state == DECISION_MODEL_OFFERED:
        return DecisionModelOffer(DECISION_MODEL_OFFERED)
    if state == DECISION_MODEL_UNAVAILABLE:
        return DecisionModelOffer(
            DECISION_MODEL_UNAVAILABLE,
            reason=one_line(getattr(raw, "reason", None)) or "",
            action=coerce_action(getattr(raw, "action", None)),
        )
    return _HIDDEN


async def check(entry: Any) -> DecisionModelOffer:
    """Ask *entry* whether it is offered now, bounded and fail-closed. Never raises.

    The answer replaces the entry's last one, so an "offered" answer lifts a stop
    an earlier answer set and the other answers set one. A check that raises,
    cancels itself or does not answer within :data:`CHECK_TIMEOUT_SECS` reads as
    hidden; the log line names the entry and the exception's class, nothing the
    check produced. When two checks of one entry overlap, only the one that
    started last is kept, whichever ends last. A caller that is itself cancelled
    while it waits leaves the last answer as it was.
    """
    number = next(_check_numbers)
    _started[entry.id] = number
    try:
        offer = _coerce_offer(
            await bounded(entry.check, CHECK_TIMEOUT_SECS, what="the decision model's check")
        )
    except asyncio.TimeoutError:
        logger.warning("decision model %r check did not answer in time", entry.id)
        offer = _HIDDEN
    except Exception as exc:
        logger.warning("decision model %r check failed (%s)", entry.id, type(exc).__name__)
        offer = _HIDDEN
    if _started.get(entry.id) == number:
        _offers[entry.id] = _Answer(offer, _clock(), number)
    return offer


async def refresh(only: "Optional[Iterable[str]]" = None) -> None:
    """Run the registered entries' checks, concurrently. A no-op with none registered.

    *only* names the entry ids to ask: the settings read passes the entries the
    fleet policy allows, so a refused entry's check is never run.
    """
    wanted = None if only is None else set(only)
    entries = [e for e in registered() if wanted is None or e.id in wanted]
    if entries:
        await asyncio.gather(*(check(entry) for entry in entries))
