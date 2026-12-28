"""Resuming a persisted session inside a channel conversation, channel-neutrally.

A user picks one of their resumable chats from a channel and continues it there. Two
channels grew this independently -- Discord first, and Teams would have been a second
copy of ~600 lines -- so this module is the half that is genuinely shared, split on
the same line ``queue_receipt.py`` uses:

* **HERE** -- the choice list (which sessions are eligible, and the search that ranks
  them), the picker registry with its nonce/TTL/owner scoping, the binding-conflict
  rules, and the inbound routing + settlement state machine. These are decisions, and
  every one of them is a place where a mistake routes somebody's transcript into
  someone else's chat.
* **NOT here** -- posting the widget and the wording around it. A channel supplies a
  :class:`ResumeSurface`, so nothing below ever sees a Discord component array or an
  Adaptive Card, and no address type appears in this module at all.

The routing machine is the subtle part and the reason a second copy was not an option.
Between reading the durable expectation and reading the live session map, a binding can
appear, vanish or move; every ``await`` afterwards can invalidate what was just decided.
So one call returns ONE :class:`RoutingDecision` -- where the message runs, or the
refusal that stops it running, plus the settlement owed once that refusal is delivered.
Splitting it into two resolver calls lets the binding change in the gap and the routing
check fall through to the conversation's own session, which is a silent mis-route.

Dependency direction is ``<channel> -> messaging`` (never the reverse).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol

from kiro_crew.history import (
    is_incognito_transcript,
    needles_match_text,
    parse_search_query,
    transcript_stem,
)
from kiro_crew.history_search import fold_text, search_coverage_note, semantic_coverage_note
from kiro_crew.messaging.link import (
    UNBIND_REASON_ORIGIN_REBIND,
    UNBIND_REASON_USER_UNLINK,
    ChannelLink,
    channel_namespace_of,
    split_dm_session_key,
)
from kiro_crew.messaging.renderer import new_approval_nonce
from kiro_crew.messaging.resume_expectation import (
    ExpectationStoreError,
    ResumeExpectation,
    ResumeExpectations,
)
from kiro_crew.mirror_admission import restorable_link, sign_mirror_admission
from kiro_crew.sel import sel
from kiro_crew.session_map import ConversationOwnershipConflict

logger = logging.getLogger(__name__)

#: Choices a picker offers. Discord's button rows and a Teams Adaptive Card both hold
#: this comfortably; past it a picker stops being scannable.
PICKER_LIMIT = 10
#: Rows pulled from history BEFORE the incognito/keying filters. Larger than
#: PICKER_LIMIT so filtered-out rows cannot starve the visible slots.
SEARCH_FETCH_LIMIT = 50
#: How long a posted picker stays pressable, and how many are retained. Both bound
#: unbounded growth (one entry per press-less invocation), not UX: an expired or
#: evicted picker says "run it again" rather than acting on a stale list.
PICKER_TTL_SECS = 300
PICKER_REGISTRY_MAX = 100
#: Title budget. The picker label and any notice that quotes a title use the SAME
#: limit, so the string a detach notice names is the one the user picked.
TITLE_LIMIT = 76
#: Prefix of a picker button whose session matched by meaning, not by the words typed.
RELATED_MARKER = "Related: "

#: Settlement owed once a refusal has actually been delivered.
SETTLE_NOTHING = "nothing"  # record persists; refuse again next message
SETTLE_CLEAR = "clear"  # link gone; refuse once, then run natively
SETTLE_ADOPT = "adopt"  # link moved; adopt the new session

#: Re-decide budget for ``route``. A conversation whose owner keeps changing under us
#: is refused rather than routed on a guess.
_MAX_ROUTE_ATTEMPTS = 3

#: Dashboard metadata values that delegate agent selection to the current surface.
#: They are not kiro-cli agent names and must never reach ``session/set_mode``.
_AGENT_SENTINELS = frozenset({"default", "auto"})


def session_agent_from_metadata(meta: dict) -> str:
    """Return a captured execution template, or an ordinary V1 agent spelling.

    Store labels never identify a member. Malformed member records are refused
    by execution admission; hydration does not repair or reassign their owner.
    """
    from kiro_crew.execution_context import execution_from_record

    try:
        execution = execution_from_record(meta or {}, required=False)
    except (TypeError, ValueError):
        logger.debug("resume: execution context is malformed")
        return ""
    if execution is not None:
        return execution.template_id
    recorded = str((meta or {}).get("agent") or "").strip()
    return "" if recorded.casefold() in _AGENT_SENTINELS else recorded


def persisted_session_agent(conv_log: Any | None, session_key: str) -> str:
    """Return a resumed session's recorded agent, or ``""`` to use the route agent.

    Metadata access is blocking; async callers run this helper off the event loop. Missing,
    unreadable, blank, and dashboard-sentinel values all degrade to the caller's route agent
    rather than failing the turn or forwarding a non-agent mode to ACP.
    """
    if conv_log is None:
        return ""
    try:
        meta = conv_log.get_metadata(session_key)
    except Exception:
        logger.debug("resume: could not read persisted agent for %s", session_key, exc_info=True)
        return ""
    return session_agent_from_metadata(meta)


def resumed_bot_allocation(conv_log: Any | None, session_key: str, agent: str) -> dict[str, str]:
    """``get_or_create``'s ``agent`` and ``crew_agent`` for a resumed chat running Crew Bot *agent*.

    A dashboard chat with no execution record whose header names a Crew Bot (a
    ``config.agents`` key) runs that Bot unless the header marks it a template pick, and
    the dashboard starts it on the Bot's template under the Bot's key; a channel resuming
    it does the same, through the binding a Slack thread on that Bot uses
    (``session_agent_selection.resolve_channel_crew`` and ``chat_runs_bot``). A resumed
    channel history ran as its own agent on its own channel, and a recorded chat's
    *agent* is already the template its record names, so both answer ``{}``, as do any
    other chat and a failed read: the session starts on *agent*. Blocking, as
    :func:`persisted_session_agent` is.
    """
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.session_agent_selection import chat_runs_bot, resolve_channel_crew

    try:
        if channel_namespace_of(session_key):
            return {}
        crew = resolve_channel_crew(agent)
        if crew is None or read_session_execution(session_key) is not None:
            return {}
        if not chat_runs_bot(session_key, crew.crew_agent, conv_log):
            return {}
        return crew.allocation_kwargs(with_cwd=False)
    except Exception:
        logger.debug("resume: the Crew Bot of %s is not readable", session_key, exc_info=True)
        return {}


def session_title_of(conv_log: Any | None, session_key: str, channel: str = "") -> str:
    """The stored title for *session_key*, or the bare key as a stable fallback.

    Discord, Teams and Telegram each grew their own copy of this read, so a fix
    to the unwrap or the fallback landed in one and missed the others. The read
    shape lives here for the same reason ``persisted_session_agent`` does: the
    three adapters differ in addressing and wording, not in how they name a
    resumed conversation.

    Metadata access is blocking; async callers run this helper off the event loop
    (see ``persisted_session_agent``). *channel* only names the caller in its
    debug line, so a channel's log attribution survives the consolidation.
    """
    title = ""
    if conv_log is not None:
        try:
            meta = conv_log.get_metadata(session_key)
            title = str((meta or {}).get("title") or "")
        except Exception:
            logger.debug("%s resume: title lookup failed", channel or "session", exc_info=True)
    # The picker's fallback for an untitled session, so a bootstrapped record
    # names the conversation the way the user saw it listed.
    return title or session_key.removeprefix("dashboard:")


class ResumeReleaseError(RuntimeError):
    """A resumed binding removal could not be made durable."""


@dataclass(frozen=True)
class SessionChoice:
    """One offered session: its canonical key, its title, and whether it matched by meaning."""

    key: str
    title: str
    #: The search found it by meaning, not by the query's words (RFC session semantic
    #: search 8.2). Shown on the button only; a resume notice quotes the bare title.
    related: bool = False

    @property
    def label(self) -> str:
        """The text the picker's button shows: the title, marked when it matched by meaning."""
        return f"{RELATED_MARKER}{self.title}" if self.related else self.title


@dataclass(frozen=True)
class InboundResolution:
    """What the inbound resolver found.

    ``key`` collapses "no owner" and "two owners" into one ``None`` -- right for
    ROUTING, wrong for the user: one means the link is gone, the other that it cannot
    be chosen between. ``ambiguous`` keeps them apart. ``releasing`` marks an owner whose
    deleted binding, its mute included, is gone from memory but not yet from the disk: it
    still occupies the conversation and can take no turn.
    """

    key: str | None
    ambiguous: bool
    releasing: bool = False


@dataclass(frozen=True)
class RoutingDecision:
    """Where one inbound message runs, or the refusal that stops it running.

    ONE object for both, computed once. ``described`` is the record a refusal quoted;
    ``observed`` the live state it described, which settlement re-checks -- the version
    alone cannot see a dashboard rebind.
    """

    resumed_key: str | None = None
    refusal: str | None = None
    settle: str = SETTLE_NOTHING
    described: ResumeExpectation | None = None
    observed: InboundResolution | None = None
    adopt_key: str = ""
    adopt_title: str = ""


def decision_says_anything(decision: RoutingDecision) -> bool:
    """Whether the binder produced anything beyond "run natively, nothing owed".

    Enumerated rather than compared against a pristine ``RoutingDecision``, so a
    field added later is a visible edit here instead of silently reading as empty.
    ``observed`` is excluded on purpose: it is the live map state this side already
    holds, not something the binder disclosed.
    """
    return bool(
        decision.resumed_key is not None
        or decision.refusal is not None
        or decision.settle != SETTLE_NOTHING
        or decision.described is not None
        or decision.adopt_key
        or decision.adopt_title
    )


async def refused_resume_is_restricted(
    native_session_key: str,
    *,
    resolve: Callable[[], Awaitable[RoutingDecision]],
    is_restricted: Callable[[str], Awaitable[bool]],
) -> bool:
    """Resolve every possible resume target before persisting a refused message.

    A routing refusal can carry the expected, observed, or adopted session even
    when ``resumed_key`` is empty. Check all of them plus the native key so an
    update-pause spool cannot persist content belonging to a temporary or
    incognito conversation. Any resolution failure denies persistence: losing
    one restart notice is reversible, while writing restricted content is not.
    """
    try:
        decision = await resolve()
        if decision.observed is not None and decision.observed.ambiguous:
            return True
        candidates = (
            native_session_key,
            decision.resumed_key,
            decision.adopt_key,
            decision.described.key if decision.described is not None else None,
            decision.observed.key if decision.observed is not None else None,
        )
        seen: set[str] = set()
        for candidate in candidates:
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            if await is_restricted(candidate):
                return True
    except Exception:
        logger.warning(
            "resume: could not resolve refused callback privacy; denying persistence",
            exc_info=True,
        )
        return True
    return False


@dataclass(frozen=True)
class ResumeCopy:
    """The per-channel words in shared refusals.

    Only the command spellings differ between channels (``!sessions`` vs
    ``/sessions``), so they are DATA rather than a per-channel copy of each sentence --
    which is how two channels' wording drifts until one of them stops matching its own
    help text. ``conversation_noun`` names the thing the user is in, because "channel"
    is wrong for a Teams personal chat.
    """

    sessions_command: str
    unlink_command: str
    conversation_noun: str = "conversation"


class ResumeSurface(Protocol):
    """One conversation's picker surface, with its address already bound.

    The address is bound at CONSTRUCTION, which is what keeps every channel id, chat
    id and conversation id out of this module -- the same reason ``ReceiptSurface``
    exists. A channel implements its own rendering and exact wording.
    """

    #: Durable conversation identity for the expectation store. This can be
    #: narrower than ``ChannelLink.channel_id`` (for example a forum Topic).
    expectation_id: str
    owner_refusal: str
    choice_owner_refusal: str
    choice_expired: str
    choice_missing: str
    choice_expectation_failed: str
    choice_claim_lost: str
    choice_binding_failed: str

    def display_safe(self, text: str, max_chars: int) -> str:
        """Redact + neutralize + budget *text* for THIS channel's rendering."""

    def no_choices(self, query: str) -> str:
        """The exact empty-result message for a listing or search."""

    def picker_heading(self, query: str, total: int) -> str:
        """The exact text accompanying a picker with *total* eligible sessions."""

    def choice_success(self, choice: SessionChoice) -> str:
        """The exact successful-resume settlement for *choice*."""

    async def post_picker(
        self, heading: str, nonce: str, choices: tuple[SessionChoice, ...]
    ) -> str:
        """Post the picker; return an opaque message id (empty when unknown)."""

    async def settle_picker(self, message_id: str, text: str) -> bool:
        """Replace a posted picker with *text* and NO controls. False if it failed."""

    async def say(self, text: str) -> None:
        """Post one plain message (a refusal, an empty-result notice)."""


def history_dashboard_key(raw_key: object) -> str | None:
    """Restore the canonical dashboard session key from a history row, or None.

    A transcript stem is not always the session key: the same session can appear as
    ``dashboard:<slot>`` or as the file-stem form ``dashboard_<slot>``, and a row from
    some other surface is not resumable by the default resolver.

    The stem prefix is stripped in a LOOP, not once: a re-archived transcript can carry
    it stacked (``dashboard_dashboard_<slot>``), and stripping one layer would bind
    ``dashboard:dashboard_<slot>`` -- a key no session has, so the resume silently
    attaches to nothing.
    """
    key = str(raw_key or "")
    if key.startswith("dashboard:"):
        return key
    if key.startswith("dashboard_"):
        while key.startswith("dashboard_"):
            key = key[len("dashboard_") :]
        return f"dashboard:{key}" if key else None
    return None


def native_generation_bucket(key: str) -> str:
    """Return the durable DM bucket for a trusted canonical session key."""
    parsed = split_dm_session_key(key)
    return parsed[0] if parsed is not None else ""


def resumable_history_key(
    row: dict[str, Any],
    *,
    sessions: Any,
    native_key: str,
) -> str | None:
    """Resolve a dashboard or exact-same-bucket native history row.

    A native transcript stem is irreversible: agent and scope segments may
    contain underscores. Rows therefore require the session map's authoritative
    resolver; a zero-turn generation has no history row and nothing to recover.
    """
    dashboard_key = history_dashboard_key(row.get("key"))
    if dashboard_key is not None:
        return dashboard_key

    raw_key = str(row.get("key") or "")
    if not raw_key:
        return None
    resolve_stem = getattr(sessions, "channel_key_for_stem", None)
    candidate = str(resolve_stem(raw_key) or "") if callable(resolve_stem) else ""
    if not candidate or raw_key not in {candidate, transcript_stem(candidate)}:
        return None

    native_bucket = native_generation_bucket(native_key)
    candidate_bucket = native_generation_bucket(candidate)
    if not native_bucket or candidate_bucket != native_bucket:
        return None
    return candidate


def same_bucket_origin_keys(sessions: Any, link: ChannelLink, native_key: str) -> frozenset[str]:
    """Outbound mirror occupants that are generations of one native DM bucket."""
    native_bucket = native_generation_bucket(native_key)
    if not native_bucket:
        return frozenset()
    resolve_stem = getattr(sessions, "channel_key_for_stem", None)
    keys: set[str] = set()
    for stored_key in sessions.find_mirror_sessions(link):
        candidate = stored_key
        if stored_key.startswith("dashboard:") and callable(resolve_stem):
            candidate = str(resolve_stem(stored_key.removeprefix("dashboard:")) or "")
        if candidate and native_generation_bucket(candidate) == native_bucket:
            keys.add(stored_key)
    return frozenset(keys)


def _may_offer_filter(sessions: Any | None, native_key: str) -> Callable[[dict], bool]:
    """A cheap superset of the offer check below, for the meaning leg's cap.

    It runs on the search's worker thread, so it reads no session map: a dashboard
    row qualifies by its key, and with a native key a row whose transcript stem is
    that bucket's stem, or extends it after ``_``, the shape every generation of the
    bucket has. The loop in :func:`resolve_session_choices` still makes the
    authoritative check, so a row this admits by a stem fold collision is dropped
    there; what this prevents is ineligible sessions using up the leg's rows.
    """
    bucket = native_generation_bucket(native_key) if sessions is not None and native_key else ""
    bucket_stem = transcript_stem(bucket) if bucket else ""

    def may_offer(row: dict) -> bool:
        if is_incognito_transcript(row.get("memory_mode")):
            return False
        raw_key = str(row.get("key") or "")
        if history_dashboard_key(raw_key) is not None:
            return True
        if not bucket_stem:
            return False
        stem = transcript_stem(raw_key)
        return stem == bucket_stem or stem.startswith(bucket_stem + "_")

    return may_offer


async def resolve_session_choices(
    conv_log: Any,
    query: str,
    display_safe: Any,
    *,
    limit: int = PICKER_LIMIT,
    fetch_limit: int = SEARCH_FETCH_LIMIT,
    sessions: Any | None = None,
    native_key: str = "",
) -> tuple[list[SessionChoice], int, str]:
    """The offerable sessions for *query* (newest-first when blank), the total, and a note.

    The note is ``""`` unless the content search's scan window left older sessions
    unsearched or the meaning index is still being built, in which case it says so
    in one line the picker shows beside the choices or the empty-result message.

    Reuses the SAME search the dashboard uses (``search_sessions``): it matches message
    CONTENT with a title boost and length-normalised ranking, so a phrase the user
    remembers from the CONVERSATION finds the session. A title-only filter here would
    miss exactly that case, and would be a second search implementation free to drift
    from the dashboard's ranking.

    Order is already meaningful -- ``search_sessions`` returns best-scored first,
    ``list_sessions`` newest first -- so it is never re-sorted.

    With no native key, only dashboard sessions are admitted. A channel passes its
    canonical native key and session map to include exact-same-bucket generations;
    eligibility remains centralized here so privacy filtering, ordering and display
    budgets do not drift between picker implementations.

    Raises whatever the history layer raises; the caller decides what to tell the user.
    """
    normalized = " ".join(query.split())
    coverage_note = ""
    if normalized:
        rows = await asyncio.to_thread(
            conv_log.search_sessions,
            query,
            fetch_limit,
            meaning_accept=_may_offer_filter(sessions, native_key),
            # An incognito transcript is never offered, so it takes no window slot.
            visible_only=True,
        )
        # Read before the title fallback below can replace the rows: the content
        # search is what the window bounded, whatever the fallback then finds.
        coverage_note = " ".join(
            note for note in (search_coverage_note(rows), semantic_coverage_note(rows)) if note
        )
        # Off the loop too: the parse may ask the Chinese dictionary, whose first
        # use loads it.
        needles, phrase, floor = await asyncio.to_thread(parse_search_query, normalized)
        # A Chinese run split into dictionary words counts as many words, as its
        # characters always did, so a one-word query such as "内存" keeps the
        # title fallback it had before the split.
        multi_word = [n.text for n in needles if n.required] != [phrase] or any(
            n.word for n in needles
        )
        # A title-only match cannot prove excluded text is absent from content,
        # so queries with exclusions cannot use this fallback. Rows the meaning leg
        # alone found do not count as hits: the leg returns its nearest sessions for
        # any query, so they would keep a typed title from ever being looked up.
        text_hit = any(isinstance(row, dict) and row.get("match", "text") == "text" for row in rows)
        if not text_hit and multi_word and not any(needle.excluded for needle in needles):
            # search_sessions matches multi-word queries needle-wise, so out-of-order
            # words DO resolve. What it cannot reach is a session older than its scan
            # window, so this unbounded TITLE match is the last resort for a long-lived
            # install -- only on zero text hits, so the shared search stays authoritative
            # and two rankers never run in parallel. The gate comes from the SAME parse
            # (needles_match_text), not a second whitespace tokenization: a spaceless
            # CJK query has no spaces to split on, so a word-count test never fired for
            # it and the fallback demanded the literal title substring.
            listed = await asyncio.to_thread(conv_log.list_sessions_indexed)
            titled = [
                row
                for row in listed
                if isinstance(row, dict)
                and needles_match_text(
                    needles, " ".join(fold_text(str(row.get("title") or "")).split()), floor
                )
            ]
            # Title matches lead; the meaning rows follow them, each session once.
            named = {row.get("key") for row in titled}
            rows = titled + [
                row for row in rows if isinstance(row, dict) and row.get("key") not in named
            ]
    else:
        rows = await asyncio.to_thread(conv_log.list_sessions_indexed)

    eligible: list[SessionChoice] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        # An incognito transcript is never offered: resuming it would copy a
        # deliberately unpersisted conversation into a channel that does persist.
        if is_incognito_transcript(row.get("memory_mode")):
            continue
        if sessions is not None and native_key:
            key = resumable_history_key(row, sessions=sessions, native_key=native_key)
        else:
            key = history_dashboard_key(row.get("key"))
        if key is None or key in seen:
            continue
        seen.add(key)
        raw_title = str(row.get("title") or key.removeprefix("dashboard:"))
        title = display_safe(" ".join(raw_title.split()), TITLE_LIMIT) or "Untitled session"
        eligible.append(SessionChoice(key=key, title=title, related=row.get("match") == "meaning"))
    return eligible[:limit], len(eligible), coverage_note


@dataclass
class _Picker:
    owner_id: str
    message_id: str
    created_at: float
    choices: tuple[SessionChoice, ...]


class PickerRegistry:
    """Posted pickers, keyed by a per-picker nonce.

    The nonce is what makes a stale press unusable: a picker still on screen from a
    previous run names indexes that are live again for a DIFFERENT session list, and
    resuming the wrong session is exactly the mis-route this subsystem exists to
    prevent. Bounded by TTL and by count, so a user who runs the command repeatedly
    without pressing anything cannot grow it without limit.
    """

    def __init__(self) -> None:
        self._pickers: dict[str, _Picker] = {}

    def __len__(self) -> int:
        return len(self._pickers)

    def purge(self) -> None:
        cutoff = time.monotonic() - PICKER_TTL_SECS
        for nonce, picker in list(self._pickers.items()):
            if picker.created_at < cutoff:
                self._pickers.pop(nonce, None)
        if len(self._pickers) >= PICKER_REGISTRY_MAX:
            oldest = sorted(self._pickers, key=lambda key: self._pickers[key].created_at)
            for nonce in oldest[: len(self._pickers) - PICKER_REGISTRY_MAX + 1]:
                self._pickers.pop(nonce, None)

    def drop_for(self, owner: str) -> None:
        """Retire this owner's earlier pickers, so only the newest list is live."""
        for nonce, picker in list(self._pickers.items()):
            if picker.owner_id == owner:
                self._pickers.pop(nonce, None)

    @staticmethod
    def mint() -> str:
        """A nonce for a picker about to be posted.

        Separate from :meth:`register` because the widget has to CARRY the nonce, so it
        must exist before the post whose message id the registration needs. The token
        itself comes from the shared minter -- a picker press and an approval press are
        the same hazard (a control left in a chat from an earlier list), so there is no
        reason for a second generator with its own alphabet and its own entropy.
        """
        return new_approval_nonce()

    def register(
        self, nonce: str, owner: str, message_id: str, choices: tuple[SessionChoice, ...]
    ) -> None:
        """Record a posted picker. ``owner`` is whatever identity the channel scopes by."""
        self._pickers[nonce] = _Picker(
            owner_id=owner,
            message_id=message_id,
            created_at=time.monotonic(),
            choices=choices,
        )

    def take(self, nonce: str, index: int, owner: str, message_id: str) -> SessionChoice | None:
        """Consume one choice, or None when the press must not resolve.

        Every mismatch answers None rather than raising: an expired nonce, a different
        owner, a press on a different message, and an out-of-range index are all "this
        press does nothing", and the caller tells the user so. ``message_id`` is checked
        as well as the nonce, so a press cannot be replayed against a DIFFERENT posting
        of the same list. Consumed on success, so a double-press cannot resume twice.
        """
        self.purge()
        picker = self._pickers.get(nonce)
        if picker is None:
            return None
        if picker.owner_id != owner or picker.message_id != message_id:
            return None
        if index < 0 or index >= len(picker.choices):
            return None
        self._pickers.pop(nonce, None)
        return picker.choices[index]


class SessionBinder:
    """The binding half: conflicts, inbound routing, settlement and release.

    One per channel, holding that channel's durable expectation store. Every method is
    address-shaped only through ``link`` -- a :class:`ChannelLink` the caller builds --
    so no channel id type reaches this class.
    """

    def __init__(self, sessions: Any, *, channel_type: str, copy: ResumeCopy) -> None:
        self.sessions = sessions
        self.channel_type = channel_type
        self.copy = copy
        self._expectations = ResumeExpectations(channel_type)
        #: Optional ``(text, max_chars) -> str`` the channel supplies so a title this
        #: class quotes back is redacted and neutralized the way that channel renders.
        self.title_display: Any | None = None
        # Serialises this channel's OWN picker. It deliberately does not cover a
        # dashboard mirror write or another channel's link command, which is why
        # `binding_conflict` is re-evaluated immediately before every write.
        self.lock = asyncio.Lock()

    # -- reads ---------------------------------------------------------------
    def resolve_inbound(self, link: ChannelLink) -> InboundResolution:
        """Resolve this conversation's inbound owner, keeping "none" and "many" apart."""
        owners = self.sessions.inbound_mirror_owners(link)
        if len(owners) == 1:
            ((key, releasing),) = owners.items()
            return InboundResolution(key=key, ambiguous=False, releasing=releasing)
        if owners:
            logger.error(
                "%s resume: ambiguous inbound bindings for a conversation; routing denied",
                self.channel_type,
            )
            return InboundResolution(key=None, ambiguous=True)
        return InboundResolution(key=None, ambiguous=False)

    def resumed_session(self, link: ChannelLink) -> str | None:
        """Exactly one inbound-enabled binding, failing closed on duplicates."""
        return self.resolve_inbound(link).key

    def binding_conflict(self, key: str, title: str, link: ChannelLink) -> str | None:
        """A refusal when *key* must not be bound to *link*, else None.

        Evaluated TWICE per resume: once for fast feedback, and again immediately
        before the write. The second call is load-bearing -- :attr:`lock` only
        serialises this channel's own picker, while a dashboard mirror link or another
        channel's link command takes no such lock and either can claim this session, or
        this conversation, during the awaited round trip in between. Without the
        re-check those newer bindings are silently overwritten.
        """
        existing = self.sessions.get_mirror_link(key)
        if existing is not None and existing != link:
            return (
                f"🧵 This session is already active on "
                f"{existing.channel_type.title()}. Unlink it there first."
            )
        if key in self.sessions.find_mirror_sessions(link, inbound_only=True):
            return f"🧵 Already active here: {title}"
        occupants = [
            candidate for candidate in self.sessions.find_mirror_sessions(link) if candidate != key
        ]
        if occupants:
            # The unlink command clears every binding at this location by value --
            # resumed sessions and outbound dashboard mirrors alike -- so one
            # instruction is always followable from inside the conversation.
            return (
                f"⚠️ This {self.copy.conversation_noun} is already attached to another "
                f"session. Run `{self.copy.unlink_command}` first."
            )
        return None

    # -- expectations --------------------------------------------------------
    @property
    def expectations(self) -> ResumeExpectations:
        """The durable record store, for the channel's own attach path."""
        return self._expectations

    def _described(self, expected: ResumeExpectation) -> str:
        return self.display_title(expected.title or expected.key)

    def display_title(self, title: str) -> str:
        """A title as a notice should quote it.

        Defaults to a plain budget; a channel whose rendering needs redaction or
        mention-defusing sets :attr:`title_display` to its own ``display_safe``.
        """
        if self.title_display is not None:
            return self.title_display(title, TITLE_LIMIT)
        return title[:TITLE_LIMIT]

    # -- routing -------------------------------------------------------------
    def _storage_refused(
        self, why: str, observed: InboundResolution | None = None
    ) -> RoutingDecision:
        """Refuse rather than route on an unreadable store.

        Routing anyway attaches the turn to a binding whose later loss nothing can
        detect, which splits one conversation's history in two without a report.
        """
        logger.warning(
            "%s resume: %s; refusing rather than routing undetectably",
            self.channel_type,
            why,
            exc_info=True,
        )
        return RoutingDecision(
            refusal=(
                f"🔗 Can't read or save which session this {self.copy.conversation_noun} "
                "is linked to, so your message was NOT processed. This needs an operator "
                f"to repair the gateway's expectation store; `{self.copy.sessions_command}` "
                "still lists sessions, but a reattachment cannot be saved until it is."
            ),
            settle=SETTLE_NOTHING,
            observed=observed,
        )

    async def route(
        self, conversation_id: str, link: ChannelLink, title_of: Any
    ) -> RoutingDecision:
        """Decide where one inbound message runs, or why it does not run at all.

        The store read comes FIRST and the session map AFTER it, so the live binding is
        never older than the record it is compared against; any further await
        revalidates -- a move before the bootstrap record refuses outright, one after it
        restarts, an exhausted budget refuses.
        """
        for _ in range(_MAX_ROUTE_ATTEMPTS):
            try:
                expected = await self._expectations.get(conversation_id)
            except ExpectationStoreError:
                return self._storage_refused("cannot read the store")
            resolution = self.resolve_inbound(link)
            if resolution.ambiguous:
                return RoutingDecision(
                    refusal=(
                        f"🔗 Ambiguous link: this {self.copy.conversation_noun} is claimed "
                        "by more than one session, so it cannot be resumed and your "
                        f"message was NOT processed. Run `{self.copy.unlink_command}` to "
                        f"release them, then `{self.copy.sessions_command}` to reattach."
                    ),
                    settle=SETTLE_NOTHING,
                    observed=resolution,
                )
            if resolution.releasing:
                return self._changing_refusal(resolution)
            if resolution.key is None:
                if expected is None or expected.retired:
                    return RoutingDecision()
                return RoutingDecision(
                    refusal=(
                        f"🔗 Detached: this {self.copy.conversation_noun} is no longer "
                        f'linked to "{self._described(expected)}". Your message was NOT '
                        f"processed. Run `{self.copy.sessions_command}` to reattach, or "
                        "resend to continue in your own conversation."
                    ),
                    settle=SETTLE_CLEAR,
                    described=expected,
                    observed=resolution,
                )
            if expected is not None and not expected.retired and expected.key == resolution.key:
                return RoutingDecision(resumed_key=resolution.key)

            title = await title_of(resolution.key)
            if self.resolve_inbound(link) != resolution:
                break
            if expected is None:
                try:
                    await self._expectations.record(conversation_id, resolution.key, title)
                except ExpectationStoreError:
                    return self._storage_refused("could not record the binding", resolution)
                if self.resolve_inbound(link) != resolution:
                    continue
                return RoutingDecision(resumed_key=resolution.key)
            return RoutingDecision(
                refusal=(
                    f'🔗 Now linked to "{self.display_title(title)}" instead of '
                    f'"{self._described(expected)}". Your message was NOT processed. '
                    "Resend it to continue in the new conversation, or run "
                    f"`{self.copy.unlink_command}` to go back to your own."
                ),
                settle=SETTLE_ADOPT,
                described=expected,
                observed=resolution,
                adopt_key=resolution.key,
                adopt_title=title,
            )
        logger.warning(
            "%s resume: a conversation kept changing owner; refusing this message",
            self.channel_type,
        )
        return self._changing_refusal()

    def _changing_refusal(self, observed: InboundResolution | None = None) -> RoutingDecision:
        """Refuse one message without settling anything, so a resend is decided afresh."""
        return RoutingDecision(
            refusal=(
                f"🔗 This {self.copy.conversation_noun}'s link is changing right now, so "
                "your message was NOT processed. Send it again in a moment."
            ),
            settle=SETTLE_NOTHING,
            observed=observed,
        )

    async def settle(
        self, conversation_id: str, link: ChannelLink, decision: RoutingDecision
    ) -> None:
        """Apply a DELIVERED refusal, with version and live-owner guards.

        A detach becomes one durable retired marker: native routing can resume with no
        owner, while any owner racing that write still meets the retained evidence.
        """
        if decision.settle == SETTLE_NOTHING or decision.described is None:
            return
        if self.resolve_inbound(link) != decision.observed:
            logger.info(
                "%s resume: the conversation moved while the notice was in flight; "
                "leaving the record for the next message to re-decide",
                self.channel_type,
            )
            return
        if decision.settle == SETTLE_CLEAR:
            try:
                await self.sessions.aflush()
            except Exception:
                logger.warning(
                    "%s resume: detach durability failed", self.channel_type, exc_info=True
                )
                return
        try:
            if decision.settle == SETTLE_CLEAR:
                await self._expectations.retire_if(conversation_id, decision.described.version)
            elif decision.settle == SETTLE_ADOPT:
                await self._expectations.record_if(
                    conversation_id,
                    decision.described.version,
                    decision.adopt_key,
                    decision.adopt_title,
                )
        except ExpectationStoreError:
            # Unsettled, so the same refusal is owed again.
            logger.warning(
                "%s resume: could not settle the notice; the next message will be " "refused again",
                self.channel_type,
                exc_info=True,
            )

    async def release(self, conversation_id: str, link: ChannelLink, title_of: Any) -> str | None:
        """Drop this conversation's resumed binding. Returns the released key, or None.

        Raises :class:`ResumeReleaseError` when the removal could not be made durable:
        a cleared owner whose flush then failed would run natively in silence until the
        persisted binding revives on restart, splitting the conversation's history.
        """
        async with self.lock:
            seen = self.resolve_inbound(link)
            releasing = seen.key is not None or seen.ambiguous
            cleared: list[str] = []
            links_before: dict[str, ChannelLink] = {}
            nonces_before: dict[str, str] = {}
            if releasing:
                # Evidence BEFORE mutation, for the reason in the docstring.
                try:
                    expected = await self._expectations.get(conversation_id)
                    owner = seen.key or next(
                        iter(self.sessions.find_mirror_sessions(link, inbound_only=True)), None
                    )
                    if owner and (expected is None or expected.retired):
                        await self._expectations.record(
                            conversation_id, owner, await title_of(owner)
                        )
                except ExpectationStoreError as exc:
                    raise ResumeReleaseError("release evidence write failed") from exc
                # Which of the occupants accepted inbound, captured BEFORE the clear so a
                # rollback restores the shape that was there rather than a wider one:
                # granting inbound to a mirror that never had it would let this
                # conversation drive a session it was only observing.
                inbound_before = set(self.sessions.find_mirror_sessions(link, inbound_only=True))
                # Each occupant's OWN link, for the same reason: the location argument
                # matches these rows by value, but a row can carry more than its
                # location -- the peer it was admitted for (``ChannelLink.principal``)
                # and the gateway's admission over it. Restoring the bare argument
                # would put the binding back without that record, and every later
                # dashboard reply into the DM would be refused until it was re-linked.
                # The rows go back through ``restorable_link``: a rollback re-sets
                # rows it read from a store in-sandbox code can write, so a peer is
                # restored only under an admission that still verifies, and the
                # location alone otherwise. A row the store cannot read back is
                # restored from the argument, which carries the location alone.
                links_before = {
                    key: self.sessions.get_mirror_link(key) or link
                    for key in self.sessions.find_mirror_sessions(link)
                }
                nonces_before = {key: self.sessions.mirror_link_nonce(key) for key in links_before}
                # Free every co-located occupant, so unlink cannot leave an ambiguous
                # owner behind.
                cleared = self.sessions.clear_mirror_links_at(
                    link, reason=UNBIND_REASON_USER_UNLINK
                )
            try:
                await self.sessions.aflush()
            except Exception as exc:
                # The in-memory clear already happened, so without this the command
                # reports "not released" while the binding IS gone for this process: the
                # user's next message routes to their own session, which is the opposite
                # of what they were just told. Put it back, then raise -- a release that
                # could not be made durable must change nothing.
                for key in cleared:
                    try:
                        # Ownership: this rollback owns a CLEAR, so it puts a row
                        # back only where the row it removed -- the entry's own
                        # ``mirror`` field -- is still absent. A mirror another
                        # writer stored during the failed flush is deliberate newer
                        # state, not this transaction's work. Judged on that field
                        # alone: ``get_mirror_link`` also answers for bindings this
                        # clear never touched (a Slack link synthesized from a
                        # surviving thread id, the legacy row it falls back to), and
                        # on such a slot it would read as "still bound" and skip the
                        # very restore this rollback promised.
                        if self.sessions.has_mirror_row(key):
                            logger.info(
                                "%s resume: leaving a newer binding for %s in place after a "
                                "failed release flush",
                                self.channel_type,
                                key,
                            )
                            continue
                        self.sessions.set_mirror_link(
                            key,
                            restorable_link(key, links_before.get(key, link)),
                            accepts_inbound=key in inbound_before,
                            reason=UNBIND_REASON_USER_UNLINK,
                            nonce=nonces_before.get(key),
                        )
                    except Exception:
                        # Nothing further to try: the refusal is already being raised, and
                        # a key that cannot be re-claimed is one another writer took in the
                        # meantime, which is a live binding rather than a lost one.
                        logger.warning(
                            "%s resume: could not restore binding %s after a failed flush",
                            self.channel_type,
                            key,
                            exc_info=True,
                        )
                logger.warning(
                    "%s resume: binding release was not durable", self.channel_type, exc_info=True
                )
                raise ResumeReleaseError("session-map flush failed") from exc
            if releasing:
                logger.info(
                    "%s: released resumed session %s (cleared bindings: %s)",
                    self.channel_type,
                    seen.key or "(ambiguous)",
                    ", ".join(cleared) or "none",
                )
            try:
                # Retire on the version CAS alone: an owner racing the flush is a NEW
                # attachment that must meet retired evidence and be announced, while a
                # newer picker record already wins by version. Gating on a live owner
                # would let a same-key rebind ride the stale record in silence.
                expected = await self._expectations.get(conversation_id)
                if expected is not None and not expected.retired:
                    await self._expectations.retire_if(conversation_id, expected.version)
            except ExpectationStoreError:
                logger.warning(
                    "%s resume: could not retire the released record; one stale detach "
                    "notice may follow",
                    self.channel_type,
                    exc_info=True,
                )
        return seen.key or (cleared[0] if cleared else None)


class SessionResumeController:
    """Own the session picker and bind transaction for every resume surface."""

    def __init__(
        self,
        sessions: Any,
        conv_log: Any | None,
        *,
        channel_type: str,
        copy: ResumeCopy,
        title_display: Any,
    ) -> None:
        self.sessions = sessions
        self.conv_log = conv_log
        self.channel_type = channel_type
        self.pickers = PickerRegistry()
        self.binder = SessionBinder(sessions, channel_type=channel_type, copy=copy)
        self.binder.title_display = title_display
        self.dashboard_state: object | None = None

    def push_slots(self) -> None:
        state = self.dashboard_state
        if state is None:
            return
        try:
            push = getattr(state, "push_slots_update", None)
            if callable(push):
                push()
        except Exception:
            logger.debug(
                "%s: slots push after binding change failed",
                self.channel_type,
                exc_info=True,
            )

    async def show_picker(
        self,
        surface: ResumeSurface,
        *,
        caller: str,
        picker_owner: str,
        is_owner: bool,
        query: str = "",
        native_key: str = "",
        choices: tuple[SessionChoice, ...] | None = None,
        still_owner: Callable[[], bool] | None = None,
    ) -> tuple[str, str] | None:
        """List eligible sessions and register only a picker that reached the surface.

        *choices*, when given, is the list to offer instead of the history search
        (a channel's ``!bot`` passes its Bots' threads); every other step is the
        same. *still_owner*, when given, re-asks the owner question right before
        the list is posted, for a channel whose owner can change while the listing
        is read. Returns ``(nonce, message_id)`` of the registered picker, else None.
        """
        operation = f"{self.channel_type}.sessions_data_access"
        if not is_owner:
            sel().log_api_access(
                caller=caller,
                operation=operation,
                outcome="denied",
                source=self.channel_type,
            )
            await surface.say(surface.owner_refusal)
            return None
        if self.conv_log is None:
            await surface.say("⚠️ Recent sessions are unavailable.")
            return None

        try:
            if choices is None:
                listed, total, coverage_note = await resolve_session_choices(
                    self.conv_log,
                    query,
                    surface.display_safe,
                    sessions=self.sessions,
                    native_key=native_key,
                )
            else:
                listed, total, coverage_note = list(choices[:PICKER_LIMIT]), len(choices), ""
        except Exception as exc:
            sel().log_api_access(
                caller=caller,
                operation=operation,
                outcome="error",
                source=self.channel_type,
                resources="0 sessions read",
                error=surface.display_safe(str(exc), 200),
            )
            logger.exception("%s sessions: history listing failed", self.channel_type)
            await surface.say("⚠️ Recent sessions are unavailable.")
            return None

        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="allowed",
            source=self.channel_type,
            resources=f"{len(listed)} sessions read",
        )
        # Plain text the surface did not write, so it passes the surface's own
        # display budget like any other shared line.
        note = f"\n{surface.display_safe(coverage_note, 200)}" if coverage_note else ""
        if not listed:
            await surface.say(surface.no_choices(query) + note)
            return None

        if still_owner is not None and not still_owner():
            sel().log_api_access(
                caller=caller,
                operation=operation,
                outcome="denied",
                source=self.channel_type,
            )
            await surface.say(surface.owner_refusal)
            return None
        self.pickers.purge()
        self.pickers.drop_for(picker_owner)
        nonce = self.pickers.mint()
        frozen = tuple(listed)
        message_id = await surface.post_picker(
            surface.picker_heading(query, total) + note,
            nonce,
            frozen,
        )
        if not message_id:
            return None
        self.pickers.register(nonce, picker_owner, message_id, frozen)
        return nonce, message_id

    async def choose(
        self,
        surface: ResumeSurface,
        *,
        caller: str,
        picker_owner: str,
        is_owner: bool,
        message_id: str,
        nonce: str,
        index: int,
        link: ChannelLink,
        replace_outbound_keys: frozenset[str] = frozenset(),
        still_owner: Callable[[], bool] | None = None,
    ) -> SessionChoice | None:
        """Consume one picker press and atomically claim its inbound binding.

        *still_owner*, when given, re-asks the owner question inside the commit,
        for a channel whose owner can change during the awaits before it: a pick
        whose presser stopped being the owner writes nothing.
        """
        if not is_owner:
            sel().log_api_access(
                caller=caller,
                operation=f"{self.channel_type}.session_resume_choice",
                outcome="denied",
                source=self.channel_type,
            )
            await surface.settle_picker(message_id, surface.choice_owner_refusal)
            return None

        choice = self.pickers.take(nonce, index, picker_owner, message_id)
        if choice is None:
            await surface.settle_picker(message_id, surface.choice_expired)
            return None
        if self.conv_log is None or not await asyncio.to_thread(
            self.conv_log.has_log,
            choice.key,
        ):
            await surface.settle_picker(message_id, surface.choice_missing)
            return None

        async with self.binder.lock:

            def conflict_and_displaced() -> tuple[str | None, list[str]]:
                conflict = self.binder.binding_conflict(choice.key, choice.title, link)
                if conflict is None or not replace_outbound_keys:
                    return conflict, []
                existing = self.sessions.get_mirror_link(choice.key)
                inbound = self.sessions.find_mirror_sessions(link, inbound_only=True)
                occupants = [
                    key for key in self.sessions.find_mirror_sessions(link) if key != choice.key
                ]
                # A channel adapter may identify its own native session generations
                # as replaceable. Every occupant must be in that explicit set: an
                # unrelated dashboard mirror is deliberate user state and cannot be
                # inferred from sharing the same destination.
                replaceable = occupants and set(occupants) <= replace_outbound_keys
                if (existing is None or existing == link) and not inbound and replaceable:
                    return None, occupants
                return conflict, []

            conflict, displaced = conflict_and_displaced()
            if conflict is not None:
                await surface.settle_picker(message_id, conflict)
                return None

            # Snapshot what this pick is about to overwrite. ``record`` replaces the
            # channel's expectation outright, so on a failed bind, retiring the
            # replacement is not a rollback: it leaves a DETACHED marker in place of the
            # ACTIVE record, and that record was the evidence a lost
            # link owes the user a notice. The next message would then route
            # natively and the notice would never be delivered.
            #
            # Guarded for the same reason the ``record`` call below is: the choice
            # has already been CONSUMED from the picker registry, so an escaping
            # store error would discard the press with no reply at all and leave
            # the button dead. A store this read cannot parse is also one the
            # write could not have trusted, so it settles fail-closed.
            try:
                prior = await self.binder.expectations.get(surface.expectation_id)
            except Exception:
                logger.warning(
                    "%s resume: could not read the expectation store for %s",
                    self.channel_type,
                    choice.key,
                    exc_info=True,
                )
                await surface.settle_picker(message_id, surface.choice_expectation_failed)
                return None

            try:
                expectation = await self.binder.expectations.record(
                    surface.expectation_id,
                    choice.key,
                    choice.title,
                )
            except Exception:
                # Path resolution can fail before the store normalizes an OSError.
                # Every persistence failure must settle fail-closed rather than leave
                # a live-looking picker whose binding never took effect.
                logger.warning(
                    "%s resume: the pick of %s did not take effect",
                    self.channel_type,
                    choice.key,
                    exc_info=True,
                )
                await surface.settle_picker(message_id, surface.choice_expectation_failed)
                return None

            async def retire_failed_expectation() -> None:
                """Undo this pick's expectation write, restoring what it displaced.

                Compare-and-set on the replacement's own version throughout, so a
                newer picker or dashboard record that landed meanwhile wins instead
                of being reverted to this pick's view.
                """
                try:
                    if prior is not None and not prior.retired:
                        # An ACTIVE record was displaced: put it back, so the
                        # refusal or adopt notice it owed is still owed.
                        await self.binder.expectations.record_if(
                            surface.expectation_id,
                            expectation.version,
                            prior.key,
                            prior.title,
                        )
                    else:
                        # Nothing meaningful to restore — no record, or an already
                        # detached one. A retired marker is the same "detached"
                        # state either way, so retiring is the faithful undo.
                        await self.binder.expectations.retire_if(
                            surface.expectation_id, expectation.version
                        )
                except Exception:
                    logger.warning(
                        "%s resume: could not undo failed expectation for %s",
                        self.channel_type,
                        choice.key,
                        exc_info=True,
                    )

            if not await surface.settle_picker(message_id, surface.choice_success(choice)):
                await retire_failed_expectation()
                return None

            conflict, displaced = conflict_and_displaced()
            if conflict is not None:
                await retire_failed_expectation()
                await surface.settle_picker(message_id, conflict)
                return None

            cleared: list[str] = []
            claimed = False
            # The exact row the commit stores (the link, signed when it names a
            # peer): the rollback undoes only a row that is still this one, whole.
            stored_row: ChannelLink | None = None
            selected_original: ChannelLink | None = None
            selected_nonce = ""
            selected_was_inbound = False
            late_conflict: str | None = None
            late_owner_refused = False
            # Each displaced occupant's OWN row, captured before it is cleared, so a
            # rollback puts back what stood there -- recorded peer and admission
            # verbatim, as ``restorable_link`` allows -- rather than this pick's link.
            displaced_before: dict[str, tuple[ChannelLink | None, str]] = {}

            # Both batches run in a WORKER THREAD. ``batched_save`` holds
            # ``session_map._MAP_LOCK`` across the block and rewrites the whole map
            # file on the way out, so leaving it on the loop stalls every task —
            # gateway, heartbeat and unrelated channels — on that disk write. The
            # map documents itself as callable from any thread, and off the loop its
            # writes are inline and synchronous, which is exactly what a
            # transactional batch needs.
            #
            # Each closure is deliberately await-free: the lock is per-thread
            # reentrant, so an await inside a batch would let another coroutine walk
            # into the critical section. ``self.binder.lock`` is still held around
            # both, so a second PICKER cannot interleave with this transaction.
            def commit_binding() -> None:
                nonlocal claimed, stored_row
                nonlocal selected_original, selected_nonce, selected_was_inbound
                nonlocal late_conflict, late_owner_refused
                with self.sessions.batched_save():
                    if still_owner is not None and not still_owner():
                        late_conflict = surface.choice_owner_refusal
                        late_owner_refused = True
                        return
                    # Re-derived INSIDE the lock, not reused from the loop. Anything
                    # read before this thread acquired ``_MAP_LOCK`` may already be
                    # stale: the dashboard and other channels bind without taking
                    # ``binder.lock``, so a rebind of a displaced session can land in
                    # that window. Acting on the loop-side view would clear a key
                    # whose newer, deliberate mirror we never saw.
                    conflict_now, displaced_now = conflict_and_displaced()
                    if conflict_now is not None:
                        late_conflict = conflict_now
                        return
                    selected_original = self.sessions.get_mirror_link(choice.key)
                    selected_nonce = self.sessions.mirror_link_nonce(choice.key)
                    selected_was_inbound = choice.key in self.sessions.find_mirror_sessions(
                        link, inbound_only=True
                    )
                    for displaced_key in displaced_now:
                        displaced_before[displaced_key] = (
                            self.sessions.get_mirror_link(displaced_key),
                            self.sessions.mirror_link_nonce(displaced_key),
                        )
                        if self.sessions.clear_mirror_link(
                            displaced_key, reason=UNBIND_REASON_ORIGIN_REBIND
                        ):
                            cleared.append(displaced_key)
                    # This commit is one of the two paths that may MINT a mirror
                    # admission (the dashboard link handler is the other): the pick
                    # was made by the conversation's authorized owner and binds this
                    # one session to this one location, so the link's recorded peer
                    # is signed for exactly that pair here, and the map stores the
                    # bytes verbatim. A key-named session's row is signed with or
                    # without a peer; a dashboard-born row naming none stays unsigned.
                    admitted = dataclasses.replace(
                        link, admission=sign_mirror_admission(choice.key, link) or None
                    )
                    self.sessions.set_mirror_link(choice.key, admitted, accepts_inbound=True)
                    claimed = True
                    stored_row = admitted

            def rollback_binding() -> None:
                # Conditional, for the same reason the commit re-derives: this runs
                # in a SECOND critical section, so between the two a rebind may have
                # taken either row. Undo only what still looks like this
                # transaction's own work; anything newer is deliberate state.
                #
                # Every row put back goes through ``restorable_link``: a rollback
                # re-sets rows it read from a store in-sandbox code can write, so it
                # must never be the path that turns an unverified peer into a trusted
                # one. A row whose admission verifies is restored verbatim; one that
                # does not is restored without its peer, refused at send.
                with self.sessions.batched_save():
                    current = self.sessions.get_mirror_link(choice.key)
                    # Whole-row identity, not location: a re-link that landed in
                    # between -- the same conversation under a refreshed admission,
                    # as after a signing-key rotation -- sits at this location too,
                    # and clearing it would put an obsolete row back in its place.
                    if (
                        claimed
                        and stored_row is not None
                        and current is not None
                        and current.same_row(stored_row)
                    ):
                        self.sessions.clear_mirror_link(
                            choice.key, reason=UNBIND_REASON_ORIGIN_REBIND
                        )
                        # A location check on purpose: the row that stood here
                        # before is restored only when the pick re-bound the same
                        # conversation; it never carries the pick's admission.
                        if selected_original is not None and selected_original == link:
                            self.sessions.set_mirror_link(
                                choice.key,
                                restorable_link(choice.key, selected_original),
                                accepts_inbound=selected_was_inbound,
                                reason=UNBIND_REASON_ORIGIN_REBIND,
                                nonce=selected_nonce,
                            )
                    for displaced_key in cleared:
                        if self.sessions.get_mirror_link(displaced_key) is None:
                            original, nonce = displaced_before[displaced_key]
                            original = original or ChannelLink(
                                link.channel_type,
                                channel_id=link.channel_id,
                                thread_id=link.thread_id,
                            )
                            self.sessions.set_mirror_link(
                                displaced_key,
                                restorable_link(displaced_key, original),
                                accepts_inbound=False,
                                reason=UNBIND_REASON_ORIGIN_REBIND,
                                nonce=nonce,
                            )

            try:
                await asyncio.to_thread(commit_binding)
            except Exception as exc:
                try:
                    # ``claimed``, ``cleared`` and both snapshots are read after the
                    # commit thread joined, so the awaited future is the barrier that
                    # publishes how far the failed transaction actually got.
                    await asyncio.to_thread(rollback_binding)
                except Exception:
                    logger.warning(
                        "%s resume: could not roll back failed binding for %s",
                        self.channel_type,
                        choice.key,
                        exc_info=True,
                    )
                await retire_failed_expectation()
                if isinstance(exc, ConversationOwnershipConflict):
                    logger.debug(
                        "%s resume: lost the claim race for this conversation",
                        self.channel_type,
                    )
                    await surface.settle_picker(message_id, surface.choice_claim_lost)
                else:
                    logger.exception("%s resume: failed to persist binding", self.channel_type)
                    await surface.settle_picker(message_id, surface.choice_binding_failed)
                return None
            if late_conflict is not None:
                # The re-check under the lock refused, so nothing was written.
                if late_owner_refused:
                    sel().log_api_access(
                        caller=caller,
                        operation=f"{self.channel_type}.session_resume_choice",
                        outcome="denied",
                        source=self.channel_type,
                    )
                await retire_failed_expectation()
                await surface.settle_picker(message_id, late_conflict)
                return None
            self.push_slots()

        sel().log_api_access(
            caller=caller,
            operation=f"{self.channel_type}.session_resume",
            outcome="allowed",
            source=self.channel_type,
            resources=choice.key,
        )
        return choice
