"""The agent's surface routes, behind ``surface_status_set``, ``surface_status_clear``
and ``surface_state`` on ``kirocrew-core``.

MCP-only, under the strict ``/api/surface/agent`` prefix (``server_internal_paths``):
loopback plus the internal secret, never a cookie. The surface a call acts on is
never named by the caller. It is the one the calling conversation works on: the
session key must be one the transport attests, its dashboard slot must carry a
``surface_tag``, and the surface unit must name that slot as its conductor
(:func:`kiro_crew.surfaces.store.surface_for_conversation`). A conversation that is
not a surface's conductor is refused with ``not_on_surface``, the conductor's own
workers included: they report to the conductor, which is the board's one writer.

* ``GET  /api/surface/agent/state``        -> the record
* ``POST /api/surface/agent/status``       ``{"anchor", "state", "label"?}``
* ``POST /api/surface/agent/status/clear`` ``{"anchor"}``
* ``POST /api/surface/agent/canvas``       ``{"steps": [...]}`` -> edits the canvas target
* ``GET  /api/surface/agent/canvas/summary[?ids=a,b]`` -> the board summary, or shapes in full

``canvas`` applies a batch of steps (:mod:`kiro_crew.surfaces.canvas_ops`) to the
surface's own canvas artifact, never one the caller names, under the surface's
access rules, and saves it as an agent version based on the content it read, so a
person's edit that lands in between is never overwritten. Each batch counts as one
append against the same per-minute quota.

Status entries are stamped ``src: "gateway"`` and carry the calling conversation's
slot key as ``conversation``, from the resolved caller rather than the body. Each
conversation may append :data:`APPENDS_PER_MINUTE` times a minute, counted before the
body is read, so a runaway agent cannot grow a surface unit without bound.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from typing import Any

from aiohttp import web

from kiro_crew.crew_log.entry_types import STATUS_CLEARED_TYPE, STATUS_SET_TYPE
from kiro_crew.surfaces import store as surfaces

#: Appends one conversation may make to its surface in any 60-second window.
APPENDS_PER_MINUTE = 60

#: The largest request body this door reads.
MAX_BODY_BYTES = 8 * 1024

_WINDOW_SECONDS = 60.0
_appends: dict[str, deque[float]] = {}
_appends_lock = threading.Lock()


class _Refused(Exception):
    def __init__(self, status: int, code: str, error: str) -> None:
        super().__init__(error)
        self.response = web.json_response({"error": error, "code": code}, status=status)


def reset_for_tests() -> None:
    """Forget every conversation's append count."""
    with _appends_lock:
        _appends.clear()


def _over_quota(slot_key: str, *, now: float | None = None) -> bool:
    moment = time.monotonic() if now is None else now
    with _appends_lock:
        window = _appends.setdefault(slot_key, deque())
        while window and moment - window[0] >= _WINDOW_SECONDS:
            window.popleft()
        if len(window) >= APPENDS_PER_MINUTE:
            return True
        window.append(moment)
        return False


async def _resolve(request: web.Request) -> "tuple[str, str]":
    """``(slot key, surface id)`` for the verified caller, its surface's conductor."""
    from kiro_crew.dashboard.handlers._shared import _read_session_key
    from kiro_crew.dashboard.session_control import caller_slot_key
    from kiro_crew.member_memory_auth import session_key_is_attested

    if request.get("internal_auth") is not True:
        raise _Refused(403, "internal_secret_required", "forbidden")
    if request.get("app", ""):
        raise _Refused(403, "app_caller", "apps cannot write a surface")
    sk = _read_session_key(request)
    if not sk:
        raise _Refused(400, "missing_session_key", "missing X-Session-Key")
    if sk.startswith("subagent:"):
        raise _Refused(
            403,
            "subagent_caller",
            "a subagent is not on a surface; report to the conversation that is",
        )
    if not await asyncio.to_thread(session_key_is_attested, request, sk):
        raise _Refused(403, "unattested_caller", "this session could not be verified")
    state = request.app["state"]
    slot_key = caller_slot_key(state, sk)
    slot = state.get_slot(slot_key) if slot_key else None
    if not slot_key or slot is None:
        raise _Refused(409, "no_live_slot", "this session is not open in a dashboard conversation")
    found = await asyncio.to_thread(
        surfaces.surface_for_conversation, slot_key, getattr(slot, "_surface_tag", None)
    )
    if found is None:
        raise _Refused(403, "not_on_surface", "this conversation is not working on a surface")
    return slot_key, found


#: The largest batch of canvas steps this door reads.
MAX_CANVAS_BODY_BYTES = 64 * 1024


async def _body(request: web.Request, limit: int = MAX_BODY_BYTES) -> dict[str, Any]:
    raw = await request.content.read(limit + 1)
    if len(raw) > limit:
        raise _Refused(413, "body_too_large", f"the body is limited to {limit} bytes")
    try:
        body = json.loads(raw or b"{}")
    except ValueError as exc:
        raise _Refused(400, "invalid_json", "invalid JSON body") from exc
    if not isinstance(body, dict):
        raise _Refused(400, "invalid_json", "the body must be a JSON object")
    return body


def _answer(record: surfaces.SurfaceRecord) -> dict[str, Any]:
    return {"surface": record.to_dict(), "role": "conductor"}


async def api_surface_agent_state(request: web.Request) -> web.Response:
    """GET /api/surface/agent/state -- the caller's surface record."""
    try:
        _slot_key, surface_id = await _resolve(request)
        record = await asyncio.to_thread(surfaces.read, surface_id)
    except _Refused as exc:
        return exc.response
    except surfaces.SurfaceError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
    return web.json_response(_answer(record))


async def _append(request: web.Request, entry_type: str, fields: tuple[str, ...]) -> web.Response:
    try:
        slot_key, surface_id = await _resolve(request)
        if _over_quota(slot_key):
            raise _Refused(
                429,
                "quota_exceeded",
                f"this conversation wrote {APPENDS_PER_MINUTE} surface entries in the last "
                "minute; wait before writing more",
            )
        body = await _body(request)
        data = {name: body[name] for name in fields if name in body}
        if entry_type == STATUS_SET_TYPE:
            data["conversation"] = slot_key
        record = await asyncio.to_thread(
            surfaces.append,
            surface_id,
            entry_type,
            data,
            src="gateway",
            allowed=surfaces.AGENT_TYPES,
        )
    except _Refused as exc:
        return exc.response
    except surfaces.SurfaceError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
    return web.json_response({"ok": True, **_answer(record)})


async def api_surface_agent_status(request: web.Request) -> web.Response:
    """POST /api/surface/agent/status -- show progress on a spot."""
    return await _append(request, STATUS_SET_TYPE, ("anchor", "state", "label"))


async def api_surface_agent_status_clear(request: web.Request) -> web.Response:
    """POST /api/surface/agent/status/clear -- clear the progress on a spot."""
    return await _append(request, STATUS_CLEARED_TYPE, ("anchor",))


def _apply_canvas(surface_id: str, slot_key: str, steps: Any) -> dict[str, Any]:
    """Apply *steps* to the surface's canvas and save it. Runs off the event loop."""
    from kiro_crew.artifacts import ArtifactConflictError, ArtifactNotFoundError, get_default_store
    from kiro_crew.surfaces import (
        canvas_diagram,
        canvas_ops,
        canvas_ops_diagram,
        canvas_pins,
        canvas_review,
        canvas_settle,
    )

    record = surfaces.read(surface_id)
    target = record.target or {}
    slug = target.get("artifact")
    if target.get("adapter") != "canvas" or not isinstance(slug, str):
        raise _Refused(409, "not_a_canvas", "this surface's target is not a canvas")
    store = get_default_store()
    try:
        art = store.get(slug)
    except ArtifactNotFoundError as exc:
        raise _Refused(404, "target_missing", "the surface's canvas no longer exists") from exc
    based_on = art.content_token
    if not based_on:
        raise _Refused(409, "target_unversioned", "this canvas cannot be edited by steps")
    _check_embed_targets(steps)
    try:
        doc = canvas_ops.parse(art.content)
        out, made = canvas_ops.apply(
            doc,
            steps,
            access_default=record.access_default,
            access_rules=list(record.access_rules.values()),
            keep_still=canvas_pins.pinned(slug),
        )
    except canvas_ops.CanvasOpError as exc:
        raise _Refused(400, "bad_step", f"{exc}; nothing was applied") from exc
    except ValueError as exc:
        raise _Refused(409, "unreadable_canvas", str(exc)) from exc
    # What a diagram-mode board's layout and cleanup moved, then what a diagram board
    # puts right when a write placed something on top of something else, before saving.
    fixed = canvas_ops_diagram.take_notes(out)
    if canvas_diagram.drawn_as_diagram(out):
        fixed += canvas_settle.settle(out, set(made))
    try:
        saved = store.update(
            slug,
            content=canvas_ops.serialize(out),
            actor="agent",
            session_id=slot_key,
            snapshot=True,
            expected_token=based_on,
        )
    except ArtifactConflictError as exc:
        raise _Refused(
            409,
            "canvas_changed",
            "the canvas changed while these steps were applied; nothing was applied, "
            "read it again and resend",
        ) from exc
    # A diagram board's write carries back what a person would see is wrong with it,
    # and what the open page measured after the write before it.
    review = canvas_review.review(out) if canvas_diagram.drawn_as_diagram(out) else []
    measured = _measured(slug)
    return {
        "slug": slug,
        "version": saved.version,
        "created": made,
        "steps": len(steps),
        **({"fixed": fixed} if fixed else {}),
        **({"review": review} if review else {}),
        **({"measured": measured} if measured else {}),
    }


def _measured(slug: str) -> dict[str, list[str]] | None:
    """What the open page measured on the board after the agent's last write, once."""
    from kiro_crew.surfaces import canvas_tidy

    report = canvas_tidy.take(slug)
    if report is None or not (report.fixed or report.glitches):
        return None
    return {"fixed": report.fixed, "still": canvas_tidy.told(report)}


async def api_surface_agent_canvas(request: web.Request) -> web.Response:
    """POST /api/surface/agent/canvas -- apply a batch of steps to the surface's canvas."""
    from kiro_crew.dashboard.handlers.artifacts import _notify_artifact_update

    try:
        slot_key, surface_id = await _resolve(request)
        if _over_quota(slot_key):
            raise _Refused(
                429,
                "quota_exceeded",
                f"this conversation wrote to its surface {APPENDS_PER_MINUTE} times in the "
                "last minute; wait before writing more",
            )
        body = await _body(request, MAX_CANVAS_BODY_BYTES)
        result = await asyncio.to_thread(_apply_canvas, surface_id, slot_key, body.get("steps"))
    except _Refused as exc:
        return exc.response
    except surfaces.SurfaceError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
    _notify_artifact_update(request.app.get("state"), result["slug"], result["version"])
    return web.json_response({"ok": True, **result})


#: The most shapes one summary call returns in full.
MAX_FULL_SHAPES = 50


def _summarize_canvas(surface_id: str, ids: list[str], pattern: str = "") -> dict[str, Any]:
    """The surface's canvas as a summary, the named shapes in full, or one pattern.

    Off the event loop.
    """
    from kiro_crew.artifacts import ArtifactNotFoundError, get_default_store
    from kiro_crew.surfaces import canvas_ops, canvas_patterns, canvas_summary

    record = surfaces.read(surface_id)
    target = record.target or {}
    slug = target.get("artifact")
    if target.get("adapter") != "canvas" or not isinstance(slug, str):
        raise _Refused(409, "not_a_canvas", "this surface's target is not a canvas")
    try:
        art = get_default_store().get(slug)
    except ArtifactNotFoundError as exc:
        raise _Refused(404, "target_missing", "the surface's canvas no longer exists") from exc
    try:
        doc = canvas_ops.parse(art.content)
    except ValueError as exc:
        raise _Refused(409, "unreadable_canvas", str(exc)) from exc
    if pattern:
        found = canvas_patterns.detail(doc, pattern)
        if found is None:
            raise _Refused(404, "no_pattern", f"there is no pattern {pattern!r} on this board")
        return {"slug": slug, "pattern": found}
    if ids:
        return {"slug": slug, "shapes": canvas_summary.shapes_in_full(doc, ids)}
    text = canvas_summary.summarize(
        doc,
        access_default=record.access_default,
        access_rules=list(record.access_rules.values()),
    )
    return {"slug": slug, "summary": text + _embeds_now(doc) + _measured_text(slug)}


def _measured_text(slug: str) -> str:
    """The page's last measure of the board, as lines to end the summary with."""
    from kiro_crew.surfaces import canvas_tidy

    measured = _measured(slug)
    return canvas_tidy.in_words(measured) if measured else ""


#: The most embeds one summary describes, since each one is a store read.
MAX_DESCRIBED_EMBEDS = 8


def _check_embed_targets(steps: Any) -> None:
    """Refuse a batch whose embed step names a target that is not there."""
    from kiro_crew.surfaces import canvas_embeds

    if not isinstance(steps, list):
        return
    for k, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("op") != "embed":
            continue
        try:
            target = canvas_embeds.pointer(step)
        except canvas_embeds.EmbedError:
            continue  # the apply names the form problem with its step number
        if not canvas_embeds.exists(target):
            raise _Refused(
                404,
                "embed_missing",
                f"step {k}: there is no {target.replace(':', ' ', 1)} to show; nothing was applied",
            )


def _embeds_now(doc: dict[str, Any]) -> str:
    """What each embed on the board shows now, so a question about it is answered
    from its real values."""
    from kiro_crew.surfaces import canvas_embeds

    found = [n for n in doc.get("nodes") or [] if canvas_embeds.is_embed(n)]
    if not found:
        return ""
    lines = ["", "", "EMBEDS (live views on the board; what each shows now):"]
    for n in found[:MAX_DESCRIBED_EMBEDS]:
        lines.append(f"{n.get('id')}: {canvas_embeds.describe(str(n.get('file')))}")
    if len(found) > MAX_DESCRIBED_EMBEDS:
        lines.append(f"(and {len(found) - MAX_DESCRIBED_EMBEDS} more, not described)")
    return "\n".join(lines)


async def api_surface_agent_canvas_summary(request: web.Request) -> web.Response:
    """GET /api/surface/agent/canvas/summary -- the board summary of the surface's canvas."""
    try:
        _slot_key, surface_id = await _resolve(request)
        raw = request.query.get("ids", "")
        ids = [i for i in raw.split(",") if i][:MAX_FULL_SHAPES]
        pattern = request.query.get("pattern", "")[:40]
        result = await asyncio.to_thread(_summarize_canvas, surface_id, ids, pattern)
    except _Refused as exc:
        return exc.response
    except surfaces.SurfaceError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
    return web.json_response(result)
