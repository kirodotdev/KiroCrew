"""The Dashboard tab's Refresh button: run a Bot page's refresh scripts now, once.

``GET /api/members/{slug}/dashboard/refresh?member=<name>`` answers what the button
shows: each refresh script of the page in force, with when its data last landed
(``custom.latest.<type>.at``), when it goes stale and whether its last run failed,
plus ``wait_s``, how long until the button may be pressed again.

``POST`` (the person's press, owner only) starts each of the page's refresh jobs
(``page_refresh.run_page_refresh``) with no model turn. Presses are held to one per
:data:`PRESS_FLOOR_S` per page: a press inside that window answers 429 with the
seconds left and starts nothing. A press that starts no job (each one paused or
already running) answers 409 ``refresh_not_started`` and does not spend the window.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import page_refresh
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.member_dashboard import (
    _dashboard_slot,
    _refuse_agent_caller,
    _resolve,
    _teammate_reader,
)

logger = logging.getLogger(__name__)

#: The shortest gap between two presses of one page's Refresh button.
PRESS_FLOOR_S: Final[float] = 30.0

#: The attribute on the gateway state that holds when each page's button was last
#: pressed, by slug. On the state, not a module global, so it is the running
#: gateway's own and a test's state starts empty.
_PRESSES_ATTR: Final[str] = "dashboard_refresh_presses"


def _presses(request: web.Request) -> dict[str, float]:
    state = request.app.get("state")
    table = getattr(state, _PRESSES_ATTR, None)
    if not isinstance(table, dict):
        table = {}
        if state is not None:
            setattr(state, _PRESSES_ATTR, table)
    return table


def _wait_s(presses: dict[str, float], slug: str, now: float) -> int:
    last = presses.get(slug)
    if last is None:
        return 0
    return max(0, int(PRESS_FLOOR_S - (now - last) + 0.999))


def _scrub(text: str) -> str:
    """*text* with credentials and exfiltration URLs masked, by the active platform's
    redactor, the one the page itself uses, so the bar shows nothing the page masks."""
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.security import redact_exfiltration_urls

    return redact_via_context(redact_exfiltration_urls(text)[0])


class RefreshStateUnreadable(RuntimeError):
    """The page in force, its records or its jobs could not be read: the answer would
    be a guess, so the route says so instead of answering "no scripts" or "no data"."""


#: The routes' answer when :class:`RefreshStateUnreadable` is raised: the bar shows its
#: read-failed notice instead of hiding itself or showing made-up states.
_UNREADABLE_ERROR = "the Dashboard refresh state could not be read; try again in a moment"


def _sources(
    slug: str, member: str, job_types: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Each refresh entry of the page in force, with its latest record's times.

    The records are read from the slot the page itself reads (``_dashboard_slot``), so
    the bar and the page agree on what landed.

    *job_types* maps each refresh job's id to its type, so a script whose run failed
    before it ever landed a record (``custom.failures``, keyed by ``cron:<job id>``)
    still reads as failed rather than as "no data yet".
    """
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    try:
        _version, package = page_refresh.applied_package(slug)
    except page_refresh.PageUnreadable as exc:
        logger.warning("dashboard refresh: %r's page in force cannot be read", slug)
        raise RefreshStateUnreadable(str(exc)) from None
    entries = [e for e in (package or {}).get("refresh") or [] if isinstance(e, dict)]
    if not entries:
        return []
    labels = page_refresh.source_labels(package)
    latest: dict[str, Any] = {}
    failures: list[Any] = []
    slot = _dashboard_slot(member, slug)
    if slot:
        try:
            value = projection.read_slot_projection(slot, "custom", cold=False).value
            latest = dict((value or {}).get("latest") or {})
            failures = list((value or {}).get("failures") or [])
        except SlotFoldNotReady:
            # Not warm yet (a gateway start): fold it in the background, so the next
            # read -- the bar polls -- has the ages.
            slot_prime.schedule(slot, "custom")
        except Exception as exc:
            logger.warning(
                "dashboard refresh: %r's custom fold is not readable", slug, exc_info=True
            )
            raise RefreshStateUnreadable("the records could not be read") from exc
    failed_by_type: dict[str, dict[str, Any]] = {}
    for failure in failures:
        writer = str(failure.get("writer") or "") if isinstance(failure, dict) else ""
        type_name = (job_types or {}).get(writer.removeprefix("cron:"))
        if type_name and type_name not in failed_by_type:
            failed_by_type[type_name] = failure  # newest first
    out = []
    for entry in entries:
        row = dict(latest.get(entry["type"]) or {})
        writer = str(row.get("writer") or "").removeprefix("cron:")
        if job_types is not None and writer and job_types.get(writer) != entry["type"]:
            # Written by a retired job (an older script) or by another source's job:
            # its data stands, but its failure is not this source's script's.
            row.pop("failed_at", None)
            row.pop("last_error", None)
        failure = failed_by_type.get(entry["type"])
        # Only a later record from the failing job itself clears its failure: another
        # writer's record of the same type gives the data its age, not the job's health.
        same_writer = failure is not None and str(row.get("writer") or "") == str(
            failure.get("writer") or ""
        )
        if (
            failure
            and not row.get("failed_at")
            and (not same_writer or str(failure.get("at") or "") > str(row.get("at") or ""))
        ):
            row["failed_at"] = failure.get("at")
            row["last_error"] = failure.get("error")
        path = page_refresh.script_path(slug, str(entry.get("script") or ""))
        out.append(
            {
                # Bot text, scrubbed like the label (refused at save when it needs it).
                "type": _scrub(entry["type"]),
                "off": f"off:{entry['type']}" in (job_types or {}),
                # Its job, for the owner's link to it in Schedule.
                "job": next(
                    (
                        j
                        for j, t in (job_types or {}).items()
                        if t == entry["type"] and ":" not in j
                    ),
                    None,
                ),
                # Its file is gone or was edited after it was written: refused at
                # every run until the page is applied again.
                "changed": not page_refresh.script_intact(f"{path}:refresh"),
                # The label is the Bot's own text: scrubbed like any value it wrote.
                "label": _scrub(labels.get(entry["type"]) or entry["type"]),
                "every_min": entry["every_min"],
                "at": row.get("at") or None,
                "stale_after": row.get("stale_after") or None,
                "failed_at": row.get("failed_at") or None,
                "last_error": _scrub(str(row["last_error"])) if row.get("last_error") else None,
            }
        )
    return out


async def _job_types(request: web.Request, slug: str) -> dict[str, str]:
    """``{job id: type}`` for Bot *slug*'s refresh jobs, plus ``{"off:<type>": type}``
    for each one that is off; ``{}`` with no scheduler. A listing that fails raises
    :class:`RefreshStateUnreadable`: read as empty, every off job would look on."""
    crons = getattr(request.app.get("state"), "crons", None)
    if crons is None:
        return {}
    try:
        jobs = await page_refresh.refresh_jobs(crons, slug)
        # A store that could not be read lists as empty and sets a latch: read here,
        # or every job that is off would look on.
        crons.raise_if_store_unreadable()
    except Exception as exc:
        raise RefreshStateUnreadable("the refresh jobs could not be listed") from exc
    # Every job ``refresh_jobs`` lists has a key that parses, so its type is the key's.
    types = {j.id: page_refresh.job_type(j) for j in jobs}
    off = {types[j.id] for j in jobs if getattr(j, "enabled", True) is False}
    out = dict(types)
    # The types whose job is off (new or changed, waiting for the owner, or paused),
    # under a key no job id can take.
    out.update({f"off:{t}": t for t in off})
    return out


async def api_member_dashboard_refresh_read(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/dashboard/refresh?member=<name> -- the button's state."""
    resolved = await _resolve(request)
    if isinstance(resolved, web.Response):
        return resolved
    slug, member = resolved
    # Crew-log data (record times, a script's error text): the owner, or a relay
    # teammate who already reads this Bot's page, as the page read gates it.
    if not await _teammate_reader(request, slug, "members.dashboard_refresh.read"):
        owner_denied = await require_owner_dashboard_request(
            request, "members.dashboard_refresh.read"
        )
        if owner_denied is not None:
            return owner_denied
    try:
        sources = await asyncio.to_thread(_sources, slug, member, await _job_types(request, slug))
    except RefreshStateUnreadable:
        return web.json_response(
            {"error": _UNREADABLE_ERROR, "code": "refresh_state_unreadable"}, status=503
        )
    wait = _wait_s(_presses(request), slug, time.monotonic())
    # False while a refresh has nowhere to record (the Crew Dashboard or the crew log
    # is off): every run is skipped then, and the bar says so instead of an error.
    recording = not await asyncio.to_thread(page_refresh.recording_off)
    # True while the Bot is paused: its own schedule skips every run, so a press could
    # start nothing either.
    paused = await page_refresh.bot_paused(slug)
    return web.json_response(
        {"sources": sources, "wait_s": wait, "recording": recording, "paused": paused}
    )


async def api_member_dashboard_refresh(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/dashboard/refresh?member=<name> -- the person's press."""
    agent = _refuse_agent_caller(
        request,
        "members.dashboard_refresh",
        "only the person presses Refresh; your own refresh scripts run on their schedule",
    )
    if agent is not None:
        return agent
    resolved = await _resolve(request)
    if isinstance(resolved, web.Response):
        return resolved
    owner_denied = await require_owner_dashboard_request(request, "members.dashboard_refresh")
    if owner_denied is not None:
        return owner_denied
    slug, member = resolved
    off = await asyncio.to_thread(page_refresh.recording_off)
    if off:
        # A run would be skipped, so the press starts nothing and spends nothing.
        return web.json_response(
            {
                "error": f"{off} is off, so a refresh has nowhere to record",
                "code": "refresh_not_recording",
                "wait_s": 0,
            },
            status=409,
        )
    if await page_refresh.bot_paused(slug):
        # Its schedule skips every run while paused: a press would claim a start that
        # never runs. Refused, and the press is not spent.
        return web.json_response(
            {
                "error": "this Bot is paused, so its refresh scripts do not run",
                "code": "refresh_bot_paused",
                "wait_s": 0,
            },
            status=409,
        )
    presses = _presses(request)
    now = time.monotonic()
    wait = _wait_s(presses, slug, now)
    if wait:
        return web.json_response(
            {
                "error": f"Refresh was pressed moments ago; try again in {wait}s",
                "code": "refresh_too_soon",
                "wait_s": wait,
            },
            status=429,
        )
    presses[slug] = now
    state = request.app.get("state")
    started = await page_refresh.run_page_refresh(getattr(state, "crons", None), slug, member)
    if not started:
        # Nothing ran (every script paused, or a run already in flight): the press is
        # not spent, and the person is told why the data did not move.
        presses.pop(slug, None)
        # A store that cannot be read lists as empty and starts nothing: that is a
        # failed read, not "each one is off".
        unreadable_check = getattr(getattr(state, "crons", None), "raise_if_store_unreadable", None)
        try:
            if unreadable_check is not None:
                unreadable_check()
        except Exception:
            return web.json_response(
                {"error": _UNREADABLE_ERROR, "code": "refresh_state_unreadable"}, status=503
            )
        return web.json_response(
            {
                "error": (
                    "no refresh script could start: each one is off (a new or changed "
                    "script waits for you to turn it on on the Schedule page) or already "
                    "running"
                ),
                "code": "refresh_not_started",
                "wait_s": 0,
            },
            status=409,
        )
    try:
        sources = await asyncio.to_thread(_sources, slug, member, await _job_types(request, slug))
    except RefreshStateUnreadable:
        # The scripts started; only the state read after them failed.
        return web.json_response(
            {"error": _UNREADABLE_ERROR, "code": "refresh_state_unreadable", "started": started},
            status=503,
        )
    return web.json_response(
        {"ok": True, "started": started, "sources": sources, "wait_s": int(PRESS_FLOOR_S)}
    )
