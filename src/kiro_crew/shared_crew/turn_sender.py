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
    "note_senders",
    "note_teammate",
    "reached",
    "remember_conversation",
    "rights_hold",
    "row_noted_at_end",
    "run_steer_refused",
    "run_steer_settled",
    "run_steered",
    "sender_of",
    "start_turn",
    "steer_reached",
    "steer_refused",
    "steer_settled",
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


def _holds(obj: Any, name: str) -> dict[object, list[Any]]:
    """The steers into *obj* whose delivery is still open, oldest first, each with what it
    asked and whether it settled (a later open one keeps it held, in order). A settled
    prefix folds into the state before the first open one (:func:`_fold_settled`)."""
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
    holds[token] = [sender, keeps_rights, False]
    _steers_apply(slot, holds)
    if not sender:
        steer_settled(slot, token)  # no refusal takes it back
        return None
    return token


def _steer_onto(marks: tuple[Any, ...], sender: Senders, keeps: bool) -> tuple[Any, ...]:
    """The turn's marks *marks* once the steer of *sender* (*keeps* its rights) stands."""
    _owner, _teammate, who, contributors = marks
    return (False, keeps, merge(who, sender) if keeps else NO_SENDER, merge(contributors, sender))


def _steers_apply(slot: Any, holds: dict[object, list[Any]]) -> None:
    """The turn's marks as its state before the first open steer and each steer held
    since, in order, make them."""
    marks = getattr(slot, "_turn_pre_steer", None)
    if marks is None:
        return
    for sender, keeps, _settled in holds.values():
        marks = _steer_onto(marks, sender, keeps)
    slot._turn_owner_sent, slot._turn_teammate_sent = marks[0], marks[1]
    slot._turn_teammate_who, slot._turn_contributors = marks[2], marks[3]


def _fold_settled(
    obj: Any, holds: dict[object, list[Any]], pre_name: str, onto: Any, *, ordered: bool = True
) -> None:
    """Fold the settled steers into *obj*'s state before the first open steer
    (*pre_name*), by *onto*, and keep only the rest: what is held grows with the steers
    still being delivered, never with the steers a turn or run took. *ordered* (a chat
    turn's marks, which the last steer decides) folds only those before the first open
    one; a run's state is the same in any order, so every settled one folds."""
    pre = getattr(obj, pre_name, None)
    for token, entry in list(holds.items()):
        if pre is None:
            break
        if not entry[2]:
            if ordered:
                break
            continue
        pre = onto(pre, entry[0], entry[1])
        del holds[token]
    setattr(obj, pre_name, pre if holds else None)


def steer_settled(slot: Any, token: object | None) -> None:
    """The steer *token* names is past refusal (delivered, or possibly so): it stands for
    the rest of the turn and leaves the record of open steers."""
    holds = _holds(slot, "_turn_steer_holds")
    entry = holds.get(token) if token is not None else None
    if entry is None:
        return
    entry[2] = True
    _fold_settled(slot, holds, "_turn_pre_steer", _steer_onto)


def steer_refused(slot: Any, token: object | None) -> None:
    """Take back the steer *token* names, refused before any of it reached the turn: the
    turn's marks are as its state before the first open steer and the steers held since
    make them, a workflow's end it read since included (:func:`reached`)."""
    holds = _holds(slot, "_turn_steer_holds")
    if token is None or holds.pop(token, None) is None:
        return
    _steers_apply(slot, holds)
    _fold_settled(slot, holds, "_turn_pre_steer", _steer_onto)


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
    the chat's mode when the asker does not keep it (*stops_following*). Such a steer
    also ends every yes to a call the run asked for before it, even where the run stopped
    following already (``LateApprovals.note_redirected``). Returns the steer's token for
    :func:`run_steer_refused` or :func:`run_steer_settled`."""
    senders = merge(senders)
    if stops_following:
        late = getattr(info, "_late_approvals", None)
        if late is not None:
            late.note_redirected()
    holds = _holds(info, "_steer_holds")
    current = merge(getattr(info, "_spawn_senders", ()))
    if not holds:
        info._pre_steer = (current, getattr(info, "_deny_follows_chat_mode", None))
    token = object()
    holds[token] = [senders, stops_following, False]
    _run_steers_apply(info, holds)
    return token


def _run_steer_onto(pre: tuple[Any, ...], senders: Senders, stops: bool) -> tuple[Any, ...]:
    """The run's state *pre* once the steer of *senders* (*stops* its following) stands."""
    return (merge(pre[0], senders), False if stops else pre[1])


def _run_steers_apply(info: Any, holds: dict[object, list[Any]]) -> None:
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
    _fold_settled(info, holds, "_pre_steer", _run_steer_onto, ordered=False)


def run_steer_settled(info: Any, token: object) -> None:
    """The steer *token* names is past refusal: it stands, and leaves the run's record of
    open steers."""
    holds = _holds(info, "_steer_holds")
    entry = holds.get(token)
    if entry is None:
        return
    entry[2] = True
    _fold_settled(info, holds, "_pre_steer", _run_steer_onto, ordered=False)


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
    conversation pushed out is unknown here then too (*born*, the manager's
    ``_conversations_born``), so its next continuation reads its chat's list again."""
    senders = merge(getattr(run, "_spawn_senders", ()))
    if not senders:
        return
    key = _conversation_of(run)
    remember_conversation(kept, key, merge(kept.get(key, ()), senders), born)


def remember_conversation(kept: dict[str, Senders], key: str, senders: Senders, born: Any) -> None:
    """Keep *senders* for the conversation *key* in *kept*, the one writer of it, bounded
    like a slot's rows; a conversation pushed out is unknown here then too (*born*, the
    manager's ``_conversations_born``), so its next continuation reads its chat again."""
    kept.pop(key, None)
    kept[key] = senders
    while len(kept) > ROW_SENDERS_KEPT:
        gone = next(iter(kept))
        del kept[gone]
        if isinstance(born, dict):
            born.pop(gone, None)


def note_teammate(slot: Any, request: Any) -> bool:
    """Note the Shared Crew teammate behind *request* as one who wrote in the chat *slot*
    (``participants.note_author``), before their words reach work that chat started with
    no row of theirs in it (a run's steer, follow-up, continuation or retry, a workflow's
    launch). A restart reads that list (:func:`may_hold_teammates`). False when they
    could not be written to it. Never raises."""
    if slot is None or not sender_of(request):
        return True
    try:
        from kiro_crew.shared_crew.attribution import author_meta
        from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, MESSAGE_AUTHOR_META_KEY
        from kiro_crew.shared_crew.participants import note_author

        note_author(slot, {MESSAGE_AUTHOR_META_KEY: author_meta(request[ACTOR_REQUEST_KEY])})
        slot._dirty = True
        return True
    except Exception:  # noqa: BLE001 -- refused by the caller
        logger.warning("could not note a teammate in %s", getattr(slot, "key", ""), exc_info=True)
        return False


def note_people_of(slot: Any, source: Any, ids: Senders = ()) -> bool:
    """Note everyone the chat *source*'s list holds in the chat *slot*, and each of *ids*
    (the senders of *source*'s turn) it does not, by id (:func:`note_senders`), before words
    of that turn reach work *slot* started; people *source* counts past its kept ids are
    counted in *slot* too. False when an id cannot be named (:data:`UNNAMED`). Never
    raises."""
    if slot is None:
        return True
    if source is slot:
        return note_senders(slot, ids)  # its own people are there already
    try:
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
        from kiro_crew.shared_crew.participants import _dropped, note_author, ordered

        dropped, more = _dropped(source) if source is not None else ([], 0)
        for person in ordered(source) if source is not None else []:
            note_author(slot, {MESSAGE_AUTHOR_META_KEY: person})
        slot._dirty = True
        return _note_ids(slot, dropped, more) and note_senders(slot, ids)
    except Exception:  # noqa: BLE001 -- refused by the caller
        logger.warning("could not note who wrote in %s", getattr(slot, "key", ""), exc_info=True)
        return False


#: The issuer each sender's provider (:func:`sender_of`) keys its principals under
#: (``identity``'s principal builders).
_ISSUERS = {"tailscale": "tailnet", "local": "crew", "ssm": "crew", "kiro": "kiro-relay"}


def note_senders(slot: Any, senders: Senders) -> bool:
    """Name each of *senders* the chat *slot*'s list does not hold among the ids its cap
    dropped (``participants.dropped``), by the principal id :func:`sender_of`'s
    ``provider:subject`` keys, so :func:`may_hold_teammates` answers True for them from
    now on, a restart included; the byline counts them in its "+N". Past the kept ids'
    cap (``participants.MAX_DROPPED_IDS``) they add to its plain count, which asks too.
    False, adding nobody, when one cannot be named (:data:`UNNAMED`, an unknown
    provider): their words could be noted nowhere by name. Never raises."""
    from kiro_crew.shared_crew.contracts import principal_id_for

    ids = []
    for sender in senders:
        provider, _, subject = sender.partition(":")
        if provider not in _ISSUERS or not subject:
            return False
        ids.append(principal_id_for(provider, _ISSUERS[provider], subject))
    return _note_ids(slot, ids)


def _note_ids(slot: Any, ids: Any, more_people: int = 0) -> bool:
    """:func:`note_senders` for principal ids, and at least *more_people* counted with no
    id. Never raises."""
    if slot is None:
        return False
    try:
        from kiro_crew.shared_crew.participants import (
            MAX_DROPPED_IDS,
            _dropped,
            _entries,
            _is_id,
            _store,
        )

        entries = _entries(slot)
        dropped, more = _dropped(slot)
        held = {e["principal"]["id"] for e in entries} | set(dropped)
        new = [i for i in dict.fromkeys(ids) if i not in held]
        if not all(_is_id(i) for i in new):
            return False
        if new or more_people:
            kept = [*dropped, *new][:MAX_DROPPED_IDS]
            past = len(dropped) + len(new) - len(kept)
            # A source's count is taken, not added, so a second note of it counts no one twice.
            _store(slot, list(entries), kept, max(more, more_people) + past)
            slot._dirty = True
        return True
    except Exception:  # noqa: BLE001 -- a chat whose list cannot be written
        logger.warning("could not note words in %s", getattr(slot, "key", ""), exc_info=True)
        return False


def may_hold_teammates(slot: Any, owner_id: str = "") -> bool:
    """Whether a teammate's words may be in work the chat *slot* started, as its saved
    participants list says: it names someone besides the owner (an entry, an id its cap
    dropped or :func:`note_senders` added, or a plain count past those ids), or cannot be
    read. An empty list, no list and no chat answer as on main: a teammate's words that
    could be noted nowhere are refused before they go (``deny_override.note_asking``), so
    a list that names nobody else holds none.

    The list is a display record an agent can edit, so it only ever withholds: read
    wrong, it leaves work as it is on main."""
    if slot is None:
        return False
    try:
        return _names_someone_else(slot, owner_id)
    except Exception:  # noqa: BLE001 -- unreadable may be a teammate's
        logger.warning("could not read who wrote in %s", getattr(slot, "key", ""), exc_info=True)
        return True


def _names_someone_else(slot: Any, owner_id: str) -> bool:
    """Whether the chat *slot*'s list counts a dropped person or names someone who is not
    the owner. The owner is every id :func:`owner.owner_principal_ids` names; with the
    Shared Crew preview off, also a Tailscale login the config names
    (``dashboard.tailscale.allowed_logins``), which is how main lets the owner in over
    Tailscale then. Raises on a list it cannot read."""
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.participants import _dropped, ordered
    from kiro_crew.shared_crew.preview import preview_enabled

    ids, more = _dropped(slot)
    if ids or more:
        return True
    owner = owner_principal_ids(owner_id)
    others = [person for person in ordered(slot) if person.get("id") not in owner]
    logins = [_tailnet_login(person) for person in others]
    if not others or not all(logins) or preview_enabled():
        return bool(others)
    # Only Tailscale logins besides the owner's ids: read the config's list for them.
    allowed = {x.lower() for x in _config_allowed_logins()}
    return any(login not in allowed for login in logins)


def _tailnet_login(person: Any) -> str:
    """The Tailscale login the public principal *person* is keyed by
    (``identity.tailnet_principal``), lowercase, or ``""`` for anyone else."""
    from kiro_crew.shared_crew.contracts import principal_id_for
    from kiro_crew.shared_crew.identity import PROVIDER_TAILSCALE, TAILNET_ISSUER

    display = person.get("display") if isinstance(person, dict) else None
    login = str((display or {}).get("login") or "").strip().lower()
    keyed = person.get("id") == principal_id_for(PROVIDER_TAILSCALE, TAILNET_ISSUER, login)
    return login if login and keyed else ""


def _config_allowed_logins() -> tuple[str, ...]:
    """``dashboard.tailscale.allowed_logins``, lowercase: the logins the gateway lets in
    over Tailscale with the preview off, read where the server reads them
    (``server._resolve_tailnet_trust``). From the config watcher's in-memory snapshot,
    which it loads off the event loop: this runs on it, so it reads no file. Raises when
    no snapshot is held (no watcher runs), which asks."""
    from kiro_crew.config import live

    cfg = live.snapshot()
    if cfg is None:
        raise LookupError("no config snapshot is held")
    logins = cfg.dashboard.tailscale.allowed_logins or ()
    return tuple(str(x).strip().lower() for x in logins if str(x).strip())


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
