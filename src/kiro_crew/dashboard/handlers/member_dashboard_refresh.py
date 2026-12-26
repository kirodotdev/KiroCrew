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

from kiro_crew.dashboard import page_refresh, page_summaries
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.member_dashboard import (
    _dashboard_slot,
    _refuse_agent_caller,
    _resolve,
    _teammate_reader,
)
from kiro_crew.shared_crew.teammate_access import owner_rule_of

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
    slug: str,
    member: str,
    job_types: dict[str, str] | None = None,
    package: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Each refresh entry of the page in force, with its latest record's times.

    Only records already folded are read (``cold=False``): the bar never builds or
    waits for the ``custom`` fold, which the page's own read builds. While it is not
    built (after a gateway start, or too large to keep), each source has no age
    (``aged`` false), never "no data yet", and keeps its on/off state; the bar reads
    again when the page's data moves.

    The records are read from the slot the page itself reads (``_dashboard_slot``), so
    the bar and the page agree on what landed.

    *job_types* maps each refresh job's id to its type, so a script whose run failed
    before it ever landed a record (``custom.failures``, keyed by ``cron:<job id>``)
    still reads as failed rather than as "no data yet". ``None`` when there is no
    scheduler to ask: then no source is said to have lost its job. *package* is the
    page in force when the caller read it already, so the jobs it matched and the
    sources come from one read.
    """
    from kiro_crew.crew_log import projection
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    if package is None:
        package = _package(slug)
    entries = [e for e in (package or {}).get("refresh") or [] if isinstance(e, dict)]
    if not entries:
        return []
    labels = page_refresh.source_labels(package)
    latest: dict[str, Any] = {}
    failures: list[Any] = []
    aged = False
    slot = _dashboard_slot(member, slug)
    if slot:
        try:
            value = projection.read_slot_projection(slot, "custom", cold=False).value
            latest = dict((value or {}).get("latest") or {})
            failures = list((value or {}).get("failures") or [])
            aged = True
        except SlotFoldNotReady:
            pass  # not built: no age, and no "no data yet"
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
        job = next(
            (j for j, t in (job_types or {}).items() if t == entry["type"] and ":" not in j),
            None,
        )
        out.append(
            {
                # Bot text, scrubbed like the label (refused at save when it needs it).
                "type": _scrub(entry["type"]),
                "off": f"off:{entry['type']}" in (job_types or {}),
                # Its job, for the owner's link to it in Schedule.
                "job": job,
                # Its job was deleted in Schedule: nothing runs it until the page is
                # applied again, which makes it anew (off, for the owner's yes).
                "missing": job_types is not None and job is None,
                # Its file is gone or was edited after it was written: refused at
                # every run until the page is applied again.
                "changed": not page_refresh.script_intact(f"{path}:refresh"),
                # The label is the Bot's own text: scrubbed like any value it wrote.
                "label": _scrub(labels.get(entry["type"]) or entry["type"]),
                "every_min": entry["every_min"],
                # False while the records are not built: the bar shows no age.
                "aged": aged,
                "at": row.get("at") or None,
                "stale_after": row.get("stale_after") or None,
                "failed_at": row.get("failed_at") or None,
                "last_error": _scrub(str(row["last_error"])) if row.get("last_error") else None,
            }
        )
    return out


def _package(slug: str) -> dict[str, Any] | None:
    """The page in force's package, ``None`` for a template page. Blocking IO; a page
    that cannot be read raises :class:`RefreshStateUnreadable`."""
    try:
        return page_refresh.applied_package(slug)[1]
    except page_refresh.PageUnreadable as exc:
        logger.warning("dashboard refresh: %r's page in force cannot be read", slug)
        raise RefreshStateUnreadable(str(exc)) from None


async def _read_sources(request: web.Request, slug: str, member: str) -> list[dict[str, Any]]:
    """:func:`_sources` with the jobs listed, from ONE read of the page in force. A page
    with no refresh scripts has no bar, whatever the cron store says."""
    return await _sources_of(request, slug, member, await asyncio.to_thread(_package, slug))


async def _sources_of(
    request: web.Request, slug: str, member: str, package: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """:func:`_read_sources` over *package*, the page in force as the caller read it."""
    entries = [e for e in (package or {}).get("refresh") or [] if isinstance(e, dict)]
    if not entries:
        return []
    scripts = {str(e["type"]): str(e.get("script") or "") for e in entries}
    job_types = await _job_types(request, slug, scripts)
    return await asyncio.to_thread(_sources, slug, member, job_types, package)


async def _job_types(
    request: web.Request, slug: str, scripts: dict[str, str]
) -> dict[str, str] | None:
    """``{job id: type}`` for Bot *slug*'s refresh jobs, plus ``{"off:<type>": type}``
    for each one that is off; ``None`` with no scheduler. A listing that fails raises
    :class:`RefreshStateUnreadable`: read as empty, every off job would look on.
    *scripts* is ``{type: script}`` of the page in force, read once by the caller."""
    crons = getattr(request.app.get("state"), "crons", None)
    if crons is None:
        return None
    try:
        # The cache when the store is busy: the bar only shows, and a save in progress
        # must not make it flicker. The press reads strictly (`api_member_dashboard_refresh`).
        jobs = await page_refresh.refresh_jobs(crons, slug, strict=False)
        # A store that could not be read lists as empty and sets a latch: read here,
        # or every job that is off would look on.
        crons.raise_if_store_unreadable()
    except Exception as exc:
        raise RefreshStateUnreadable("the refresh jobs could not be listed") from exc
    # Only a job that runs the page's current script for its type is that source's: a
    # retired one a failed sync left (an older script under the same type) is refused
    # at every run, so it must not stand in for the source's job. Every job
    # ``refresh_jobs`` lists has a key that parses, so its type is the key's.
    wanted = {t: page_refresh.script_spec(slug, script) for t, script in scripts.items()}
    jobs = [j for j in jobs if wanted.get(page_refresh.job_type(j)) == getattr(j, "script", "")]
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
        # ONE read of the page in force: the rows, the summaries, their digests and
        # labels all describe the same version, whatever an apply does meanwhile.
        package = await asyncio.to_thread(_package, slug)
        sources = await _sources_of(request, slug, member, package)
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
    try:
        summaries, unreadable = await asyncio.to_thread(_summaries, slug, package), False
    except page_summaries.TurnedOnUnreadable:
        # Never shown as "off": the bar shows its read error where the summaries go,
        # and keeps the refresh rows and button, which need no summary's yes.
        summaries, unreadable = [], True
    return web.json_response(
        {
            "sources": sources,
            "wait_s": wait,
            "recording": recording,
            "paused": paused,
            # The page's summaries, each a row of the bar with its turn-on or turn-off,
            # and the most model calls an hour they make together once on.
            "summaries": summaries,
            "summaries_unreadable": unreadable,
            "summary_calls_an_hour": page_summaries.CALLS_PER_HOUR,
        }
    )


def _summaries(slug: str, package: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Each summary of *package*, the page in force as the caller read it, whether the owner turned it on, and the
    definition the yes is to (its sources and prompt, scrubbed), so the owner sees what
    they turn on. Blocking. ``refused``: today's policy refuses the definition, so it
    does not run whatever ``on`` (the owner's saved yes, which they can still take back)
    says."""
    from kiro_crew.artifact_store.dashboard_summaries import refused_by_policy

    summaries = [s for s in (package or {}).get("summaries") or [] if isinstance(s, dict)]
    on = page_summaries.turned_on(slug) if summaries else frozenset()
    labels = page_refresh.source_labels(package) if summaries else {}
    return [
        {
            "name": _scrub(s["name"]),
            "label": _scrub(labels.get(s["name"]) or s["name"]),
            # What the owner's yes is to: the definition shown, sent back with it.
            "digest": page_summaries.definition_digest(s),
            "on": page_summaries.definition_digest(s) in on,
            "refused": refused_by_policy(s),
            # By the labels the age line shows each source under.
            "from": [_scrub(labels.get(str(t)) or str(t)) for t in s.get("from") or []],
            "prompt": _scrub(str(s.get("prompt") or "")),
        }
        for s in summaries
    ]


def _summary_audit(request: web.Request, slug: str) -> Any:
    """The security-log write for a toggle, run by ``turn_on`` under its locks, off the
    loop: as the owner's, with the definition it is to. Critical, so a write that
    fails raises; ``turn_on`` refuses a turn-on on it and lets a turn-off through."""
    caller = str(request.get("user") or "unknown")

    def audit(summary: dict[str, Any], on: bool) -> None:
        from kiro_crew.sel import sel as _sel

        digest = page_summaries.definition_digest(summary)
        _sel().log_api_access(
            caller=caller,
            operation="members.dashboard_summary_on",
            outcome="allowed",
            source="dashboard",
            resources=f"{slug}:{_scrub(str(summary['name']))}:{digest}:{'on' if on else 'off'}",
            critical=True,
        )

    return audit


async def api_member_dashboard_summary_on(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/dashboard/summaries/on?member=<name> -- the owner's yes
    to one summary, ``{"digest"}``, or its withdrawal with ``"on": false``: the
    definition the bar showed, which the page in force must still hold (409
    ``summary_changed`` when it does not). The digest alone names it; a ``name`` the bar
    sends is its scrubbed display name and is not read.

    A turn-on is the ``members.dashboard_summary_on`` row of ``OWNER_RULES``, held here
    because the body decides it: standing consent to send the Bot's page data to a
    model with no one watching. A Shared Crew teammate may take a yes back, and an
    agent may do neither. The yes is to the definition (``page_summaries.definition_digest``): a changed
    prompt or source is off again until it is turned on."""
    agent = _refuse_agent_caller(
        request,
        "members.dashboard_summary_on",
        "only a person turns a summary on or off; it sends page data to a model",
    )
    if agent is not None:
        return agent
    resolved = await _resolve(request)
    if isinstance(resolved, web.Response):
        return resolved
    owner_denied = await require_owner_dashboard_request(request, "members.dashboard_summary_on")
    if owner_denied is not None:
        return owner_denied
    slug, _member = resolved
    try:
        body = await request.json()
    except Exception:
        body = None
    digest = body.get("digest") if isinstance(body, dict) else None
    on = body.get("on", True) if isinstance(body, dict) else True
    if not isinstance(digest, str) or not isinstance(on, bool):
        return web.json_response(
            {
                "error": "digest is required, and on is true or false",
                "code": "validation_error",
            },
            status=400,
        )
    rule = owner_rule_of(request)
    if on and rule is not None:
        owner_denied = await require_owner_dashboard_request(request, rule.action, host_only=True)
        if owner_denied is not None:
            return owner_denied
    from kiro_crew.dashboard_templates import instance as instance_store

    try:
        summary = await asyncio.to_thread(
            page_summaries.turn_on, slug, digest, on=on, audit=_summary_audit(request, slug)
        )
    except page_summaries.TurnOnNotAudited:
        # A standing grant to send page data is never given without its record.
        return web.json_response(
            {
                "error": "the security log could not record this turn-on; nothing was turned on",
                "code": "summary_not_audited",
            },
            status=500,
        )
    except page_summaries.TurnedOnUnreadable:
        # Left as it is for a person to repair: a toggle over it would drop every
        # other summary's yes.
        return web.json_response(
            {
                "error": "the list of turned-on summaries cannot be read; nothing was changed",
                "code": "summary_list_unreadable",
            },
            status=500,
        )
    except (instance_store.InstanceError, OSError):
        # The page lock was held past its wait (an apply in progress): nothing written.
        return web.json_response(
            {"error": "the page is being changed; try again", "code": "summary_busy"},
            status=503,
        )
    if summary is None:
        return web.json_response(
            {
                "error": "the page in force does not hold that summary as it was shown",
                "code": "summary_changed",
            },
            status=409,
        )
    # A pass at once: Turn off blanks the shown answer and Turn on runs, without waiting
    # for a Heartbeat or a refresh record.
    slot = await asyncio.to_thread(_dashboard_slot, _member, slug)
    if slot:
        page_summaries.schedule(request.app.get("state"), slug, _member, slot)
    return web.json_response({"ok": True})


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
    # The host owner alone, as the bar offers it: a press runs scripts on the owner's
    # host, so a Shared Crew teammate, who reads the bar, is refused.
    owner_denied = await require_owner_dashboard_request(
        request, "members.dashboard_refresh", host_only=True
    )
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
    state = request.app.get("state")
    crons = getattr(state, "crons", None)
    presses = _presses(request)
    now = time.monotonic()
    # Only a press inside its window matters: an older one goes, so the table holds at
    # most the Bots pressed in the last PRESS_FLOOR_S.
    for done in [k for k, at in presses.items() if now - at >= PRESS_FLOOR_S]:
        del presses[done]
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
    from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable

    try:
        # The one strict read of the press: a busy or unreadable store starts nothing
        # from a stale cache, says which, and the press is not spent.
        refusals: list[str] = []
        started = await page_refresh.run_page_refresh(
            crons, slug, member, store_raises=True, refusals=refusals
        )
    except CronStoreBusy:
        presses.pop(slug, None)
        return web.json_response(
            {
                "error": "the schedule is busy saving; press Refresh again in a moment",
                "code": "refresh_store_busy",
                "wait_s": 0,
            },
            status=503,
        )
    except CronStoreUnreadable:
        presses.pop(slug, None)
        return web.json_response(
            {"error": _UNREADABLE_ERROR, "code": "refresh_state_unreadable"}, status=503
        )
    if not started:
        # Nothing ran (every script paused, refused, or a run already in flight): the
        # press is not spent, and the person is told why the data did not move.
        presses.pop(slug, None)
        try:
            # The read the state route answers with: an unreadable page or records
            # fail here too, so the press and the bar name one cause.
            await _read_sources(request, slug, member)
        except Exception:
            return web.json_response(
                {"error": _UNREADABLE_ERROR, "code": "refresh_state_unreadable"}, status=503
            )
        # A refusal that is not "off" is said in the gates' own words, each once: "off
        # or already running" would point the owner at a step that changes nothing. It
        # wins over a held start: the owner can act on it.
        reasons = list(
            dict.fromkeys(
                r.removeprefix("Error: ")
                for r in refusals
                if r not in (page_refresh.OFF_ERROR, page_refresh.NOT_STARTED_UNKNOWN)
            )
        )
        if not reasons and page_refresh.NOT_STARTED_UNKNOWN in refusals:
            # A script that is on and idle did not start, for no reason a gate gave (a
            # restart holds new claims, or its check failed): not "off or running", and
            # the press is not spent. The bar says its run could not start; try again.
            return web.json_response(
                {
                    "error": "a refresh script could not start right now; try again",
                    "code": "refresh_start_failed",
                    "wait_s": 0,
                },
                status=503,
            )
        if reasons:
            return web.json_response(
                {
                    "error": " ".join(reasons),
                    "code": "refresh_refused",
                    "reasons": reasons,
                    "wait_s": 0,
                },
                status=409,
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
        sources = await _read_sources(request, slug, member)
    except RefreshStateUnreadable:
        # The scripts started; only the state read after them failed.
        return web.json_response(
            {
                "error": _UNREADABLE_ERROR,
                "code": "refresh_state_unreadable",
                "started": started,
                # What is left of the window, as on success: the bar waits that long.
                "wait_s": _wait_s(presses, slug, time.monotonic()),
            },
            status=503,
        )
    return web.json_response(
        {
            "ok": True,
            "started": started,
            "sources": sources,
            # What is left of the window now, after the state read the answer waited on.
            "wait_s": _wait_s(presses, slug, time.monotonic()),
            # The bar replaces its state read with this answer: the same fields, as
            # the checks above found them, so its held lines read true until it re-reads.
            "recording": True,
            "paused": False,
        }
    )
