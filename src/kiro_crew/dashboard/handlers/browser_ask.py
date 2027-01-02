"""Quick asks in the gateway: the ``ask`` op, its parked poll, and the person's answer.

Three legs, three trust classes:

* :func:`run_ask` -- the ``browser`` op ``ask``, called from ``/api/browser/op``
  (internal secret) under the chat window's lock and the session's fence, after the tab is
  bound and its stream is running. It binds the ask to the page
  (``browser_harness.quick_ask.bind_ask``) and puts it on the card.
* ``POST /api/browser/ask/poll`` (internal secret, strict path) -- the parked
  tool's poll. Answers ``{done, outcome}``: an outcome WORD, never a value.
* ``POST /api/browser/ask/answer`` (dashboard OWNER only, the internal secret
  refused, like the takeover routes) -- the card's answer. Body capped at
  ``ANSWER_BODY_MAX``, each value at ``VALUE_MAX``. A fill re-checks the binding
  and writes in the gateway; the values go nowhere else: not to a log, the SEL,
  the replay, the card's state or the agent. A credentials answer may instead name a login the card offered
  (``vault_item``: read from the vault here, then the same fill), or tick
  ``save`` (the typed login is stored in the vault after the fill lands); see
  ``browser_harness.vault_fill``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew.browser_harness import quick_ask as qa
from kiro_crew.browser_harness import quick_ask_watch, vault_fill
from kiro_crew.browser_harness.budgets import ASK_WAIT_S
from kiro_crew.browser_harness.governance import DENIED_CODE
from kiro_crew.browser_harness.live_hub import LiveHub, get_live_hub
from kiro_crew.browser_harness.takeover import USER
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.browser_policy import browse_refusal

logger = logging.getLogger(__name__)


def _sel() -> Any:
    from kiro_crew.sel import sel

    return sel()


def _audit(operation: str, outcome: str, detail: str = "", *, resource: str = "") -> None:
    """SEL row: the operation and an outcome WORD. Never a value or page text.

    *resource* is a vault fill's or save's ``origin=... item=<name>``: the item
    NAME and the origin, never a value or a username.
    """
    try:
        _sel().log_api_access(
            caller="dashboard",
            operation=operation,
            outcome=outcome,
            source="browser",
            resources="/api/browser/ask" + (f" {resource}" if resource else ""),
            error=detail or None,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("quick ask audit failed")


def _record(hub: LiveHub, key: str, ask: qa.QuickAsk, action: str, outcome: str) -> None:
    """The replay's ``person`` event: kind, action, outcome, origin. Nothing typed."""
    rec = hub.recorder
    if rec is None:
        return
    from kiro_crew.browser_harness.recording import now_ms

    try:
        rec.event(
            key,
            {
                "ts": now_ms(),
                "op": "other",
                "label": f"{ask.spec.kind}: {action} -> {outcome}",
                "args": {},
                "point": None,
                "path": None,
                "url": ask.origin,
                "status": "ok",
                "actor": "person",
                "ask": {
                    "kind": ask.spec.kind,
                    "action": action,
                    "outcome": outcome,
                    "origin": ask.origin,
                },
            },
        )
    except Exception:  # noqa: BLE001 - a replay event never fails the ask
        logger.debug("quick ask replay event not recorded")


def _vault_audit(operation: str, outcome: str, name: str, ask: qa.QuickAsk) -> None:
    _audit(operation, outcome, resource=f"origin={ask.origin} item={name}")


def _refused(code: str) -> dict[str, Any]:
    return {"ok": True, "outcome": qa.REFUSED, "code": code}


async def run_ask(
    hub: LiveHub,
    key: str,
    args: dict[str, Any],
    *,
    own_origins: tuple[str, ...] = (),
    asks_nobody: bool = False,
) -> dict[str, Any]:
    """The ``ask`` op's result: ``{ok, ask_id, expires_at}``, or ``{ok, outcome: refused, code}``.

    *own_origins* is the gateway's live ``allowed_origins``, for the page and frame gate.
    *asks_nobody*: the caller's turn is a Bot's job wake (``browser_card_ask.asks_nobody``),
    which puts nothing on a card.
    """
    from kiro_crew.dashboard.handlers.browser_ops import committed_url_allowed

    try:
        spec = qa.parse_ask(args)
    except qa.AskError as exc:
        return _refused(exc.code)
    if asks_nobody:
        return _refused("no_asker")
    sess = hub.get(key)
    if sess is not None and sess.ask is not None:
        # Pending, or answered but not yet read by its parked poll: replacing it
        # would make that poll report "cancelled" for an answer that landed.
        return _refused("busy")
    stream = sess.stream if sess is not None else None
    if stream is None or not stream.session_id or stream.target_id != hub.target_of(key):
        # No live card to answer on: the ask would wait ten minutes for nothing.
        return _refused("no_live_view")
    probe = qa.PageProbe(stream.relay, stream.session_id)
    try:
        ask = await qa.bind_ask(
            probe,
            spec,
            float(getattr(stream, "scale", 1.0) or 1.0),
            getattr(stream, "frames", None),
            url_allowed=lambda url: committed_url_allowed(url, own_origins),
        )
    except qa.AskError as exc:
        _audit("browser_ask", "refused", exc.code)
        return _refused(exc.code)
    if spec.kind == "credentials":
        # The vault logins for this origin (entry name and username).
        offered = await asyncio.to_thread(vault_fill.offer, ask.origin)
        if offered is not None:
            ask.vault, ask.vault_more = offered
    ask.start_clock(asyncio.get_running_loop().time())
    ask.target_id = str(stream.target_id)
    assert sess is not None
    sess.ask = ask
    sess.ask_lapsed = None
    _record(hub, key, ask, "ask", "pending")
    _audit("browser_ask", "pending", spec.kind)
    await hub.ask_changed(key)
    watch = asyncio.create_task(_watch(hub, key, ask), name="quick-ask-watch")
    _watches.add(watch)
    watch.add_done_callback(_watches.discard)
    return {"ok": True, "ask_id": ask.id, "expires_at": ask.expires_at}


async def _finish(hub: LiveHub, key: str, ask: qa.QuickAsk, action: str, outcome: str) -> None:
    """Settle *ask* once: hand back its scoped takeover, record, audit, publish."""
    if not ask.settle(outcome):
        return
    sess = hub.get(key)
    if outcome == qa.TIMED_OUT and sess is not None:
        # Before anything is waited for: the agent's poll, woken by the settling, reads it.
        sess.offer_again(ask.id, ask.spec.kind)
    if ask.claimed and sess is not None and sess.lock.held() and sess.lock.owner == USER:
        await hub.release(key)
    _record(hub, key, ask, action, outcome)
    _audit("browser_ask_answer", outcome, f"{ask.spec.kind}:{action}")
    await hub.ask_changed(key)


async def taken_over(hub: LiveHub, key: str) -> None:
    """The person took the browser on the card's own bar while an ask waits: its time starts
    again, as :func:`_take_over` starts it. Not a ``confirm``'s, which waits for a press."""
    sess = hub.get(key)
    ask = sess.ask if sess is not None else None
    if ask is None or ask.outcome or ask.phase != qa.PHASE_WAITING or ask.spec.kind == "confirm":
        return
    now = asyncio.get_running_loop().time()
    if now < ask.deadline:
        ask.start_clock(now)
        await hub.ask_changed(key)


async def handed_back(hub: LiveHub, key: str) -> None:
    """The person is handing the browser back (Esc or Hand back on the card).

    A takeover the card made while an ask waited ends that ask, done or not: the
    agent looks at the page to see which. Not a ``confirm``: its click needs
    the person's own Confirm, which a hand-back does not say. A takeover the ask
    itself made is :func:`_tick`'s, and an answer in flight settles the ask itself.
    """
    sess = hub.get(key)
    ask = sess.ask if sess is not None else None
    if ask is None or not hub.in_control(key) or ask.lock.locked():
        return
    if ask.phase != qa.PHASE_WAITING or ask.spec.kind == "confirm":
        return
    if asyncio.get_running_loop().time() >= ask.deadline:
        await _finish(hub, key, ask, "timeout", qa.TIMED_OUT)
    else:
        await _finish(hub, key, ask, "hand_back", qa.PASSED)


async def _tick(hub: LiveHub, key: str, ask: qa.QuickAsk, *, look: bool = True) -> None:
    """An open ask's upkeep: the deadline, the page moving on, and a takeover made for it.

    Run by :func:`_watch`, and by every poll of the agent's. Only the watch *looks* at a
    waiting ask's page: looks count by how far apart they are, and a poll between two of
    them would count one redraw of a form twice.

    Skipped while an answer is running: it settles the ask itself, and a timeout
    stamped under a click that then lands would tell the agent the wrong thing.
    """
    if ask.outcome or ask.lock.locked():
        return
    if asyncio.get_running_loop().time() >= ask.deadline:
        await _finish(hub, key, ask, "timeout", qa.TIMED_OUT)
        return
    if ask.phase == qa.PHASE_WAITING:
        if look:
            await _end_if_page_moved_on(hub, key, ask)
        return
    if not ask.spec.takes_over:
        return
    sign_in = ask.spec.sign_in_takeover
    sess = hub.get(key)
    if sess is None or not sess.lock.held():
        # Handed back with Esc instead of Done: the person stopped. After a sign-in
        # that is the usual way out; the agent looks at the page either way.
        await _finish(hub, key, ask, "hand_back", qa.PASSED if sign_in else qa.CANCELLED)
        return
    stream = sess.stream
    if stream is None or not stream.session_id:
        return
    if stream.target_id != ask.target_id:
        await _finish(hub, key, ask, "page_moved", qa.ORIGIN_CHANGED)
        return
    if sign_in:
        # A sign-in that submits moves the page on: hand the browser back then.
        if await qa.page_moved(qa.PageProbe(stream.relay, stream.session_id), ask):
            await _finish(hub, key, ask, "page_moved", qa.PASSED)
        return
    try:
        passed = await qa.human_check_passed(qa.PageProbe(stream.relay, stream.session_id), ask)
    except qa.AskError:
        await _finish(hub, key, ask, "page_moved", qa.ORIGIN_CHANGED)
        return
    if passed:
        await _finish(hub, key, ask, "auto", qa.PASSED)


async def _end_if_page_moved_on(hub: LiveHub, key: str, ask: qa.QuickAsk) -> None:
    """End a waiting ask that the page has no place for (``quick_ask_watch.ended``)."""
    sess = hub.get(key)
    stream = sess.stream if sess is not None else None
    if stream is None or not stream.session_id:
        return
    if stream.target_id != ask.target_id:
        # Another tab is shown (a sign-in window closed): an answer would be refused there.
        outcome, looks = qa.ORIGIN_CHANGED, quick_ask_watch.LOOKS
    else:
        probe = qa.PageProbe(stream.relay, stream.session_id)
        frames = getattr(stream, "frames", None)
        outcome, looks = await quick_ask_watch.ended(probe, ask, frames)
    ask.looks = ask.looks + 1 if outcome == ask.ending else 1
    ask.ending = outcome
    if not outcome or ask.looks < looks:
        return
    # An answer or a takeover that began during the look decides for itself.
    if not ask.lock.locked() and ask.phase == qa.PHASE_WAITING:
        await _finish(hub, key, ask, "page_moved", outcome)


#: How often an open ask's page is looked at. The agent's own poll comes every few
#: seconds, too slow for a sheet over a page that has moved on.
WATCH_S = 0.5
_watches: set[asyncio.Task[None]] = set()


async def _watch(hub: LiveHub, key: str, ask: qa.QuickAsk) -> None:
    """Look after *ask* until it ends or goes with its turn."""
    while not ask.outcome:
        try:
            await asyncio.wait_for(ask.settled.wait(), timeout=WATCH_S)
            return
        except asyncio.TimeoutError:
            pass
        sess = hub.get(key)
        if sess is None or sess.ask is not ask:
            return
        try:
            await _tick(hub, key, ask)
        except Exception:  # noqa: BLE001 - the next look, or the agent's poll, goes on
            logger.debug("quick ask watch: a look failed")


async def api_browser_ask_poll(request: web.Request) -> web.Response:
    """POST /api/browser/ask/poll -- ``{session_key, ask_id}`` -> ``{done, outcome?}``."""
    from kiro_crew.dashboard.handlers.browser_ops import live_session_key
    from kiro_crew.dashboard.handlers.browser_session_key import session_key_refusal

    if request.get("internal_auth") is not True:
        return web.json_response({"error": "loopback only", "code": "loopback_only"}, status=403)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("session_key"), str):
        return web.json_response(
            {"error": "session_key required", "code": "session_key_required"}, status=400
        )
    if (mismatched := await session_key_refusal(request, body["session_key"])) is not None:
        return mismatched
    # A deny ends the parked ask: the tool reads the code and stops waiting.
    denied = await browse_refusal(session_key=body["session_key"], audit=False)
    if denied is not None:
        return denied
    hub = get_live_hub()
    key = live_session_key(body["session_key"])
    sess = hub.get(key)
    ask = sess.ask if sess is not None else None
    if ask is None or ask.id != body.get("ask_id"):
        # Ended with the turn (or replaced): nobody answered it.
        return web.json_response({"done": True, "outcome": qa.CANCELLED})
    await _tick(hub, key, ask, look=False)
    if not ask.outcome:
        try:
            await asyncio.wait_for(ask.settled.wait(), timeout=ASK_WAIT_S)
        except asyncio.TimeoutError:
            pass
        await _tick(hub, key, ask, look=False)
    if not ask.outcome:
        return web.json_response({"done": False})
    if sess is not None and sess.ask is ask:
        sess.ask = None
    answer: dict[str, Any] = {"done": True, "outcome": ask.outcome}
    if sess is not None and sess.ask_lapsed is not None and sess.ask_lapsed["id"] == ask.id:
        answer["again"] = True  # the card offers it again
    return web.json_response(answer)


def _ok(**fields: Any) -> web.Response:
    return web.json_response({"ok": True, **fields})


def _fail(status: int, error: str, code: str = "") -> web.Response:
    """A refusal: ``error`` is the word the card reads; ``code`` repeats it unless
    the owner gate names a finer one."""
    return web.json_response({"ok": False, "error": error, "code": code or error}, status=status)


async def api_browser_ask_answer(request: web.Request) -> web.Response:
    """POST /api/browser/ask/answer -- the person's answer from the card."""
    from kiro_crew.dashboard.handlers.browser_live import _owned_session_key

    if request.get("internal_auth") is True:
        _audit("browser_ask_answer", "denied", "internal secret refused")
        return _fail(403, "not_owner", "internal_secret_required")
    refusal = await require_owner_dashboard_request(request, "browser_ask_answer")
    if refusal is not None:
        return _fail(403, "not_owner", "owner_only")
    # Nothing is filled into the page under a deny; the card names the word.
    if await browse_refusal() is not None:
        return _fail(403, DENIED_CODE)
    body, err = await read_bounded_json(request, max_bytes=qa.ANSWER_BODY_MAX)
    if err is not None or body is None:
        if err is not None and err.status == 413:
            return _fail(413, "too_large")
        return _fail(400, "bad_action")
    key = _owned_session_key(request, body)
    hub = get_live_hub()
    sess = hub.get(key) if key else None
    if body.get("action") == "reopen":
        return await _reopen(request, hub, key, str(body.get("ask_id") or ""))
    ask = sess.ask if sess is not None else None
    if key is None or ask is None or ask.outcome or ask.id != body.get("ask_id"):
        return _fail(409, "stale")
    action = body.get("action")
    if action not in qa.ACTIONS[ask.spec.kind]:
        return _fail(400, "bad_action")
    picked = body.get("vault_item")
    save = body.get("save")
    vault_part = "vault_item" in body or "save" in body
    if vault_part and (action != "fill" or ask.vault is None):
        return _fail(400, "bad_action")
    values: dict[str, str] | None = None
    if action == "fill" and "vault_item" in body:
        # The person's click on a login the card offered: read in the gateway,
        # re-matched against the bound origin now, then the typed answer's path.
        offered = {name for name, _user in ask.vault or []}
        if not isinstance(picked, str) or picked not in offered or "values" in body or save:
            return _fail(400, "bad_action")
        login = await asyncio.to_thread(vault_fill.login_values, picked, ask.origin)
        values = vault_fill.shape(ask, login) if login is not None else None
        if login is not None:
            login.clear()
        if values is None:
            _vault_audit(vault_fill.OP_FILL, "unusable", picked, ask)
            return _fail(409, "vault_unusable")
    elif action == "fill":
        if save is not None and save is not True:
            return _fail(400, "bad_action")
        raw = body.get("values")
        if isinstance(raw, dict) and any(
            isinstance(v, str) and len(v) > qa.VALUE_MAX for v in raw.values()
        ):
            return _fail(413, "too_large")
        values = qa.check_values(ask, raw)
        if values is None:
            return _fail(400, "bad_action")
    reserved = None
    if save is True:
        # The names the Secrets route would refuse this caller: a save from the
        # card never takes one (a channel credential, a Connections or WakaTime entry).
        from kiro_crew.dashboard.handlers.secrets import reserved_name_check

        reserved = await reserved_name_check(request)
    async with ask.lock:
        if not ask.outcome and asyncio.get_running_loop().time() >= ask.deadline:
            await _finish(hub, key, ask, "timeout", qa.TIMED_OUT)
        if ask.outcome:
            if values is not None:
                values.clear()
            return _fail(409, "stale")
        return await _act(
            hub,
            key,
            ask,
            str(action),
            values,
            vault_item=picked if isinstance(picked, str) else "",
            save=reserved,
        )


async def _reopen(request: web.Request, hub: LiveHub, key: str | None, ask_id: str) -> web.Response:
    """The person is back for an ask, or a step's card, that ran out: the agent asks again.

    Not the old ask: the page has moved on and the agent's turn is over, so a new turn
    looks at the page and asks with fresh refs (``dashboard/browser_continue.py``).
    """
    from kiro_crew.dashboard import browser_continue

    sess = hub.get(key) if key else None
    lapsed = sess.ask_lapsed if sess is not None else None
    if key is None or lapsed is None or lapsed["id"] != ask_id:
        return _fail(409, "stale")
    # The row goes once the turn starts: until then it can be pressed again.
    refused = browser_continue.ask_again(request.app["state"], key, lapsed["kind"])
    if refused:
        return _fail(409, refused)
    _audit("browser_ask_answer", "reopened", lapsed["kind"])
    return _ok()


async def _act(
    hub: LiveHub,
    key: str,
    ask: qa.QuickAsk,
    action: str,
    values: dict[str, str] | None,
    *,
    vault_item: str = "",
    save: Callable[[str], bool] | None = None,
) -> web.Response:
    if action == "decline":
        await _finish(hub, key, ask, action, qa.DECLINED)
        return _ok(outcome=qa.DECLINED)
    if action == "cancel":
        await _finish(hub, key, ask, action, qa.CANCELLED)
        return _ok(outcome=qa.CANCELLED)
    sess = hub.get(key)
    stream = sess.stream if sess is not None else None
    if sess is None or stream is None or not stream.session_id:
        await _finish(hub, key, ask, action, qa.ORIGIN_CHANGED)
        return _fail(409, qa.ORIGIN_CHANGED)
    if stream.target_id != ask.target_id:
        # The card now shows another tab: the bound page is not the one on screen.
        await _finish(hub, key, ask, action, qa.ORIGIN_CHANGED)
        return _fail(409, qa.ORIGIN_CHANGED)
    probe = qa.PageProbe(stream.relay, stream.session_id)
    if action in ("take_over", "done") and not ask.spec.takes_over:
        return _fail(400, "bad_action")
    if action == "done":
        if ask.phase != qa.PHASE_TAKEN_OVER:
            return _fail(400, "bad_action")
        # The person's word: the widget may live in a frame we cannot read.
        await _finish(hub, key, ask, action, qa.PASSED)
        return _ok(outcome=qa.PASSED)
    if action == "take_over":
        return await _take_over(hub, key, ask, probe)
    saved = False
    try:
        async with hub.op_fence(key):
            # The fence may have waited on an agent op: the ask can have ended
            # meanwhile (the turn folded it), and a late write or click must not land.
            if ask.outcome or asyncio.get_running_loop().time() >= ask.deadline:
                return _fail(409, "stale")
            hub.page_used(key)
            try:
                if action == "fill" and ask.spec.sign_in_takeover:
                    assert values is not None
                    await qa.sign_in(probe, ask, values, getattr(stream, "frames", None))
                    outcome = qa.SUBMITTED
                elif action == "fill":
                    assert values is not None
                    await qa.fill(probe, ask, values)
                    outcome = qa.FILLED
                else:  # confirm: exactly one click, then the ask is spent
                    await qa.click_once(probe, ask)
                    outcome = qa.CONFIRMED
            finally:
                hub.note_input(key, person=True)
        if vault_item:
            _vault_audit(vault_fill.OP_FILL, outcome, vault_item, ask)
        if save is not None and values is not None and not ask.outcome:
            # Only after a fill that landed, and only because the person ticked it.
            name = await vault_fill.save_login(ask.origin, values, save)
            saved = bool(name)
            _vault_audit(vault_fill.OP_SAVE, "ok" if saved else "failed", name, ask)
    except qa.AskError as exc:
        if vault_item:
            _vault_audit(vault_fill.OP_FILL, exc.code, vault_item, ask)
        if exc.code == qa.TOO_LONG:
            # The field takes fewer characters: nothing was written, the ask stays
            # open so the person can shorten the value or take over.
            _audit("browser_ask_answer", "too_long", "fill")
            return _fail(409, qa.TOO_LONG)
        if exc.code == qa.NO_FIELD:
            # The walk found nothing to type into: the ask stays open, so the person
            # can take over (a passkey, a puzzle) or try again. Values are gone.
            _audit("browser_ask_answer", "no_field", "credentials:fill")
            return _fail(409, qa.NO_FIELD)
        if ask.outcome:
            return _fail(409, "stale")
        if exc.code == qa.CANCELLED:
            # The sign-in walk ran past the ask's deadline: nothing more is typed.
            await _finish(hub, key, ask, action, qa.TIMED_OUT)
            return _fail(409, "stale")
        # Nothing about why rides on the answer: the page moved, or would not take it.
        await _finish(hub, key, ask, action, qa.ORIGIN_CHANGED)
        return _fail(409, qa.ORIGIN_CHANGED)
    finally:
        if values is not None:
            values.clear()  # the person's values die with this answer
    if ask.outcome:
        # The ask ended while the last dispatch was in flight (Stop folded it): the
        # answer is not reported as done on top of the settled outcome.
        return _fail(409, "stale")
    await _finish(hub, key, ask, action, outcome)
    if save is not None:
        # The card's own word on the save it asked for; the agent never sees it.
        return _ok(outcome=outcome, saved=saved)
    return _ok(outcome=outcome)


async def _take_over(hub: LiveHub, key: str, ask: qa.QuickAsk, probe: qa.PageProbe) -> web.Response:
    """The person's hands on the page for the ask's timeout.

    human_check: only the widget's box takes input. The sign-in takeover: the
    whole page does (a submit button may sit outside the form); the card zooms
    on the form, and the ask hands back on Done, Esc or the page moving on.
    """
    if ask.phase == qa.PHASE_TAKEN_OVER:
        return _ok()
    try:
        async with hub.op_fence(key):
            rect = await qa.takeover_rect_now(probe, ask)
    except qa.AskError:
        await _finish(hub, key, ask, "take_over", qa.ORIGIN_CHANGED)
        return _fail(409, qa.ORIGIN_CHANGED)
    sess = hub.get(key)
    if sess is None:
        return _fail(409, "stale")
    held_already = sess.lock.held()
    if not held_already and not ask.spec.sign_in_takeover:
        # Scoped BEFORE the claim publishes in_control, so no card event can land
        # outside the box. Only a takeover this ask makes is scoped; one the person
        # already had stays theirs.
        sess.input_rect = rect
    try:
        claimed = await hub.claim(key)
    except LookupError:
        claimed = False
    if not claimed:
        if not held_already and not ask.spec.sign_in_takeover:
            sess.input_rect = None
        return _fail(409, "stale")
    ask.claimed = not held_already
    # The card zooms onto the box it is told about: the one measured just now.
    ask.bindings[0].rect = rect
    ask.phase = qa.PHASE_TAKEN_OVER
    # The person is at it now: the time starts again, so it never ends under their hands
    # because they came late.
    ask.start_clock(asyncio.get_running_loop().time())
    _record(hub, key, ask, "take_over", "taken_over")
    await hub.ask_changed(key)
    return _ok()


__all__ = ["api_browser_ask_answer", "api_browser_ask_poll", "handed_back", "run_ask"]
