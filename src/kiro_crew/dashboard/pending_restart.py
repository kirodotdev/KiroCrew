"""The one pending restart card, and the asking chats' turn once its restart is over.

``learn-cron-dashboard.md``, "The restart card". A ``setting.change`` on a path the
config schema marks ``restart=True`` makes no card of its own and writes nothing:
it joins the gateway's one pending ``restart.gateway`` card (:func:`join`), which
then lists every such change, which chat asked for it, and every chat that asked, each
with the note its agent left for after the restart and its own reason. The card shows
in each of those chats, its row there follows the card, and a press in any of them
writes the changes and restarts once. A Decline in one of them takes only that chat's
lines off the card (:func:`leave`, a join's reverse); the card is cancelled only when no
other chat's line would remain. Each asking chat's agent reads the card as its own chat
sees it (``change_card_restart.agent_view``). Joins and leaves run one at a time per
card store, so two asks at once never lose a change or open a second card.

* **At the press** (:func:`run_restart_step`) the card and its notes are held in
  memory, and the restart writes them in its signed record of session yeses
  (``kept_session_yeses``) as one of its last steps.
* **A restart that does not run** after the press answered (a refusal after the 200)
  leaves the card reading "didn't restart" with the reason, and each asking chat
  gets one turn saying so (:func:`not_restarted`).
* **At the next boot** (:func:`continue_after_restart`), the card the record names
  reads restarted, with each joined setting checked against what the new process
  loaded, and each asking chat gets one turn carrying its note. Every other applied
  restart card that never heard back (its restart was cut short, and Kiro Crew started
  again later) is checked the same way and reads ``restarted_later``: which settings
  read as set, and a Restart from Settings for each that does not. A chat the restart
  cut mid-turn gets its turn once its resumed turn is over.

Each of those turns is the gateway's ``card_result`` turn, its row naming the card, so
the agent may raise the next card the person's request needs (``guide_turn_origin``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from kiro_crew.change_card_restart import (
    DECLINED_IN_KEY,
    KIND_RESTART_GATEWAY,
    MAX_ASKING,
    NOTE_MAX,
    PERSON_ASKS_KEY,
    agent_view,
    held_by_others,
    own_lines,
    own_title,
    reason_of,
    same_setting,
    shown_in,
)

logger = logging.getLogger(__name__)

#: The turn's words after the restart; the agent's own note follows them.
PROMPT = (
    "[Restart card] Kiro Crew restarted to apply the change card this chat asked for. "
    "Check that the change took effect, then go on with the request."
)
#: The turn's words when the settings were written and no restart followed.
NOT_RESTARTED_PROMPT = (
    "[Restart card] The settings were written but Kiro Crew did not restart: {reason} "
    "Check whether the change took effect, tell the user in one sentence, then go on "
    "with the request."
)
#: The turn's words when the card's restart was cut short and Kiro Crew started again
#: later: the settings were read back in the process that started.
LATER_PROMPT = (
    "[Restart card] The card's restart did not run to the end, but Kiro Crew started "
    "again later and the settings were read back. Tell the user in one sentence what "
    "took effect, then go on with the request."
)
#: ``result.restart.code`` for that card; the dashboard words it (``restartSummary``).
LATER_CODE = "restarted_later"
_SET_LEAD = "These settings read as the card set them: "
_LATER_UNSET_LEAD = (
    "These do not read as set; the user can restart Kiro Crew from Settings to apply them: "
)
#: A refusal that came with no words of its own.
_NO_REASON = "the restart did not run."
_NOTE_LEAD = "Your note from before the restart: "
_UNSET_LEAD = "These settings do not read as the card set them: "
#: For a chat whose card also held another chat's change; which lines are its own follows.
_SHARED_LEAD = "The card also held {held} asked for."
_REASON_MAX = 300
#: How the gateway's own refusals open; the card says "can't restart" itself.
_REFUSAL_LEADS = ("Cannot restart in place:", "Cannot restart:")

#: State attribute: the restart card a press of this process is restarting for, and its
#: notes, ``(card_id, {chat: note})``. The restart writes it (``kept_session_yeses``).
_PRESSED_ATTR = "_restart_card_pressed"
#: State attribute: what the boot's restore read back from that record, the same shape.
KEPT_ATTR = "_restart_card_kept"
#: State attribute: a refusal that came before the press saved the card applied,
#: ``(card_id, reason)``, told once it has (:func:`after_press`).
_REFUSED_ATTR = "_restart_card_refused"
#: The key of the wake that waits for a resumed chat's turn to end, per card.
_WAKE_KIND = "restart_card"


def _requires_restart(params: dict[str, Any]) -> bool:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.config.schema import requires_restart
    from kiro_crew.dashboard.change_cards import resolve_setting

    try:
        target = resolve_setting(params)
    except catalog.CardCatalogError:
        return False
    return target.get("store") == catalog.STORE_KIROCREW and requires_restart(
        str(target.get("key") or "")
    )


async def needs_restart(kind: str, params: dict[str, Any]) -> bool:
    """Whether a proposal of *kind* joins the restart card instead of making its own."""
    from kiro_crew import change_card_catalog as catalog

    if kind != catalog.KIND_SETTING_CHANGE:
        return False
    return await asyncio.to_thread(_requires_restart, params)


async def _restart_refusal() -> tuple[str, str] | None:
    """Why ``POST /api/restart`` could not restart in place now, or ``None``."""
    from kiro_crew.dashboard.handlers.updates_apply import _resolve_restart_target

    return (await _resolve_restart_target(probe=True))[2]


async def snapshot(params: dict[str, Any], *, state: Any, app: Any) -> dict[str, Any]:
    """The card's read: each joined setting as the gateway reads it, and whether a
    restart can run here."""
    reads = [await _read(change, state=state, app=app) for change in params["changes"]]
    refusal = await _restart_refusal()
    restart: dict[str, Any] = {"ok": refusal is None}
    if refusal is not None:
        restart.update(code=refusal[0], sentence=_clause(refusal[1]))
    return {"changes": reads, "restart": restart}


async def _read(change: dict[str, Any], *, state: Any, app: Any) -> dict[str, Any]:
    """One joined setting as the gateway reads it."""
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards as cards

    read = await cards.read_state(catalog.KIND_SETTING_CHANGE, change, [], state=state, app=app)
    await cards.read_context(catalog.KIND_SETTING_CHANGE, change, read, state=state, app=app)
    return read


async def _still_to_make(
    kept: list[tuple[dict[str, Any], str]], *, state: Any, app: Any
) -> list[tuple[dict[str, Any], str]]:
    """*kept* without the changes whose setting already has their value.

    A setting made some other way while the card waited (by hand in Settings, say)
    leaves the card, or its "already has that value" would refuse every later join.
    """
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.change_card_catalog_plans import build_preview

    out = []
    for change, by in kept:
        try:
            build_preview(
                catalog.KIND_SETTING_CHANGE, change, await _read(change, state=state, app=app), {}
            )
        except catalog.CardCatalogError as exc:
            if exc.code == "no_change":
                continue
        out.append((change, by))
    return out


def pending_card(store: Any) -> dict[str, Any] | None:
    """The gateway's one restart card still waiting on a press, or ``None``."""
    from kiro_crew.dashboard.change_cards import STATUS_PENDING

    for rec in store.pending(None):
        if rec.get("kind") == KIND_RESTART_GATEWAY and rec.get("status") == STATUS_PENDING:
            return store.get(rec["id"])
    return None


def _join_lock(store: Any) -> asyncio.Lock:
    """The one lock of *store*'s joins: held from the read of the pending card to its save."""
    lock = getattr(store, "_restart_join_lock", None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        store._restart_join_lock = lock
    return lock


async def join(
    state: Any,
    slot_key: str,
    sk: str,
    *,
    change: dict[str, Any],
    note: str,
    reason: Any,
    app: Any = None,
    raised_on_person_turn: bool = False,
) -> dict[str, Any]:
    """Add the setting *change* that *slot_key* asked for to the one pending restart card.

    With none waiting, the card is proposed in *slot_key*. Otherwise that card is
    revised: *change* replaces an earlier one to the same setting, *slot_key* joins
    its asking chats with *note*, and its revision moves, so a press of the list as it
    was is refused. *raised_on_person_turn* is kept per asking chat
    (``PERSON_ASKS_KEY``). One join at a time per store, and a card that changed while
    the revision was built is refused, not overwritten. Returns the card as
    *slot_key*'s agent reads it (``change_card_restart.agent_view``); raises what
    proposing raises.
    """
    from kiro_crew.dashboard.handlers import change_cards as routes

    store = routes.card_store_for(state)
    await store.warm()
    async with _join_lock(store):
        return await _join_now(
            state,
            store,
            slot_key,
            sk,
            change=change,
            note=note,
            reason=reason,
            app=app,
            raised_on_person_turn=raised_on_person_turn,
        )


async def _join_now(
    state: Any,
    store: Any,
    slot_key: str,
    sk: str,
    *,
    change: dict[str, Any],
    note: str,
    reason: Any,
    app: Any,
    raised_on_person_turn: bool,
) -> dict[str, Any]:
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard import chat_cards
    from kiro_crew.dashboard.handlers import change_cards as routes
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    rec = pending_card(store)
    why = cards.clean_reason(reason)
    if rec is None:
        first = await propose_in_slot(
            state,
            slot_key,
            sk,
            kind=KIND_RESTART_GATEWAY,
            params={
                "changes": [change],
                "asked_by": [slot_key],
                "asking": {slot_key: note},
                "reasons": {slot_key: why},
            },
            reason=why,
            app=app,
            raised_on_person_turn=raised_on_person_turn,
        )
        return agent_view(first, slot_key)
    # Read before the build's await: a press, a Decline or an edit meanwhile moves it,
    # and the revise below then refuses instead of writing over it.
    revision = rec["revision"]
    asking = dict(rec["params"]["asking"])
    if note or slot_key not in asking:
        asking[slot_key] = note
    # A chat keeps the reason of its first ask that gave one.
    reasons = dict(rec["params"].get("reasons") or {})
    if not reasons.get(slot_key):
        reasons[slot_key] = why
    # A later ask of the same setting replaces the earlier one, and is this chat's now.
    kept = [
        (c, by)
        for c, by in zip(rec["params"]["changes"], rec["params"]["asked_by"])
        if not same_setting(c, change)
    ]
    kept = await _still_to_make(kept, state=state, app=app)
    kept.append((change, slot_key))
    prior = await _rebuild(state, store, rec, kept, asking, reasons, revision=revision, app=app)
    if raised_on_person_turn:
        rec[PERSON_ASKS_KEY] = sorted({*(rec.get(PERSON_ASKS_KEY) or ()), slot_key})
    _back_in(rec, slot_key)
    try:
        await store.flush(strict=True)
    except routes.CardError as exc:
        store.restore(rec, prior)
        raise routes.CardError(exc.status, exc.code, "the change card could not be saved")
    public = store.public(rec)
    # The same card is in this chat's conversation too, from here on, below this ask.
    shown_here = {**public, "slot_key": slot_key}
    await chat_cards.load_conversation_window(state, shown_here)
    chat_cards.record_change_asked_again(state, shown_here)
    delivered = await routes._broadcast(state, public)
    routes._audit(sk, "cards.propose", "ok", resources=routes._card_resources(public))
    return {**agent_view(public, slot_key), "delivered_clients": delivered}


async def refresh(state: Any, store: Any, rec: dict[str, Any], *, revision: Any, app: Any) -> None:
    """Rebuild the pending restart card *rec* from what it holds (its Refresh preview).

    As at a join, a change whose setting already has its value leaves the card, so one
    setting made by hand does not leave the others unpressable; with every change made,
    the build refuses ``no_change``. The caller saves and publishes it.
    """
    async with _join_lock(store):
        pairs = list(zip(rec["params"]["changes"], rec["params"]["asked_by"]))
        kept = await _still_to_make(pairs, state=state, app=app) or pairs
        params = rec["params"]
        await _rebuild(
            state,
            store,
            rec,
            kept,
            dict(params["asking"]),
            dict(params.get("reasons") or {}),
            revision=revision,
            app=app,
        )


async def _rebuild(
    state: Any,
    store: Any,
    rec: dict[str, Any],
    kept: list[tuple[dict[str, Any], str]],
    asking: dict[str, str],
    reasons: dict[str, str],
    *,
    revision: Any,
    app: Any,
) -> dict[str, Any]:
    """Revise the restart card *rec* to hold *kept* (``(change, asking chat)``) for
    *asking*, each with its own reason in *reasons*; returns the record as it was, for a
    failed save to restore."""
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards as cards

    asked_by = [by for _c, by in kept]
    params = catalog.validate_params(
        KIND_RESTART_GATEWAY,
        {
            "changes": [c for c, _by in kept],
            "asked_by": asked_by,
            "asking": asking,
            "reasons": {k: v for k, v in reasons.items() if k in asking},
        },
    )
    cards.check_param_text(params)
    preview, before, context = await cards.build(KIND_RESTART_GATEWAY, params, state=state, app=app)
    prior = store.snapshot(rec)
    store.revise(
        rec,
        revision=revision,
        params=params,
        preview=preview,
        before=before,
        context=context,
        joined=True,
    )
    # Each chat's reason speaks only for its own rows: shown on its own only while one
    # chat asks.
    rec["reason"] = reason_of(rec)
    return prior


def _back_in(rec: dict[str, Any], slot_key: str) -> None:
    """*slot_key* joined *rec* again after declining its lines: it hears the card anew."""
    declined = dict(rec.get(DECLINED_IN_KEY) or {})
    if declined.pop(slot_key, None) is None:
        return
    rec[DECLINED_IN_KEY] = declined
    rec["heard_in"] = {k: v for k, v in (rec.get("heard_in") or {}).items() if k != slot_key}


def _move_out(rec: dict[str, Any], slot_key: str, title: str) -> None:
    """Mark *slot_key*, whose lines (*title*) just left *rec*, as a chat that declined them.

    The chat that raised the card hands it to the first chat still asking, which
    keeps whether its own ask carried a person's request and what it has heard.
    """
    asks = set(rec.get(PERSON_ASKS_KEY) or ())
    if rec["slot_key"] == slot_key:
        if rec.get("raised_on_person_turn") is True:
            asks.add(slot_key)
        heard = dict(rec.get("heard_in") or {})
        heir = next(iter(rec["params"]["asking"]))
        rec["slot_key"] = heir
        rec["raised_on_person_turn"] = heir in asks
        rec["reported_status"] = heard.pop(heir, None)
        rec["heard_in"] = heard
    rec[PERSON_ASKS_KEY] = sorted(asks)
    rec[DECLINED_IN_KEY] = {**(rec.get(DECLINED_IN_KEY) or {}), slot_key: title}
    rec["reason"] = reason_of(rec)


async def leave(
    app: Any, store: Any, rec: dict[str, Any], slot_key: Any, revision: Any
) -> dict[str, Any] | None:
    """The person's Decline of the pending restart card *rec*, pressed in *slot_key*.

    The reverse of a join: only the lines that chat asked for leave the card, with its
    note and reason, and its row reads declined. The other asking chats keep the card,
    revised and redrawn as on a join. ``None`` when it is not that: the card is not a
    joined one, *slot_key* is not one of its asking chats, or no other chat's line is
    left to make; the caller then cancels the whole card, as any Decline does. Raises
    ``CardError`` (a stale revision, a card that is not open, a failed save).
    """
    from kiro_crew.dashboard import card_continuation, chat_cards
    from kiro_crew.dashboard.handlers import change_cards as routes

    if rec.get("kind") != KIND_RESTART_GATEWAY or not isinstance(slot_key, str):
        return None
    state = app["state"]
    async with _join_lock(store):
        params = rec["params"]
        asking = dict(params["asking"])
        kept = [(c, by) for c, by in zip(params["changes"], params["asked_by"]) if by != slot_key]
        if slot_key not in asking or len(asking) < 2:
            return None
        # As at a join, a line whose setting already has its value is not left to make.
        kept = await _still_to_make(kept, state=state, app=app)
        if not kept:
            return None
        title = own_title(rec, slot_key) or str(rec["title"])
        del asking[slot_key]
        reasons = dict(params.get("reasons") or {})
        prior = await _rebuild(state, store, rec, kept, asking, reasons, revision=revision, app=app)
        _move_out(rec, slot_key, title)
        try:
            await store.flush(strict=True)
        except routes.CardError as exc:
            store.restore(rec, prior)
            raise routes.CardError(exc.status, exc.code, "the change card could not be saved")
    public = store.public(rec)
    chat_cards.record_change_left(state, public, slot_key, title)
    await routes._broadcast(state, public)
    card_continuation.after_leaving(state, public, slot_key)
    return public


def _notes_of(rec: dict[str, Any]) -> dict[str, str]:
    asking = (rec.get("params") or {}).get("asking") or {}
    return {str(k): str(v)[:NOTE_MAX] for k, v in list(asking.items())[:MAX_ASKING]}


def pressed(state: Any) -> tuple[str, dict[str, str]] | None:
    """The restart card a press of this process restarts for, and its notes, or ``None``."""
    held = getattr(state, _PRESSED_ATTR, None)
    return held if isinstance(held, tuple) and len(held) == 2 else None


def _drop_pressed(state: Any, card_id: str) -> None:
    held = pressed(state)
    if held is not None and held[0] == card_id:
        setattr(state, _PRESSED_ATTR, None)


def restart_ended(state: Any) -> None:
    """A restart ended with this process still serving (refused, or called off): a press
    it held stands for no later restart, which would keep the session yeses for it."""
    if pressed(state) is not None:
        setattr(state, _PRESSED_ATTR, None)


async def run_restart_step(
    state: Any, rec: dict[str, Any], run: Callable[[], Awaitable[Any]]
) -> Any:
    """Run the press's restart step (*run*, ``POST /api/restart``) and return its answer.

    The card and its asking chats' notes are held for the restart to keep. A step that
    did not answer 2xx holds nothing; one that did is watched (:func:`_watch`), as its
    restart runs after the answer.
    """
    card_id = str(rec["id"])
    setattr(state, _PRESSED_ATTR, (card_id, _notes_of(rec)))
    try:
        resp = await run()
    except BaseException:
        _drop_pressed(state, card_id)
        raise
    if 200 <= getattr(resp, "status", 0) < 300:
        _watch(state, card_id)
    else:
        _drop_pressed(state, card_id)
    return resp


def _in_background(work: Awaitable[None]) -> None:
    from kiro_crew.dashboard.handlers import change_cards as routes

    task = asyncio.ensure_future(work)
    routes._BACKGROUND.add(task)
    task.add_done_callback(routes._BACKGROUND.discard)


def _watch(state: Any, card_id: str) -> None:
    """After the step's 200, wait on the restart it started; if it refuses, say so."""
    task = getattr(state, "_gateway_restart_task", None)
    if not isinstance(task, asyncio.Future) or task.done():
        return  # another route's restart runs it: the next boot reads the card
    _in_background(_after_restart_task(state, card_id, task))


async def _after_restart_task(state: Any, card_id: str, task: asyncio.Future[Any]) -> None:
    from kiro_crew.dashboard.handlers.updates_apply import _restart_running

    # A restart that runs ends this process: only one that did not is still here.
    await asyncio.wait({task})
    refusal = getattr(state, "_gateway_restart_refusal", None)
    if not isinstance(refusal, str) or not refusal or _restart_running(state):
        # No refusal (a stop won, which the next boot reads), or another restart runs.
        return
    await not_restarted(state, card_id, refusal)


def _unreported(rec: dict[str, Any]) -> bool:
    """Whether *rec* is an applied restart card whose restart has not reported back."""
    from kiro_crew.dashboard.change_cards import STATUS_APPLIED

    return (
        rec.get("kind") == KIND_RESTART_GATEWAY
        and rec.get("status") == STATUS_APPLIED
        and not (rec.get("result") or {}).get("restart")
    )


def _clause(reason: str) -> str:
    """*reason* as the clause after the card's own "Can't restart here:" or "didn't
    restart:", without the gateway's "Cannot restart:" that would say it twice."""
    text = " ".join(str(reason).split())
    lead = next((lead for lead in _REFUSAL_LEADS if text.startswith(lead)), "")
    text = text[len(lead) :].strip()[:_REASON_MAX]
    return text[:1].upper() + text[1:]


def _sentence(reason: str) -> str:
    text = _clause(reason).rstrip(".")
    return f"{text}." if text else _NO_REASON


async def not_restarted(
    state: Any, card_id: str, reason: str, *, resumed: frozenset[str] = frozenset()
) -> None:
    """The settings of *card_id* were written but no restart followed, for *reason*.

    The card reads "didn't restart" with the reason (``result.restart``), and each
    asking chat gets one turn saying so. Never raises.
    """
    from kiro_crew.dashboard.change_cards import STATUS_APPLYING, CardError
    from kiro_crew.dashboard.handlers import change_cards as routes

    try:
        store = routes.card_store_for(state)
        try:
            rec = store.get(card_id)
        except CardError:
            return
        if rec.get("kind") == KIND_RESTART_GATEWAY and rec.get("status") == STATUS_APPLYING:
            setattr(state, _REFUSED_ATTR, (card_id, reason))
            return
        if not _unreported(rec):
            return
        _drop_pressed(state, card_id)
        why = _sentence(reason)
        store.add_result_data(card_id, "restart", {"restarted": False, "reason": why})
        await store.flush()
        await routes._broadcast(state, store.public(rec))
        text = NOT_RESTARTED_PROMPT.format(reason=why)
        await _continue(state, card_id, [(key, text) for key in sorted(shown_in(rec))], resumed)
    except Exception:
        logger.warning("restart card %s: its chats were not told", card_id, exc_info=True)


def after_press(state: Any, card: Mapping[str, Any]) -> None:
    """The press saved restart card *card* applied: a refusal its restart met before
    that is told now (:func:`not_restarted`). Never raises."""
    held = getattr(state, _REFUSED_ATTR, None)
    if not (isinstance(held, tuple) and len(held) == 2 and held[0] == card.get("id")):
        return
    setattr(state, _REFUSED_ATTR, None)
    try:
        _in_background(not_restarted(state, held[0], held[1]))
    except Exception:
        logger.warning("restart card %s: its chats were not told", held[0], exc_info=True)


def _checks(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """Each joined setting as the new process loaded it: does it read as the card set it?"""
    from kiro_crew.change_card_catalog import list_after
    from kiro_crew.dashboard.change_cards import read_setting_value, resolve_setting

    out = []
    for change in rec["params"]["changes"]:
        try:
            target = resolve_setting(change)
            now = read_setting_value(target)
            if "op" in change:
                ok = now == list_after(now, change["op"], change["item"])
            else:
                ok = now == change.get("value")
            out.append({"label": str(target.get("label") or target.get("key")), "ok": ok})
        except Exception:  # noqa: BLE001 - one unreadable setting reads as not set
            out.append({"label": str(change.get("setting_id") or change.get("path")), "ok": False})
    return out


def _prompt(
    note: str,
    checks: list[dict[str, Any]],
    asked_by: list[str],
    slot_key: str,
    *,
    later: bool = False,
) -> str:
    """The turn *slot_key* starts with: *checks* and *asked_by* are per joined change.
    *later*: the card's restart was cut short and Kiro Crew started again later."""
    unset = [c["label"] for c in checks if not c.get("ok")]
    parts = [LATER_PROMPT if later else PROMPT]
    others = sum(1 for key in asked_by if key != slot_key)
    if others:
        own = [c["label"] for c, key in zip(checks, asked_by) if key == slot_key]
        parts.append(_SHARED_LEAD.format(held=held_by_others(others)) + own_lines(own))
    set_ = [c["label"] for c in checks if c.get("ok")]
    if later and set_:
        parts.append(_SET_LEAD + ", ".join(set_) + ".")
    if unset:
        parts.append((_LATER_UNSET_LEAD if later else _UNSET_LEAD) + ", ".join(unset) + ".")
    if note:
        parts.append(_NOTE_LEAD + note)
    return "\n".join(parts)


async def continue_after_restart(state: Any, resumed: frozenset[str]) -> None:
    """After a restart: the card its press kept reads restarted, and each of its asking
    chats gets one turn with its note; every other applied restart card that never heard
    back reads "didn't restart". Never raises.

    *resumed* names the chats ``restart_resume`` resumes now: each takes its turn once
    its resumed turn is over. Call it before they resume.
    """
    kept = getattr(state, KEPT_ATTR, None)
    setattr(state, KEPT_ATTR, None)
    try:
        from kiro_crew.dashboard.change_cards import CardError
        from kiro_crew.dashboard.handlers import change_cards as routes

        store = routes.card_store_for(state)
        await store.warm()
        if isinstance(kept, tuple) and len(kept) == 2:
            card_id, notes = kept
            try:
                rec = store.get(card_id)
            except CardError:
                rec = None
            # Not applied: its restart step never answered, so nothing restarted for it.
            if rec is not None and _unreported(rec):
                await _read_back(state, store, rec, notes, resumed, later=False)
        held = pressed(state)
        for card in store.pending(None):
            if _unreported(card) and (held is None or card["id"] != held[0]):
                rec = store.get(card["id"])
                # No note: only a fresh kept record carries one to its turn.
                quiet = dict.fromkeys(_notes_of(rec), "")
                await _read_back(state, store, rec, quiet, resumed, later=True)
    except Exception:
        logger.warning("The chats that asked for the restart were not continued", exc_info=True)


async def _read_back(
    state: Any,
    store: Any,
    rec: dict[str, Any],
    notes: Mapping[str, str],
    resumed: frozenset[str],
    *,
    later: bool,
) -> None:
    """At the boot after *rec*'s press: check each joined setting against what this
    process loaded, record it on the card, and give each asking chat its turn.

    *later*: the press's restart never reported back, so this boot is a later start,
    not the restart the press made (:data:`LATER_CODE`).
    """
    from kiro_crew.dashboard.handlers import change_cards as routes

    card_id = str(rec["id"])
    checks = await asyncio.to_thread(_checks, rec)
    result: dict[str, Any] = {"restarted": True, "checks": checks}
    if later:
        result["code"] = LATER_CODE
    store.add_result_data(card_id, "restart", result)
    await store.flush()
    await routes._broadcast(state, store.public(rec))
    asked_by = list(rec["params"].get("asked_by") or [])
    texts = [
        (key, _prompt(note, checks, asked_by, key, later=later)) for key, note in notes.items()
    ]
    await _continue(state, card_id, texts, resumed)


async def _continue(
    state: Any, card_id: str, texts: Iterable[tuple[str, str]], resumed: frozenset[str]
) -> None:
    """Start each ``(chat, text)`` turn once that chat is idle (:func:`_when_idle`): a
    resumed chat's at once, so it waits for its resumed turn; the others' after the
    boot's MCP apply."""
    from kiro_crew import shutdown_event
    from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply

    later = []
    for slot_key, text in texts:
        slot = state.get_slot(slot_key)
        if slot is None:
            continue
        if slot_key in resumed:
            _when_idle(state, card_id, slot, text)
        else:
            later.append((slot, text))
    if later:
        # As the resumed chats do: a turn before the boot's MCP apply runs its own
        # copy of every routed server.
        await wait_for_boot_apply("the restart card's turns")
        if not shutdown_event.is_set():
            for slot, text in later:
                _when_idle(state, card_id, slot, text)


def _when_idle(state: Any, card_id: str, slot: Any, text: str) -> None:
    """Start *text* in *slot* as a card's answer does (``gateway_wake.turn_when_idle``):
    behind a queued message, after the chat's resumed turn is over, and not at all once
    someone pressed Stop there from now on."""
    from kiro_crew.dashboard import gateway_wake
    from kiro_crew.dashboard.restart_resume import resume_comes_first

    gateway_wake.turn_when_idle(
        state,
        slot,
        kind=f"{_WAKE_KIND}:{card_id}",
        still_needed=lambda: True,
        start=lambda: _start_turn(state, card_id, slot, text),
        ready=lambda: not resume_comes_first(state, slot.key) and gateway_wake.idle(state, slot),
    )


def _start_turn(state: Any, card_id: str, slot: Any, text: str) -> None:
    from kiro_crew.dashboard import gateway_wake
    from kiro_crew.dashboard.chat_utils_injected_rows import CARD_IDS_META_KEY, CARD_RESULT_KIND

    # The row names the card it continues, so the turn may raise the next card
    # the person's request needs (``guide_turn_origin``).
    gateway_wake.start_turn(
        state, slot, text, CARD_RESULT_KIND, extra_meta={CARD_IDS_META_KEY: [card_id]}
    )
    logger.info("restart card %s: the asking chat %s goes on", card_id, slot.key)
