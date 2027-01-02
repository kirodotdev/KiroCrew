"""HTTP routes for a crewmate's goals (:mod:`kiro_crew.member_goals`).

Two halves, split the way :mod:`handlers.member_self` is:

* The **owner half** is the Goals tab, cookie-authed and owner-only like every
  other ``/api/members/{slug}/*`` write, with the exact crew name in the request
  (``member``) because slugs are lossy:

  - ``GET /api/members/{slug}/goals?member=`` -- the record.
  - ``PUT /api/members/{slug}/goals/long-term`` -- ``{member, long_term,
    goal_id?, expected?, heartbeat_offer?}``: add a goal, or replace (an empty
    text: remove) the goal ``goal_id``. Also the route a ``crewmate.goal`` change
    card applies and undoes through (``change_card_catalog.HOOKED_ROUTES``);
    ``expected`` makes it a compare-and-set so a card never overwrites a newer
    edit, and ``heartbeat_offer`` (``accepted`` / ``declined``) stores the
    card's Heartbeat checkbox answer with the goal. The Heartbeat itself still
    turns on only through the schedules route below, as the card's next step.
  - ``DELETE /api/members/{slug}/goals/items/{goal_id}`` and
    ``POST .../{goal_id}/restore`` -- remove one goal, and its one Undo.
  - ``PUT /api/members/{slug}/goals/key-results`` -- ``{member, items, expected?}``:
    replaces the whole set (the user's edit or removal, and the route a
    ``crewmate.key_results`` card applies and undoes through); ``expected`` is the
    ``{text, target}`` list of the set it replaces. An item may name the goals it
    serves (``goal_ids``).
  - ``DELETE /api/members/{slug}/goals/key-results/{kr_id}`` and
    ``POST .../{kr_id}/restore`` -- remove one key result, and its one Undo.
  - ``PUT /api/members/{slug}/goals/schedules`` -- ``{member, daily?, weekly?,
    monthly?, heartbeat?, time?, timezone?, weekday?, month_day?, interval?,
    active_from?, active_to?}``:
    the four check-in switches, each keeping exactly one schedule of its own in
    step (:mod:`kiro_crew.dashboard.goal_reminder`). This route and the
    ``crewmate.check_ins`` card it applies are the only writers of a switch, so
    the heartbeat turns on only by the user's hand.

* The **agent half** is MCP-only under the strict ``/api/member/self`` prefix,
  behind the ``kirocrew-mate`` goal tools. The crewmate acted on is the one whose
  pinned thread the verified caller's slot is, never a name from the body.
  Unlike ``update_self`` these operations are NOT in
  ``handlers.guide._USER_TURN_OPERATIONS``: the Daily Goal Reminder's hidden turn
  is not one the user sent, and taking fresh key-result readings is what that
  turn is for. Every other refusal still applies (a channel, a schedule's own slot, a
  subagent, an app, an unattested session). A new goal is not here at
  all: it goes through ``/api/member/self/propose`` as a card, which only a turn
  the user sent can raise.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import weakref
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from aiohttp import web

from kiro_crew import member_goals
from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.control_chars import _named_dropped
from kiro_crew.dashboard.crew_api_owner_remote import admitted
from kiro_crew.dashboard.external_turns import (
    EXTERNAL_TURN_CODE,
    EXTERNAL_TURN_ERROR,
    external_turn_active,
)
from kiro_crew.dashboard.guide_runs import GuideError
from kiro_crew.dashboard.handlers import change_cards_goal_guard
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

logger = logging.getLogger(__name__)

#: Agent-half operation names, as audited. Deliberately absent from
#: ``handlers.guide._USER_TURN_OPERATIONS`` (see the module docstring).
OP_GOAL_READ = "member.goal_read"
OP_GOAL_WRITE = "member.goal_write"

#: Cap on one saved report's Markdown, as the record module bounds it.
REPORT_MAX_CHARS = member_goals.REPORT_MAX_CHARS


#: One lock per crewmate, held across a goal write AND the check-in schedules it
#: reconciles: two saves interleaving between the record and the cron store would
#: otherwise let the older one remove the schedule the newer one just installed.
#: Weak values, so an idle crewmate's lock goes with its last waiter.
_SCHEDULE_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def _schedule_lock(slug: str) -> asyncio.Lock:
    lock = _SCHEDULE_LOCKS.get(slug)
    if lock is None:
        lock = asyncio.Lock()
        _SCHEDULE_LOCKS[slug] = lock
    return lock


def _deny(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


_GOAL_ERROR_STATUS = {
    "changed_meanwhile": 409,
    "stale_undo": 409,
    change_cards_goal_guard.GOAL_HAS_MILESTONES: 409,
    "goals_unreadable": 500,
    "undo_unavailable": 410,
    "slug_collision": 409,
    "no_goal": 409,
    "key_result_not_found": 404,
    "goal_not_found": 404,
    "duplicate_goal": 409,
    "unknown_goal": 400,
    "record_too_large": 413,
}


def _goal_refusal(exc: member_goals.GoalError) -> web.Response:
    return _deny(_GOAL_ERROR_STATUS.get(exc.code, 400), exc.code, str(exc))


def _unreadable() -> web.Response:
    return _deny(500, "goals_unreadable", "this Bot's goal record cannot be read")


async def _scheduled_cadences(request: web.Request, slug: str) -> set[str]:
    from kiro_crew.dashboard import goal_reminder

    crons = getattr(request.app.get("state"), "crons", None)
    return set() if crons is None else await goal_reminder.running_cadences(crons, slug)


def _read_public_view(slug: str, member: str) -> dict[str, Any]:
    """*member*'s goal record as :func:`member_goals.public_view` answers it. File IO."""
    return member_goals.public_view(member_goals.read_goals(slug, member))


async def _view(request: web.Request, slug: str, rec: dict[str, Any]) -> dict[str, Any]:
    # Off the loop: the view scrubs every reading the record holds.
    view = await asyncio.to_thread(member_goals.public_view, rec)
    # Each switch shows what will actually run: a schedule removed or paused
    # outside the tab reads as off, not as a promise nothing keeps.
    live = await _scheduled_cadences(request, slug)
    for cadence in member_goals.CADENCES:
        view["schedules"][cadence] = bool(view["schedules"][cadence] and cadence in live)
    return view


def work_spend(value: Any) -> dict[str, Any]:
    """The credits a Bot's work used, from its ``workstreams`` fold value.

    Each task row names its worker session by a ``spender`` alias that is stable
    within one render, so a worker that served several tasks is counted once. A
    total with no reported charge is ``not_reported``, never ``0``: an unmetered
    provider writes no credits, and showing zero would claim a measurement. A fold
    that dropped boards, tasks, units or spenders says ``partial``, so the page
    reads "at least".
    """
    if not isinstance(value, dict):
        return {"status": "not_reported", "partial": False}
    boards = value.get("items")
    boards = boards if isinstance(boards, list) else []
    partial = any(
        isinstance(value.get(key), int) and value[key] > 0
        for key in ("omitted", "units_omitted", "spenders_omitted")
    )
    spent: dict[str, float] = {}
    for board in boards:
        if not isinstance(board, dict):
            continue
        if isinstance(board.get("tasks_omitted"), int) and board["tasks_omitted"] > 0:
            partial = True
        tasks = board.get("tasks")
        for task in tasks if isinstance(tasks, list) else []:
            if not isinstance(task, dict) or task.get("credits_reported") is not True:
                continue
            spender, credits = task.get("spender"), task.get("credits")
            if isinstance(spender, str) and isinstance(credits, (int, float)):
                spent[spender] = float(credits)
    if not spent:
        return {"status": "not_reported", "partial": partial}
    return {"status": "reported", "credits": round(sum(spent.values()), 6), "partial": partial}


def wake_spend(state: Mapping[str, Any], running: Collection[str]) -> dict[str, Any]:
    """What the workers of each of the owner's wakes used, from the ``workstreams`` fold's
    state, the wake that had work last first. *running* are the refs at work now
    (``wake_lineage.running_wakes``). A figure nobody reported is left out, never 0.
    """
    rows = []
    for ref, held in reversed(state["wakes"].items()):
        row: dict[str, Any] = {"wake_ref": ref}
        if held["reported"]:
            row["credits"] = round(held["credits"], 6)
        row.update(
            unreported=held["unreported"],
            open_items=len(held["open"]),
            running=ref in running,
        )
        rows.append(row)
    spent: dict[str, Any] = {"wakes": rows, "wakes_omitted": state["wakes_omitted"]}
    if state["no_wake_reported"]:
        spent["no_wake_credits"] = round(state["no_wake_credits"], 6)
    return spent


def _spend_slot(cfg: KiroCrewConfig, slug: str, member: str) -> str | None:
    """The Bot's own thread slot, whose fold its spend comes from, or ``None``. FILE I/O."""
    from kiro_crew.dashboard.handlers.members import _member_thread_slot

    slot, _store = _member_thread_slot(cfg, member, slug)
    # The thread's own binding must name this Bot and this slot. A slug two
    # Bots share, or one a deleted Bot left behind, derives the same slot, and
    # its spend is that thread owner's, never the requester's.
    binding = members_mod.read_dm_binding(slug)
    if binding is None or binding.get("member") != member or binding.get("slot_key") != slot:
        return None
    return slot


def _read_work_spend(
    cfg: KiroCrewConfig, slug: str, member: str, running: Collection[str] | None = None
) -> dict[str, Any] | None:
    """:func:`work_spend` for the Bot's own thread slot, or ``None`` when it cannot
    be read; with *running*, :func:`wake_spend` beside it. FILE I/O: call off the loop.

    The request path never folds cold: a slot with no warm cell reads ``pending``
    and asks one background prime, so the next open of the tab has the number.
    """
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_catalogue import WORKSTREAMS_FOLD_NAME

    try:
        if (slot := _spend_slot(cfg, slug, member)) is None:
            return None
        try:
            checkpoint, _revision = projection.read_slot_state(
                slot, WORKSTREAMS_FOLD_NAME, cold=False
            )
        except projection.SlotFoldNotReady:
            slot_prime.schedule(slot, WORKSTREAMS_FOLD_NAME, for_reader=True)
            return {"status": "pending"}
        spend = work_spend(projection.projection_of(checkpoint).value)
        return spend if running is None else {**spend, **wake_spend(checkpoint.state, running)}
    except Exception:
        logger.debug("no work spend for %r", slug, exc_info=True)
        return None


async def _running_wakes(
    request: web.Request, cfg: KiroCrewConfig, slug: str, member: str
) -> set[str] | None:
    """The refs of the owner's wakes at work now, or ``None`` for a caller who is not told of
    the wakes. Only the machine owner and a remote owner credential are.

    A worker whose chat is closed is asked about while the spend's own fold holds its task
    (``WORKSTREAMS_TASK_LIMIT`` of each board)."""
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.projection_catalogue import WORKSTREAMS_FOLD_NAME
    from kiro_crew.dashboard import wake_lineage
    from kiro_crew.dashboard.handlers.source_providers import (
        is_host_owner_dashboard_request,
    )

    if admitted(request) is None and not is_host_owner_dashboard_request(request):
        return None
    try:
        slot = await asyncio.to_thread(_spend_slot, cfg, slug, member)
        if slot is None:
            return None
        fold, _revision = await asyncio.to_thread(
            projection.read_slot_state, slot, WORKSTREAMS_FOLD_NAME, cold=False
        )
        boards = fold.state["boards"].values()
        keys = {task["worker_session_key"] for board in boards for task in board["items"].values()}
        return await wake_lineage.running_wakes(request.app["state"], slot, keys - {None})
    except projection.SlotFoldNotReady:
        return None  # the spend, which this is for, reads the same fold and says ``pending``
    except Exception:
        # Not "none runs": a program would take that for the end of the work.
        logger.warning("the running wakes of %r were not read", slug, exc_info=True)
        return None


# ── owner half ──


async def _owner_member(
    request: web.Request, operation: str, member: Any, *, write: bool
) -> tuple[str, str, KiroCrewConfig] | web.Response:
    """``(slug, member, config)`` for an owner request, or the refusal to send."""
    from kiro_crew.dashboard.handlers.members import (
        _deny_app_caller,
        _member_names_for_slug,
        _teammate_admitted,
    )

    denied = await _deny_app_caller(request, "members.goals")
    if denied is not None:
        return denied
    # A team Crew teammate reads a person-created Bot's goals; every goal write stays
    # owner-only, as cron writes are for them.
    if write or not await _teammate_admitted(request, operation, slug=request.match_info["slug"]):
        owner_denied = await require_owner_dashboard_request(request, operation)
        if owner_denied is not None:
            return owner_denied
    slug = request.match_info["slug"]
    try:
        members_mod.validate_slug(slug)
    except members_mod.MemberSlugError:
        return _deny(400, "invalid_member_slug", "invalid member slug")
    if not members_mod.is_dispatchable_member_name(member):
        return _deny(400, "missing_member", "member is required")
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    try:
        if member not in cfg.agents or members_mod.member_slug(member, cfg) != slug:
            raise members_mod.MemberSlugError(str(member))
    except members_mod.MemberSlugError:
        return _deny(404, "member_not_found", "no Bot for this slug")
    if write and _member_names_for_slug(cfg, slug) != [member]:
        return _deny(409, "goals_slug_ambiguous", "several Bots share this name")
    return slug, str(member), cfg


async def _body(request: web.Request) -> dict[str, Any] | web.Response:
    try:
        body = await request.json()
    except Exception:
        return _deny(400, "invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _deny(400, "invalid_json", "invalid JSON body")
    return body


async def api_member_goals_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/goals?member=<name> — the crewmate's goal record.

    An app token gets its own trimmed view instead (``members_app.app_bot_goals``,
    behind ``permissions.bots: read`` and the owner's ticked Bots), or a 404.
    """
    if request.get("app", "") and admitted(request) is None:
        from kiro_crew.dashboard.handlers.members import app_bot_goals

        return await app_bot_goals(request)
    who = await _owner_member(
        request, "members.goals.read", request.query.get("member", ""), write=False
    )
    if isinstance(who, web.Response):
        return who
    slug, member, cfg = who
    try:
        rec = await asyncio.to_thread(member_goals.read_goals, slug, member)
    except member_goals.GoalsUnreadable:
        return _unreadable()
    # Read on the GET only: a goal write answers with the record, and the tab keeps
    # the spend line it already has rather than every save reading the crew log.
    spend = await asyncio.to_thread(
        _read_work_spend, cfg, slug, member, await _running_wakes(request, cfg, slug, member)
    )
    view = await _view(request, slug, rec)
    return web.json_response({"slug": slug, "member": member, **view, "spend": spend})


def _dropped_characters(texts: Any) -> dict[str, list[str]]:
    """``dropped_characters``: each control character, joiner or bidi control the save
    takes out of *texts* as sent, once, by code point; nothing when it takes none out."""
    named = dict.fromkeys(c for t in texts if isinstance(t, str) for c in _named_dropped(t))
    return {"dropped_characters": list(named)} if named else {}


class ScheduleFailed(Exception):
    """The record was written but its check-ins could not be scheduled.

    The switches that write turned on are off again (:func:`_sync_or_turn_off`).
    """


async def locked_goal_write(
    state: Any,
    slug: str,
    member: str,
    cfg: KiroCrewConfig,
    fn: Any,
    *,
    turned_on: list[str] | None = None,
) -> dict[str, Any]:
    """Run the goal-record write *fn* ``(slug, member) -> record`` and return the record.

    The one writer the owner's goal routes and a Bot's own applied change
    (:mod:`handlers.member_self_apply`) share: *fn* runs off the loop under
    :func:`_schedule_lock`, and the check-in schedules are kept in step with the
    record it leaves under the same lock. *fn*'s own compare-and-set (``expected``)
    is what refuses a newer edit. Raises :class:`member_goals.GoalError`,
    :class:`member_goals.GoalsUnreadable`, :class:`OSError` or
    :class:`ScheduleFailed`.
    """
    async with _schedule_lock(slug):
        rec = await asyncio.to_thread(fn, slug, member)
        if turned_on:
            # An Undo of the last goal's removal turned these check-ins back on.
            if await _sync_or_turn_off(state, slug, member, cfg, rec, turned_on):
                raise ScheduleFailed(slug)
        elif not member_goals.has_goal(rec):
            # Removing the last goal turns every check-in off; keep the schedules
            # in step with the record as stored, under the same lock as a save.
            # The record is already saved, so a schedule that cannot be removed
            # is logged, not answered as a failed write.
            try:
                await _sync_reminder(state, slug, member, cfg)
            except OSError:
                logger.warning("check-ins of %r could not be turned off", slug, exc_info=True)
    return rec


async def _owner_write(
    request: web.Request,
    operation: str,
    member: Any,
    fn: Any,
    *,
    extra: Any = None,
    turned_on: list[str] | None = None,
) -> web.Response:
    who = await _owner_member(request, operation, member, write=True)
    if isinstance(who, web.Response):
        return who
    slug, member, cfg = who
    from kiro_crew.dashboard.handlers.member_self_apply import undo_keeps_readings

    try:
        with undo_keeps_readings(request):
            rec = await locked_goal_write(
                request.app.get("state"), slug, member, cfg, fn, turned_on=turned_on
            )
    except member_goals.GoalError as exc:
        return _goal_refusal(exc)
    except member_goals.GoalsUnreadable:
        return _unreadable()
    except OSError:
        logger.warning("goal write failed for %r", slug, exc_info=True)
        return _deny(500, "goals_write_failed", "could not save the goal")
    except ScheduleFailed:
        return _deny(503, "schedule_failed", "the check-in could not be scheduled")
    more = extra() if callable(extra) else {}
    return web.json_response(
        {"ok": True, "slug": slug, "member": member, **more, **(await _view(request, slug, rec))}
    )


async def api_member_goals_long_term(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/goals/long-term — ``{member, long_term, goal_id?, expected?}``.

    ``long_term`` is one goal's text. Without ``goal_id`` it is added as a new
    goal (``expected`` may then only be ``""``: "no goal yet"); with one it
    replaces that goal's text, an empty text removing it. The answer names the
    goal written as ``goal_id``, and what the cleaning took out of the text as
    ``dropped_characters`` (:func:`_dropped_characters`).
    """
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    if "long_term" not in body:
        return _deny(400, "missing_long_term", "long_term is required")
    expected = body.get("expected")
    if expected is not None and not isinstance(expected, str):
        return _deny(400, "invalid_expected", "expected must be the goal text shown")
    goal_id = body.get("goal_id")
    if goal_id is not None and not member_goals.is_goal_id(goal_id):
        return _deny(400, "invalid_goal_id", "goal_id must be one of the Bot's goal ids")
    if goal_id is None and expected not in (None, ""):
        return _deny(400, "invalid_expected", "a new goal replaces nothing; name a goal_id")
    # The goal card's Heartbeat checkbox, answered: stored with the goal.
    heartbeat_offer = body.get("heartbeat_offer")
    if heartbeat_offer is not None and heartbeat_offer not in member_goals.HEARTBEAT_OFFER_ANSWERS:
        return _deny(400, "invalid_heartbeat_offer", "heartbeat_offer is accepted or declined")

    from kiro_crew.dashboard.handlers.change_cards import REQ_CARD_RAW_RESTORE

    raw = request.get(REQ_CARD_RAW_RESTORE)
    restore_from = _raw_goal_text(raw, goal_id) if isinstance(raw, dict) else None
    saved: list[dict[str, Any]] = []

    def fn(slug: str, member: str) -> dict[str, Any]:
        change_cards_goal_guard.check(request, slug, member)
        result = member_goals.set_goal(
            slug,
            member,
            body["long_term"],
            by=member_goals.BY_USER,
            goal_id=goal_id,
            expected=expected,
            restore_from=restore_from,
            heartbeat_offer=heartbeat_offer,
        )
        change_cards_goal_guard.keep_left(request, member)
        saved.append({"slug": slug, "member": member, **result})
        return result["record"]

    resp = await _owner_write(
        request,
        "members.goals.write",
        body.get("member"),
        fn,
        extra=lambda: (
            {"goal_id": saved[0]["goal_id"], **_dropped_characters([body["long_term"]])}
            if saved
            else {}
        ),
    )
    # A new goal or a real change to one (not an Undo putting an old one back,
    # not a small edit) sends the crewmate its goal-setup nudge: understand it,
    # propose milestones, offer the check-ins (:mod:`kiro_crew.dashboard.goal_setup`).
    if saved and resp.status == 200 and not isinstance(raw, dict):
        from kiro_crew.dashboard import goal_setup

        s = saved[0]
        if goal_setup.changed_enough(s["before"], s["after"]):
            goal_setup.schedule_nudge(
                request.app.get("state"), s["slug"], s["member"], s["goal_id"]
            )
    return resp


def _raw_goal_text(raw: dict[str, Any], goal_id: Any) -> str | None:
    """A card Undo's raw pre-change text for *goal_id*, from its private snapshot."""
    for g in raw.get("goals") or []:
        if isinstance(g, dict) and g.get("id") == goal_id and isinstance(g.get("text"), str):
            return g["text"]
    return None


async def api_member_goals_goal_delete(request: web.Request) -> web.Response:
    """DELETE /api/members/{slug}/goals/items/{goal_id}?member=<name>.

    The Goals tab's remove: kept for one Undo (:func:`api_member_goals_goal_restore`).
    """
    goal_id = request.match_info["goal_id"]
    removed: list[tuple[str, str]] = []

    def fn(slug: str, member: str) -> dict[str, Any]:
        rec = member_goals.remove_goal(slug, member, goal_id)["record"]
        removed.append((slug, member))
        return rec

    resp = await _owner_write(request, "members.goals.write", request.query.get("member", ""), fn)
    # The crewmate hears about the removal, so it can stop that work and tidy
    # milestones that served only that goal (:mod:`kiro_crew.dashboard.goal_setup`).
    if removed and resp.status == 200:
        from kiro_crew.dashboard import goal_setup

        goal_setup.schedule_removed_nudge(request.app.get("state"), *removed[0], goal_id)
    return resp


async def api_member_goals_goal_restore(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/goals/items/{goal_id}/restore — ``{member}``."""
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    goal_id = request.match_info["goal_id"]

    turned_on: list[str] = []

    def fn(slug: str, member: str) -> dict[str, Any]:
        result = member_goals.restore_goal(slug, member, goal_id)
        turned_on.extend(result["check_ins"])
        return result["record"]

    return await _owner_write(
        request, "members.goals.write", body.get("member"), fn, turned_on=turned_on
    )


async def api_member_goals_key_results(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/goals/key-results — ``{member, items, expected?}``.

    The answer names what the cleaning took out of the items' text as
    ``dropped_characters`` (:func:`_dropped_characters`).
    """
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    if "items" not in body:
        return _deny(400, "missing_items", "items is required")
    expected = body.get("expected")
    if expected is not None and not isinstance(expected, list):
        return _deny(400, "invalid_expected", "expected must be the key results shown")

    restore = body.get("restore")
    if restore is not None and not isinstance(restore, list):
        return _deny(400, "invalid_restore", "restore must be the key results to put back")
    expected_ids = body.get("expected_ids")
    if expected_ids is not None and not (
        isinstance(expected_ids, list) and all(isinstance(i, str) for i in expected_ids)
    ):
        return _deny(400, "invalid_expected", "expected_ids must be the key result ids shown")
    expected_links = body.get("expected_links")
    if expected_links is not None and not (
        isinstance(expected_links, dict)
        and all(
            isinstance(v, list) and all(isinstance(g, str) for g in v)
            for v in expected_links.values()
        )
    ):
        return _deny(400, "invalid_expected", "expected_links must map key result ids to goals")

    from kiro_crew.dashboard.handlers.change_cards import REQ_CARD_RAW_RESTORE

    raw = request.get(REQ_CARD_RAW_RESTORE)
    raw_records = raw.get("key_results_records") if isinstance(raw, dict) else None
    if not isinstance(raw_records, list):
        raw_records = None

    # The records this write replaced, read inside the same locked write: a
    # card's Apply keeps them for its Undo (REQ_CARD_PRE_WRITE).
    replaced: list[list[dict[str, Any]]] = []
    written: list[tuple[str, str]] = []

    def fn(slug: str, member: str) -> dict[str, Any]:
        change_cards_goal_guard.check(request, slug, member)
        if restore is not None:
            # A key-results card's Undo: what the card removed comes back from
            # the pre-change records; what it kept stays as it is now. An empty
            # list (the card added milestones to none) still goes this way, so
            # the locked id check refuses a set recreated since.
            return member_goals.restore_key_results(
                slug,
                member,
                restore,
                expected=expected,
                expected_ids=expected_ids,
                expected_links=expected_links,
                raw_records=raw_records,
            )["record"]
        result = member_goals.set_key_results(
            slug,
            member,
            body["items"],
            expected=expected,
            expected_ids=expected_ids,
            expected_links=expected_links,
        )
        change_cards_goal_guard.keep_left(request, member)
        replaced.append(result["before"])
        written.append((slug, member))
        return result["record"]

    items = body["items"] if isinstance(body["items"], list) else []
    resp = await _owner_write(
        request,
        "members.goals.write",
        body.get("member"),
        fn,
        extra=lambda: _dropped_characters(
            i.get(k) for i in items if isinstance(i, dict) for k in ("text", "target", "current")
        ),
    )
    if replaced and 200 <= resp.status < 300:
        from kiro_crew.dashboard.handlers.change_cards import (
            REQ_CARD_KEY_RESULTS_APPLY,
            REQ_CARD_PRE_WRITE,
        )

        request[REQ_CARD_PRE_WRITE] = replaced[0]
        # The user confirmed the crewmate's milestones on its card: always tell
        # the crewmate, so it carries on (offers the check-ins, or says what it
        # does next) instead of waiting for the user's next message.
        if request.get(REQ_CARD_KEY_RESULTS_APPLY) and written:
            from kiro_crew.dashboard import goal_setup

            goal_setup.schedule_milestones_nudge(request.app.get("state"), *written[0])
            from kiro_crew.dashboard.mate_user_actions import REQ_CARD_OWN_WAKE

            request[REQ_CARD_OWN_WAKE] = True
    return resp


async def api_member_goals_key_result_delete(request: web.Request) -> web.Response:
    """DELETE /api/members/{slug}/goals/key-results/{kr_id}?member=<name>.

    The Goals tab's remove: kept for one Undo (:func:`api_member_goals_key_result_restore`).
    """
    kr_id = request.match_info["kr_id"]

    def fn(slug: str, member: str) -> dict[str, Any]:
        return member_goals.remove_key_result(slug, member, kr_id)["record"]

    return await _owner_write(request, "members.goals.write", request.query.get("member", ""), fn)


async def api_member_goals_key_result_restore(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/goals/key-results/{kr_id}/restore — ``{member}``."""
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    kr_id = request.match_info["kr_id"]

    def fn(slug: str, member: str) -> dict[str, Any]:
        return member_goals.restore_key_result(slug, member, kr_id)["record"]

    return await _owner_write(request, "members.goals.write", body.get("member"), fn)


def _label(cfg: KiroCrewConfig, member: str) -> str:
    entry = cfg.agents.get(member)
    name = getattr(entry, "display_name", "") if entry is not None else ""
    return name.strip() if isinstance(name, str) and name.strip() else member


async def _sync_reminder(
    state: Any,
    slug: str,
    member: str,
    cfg: KiroCrewConfig,
    resume: Sequence[str] = (),
    hold: dict[str, str] | None = None,
) -> None:
    """Make the check-in schedules match the record as it is stored NOW.

    Called with :func:`_schedule_lock` held, and reads the record again rather
    than trusting the caller's copy, so the schedules always end up as the
    newest write left them. *resume* names the switches the write turned on, so
    a paused job of theirs runs again, and *hold* the jobs paused again
    (:func:`goal_reminder.sync_schedule`).
    """
    from kiro_crew.dashboard import goal_reminder

    crons = getattr(state, "crons", None)
    if crons is None:
        return
    rec = await asyncio.to_thread(member_goals.read_goals, slug, member)
    await goal_reminder.sync_schedule(
        crons, slug, _label(cfg, member), rec["schedules"], resume, hold
    )


async def _turn_off_gone(
    state: Any, slug: str, member: str, schedules: dict[str, Any], turned_on: Sequence[str]
) -> dict[str, Any]:
    """Turn off, in the record, each switch that is on with no job behind it.

    A check-in removed outside the Schedules tab leaves its switch on, and the
    next sync would create the job again unasked. A switch this save turned on
    (*turned_on*) has no job yet and is left for the sync. Returns the switches
    turned off, so the caller's rollback expects the record as it now is.
    """
    crons = getattr(state, "crons", None)
    if crons is None:
        return {}
    from kiro_crew.dashboard import goal_reminder

    live = await goal_reminder.live_cadences(crons, slug)
    # An unreadable store loads as no jobs; refuse rather than clear every switch.
    crons.raise_if_store_unreadable()
    gone = {
        c: False
        for c in member_goals.CADENCES
        if schedules.get(c) and c not in live and c not in turned_on
    }
    if gone:
        await asyncio.to_thread(member_goals.set_schedules, slug, member, gone)
    return gone


async def _expected_as_shown(
    state: Any, slug: str, schedules: dict[str, Any], expected: Any
) -> Any:
    """*expected* compared with each paused switch as it is shown, not as stored.

    The tab and a card show a switch whose job is paused as off (:func:`_view`),
    while the record keeps it on so the job stays. For such a switch an expected
    off is read as the record's on, and an expected on (shown before the pause)
    as off, so a save planned before the pause is refused.
    """
    crons = getattr(state, "crons", None)
    if crons is None or not isinstance(expected, dict):
        return expected
    from kiro_crew.dashboard import goal_reminder

    jobs = [
        (goal_reminder.cadence_of(j), j.enabled)
        for j in await goal_reminder.reminder_jobs(crons, slug)
    ]
    # An unreadable store lists no jobs; that is not every check-in running.
    crons.raise_if_store_unreadable()
    paused = {c for c, _ in jobs if c} - {c for c, on in jobs if c and on}
    shown = {
        c: not expected[c]
        for c in paused
        if isinstance(expected.get(c), bool) and schedules.get(c) is True
    }
    return {**expected, **shown}


async def _holds_listed(state: Any, slug: str, hold: dict[str, str]) -> bool:
    """Whether each job *hold* names is still listed under its cadence."""
    from kiro_crew.dashboard import goal_reminder

    crons = getattr(state, "crons", None)
    jobs = [] if crons is None else await goal_reminder.reminder_jobs(crons, slug)
    listed = {(goal_reminder.cadence_of(j), j.id) for j in jobs}
    return set(hold.items()) <= listed


async def _sync_or_turn_off(
    state: Any,
    slug: str,
    member: str,
    cfg: KiroCrewConfig,
    rec: dict[str, Any],
    turned_on: list[str],
    hold: dict[str, str] | None = None,
) -> bool:
    """Sync the schedules; True (the caller answers 503) once the switches
    *turned_on* are off again because they could not be scheduled.

    Called with :func:`_schedule_lock` held, right after the write that turned
    them on stored *rec*, so no switch shows a check-in nothing will send.
    """
    try:
        gone = await _turn_off_gone(state, slug, member, rec["schedules"], turned_on)
        rec = {**rec, "schedules": {**rec["schedules"], **gone}}
        await _sync_reminder(state, slug, member, cfg, turned_on, hold)
    except Exception:
        logger.warning("goal check-in schedule failed for %r", slug, exc_info=True)
        if turned_on:
            try:
                await asyncio.to_thread(
                    member_goals.set_schedules,
                    slug,
                    member,
                    dict.fromkeys(turned_on, False),
                    expected=rec["schedules"],
                )
            except member_goals.GoalError as exc:
                if exc.code != "changed_meanwhile":
                    raise
                # A later schedule write owns these switches now.
        return True
    return False


async def api_member_goals_schedules(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/goals/schedules — the check-in switches and their timing.

    Body: ``{member, daily?, weekly?, monthly?, heartbeat?, time?, timezone?,
    weekday?, month_day?, interval?, active_from?, active_to?}`` (the last two are
    the heartbeat's active hours). Turning a switch on needs a goal (409 ``no_goal``).
    The record is written first, then the schedules are made to match it; when
    they cannot be written the switches turned on by this request are turned back
    off and the answer is 503, so no switch shows a check-in nothing will send.
    """
    from kiro_crew.cron_service.schedule import is_valid_timezone

    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    changes = {k: v for k, v in body.items() if k not in ("member", "expected", "hold")}
    expected = body.get("expected")
    # A check-ins card's Undo of a resume: each cadence's job, by id, to pause again.
    hold = body.get("hold") or {}
    if not isinstance(hold, dict) or not all(
        c in member_goals.CADENCES and isinstance(i, str) for c, i in hold.items()
    ):
        return _deny(400, "invalid_hold", "hold maps check-in switches to job ids")
    tz = changes.get("timezone")
    if tz is not None and (not isinstance(tz, str) or (tz and not is_valid_timezone(tz))):
        return _deny(400, "invalid_timezone", "unknown timezone")
    who = await _owner_member(request, "members.goals.schedules", body.get("member"), write=True)
    if isinstance(who, web.Response):
        return who
    slug, member, cfg = who
    from kiro_crew.dashboard.handlers.change_cards import REQ_CARD_RAW_RESTORE

    # Armed only on a goal card's Undo steps: its Heartbeat-off step is done when
    # the user already turned the Heartbeat off, and the goal Undo goes on.
    held_is_done = isinstance(request.get(REQ_CARD_RAW_RESTORE), dict)
    state = request.app.get("state")
    async with _schedule_lock(slug):
        try:
            # First the record matches the jobs: the tab and a card show a switch
            # whose job was removed as off, so their ``expected`` reads it off.
            stored = await asyncio.to_thread(member_goals.read_goals, slug, member)
            await _turn_off_gone(state, slug, member, stored["schedules"], ())
            # A goal card's Undo compares with what its Apply wrote: a Heartbeat
            # paused since is still the one it turned on.
            if not held_is_done:
                expected = await _expected_as_shown(state, slug, stored["schedules"], expected)
            if hold and not await _holds_listed(state, slug, hold):
                return _deny(
                    409, "changed_meanwhile", "the check-in changed since this was applied"
                )
        except member_goals.GoalsUnreadable:
            return _unreadable()
        except (OSError, ValueError):
            logger.warning("check-in jobs of %r could not be read", slug, exc_info=True)
            return _deny(503, "schedule_failed", "the check-in could not be scheduled")
        try:
            rec = await asyncio.to_thread(
                functools.partial(
                    member_goals.set_schedules,
                    slug,
                    member,
                    changes,
                    expected=expected,
                    held_is_done=held_is_done,
                )
            )
        except member_goals.GoalError as exc:
            return _goal_refusal(exc)
        except member_goals.GoalsUnreadable:
            return _unreadable()
        turned_on = [c for c in member_goals.CADENCES if changes.get(c) is True]
        if await _sync_or_turn_off(state, slug, member, cfg, rec, turned_on, hold):
            return _deny(503, "schedule_failed", "the check-in could not be scheduled")
    return web.json_response(
        {"ok": True, "slug": slug, "member": member, **(await _view(request, slug, rec))}
    )


# ── agent half ──


async def _agent_member(
    request: web.Request, operation: str
) -> tuple[str, str, str] | web.Response:
    """``(session_key, slug, member)`` of the calling crewmate, or the refusal."""
    from kiro_crew.dashboard.handlers.guide import _audit, _refusal, _resolve_agent_caller
    from kiro_crew.dashboard.handlers.member_self import _caller_member

    try:
        slot_key, sk = await _resolve_agent_caller(request, operation)
    except GuideError as exc:
        return _refusal(exc)
    who = _caller_member(request, slot_key)
    if who is None:
        _audit(sk, operation, "denied", "not a Bot thread")
        return _deny(403, "not_a_crewmate", "only a Bot, in its own chat, has goals")
    member = who[0]

    def _resolve() -> str | None:
        slug = members_mod.member_slug(member)
        binding = members_mod.read_dm_binding(slug)
        # The thread this turn runs in must be the one the member's binding
        # names: a member deleted and created again under the same name has a
        # new binding, and this turn's goals are not its.
        if not binding or binding.get("member") != member or binding.get("slot_key") != slot_key:
            return None
        return slug

    try:
        slug = await asyncio.to_thread(_resolve)
    except (members_mod.MemberSlugError, OSError):
        slug = None
    if slug is None:
        _audit(sk, operation, "denied", "thread binding mismatch")
        return _deny(403, "not_a_crewmate", "this chat is not the Bot's own thread")
    return sk, slug, member


async def _agent_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


async def api_member_self_goals_read(request: web.Request) -> web.Response:
    """POST /api/member/self/goals/read — the calling crewmate's own goal record."""
    from kiro_crew.dashboard.handlers.guide import _audit

    who = await _agent_member(request, OP_GOAL_READ)
    if isinstance(who, web.Response):
        return who
    sk, slug, member = who
    try:
        view = await asyncio.to_thread(_read_public_view, slug, member)
    except member_goals.GoalsUnreadable:
        return _unreadable()
    _audit(sk, OP_GOAL_READ, "ok", "")
    return web.json_response({"ok": True, **view})


async def api_member_self_key_result(request: web.Request) -> web.Response:
    """POST /api/member/self/goals/key-result — ``{id, current}``: a new reading, no card."""
    from kiro_crew.dashboard.handlers.guide import _audit

    who = await _agent_member(request, OP_GOAL_WRITE)
    if isinstance(who, web.Response):
        return who
    sk, slug, member = who
    body = await _agent_body(request)
    try:
        result = await asyncio.to_thread(
            member_goals.record_key_result, slug, member, body.get("id"), body.get("current")
        )
    except member_goals.GoalError as exc:
        _audit(sk, OP_GOAL_WRITE, "denied", exc.code)
        return _goal_refusal(exc)
    except member_goals.GoalsUnreadable:
        return _unreadable()
    _audit(sk, OP_GOAL_WRITE, "ok", "key_result")
    # The key result as saved, without its reading history: a Bot records a reading on
    # every check, so the history would grow each reply. goal_read carries it.
    item = {k: v for k, v in result["item"].items() if k != "readings"}
    return web.json_response({"ok": True, "item": item})


async def _notify_report(request: web.Request, member: str, label: str, saved: dict) -> None:
    """One bell notification linking the saved report. Best effort."""
    from kiro_crew.notifications.bus import NotificationPayload

    state = request.app.get("state")
    bus = getattr(state, "notification_bus", None)
    if bus is None:
        return
    try:
        bus.push(
            NotificationPayload(
                source="system",
                channel="system.agent",
                kind="agent",
                title=f"{label}: {saved['title']}"[:200],
                body=f"New report filed under {saved['folder']}",
                url=saved["url"],
                group_key=f"goal-report:{member}"[:200],
            )
        )
    except Exception:
        logger.warning("goal report notification failed for %r", member, exc_info=True)


async def api_member_self_goal_report(request: web.Request) -> web.Response:
    """POST /api/member/self/goals/report — ``{kind, title, markdown | html}``.

    The report is Markdown or a whole self-contained HTML page, one of the two.
    Saves a weekly report or monthly review as an artifact under
    ``Crewmates/<name>/Reports``, remembers it on the goal record, and sends one
    notification linking it. The answer carries the link for the crewmate's one
    line in the thread; the report's text never goes into the chat.
    """
    from kiro_crew.dashboard import goal_reminder
    from kiro_crew.dashboard.handlers.guide import _audit

    who = await _agent_member(request, OP_GOAL_WRITE)
    if isinstance(who, web.Response):
        return who
    sk, slug, member = who
    body = await _agent_body(request)
    kind, title = str(body.get("kind") or ""), body.get("title")
    markdown, html = body.get("markdown", ""), body.get("html", "")
    title_max = member_goals.REPORT_TITLE_MAX_CHARS
    if not isinstance(title, str) or not title.strip() or len(title) > title_max:
        return _deny(
            400, "invalid_title", f"the report needs a title of up to {title_max} characters"
        )
    if not isinstance(markdown, str) or len(markdown) > REPORT_MAX_CHARS:
        return _deny(400, "invalid_report", f"the report is text of up to {REPORT_MAX_CHARS} chars")
    if not isinstance(html, str):
        return _deny(400, "invalid_report", "the html report is one page of text")
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    label = _label(cfg, member)
    try:
        saved = await asyncio.to_thread(
            goal_reminder.save_report,
            slug,
            member,
            label,
            kind=kind,
            title=title.strip(),
            markdown=markdown,
            html=html,
            session_key=sk,
        )
    except member_goals.GoalError as exc:
        _audit(sk, OP_GOAL_WRITE, "denied", exc.code)
        return _goal_refusal(exc)
    except Exception:
        logger.warning("goal report save failed for %r", slug, exc_info=True)
        return _deny(500, "report_save_failed", "the report could not be saved")
    await _notify_report(request, member, label, saved)
    _audit(sk, OP_GOAL_WRITE, "ok", f"report:{kind}")
    return web.json_response({"ok": True, **saved})


async def api_member_self_notes(request: web.Request) -> web.Response:
    """POST /api/member/self/notes — ``{text}``: replace the crewmate's own notes.

    The notes are its briefing (``members/<slug>/briefing.md``), injected as its
    ``[CURRENT ASSIGNMENT]`` section. The conductor has no file tool, so this is
    how it keeps them; the same caller check as the goal tools applies.
    """
    from kiro_crew import member_notes
    from kiro_crew.dashboard import agent_folders
    from kiro_crew.dashboard.handlers.guide import _audit

    who = await _agent_member(request, OP_GOAL_WRITE)
    if isinstance(who, web.Response):
        return who
    sk, slug, _member = who
    if external_turn_active(request.app["state"], sk):
        # The notes ride every later prompt, so they are memory by another name.
        _audit(sk, OP_GOAL_WRITE, "denied", EXTERNAL_TURN_CODE)
        return _deny(403, EXTERNAL_TURN_CODE, EXTERNAL_TURN_ERROR)
    body = await _agent_body(request)
    try:
        written = await asyncio.to_thread(
            member_notes.write_member_notes, slug, body.get("text", "")
        )
    except member_notes.NotesError as exc:
        _audit(sk, OP_GOAL_WRITE, "denied", exc.code)
        status = 400 if exc.code in ("invalid_notes", "notes_too_long") else 500
        return _deny(status, exc.code, str(exc))
    _audit(sk, OP_GOAL_WRITE, "ok", "notes")
    # The agent catalog counts notes as the crewmate's own setup, which decides whether
    # a picker hides it as covered by its template, so every picker re-reads it.
    # Best-effort: the write LANDED, and a reconnect re-reads the catalog.
    try:
        await agent_folders.announce_briefing(request.app["state"], slug)
    except Exception:
        logger.debug("could not announce the notes write to the agent pickers", exc_info=True)
    return web.json_response({"ok": True, "chars": written})
