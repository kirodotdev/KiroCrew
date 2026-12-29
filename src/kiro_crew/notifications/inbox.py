"""The notification inbox rule: only a note that waits on the person announces itself.

Behind the Smart notification setting ``dashboard.smart_notification`` (Settings >
Notifications, default off). While it is on, ``NotificationCoordinator.deliver`` stamps every note that Do Not
Disturb or a session mute has not already silenced with :data:`INBOX_FIELD`:

- :data:`INBOX_WAITING` when the note waits on the person: the test Do Not Disturb
  uses to let a note through (the producer asked for ``critical``, the channel is
  protected (``system.approval``), the producer marked it ``dnd_exempt``, or the
  user's channel settings made it ``critical``), or the producer marked it
  ``waits_on_person``: something stays stopped until the person acts (a paused run,
  loop, job or chat), a request needs their decision, or they asked to be reminded.
  Work that ended, failed or not, reports and is held. A waiting note that asks now
  (``dnd_exempt``) and is passive only by its channel's default is delivered as
  ``default``, so it announces itself; every other waiting note keeps its priority, so
  an update notice still waits in the bell without a banner or a sound.
- :data:`INBOX_HELD` for every other note. It is stored, and its priority
  becomes ``passive``, which already keeps it out of the sound, the banner, the OS
  toast, Web Push and the unread count; the bridge skips it on the field, since a
  route at floor ``all`` admits passive notes.

With the setting off, a note that waits is only marked :data:`WAITS_FIELD`, and nothing
else about it changes: what waits is then listed once the setting is turned on
(:func:`is_waiting`). A chat's own ``[OPTIONS:]`` reply is not marked: its chat lists
that choice for as long as it is live. The bus stays policy-free: both fields are only reserved note keys
there, so producer ``meta`` cannot set them.

A held note is still stored, so turning the setting off shows it again; while the
setting is on the dashboard lists only waiting notes, and the notification store's
ring evicts a note that does not wait before one that does (:func:`kept_in_ring`).
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

#: The setting that turns the rule on: ``dashboard.smart_notification``, default off.
SETTING_FIELD = "smart_notification"
SETTING_KEY = f"dashboard.{SETTING_FIELD}"

#: The note field the delivery sink stamps, and its two values.
INBOX_FIELD = "inbox"
INBOX_WAITING = "waiting"
INBOX_HELD = "held"
#: On a note stored while the setting was off: it waits on the person. Nothing reads it
#: while the setting stays off; turning it on then lists what was already waiting.
WAITS_FIELD = "waits"
#: On a note its producer marked ``dnd_exempt`` (it asks now, or a chat failed) or urgent, so
#: whatever priority the person gave its channel. A hub that lists this crew's inbox or shows
#: its pane reads it to let the note through its own Do Not Disturb.
ASKS_NOW_FIELD = "asks_now"
#: The priority a note had before the rule changed it: a held note made passive, or a
#: waiting one raised to ``default``. Alerts read ``priority``; what the note is with the
#: setting off reads this one (:func:`as_served`, :func:`expiry_priority`).
HELD_PRIORITY_FIELD = "held_priority"


def _on(cfg: Any) -> bool:
    """Whether *cfg* turns Smart notification on: only an exact ``True`` does."""
    dashboard = getattr(cfg, "dashboard", None)
    return getattr(dashboard, SETTING_FIELD, None) is True


def enabled() -> bool:
    """Whether the Smart notification setting is on, as the serving loop may read it.

    Reads the config watcher's live snapshot only, never the config file: delivery
    runs on the event loop, and a load there would block it. No snapshot and an
    unreadable value read as off, and it never raises.
    """
    try:
        from kiro_crew.config import live

        snapshot = live.snapshot()
        return snapshot is not None and _on(snapshot)
    except Exception:  # noqa: BLE001 -- unreadable reads as off
        return False


def enabled_off_loop() -> bool:
    """:func:`enabled` for a caller off the event loop: the live snapshot when the
    watcher is armed, else the config file. Never raises; unreadable reads as off."""
    try:
        from kiro_crew.config import live

        snapshot = live.snapshot()
        if snapshot is None:
            from kiro_crew.config.loader import KiroCrewConfig

            snapshot = KiroCrewConfig.load()
        return _on(snapshot)
    except Exception:  # noqa: BLE001 -- unreadable reads as off
        return False


def stamp(
    note: MutableMapping[str, Any],
    *,
    on: bool,
    urgent: bool,
    dnd_exempt: bool,
    waits_on_person: bool = False,
    passive_by_default: bool = False,
    channel_critical: bool = False,
) -> None:
    """Stamp *note* ``waiting`` or ``held``. With the setting off (*on* false), a note
    that waits is only marked ``waits`` for a later turn-on, and nothing else changes.

    A note Do Not Disturb or a session mute silenced keeps their mark and its
    priority: it gets only the ``inbox`` field, so one that waits is still listed
    (Do Not Disturb never loses a note) while every interrupt and every unread count
    leaves it out (``counts_unread``).

    *urgent* is the producer's own urgency (``critical`` or a protected channel), read
    before channel settings; *dnd_exempt* and *waits_on_person* are the producer's
    delivery-only flags. The note's ``priority`` is the effective one, after channel
    settings. *passive_by_default* says that priority is ``passive`` only because the
    channel's default is: the producer asked for nothing else and the person set no
    priority for the channel. *channel_critical* says the person raised the note's
    channel to ``critical``: it waits even when a mute then made it passive, so the
    mute keeps its alerts and its count quiet without taking it off the list.
    """
    waits = (
        urgent
        or dnd_exempt
        or waits_on_person
        or channel_critical
        or note.get("priority") == "critical"
    )
    if dnd_exempt or urgent:
        note[ASKS_NOW_FIELD] = True
    if not on:
        # A choice its chat lists by itself while it is live (``offers_choices``) needs no
        # mark, and one answered before the setting is turned on must not come back.
        if waits and note.get("offers_choices") is not True:
            note[WAITS_FIELD] = True
        return
    if note.get("silenced"):
        note[INBOX_FIELD] = INBOX_WAITING if waits else INBOX_HELD
        return
    if waits:
        note[INBOX_FIELD] = INBOX_WAITING
        # The one place a waiting note's priority changes: a Bot's question on its channel,
        # which is quiet by default, would neither sound, show a banner nor push. Only a
        # note its producer marks as asking now (``dnd_exempt``) is raised: the channels of
        # update notices are quiet on purpose (``bus.SYSTEM_CHANNELS``), so those wait in
        # the bell. A priority the person chose for the channel is theirs and is kept.
        if dnd_exempt and passive_by_default and note.get("priority") == "passive":
            note[HELD_PRIORITY_FIELD] = "passive"
            note["priority"] = "default"
        return
    note[HELD_PRIORITY_FIELD] = note.get("priority")
    note["priority"] = "passive"
    note[INBOX_FIELD] = INBOX_HELD


def is_held(note: Any) -> bool:
    """Whether *note* is one the inbox rule held."""
    return isinstance(note, Mapping) and note.get(INBOX_FIELD) == INBOX_HELD


def expiry_priority(note: Mapping[str, Any]) -> Any:
    """The priority that decides whether *note* may expire by its ``ttl``.

    A held note's own priority from before the rule, so holding a note never makes it
    expire when it would have been kept (only passive notes expire), and turning the
    setting off still finds it. Every other note's ``priority``.
    """
    if is_held(note) and HELD_PRIORITY_FIELD in note:
        return note.get(HELD_PRIORITY_FIELD)
    return note.get("priority")


def as_served(notes: Sequence[Any], *, on: bool) -> list[Any]:
    """*notes* as a list read serves them: with Smart notification off, each note the
    rule changed carries the priority it had before (``held_priority``), so turning the
    setting off shows and counts it as it was. The stored notes are not changed, so
    turning it on again reads them as before. With it on, *notes* as they are.
    """
    if on:
        return list(notes)
    return [
        # A note produced with no priority was delivered as the default one.
        (
            {**note, "priority": note.get(HELD_PRIORITY_FIELD) or "default"}
            if isinstance(note, Mapping) and HELD_PRIORITY_FIELD in note
            else note
        )
        for note in notes
    ]


def wait_fields(
    *,
    kas_ask: str = "",
    reply_ts: str = "",
    offers_choices: bool = False,
) -> dict[str, Any]:
    """The wait-naming keywords for a notify call, only those that carry a value.

    A producer that names no wait makes the call it made before these fields
    existed, as ``dnd_exempt`` and ``waits_on_person`` are stored only when true.
    """
    fields: dict[str, Any] = {
        "kas_ask": kas_ask,
        "reply_ts": reply_ts,
        "offers_choices": offers_choices,
    }
    return {key: value for key, value in fields.items() if value}


def counts_unread(note: Mapping[str, Any], *, on: bool) -> bool:
    """Whether *note* counts as unread: the one rule of every server count.

    Not read, not silenced (Do Not Disturb or a mute holds it from every count), and,
    with Smart notification *on*, waiting (:func:`is_waiting`); off, not passive. The dashboard's
    ``noteCountsUnread`` is the same rule; both read
    ``test/fixtures/inbox_unread_cases.json``.
    """
    if note.get("acked") or note.get("silenced"):
        return False
    if on:
        return is_waiting(note)
    return note.get("priority") != "passive"


def same_wait(note: Any, *, slot: str, reply_ts: str) -> bool:
    """Whether stored *note* mirrors the live choice of chat *slot*: the reply stamped
    *reply_ts*.

    The one identity of a wait that reaches the inbox twice, as a note and as the
    chat's live ``[OPTIONS:]`` reply: the note's chat plus the reply it was cut from
    (``reply_ts``, stamped by its producer). A note that names no reply is another
    wait, whatever choices it lists: two questions can offer the same Yes and No. The
    inbox route and the dashboard (``notificationInboxModel.ts``) both read it, so each
    lists the wait once.
    """
    if not isinstance(note, Mapping) or not slot or str(note.get("slot") or "") != slot:
        return False
    ref = note.get("reply_ts")
    return isinstance(ref, str) and bool(ref) and ref == reply_ts


def mirrors_chat_wait(note: Any, *, slot: str) -> bool:
    """Whether stored *note* stands for the wait chat *slot* is listed by with Open chat.

    A KAS workflow step's ask is both a ``system.approval`` note (``kas_ask``) and the
    chat's own needs-input wait, answered in the chat; the note names that ask, so it is
    the same wait. The inbox route and the dashboard both read this rule.
    """
    return (
        isinstance(note, Mapping)
        and bool(slot)
        and str(note.get("slot") or "") == slot
        and isinstance(note.get("kas_ask"), str)
        and bool(note.get("kas_ask"))
    )


def is_one_shot(note: Mapping[str, Any]) -> bool:
    """Whether *note* is a one-time job's: that job does not run again, so Done removes the
    note. ``job_ended`` says the same of a job its script ended while the setting was off.
    Only the scheduler publishes on its channel; an app's own ``one_shot`` is not one."""
    ended = note.get("one_shot") is True or note.get("job_ended") is True
    return ended and note.get("channel") == "system.cron"


def is_waiting(note: Any) -> bool:
    """Whether stored *note* waits on the person: stamped so, or delivered while the
    setting was off and marked ``waits`` then, or critical or a one-time job's result (a
    note an older version stored carries no mark, and that job does not run again). A Bot's
    choice delivered while it was off (``offers_choices``) is its chat's own live item. The
    dashboard's ``noteWaits`` is the same rule; both read
    ``test/fixtures/inbox_unread_cases.json``.
    """
    if not isinstance(note, Mapping):
        return False
    if INBOX_FIELD in note:
        return note[INBOX_FIELD] == INBOX_WAITING
    return (
        note.get(WAITS_FIELD) is True
        or (note.get("priority") == "critical" and note.get("offers_choices") is not True)
        or is_one_shot(note)
    )


def kept_in_ring(notes: Sequence[Any], cap: int, *, on: bool) -> list[int]:
    """The indexes of *notes* (oldest first) a ring of *cap* keeps, in their order.

    With Smart notification *on*, an unread waiting note leaves only once no other
    note is left to go: every other note (held, stored with no ``inbox`` field, or
    waiting and already read) leaves first, oldest first, as with it off. So neither
    a burst of notes that need nothing nor a run of notes marked Done can push out one
    that still waits, and a held note is kept as long as an off ring would keep it,
    which is how turning the setting off shows it again. With it off, the oldest
    note leaves first, whatever it is. The
    dashboard's ring (``ringGone``) keeps the same order; both read
    ``test/fixtures/inbox_ring_cases.json``.
    """
    overflow = len(notes) - cap
    if overflow <= 0:
        return list(range(len(notes)))
    if not on:
        return list(range(overflow, len(notes)))

    def group(index: int) -> int:
        note = notes[index]
        return 1 if is_waiting(note) and not note.get("acked") else 0

    gone = set(sorted(range(len(notes)), key=lambda index: (group(index), index))[:overflow])
    return [index for index in range(len(notes)) if index not in gone]


def kept_now(notes: Sequence[Any], cap: int) -> list[int]:
    """:func:`kept_in_ring` by the live setting, for the serving loop: it reads no file.

    While the gateway starts, before the config watcher has a snapshot, the setting is
    unknown. What either rule would keep is kept then (at most twice *cap*), so a note
    that waits is never dropped by a rule the person did not choose; the next trim
    applies the one rule.
    """
    from kiro_crew.config import live

    on = enabled()
    if not on and live.snapshot() is None:
        either = set(kept_in_ring(notes, cap, on=True)) | set(kept_in_ring(notes, cap, on=False))
        return sorted(either)
    return kept_in_ring(notes, cap, on=on)
