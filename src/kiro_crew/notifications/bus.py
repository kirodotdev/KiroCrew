"""Notification bus core: payload schema v2, channel registry, delivery pipeline.

Design (see docs/request-for-change/rfc-local-notification-bus.md):

- Every notification flows through :meth:`NotificationBus.push` as a
  :class:`NotificationPayload`.
- Channels are producer-declared. The bus seeds itself with the system
  channels; an app channel is registered lazily, on its first push, from the
  priority its app manifest declared for it.
- Priorities: ``critical`` > ``default`` > ``passive``. The channel supplies a
  default; an explicit payload priority wins.
- The persisted note dict keeps the legacy ``kind`` field alongside the v2
  ``source``/``channel`` fields so existing frontend selectors keep working.
- Legacy JSONL rows (``kind`` only) are normalized at load time via
  :func:`normalize_note`; the file is never rewritten in place for migration.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from kiro_crew.constants import MAX_SHORT_STRING

# ── Constants ──

PRIORITIES = ("critical", "default", "passive")
_DEFAULT_PRIORITY = "default"
_SYSTEM_SOURCE = "system"

# System channels mostly mirror the legacy notification kinds one-to-one;
# system.monitor is the exception (its notes keep kind "agent", see below).
# Values are the channel's default priority (RFC "Priority semantics"):
# approval is critical (blocks an agent turn); subagent is passive (the
# completion event already injects into the originating chat session).
SYSTEM_CHANNELS: dict[str, str] = {
    "system.cron": _DEFAULT_PRIORITY,
    "system.heartbeat": _DEFAULT_PRIORITY,
    "system.hook": _DEFAULT_PRIORITY,
    "system.agent": _DEFAULT_PRIORITY,
    "system.approval": "critical",
    "system.subagent": "passive",
    "system.taskrunner": _DEFAULT_PRIORITY,
    # A staged skill candidate is invisible until a human approves it, so the
    # note is the ONLY surface that says it exists -- but it blocks no agent
    # turn, so it is default, not critical. Its producer marks it ``no_sound``:
    # it waits for the user without interrupting them.
    "system.skills": _DEFAULT_PRIORITY,
    # Auto-approve lifecycle: notably an expiry that lands while an unattended
    # loop is running, where the note is the only trace that the run stopped being
    # able to act. Default rather than critical by the same rule as skills above:
    # the prompt that actually blocks a turn has its own critical channel
    # (system.approval), and this is the report about it, not the prompt.
    "system.safety_override": _DEFAULT_PRIORITY,
    # Host resource pressure: a memory threshold crossing. The channel
    # default stays `default`; the producer escalates the entering-critical
    # note explicitly (see notifications/resource_pressure.py).
    "system.resources": _DEFAULT_PRIORITY,
    # Monitoring-loop lifecycle notices (a watch finished, spent its budget,
    # stopped on a blocker or a stalled verdict). A separate channel lets the
    # user mute them without muting system.agent, which carries the notes
    # agents write for a human decision. Same default priority as
    # system.agent: nothing changes until the user mutes or re-prioritises it.
    "system.monitor": _DEFAULT_PRIORITY,
    # A dashboard terminal shell that exited with a non-zero code; its tab
    # closed with it, so the note is where the code is left to read.
    "system.terminal": _DEFAULT_PRIORITY,
    # A note an app sent through POST /v1/crew/notifications. One channel for every
    # app's notes, so the owner mutes them in one place; each note names its app.
    "system.crew_api": _DEFAULT_PRIORITY,
    # A crewmate's message in its DM thread (dashboard/member_message_notes.py).
    # Its own channel so the user can mute crewmate chatter without muting
    # system.agent; the note keeps kind "agent", as system.monitor's do.
    # Passive: the note lands in the bell without a banner, sound or OS toast
    # until the user raises the channel in Settings -> Notifications.
    "system.member": "passive",
    # An installed app has a newer version published. Its own channel for the
    # same reason system.monitor has one: this is the one system note a user
    # may reasonably never want, and without a channel of its own it would
    # fall back to system.agent, where muting it also mutes the notes agents
    # write for a human decision. Passive: no update pops up; the note waits in
    # the bell, and the app keeps working on the version it has.
    "system.apps": "passive",
    # The gateway's own update notices (legacy kind "update"): an update that
    # needs a step from the user, an agent asking to update the app, and the
    # overnight update's one note when a restart did not bring its version in.
    # Its own channel so muting them leaves system.agent alone; its settings
    # start as a copy of system.agent's (notifications/settings.py). Passive,
    # as system.apps: they land in the bell without a banner, sound or OS toast.
    "system.update": "passive",
    # A chat turn that DIED with an error the user must act on -- a provider
    # 5xx / throttle, a content-filter refusal, or a terminal transport death
    # ("start a new chat" / "please retry"). Without it the only trace of a
    # dead turn is the inline error card in the transcript, which an operator
    # in another session never sees. Its own channel, not system.agent, so the
    # user can mute dead-turn alerts without muting the notes agents write for
    # a human decision. Default priority: the note lands in the bell with the
    # channel's configured sound/banner but blocks no turn -- the prompt that
    # does (an approval) has its own critical channel. Deduped per session via
    # group_key and attributed to the publishing session so that session's
    # own mute applies (the note is suppressed when the user has muted it).
    "system.turn": _DEFAULT_PRIORITY,
    # The opt-in weekly note that agent tool failures keep coming back
    # (dashboard/repeated_failures_notice.py). Its own channel so muting it
    # leaves system.agent alone. Default priority: it blocks nothing.
    "system.memory": _DEFAULT_PRIORITY,
    # A team Crew the person can now open through the relay
    # (relay_viewer/crew_notices.py), once per Crew. Its own channel so muting
    # it leaves system.agent alone. Default priority: it blocks nothing.
    "system.relay": _DEFAULT_PRIORITY,
    # The opt-in note that the host runs on battery at or below
    # power.low_battery_pct (dashboard/low_battery_notice.py). Its own channel so
    # muting memory or agent notes never silences it; the setting is its on
    # switch. Default priority: it blocks nothing.
    "system.battery": _DEFAULT_PRIORITY,
}

# The channel the gateway's monitor-loop stop/finish notices use. Their legacy
# ``kind`` stays "agent" so the feed badge, stat cards and per-kind sound are
# unchanged; only the mute/priority channel moves.
MONITOR_CHANNEL = "system.monitor"

# The channel legacy kind "update" maps to; named for the settings seed.
UPDATE_CHANNEL = "system.update"

# Fallback channel for legacy kinds that have no dedicated system channel
# (defensive: nothing emits unknown kinds today, but old JSONL rows might).
_FALLBACK_CHANNEL = "system.agent"

# The kinds only a note on a system channel may carry: every system channel's
# last segment. The dashboard draws its own controls from ``kind`` alone
# (Approve and Reject on "approval", the job links on "cron"), and an app may
# name a channel of its own after any of them.
_SYSTEM_KINDS = frozenset(channel.rsplit(".", 1)[-1] for channel in SYSTEM_CHANNELS)
# What a note on an app's own channel carries instead. No reader keys on it, so
# the note shows as any other app note does.
_APP_KIND = "app"
# Meta keys that name the approval a press of Approve or Reject decides; the
# first also names the banner of a note with no key. A note on an app's own
# channel must not name one.
_SYSTEM_ONLY_META_KEYS = frozenset({"approval_id", "approval_instance"})

_MAX_TITLE_LEN = 500
_MAX_BODY_LEN = 20000
_MAX_KEY_LEN = MAX_SHORT_STRING
# Actions are rendered as buttons on every notification surface -- caps keep
# a single note from expanding the feed layout or bloating the store (the
# 64 KB request limit alone would admit thousands of actions).
_MAX_ACTIONS = 4
_MAX_ACTION_ID_LEN = 64
_MAX_ACTION_LABEL_LEN = 40
_MAX_ACTION_URL_LEN = 500
# A crewmate's name may be as long as any crew name (MEMBER_NAME_MAX_CHARS is
# this same constant), so a valid crewmate can never fail this bound.
_MAX_MEMBER_FIELD_LEN = MAX_SHORT_STRING

# Schema-owned note keys. Meta merging skips these entirely: setdefault alone
# would only protect keys already present, letting meta smuggle unvalidated
# values into schema fields that were unset (e.g. meta={"url": "https://..."}
# bypassing the deep-link validation when payload.url is None).
_RESERVED_NOTE_KEYS = frozenset(
    {
        "kind",
        "source",
        "channel",
        "priority",
        "title",
        "body",
        "ts",
        "group_key",
        # The caller-chosen identity a later publish or dismiss names the note by.
        # Only a producer that validated it may set it: a key smuggled through
        # meta would let a note replace another of the same source.
        "key",
        "actions",
        "url",
        "icon",
        "ttl",
        # Which crewmate published the note. Only gateway handlers that
        # resolved it from a verified session key set it, so meta (which an
        # app push forwards from its request body) must not be able to forge
        # a crewmate's face onto a note.
        "member",
        # Which session published the note; set only by gateway handlers from an
        # attested key, and read by the delivery sink for that session's mute.
        "publisher_session",
        # Whether Do Not Disturb holds the note; set only by gateway producers,
        # read and dropped by the delivery sink.
        "dnd_exempt",
        # Whether the note waits on the person (``notifications.inbox``); set only
        # by gateway producers, read and dropped by the delivery sink.
        "waits_on_person",
        # The dashboard copy a gateway-written note renders in the reader's
        # language. Only gateway producers set it, so an app or agent cannot
        # make its note read as one of the gateway's own.
        "i18n",
        # Whether the note plays a sound; written only when set, so meta could
        # otherwise supply it. Only gateway producers set it.
        "no_sound",
        # Sink/frontend-owned status fields: a caller must not be able to
        # pre-suppress or pre-acknowledge a note it is pushing.
        "silenced",
        "acked",
        "quiet",
        "replaced",
        # How often an unread note was said, and when last: counted by the sink.
        "repeats",
        "repeated_at",
        # Set by the delivery sink, or by a gateway producer through the payload
        # field, on a note from or about an Incognito or Temporary chat, so an
        # export can leave it out; meta must not forge it.
        "restricted",
        # Whether the note waits on the person (``notifications.inbox``), stamped by
        # the delivery sink; a forged "waiting" would make a note look like one that
        # needs an answer, and a forged "held" would keep it from a chat app.
        "inbox",
        "waits",
        # Whether a waiting note asks now, stamped by the delivery sink; a forged one
        # would pass the Do Not Disturb of a hub that lists this crew's inbox.
        "asks_now",
        # The priority a held note had (``notifications.inbox``), which decides its
        # expiry; a forged one could make a note expire or outlive its ttl.
        "held_priority",
        # The reply a note mirrors (``NotificationPayload.reply_ts``); a forged one
        # would fold a note into a live item and read it when that item is answered.
        "reply_ts",
        # Whether the reply offered choices (``NotificationPayload.offers_choices``);
        # a forged one would let a newer reply read a note that waits on its own.
        "offers_choices",
        # The KAS ask a workflow note names (``NotificationPayload.kas_ask``): it folds
        # the note into the chat's live wait, so only gateway producers set it.
        "kas_ask",
        # The Bot a note can teach about, the answer on it, the learned
        # rule and rule instance that shaped it, and the hold that rule put on it:
        # set only by the delivery sink and the answer route, so no caller can make
        # a note look answerable, answered, raised or held (rfc-bots-learn-when-to-ping).
        "learn_bot",
        "feedback",
        "learned_rule",
        "learned_rule_id",
        "held",
    }
)


def _finite_json(value: Any) -> Any:
    """*value* with every NaN or infinite float, at any depth, read as ``None``.

    The push route parses with plain ``json.loads``, which accepts ``NaN`` and
    ``Infinity``; stored as is, one such meta value is written back out
    literally, and the feed is then not JSON a browser can parse, for every
    client, until the note ages out. ``None`` keeps the key and the note.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _finite_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite_json(v) for v in value]
    return value


class NotificationValidationError(ValueError):
    """Raised when a payload fails schema validation or channel resolution."""


def _validate_internal_url(url: str, *, field: str = "url") -> None:
    """Reject anything but a dashboard-internal path (RFC "Security
    considerations").

    No external schemes, no protocol-relative URLs ("//evil.example.com"
    resolves to an external origin), and no backslashes: browsers normalize
    "\\" to "/" per the WHATWG URL spec, so "/\\evil.example.com" is
    equivalent to "//evil.example.com". ASCII tab/newline/CR are rejected
    because WHATWG URL parsing strips them before interpreting the URL, so
    "/\\t/evil.example.com" would become protocol-relative.

    Applied to the note-level ``url`` AND every ``actions[].url`` so that
    persistence is the trust root: no stored note can carry an external
    deep link, and client-side checks are genuine defense-in-depth.
    """
    if (
        not url.startswith("/")
        or url.startswith("//")
        or "\\" in url
        or any(c in url for c in "\t\n\r")
    ):
        raise NotificationValidationError(f"{field} must be a dashboard-internal path")


@dataclass
class NotificationPayload:
    """Schema v2 notification (RFC "Notification payload").

    The full field set is carried so persistence and the wire format stay
    stable; ``key``/``actions``/``url``/``icon``/``ttl`` are optional and are omitted
    from the note dict entirely when unset.
    """

    source: str
    channel: str
    title: str
    body: str
    priority: str | None = None  # None = use the channel default
    kind: str | None = None  # legacy kind override; None = derive from channel
    group_key: str | None = None
    # A note carrying a key replaces the stored note with the same source and
    # key, so the bell holds one note per key (see NotificationCoordinator).
    key: str | None = None
    actions: list[dict[str, Any]] | None = None
    url: str | None = None
    icon: str | None = None
    ttl: int | None = None
    # {"slug", "name"} of the crewmate that published the note, resolved by
    # the gateway from the caller's verified session key; never caller-supplied.
    member: dict[str, str] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    # Session key of the session that published the note, from the caller's
    # attested key; never caller-supplied. The delivery sink reads it to apply
    # that session's mute and drops it, so it is not stored or broadcast.
    publisher_session: str | None = None
    # {"id", "params"?} naming the dashboard copy for a gateway-written note:
    # the bell renders the catalog strings it maps ``id`` to in the reader's
    # language, filled from ``params``. ``title``/``body`` stay the English for
    # every reader with no catalog (Web Push, an agent hand-off). Not validated:
    # the dashboard reads a malformed one as no copy and shows the English, and
    # dropping the note over it would lose the alert itself.
    i18n: dict[str, Any] | None = None
    # True for a note the user need not HEAR, such as a repeat of a failure already
    # told. It keeps its priority, so its bell row, unread count, in-app banner, OS
    # toast and Web Push banner are unchanged, but the dashboard plays no sound for
    # it and the Web Push banner is shown silently. Unlike ``silenced`` (a muted
    # channel or session) it hides nothing. Set only by gateway producers.
    no_sound: bool = False
    # True for a note that must interrupt even under Do Not Disturb: the chat
    # waits on the user or failed. Set only by gateway producers; read and
    # dropped by the delivery sink; never caller-supplied. A session mute still
    # applies to it.
    dnd_exempt: bool = False
    # True for a note about an Incognito or Temporary chat that its producer judged
    # from the tab it holds: by delivery that tab can be gone from the registry, so
    # the sink could not judge it. Written as the note's ``restricted`` mark, which
    # an export or a snapshot leaves out; the sink adds the mark for the chats it
    # can judge itself and never clears it. Set only by gateway producers.
    restricted: bool = False
    # True for a note that waits on the person although nothing else on it says so:
    # something stays stopped until they act (a paused run, loop, job or chat), a
    # request needs their decision, or a reminder they asked for. Read only by the Smart
    # notification rule (``notifications.inbox``), never by Do Not Disturb or a
    # mute. Set only by gateway producers; read and dropped by the delivery sink.
    waits_on_person: bool = False
    # The stamp (``ts``) of the chat reply this note was cut from, in the chat its
    # ``slot`` names: the identity of the wait it mirrors, so the Smart notification
    # inbox lists one wait once (``notifications.inbox.same_wait``). Set only by
    # gateway producers, while Smart notification is on.
    reply_ts: str = ""
    # True when the reply this note was cut from ended in ``[OPTIONS:]``, read from the
    # whole reply at publish time: the stored body may be cut to its cap or redacted,
    # so a later decision never re-parses it. Set only by gateway producers.
    offers_choices: bool = False
    # The KAS workflow ask a note stands for (``inbox.mirrors_chat_wait``). Set only by
    # gateway producers.
    kas_ask: str = ""
    # The producer's own record of what the note is about, under its underscore-prefixed
    # key, which ``meta`` cannot set. Here rather than added after the push, so the first
    # stored row already holds it. Set only by gateway producers.
    record: dict[str, dict[str, Any]] | None = None

    def validate(self) -> None:
        """Raise :class:`NotificationValidationError` on any schema violation."""
        if not self.source or not isinstance(self.source, str):
            raise NotificationValidationError("source is required")
        if not self.channel or not isinstance(self.channel, str):
            raise NotificationValidationError("channel is required")
        if not self.title or not isinstance(self.title, str):
            raise NotificationValidationError("title is required")
        if not isinstance(self.body, str):
            raise NotificationValidationError("body must be a string")
        if len(self.title) > _MAX_TITLE_LEN:
            raise NotificationValidationError(f"title exceeds {_MAX_TITLE_LEN} chars")
        if len(self.body) > _MAX_BODY_LEN:
            raise NotificationValidationError(f"body exceeds {_MAX_BODY_LEN} chars")
        if self.priority is not None and self.priority not in PRIORITIES:
            raise NotificationValidationError(
                f"priority must be one of {PRIORITIES}, got {self.priority!r}"
            )
        if not isinstance(self.no_sound, bool):
            raise NotificationValidationError("no_sound must be a boolean")
        if not isinstance(self.dnd_exempt, bool):
            raise NotificationValidationError("dnd_exempt must be a boolean")
        if not isinstance(self.restricted, bool):
            raise NotificationValidationError("restricted must be a boolean")
        if not isinstance(self.waits_on_person, bool):
            raise NotificationValidationError("waits_on_person must be a boolean")
        if not isinstance(self.offers_choices, bool):
            raise NotificationValidationError("offers_choices must be a boolean")
        if not isinstance(self.kas_ask, str) or len(self.kas_ask) > 256:
            raise NotificationValidationError("kas_ask must be a string of at most 256 chars")
        if not isinstance(self.reply_ts, str) or len(self.reply_ts) > 64:
            raise NotificationValidationError("reply_ts must be a string of at most 64 chars")
        if self.ttl is not None and (
            not isinstance(self.ttl, int)
            # bool is an int subclass: the sweeper deliberately excludes it,
            # so accepting "ttl": true here would 200 a passive note that
            # never expires -- reject at the contract.
            or isinstance(self.ttl, bool)
            or self.ttl <= 0
        ):
            raise NotificationValidationError("ttl must be a positive integer")
        if self.key is not None and (
            not isinstance(self.key, str) or not self.key.strip() or len(self.key) > _MAX_KEY_LEN
        ):
            raise NotificationValidationError(
                f"key must be a non-empty string of at most {_MAX_KEY_LEN} chars"
            )
        if self.actions is not None:
            # isinstance BEFORE len(): a non-list (e.g. `42`) would raise
            # TypeError out of len() rather than NotificationValidationError,
            # and the legacy `notify()` adapter only catches the latter -- so a
            # wrong-typed argument would escape as an uncaught crash from a
            # function whose contract is that it never raises. `ttl` above
            # guards its type the same way.
            if not isinstance(self.actions, list):
                raise NotificationValidationError("actions must be a list")
            if len(self.actions) > _MAX_ACTIONS:
                raise NotificationValidationError(
                    f"at most {_MAX_ACTIONS} actions per notification"
                )
            for action in self.actions:
                # `id` and `label` must be NON-EMPTY STRINGS -- a truthy
                # non-string (e.g. `{}`) would pass a bare truthiness check,
                # persist, and then crash React ("Objects are not valid as a
                # React child") for every client rendering the note.
                if (
                    not isinstance(action, dict)
                    or not isinstance(action.get("id"), str)
                    or not action["id"].strip()
                    or not isinstance(action.get("label"), str)
                    or not action["label"].strip()
                ):
                    raise NotificationValidationError(
                        "each action requires non-empty string 'id' and 'label' fields"
                    )
                # Closed key set: _redact_note_value scrubs
                # VALUES, not dict KEYS -- an extra property whose NAME carries
                # a credential would sail past redaction into JSONL and every
                # dashboard response. The contract is {id, label, url?}; reject
                # anything else at the trust root.
                unknown = set(action) - {"id", "label", "url"}
                if unknown:
                    raise NotificationValidationError(
                        "action contains unknown fields (allowed: id, label, url)"
                    )
                if len(action["id"]) > _MAX_ACTION_ID_LEN:
                    raise NotificationValidationError(
                        f"action id exceeds {_MAX_ACTION_ID_LEN} chars"
                    )
                if len(action["label"]) > _MAX_ACTION_LABEL_LEN:
                    raise NotificationValidationError(
                        f"action label exceeds {_MAX_ACTION_LABEL_LEN} chars"
                    )
                # Action contract: an action MAY carry a `url`
                # (a dashboard-internal deep link the frontend renders as a
                # navigation button). URL-less actions are legal and persist —
                # they carry an identifier for future dispatch semantics but
                # render nothing today. When present, `url` obeys the same
                # path-only rule as the note-level field: persistence is the
                # trust root, so a stored action can never leak external
                # navigation to any consumer (frontend,
                # native notifications, MCP tools).
                action_url = action.get("url")
                if action_url is not None:
                    if not isinstance(action_url, str):
                        raise NotificationValidationError(
                            "action url must be a dashboard-internal path"
                        )
                    if len(action_url) > _MAX_ACTION_URL_LEN:
                        raise NotificationValidationError(
                            f"action url exceeds {_MAX_ACTION_URL_LEN} chars"
                        )
                    _validate_internal_url(action_url, field="action url")
        if self.url is not None:
            # Same reason as `actions` above: a non-string reaches
            # `_validate_internal_url`'s `.startswith()` and raises
            # AttributeError, which is not the error type callers catch.
            if not isinstance(self.url, str):
                raise NotificationValidationError("url must be a dashboard-internal path")
            _validate_internal_url(self.url, field="url")
        if self.member is not None and (
            not isinstance(self.member, dict)
            or set(self.member) != {"slug", "name"}
            or not all(
                isinstance(self.member[k], str) and 0 < len(self.member[k]) <= _MAX_MEMBER_FIELD_LEN
                for k in ("slug", "name")
            )
        ):
            # Closed shape: the frontend reads exactly these two strings.
            raise NotificationValidationError(
                "member must be {slug, name} with non-empty string values"
            )
        if self.publisher_session is not None and (
            not isinstance(self.publisher_session, str) or not self.publisher_session
        ):
            raise NotificationValidationError("publisher_session must be a non-empty string")


def _channel_for_kind(kind: str) -> str:
    """Map a legacy ``kind`` to its system channel, or the fallback channel.

    Shared by the legacy adapter and the JSONL normalizer so a live push and a
    persisted row can never resolve the same kind to different channels.
    """
    channel = f"system.{kind}"
    return channel if channel in SYSTEM_CHANNELS else _FALLBACK_CHANNEL


def payload_from_legacy(
    kind: str,
    title: str,
    body: str,
    meta: dict[str, Any] | None = None,
    *,
    url: str | None = None,
    actions: list[dict[str, Any]] | None = None,
    channel: str | None = None,
    member: dict[str, str] | None = None,
    publisher_session: str | None = None,
    i18n: dict[str, Any] | None = None,
    dnd_exempt: bool = False,
    waits_on_person: bool = False,
    reply_ts: str = "",
    offers_choices: bool = False,
    kas_ask: str = "",
) -> NotificationPayload:
    """Build a v2 payload from the legacy ``notify(kind, ...)`` call shape.

    Legacy callers never validated inputs and ``notify()`` never dropped a
    notification, so this adapter repairs rather than rejects: oversized
    titles/bodies are truncated, an empty title gets a placeholder, and the
    original ``kind`` is preserved verbatim even when it has no dedicated
    system channel (the frontend filters on ``note.kind``).

    ``url``/``actions`` are the ONLY way a legacy caller can produce a
    navigable note. They are deliberately keyword arguments on the schema
    fields rather than ``meta`` keys: ``_RESERVED_NOTE_KEYS`` drops those two
    names during the meta merge (so meta cannot smuggle an unvalidated deep
    link), which means a ``meta={"url": ...}`` caller silently shipped a note
    with no Open button and no action capsule. Routing them here puts them
    through :meth:`NotificationPayload.validate` instead, so they are
    path-validated rather than discarded. Unlike the title/body repairs above
    these do NOT repair: an invalid deep link raises, because a button that
    navigates somewhere unintended is worse than no button.

    ``channel`` routes the note to a system channel other than the one its
    ``kind`` maps to, keeping ``kind`` for the frontend. It must name a system
    channel (the note's source is ``system``); anything else raises.

    ``member`` attributes the note to a crewmate (see
    :attr:`NotificationPayload.member`); like ``url`` it is a schema field, so
    an invalid value raises rather than being repaired. ``i18n`` names the
    dashboard copy for the note (see :attr:`NotificationPayload.i18n`), and
    ``dnd_exempt`` keeps Do Not Disturb from holding it (see
    :attr:`NotificationPayload.dnd_exempt`), and ``waits_on_person`` marks it as
    waiting on the person (see :attr:`NotificationPayload.waits_on_person`).
    """
    if channel is None:
        channel = _channel_for_kind(kind)
    elif channel not in SYSTEM_CHANNELS:
        raise NotificationValidationError(f"not a system channel: {channel!r}")
    # Coerce first: notify() never raised, and a non-string here would
    # TypeError out of the adapter before validation could catch it.
    if not isinstance(title, str):
        title = str(title) if title is not None else ""
    if not isinstance(body, str):
        body = str(body) if body is not None else ""
    if not title:
        title = "Notification"
    elif len(title) > _MAX_TITLE_LEN:
        title = title[: _MAX_TITLE_LEN - 1] + "…"
    if len(body) > _MAX_BODY_LEN:
        body = body[: _MAX_BODY_LEN - 1] + "…"
    return NotificationPayload(
        source=_SYSTEM_SOURCE,
        channel=channel,
        title=title,
        body=body,
        kind=kind,
        url=url,
        actions=actions,
        member=member,
        publisher_session=publisher_session,
        i18n=i18n,
        dnd_exempt=dnd_exempt,
        waits_on_person=waits_on_person,
        reply_ts=reply_ts,
        offers_choices=offers_choices,
        kas_ask=kas_ask,
        meta=dict(meta) if meta else {},
    )


def without_restricted_notes(data: bytes) -> bytes:
    """The notifications file *data* without the lines of notes marked ``restricted``.

    The delivery sink marks a note an Incognito or Temporary chat published or that
    names one. The bell still shows it; an export or a snapshot leaves it out, as it
    leaves out that chat's transcript. Every other line, one that does not parse
    included, is kept byte for byte.
    """
    kept: list[bytes] = []
    for line in data.splitlines(keepends=True):
        try:
            note = json.loads(line)
        except (ValueError, RecursionError):
            note = None
        if not (isinstance(note, dict) and note.get("restricted") is True):
            kept.append(line)
    return b"".join(kept)


def normalize_note(note: dict[str, Any]) -> dict[str, Any]:
    """Normalize a persisted JSONL row to schema v2 in memory.

    Legacy rows carry only ``kind``; v2 rows carry ``source``/``channel``/
    ``priority``. Missing v2 fields are derived from ``kind`` so every
    in-memory note has both shapes. The input dict is returned mutated —
    callers own the row and the file itself is never rewritten for migration.
    """
    if "channel" not in note:
        note["channel"] = _channel_for_kind(note.get("kind", "agent"))
        note["source"] = _SYSTEM_SOURCE
    if "priority" not in note:
        note["priority"] = SYSTEM_CHANNELS.get(note["channel"], _DEFAULT_PRIORITY)
    # A row stored by a build that gave an app's channel a system kind is shown
    # by the rule a new note is pushed under.
    _keep_system_marks_on_system_channels(note)
    return note


def _keep_system_marks_on_system_channels(note: dict[str, Any]) -> None:
    """Take the system kind and the approval keys off a note on an app's own channel.

    A system kind stays on a system channel, which only the gateway routes a
    note to (its own notes and the Crew API's): an app's own channel named
    "approval" or "cron" does not earn it. Shared by the push and by the JSONL
    normalizer, so a stored row and a new note read the same. A channel or a
    kind that is not a string (a malformed stored row) names no system one.
    """
    channel = note.get("channel")
    if isinstance(channel, str) and channel in SYSTEM_CHANNELS:
        return
    kind = note.get("kind")
    if isinstance(kind, str) and kind in _SYSTEM_KINDS:
        note["kind"] = _APP_KIND
    for key in _SYSTEM_ONLY_META_KEYS:
        note.pop(key, None)


class NotificationBus:
    """Single entry point for notification delivery.

    The bus validates and enriches payloads, then hands the resulting note
    dict to the delivery sink (``DashboardState`` — it owns the in-memory log,
    unread counter, SSE/WS broadcast, and JSONL persistence).
    """

    def __init__(self, sink: Callable[[dict[str, Any]], None]) -> None:
        self._sink = sink
        self._channels: dict[str, str] = dict(SYSTEM_CHANNELS)
        # The last clock reading and the last ``ts`` this bus minted from it. ``ts`` is
        # the note's store id (the delete, ack and dismiss paths name a note by it),
        # and a coarse host clock (Windows' ~15.6 ms tick on Python 3.12) reads the
        # same instant for a burst of pushes.
        self._last_read: datetime | None = None
        self._last_ts: datetime | None = None
        self._ts_lock = threading.Lock()

    def _next_ts(self) -> str:
        """The clock's ``ts``, or one microsecond past the last ``ts`` minted.

        Two pushes inside one clock tick would otherwise share an id, so deleting or
        acknowledging one would change the other. A reading that has not moved past
        the last ``ts`` minted is stamped one microsecond after it, so a burst moved
        forward cannot collide with a clock that has since advanced by less than the
        burst. A clock that steps back behind its last reading (a time correction) is
        still stamped as it reads. Pushes can come from worker threads.
        """
        with self._ts_lock:
            now = datetime.now(tz=timezone.utc)
            last_read, last_ts = self._last_read, self._last_ts
            if last_read is not None and last_ts is not None and last_read <= now <= last_ts:
                stamp = last_ts + timedelta(microseconds=1)
            else:
                stamp = now
            self._last_read = now
            self._last_ts = stamp
        return stamp.isoformat()

    def register_channel(self, channel: str, default_priority: str = _DEFAULT_PRIORITY) -> None:
        """Register a channel; app manifests use this for app-declared channels."""
        if default_priority not in PRIORITIES:
            raise NotificationValidationError(
                f"default_priority must be one of {PRIORITIES}, got {default_priority!r}"
            )
        self._channels[channel] = default_priority

    def unregister_channel(self, channel: str) -> None:
        """Remove a channel; system channels cannot be removed."""
        if channel in SYSTEM_CHANNELS:
            return
        self._channels.pop(channel, None)

    def unregister_app_channels(self, app_name: str) -> int:
        """Remove every channel registered under *app_name* (``<app>.<id>``).

        Called on app uninstall/disable so channels don't linger as ghosts in
        the registry. System channels are never removed (the ``<app>.``
        prefix cannot collide with them: ``system`` is a reserved app name).
        Returns the number of channels removed.
        """
        prefix = f"{app_name}."
        doomed = [c for c in self._channels if c.startswith(prefix) and c not in SYSTEM_CHANNELS]
        for channel in doomed:
            self._channels.pop(channel, None)
        return len(doomed)

    def is_registered(self, channel: str) -> bool:
        return channel in self._channels

    def default_priority(self, channel: Any) -> str | None:
        """The priority *channel* was registered with, or ``None`` for an unknown one."""
        return self._channels.get(channel) if isinstance(channel, str) else None

    def channels(self) -> dict[str, str]:
        """Snapshot of registered channels: {channel: default_priority}."""
        return dict(self._channels)

    def push(self, payload: NotificationPayload) -> dict[str, Any]:
        """Validate, enrich, and deliver a notification.

        Returns the note dict handed to the sink. Raises
        :class:`NotificationValidationError` for schema violations or an
        unregistered channel.
        """
        payload.validate()
        if payload.channel not in self._channels:
            raise NotificationValidationError(f"unregistered channel: {payload.channel!r}")
        priority = payload.priority or self._channels[payload.channel]
        # Legacy ``kind`` kept for frontend selectors during the transition.
        # The legacy adapter passes the caller's kind verbatim (it may have no
        # dedicated channel); otherwise derive it from the channel's last
        # dotted segment (channel "system.cron" -> kind "cron").
        note: dict[str, Any] = {
            "kind": payload.kind or payload.channel.rsplit(".", 1)[-1],
            "source": payload.source,
            "channel": payload.channel,
            "priority": priority,
            "title": payload.title,
            "body": payload.body,
            "ts": self._next_ts(),
        }
        for key, value in (
            ("group_key", payload.group_key),
            ("key", payload.key),
            ("actions", payload.actions),
            ("url", payload.url),
            ("icon", payload.icon),
            ("ttl", payload.ttl),
            ("member", payload.member),
            ("publisher_session", payload.publisher_session),
            ("i18n", payload.i18n),
        ):
            if value is not None:
                note[key] = value
        if payload.no_sound:
            note["no_sound"] = True
        if payload.dnd_exempt:
            note["dnd_exempt"] = True
        if payload.restricted:
            note["restricted"] = True
        if payload.waits_on_person:
            note["waits_on_person"] = True
        if payload.reply_ts:
            note["reply_ts"] = payload.reply_ts
        if payload.offers_choices:
            note["offers_choices"] = True
        if payload.kas_ask:
            note["kas_ask"] = payload.kas_ask
        if payload.meta:
            # Meta keys merge flat into the note (legacy behavior — the
            # frontend reads note.job_id / note.slot / note.session_key
            # directly). The merge is default-safe: a meta key is admitted only
            # if it clears THREE independent guards, so no single denylist has
            # to be kept perfectly in sync as the schema grows:
            #   1. not already in `note` — every field the builder above wrote
            #      (kind/source/.../group_key/actions/url/icon/ttl, present or
            #      added in future) is off-limits by construction, closing the
            #      "unset schema field" smuggle vector without re-listing them.
            #   2. not underscore-prefixed — all internal broadcast-envelope
            #      keys (DashboardState._broadcast branches on note["_type"] and
            #      reads companion keys like slot/role/content once it is set)
            #      are private by convention; blocking the whole `_`-namespace
            #      neutralizes envelope hijacking for current AND future keys.
            #   3. not in _RESERVED_NOTE_KEYS — the residual sink/frontend-owned
            #      fields that are NOT underscore-prefixed and are set LATER than
            #      this merge (silenced/acked), so guards 1-2 can't catch them.
            for key, value in payload.meta.items():
                if key in note or key.startswith("_") or key in _RESERVED_NOTE_KEYS:
                    continue
                note[key] = _finite_json(value)
        if payload.record:
            note.update(payload.record)
        _keep_system_marks_on_system_channels(note)
        self._sink(note)
        return note
