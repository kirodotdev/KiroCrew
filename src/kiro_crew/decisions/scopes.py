"""Own decision-point and request-scope consent checks."""

from __future__ import annotations

import logging
from typing import Sequence

from kiro_crew.decisions import consent as _consent

logger = logging.getLogger("kiro_crew.decisions.gate")

#: Points whose request carries a WHOLE SLOT TRANSCRIPT -- the conversation text and
#: every tool input in it -- and which therefore need the keystone's ``compaction``
#: scope (``consent.consented_compaction``). Separate from ``tool_args`` (one
#: tool-call argument, the request scope a sub-agent start's route asks with): this
#: is everything the session has run, in a request one to two orders of magnitude
#: larger.
POINTS_NEEDING_COMPACTION = frozenset({"compaction.keep"})

#: Points whose request carries the TEXT OF RECALLED MEMORIES, and which therefore
#: need the keystone's ``memory_text`` scope (``consent.consented_memory_text``). A
#: recalled memory is text the AGENT wrote turns or days ago, unlike a message the
#: owner just typed or a description this build shipped, so it has its own scope.
POINTS_NEEDING_MEMORY_TEXT = frozenset({"memory.recall"})

#: Points whose request carries EVIDENCE GATHERED FROM OTHER SESSIONS AND THIRD
#: PARTIES -- a watched worker's transcript tail, a bot's review comment body, a
#: work-ledger event -- and which therefore need the keystone's ``nudge_evidence``
#: scope (``consent.consented_nudge_evidence``). Separate from ``compaction`` (the
#: owning session's own transcript): this is text from conversations the owner was
#: not in and from a forge they do not control.
POINTS_NEEDING_NUDGE_EVIDENCE = frozenset({"nudge.wake"})

#: Points whose request carries the OUTLINE OF THE AGENT'S BROWSER TAB, and which
#: therefore need the keystone's ``browser`` scope (``consent.consented_browser``).
#: It reads as granted when absent: the owner chose that an armed decision model
#: helps the browser by default, and an explicit ``false`` turns it off. Its
#: screenshots are a request scope of their own (:data:`IMAGE_SCOPES`), on the same
#: default-on terms and sent only to a provider that declares images.
POINTS_NEEDING_BROWSER = frozenset({"browser.step"})

#: Points whose request carries WHAT IS SAID NEAR THE DESKTOP AGENT -- an utterance
#: the hands-free voice session heard, which may be people talking to each other --
#: and which therefore need the keystone's strict ``desktop_text`` scope
#: (``consent.consented_desktop_text``). Absent reads as no.
POINTS_NEEDING_DESKTOP_TEXT = frozenset({"voice.addressed"})

#: Request scopes that authorize sending an IMAGE. ``decide(images=...)`` refuses
#: unless the request names one of these, so no caller can send a picture under a
#: text scope: an image cannot be scrubbed the way text is.
IMAGE_SCOPES = frozenset({_consent.STATE_KEY_BROWSER_IMAGES})

#: Points already warned about for a missing scope, so a consented install that has
#: not opted in says so once rather than once per tool call.
_unscoped_warned: set[str] = set()


#: Which SCOPE each scoped point's consent is recorded under, as ``point -> scope
#: name``. The dashboard's per-point panel writes this exact name back through
#: ``PUT /api/decisions/consent``, and ``consent.consented_<name>`` reads it. The
#: name is also the keystone field for every scope but ``nudge_evidence`` and ``memory_text``,
#: stored under ``consent.STATE_KEY_NUDGE_EVIDENCE`` and ``consent.STATE_KEY_MEMORY_TEXT``
#: (re-keyed, see there). Built from the same sets as the enforcement table below, so a point
#: is both enforced and listed; ``test_decisions_memory_text_scope.py`` and
#: ``test_decisions_consent.py`` pin the two against each other.
POINT_SCOPE_KEYS: dict[str, str] = {
    **{p: _consent.STATE_KEY_COMPACTION for p in POINTS_NEEDING_COMPACTION},
    **{p: _consent.SCOPE_MEMORY_TEXT for p in POINTS_NEEDING_MEMORY_TEXT},
    **{p: _consent.SCOPE_NUDGE_EVIDENCE for p in POINTS_NEEDING_NUDGE_EVIDENCE},
    **{p: _consent.STATE_KEY_BROWSER for p in POINTS_NEEDING_BROWSER},
    **{p: _consent.STATE_KEY_DESKTOP_TEXT for p in POINTS_NEEDING_DESKTOP_TEXT},
}


#: What each scoped point needs, as ``point -> (keystone reader, the switch's own
#: words)``. ONE table rather than a predicate per scope: every entry is the same
#: three facts, and a second copy of the walk is a second place to forget a scope --
#: which for a gate whose open state sends conversation text means sending a
#: category nobody consented to.
_POINT_SCOPES: dict[str, tuple[str, str]] = {
    **{
        p: ("consented_compaction", "the conversation and its tool-call inputs")
        for p in POINTS_NEEDING_COMPACTION
    },
    **{
        p: ("consented_memory_text", "the text of recalled memories")
        for p in POINTS_NEEDING_MEMORY_TEXT
    },
    **{
        p: ("consented_nudge_evidence", "evidence from other sessions and third parties")
        for p in POINTS_NEEDING_NUDGE_EVIDENCE
    },
    **{
        p: ("consented_browser", "the outline of the agent's browser tab")
        for p in POINTS_NEEDING_BROWSER
    },
    **{
        p: ("consented_desktop_text", "what is said near the desktop agent")
        for p in POINTS_NEEDING_DESKTOP_TEXT
    },
}


def _scope_consented(point: str | None, state: dict) -> bool:
    """Whether *point*'s EXTRA egress category is consented to. Never raises.

    ``True`` for every point that sends nothing beyond what the main switch
    records, so ``skills.select`` is untouched by this and pays nothing for it.

    A missing scope is said out loud ONCE per point, at WARNING, for the reason the
    endpoint mismatch beside it is: an owner who consented before this scope existed
    sees the feature do nothing, and "you consented to sending, but not to sending
    this" is the one fact that tells that apart from a broken build.
    """
    # Bound to a local ``str`` so the warning set below is keyed by a name rather
    # than by an optional: ``""`` is not a member of the table, so a caller with no
    # point of its own takes the first return.
    name = point or ""
    scope = _POINT_SCOPES.get(name)
    if scope is None:
        return True
    reader_name, category = scope
    try:
        if bool(getattr(_consent, reader_name)(state)):
            return True
    except Exception:
        # An unreadable scope is an unconsented scope: this decides whether a new
        # category of conversation content leaves the machine.
        logger.debug("decisions: %s scope unreadable; refusing %s", category, name)
        return False
    if name not in _unscoped_warned:
        _unscoped_warned.add(name)
        logger.warning(
            "decisions: %s needs consent to send %s, which this machine has not "
            "given; turn on that switch in Settings to enable it. Nothing is sent "
            "for this point until then",
            name,
            category,
        )
    return False


#: Scopes a caller may require for ONE request on top of its point's own
#: (``decide(scopes=...)``), keyed by the scope name the consent card writes, as
#: ``name -> (keystone reader, the switch's own words)``. For a point whose
#: requests mostly send what the main switch covers but sometimes carry a wider
#: category: ``model.route`` classifies an owner-typed message on a chat turn and
#: an agent-written tool argument on a sub-agent start.
REQUEST_SCOPES: dict[str, tuple[str, str]] = {
    _consent.STATE_KEY_TOOL_ARGS: ("consented_tool_args", "tool-call arguments"),
    _consent.STATE_KEY_BROWSER_IMAGES: (
        "consented_browser_images",
        "screenshots of the agent's browser tab",
    ),
    # A browser request that carries site notes kept from earlier runs
    # (``browser_harness.judge``): retained text, so the recalled-memory consent.
    _consent.SCOPE_MEMORY_TEXT: ("consented_memory_text", "the text of recalled memories"),
}


def _request_scopes_consented(scopes: Sequence[str], state: dict) -> bool:
    """Whether every scope in *scopes* is consented in *state*. Never raises.

    A scope this table does not know refuses, and so does an unreadable one: each
    decides whether a category of content leaves the machine.
    """
    for scope in scopes:
        entry = REQUEST_SCOPES.get(scope)
        if entry is None:
            logger.debug("decisions: unknown request scope %r; refusing", scope)
            return False
        reader_name, category = entry
        try:
            if not bool(getattr(_consent, reader_name)(state)):
                logger.debug("decisions: request needs consent to send %s; refusing", category)
                return False
        except Exception:
            logger.debug("decisions: %s scope unreadable; refusing", category)
            return False
    return True


def _point_scope_granted(point: str, state: dict) -> bool:
    """Whether *point*'s OWN evidence scope is recorded on the keystone. Fail-closed.

    Deliberately NOT :func:`_scope_consented`, which answers ``True`` for a point with
    no registered scope. Here no scope means nothing authorized the endpoint to receive
    this point's transcripts, review comments and ledger events, so the answer is
    ``False``. Reads the same ``_POINT_SCOPES`` table as the enforcement path.
    """
    scope = _POINT_SCOPES.get(point)
    if scope is None:
        return False
    reader_name, category = scope
    try:
        return bool(getattr(_consent, reader_name)(state))
    except Exception:
        logger.debug("decisions: %s scope unreadable; refusing %s", category, point)
        return False
