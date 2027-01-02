"""Notification delivery, persistence, and client-state coordination."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping
from concurrent.futures import Executor
from datetime import datetime
from typing import Any

from kiro_crew.notifications import inbox
from kiro_crew.notifications.bot_rules import BotNoteRules, apply_rule, feedback_on, is_bot_slug
from kiro_crew.notifications.bridge import BELL_ONLY_CHANNELS
from kiro_crew.notifications.bus import PRIORITIES
from kiro_crew.notifications.dnd import DoNotDisturb
from kiro_crew.notifications.settings import PROTECTED_CHANNELS

# Byte cap on a native-notification tag, counted in serialized bytes (the UTF-8
# length of its JSON-escaped form, as the Web Push payload encodes it). The push
# payload holds its tag to the same budget, so a tag minted here always fits the
# push path unchanged (a cut tag would differ from the one the open tab shows).
NATIVE_TAG_MAX_BYTES = 128
# A note key comes first: a keyed note's replacement must take over its banner,
# so its tag has to name the key even when the note also carries an approval,
# job or task id. A note with no key falls through to those ids unchanged.
NATIVE_TAG_ID_KEYS = ("key", "approval_id", "job_id", "task_id", "ts")


#: The tag of a finished turn's own desktop alert (``turnCompletion.ts``), before its slot.
CHAT_DONE_TAG = "kirocrew-chat-done"


def _tag_id(note: dict[str, Any], field: str) -> Any:
    """The id *field* gives *note*'s banner; a note key is scoped to its source."""
    value = note.get(field)
    if field == "key" and isinstance(value, str) and value:
        # A key names a note within its source (``_notes_held_under``), so two
        # sources' equal keys never share a banner.
        return f"{note.get('source') or ''}:{value}"
    return value


def _serialized_bytes(text: str) -> int:
    """Bytes *text* occupies inside a JSON payload, quotes excluded.

    A lone surrogate (valid in a JSON ``\\ud800`` escape, not in UTF-8) is
    counted as three bytes instead of raising, so measuring never aborts the
    delivery that asked; the push encoder replaces it with one byte.
    """
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass")) - 2


def _utf8_encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def native_notification_tag(note: dict[str, Any]) -> str:
    """The one OS-notification tag for *note*, shared by every banner path.

    A delivered note can raise two OS banners: the open-but-hidden dashboard tab
    (``useNativeNotification``) and the service worker's ``push`` handler (or
    Safari's declarative Web Push, which renders the payload with no worker at
    all). The OS collapses banners only when their tags are equal, so both paths
    read this value -- stamped on the note as ``tag`` -- instead of each deriving
    its own. Derived from the note's event id (a keyed note's source and key,
    else the approval, job or task id, then the note's own timestamp), so
    distinct events never collapse onto one banner, and a keyed replacement
    takes over the banner of the note it replaces.
    An id that is over budget, or not valid UTF-8 (a lone surrogate an API
    caller escaped into its metadata), is hashed, so the tag always fits and
    always encodes: optional metadata can never abort local delivery.

    A note that mirrors a chat's live ``[OPTIONS:]`` reply (``reply_ts``, named only while
    Smart notification is on) is the same event as that turn's own desktop alert, so it
    takes that alert's tag (``kirocrew-chat-done:<slot>``, ``turnCompletion.ts``) and the
    two show as one.
    """
    if note.get("offers_choices") is True and note.get("reply_ts") and note.get("slot"):
        tag = f"{CHAT_DONE_TAG}:{note['slot']}"
        if _utf8_encodable(tag) and _serialized_bytes(tag) <= NATIVE_TAG_MAX_BYTES:
            return tag
    for key in NATIVE_TAG_ID_KEYS:
        value = _tag_id(note, key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value):
            tag = f"{key}:{value}"
            if _utf8_encodable(tag) and _serialized_bytes(tag) <= NATIVE_TAG_MAX_BYTES:
                return tag
            digest = hashlib.sha256(tag.encode("utf-8", "surrogatepass")).hexdigest()
            return f"{key}#" + digest[:32]
    return "kirocrew-notif"


def session_is_muted(state: Any, session_key: str) -> bool:
    """Whether *session_key*'s attention is muted, as the dashboard reads it.

    Mirrors ``isSlotMuted`` (``website/src/hooks/sessionMute.ts``): the session's
    own ``muted`` flag, ``apps.<name>.mute_sessions`` on the app that owns it or a
    session up its ``_created_by`` chain, or ``mutes_opened`` on a session up that
    chain, walking from its creator. A missing creator or a cycle ends it unmuted.
    """
    from kiro_crew.config import live
    from kiro_crew.dashboard.session_control import caller_slot_key

    slot = state.get_slot(caller_slot_key(state, session_key))
    if slot is None:
        return False
    cfg = live.snapshot()
    muted_apps = {name for name, app in cfg.apps.items() if app.mute_sessions} if cfg else set()
    if slot.muted or slot._app in muted_apps:
        return True
    return any(
        creator.mutes_opened or creator._app in muted_apps for creator in _creators(state, slot)
    )


def _creators(state: Any, slot: Any) -> Iterator[Any]:
    """The live slots up *slot*'s ``_created_by`` chain, its creator first.

    A creator that is gone or a cycle ends the chain. Memory only.
    """
    seen = {slot.key}
    key = slot._created_by
    while key and key not in seen:
        creator = state.get_slot(key)
        if creator is None:
            return
        yield creator
        seen.add(key)
        key = creator._created_by


def bot_for_note(state: Any, note: dict[str, Any], publisher: str | None) -> str | None:
    """The Bot *note* belongs to (RFC ``rfc-bots-learn-when-to-ping`` 3.1), else ``None``.

    Only gateway-set fields count, and no file is read. Every Bot producer publishes
    as ``system``; an ``app:`` or ``crew-api:`` note's fields come from its caller,
    so it is never a Bot's note, and neither is a scheduled job's (``system.cron``).
    The first match wins: the note's ``member`` (a Bot's own chat published it);
    a ``slot`` or ``session_key`` that names a Bot's own thread; then a session the
    note names (its publisher first) whose live ``_created_by`` chain reaches a
    Bot's own thread, stopping at the first one, as the session mute walks it.
    """
    from kiro_crew.crew_mode import slot_is_mate_thread
    from kiro_crew.dashboard.session_control import caller_slot_key
    from kiro_crew.eventlog_hooks import member_slug_for_slot

    if note.get("source") != "system" or note.get("channel") == "system.cron":
        return None
    member = note.get("member")
    if isinstance(member, dict) and is_bot_slug(member.get("slug")):
        return member["slug"]
    named = [note.get("slot"), note.get("session_key")]
    for name in named:
        slug = member_slug_for_slot(name)
        if slug is not None:
            return slug
    walked: set[str] = set()
    for name in (publisher, *named):
        if not isinstance(name, str) or not name:
            continue
        slot = state.get_slot(caller_slot_key(state, name))
        if slot is None or slot.key in walked:
            continue
        walked.add(slot.key)
        thread = next((s for s in (slot, *_creators(state, slot)) if slot_is_mate_thread(s)), None)
        slug = member_slug_for_slot(thread.key) if thread is not None else None
        if slug is not None:
            return slug
    return None


def _about_an_approval(note: dict[str, Any]) -> bool:
    """Whether *note* is the gateway's report that a tool approval expired unanswered.

    That report shares the ``agent`` kind and channel with a Bot's own notes, so its
    title names it. A Bot note that copies the title only loses its rule.
    """
    # Deferred: turn_dispatch is a chat-turn module, kept off the delivery import path.
    from kiro_crew.dashboard.turn_dispatch import APPROVAL_EXPIRED_NOTE_TITLE

    return note.get("source") == "system" and note.get("title") == APPROVAL_EXPIRED_NOTE_TITLE


def _learn_from(state: Any, note: dict[str, Any], publisher: str | None) -> None:
    """Stamp a Bot's note that can teach with its Bot, then apply the Bot's rule for it.

    The caller runs it only for a note that is not urgent and not ``dnd_exempt``
    (RFC 3.2); it does nothing while ``dashboard.note_feedback`` is off. A note a
    channel mute already silenced keeps the mute and takes no rule. A ``restricted``
    note (an Incognito or Temporary chat's) is not stamped, as such a chat learns
    nothing, but its Bot's rule still shapes it: reading a rule learns nothing.
    Memory only; the gateway entrypoints and switch-on path start the rule-file read.
    """
    rules = getattr(state, "notification_bot_rules", None)
    if not isinstance(rules, BotNoteRules) or not feedback_on():
        return
    bot = bot_for_note(state, note, publisher)
    if bot is None:
        return
    if note.get("restricted") is not True:
        note["learn_bot"] = bot
    if not note.get("silenced"):
        apply_rule(note, rules.rule_for(bot, note.get("channel")))


def load_rules_soon(state: Any) -> None:
    """Start one read of the learned rule file in a worker while ``dashboard.note_feedback`` is on.

    Called after the socket binds and when the switch turns on, never on the boot path
    or the loop. Until the read finishes no rule applies; a write and the rules list read
    the file themselves when no read has succeeded.
    """
    rules = getattr(state, "notification_bot_rules", None)
    if not isinstance(rules, BotNoteRules) or not feedback_on():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # Off the loop: this thread may block.
        rules.load()
        return
    task = loop.create_task(asyncio.to_thread(rules.load))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def names_restricted_chat(state: Any, note: dict[str, Any]) -> bool:
    """Whether an Incognito or Temporary chat published *note*, or *note* names one.

    Such a note is marked ``restricted`` on delivery: the bell shows it like any other,
    and an export or a snapshot leaves it out (``bus.without_restricted_notes``), as it
    leaves out that chat's transcript.
    """
    from kiro_crew.dashboard.handlers._shared import is_restricted_session_key

    for field in ("publisher_session", "session_key", "slot", "history_key"):
        name = note.get(field)
        if isinstance(name, str) and is_restricted_session_key(state, name):
            return True
    return False


def _with_transcript_key(state: Any, meta: dict | None) -> dict | None:
    """*meta* with the transcript key of the open tab its ``slot`` names, unless it has one.

    Resume chat needs it once the tab closes: a cron or Task Runner tab is not named
    after its transcript. Only the gateway's own notes pass here; an app pushes its
    note to the bus.
    """
    if not meta or not meta.get("slot") or "history_key" in meta:
        return meta
    from kiro_crew.dashboard.chat_utils import slot_history_key

    slot = state.get_slot(meta["slot"])
    return meta if slot is None else {**meta, "history_key": slot_history_key(slot)}


def dnd_suppresses(state: Any) -> bool:
    """Whether the gateway's Do Not Disturb is on, timed or manual (``notifications/dnd.py``).

    A state with no Do Not Disturb store (a bare or mocked test state) never
    suppresses.
    """
    dnd = getattr(state, "notification_dnd", None)
    return isinstance(dnd, DoNotDisturb) and dnd.suppresses()


def unread_count(notes: Iterable[dict[str, Any]], *, on: bool = False) -> int:
    """How many of *notes* still need the user: not read, and not passive.

    Counted from the notes themselves on every read, so acknowledging a note,
    deleting one, an expiry sweep and a gateway restart all agree with it. The
    rule is the bell badge's (``shell/topbar/shellHeader.tsx``): a passive note
    and a silenced one (a muted channel or session, which delivery also forces
    to passive) are history, not attention.

    With Smart notification *on* (``inbox.counts_unread``), only an unread note that
    waits counts, the dashboard's own count then.
    """
    return sum(1 for note in notes if inbox.counts_unread(note, on=on))


def unsaved(state: Any, ts: Any, done: bool) -> bool:
    """Whether a change to the note stamped *ts* that answered *done* could not be saved:
    the note is still there. With no such note there was nothing to change."""
    return not done and any(note.get("ts") == ts for note in state._notification_log)


def _priority_rank(note: dict[str, Any]) -> int:
    """0 for the most urgent priority; an unknown priority ranks as the default."""
    priority = note.get("priority")
    return PRIORITIES.index(priority if priority in PRIORITIES else "default")


def _notes_held_under(state: Any, source: Any, key: Any) -> list[dict[str, Any]]:
    """The stored notes *source* published under *key*; none for a note without a key."""
    if not key:
        return []
    return [
        held
        for held in state._notification_log
        if held.get("key") == key and held.get("source") == source
    ]


def _remove_keyed_notes(state: Any, source: Any, key: Any) -> None:
    """Remove the stored notes *source* published under *key*.

    A key names a note within its source, so two sources never collide. A note
    without a key is never matched.
    """
    if not key:
        return
    state._notification_log[:] = [
        held
        for held in state._notification_log
        if not (held.get("key") == key and held.get("source") == source)
    ]


#: An unread note said again within this long only counts up. Past it the repeat is
#: delivered as a note of its own, so a fault nobody looked at is heard again.
REPEAT_QUIET_SECS = 3600.0

#: What two deliveries of the same news differ in: when each came, and what was
#: recorded on the first one since.
_REPEAT_IGNORES = frozenset({"ts", "tag", "repeats", "repeated_at", "acked", "feedback"})


def _repeated_note(state: Any, note: dict[str, Any]) -> dict[str, Any] | None:
    """The unread stored note that *note* says again, word for word; else ``None``.

    Only what an app or an edition publishes is folded. The gateway's own notes
    (``source`` ``system``) carry reminders, job results and agents' messages, where the
    same words again are a new event the person asked for. A keyed note already has a
    way to take its last one's place.
    """
    if note.get("source") in (None, "", "system") or note.get("key"):
        return None
    said = {k: v for k, v in note.items() if k not in _REPEAT_IGNORES}
    for held in reversed(state._notification_log):
        if (
            held.get("source") == note["source"]
            and held.get("title") == note.get("title")
            and not held.get("acked")
            and isinstance(held.get("ts"), str)
            and {k: v for k, v in held.items() if k not in _REPEAT_IGNORES} == said
        ):
            return held
    return None


def _times_said(note: dict[str, Any]) -> int:
    """How often the stored *note* was said; once for a count that is no count."""
    times = note.get("repeats")
    return times if type(times) is int and times > 1 else 1


def _seconds_between(earlier: Any, later: Any) -> float | None:
    """The seconds from one note stamp to another; ``None`` for one that is no time."""
    try:
        gap = datetime.fromisoformat(later) - datetime.fromisoformat(earlier)
    except (TypeError, ValueError):
        return None
    return gap.total_seconds()


class NotificationCoordinator:
    """Coordinate notification state while the DashboardState facade owns it."""

    def __init__(
        self,
        *,
        logger_provider: Callable[[], logging.Logger],
        payload_from_legacy: Callable[..., Any],
        validation_error: type[Exception],
        redact_value: Callable[[Any], Any],
        sweep_expired: Callable[[list[dict[str, Any]]], int],
        persist_one: Callable[[dict[str, Any]], bool],
        rewrite_all: Callable[[list[dict[str, Any]]], bool],
        executor_provider: Callable[[], Executor],
        max_persisted: int,
        web_push_fanout: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._logger_provider = logger_provider
        self._payload_from_legacy = payload_from_legacy
        self._validation_error = validation_error
        self._redact_value = redact_value
        self._sweep_expired = sweep_expired
        self._persist_one = persist_one
        self._rewrite_all = rewrite_all
        self._executor_provider = executor_provider
        self._max_persisted = max_persisted
        # Optional secondary sink: fan the delivered note out to browser Web
        # Push subscriptions. Placed after local delivery so it inherits the
        # redaction and channel-settings (mute/priority) already applied to the
        # note. None keeps the coordinator usable without a push subsystem
        # (e.g. bare test states), so delivery never depends on it.
        self._web_push_fanout = web_push_fanout
        self._full_rewrite_lock: asyncio.Lock | None = None
        self._full_rewrite_loop: asyncio.AbstractEventLoop | None = None
        self._keyed_write_in_flight = False
        # The rewrite still waiting for the lock and the changes it will make, which a
        # later caller joins (:meth:`rewrite`).
        self._queued_rewrite: tuple[asyncio.Task[bool], dict[Any, dict[str, Any] | None]] | None = (
            None
        )
        # The notes the person marked unread since the gateway started: the inbox's check
        # that a wait is over (``inbox_settle.settle_ended_waits``) leaves them listed.
        self.kept_unread: set[Any] = set()
        # The waiting notes whose wait ended while Smart notification was off, when nothing
        # but the person reads a note: read once the setting is on.
        self.ended_while_off: set[Any] = set()
        # The Task Runner runs a note has led to, which the page keeps listing once the
        # note is cleared (``task_run_notices.runs_the_bell_leads_to``).
        self.led_runs: set[str] = set()

    def _rewrite_lock(self) -> asyncio.Lock:
        """Return this state's lock, bound lazily to the running loop."""
        loop = asyncio.get_running_loop()
        if self._full_rewrite_lock is None or self._full_rewrite_loop is not loop:
            self._full_rewrite_lock = asyncio.Lock()
            self._full_rewrite_loop = loop
        return self._full_rewrite_lock

    def notify(
        self,
        state: Any,
        kind: str,
        title: str,
        body: str,
        *,
        meta: dict | None,
        url: str | None,
        actions: list[dict[str, Any]] | None,
        channel: str | None = None,
        member: dict[str, str] | None = None,
        publisher_session: str | None = None,
        i18n: dict[str, Any] | None = None,
        dnd_exempt: bool = False,
        waits_on_person: bool = False,
        kas_ask: str = "",
    ) -> dict[str, Any] | None:
        """Validate a legacy notification, deliver it through the bus and return the note."""
        try:
            payload = self._payload_from_legacy(
                kind,
                title,
                body,
                _with_transcript_key(state, meta),
                url=url,
                actions=actions,
                channel=channel,
                member=member,
                publisher_session=publisher_session,
                i18n=i18n,
                dnd_exempt=dnd_exempt,
                waits_on_person=waits_on_person,
                **inbox.wait_fields(kas_ask=kas_ask),
            )
            return state.notification_bus.push(payload)
        except self._validation_error:
            # Existing producers rely on invalid legacy payloads being dropped,
            # not raised back through unrelated work.
            self._logger_provider().warning(
                "Dropped invalid notification (kind=%s)", kind, exc_info=True
            )
            return None

    def deliver(self, state: Any, note: dict[str, Any]) -> None:
        """Apply settings, fan out, and queue durable notification storage."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None and self._handed_to_serving_loop(state, note):
            return
        if names_restricted_chat(state, note):
            note["restricted"] = True
        # Delivery-only metadata: read here, so it is never redacted, stored or sent.
        publisher = note.pop("publisher_session", None)
        dnd_exempt = note.pop("dnd_exempt", None) is True
        waits_on_person = note.pop("waits_on_person", None) is True
        # Urgency is what the producer asked for, read before the user's channel
        # settings reshape it: a blanket channel override must not exempt a mute.
        produced_priority = note.get("priority")
        urgent = produced_priority == "critical" or note.get("channel") in PROTECTED_CHANNELS
        for key, value in note.items():
            if key != "ts":
                note[key] = self._redact_value(value)
        state.notification_channel_settings.apply(note)
        # Stamped after redaction so every surface (the WebSocket note the tab
        # toasts from, the stored row, the Web Push payload) carries one tag.
        note["tag"] = native_notification_tag(note)
        # A Bot's rule is per Bot, so it follows the per-channel settings; Do Not
        # Disturb and the session mute below still silence what it raised. A note about
        # an approval takes no rule, as a note on system.approval takes none.
        if not urgent and not dnd_exempt and not _about_an_approval(note):
            _learn_from(state, note, publisher)
        # Applied last, so a channel priority override cannot undo either rule. Do Not
        # Disturb also spares a dnd_exempt note and one that override made critical;
        # a session mute spares neither.
        dnd_holds = not (urgent or dnd_exempt or note.get("priority") == "critical")
        if (dnd_holds and dnd_suppresses(state)) or (
            not urgent and publisher and session_is_muted(state, publisher)
        ):
            note["silenced"] = True
            note["priority"] = "passive"
        # After both rules, so a note they silenced keeps their mark alone, and before
        # anything stores, broadcasts, pushes or bridges the note, so every surface
        # reads the held priority.
        channel = note.get("channel")
        override = state.notification_channel_settings.priority_override(channel)
        inbox.stamp(
            note,
            on=inbox.enabled(),
            urgent=urgent,
            dnd_exempt=dnd_exempt,
            waits_on_person=waits_on_person,
            # The person raised the channel to critical: a session or channel mute
            # silences the note but does not take it off the list.
            channel_critical=override == "critical",
            # Passive only by the channel's own default: the producer's priority
            # is that default and the person set no priority for the channel.
            passive_by_default=(
                produced_priority == "passive"
                and override is None
                and state.notification_bus.default_priority(channel) == "passive"
            ),
        )
        self._sweep_expired(state._notification_log)
        if loop is not None and _repeated_note(state, note) is not None:
            # Marks the note as one whose commit the bridge waits for; the count itself is
            # read under the lock.
            note["repeats"] = 2
            self._in_order(state, self._repeat_once_written(state, note))
            return
        # A keyed note always takes the locked write-then-commit path below, even
        # when nothing holds its key yet: its publisher may replace or dismiss it
        # next, and that change must queue behind this one rather than race it.
        if not note.get("key"):
            self._hold(state, note)
            state._broadcast(note)
            self._send_to_web_push(note)
            if loop is None:
                self._persist_one(note)
                state.last_notification_persist = None
            else:
                # An append mutates memory and enters the FIFO in one synchronous
                # step; locked snapshots do the same, so later appends remain later.
                state.last_notification_persist = loop.run_in_executor(
                    self._executor_provider(), self._persist_one, dict(note)
                )
            return

        if loop is None:
            rows, held_snapshot, evicted = self._replacement_rows(state, note)
            if self._rewrite_all(rows):
                self._commit_replacement(state, note, held_snapshot, evicted)
                state._broadcast(note)
                self._send_to_web_push(note)
            state.last_notification_persist = None
            return

        async def _replace_once_written() -> bool:
            async with self._rewrite_lock():
                self._keyed_write_in_flight = True
                try:
                    rows, held_snapshot, evicted = self._replacement_rows(state, note)
                    if not await loop.run_in_executor(
                        self._executor_provider(), self._rewrite_all, rows
                    ):
                        return False
                    self._commit_replacement(state, note, held_snapshot, evicted)
                    state._broadcast(note)
                    self._send_to_web_push(note)
                    return True
                finally:
                    try:
                        self._trim_held_notes(state)
                    finally:
                        self._keyed_write_in_flight = False

        self._in_order(state, _replace_once_written())

    @staticmethod
    def _in_order(state: Any, write: Coroutine[Any, Any, bool]) -> None:
        """Start one locked write-then-commit and make it the delivery's persist job."""
        operation = asyncio.create_task(write)
        # The loop holds tasks weakly; once a caller cancels the shield, this set
        # is what keeps the write-then-commit alive until it finishes.
        state._background_tasks.add(operation)
        operation.add_done_callback(state._background_tasks.discard)
        state.last_notification_persist = asyncio.shield(operation)

    async def _repeat_once_written(self, state: Any, note: dict[str, Any]) -> bool:
        """Count *note* on the unread note it says again, or let it take that one's place.

        The match is made under the rewrite lock, so a note being deleted or read is never
        counted on. Nothing changes and nobody is told unless the file was written.
        """
        loop = asyncio.get_running_loop()
        async with self._rewrite_lock():
            self._keyed_write_in_flight = True
            try:
                repeated = _repeated_note(state, note)
                note.pop("repeats", None)
                if repeated is not None:
                    note["repeats"] = _times_said(repeated) + 1
                    gap = _seconds_between(repeated.get("ts"), note.get("ts"))
                    if gap is not None and 0 <= gap < REPEAT_QUIET_SECS:
                        return await self._count_repeat(state, note, repeated)
                # Heard again: the new note stands for every earlier one.
                replaced = [] if repeated is None else [repeated]
                rows, held_snapshot, evicted = self._rows_with(state, note, replaced)
                if not await loop.run_in_executor(
                    self._executor_provider(), self._rewrite_all, rows
                ):
                    return False
                state._notification_log[:] = [
                    held for held in state._notification_log if held is not repeated
                ]
                self._commit_replacement(state, note, held_snapshot, evicted)
                if repeated is not None:
                    state.broadcast_ws("notification_dismiss", {"ts": repeated["ts"]})
                state._broadcast(note)
                self._send_to_web_push(note)
                return True
            finally:
                try:
                    self._trim_held_notes(state)
                finally:
                    self._keyed_write_in_flight = False

    async def _count_repeat(
        self, state: Any, note: dict[str, Any], repeated: dict[str, Any]
    ) -> bool:
        """Count *note* on the listed *repeated*, which keeps its place and its stamp, so a
        card open on it stays open. ``quiet`` keeps the bridge from sending it again."""
        fields = {"repeats": note["repeats"], "repeated_at": note["ts"]}
        rows = [
            {**held, **fields} if held is repeated else dict(held)
            for held in state._notification_log
        ]
        if not await asyncio.get_running_loop().run_in_executor(
            self._executor_provider(), self._rewrite_all, rows
        ):
            return False
        repeated.update(fields)
        note.update(ts=repeated["ts"], quiet=True)
        state.broadcast_ws("notification_repeat", {"ts": repeated["ts"], **fields})
        return True

    def _handed_to_serving_loop(self, state: Any, note: dict[str, Any]) -> bool:
        """Queue a worker thread's delivery on the gateway's serving loop.

        A keyed rewrite snapshots the log and replaces the file under the serving
        loop's lock, so a worker thread appending to that file directly could
        land between the two and be lost on disk. Delivering on the loop puts the
        append in the same FIFO as the rewrite. With no serving loop, or one that
        has stopped, nothing can be rewriting, so the caller delivers inline.
        """
        serving_loop = getattr(state, "serving_loop", None)
        if serving_loop is None or serving_loop.is_closed() or not serving_loop.is_running():
            return False
        try:
            serving_loop.call_soon_threadsafe(self.deliver, state, note)
        except RuntimeError:
            return False
        return True

    def _send_to_web_push(self, note: dict[str, Any]) -> None:
        """Hand a delivered note to the Web Push sink when it would raise a banner.

        Called only once the note is in memory and broadcast, so a keyed note whose
        write failed never reaches a closed device. A silenced (muted) note and a
        passive one are history only, the same gate the unread badge uses, and a
        quiet replacement lands in the bell unannounced, as the open tab's banner
        leaves it out (``useNativeNotification``). Best-effort: the sink schedules
        its own async delivery, so a failure to schedule is logged and never undoes
        the local delivery that already landed.
        """
        if self._web_push_fanout is None:
            return
        if note.get("silenced") or note.get("priority") == "passive" or note.get("quiet"):
            return
        if note.get("channel") in BELL_ONLY_CHANNELS:
            return
        from kiro_crew.dashboard.ws_event_scope import owner_only_note

        if owner_only_note(note):
            # A push subscription records no reader, and the store can hold a row a
            # Shared Crew teammate stored on a gateway that let a teammate subscribe
            # (subscribing is the owner's alone, ``web_push.subscribe``), so a note only
            # the machine owner may read stays in the bell.
            return
        try:
            self._web_push_fanout(dict(note))
        except Exception:
            self._logger_provider().warning("Web push fan-out failed to schedule", exc_info=True)

    @staticmethod
    def _stamp_replacement(note: dict[str, Any], replaced: list[dict[str, Any]]) -> None:
        note.pop("quiet", None)
        note.pop("replaced", None)
        if not replaced:
            return
        note["replaced"] = True
        # With Smart notification off a held note is served with the priority it had
        # before it was held (``inbox.as_served``), so a replacement is compared with
        # that one: a same-priority update stays quiet after the setting is turned off.
        on = inbox.enabled()
        ranks = [
            _priority_rank(old if on else {"priority": inbox.expiry_priority(old)})
            for old in replaced
        ]
        if _priority_rank(note) >= min(ranks):
            note["quiet"] = True

    def _replacement_rows(
        self, state: Any, note: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """The rows to write, the live notes they were read from, and the notes the ring
        evicts: decided once, so the setting changing during the write cannot make memory
        evict another note than the file did."""
        replaced = _notes_held_under(state, note.get("source"), note.get("key"))
        self._stamp_replacement(note, replaced)
        return self._rows_with(state, note, replaced)

    def _rows_with(
        self, state: Any, note: dict[str, Any], replaced: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """:meth:`_replacement_rows` for *note* in the place of the *replaced* notes."""
        gone = {id(held) for held in replaced}
        held_snapshot = [held for held in state._notification_log if id(held) not in gone]
        live = [*held_snapshot, note]
        kept = set(inbox.kept_now(live, self._max_persisted))
        rows = [dict(held) for index, held in enumerate(live) if index in kept]
        evicted = [held for index, held in enumerate(live) if index not in kept]
        return rows, held_snapshot, evicted

    def _commit_replacement(
        self,
        state: Any,
        note: dict[str, Any],
        held_snapshot: list[dict[str, Any]],
        evicted: list[dict[str, Any]],
    ) -> None:
        if note.get("key"):
            _remove_keyed_notes(state, note.get("source"), note.get("key"))

        # Matched by identity: the snapshot keeps these rows alive, so their ids are unique.
        snapshot_ids = {id(snapshot_row) for snapshot_row in held_snapshot}
        insert_at = 0
        for index, held in enumerate(state._notification_log):
            if id(held) in snapshot_ids:
                insert_at = index + 1
        state._notification_log.insert(insert_at, note)
        gone = {id(held) for held in evicted}
        state._notification_log[:] = [
            held for held in state._notification_log if id(held) not in gone
        ]

        self._trim_held_notes(state)

    def _trim_held_notes(self, state: Any) -> None:
        log = state._notification_log
        if len(log) <= self._max_persisted:
            return
        # The store's one ring rule (``inbox.kept_now``), so memory evicts what
        # the file trim, the rewrite and the load evict.
        kept = inbox.kept_now(log, self._max_persisted)
        log[:] = [log[index] for index in kept]

    def _hold(self, state: Any, note: dict[str, Any]) -> None:
        state._notification_log.append(note)
        if not self._keyed_write_in_flight:
            self._trim_held_notes(state)

    @staticmethod
    def register_sse(state: Any) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        state._sse_queues.append(queue)
        return queue

    @staticmethod
    def unregister_sse(state: Any, queue: asyncio.Queue[dict[str, Any]]) -> None:
        try:
            state._sse_queues.remove(queue)
        except ValueError:
            pass

    async def rewrite(
        self, state: Any, changes: Mapping[Any, bool | dict[str, Any] | None] | None = None
    ) -> bool:
        """Durably rewrite the log after all earlier FIFO append jobs, with *changes* made.

        *changes* names notes by their stamp: ``True`` marks one read, ``False`` unread,
        and ``None`` removes it; a dict sets those fields, its ``"acked"`` among them. The
        rows are written first; memory changes, and each change is announced, only once
        that lands. So a failed write changes nothing, and the ring evicts by the read
        state the file holds.

        A caller that arrives while another rewrite still waits for the lock joins
        that one: its snapshot is taken once the lock is held, so one write carries
        both, a note's later change over its earlier one, field by field. A burst of
        single-note changes (a day's clear, the acks of a chat's unread notes) then costs a
        few rewrites, not one per note.
        """
        loop = asyncio.get_running_loop()
        queued = self._queued_rewrite
        if queued is None or queued[0].done() or queued[0].get_loop() is not loop:
            merged: dict[Any, dict[str, Any] | None] = {}
            task = asyncio.create_task(self._rewrite_once_locked(state, merged))
            queued = self._queued_rewrite = (task, merged)
            # As for dismissal: the set keeps the shared write alive when the caller
            # that started it is cancelled, so the callers that joined it still land.
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
        task, merged = queued
        for ts, change in (changes or {}).items():
            # A removed note stays removed, whatever is asked of it after that.
            if (earlier := merged.get(ts, {})) is not None:
                fields = {"acked": change} if isinstance(change, bool) else change
                merged[ts] = None if fields is None else {**earlier, **fields}
        return await asyncio.shield(task)

    async def _rewrite_once_locked(
        self, state: Any, changes: dict[Any, dict[str, Any] | None]
    ) -> bool:
        async with self._rewrite_lock():
            # A change made from here on may miss this snapshot, so its caller
            # starts the next rewrite rather than joining this one.
            if self._queued_rewrite is not None and self._queued_rewrite[1] is changes:
                self._queued_rewrite = None
            chosen = {
                id(note): changes[ts]
                for note in state._notification_log
                if (ts := note.get("ts")) in changes
            }
            targets = [note for note in state._notification_log if id(note) in chosen]
            rows = [
                {**note, **fields} if (fields := chosen.get(id(note))) else dict(note)
                for note in state._notification_log
                if chosen.get(id(note), True) is not None
            ]
            # A note delivered meanwhile is not trimmed against the state this write is
            # replacing: the ring is held once memory agrees with the file.
            self._keyed_write_in_flight = True
            try:
                if not await asyncio.get_running_loop().run_in_executor(
                    self._executor_provider(), self._rewrite_all, rows
                ):
                    return False
                if any(change is None for change in chosen.values()):
                    state._notification_log = [
                        note
                        for note in state._notification_log
                        if chosen.get(id(note), True) is not None
                    ]
                for note in targets:
                    fields = chosen[id(note)]
                    if fields is None:
                        event = "notification_dismiss"
                    else:
                        note.update(fields)
                        read = fields["acked"]
                        event = "notification_ack" if read else "notification_unack"
                        (self.kept_unread.discard if read else self.kept_unread.add)(note["ts"])
                    state.broadcast_ws(event, {"ts": note["ts"]})
                # Only what the store still holds: a removed note's mark goes with it.
                self.kept_unread &= {n.get("ts") for n in state._notification_log}
                return True
            finally:
                try:
                    self._trim_held_notes(state)
                finally:
                    self._keyed_write_in_flight = False

    async def dismiss(self, state: Any, *, source: str, key: str) -> tuple[bool, bool]:
        """Persist, then remove the note *source* published under *key*.

        Returns ``(removed, persisted)``. A failed rewrite leaves committed
        memory and open views unchanged, so the dismissal remains retryable.
        """

        async def _dismiss_once_written() -> tuple[bool, bool]:
            async with self._rewrite_lock():
                matched = _notes_held_under(state, source, key)
                if not matched:
                    return False, True
                matched_timestamps = [note.get("ts") for note in matched]
                self._keyed_write_in_flight = True
                try:
                    rows = [
                        dict(note)
                        for note in state._notification_log
                        if not (note.get("key") == key and note.get("source") == source)
                    ]
                    if not await asyncio.get_running_loop().run_in_executor(
                        self._executor_provider(), self._rewrite_all, rows
                    ):
                        return True, False
                    _remove_keyed_notes(state, source, key)
                    self._trim_held_notes(state)
                    for timestamp in matched_timestamps:
                        state.broadcast_ws("notification_dismiss", {"ts": timestamp})
                    return True, True
                finally:
                    try:
                        self._trim_held_notes(state)
                    finally:
                        self._keyed_write_in_flight = False

        operation = asyncio.create_task(_dismiss_once_written())
        state._background_tasks.add(operation)
        operation.add_done_callback(state._background_tasks.discard)
        return await asyncio.shield(operation)

    async def clear_visible(
        self, state: Any, hidden: Callable[[dict[str, Any]], bool]
    ) -> tuple[bool, list[Any]]:
        """Persist, then clear every note *hidden* does not withhold from this caller.

        Returns ``(persisted, cleared timestamps)``. As :meth:`dismiss`: the rows are
        written first and only the notes captured are removed from memory once that
        lands, so a failed write changes nothing and a note delivered meanwhile stays.
        """

        async def _clear_once_written() -> tuple[bool, list[Any]]:
            async with self._rewrite_lock():
                cleared = [note for note in state._notification_log if not hidden(note)]
                self._keyed_write_in_flight = True
                try:
                    rows = [dict(note) for note in state._notification_log if hidden(note)]
                    if not await asyncio.get_running_loop().run_in_executor(
                        self._executor_provider(), self._rewrite_all, rows
                    ):
                        return False, []
                    gone = {id(note) for note in cleared}
                    state._notification_log = [
                        note for note in state._notification_log if id(note) not in gone
                    ]
                    timestamps = [note.get("ts") for note in cleared]
                    for timestamp in timestamps:
                        state.broadcast_ws("notification_dismiss", {"ts": timestamp})
                    return True, timestamps
                finally:
                    try:
                        self._trim_held_notes(state)
                    finally:
                        self._keyed_write_in_flight = False

        operation = asyncio.create_task(_clear_once_written())
        state._background_tasks.add(operation)
        operation.add_done_callback(state._background_tasks.discard)
        return await asyncio.shield(operation)

    async def acknowledge_visible(
        self, state: Any, hidden: Callable[[dict[str, Any]], bool] | None
    ) -> list[Any] | None:
        """Persist, then mark read every unread note *hidden* does not withhold; ``None``
        withholds nothing.

        Returns the stamps it marked read, or ``None`` when they could not be written. As
        :meth:`rewrite`: the rows are written first and memory changes only once that lands.
        The notes are chosen once every change asked for earlier is written, so a Mark unread
        still being saved is read by this one; a change asked for after this one is written
        after it, so a Mark unread that arrives meanwhile is the later choice and stands.
        """
        # No later change joins a rewrite that was queued ahead of this one.
        self._queued_rewrite = None

        async def _ack_once_written() -> list[Any] | None:
            async with self._rewrite_lock():
                targets = [
                    note
                    for note in state._notification_log
                    if not note.get("acked") and not (hidden is not None and hidden(note))
                ]
                if not targets:
                    if hidden is None:
                        state.broadcast_ws("notification_ack", {"ts": "*"})
                    return []
                chosen = {id(note) for note in targets}
                # A note delivered meanwhile is not trimmed against the read state this
                # write is replacing: the ring is held once memory agrees with the file.
                self._keyed_write_in_flight = True
                try:
                    rows = [
                        {**note, "acked": True} if id(note) in chosen else dict(note)
                        for note in state._notification_log
                    ]
                    if not await asyncio.get_running_loop().run_in_executor(
                        self._executor_provider(), self._rewrite_all, rows
                    ):
                        return None
                    marked = [note.get("ts") for note in targets]
                    for note in targets:
                        note["acked"] = True
                    # The whole feed is one frame, unless a note arrived while it was
                    # written: that one is unread, and "*" would read it in every view.
                    whole = hidden is None and all(n.get("acked") for n in state._notification_log)
                    for ts in ["*"] if whole else marked:
                        state.broadcast_ws("notification_ack", {"ts": ts})
                    return marked
                finally:
                    try:
                        self._trim_held_notes(state)
                    finally:
                        self._keyed_write_in_flight = False

        operation = asyncio.create_task(_ack_once_written())
        state._background_tasks.add(operation)
        operation.add_done_callback(state._background_tasks.discard)
        return await asyncio.shield(operation)

    async def set_feedback(self, state: Any, ts: str, answer: str) -> bool | None:
        """Persist, then store *answer* as the ``feedback`` of the note *ts*.

        ``None`` when no stored note has *ts*; else whether it was written. As in
        :meth:`acknowledge_visible`, the rows are written first and memory changes only
        once that lands, so a failed write leaves the note as it was. A note that
        already holds *answer* is not written again. Each change tells the owner's
        and teammates' open tabs with a ``notification_feedback`` frame.
        """

        async def _set_once_written() -> bool | None:
            async with self._rewrite_lock():
                target = next((n for n in state._notification_log if n.get("ts") == ts), None)
                if target is None:
                    return None
                if target.get("feedback") == answer:
                    return True
                # As every rewrite: a note delivered meanwhile is not trimmed against the
                # rows this write is replacing; the ring is held once memory agrees.
                self._keyed_write_in_flight = True
                try:
                    rows = [
                        {**note, "feedback": answer} if note is target else dict(note)
                        for note in state._notification_log
                    ]
                    if not await asyncio.get_running_loop().run_in_executor(
                        self._executor_provider(), self._rewrite_all, rows
                    ):
                        return False
                    target["feedback"] = answer
                    state.broadcast_ws_owners(
                        "notification_feedback", {"ts": ts, "feedback": answer}
                    )
                    return True
                finally:
                    try:
                        self._trim_held_notes(state)
                    finally:
                        self._keyed_write_in_flight = False

        operation = asyncio.create_task(_set_once_written())
        state._background_tasks.add(operation)
        operation.add_done_callback(state._background_tasks.discard)
        return await asyncio.shield(operation)

    async def delete(self, state: Any, ts: str) -> bool:
        """Persist, then remove the note stamped *ts* (:meth:`_change_one`)."""
        return await self._change_one(state, ts, None)

    async def set_acknowledged(
        self, state: Any, ts: str, *, acknowledged: bool, fields: dict[str, Any] | None = None
    ) -> bool:
        """Persist, then mark the note stamped *ts* read or unread (:meth:`_change_one`),
        with *fields* set in the same write."""
        return await self._change_one(state, ts, {**(fields or {}), "acked": acknowledged})

    async def _change_one(self, state: Any, ts: Any, change: dict[str, Any] | None) -> bool:
        """``False`` when no note has that stamp, and when the file could not be written
        (:func:`unsaved` tells which). *ts* is the caller's own value, so it may be anything."""
        if not isinstance(ts, str) or all(n.get("ts") != ts for n in state._notification_log):
            return False
        return await self.rewrite(state, {ts: change})

    async def acknowledge_where(self, state: Any, matches: Callable[[dict[str, Any]], bool]) -> int:
        """Persist once, then acknowledge every unread note *matches* accepts.

        For a producer retiring the notes whose subject it has seen resolved.
        Acks, never deletes: the note stays in the feed, read. Returns how many were
        read: 0 when the file could not be written, and they stay unread.
        """
        changes: dict[str, bool | None] = {
            ts: True
            for note in state._notification_log
            if not note.get("acked")
            and isinstance(ts := note.get("ts"), str)
            and ts
            and matches(note)
        }
        return len(changes) if changes and await self.rewrite(state, changes) else 0

    async def resolve_skill_reviews(self, state: Any, slug: str, consumed_at: str) -> int:
        """Acknowledge only the consumed generation of one skill review."""
        if not slug or not consumed_at:
            return 0
        return await self.acknowledge_where(
            state,
            lambda note: note.get("channel") == "system.skills"
            and note.get("slug") == slug
            and note["ts"] <= consumed_at,
        )

    @staticmethod
    async def clear(state: Any) -> None:
        """Clear clients before awaiting disk so a concurrent delivery survives."""
        state._notification_log.clear()
        state.broadcast_ws("notifications_clear", {})
        await state._rewrite_notifications_async()
