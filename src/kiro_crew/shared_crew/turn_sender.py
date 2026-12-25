"""Who sent a Shared Crew teammate's turn, and whether that person is still admitted.

The rule, kept here alone: a turn or run rests on everyone whose words actually
reached it, and that list travels whole through every handoff (a queue, a steer, a
follow-up, a Continue or Regenerate, a retry or recovery, a restart, a sub-agent, a
workflow run). A refused or undelivered text adds nobody. A stored mark never stands
in for the live check: each call asks :func:`rights_hold` of the list again. Every
reader and writer of the list goes through the functions below; the rows of
``docs/system-specs/modules/shared-crew.md`` ("Where a teammate's rights are kept")
name each handoff.

A teammate's turn in a session holds the owner's turn rights
(``deny_override.turn_is_owners``). The rights belong to an admitted person, so the
turn carries who sent it (:data:`Senders`: one key per person whose words it runs,
more than one after a merged queue drain or a teammate's steer) and every tool
call asks :func:`still_admitted` again. A turn that carries the teammate mark and
no sender gets no rights.

The question is answered from memory only, since it runs on every tool call:

* an SSM invite guest, by the invite store's in-memory copy
  (``ssm_invites.is_live``): a revoke deletes the invite there at once;
* a Tailscale person, by the live overlay's revoked logins
  (``tailnet_live_allowlist.revoked``): a revoke in Crew adds every login they
  came in under.

Neither path keeps a record of a person removed outside Crew (in the Tailscale
admin console, or a team Crew grant withdrawn at the Kiro relay), so such a
person stays admitted here until their turn ends, and a workflow run or sub-agent
their turn started keeps the chat's mode for its life. A relay teammate has no
in-memory record at all and is answered admitted, as the relay re-checks their
grant on every request it delivers.

shortcut: no record of a removal outside Crew, so work that outlives the turn keeps its
rights; upgrade when a provider can answer withdrawal from memory.
"""

from __future__ import annotations

import logging
from typing import Any

__all__ = [
    "NO_SENDER",
    "RESTS_ON_KEY",
    "ROW_SENDERS_KEPT",
    "RUN_STEER_NOT_DELIVERED",
    "Senders",
    "TEAMMATE_WORDS_META_KEY",
    "UNNAMED",
    "merge",
    "keep_conversation",
    "note_row",
    "of_conversation",
    "of_follow_ups",
    "of_retry",
    "of_row",
    "of_rows",
    "of_turn",
    "may_hold_teammates",
    "note_people_of",
    "note_teammate",
    "note_unnamed",
    "reached",
    "rights_hold",
    "row_noted_at_end",
    "run_steer_refused",
    "run_steered",
    "sender_of",
    "start_turn",
    "steer_reached",
    "steer_refused",
    "still_admitted",
]

logger = logging.getLogger(__name__)

#: The people whose words a teammate's turn runs, each ``<provider>:<subject>``.
Senders = tuple[str, ...]
NO_SENDER: Senders = ()
#: Words whose sender nobody here can name now (a row or a queued text read back after a
#: restart, where a teammate may have written): never admitted, so work resting on them,
#: and every run and continuation that carries them on, holds no rights.
UNNAMED: Senders = ("unnamed:words",)


def sender_of(request: Any) -> Senders:
    """The teammate who sent *request*, or :data:`NO_SENDER` when it is no teammate's.

    Only a request ``teammate_access.teammate_passes_owner_gate`` admits. Never raises.
    """
    try:
        from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY
        from kiro_crew.shared_crew.teammate_access import teammate_passes_owner_gate

        if not teammate_passes_owner_gate(request):
            return NO_SENDER
        principal = getattr(request.get(ACTOR_REQUEST_KEY), "principal", None)
        provider = str(getattr(principal, "provider", "") or "")
        subject = str(getattr(principal, "subject", "") or "").strip()
        if not provider or not subject:
            return NO_SENDER
        return (f"{provider}:{subject}",)
    except Exception:  # noqa: BLE001 -- unreadable is no teammate's
        logger.warning("could not read who sent a teammate's request", exc_info=True)
        return NO_SENDER


def merge(*parts: object) -> Senders:
    """Every sender in *parts*, once each; anything not :data:`Senders` adds none."""
    keys: set[str] = set()
    for part in parts:
        if isinstance(part, tuple):
            keys.update(k for k in part if isinstance(k, str) and k)
    return tuple(sorted(keys))


def _admitted(key: str) -> bool:
    from kiro_crew.shared_crew.identity import PROVIDER_KIRO, PROVIDER_SSM, PROVIDER_TAILSCALE

    provider, _, subject = key.partition(":")
    if not subject:
        return False
    if provider == PROVIDER_SSM:
        from kiro_crew.shared_crew import ssm_invites

        return ssm_invites.is_live(subject)
    if provider == PROVIDER_TAILSCALE:
        from kiro_crew.dashboard import tailnet_live_allowlist

        return not tailnet_live_allowlist.revoked(subject)
    # shortcut: no in-memory record of a relay grant, so a relay teammate stays
    # admitted until the relay refuses them; upgrade when the relay client keeps one.
    return provider == PROVIDER_KIRO


def still_admitted(senders: object) -> bool:
    """Whether every person in *senders* is still admitted. False for none, or on error."""
    if not isinstance(senders, tuple) or not senders:
        return False
    try:
        return all(isinstance(k, str) and _admitted(k) for k in senders)
    except Exception:  # noqa: BLE001 -- an unanswerable check gives no rights
        logger.warning("could not check whether a teammate is still admitted", exc_info=True)
        return False


def rights_hold(senders: object) -> bool:
    """Whether work resting on *senders* keeps its rights now: nobody named (the owner's
    or the crew's own words), or every one still admitted. Asked at every call."""
    if isinstance(senders, tuple) and not senders:
        return True
    return still_admitted(senders)


# --- A chat's turn ------------------------------------------------------------------

#: Row meta mark: a teammate's words reached the turn this row opened or steered. Says
#: only that, never who (a row reaches every collaborator's browser): who is kept in
#: memory (``_ChatSlot._row_senders``), so a row with the mark and no memory of who,
#: as after a restart, gives a Continue or a Regenerate no chat mode.
TEAMMATE_WORDS_META_KEY = "teammateWords"
#: At most this many rows a slot remembers the senders of; the oldest go first, and a
#: row whose entry went is answered as after a restart.
ROW_SENDERS_KEPT = 512


def of_turn(slot: Any) -> Senders:
    """Everyone whose words *slot*'s running turn runs: its teammate sender, when it is a
    teammate's turn, and every teammate who sent or steered words into it."""
    return merge(
        (
            getattr(slot, "_turn_teammate_who", ())
            if getattr(slot, "_turn_teammate_sent", False) is True
            else ()
        ),
        getattr(slot, "_turn_contributors", ()),
    )


#: Queue-entry key: teammates whose words the entry's text runs again, for a turn that
#: takes no chat mode (a Continue of such a turn). Only rests the turn on them: unlike
#: ``_directive_teammate_origin`` it never makes the turn a teammate's. Kept in memory.
RESTS_ON_KEY = "_directive_rests_on"


def start_turn(slot: Any, opener: object, entries: Any = ()) -> None:
    """Name who *slot*'s starting turn rests on: the teammate who sent it (*opener*, kept
    as ``_turn_teammate_who`` when ``_turn_teammate_sent`` was set) and everyone whose
    queued entry it drained (*entries*). Called once, after the turn's marks are set."""
    teammate = getattr(slot, "_turn_teammate_sent", False) is True
    slot._turn_teammate_who = merge(opener) if teammate else NO_SENDER
    slot._turn_contributors = merge(
        opener,
        *(entry.get("_directive_teammate_origin") for entry in entries or ()),
        *(entry.get(RESTS_ON_KEY) for entry in entries or ()),
    )
    slot._turn_steer_holds = {}
    slot._turn_pre_steer = None


def reached(slot: Any, senders: object) -> None:
    """*senders*' words reached *slot*'s running turn by a way no refusal takes back (the
    end of a workflow run the turn reads): it rests on them for the rest of the turn."""
    senders = merge(senders)
    if not senders:
        return
    slot._turn_contributors = merge(getattr(slot, "_turn_contributors", ()), senders)
    pre = getattr(slot, "_turn_pre_steer", None)
    if pre is not None:
        # Kept through a refused steer's take-back, which starts from this record.
        slot._turn_pre_steer = (*pre[:3], merge(pre[3], senders))


def _holds(obj: Any, name: str) -> dict[object, tuple[Any, ...]]:
    """The steers into *obj* not refused so far, oldest first, each with what it asked."""
    held = getattr(obj, name, None)
    if not isinstance(held, dict):
        held = {}
        setattr(obj, name, held)
    return held


def steer_reached(slot: Any, sender: object, *, keeps_rights: bool) -> object | None:
    """A text *sender* wrote is being steered into *slot*'s running turn: it is not the
    owner's, so the turn loses ``_turn_owner_sent``; a teammate's steer in a session
    (*keeps_rights*) keeps the turn's rights while every sender is admitted.

    Set before the delivery is attempted (the model can read the text before it is
    confirmed). Returns the steer's own token for :func:`steer_refused`, ``None`` for a
    text no teammate wrote, whose narrowing stays.
    """
    sender = merge(sender)
    holds = _holds(slot, "_turn_steer_holds")
    if not holds:
        slot._turn_pre_steer = (
            getattr(slot, "_turn_owner_sent", False),
            getattr(slot, "_turn_teammate_sent", False),
            merge(getattr(slot, "_turn_teammate_who", ())),
            merge(getattr(slot, "_turn_contributors", ())),
        )
    token = object()
    holds[token] = (sender, keeps_rights)
    _steers_apply(slot, holds)
    return token if sender else None


def _steers_apply(slot: Any, holds: dict[object, tuple[Any, ...]]) -> None:
    """The turn's marks as its state before the first steer and each steer still standing,
    in order, make them."""
    pre = getattr(slot, "_turn_pre_steer", None)
    if pre is None:
        return
    owner, teammate, who, contributors = pre
    for sender, keeps in holds.values():
        who = merge(who, sender) if keeps else NO_SENDER
        owner, teammate = False, keeps
        contributors = merge(contributors, sender)
    slot._turn_owner_sent, slot._turn_teammate_sent = owner, teammate
    slot._turn_teammate_who, slot._turn_contributors = who, contributors


def steer_refused(slot: Any, token: object | None) -> None:
    """Take back the steer *token* names, refused before any of it reached the turn: the
    turn's marks are as its state before the first steer and the steers still standing
    make them, a workflow's end it read since included (:func:`reached`)."""
    holds = _holds(slot, "_turn_steer_holds")
    if token is None or holds.pop(token, None) is None:
        return
    _steers_apply(slot, holds)
    if not holds:
        slot._turn_pre_steer = None


def of_retry(slot: Any, user_origin: object) -> Senders:
    """Who a retry or recovery of *slot*'s running turn rests on, for its queue entry's
    teammate mark: the teammate who sent a teammate's turn, and every teammate whose
    words the turn ran (one who steered it, or whose workflow's end it read).

    The latter only where that cannot make the retry a teammate's: a teammate's turn,
    the owner's, or one no person sent (*user_origin* false). Another person's turn
    retries with none: it takes no chat mode either way.
    """
    person = bool(user_origin)
    teammate = getattr(slot, "_turn_teammate_sent", False) is True and person
    owner = getattr(slot, "_turn_owner_sent", False) is True and person
    return merge(
        getattr(slot, "_turn_teammate_who", ()) if teammate else (),
        getattr(slot, "_turn_contributors", ()) if teammate or owner or not person else (),
    )


def _row_mid(row: Any) -> str:
    meta = row.get("meta") if isinstance(row, dict) else None
    mid = meta.get("mid") if isinstance(meta, dict) else None
    return mid if isinstance(mid, str) else ""


def note_row(slot: Any, row: Any, senders: object) -> None:
    """Record that *senders*' words reached the turn *row* opened or steered: who, in
    *slot*'s memory, and the mark on the row (:data:`TEAMMATE_WORDS_META_KEY`). Adds,
    never removes. Never raises."""
    senders = merge(senders)
    if not senders or not isinstance(row, dict):
        return
    try:
        meta = row.get("meta")
        if not isinstance(meta, dict):
            meta = row["meta"] = {}
        if meta.get(TEAMMATE_WORDS_META_KEY) is not True:
            meta[TEAMMATE_WORDS_META_KEY] = True
            slot._dirty = True
        mid = _row_mid(row)
        if not mid:
            return
        kept = slot._row_senders
        kept[mid] = merge(kept.pop(mid, ()), senders)
        while len(kept) > ROW_SENDERS_KEPT:
            del kept[next(iter(kept))]
    except Exception:  # noqa: BLE001 -- the mark alone fails a later Continue closed
        logger.warning("could not record who a row's turn rests on", exc_info=True)


def row_noted_at_end(slot: Any) -> None:
    """At a turn's end, record on the row that opened it everyone it rested on by then:
    teammates who steered it or whose workflow's end it read included (:func:`note_row`)."""
    note_row(slot, getattr(slot, "_turn_row", None), of_turn(slot))


def of_row(slot: Any, row: Any) -> Senders | None:
    """Who *row*'s turn rested on, as *slot* remembers it, or ``None`` when the row says a
    teammate's words reached it and nobody here can say whose (a restart, or the row left
    the memory): a Continue or Regenerate of it then takes no chat mode."""
    meta = row.get("meta") if isinstance(row, dict) else None
    known = getattr(slot, "_row_senders", None) or {}
    senders = merge(known.get(_row_mid(row), ()))
    if senders:
        return senders
    if isinstance(meta, dict) and meta.get(TEAMMATE_WORDS_META_KEY) is True:
        return None
    return NO_SENDER


def of_rows(slot: Any, rows: list[dict[str, Any]]) -> Senders | None:
    """Who the turn a Continue of *rows* continues rested on: each row from the newest
    request to the end (:func:`of_row`), steers included, as ``outside_text`` reads the
    same request. ``None`` when one of them cannot be named."""
    found: list[Senders] = []
    for row in reversed(rows):
        senders = of_row(slot, row)
        if senders is None:
            return None
        found.append(senders)
        meta = row.get("meta") if isinstance(row, dict) else None
        meta = meta if isinstance(meta, dict) else {}
        if row.get("role") in ("user", "inject") and not meta.get("steer"):
            break
    return merge(*found)


# --- A sub-agent run ----------------------------------------------------------------


#: What ``steer_run`` answers for a steer the run never saw. Any other refusal (a provider
#: that raised or answered no) may still have delivered it.
RUN_STEER_NOT_DELIVERED = (
    "not_found",
    "not_running",
    "session_starting",
    "steer_unsupported",
    "no_session",
)


def run_steered(info: Any, senders: object, *, stops_following: bool = False) -> object:
    """A text *senders* asked for is being steered into the sub-agent run *info*: the run
    rests on them too from now, as soon as the text may reach it, and it stops following
    the chat's mode when the asker does not keep it (*stops_following*). Returns the
    steer's token for :func:`run_steer_refused`."""
    senders = merge(senders)
    holds = _holds(info, "_steer_holds")
    current = merge(getattr(info, "_spawn_senders", ()))
    if not holds:
        info._pre_steer = (current, getattr(info, "_deny_follows_chat_mode", None))
    token = object()
    holds[token] = (senders, stops_following)
    _run_steers_apply(info, holds)
    return token


def _run_steers_apply(info: Any, holds: dict[object, tuple[Any, ...]]) -> None:
    """The run's senders and flag as its state before the first steer and each steer still
    standing make them."""
    pre = getattr(info, "_pre_steer", None)
    if pre is None:
        return
    senders, follows = pre
    info._spawn_senders = merge(senders, *(entry[0] for entry in holds.values()))
    if any(entry[1] for entry in holds.values()):
        info._deny_follows_chat_mode = False
    elif getattr(info, "_deny_follows_chat_mode", None) is False and follows is True:
        info._deny_follows_chat_mode = True


def run_steer_refused(info: Any, token: object) -> None:
    """Take back the steer *token* names, refused before the run saw any of it: the run's
    senders and following of the chat's mode are as its state before the first steer and
    the steers still standing make them."""
    holds = _holds(info, "_steer_holds")
    if holds.pop(token, None) is None:
        return
    _run_steers_apply(info, holds)


def of_follow_ups(info: Any, messages: Any) -> Senders:
    """Who the continuation the queued follow-ups *messages* of the run *info* start rests
    on: everyone the run rests on now (a teammate who steered it after a message was
    queued included) and every asker. Its admission adds the conversation's earlier runs
    (:func:`of_conversation`)."""
    return merge(
        getattr(info, "_spawn_senders", ()), *(getattr(m, "senders", ()) for m in messages)
    )


def _conversation_of(run: Any) -> str:
    return getattr(run, "conversation_key", "") or f"subagent:{getattr(run, 'id', '')}"


def keep_conversation(kept: dict[str, Senders], run: Any, born: Any = None) -> None:
    """Keep who the sub-agent *run* rested on, by its conversation, once its record goes
    (a dismissal): :func:`of_conversation` still finds them. Bounded like a slot's rows; a
    conversation pushed out is no longer known here either (*born*, the manager's
    ``_conversations_born``), so its next continuation reads its chat's list again."""
    senders = merge(getattr(run, "_spawn_senders", ()))
    if not senders:
        return
    key = _conversation_of(run)
    kept[key] = merge(kept.pop(key, ()), senders)
    while len(kept) > ROW_SENDERS_KEPT:
        gone = next(iter(kept))
        del kept[gone]
        if isinstance(born, dict):
            born.pop(gone, None)


def note_teammate(slot: Any, request: Any) -> None:
    """Note the Shared Crew teammate behind *request* as one who wrote in the chat *slot*
    (``participants.note_author``), before their words reach work that chat started with
    no row of theirs in it (a run's steer, follow-up, continuation or retry, a workflow's
    launch). A restart reads that list (:func:`may_hold_teammates`). Never raises."""
    if slot is None or not sender_of(request):
        return
    try:
        from kiro_crew.shared_crew.attribution import author_meta
        from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, MESSAGE_AUTHOR_META_KEY
        from kiro_crew.shared_crew.participants import note_author

        note_author(slot, {MESSAGE_AUTHOR_META_KEY: author_meta(request[ACTOR_REQUEST_KEY])})
        slot._dirty = True
    except Exception:  # noqa: BLE001 -- noted unnamed instead
        logger.warning("could not note a teammate in %s", getattr(slot, "key", ""), exc_info=True)
        note_unnamed(slot)


def note_people_of(slot: Any, source: Any) -> None:
    """Note everyone the chat *source*'s list holds in the chat *slot*, before words of
    *source*'s turn reach work *slot* started; :func:`note_unnamed` for a *source* not
    found, or whose list holds people it cannot name. Never raises."""
    if slot is None or source is slot:
        return
    try:
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
        from kiro_crew.shared_crew.participants import _dropped, note_author, ordered

        people = ordered(source) if source is not None else []
        ids, more = _dropped(source) if source is not None else ([], 0)
        for person in people:
            note_author(slot, {MESSAGE_AUTHOR_META_KEY: person})
        slot._dirty = True
        if source is None or ids or more or not people:
            note_unnamed(slot)
    except Exception:  # noqa: BLE001 -- noted unnamed instead
        logger.warning("could not note who wrote in %s", getattr(slot, "key", ""), exc_info=True)
        note_unnamed(slot)


def note_unnamed(slot: Any) -> None:
    """Count one person the chat *slot*'s list cannot name among the people its cap
    dropped (``participants.dropped``), so :func:`may_hold_teammates` answers True for it
    from now on, a restart included. Nothing where the list already names someone besides
    the owner, or counts one dropped: the byline then shows only who wrote. An empty list
    is still counted, since the owner's next row would make it read as theirs alone.
    Never raises."""
    if slot is None:
        return
    try:
        from kiro_crew.shared_crew.participants import _dropped, _entries, _store

        # Skipped only for a list that asks under either preview setting: with the
        # preview off a Tailscale login reads as the owner.
        if _names_someone_else(slot, "", preview_off=True):
            return

        ids, more = _dropped(slot)
        if not more:
            _store(slot, list(_entries(slot)), ids, 1)
            slot._dirty = True
    except Exception:  # noqa: BLE001 -- a chat whose list cannot be written
        logger.warning("could not note words in %s", getattr(slot, "key", ""), exc_info=True)


def _made_by_a_person(slot: Any) -> bool | None:
    """Whether a person created the chat *slot*: True for a creator who is one, False
    for a chat Crew's own automation (a schedule, a webhook, a Bot's turns) or a messaging
    channel opened, None when that is not known."""
    from kiro_crew.shared_crew.attribution import _is_channel_key, is_person, slot_attribution
    from kiro_crew.shared_crew.contracts import PrincipalKind
    from kiro_crew.shared_crew.trigger import trigger_of

    made = slot_attribution(slot)
    if made is not None and is_person(made.creator):
        return True
    if made is not None and made.creator.kind is PrincipalKind.SYSTEM:
        return False
    if trigger_of(
        key=str(getattr(slot, "key", "") or ""),
        created_by=str(getattr(slot, "_created_by", "") or ""),
        origin=str(getattr(slot, "_origin", "") or ""),
    ):
        return False
    if (
        getattr(slot, "channel_origin", False) is True
        or _is_channel_key(getattr(slot, "key", ""))
        or _is_channel_key(getattr(slot, "linked_session_key", ""))
    ):
        return False
    return None


def may_hold_teammates(slot: Any, owner_id: str = "", *, preview_off: bool = False) -> bool:
    """Whether a teammate's words may be in work the chat *slot* started, as its
    participants list says: anyone there who is not the owner, a dropped entry, no chat, a
    list that cannot be read, or an empty list in a chat a person, or nobody known,
    created. False for a chat known to be the owner's alone, and for one Crew's automation
    or a channel opened that no person wrote in: there a teammate's rows and steers are
    noted by name (:func:`note_teammate`), and a channel sender is no teammate.

    With the Shared Crew preview off (*preview_off*) an empty list is the owner's alone,
    as on main: only a list that names someone else, or that cannot be read, says so.

    The list is a display record an agent can edit, so it only ever withholds: read
    wrong, it leaves work as it is on main."""
    if slot is None:
        return True
    try:
        from kiro_crew.shared_crew.participants import ordered

        if _names_someone_else(slot, owner_id, preview_off=preview_off):
            return True
        if not ordered(slot):
            return not preview_off and _made_by_a_person(slot) is not False
        return False
    except Exception:  # noqa: BLE001 -- unreadable may be a teammate's
        logger.warning("could not read who wrote in %s", getattr(slot, "key", ""), exc_info=True)
        return True


def _names_someone_else(slot: Any, owner_id: str, *, preview_off: bool = False) -> bool:
    """Whether the chat *slot*'s list counts a dropped person or names someone who is not
    the owner. With the preview off a Tailscale login counts as the owner: there every
    login ``allowed_logins`` lets in is the owner, as on main, and the owner's own login
    is not known. Raises on a list it cannot read."""
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.participants import _dropped, ordered

    ids, more = _dropped(slot)
    if ids or more:
        return True
    owner = owner_principal_ids(owner_id)
    return any(
        person.get("id") not in owner and not (preview_off and _is_tailnet_login(person))
        for person in ordered(slot)
    )


def _is_tailnet_login(person: Any) -> bool:
    """Whether the public principal *person* is a Tailscale login's: its id is the one
    ``identity.tailnet_principal`` keys that login by."""
    from kiro_crew.shared_crew.contracts import principal_id_for
    from kiro_crew.shared_crew.identity import PROVIDER_TAILSCALE, TAILNET_ISSUER

    display = person.get("display") if isinstance(person, dict) else None
    login = str((display or {}).get("login") or "").strip().lower()
    return bool(login) and person.get("id") == principal_id_for(
        PROVIDER_TAILSCALE, TAILNET_ISSUER, login
    )


def of_conversation(agents: Any, conversation_key: str, kept: Any = None) -> Senders:
    """Everyone the earlier runs of the sub-agent conversation *conversation_key* rested
    on, as this process holds them (live records, and *kept* by :func:`keep_conversation`,
    or :data:`UNNAMED` for one that came through a restart from a chat a teammate may have
    written in): a continuation of it runs their words too."""
    if not conversation_key:
        return NO_SENDER
    runs = list((agents or {}).values())
    held = (kept or {}).get(conversation_key, ()) if isinstance(kept, dict) else ()
    return merge(
        held,
        *(
            getattr(run, "_spawn_senders", ())
            for run in runs
            if _conversation_of(run) == conversation_key
        ),
    )
