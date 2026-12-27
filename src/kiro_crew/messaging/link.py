"""Layer 3 -- namespaced channel linkage.

Session keys are namespaced as ``f"{channel_type}:{conversation_id}"`` so
keys never collide across channels. Legacy native-Slack sessions are keyed
by the bare ``thread_ts``; the helpers here provide the bidirectional
``bare <-> slack:`` shim used by ``SessionMap``.

Stdlib-only; imported by ``session_map`` (no import cycle).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from datetime import time as dt_time
from datetime import timedelta
from typing import Any

# ``SLACK_NAMESPACE`` and ``CHANNEL_SESSION_NAMESPACES`` are RE-EXPORTED from
# ``kiro_crew.constants``, which is their canonical home, because the roster has
# readers on both sides of an import cycle. This module is itself stdlib-only, but
# importing a name FROM it executes ``messaging/__init__.py`` first, which pulls in
# ``driver`` -> ``acp`` -> ``hooks``; since ``hooks`` -> ``webhooks`` ->
# ``validation`` is already an edge, a reader like ``validation`` would get a
# partially-initialized ``hooks``. Readers inside ``messaging`` and its dependents
# keep importing from here; readers outside it read ``constants`` directly.
#
# The semantics are documented at the definition. Summary: every session-key prefix
# a conversation started OUTSIDE the dashboard can carry, excluding the non-channel
# namespaces (``dashboard:``, ``cron:``, ``hook:``, ``subagent:``, ``channel:``).
# ``autonudge._CHANNEL_KEY_PREFIXES`` is a SEPARATE hand-kept copy, not a narrower
# one -- both hold the same 11 namespaces today. It answers a different question
# (does this key SHAPE belong to a channel rather than a dashboard slot), so do not
# assume the two have diverged, and do not assume they are kept in step either.
from kiro_crew.constants import CHANNEL_SESSION_NAMESPACES, SLACK_NAMESPACE
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: Slack ts format: ``"{epoch_seconds}.{microseconds}"`` -- pure digits + one dot.
#: Both runs are BOUNDED. Unbounded ``\d+`` on either side of the dot makes
#: ``fullmatch`` backtrack quadratically on a long all-digits string, and this
#: predicate is reached with keys that originate outside Slack (any caller
#: resolving a session key, including app backends restoring a saved
#: conversation), so the input is not guaranteed to be a real timestamp. A real
#: ts is 10 digits + 6; 20 each leaves an order of magnitude of headroom.
_SLACK_TS_RE = re.compile(r"\d{1,20}\.\d{1,20}")

#: Both separators a namespace can be followed by. A live session key uses ``:``;
#: ``ConversationLog.list_sessions()`` reports the persisted FILENAME STEM, where
#: ``history._safe_key`` has folded ``:`` to ``_`` — so a caller reading the
#: session index sees ``slack_1785370133.085469``. Callers must accept both, the
#: same way the dashboard restore path accepts ``dashboard:`` and ``dashboard_``.
_CHANNEL_SESSION_PREFIXES: tuple[str, ...] = tuple(
    f"{ns}{sep}" for ns in CHANNEL_SESSION_NAMESPACES for sep in (":", "_")
)


def _in_namespace(key: str, ns: str) -> bool:
    """True when *key* sits in namespace *ns*, in either separator spelling.

    Both separators must be accepted: a live session key uses ``:`` while the
    persisted filename stem uses ``_`` (see :data:`_CHANNEL_SESSION_PREFIXES`).
    This is the per-namespace form, for callers that need to know WHICH
    namespace matched; :data:`_CHANNEL_SESSION_PREFIXES` is the flattened
    equivalent for a yes/no over every CHANNEL namespace. Also called with the
    ``_TELEMETRY_LOCAL_PREFIXES`` names, which that tuple deliberately excludes.

    ``sel.py``'s audit-source attributor and ``context._runtime_display_name``
    spell the same pair separately, on a LOWERCASED key over a narrower set and
    with a ``"slack"`` fallback — do not consolidate them onto this helper.
    """
    return key.startswith((f"{ns}:", f"{ns}_"))


def is_channel_session_key(key: str) -> bool:
    """True when *key* is a session started on a messaging channel.

    Accepts both the live ``slack:<ts>`` form and the persisted ``slack_<ts>``
    filename stem (see :data:`_CHANNEL_SESSION_PREFIXES`).

    Used by the dashboard to decide which persisted sessions deserve a chat slot
    of their own. Unlike :func:`kiro_crew.autonudge.is_channel_key` (which
    answers "can this session be nudged?"), this covers EVERY channel transport,
    including the reply-token-bound ones.
    """
    return key.startswith(_CHANNEL_SESSION_PREFIXES)


def channel_namespace_of(key: str) -> str:
    """Return the channel namespace of *key*, or ``""`` if it is not a channel key."""
    for ns in CHANNEL_SESSION_NAMESPACES:
        if _in_namespace(key, ns):
            return ns
    return ""


#: Session key -> the channel conversations whose running turns drive it: a channel that
#: resumed a dashboard session runs its turns under that session's own key. In memory only.
_DRIVERS: dict[str, list[str]] = {}  # process-cache-ok: emptied as each driven turn ends


@contextmanager
def driving(session_key: str, channel_key: str) -> Iterator[None]:
    """While the block runs, the conversation of *channel_key* drives *session_key*.
    Nothing for an empty key."""
    if not session_key or not channel_key:
        yield
        return
    _DRIVERS.setdefault(session_key, []).append(channel_key)
    try:
        yield
    finally:
        held = _DRIVERS.get(session_key, [])
        if channel_key in held:
            held.remove(channel_key)
        if not held:
            _DRIVERS.pop(session_key, None)


def channel_driver(session_key: str) -> str:
    """The channel conversation key driving *session_key* now, or ``""``."""
    held = _DRIVERS.get(session_key)
    return held[-1] if held else ""


#: Non-channel session-key prefixes that still deserve their own telemetry label.
#: Kept in sync with the prefixes ``SessionManager`` mints; anything absent here
#: folds into ``"other"`` so an unrecognised key can never mint a metric series.
#:
#: ADDING A NAMESPACE: this tuple bounds telemetry label cardinality and nothing more,
#: so being absent from it is not a bug on its own — ``wf-unpooled`` and ``wf-worker``
#: are live session keys that are not listed here. But a namespace whose
#: transcripts reach disk also needs classifying at
#: ``dashboard/handlers/sessions_parts/history_reads.py::_MACHINE_NAMESPACES``, which
#: decides whether the Older-sessions pane presents it as a conversation. Unclassified
#: means VISIBLE there, so a new machine namespace silently repopulates that pane until
#: it is added.
_TELEMETRY_LOCAL_PREFIXES: tuple[tuple[str, str], ...] = (
    ("dashboard", "dashboard"),
    ("cron", "cron"),
    ("subagent", "subagent"),
    ("taskrunner", "taskrunner"),
    ("secretary", "secretary"),
    ("side", "side"),
    # A reply thread on a crewmate chat message (``dashboard/chat_threads.py``),
    # keyed ``thread:<slot>:<mid>``. Its own label, as ``side`` has, so thread
    # turns never fold into ``other``.
    ("thread", "thread"),
    ("wf-pool", "workflow_pool"),
    ("wf-author", "workflow_author"),
    # A workflow STAGE's own session (``wf:<run_id>:<n>``, built by
    # ``workflows/agent_exec.py``). Listed after the two ``wf-*`` namespaces
    # above and matched by ``_in_namespace`` on ``wf:``/``wf_`` only, so it
    # cannot absorb them. Without it every workflow turn reads as ``other``,
    # pooled with genuinely unrecognised key shapes — which is the one reading
    # this label set exists to keep separate.
    ("wf", "workflow"),
    # ``channel:`` is a namespace of its own (reply-token-bound sends), distinct
    # from the per-transport namespaces above.
    ("channel", "channel"),
    # A Bot's terminal chat runs under its own ``cli_chat:<run>`` key, bound to the
    # Bot's memory store; the plain run keeps the exact ``cli_chat`` key below.
    ("cli_chat", "cli"),
)

#: Exact keys for singleton sessions.
_TELEMETRY_EXACT_KEYS: dict[str, str] = {
    "_bg": "background",
    "_hb": "heartbeat",
    "_consolidate": "consolidation",
    # The CLI chat session's fixed key. Present so this function is a strict
    # SUPERSET of the labels ``validation.infer_use_case`` produced: the turn
    # histogram switched to this helper to gain the background surfaces, and
    # losing "cli" in the trade would have renamed an existing series to
    # "other" — a silent break dressed as a widening.
    "cli_chat": "cli",
}

#: A bare dashboard chat-slot key (``chat-12-1785445181``). The token row store
#: persists ``_ChatSlot.key``, which carries no namespace prefix, so the prefix
#: table above cannot see it — without this rule every dashboard turn read back
#: from that store classifies as ``other``. Anchored and digit-bound so an
#: arbitrary key that merely starts with "chat" is not absorbed.
_TELEMETRY_CHAT_SLOT_RE = re.compile(r"^chat-\d+-\d+$")

#: Every value :func:`telemetry_channel_of` can return. Metric attributes must
#: draw from a closed set — an unbounded label (a raw session key) would mint one
#: time series per conversation and blow up the metric store.
TELEMETRY_CHANNELS: frozenset[str] = frozenset(
    list(CHANNEL_SESSION_NAMESPACES)
    + [label for _, label in _TELEMETRY_LOCAL_PREFIXES]
    + list(_TELEMETRY_EXACT_KEYS.values())
    + ["unknown", "other"]
)


def telemetry_channel_of(key: str | None) -> str:
    """Classify *key* into the bounded canonical conversation-source label.

    Answers "who paid this cost" for latency instruments, which otherwise record
    a duration with no way to group it by where the conversation came from. The
    same closed classification is also a behavioral dispatch contract for callers
    that need to distinguish dashboard, channel, and non-interactive sessions;
    reclassifying a key shape is therefore an application behavior change, not a
    metrics-only refactor, and must preserve the pinned surface tests below.

    Returns a member of :data:`TELEMETRY_CHANNELS`: a transport namespace
    (``telegram``, ``slack``, …) for channel keys, a local label
    (``dashboard``, ``cron``, ``subagent``, …) for the rest, ``"unknown"`` when
    no key is available, and ``"other"`` for a key shape this function does not
    recognise. Never returns the key itself, so cardinality stays bounded no
    matter what a caller passes.
    """
    if not key:
        return "unknown"
    if key in _TELEMETRY_EXACT_KEYS:
        return _TELEMETRY_EXACT_KEYS[key]
    if runtime_fabric_on() and key.startswith("_consolidate-"):
        # A consolidation lane past the first; only the runtime fabric runs them.
        from kiro_crew.consolidation_gate import keys

        if key in keys():
            return _TELEMETRY_EXACT_KEYS["_consolidate"]
    ns = channel_namespace_of(key)
    if ns:
        return ns
    for prefix, label in _TELEMETRY_LOCAL_PREFIXES:
        if _in_namespace(key, prefix):
            return label
    if _TELEMETRY_CHAT_SLOT_RE.match(key):
        return "dashboard"
    # A BARE Slack thread_ts key, via the module's own predicate rather than a
    # fourth spelling of that shape. The rest of the system already treats such a
    # key as Slack (``canonical_key`` namespaces it), so labelling it ``other``
    # here would have contradicted them — and Slack is a live surface, so that
    # would have renamed a real series.
    if is_legacy_slack_key(key):
        return SLACK_NAMESPACE
    return "other"


@dataclass
class ChannelLink:
    """The inbound channel a session belongs to (its OWN channel).

    Distinct from the dashboard->Slack *mirror* binding, which stays behind
    ``SessionMap.get/set_slack_link`` and is NOT modeled here (guardrail G3).

    ``principal`` is the platform user id of the peer this conversation was
    authorized FOR, recorded by the writer that authorized it -- the dashboard's
    mirror-link handler, which resolves a ``user:<id>`` target into this very
    conversation, and a Discord ``!sessions`` pick, whose press arrives in the
    peer's own DM. ``None`` is "the writer could not name one" (an origin bind, a
    thread or room target), never an authorization of nobody. It exists for the
    per-send recipient check: a transport whose conversation id is unrelated to
    its roster identity (a Discord DM channel id against a user snowflake) can
    reach its roster only through a principal, and a dashboard-born session key
    names no peer to supply one.

    A key-named session's row (a channel-born key in the canonical grammar) is
    signed even when it records no peer: its key names the audience, and the
    admission ties the stored location to that key, so a ``channel_id`` rewritten
    to another allow-listed user's conversation fails to verify.

    A HINT on its own, and an admission once signed. The session map this rides
    in is writable by in-sandbox code, so the per-send recipient check hands a
    principal to the roster only when ``admission`` -- a MAC the gateway alone can
    mint over this session and this whole location, see
    :mod:`kiro_crew.mirror_admission` -- verifies for the row; a rewritten, moved
    or unsigned row is refused. The transport's own record of the conversation
    (``MessagingTransport.direct_peer_of``), when it has one, must agree as well.

    Both fields are excluded from equality on purpose. A link's identity is its
    LOCATION -- ``find_mirror_sessions``, the occupancy check and the binding
    nonce all match a binding by value -- and the principal describes who that
    location was admitted for, not where it is. Two links to one conversation are
    the same binding whether or not one of them recorded the peer. A rollback's
    OWNERSHIP guard is the one comparison that must not stop at the location: it
    asks whether the row it is about to undo is still the very row this
    transaction wrote, and a newer row at the same location carrying a refreshed
    admission (a re-link after a key rotation) is deliberate state, not its own
    work. Those guards use :meth:`same_row`, which compares the whole stored row.
    """

    channel_type: str
    channel_id: str | None = None
    thread_id: str | None = None
    principal: str | None = field(default=None, compare=False)
    admission: str | None = field(default=None, compare=False, repr=False)

    def same_row(self, other: object) -> bool:
        """Whole-row identity: the location AND the recorded peer AND its admission.

        For a rollback's ownership guard ("undo only what is still my own write").
        Location equality (``==``) deliberately ignores ``principal`` and
        ``admission`` so occupancy and nonce checks treat two links to one
        conversation as one binding; an ownership guard that stopped there would
        accept a newer same-location row with a different admission as its own,
        clear it, and put an obsolete row back in its place.
        """
        return (
            isinstance(other, ChannelLink)
            and self == other
            and self.principal == other.principal
            and self.admission == other.admission
        )

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "channel_type": self.channel_type,
            "channel_id": self.channel_id,
            "thread_id": self.thread_id,
        }
        # Each emitted only when recorded, so a link that names no peer and carries
        # no admission serializes exactly as one always has. A key-named session's
        # row carries an admission with no peer: its key names the peer, and the
        # admission binds the location to that key.
        if self.principal:
            d["principal"] = self.principal
        if self.admission:
            d["admission"] = self.admission
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ChannelLink":
        return cls(
            channel_type=d.get("channel_type", ""),
            channel_id=d.get("channel_id"),
            thread_id=d.get("thread_id"),
            principal=d.get("principal") or None,
            admission=d.get("admission") or None,
        )


def session_key(channel_type: str, conversation_id: str) -> str:
    """Build a namespaced session key, e.g. ``slack:123.456``."""
    return f"{channel_type}:{conversation_id}"


_CHANNEL_ID_PREFIX_RE = re.compile(r"^([a-z][a-z0-9_-]*):(.*)$", re.IGNORECASE)


def split_namespaced_channel_id(channel_id: str | None) -> tuple[str, str] | None:
    """Return ``(channel_type, target)`` for a ``<type>:<target>`` id, else None."""
    if not channel_id:
        return None
    match = _CHANNEL_ID_PREFIX_RE.match(channel_id)
    if not match:
        return None
    return match.group(1).lower(), match.group(2)


def binding_token(link: ChannelLink, nonce: str = "") -> str:
    """The opaque identity of one binding, as the dashboard's slots row carries it.

    A digest over the WHOLE binding -- channel type, the full conversation id,
    the thread id, and the binding's own persisted *nonce* -- so two threads in
    one Slack channel, or two channels that share a redacted six-character
    tail, are told apart, and so are two bindings to the SAME target made at
    different times. The slots projection mints it beside the row's redacted
    display tail; an unlink names it, and ``SessionMap.clear_mirror_link_if`` /
    ``clear_slack_link_if`` recompute it from the binding they hold and clear
    only on equality -- so a row drawn from a binding that has since been
    replaced never matches the replacement. The nonce is what makes that hold
    when the replacement is byte-identical: ``SessionMap`` mints one whenever a
    binding is created or its target changes and drops it with the binding, so
    unlink -> reconnect the same target yields a new token and a delayed unlink
    naming the old row is refused instead of deleting the new binding. A binding
    written before nonces existed has none, and its token digests the
    coordinates alone as it always did -- the binding that REPLACES it carries a
    nonce, which is all the guard needs. The channel id is normalized the way
    the row is -- a ``<type>:`` namespace matching the channel type is stripped
    -- so a Discord id stored namespaced and a bare one yield the same token.
    Opaque on purpose: the raw id and the nonce never reach the browser, and
    the digest is neither. Lives here, below the map, because the map is what
    compares it.
    """
    channel_type = (link.channel_type or "").lower()
    channel_id = link.channel_id or ""
    nested = split_namespaced_channel_id(channel_id)
    if nested and nested[0] == channel_type:
        channel_id = nested[1]
    parts = ["kirocrew-link-binding", channel_type, channel_id, link.thread_id or ""]
    if nonce:
        parts.append(nonce)
    material = "\0".join(parts)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


# ── Unbind reasons: why an inbound resume binding was lost ───────────────────
# The audited vocabulary, kept in this leaf module because both sides need it:
# ``SessionMap`` stamps it on the audit event and normalizes to it, and the
# transports that clear a binding pass it. Every clearing call site names one of
# these constants — a bare literal grows a spelling the audit cannot group by, so
# ``UNBIND_REASONS`` below is the closed set.

# No caller named a reason. Its appearance in the trail is itself the finding: it
# names a clearing path that has not been threaded yet.
UNBIND_REASON_UNSPECIFIED = "unspecified"

# The user asked for it in the conversation and got a reply there, so a notice
# would be an echo. The audit still happens; only the announcement is suppressed,
# and the suppressing side is the listener rather than the map.
UNBIND_REASON_USER_UNLINK = "user_unlink"

# The dashboard's mirror-unlink endpoint. The click happens on a surface the bound
# channel cannot see, so this is the reason the notice exists for.
UNBIND_REASON_DASHBOARD_UNLINK = "dashboard_unlink"

# A transport re-binding the conversation it is being read in as its own origin
# mirror, which displaces whatever binding that key held.
UNBIND_REASON_ORIGIN_REBIND = "origin_rebind"

# An explicit, irreversible session teardown; the entry and every binding on it go.
UNBIND_REASON_SESSION_DESTROYED = "session_destroyed"

# A whole-entry delete whose caller named no motive — the shape of the removal
# rather than its cause.
UNBIND_REASON_ENTRY_DELETED = "entry_deleted"

# ``SessionMap.prune`` collected the entry as stale: its native session file is
# gone and the entry held nothing that had to outlive it. Distinct from
# ``entry_deleted`` because nobody asked for this one — it is the map's own
# garbage collection, so a binding appearing under this reason says the STALE
# predicate let a live conversation through rather than that a caller removed it.
UNBIND_REASON_PRUNED_STALE = "pruned_stale"

#: The closed vocabulary. A reason outside this set is normalized to
#: ``unspecified`` at the map's choke point, so it can neither fragment the audit
#: trail nor reach the channel notice's phrasing map as a miss.
UNBIND_REASONS: frozenset[str] = frozenset(
    {
        UNBIND_REASON_UNSPECIFIED,
        UNBIND_REASON_USER_UNLINK,
        UNBIND_REASON_DASHBOARD_UNLINK,
        UNBIND_REASON_ORIGIN_REBIND,
        UNBIND_REASON_SESSION_DESTROYED,
        UNBIND_REASON_ENTRY_DELETED,
        UNBIND_REASON_PRUNED_STALE,
    }
)


# ── Canonical address parsing (RFC §9 rule 4: exactly ONE parser module) ──


@dataclass(frozen=True)
class ParsedSessionKey:
    """A conversational session key decomposed per the RFC §9 grammar.

    ``{surface}:{agent}:{chat_type}:{scope…}[:genN]`` — the first segment is
    the surface and is the routing authority (``ChannelTurn.channel_type``
    MUST equal it; the contract tests pin that a built DM key parses back to its
    channel type). ``scope`` is one or more
    segments carrying the transport's own topology; ``gen`` is the rotating
    generation (0 = bare bucket, no suffix).
    """

    surface: str
    agent: str
    chat_type: str
    scope: tuple[str, ...]
    gen: int = 0

    @property
    def bucket(self) -> str:
        """The durable bucket — the key with any generation suffix removed."""
        parts = [self.surface, self.agent, self.chat_type, *self.scope]
        return ":".join(parts)


_GEN_SUFFIX_RE = re.compile(r"^gen(\d+)$")


def parse_session_key(key: str) -> ParsedSessionKey | None:
    """Parse a canonical conversational key; ``None`` for anything else.

    Deliberately STRICT: only the §9 grammar parses. Legacy shapes — bare
    Slack ``thread_ts``, two-segment ``slack:<ts>``, ``dashboard:`` keys, the
    app-platform ``channel:{id}:{agent}`` prefix — return ``None`` rather than
    a wrong decomposition; they predate the grammar and their migration is
    explicitly out of scope (§9 accepted debts). Callers that must handle
    legacy keys keep using the prefix classifiers above.

    Consumers must treat a ``None`` as "not addressable by grammar", never as
    an error: the dispatch pipeline itself stays address-agnostic and does not
    call this (pinned in ``dispatch_contract.py`` docstrings).
    """
    if not key:
        return None
    segments = key.split(":")
    if len(segments) < 4:
        return None
    surface = segments[0]
    if surface not in CHANNEL_SESSION_NAMESPACES:
        return None
    gen = 0
    tail = segments[-1]
    m = _GEN_SUFFIX_RE.match(tail)
    if m is not None:
        gen = int(m.group(1))
        segments = segments[:-1]
        if len(segments) < 4:
            return None
    if any(not s for s in segments):
        return None  # an empty segment means a malformed key, not an address
    return ParsedSessionKey(
        surface=surface,
        agent=segments[1],
        chat_type=segments[2],
        scope=tuple(segments[3:]),
        gen=gen,
    )


def assert_colon_free(segment: str, *, what: str) -> str:
    """Enforce §9 rule 4 at BUILD time: segments must not contain ``:``.

    A colon inside a segment silently shifts every later segment during
    parsing — the address becomes wrong, not invalid. Builders call this so
    the corruption is impossible to construct rather than detected later.
    """
    if ":" in segment:
        raise ValueError(f"session-key {what} must not contain ':': {segment!r}")
    return segment


def is_legacy_slack_key(key: str) -> bool:
    """True iff ``key`` is a bare Slack ``thread_ts`` (un-namespaced)."""
    return bool(_SLACK_TS_RE.fullmatch(key))


def canonical_key(key: str) -> str:
    """Normalize a legacy bare Slack ``thread_ts`` key to ``slack:<thread>``.

    Non-legacy keys (``dashboard:``, ``channel:``, ``slack:``, ...) pass
    through unchanged.
    """
    if is_legacy_slack_key(key):
        return f"{SLACK_NAMESPACE}:{key}"
    return key


def legacy_key(key: str) -> str | None:
    """Return the bare ``thread_ts`` for a ``slack:<thread>`` key, else None."""
    prefix = f"{SLACK_NAMESPACE}:"
    if key.startswith(prefix):
        rest = key[len(prefix) :]
        if is_legacy_slack_key(rest):
            return rest
    return None


# ── DM session-key model (two-level: stable bucket + rotating generation) ──

#: dmScope values controlling how direct messages map to session buckets.
DM_SCOPE_PER_CHANNEL_PEER = "per-channel-peer"
DM_SCOPE_UNIFIED = "unified"
#: Default isolates by ``(channel, user)`` so the same person on two channels
#: stays separate; ``unified`` opts into one shared bucket per agent.
DEFAULT_DM_SCOPE = DM_SCOPE_PER_CHANNEL_PEER


def split_dm_session_key(key: str) -> tuple[str, int] | None:
    """Return ``(bucket, generation)`` for a canonical DM session key.

    The strict RFC parser owns normal channel keys. ``dm_scope=unified`` uses
    the shorter ``unified:{agent}[:genN]`` shape, so this helper recognizes only
    that one named exception. Keeping both shapes beside the key builder avoids
    copying generation grammar into picker or persistence code.
    """
    parsed = parse_session_key(key)
    if parsed is not None:
        return parsed.bucket, parsed.gen

    segments = key.split(":")
    if len(segments) == 2 and segments[0] == DM_SCOPE_UNIFIED and segments[1]:
        return key, 0
    if (
        len(segments) == 3
        and segments[0] == DM_SCOPE_UNIFIED
        and segments[1]
        and (match := _GEN_SUFFIX_RE.match(segments[2])) is not None
    ):
        return ":".join(segments[:2]), int(match.group(1))
    return None


def session_key_agent(key: str) -> str:
    """The agent a channel conversation's *key* was built under, ``""`` when it names none.

    Both shapes :func:`build_dm_session_key` writes hold it as the second segment.
    """
    split = split_dm_session_key(key)
    return split[0].split(":")[1] if split else ""


#: ``direct`` (1:1 DM) is the baseline; ``forum`` keys a Telegram supergroup
#: forum Topic ``(chat_id, thread_id)`` to its own session (Slack-thread style).
#: ``direct_topic`` keys a Telegram *private-chat* forum Topic
#: ``(chat_id, thread_id)`` to its own session: it is still a 1:1 DM with one
#: allow-listed user (so it keeps the owner/token-guard side of ``direct``), but
#: it is per-topic isolated and must never collapse under ``dm_scope=unified``
#: -- the same isolation ``forum`` has, for a different reason (not a shared
#: space, but still several parallel conversations the user split apart). See
#: ``docs/system-specs/modules/messaging.md`` and ``session.md``.
CHAT_TYPE_DIRECT = "direct"
CHAT_TYPE_FORUM = "forum"
CHAT_TYPE_PRIVATE_TOPIC = "direct_topic"


def build_dm_session_key(
    channel: str,
    agent: str,
    user: str,
    *,
    gen: int = 0,
    dm_scope: str = DEFAULT_DM_SCOPE,
    chat_type: str = CHAT_TYPE_DIRECT,
) -> str:
    """Build a DM session key from a stable bucket + a rotating generation.

    The canonical shape is channel-first, ``{channel}:{agent}:{chatType}:{user}``,
    with an optional ``:gen{N}`` suffix. The bucket (everything before the
    suffix) is durable -- channel links and history hang off it -- while the
    generation rotates on reset (``/new``, idle, daily) to start a fresh
    transcript without discarding the bucket. Generation 0 is the bare bucket
    (no suffix).

    ``dm_scope``:
      * ``per-channel-peer`` (default) -- one bucket per ``(channel, user)``, so
        the same person on Telegram vs WeCom stays isolated.
      * ``unified`` -- direct (1:1) DMs collapse into a single ``unified:{agent}``
        bucket for cross-surface continuity (channel and user drop out of the
        key). Applies ONLY to the baseline ``direct`` chat_type: an *isolated*
        route -- a group forum Topic (``CHAT_TYPE_FORUM``) or a private-chat
        forum Topic (``CHAT_TYPE_PRIVATE_TOPIC``) -- ALWAYS keeps its full
        ``{channel}:{agent}:{chat_type}:{user}`` bucket regardless of dm_scope.
        For ``forum`` the reason is exposure: private DM content can never
        collapse into a shared group Topic. For ``direct_topic`` the reason is
        different -- a private topic is NOT a shared space, it is still a 1:1 DM
        -- but the outcome must be the same: collapsing it would merge every
        topic back into one bucket and undo the per-topic split the user asked
        for. Only ``CHAT_TYPE_DIRECT`` (the threadless General DM) collapses.

    An unrecognized ``dm_scope`` falls back to per-channel-peer (safe isolation)
    rather than raising, so a hand-edited config can never crash dispatch.

    The ``agent`` is part of the durable bucket by design: a different agent is a
    different assistant/context, so switching the configured agent intentionally
    starts a fresh session rather than replaying another agent's history. The
    Telegram/WeCom DM channels carry no prior persisted history to migrate, so
    this key shape applies to them directly; the legacy bare-thread Slack keys
    keep their compatibility shim (see ``canonical_key``) untouched.
    """
    if dm_scope == DM_SCOPE_UNIFIED and chat_type == CHAT_TYPE_DIRECT:
        bucket = f"{DM_SCOPE_UNIFIED}:{assert_colon_free(agent, what='agent')}"
    else:
        # ``user`` is a SCOPE PATH, not a single segment: telegram forum routes
        # pass "{chat_id}:{thread}" here, which §9 rule 2 blesses as two scope
        # segments (hierarchy depth lives in the scope). So the colon-free rule
        # applies to its SUB-segments (none may be empty), not to the whole.
        if ":" in user and any(not s for s in user.split(":")):
            raise ValueError(f"session-key scope path has an empty segment: {user!r}")
        bucket = ":".join(
            (
                assert_colon_free(channel, what="channel"),
                assert_colon_free(agent, what="agent"),
                assert_colon_free(chat_type, what="chat_type"),
                user,
            )
        )
    return f"{bucket}:gen{gen}" if gen else bucket


def legacy_dashboard_mirror_key(channel_session_key: str) -> str:
    """The pre-unification key a channel conversation's mirror link was stored under.

    A channel conversation's dashboard turns now run under the channel session
    key itself, so that key is where its mirror binding belongs and where the
    turn path reads it back. Bindings created before that unification live on
    ``"dashboard:" + history._safe_key(channel_session_key)`` — the runtime key
    of the derived slot that owned the conversation under the earlier scheme.

    Retained for compat only: reads and clears fall back to this spelling
    (``SessionMap._mirror_key``) so a link a user set earlier still resolves,
    and the in-channel ``/link`` / ``/unlink`` handlers clear it so a stale row
    cannot outlive a rebind. Never write a new binding here.
    """
    from kiro_crew.history import _safe_key

    return "dashboard:" + _safe_key(channel_session_key)


def release_conversation_location(
    sessions: Any,
    *,
    key: str,
    location: ChannelLink,
    channel: str,
) -> tuple[str, list[str]]:
    """Free a conversation's mirror LOCATION and shape the unlink reply.

    The in-channel unlink shared by the DM dispatchers. Key-addressed clears
    only reach rows spelled with the CURRENT session key, but the bindings
    that block a session resume at this conversation are matched by location
    value — a mirror row stranded under a rotated DM generation, or a
    dashboard session mirroring into the conversation, occupies the location
    while being unreachable by any spelling of *key*. Unlink means "nothing
    mirrors into this conversation": clear the conversation's own binding
    (current + legacy spelling), then sweep every binding targeting the exact
    *location*, so ✅ is only reported when the conversation is actually free.

    A swept key can belong to ANOTHER (dashboard) session — a cross-session
    write triggered by a one-word channel command — so the sweep is INFO-logged
    and the reply reports the count when more than one binding fell, rather
    than a bare ✅ that reads as "just yours".

    Returns ``(reply_text, swept_keys)``. A non-empty sweep is the caller's
    cue to refresh any dashboard projection of the cleared bindings.

    The three clears are ONE critical section and one whole-map write: they are
    one user-visible action ("nothing mirrors here anymore"), and each of them
    would otherwise rewrite the entire map and be individually interruptible, so
    a failure or a concurrent writer partway through could leave the location
    half-freed while the reply already claimed ✅. Nesting is counted, so a
    caller that batches a wider sequence around this one (Telegram pairs it with
    the opt-out write) still gets a single write.
    """
    with sessions.batched_save():
        cleared = int(sessions.clear_mirror_link(key, reason=UNBIND_REASON_USER_UNLINK))
        cleared += int(
            sessions.clear_mirror_link(
                legacy_dashboard_mirror_key(key), reason=UNBIND_REASON_USER_UNLINK
            )
        )
        swept = sessions.clear_mirror_links_at(location, reason=UNBIND_REASON_USER_UNLINK)
    if swept:
        logger.info(
            "%s: unlink swept %d mirror binding(s) at this conversation: %s",
            channel,
            len(swept),
            ", ".join(swept),
        )
    cleared += len(swept)
    if cleared > 1:
        return f"✅ Unlinked ({cleared} bindings).", swept
    if cleared == 1:
        return "✅ Unlinked.", swept
    return "This conversation wasn't linked.", swept


def rebind_conversation_location(
    sessions: Any,
    *,
    key: str,
    location: ChannelLink,
    unlink_command: str,
) -> str:
    """Re-bind a conversation as its own mirror LOCATION and shape the link reply.

    The in-channel ``/link``, and the exact counterpart of
    :func:`release_conversation_location`: that one frees the location and returns
    the unlink reply, this one claims it and returns the link reply. Mirroring is
    automatic (:func:`bind_origin_mirror` re-asserts it on every turn), so this is
    the WITHDRAWAL of a previous unlink rather than the only way to turn it on --
    which makes clearing the opt-out the load-bearing half, since rebinding
    without it is undone by the next automatic bind check.

    *location* must be the channel's single definition of "this conversation", the
    same value handed to :func:`bind_origin_mirror` and
    :func:`release_conversation_location`, because the release matches an occupied
    location by VALUE. *unlink_command* is how the channel spells its own unlink
    in chat (``/unlink``, ``` `!unlink` ```), the only per-channel part of the
    reply.

    One write for the whole sequence: each of these mutations would otherwise
    rewrite the entire session map, stalling the event loop three times for what
    is one user-visible action.

    **The claim goes FIRST inside the batch.** ``batched_save`` writes on the way
    out even when the block raises, so a refusal raised after the opt-out
    withdrawal would PERSIST that withdrawal for a link that never happened --
    silently turning mirroring back on. ``set_mirror_link`` refuses before it
    mutates anything, so ordering it first leaves the batch clean and nothing is
    written.

    Raises ``ConversationOwnershipConflict`` (by that type, from
    ``session_map``) when an inbound-committed occupant holds the location. It is
    deliberately NOT caught here: a channel whose transport declares
    ``supports_session_resume`` has a conversation-specific instruction to give
    the user, and a channel that cannot reach the state should not carry a
    handler for it.
    """
    # Lazy: mirror_admission imports this module.
    from kiro_crew.mirror_admission import sign_mirror_admission

    # An in-channel link is the conversation's own authorized peer binding the
    # location it writes from, so it MINTS the row's admission (see
    # :mod:`kiro_crew.mirror_admission`), which is also how a row written before
    # rows were signed is re-bound.
    admitted = replace(location, admission=sign_mirror_admission(key, location) or None)
    with sessions.batched_save():
        sessions.set_mirror_link(key, admitted, reason=UNBIND_REASON_ORIGIN_REBIND)
        sessions.set_mirror_opt_out(key, False)
        # Drop any pre-unification row so a stale binding cannot outlive the
        # rebind (reads prefer the channel key, but a leftover row would still
        # answer a clear).
        sessions.clear_mirror_link(
            legacy_dashboard_mirror_key(key), reason=UNBIND_REASON_ORIGIN_REBIND
        )
    return (
        "✅ Linked. Replies from the dashboard for this conversation will also "
        f"show up here. Send {unlink_command} to stop."
    )


def _resign_own_location(
    sessions: Any, *, key: str, existing: ChannelLink, location: ChannelLink
) -> None:
    """Re-sign a key-named row that already points at the conversation being read.

    The inbound turn is this conversation's authorized peer writing from
    *location*, so a stored row at that SAME location is re-bound by it: a row
    written before key-named rows were signed heals on the user's next message
    instead of staying refused after every restart. A row aimed anywhere else is
    left exactly as it is (and stays refused if unsigned): a location match is
    the only thing that vouches. The gateway's own *location* is what gets signed,
    never the stored row's other fields. Written once per stale row; the steady
    state is one MAC check. Never raises.
    """
    # Lazy: mirror_admission imports this module.
    from kiro_crew.mirror_admission import (
        admission_required,
        sign_mirror_admission,
        verify_mirror_admission,
    )

    try:
        if existing != location or not admission_required(key):
            return
        if verify_mirror_admission(key, existing):
            return
        admitted = replace(location, admission=sign_mirror_admission(key, location) or None)
        # Compare-and-set in the store: a rebind that landed since *existing* was
        # read is kept, and the row's inbound flag and mute carry over. Only the
        # row stored on the session's own key qualifies; a legacy ``dashboard:``
        # row heals through the in-channel link, which also retires that spelling.
        sessions.replace_mirror_link_if(key, existing, admitted)
    except Exception:
        logger.debug(
            "%s: re-signing the origin mirror skipped for %s",
            location.channel_type,
            key,
            exc_info=True,
        )


def bind_origin_mirror(sessions: Any, *, key: str, location: ChannelLink) -> bool:
    """Bind the conversation a session is being READ in as its own outbound mirror.

    The in-channel counterpart of :func:`release_conversation_location`, shared by
    the DM dispatchers and called from the inbound turn path. A channel
    conversation IS its own mirror: the person reading the chat is the audience
    for every turn of that session, including the turns they later take from the
    dashboard. Slack has always stamped its own thread on every inbound turn and
    ``SessionMap.get_mirror_link`` synthesizes a mirror from that binding, so a
    dashboard turn on a Slack conversation has always reached Slack. A channel
    that writes the binding only from its explicit link command reaches nobody:
    ``_resolve_mirror_target`` finds no link for that channel and the chat sits
    there looking dead while the conversation continues elsewhere.

    Re-asserted on EVERY turn rather than only on a new session, because the
    binding is what a restart-cold session, an unlink at this location by another
    session, or a rival claim can take away — and only a self-healing bind cannot
    leave a live conversation silently unmirrored. Those all REMOVE a binding;
    none of them repoints one. So ANY binding already present is deliberate and is
    left alone — whichever conversation and whichever CHANNEL it names. The
    dashboard can point a session's mirror at any surface, so a channel
    conversation whose owner aimed it elsewhere keeps that target; overwriting it
    would silently redirect their replies into this chat. The threadless Slack row
    the first turn's ``set_channel`` leaves in the legacy field is not a binding
    and never reads back as one: ``SessionMap.get_mirror_link`` filters it at the
    source, so this reader sees ``None`` for a conversation nobody has bound.

    Honours the persisted opt-out the in-channel unlink writes: without it, "off"
    would last exactly until the user's next message, because an entry with no
    binding is indistinguishable from one that was never linked. Declining is ALL
    the opt-out does here — this never clears a binding it finds, so an explicit
    dashboard link to a different target survives it.

    *location* is the single definition of "this conversation", carrying whatever
    thread/topic scoping the channel needs; the same value must be handed to
    :func:`release_conversation_location`, which matches an occupied location by
    VALUE, so a second spelling would let the release miss the binding this wrote.

    Skipped entirely when *key* does not identify ONE conversation.
    ``dm_scope="unified"`` collapses every allowed user's direct DMs into a single
    ``unified:{agent}`` bucket — the channel and the user drop out of the key — so
    "the origin conversation" has no single answer, and a mirror bound there would
    deliver one user's dashboard replies into another user's chat. The test reads
    the KEY rather than each channel's config, because the key is what the binding
    hangs off: a config-derived check in each dispatcher could disagree with the
    key actually in use, and one written per channel would have to be got right
    again every time. A forum/thread route keeps its full bucket under any scope,
    so it is unaffected, and the explicit in-channel link stays available — it
    names the conversation the user is actually in.

    Returns True iff a binding was written. Skipping is a no-op, and the steady
    state is a READ: ``SessionMap`` rewrites the whole map per mutation on the
    event loop, so a per-turn write would put that stall on the repeating path.

    Never raises. This runs on the turn path, where an uncaught raise drops the
    turn and answers the user nothing. ``ConversationOwnershipConflict`` is the
    reachable one: a transport declaring
    ``TransportCapabilities.supports_session_resume`` makes its conversations
    inbound-committable, so an inbound-committed occupant refuses this claim. A
    dispatcher that routes such a conversation to its occupant instead skips the
    bind entirely — but its resolver fails CLOSED on duplicate inbound bindings
    (ambiguous routing is denied), and that is precisely the state where the turn
    path reaches this bind and the claim is refused. It is caught by type rather
    than by name because ``session_map`` imports this module, so naming the
    exception here would be an import cycle.
    """
    if channel_namespace_of(key) == DM_SCOPE_UNIFIED:
        return False
    if sessions.mirror_opt_out(key):
        return False
    existing = sessions.get_mirror_link(key)
    if existing is not None:
        _resign_own_location(sessions, key=key, existing=existing, location=location)
        return False
    # Lazy: mirror_admission imports this module.
    from kiro_crew.mirror_admission import sign_mirror_admission

    # The inbound turn is the conversation's authorized peer writing from this
    # very location, so the bind MINTS the row's admission for this key: a row
    # in-sandbox code later rewrites to another conversation fails to verify.
    try:
        admitted = replace(location, admission=sign_mirror_admission(key, location) or None)
        sessions.set_mirror_link(key, admitted)
    except Exception:
        logger.debug(
            "%s: origin mirror bind skipped for %s", location.channel_type, key, exc_info=True
        )
        return False
    return True


def seed_generation(
    sessions: Any,
    *,
    channel: str,
    agent: str,
    user_id: str,
    dm_scope: str,
    chat_type: str = CHAT_TYPE_DIRECT,
) -> int:
    """Seed a DM ``ConversationState`` generation from the persisted session map.

    The generation counter is in-memory (reset on restart); this returns the
    highest generation already persisted for the conversation's durable bucket
    (the ``gen=0`` key) so ``/new`` (and idle/daily rotation) always advance past
    a stale on-disk generation instead of colliding with and resurrecting it.
    Shared by every DM dispatcher so the restart-safe seeding lives in one place
    rather than being copy-pasted per channel.

    ``chat_type`` selects the bucket namespace (``direct`` for a 1:1 DM,
    ``forum`` for a per-topic session); it defaults to ``direct`` so existing
    callers keep their exact bucket shape.
    """
    bucket = build_dm_session_key(
        channel, agent, user_id, gen=0, dm_scope=dm_scope, chat_type=chat_type
    )
    return sessions.max_generation(bucket)


def should_rotate_generation(
    last_active: float,
    now: float,
    *,
    idle_minutes: int = 0,
    daily_reset_hour: int = -1,
) -> bool:
    """Decide whether an arriving message should rotate the session generation.

    Two opt-in triggers, evaluated against the previous activity timestamp:

      * **idle** -- the gap since ``last_active`` reached ``idle_minutes``
        (``<= 0`` disables it).
      * **daily** -- a local-time ``daily_reset_hour`` boundary (``0``-``23``)
        falls in ``(last_active, now]`` (``< 0`` disables it).

    The first message in a bucket (``last_active <= 0``) never rotates -- there
    is nothing yet to roll over.
    """
    if last_active <= 0:
        return False
    if idle_minutes > 0 and (now - last_active) >= idle_minutes * 60:
        return True
    if 0 <= daily_reset_hour <= 23:
        # A DST day is 23h or 25h long, so the boundary is built from the local
        # wall-clock date and hour. A naive datetime's timestamp() resolves the
        # offset for that date deterministically (fold=0): a repeated hour is
        # its first occurrence, a skipped hour lands just after the gap.
        today = datetime.fromtimestamp(now).date()
        reset_at = dt_time(daily_reset_hour)
        boundary = datetime.combine(today, reset_at).timestamp()
        if boundary > now:
            boundary = datetime.combine(today - timedelta(days=1), reset_at).timestamp()
        if last_active < boundary <= now:
            return True
    return False
