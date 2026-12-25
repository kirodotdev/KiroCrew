"""POST /api/kas-login/kiro-cli: the machine owner copies kiro-cli's sign-in into Kiro Crew's.

The route behind the **Use my Kiro CLI sign-in** button of the chat's sign-in strip
(:mod:`kiro_crew.auth.kiro_cli_adopt`, ``rfc-use-the-kiro-cli-sign-in-once.md``).
Machine owner only, as starting any sign-in is (``kas_login._require_machine_owner``),
and SEL-audited. The answer carries a code and the provider kind, never a value
read from either store.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

from aiohttp import web

from kiro_crew.dashboard.handlers.kas_login import (
    _audit,
    _close_browser_relay_crews,
    _require_machine_owner,
)

if TYPE_CHECKING:
    from kiro_crew.auth.kiro_cli_adopt import Offer

_OPERATION = "kas_login_kiro_cli"

#: Each refusal of :func:`kiro_crew.auth.kiro_cli_adopt.adopt`: its HTTP status and line.
_REFUSALS = {
    "not_offered": (409, "Kiro CLI keeps no sign-in Kiro Crew can use. Press Sign in instead."),
    "already_signed_in": (409, "Kiro Crew already has a sign-in."),
    "token_store_failed": (500, "Could not save the sign-in."),
    "signed_out": (409, "Kiro Crew was signed out while copying. Press the button again."),
    "offer_changed": (
        409,
        "Kiro CLI now keeps another sign-in. Check it and press the button again.",
    ),
}


def _store():
    from kiro_crew.auth.bridge import default_token_store

    return default_token_store()


async def api_kas_login_kiro_cli(request: web.Request) -> web.Response:
    """POST /api/kas-login/kiro-cli: copy kiro-cli's AWS sign-in into the empty vault."""
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if relayed_by_pane(request):
        # The copy outlives a relayed pane; the relay denies this route as well.
        return web.json_response(
            {"error": "Only the machine owner can do this.", "code": "machine_owner_only"},
            status=403,
        )
    denied = await _require_machine_owner(request, _OPERATION)
    if denied is not None:
        return denied
    from kiro_crew.auth import kiro_cli_adopt

    # The key of the sign-in the strip offered (``kiro_cli_sign_in_offer``); a
    # body without one copies nothing.
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - no readable body names no offer
        body = None
    offered = body.get("offer") if isinstance(body, dict) else None
    if not isinstance(offered, str):
        offered = None
    try:
        store = await asyncio.to_thread(_store)
    except Exception:  # noqa: BLE001 - a vault that cannot open is the store failure
        code = kiro_cli_adopt.STORE_FAILED
    else:
        code = await asyncio.to_thread(kiro_cli_adopt.adopt, store, offered)
    if code != kiro_cli_adopt.ADOPTED:
        await _audit(request, _OPERATION, "failed", error=code)
        status, message = _REFUSALS.get(code, _REFUSALS["token_store_failed"])
        return web.json_response({"error": message, "code": code}, status=status)
    await _audit(request, _OPERATION, "success")
    _close_browser_relay_crews()
    return web.json_response({"status": "authorized"})


def kiro_cli_sign_in_offered() -> Optional["Offer"]:
    """Which sign-in the strip may offer now (:func:`kiro_cli_adopt.offer`). Blocking; never raises."""
    from kiro_crew.auth import kiro_cli_adopt

    try:
        return kiro_cli_adopt.offer(_store())
    except Exception:  # noqa: BLE001 - unknown answers no offer
        return None
