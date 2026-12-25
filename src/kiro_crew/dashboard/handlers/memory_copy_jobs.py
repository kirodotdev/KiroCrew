"""Copy jobs into a bot's memory (``memory_copy_job``): start and undo.

Every route is the owner's: the dashboard socket's owner, never the internal
secret. A job lives in its TARGET store, so every route names that store, and
the job names its source. No route copies or forgets anything: the gateway's
scheduler (``dashboard.memory_copy_scheduler``) does, in small steps, with no
page open. A route records the person's decision in one guarded write, wakes
the scheduler, and returns the job as committed. Every view's ``actions`` come
from :func:`memory_copy_scheduler.live_check` at read time, so a page is only
offered what these routes would accept now; a refusal returns the job's view
so its row re-renders.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from aiohttp import web

from kiro_crew import memory_copy_job as jobs
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard import memory_copy_scheduler as scheduler
from kiro_crew.dashboard import memory_send_notice

from ._shared import (
    _admin_store,
    _audit,
    read_bounded_json,
    require_owner_dashboard_request,
    vector_memory_for_store,
)
from .memory_member import _error, _private_tier, _seed_items, copy_unavailable

_JOB_ID = re.compile(r"[0-9a-f]{32}")
#: Most stores one outgoing-list reply opens; the client follows ``cursor`` for the rest.
_OUTGOING_PAGE = 50
#: A client-made id for one press of Copy, so the same press sent twice is one job.
_ACTION_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
#: A store's copy epoch as a view carries it: ``''`` before the first copy.
_EPOCH = re.compile(r"[0-9a-f]{32}|")
#: A record's revision as ``memory_edit`` fingerprints it.
_REVISION = re.compile(r"[0-9a-f]{64}")
#: Request attribute set only by the change-card hook on an admitted ``memory.send``
#: Send step (``card_id``, ``to``, ``sender``); never read from the body.
REQ_CARD_MEMORY_SEND = "card_memory_send"
#: Request attribute set only by the change-card hook on an admitted ``memory.send``
#: Undo step: the card names the job, and the job's own run and epoch decide.
REQ_CARD_MEMORY_SEND_UNDO = "card_memory_send_undo"


def _refused(exc: jobs.CopyJobError, store: str | None = None) -> web.Response:
    # One dict literal with its ``code``: a field this refusal does not carry is null.
    return web.json_response(
        {
            "error": str(exc),
            "code": exc.code,
            "job": exc.job,
            "epoch": exc.epoch,
            "store": store,
        },
        status=exc.status,
    )


def _reply(store: str, job: dict) -> web.Response:
    stale = bool(job.pop("stale", False))
    return web.Response(
        # ``job_id`` and ``run`` again at the top: a change card's step evidence
        # reads only top-level fields, and its Undo is this job's own.
        text=json.dumps(
            {
                "store": store,
                "job": job,
                "stale": stale,
                "epoch": job["store_epoch"],
                "job_id": job["job_id"],
                "run": job["run"],
            }
        ),
        content_type="application/json",
    )


def _check(target: str) -> jobs.Check:
    return scheduler.live_check(target)


async def _target(
    request: web.Request, body: dict, action: str
) -> tuple[tuple[str, Any] | None, web.Response | None]:
    """The target store a job route names, after the owner checks."""
    target, refusal = await _admin_store(request, action, body)
    if refusal is not None:
        return None, refusal
    tier, refusal = await _private_tier(request, target)
    if refusal is not None:
        return None, copy_unavailable(target) if refusal.status == 503 else refusal
    return (target, tier), None


def _epoch_of(body: dict) -> str | None:
    value = body.get("epoch")
    return value if isinstance(value, str) and _EPOCH.fullmatch(value) else None


def _number(body: dict, key: str) -> int | None:
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


async def _job_body(request: web.Request, action: str) -> tuple[dict | None, web.Response | None]:
    refusal = await require_owner_dashboard_request(request, action)
    if refusal is not None:
        return None, refusal
    body, refusal = await read_bounded_json(request, max_bytes=4096)
    if refusal is not None:
        return None, refusal
    assert body is not None
    if not isinstance(body.get("job_id"), str) or not _JOB_ID.fullmatch(body["job_id"]):
        return None, _error("Send the copy's job_id.", "invalid_copy_job")
    if _epoch_of(body) is None:
        return None, _error("Send the epoch of the copies the page showed.", "invalid_copy_job")
    return body, None


async def api_memory_copy_jobs(request: web.Request) -> web.Response:
    """GET /api/memory/copy-jobs?store=<bot memory>: its copy jobs, newest first, and its epoch."""
    refusal = await require_owner_dashboard_request(request, "memory.copy_jobs")
    if refusal is not None:
        return refusal
    target, refusal = await _admin_store(request, "memory.copy_jobs")
    if refusal is not None:
        return refusal
    tier, refusal = await _private_tier(request, target)
    if refusal is not None:
        return copy_unavailable(target) if refusal.status == 503 else refusal

    def read() -> tuple[list[dict], str]:
        check = _check(target)
        return jobs.jobs(tier, check=check), jobs.store_epoch(tier)

    try:
        found, epoch = await asyncio.to_thread(read)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(target)
    return web.json_response({"store": target, "jobs": found, "epoch": epoch})


def _targets_holding(
    source: str, after: str | None = None
) -> tuple[list[tuple[str, str | None]], str | None]:
    """``(store, kept_name)`` of the declared V2 stores whose job headers name *source*,
    one page of them, and the cursor of the next page (``None`` on the last).

    A page looks at most :data:`_OUTGOING_PAGE` candidate stores, in name order,
    after the store named *after*; the cursor is the last store it looked at.
    A store no living bot binds (a deleted bot's kept memory) is included, so
    its copies still show on the page they came from: *kept_name* is the name
    its bot last showed; ``None`` for a living bot's store. A store whose
    headers cannot be read is included, so the reply says so.
    """
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, usable_store_names

    config, living = scheduler.binding_snapshot()
    candidates = [
        name
        for name in sorted(usable_store_names(config.memory_stores))
        if (after is None or name > after)
        and name not in (source, DEFAULT_MEMORY_STORE)
        and getattr(config.memory_stores[name], "memory_version", 1) == 2
    ]
    page = candidates[:_OUTGOING_PAGE]
    cursor = page[-1] if len(candidates) > len(page) else None
    out: list[tuple[str, str | None]] = []
    for name in page:
        record = config.memory_stores[name]
        kept = None
        if name not in living:
            label = getattr(record, "former_owner", "") or getattr(record, "owner_member", "")
            kept = label if isinstance(label, str) and label else ""
        try:
            rows = jobs.headers(_db_file(name))
        except (ValueError, OSError, sqlite3.Error):
            out.append((name, kept))
            continue
        if any(row["source_store"] == source for row in rows):
            out.append((name, kept))
    return out, cursor


async def api_memory_copy_jobs_outgoing(request: web.Request) -> web.Response:
    """GET /api/memory/copy-jobs/outgoing?store=<source>: the copies one memory sent.

    Every job, in every bot's memory, whose source is *store*, finished ones
    too, including those in a deleted bot's kept memory (``name`` is the name
    that bot showed; they offer no action, since no route opens that store).
    A living bot's target that cannot be read is listed with ``error``.
    One reply covers one page of stores (:func:`_targets_holding`); a non-null
    ``cursor`` is sent back as ``?cursor=`` for the next page.
    """
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    refusal = await require_owner_dashboard_request(request, "memory.copy_jobs.outgoing")
    if refusal is not None:
        return refusal
    source, refusal = await _admin_store(request, "memory.copy_jobs.outgoing")
    if refusal is not None:
        return refusal
    source_name = source or DEFAULT_MEMORY_STORE
    try:
        targets, cursor = await asyncio.to_thread(
            _targets_holding, source_name, request.query.get("cursor") or None
        )
        snapshot = await asyncio.to_thread(scheduler.binding_snapshot)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(source_name)
    found: list[dict] = []
    for target, kept in targets:
        try:
            if kept is None:
                tier = await vector_memory_for_store(request.app["state"], target)
                if tier is None:
                    raise OSError(target)

                def read(tier: Any = tier, target: str = target) -> tuple[list[dict], str]:
                    check = scheduler.live_check(target, snapshot)
                    return (
                        jobs.jobs(tier, source=source_name, check=check),
                        jobs.store_epoch(tier),
                    )

                rows, epoch = await asyncio.to_thread(read)
                found.append({"store": target, "jobs": rows, "epoch": epoch})
            else:
                rows = await asyncio.to_thread(jobs.jobs_in_file, _db_file(target), source_name)
                found.append({"store": target, "jobs": rows, "name": kept})
        except (ValueError, OSError, sqlite3.Error):
            found.append(
                {"store": target, "jobs": [], "error": "store_unavailable"}
                | ({} if kept is None else {"name": kept})
            )
    return web.json_response({"store": source_name, "targets": found, "cursor": cursor})


def _db_file(store: str) -> Any:
    from kiro_crew.memory_stores import MEMORY_DB_FILE, memory_store_dir_for

    return memory_store_dir_for(store) / MEMORY_DB_FILE


def _what(body: dict) -> tuple[tuple | None, web.Response | None]:
    """The checked ``(items, selection)`` a Start copies: hand picks or a list selection."""
    from kiro_crew import memory_edit as edit

    if ("items" in body) == ("selection" in body):
        return None, _error("Send either items or a selection.", "invalid_seed_items")
    if "items" in body:
        items, refusal = _seed_items(body["items"], edit.MAX_EXPLICIT_ROWS)
        if refusal is not None:
            return None, refusal
        # A pick may carry the revision a person reviewed (a memory.send card's
        # Send): the copy then takes that record only as it was reviewed.
        revisions: dict[tuple[str, str], str] = {}
        for (kind, identity), item in zip(items, body["items"]):
            if "revision" not in item:
                continue
            if not isinstance(item["revision"], str) or not _REVISION.fullmatch(item["revision"]):
                return None, _error(
                    "A pick's revision is not one this list showed.", "invalid_seed_items"
                )
            revisions[(kind, identity)] = item["revision"]
        return (items, None, revisions), None
    try:
        checked = edit._selection(body["selection"])
    except edit.MemoryEditError as exc:
        return None, _error(str(exc), exc.code, exc.status)
    if "query" not in checked:
        return None, _error("Select all matching memories with a query.", "invalid_seed_items")
    # The selection as sent: `memory_copy_source.plan` checks it again.
    return (None, body["selection"], {}), None


async def api_memory_copy_job_start(request: web.Request) -> web.Response:
    """POST /api/memory/copy-jobs/start: admit the job one press of Copy makes.

    Body: ``{store, source_store, action_id, epoch, items | selection}``.
    *items* are at most ``memory_edit.MAX_EXPLICIT_ROWS`` hand picks;
    *selection* is the list's ``{query, exclude}``. Start does not read the
    selection: it records it with the source's cutoff
    (``memory_copy_source.plan``; a graph box is frozen into its ids here), so
    it answers at once whatever the source's size. The same *action_id*
    returns the same job, looked up after the owner and target checks and
    before the source is touched, so a retried press is answered even when the
    source is gone. A new press is refused for what the scheduler would stop
    it for, and when *epoch* is not the target's current copy epoch; nothing
    is written then.
    """
    from kiro_crew import memory_copy_source as copy_source
    from kiro_crew import memory_edit as edit
    from kiro_crew.dashboard.handlers.memory_provider import provider_active_refusal

    refusal = await require_owner_dashboard_request(request, "memory.copy_jobs.start")
    if refusal is not None:
        return refusal
    # 500 hand picks or 500 exclusions, the bulk edit's own bound.
    body, refusal = await read_bounded_json(request, max_bytes=512 * 1024)
    if refusal is not None:
        return refusal
    assert body is not None
    action_id = body.get("action_id")
    if not isinstance(action_id, str) or not _ACTION_ID.fullmatch(action_id):
        return _error("Send the action_id this press of Copy made.", "invalid_copy_job")
    epoch = _epoch_of(body)
    if epoch is None:
        return _error("Send the epoch of the copies the page showed.", "invalid_copy_job")
    found, refusal = await _target(request, body, "memory.copy_jobs.start")
    if refusal is not None:
        return refusal
    assert found is not None
    target, target_tier = found
    what, refusal = _what(body)
    if refusal is not None:
        return refusal
    assert what is not None
    items, selection, revisions = what
    sent_source = body.get("source_store")
    if not isinstance(sent_source, str) or not sent_source.strip():
        return _error("Choose the source memory explicitly.", "invalid_seed_source")
    source_name = sent_source.strip()
    request_digest = jobs.digest(
        source_name, selection, [list(item) for item in items] if items else None
    )

    def known() -> dict | None:
        return jobs.find_press(target_tier, action_id, request_digest, _check(target))

    try:
        seen = await asyncio.to_thread(known)
    except jobs.CopyJobError as exc:
        return _refused(exc, target)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(target)
    if seen is not None:
        return _reply(target, seen)
    source, refusal = await _admin_store(
        request, "memory.copy_jobs.start.source", {"store": sent_source}
    )
    if refusal is not None:
        return refusal
    if source == target:
        return _error("Choose a different source memory.", "same_memory_store")
    refusal = await provider_active_refusal(target or "")
    if refusal is not None:
        return refusal
    try:
        reason = await asyncio.to_thread(scheduler.copy_allowed, target, source_name)
    except (ValueError, OSError):
        return copy_unavailable(target)
    if reason is not None:
        return web.json_response(
            {
                "error": "This copy cannot run now.",
                "code": "copy_not_allowed",
                "reason": reason,
                "store": target,
            },
            status=409,
        )
    try:
        source_tier = await vector_memory_for_store(request.app["state"], source)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(source_name)
    if source_tier is None:
        return copy_unavailable(source_name)

    def record() -> tuple[tuple, list | None]:
        now = jobs._now()
        if items is not None:
            entries = [
                [
                    kind,
                    identity,
                    *([revisions[kind, identity]] if (kind, identity) in revisions else []),
                ]
                for kind, identity in items
            ]
            return jobs.named_plan(None, [], len(entries), now), entries
        return copy_source.plan(source_tier, selection, now)

    def admit(planned: tuple, entries: list | None) -> dict:
        return jobs.start(
            target_tier,
            source=source_name,
            target=target,
            action_id=action_id,
            request_digest=request_digest,
            plan=planned,
            entries=entries,
            epoch=epoch,
            check=_check(target),
            note=request.get(REQ_CARD_MEMORY_SEND),
        )

    try:
        planned, entries = await asyncio.to_thread(record)
    except edit.MemoryEditError as exc:
        return _error(str(exc), exc.code, exc.status)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(source_name)
    try:
        job = await asyncio.to_thread(admit, planned, entries)
    except jobs.CopyJobError as exc:
        return _refused(exc, target)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(target)
    scheduler.wake(request.app["state"], target, job["job_id"])
    await _audit(
        request,
        "memory.copy_jobs.start",
        "ok",
        f"{source_name}->{target}:job={job['job_id']} span={job['span']}",
    )
    return _reply(target, job)


async def api_memory_copy_job_undo(request: web.Request) -> web.Response:
    """POST /api/memory/copy-jobs/undo ``{store, job_id, run, epoch}``: forget the job's copies.

    Starts the undo from the run the page showed: a running copy stops and
    what it made is forgotten, as is what a finished copy made; the scheduler
    forgets the unchanged copies a step at a time. A run that moved on (an
    Undo already began) forgets nothing and returns the job with ``stale``.
    """
    body, refusal = await _job_body(request, "memory.copy_jobs.undo")
    if refusal is not None:
        return refusal
    assert body is not None
    run = _number(body, "run")
    if run is None:
        return _error("Send the run of the copy the page showed.", "invalid_copy_job")
    found, refusal = await _target(request, body, "memory.copy_jobs.undo")
    if refusal is not None:
        return refusal
    assert found is not None
    target, tier = found
    job_id = body["job_id"]

    def apply() -> dict:
        check = _check(target)
        shown = jobs.get(tier, job_id, check)
        at_run, at_epoch = run, body["epoch"]
        if request.get(REQ_CARD_MEMORY_SEND_UNDO) is True and shown is not None:
            # A card holds the run its Send saw, which another Undo or a restore
            # moves on: the card's Undo means "undo this copy" as the job is now.
            # An undone job with copies its undo could not check is tried again.
            if shown["phase"] == "undoing" or (
                shown["phase"] == "undone" and not jobs.removable(shown["phase"], shown["undo"])
            ):
                return shown
            at_run, at_epoch = shown["run"], shown["store_epoch"]
        if shown is not None and shown["store_epoch"] == at_epoch and check(None) is not None:
            # The scheduler could not forget here now (a provider, an unbound
            # store): nothing starts, and the view says why.
            return {**shown, "stale": True}
        return jobs.start_undo(tier, job_id, at_run, at_epoch, check)

    try:
        job = await asyncio.to_thread(apply)
    except jobs.CopyJobError as exc:
        return _refused(exc, target)
    except (ValueError, OSError, sqlite3.Error):
        return copy_unavailable(target)
    if not job.get("stale"):
        # A send's receiver that has not heard of these copies yet will not now.
        memory_send_notice.forget_job(str(job.get("target_store") or target), job_id)
        scheduler.wake(request.app["state"], target, job_id)
    await _audit(
        request,
        "memory.copy_jobs.undo",
        "stale" if job.get("stale") else "ok",
        f"{target}:job={job_id} copies={job['undo']['left']}",
    )
    return _reply(target, job)
