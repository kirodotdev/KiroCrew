"""The card for Bots that something outside Kiro Crew took out of ``config.json``.

* ``GET  /api/security/bots-missing`` -- ``{"loss": null}``, or the open loss: when it was
  found, how many Bots there were and are, when the earlier settings took effect (``null``
  when that version is gone), the version in effect now, whether it changed since, an
  outside edit that waits for review included, and whether putting back can be undone;
* ``POST /api/security/bots-missing/put-back`` -- ``{"at", "over"}``: put the earlier settings
  back. ``over`` is the version the owner was shown as in effect. The answer's ``undo`` says
  whether the next route can take it back;
* ``POST /api/security/bots-missing/undo`` -- ``{"at"}``: bring back the settings that the last
  put back replaced, while nothing has changed them since. The loss is open again then;
* ``POST /api/security/bots-missing/keep`` -- ``{"at"}``: keep the settings as they are.

Only the machine owner on this gateway's own dashboard may call them: a restore brings back
old keys and tokens. An app token, a teammate and a request that the instance pane relays
from another computer are refused with ``403 owner_only``, and no MCP tool reaches them.
The answers hold times, counts and version ids, never a setting. Only the sentence of a
refused write (``write_refused``) can name a path, the settings file's.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.config import bots_missing, config_history, config_put_back
from kiro_crew.config.bot_loss import holdings

logger = logging.getLogger("kiro_crew.dashboard.handlers.security")

OP_READ = "security.bots_missing.read"
OP_PUT_BACK = "security.bots_missing.put_back"
OP_UNDO = "security.bots_missing.undo"
OP_KEEP = "security.bots_missing.keep"


async def _gate(request: web.Request, op: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    denied = await require_owner_dashboard_request(request, op, host_only=True)
    if denied is not None:
        return denied
    if relayed_by_pane(request):
        _audit(request, op, "denied", "relayed")
        return web.json_response(
            {
                "error": "Only the owner can do this, on this computer's own dashboard.",
                "code": "owner_only",
            },
            status=403,
        )
    return None


def _audit(request: web.Request, op: str, outcome: str, resources: str) -> None:
    from kiro_crew.dashboard.handlers.security import _audit as audit

    audit(request, operation=op, outcome=outcome, resources=resources)


def _refused(code: str, error: str, status: int = 409) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _snapshot() -> dict[str, Any]:
    """Blocking (the file reads): call it off the event loop."""
    loss = bots_missing.loss()
    if loss is None:
        return {"loss": None}
    from kiro_crew.config.loader_document import content_refusal

    kept = bots_missing.kept_version(loss.version)
    current = config_put_back.in_effect()
    # Asked over the kept copy: it is what an undo would replace.
    refused = current is not None and kept and content_refusal(current, kept[0].path)
    if refused and kept and not kept[0].path.exists():
        # A save renamed it since it was found: asked again over its new name.
        kept = bots_missing.kept_version(loss.version)
        refused = current is not None and kept and content_refusal(current, kept[0].path)
    undoable = current is not None and not refused
    version = config_put_back.shown(current or {})
    return {
        "loss": {
            "at": loss.at,
            "before": loss.before,
            "now": loss.now if current is None else len(holdings(current)[0]),
            "since": kept[0].since.isoformat() if kept else None,
            "over": version,
            "changed_since": version != loss.now_version,
            "can_undo": undoable and not config_put_back.edit_waits(),
        }
    }


async def api_bots_missing(request: web.Request) -> web.Response:
    """GET /api/security/bots-missing."""
    denied = await _gate(request, OP_READ)
    if denied is not None:
        return denied
    return web.json_response(await asyncio.to_thread(_snapshot))


async def _asked(request: web.Request, op: str) -> dict | web.Response:
    """The body of the owner's request; else the refusal."""
    denied = await _gate(request, op)
    if denied is not None:
        return denied
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    body, bad_body = await read_bounded_json(request)
    if bad_body is not None:
        _audit(request, op, "denied", "bad_body")
        return bad_body
    return body if isinstance(body, dict) else {}


def _not_open(request: web.Request, op: str) -> web.Response:
    _audit(request, op, "denied", "not_open")
    return _refused("not_open", "This was already answered, or something changed since.")


async def _open_loss(
    request: web.Request, op: str
) -> tuple[bots_missing.Loss, dict] | web.Response:
    """The open loss the body names, with the body; else the refusal."""
    body = await _asked(request, op)
    if isinstance(body, web.Response):
        return body
    loss = bots_missing.loss()
    if loss is None or body.get("at") != loss.at:
        return _not_open(request, op)
    return loss, body


async def _restore(
    request: web.Request, op: str, version: str, over: str
) -> config_put_back.PutBack | web.Response:
    """Make the kept *version* the settings in effect, while they are still *over*."""
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused
    from kiro_crew.dashboard.chat_utils import run_config_write

    kept = await asyncio.to_thread(bots_missing.kept_version, version)
    if kept is None:
        _audit(request, op, "denied", f"{version}=gone")
        return _refused(
            "version_gone",
            "The earlier settings are gone or cannot be read. Nothing was changed.",
        )
    try:
        return await run_config_write(lambda: config_put_back.put_back(*kept, over=over))
    except config_put_back.SettingsMoved:
        _audit(request, op, "denied", f"{version}=changed")
        return _refused(
            "settings_changed", "Your settings changed again since. Nothing was changed."
        )
    except ConfigWriteRefused as exc:
        # Its sentence can name a path, which the owner needs; it goes to the owner only.
        _audit(request, op, "denied", f"{version}=refused")
        return _refused("write_refused", str(exc))
    except (ConfigReadError, OSError):
        logger.warning("could not put kept settings back", exc_info=True)
        _audit(request, op, "error", f"{version}=unwritable")
        return _refused(
            "write_failed", "The settings file could not be written. Nothing was changed.", 500
        )


async def _done(
    request: web.Request, op: str, loss: bots_missing.Loss, **more: Any
) -> web.Response:
    from kiro_crew.notifications import config_loss_notes

    _audit(request, op, "ok", loss.version)
    try:
        await config_loss_notes.publish_loss(request.app["state"])
    except Exception:  # noqa: BLE001 - the answer landed; the heartbeat sees to the note
        logger.debug("bots-missing: the note was not brought up to date", exc_info=True)
    return web.json_response({**await asyncio.to_thread(_snapshot), **more})


async def api_bots_missing_put_back(request: web.Request) -> web.Response:
    """POST /api/security/bots-missing/put-back -- ``{"at": str, "over": str}``."""
    found = await _open_loss(request, OP_PUT_BACK)
    if isinstance(found, web.Response):
        return found
    loss, body = found
    over = body.get("over")
    if not isinstance(over, str) or not over:
        _audit(request, OP_PUT_BACK, "denied", "bad_version")
        return _refused("invalid_version", "over must be a non-empty string", 400)
    result = await _restore(request, OP_PUT_BACK, loss.version, over)
    if isinstance(result, web.Response):
        return result
    # An outside edit that waited is set aside as a file, so an undo could not bring it back.
    known = result.replaced is not None and not result.held
    replaced = config_history.digest(result.replaced or {}) if known else None
    undo = await asyncio.to_thread(bots_missing.put_back, loss, replaced, result.now)
    return await _done(request, OP_PUT_BACK, loss, undo=undo)


async def api_bots_missing_undo(request: web.Request) -> web.Response:
    """POST /api/security/bots-missing/undo -- ``{"at": str}``."""
    body = await _asked(request, OP_UNDO)
    if isinstance(body, web.Response):
        return body
    at = body.get("at")
    found = bots_missing.undoable(at) if isinstance(at, str) else None
    if found is None:
        return _not_open(request, OP_UNDO)
    loss, replaced, put = found
    result = await _restore(request, OP_UNDO, replaced, put)
    if isinstance(result, web.Response):
        return result
    await asyncio.to_thread(bots_missing.undone, loss.at)
    return await _done(request, OP_UNDO, loss)


def _keep(at: str) -> bool:
    return bots_missing.keep(at, config_history.digest(config_put_back.in_effect() or {}))


async def api_bots_missing_keep(request: web.Request) -> web.Response:
    """POST /api/security/bots-missing/keep -- ``{"at": str}``."""
    found = await _open_loss(request, OP_KEEP)
    if isinstance(found, web.Response):
        return found
    loss = found[0]
    try:
        was_open = await asyncio.to_thread(_keep, loss.at)
    except OSError:
        _audit(request, OP_KEEP, "error", f"{loss.version}=unwritable")
        return _refused("write_failed", "Your answer could not be saved. Try again.", 500)
    return await _done(request, OP_KEEP, loss) if was_open else _not_open(request, OP_KEEP)
