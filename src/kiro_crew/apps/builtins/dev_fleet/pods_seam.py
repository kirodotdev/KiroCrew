"""Dev Fleet's side of ``ctx.pods`` (App Kit level 79): the checkout, and what a refusal says.

``pod_api`` reads a pod's API and the Open button mints the owner's sign-in token
through the gateway's ``ctx.pods`` seam (``_host.pods``), so no pod credential reaches
this app's code: the gateway mints it, spends it on one read over the pod's private
socket, and scrubs it from the answer. The seam acts only on a pod pinned to the
checkout the app names, compared under the pod's own lock, and writes one Security
Event Log row per call (caller ``app:dev-fleet``).

This module names no Kiro Crew module. The seam's refusals are told apart by their
``code``, and the classes it raises are read off the seam object itself
(``ctx.pods.Refused`` and ``ctx.pods.Failed``).
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from kiro_crew.apps.builtins.dev_fleet import _host

#: What a pod read answers when the gateway offers no ``ctx.pods``.
READ_UNAVAILABLE = "Pod reads need a newer Kiro Crew."

#: What Open answers when the gateway offers no ``ctx.pods``.
SIGN_IN_UNAVAILABLE = "Opening a signed-in pod needs a newer Kiro Crew."

#: The code a call answers when the gateway offers no ``ctx.pods``.
UNAVAILABLE = "pods_unavailable"

#: The seam's code for a call that was made and did not complete.
POD_FAILED = "pod_failed"

_OWNER_ONLY = "Only the machine owner's own dashboard session can open a signed-in pod."

#: What each code the seam raises says to the person or agent that made the call.
_TEXTS = {
    "not_declared": "Dev Fleet's manifest does not declare pod access.",
    "not_approved": (
        "Pod access for Dev Fleet waits for the owner's approval: approve it once on "
        "the Apps page, then try again."
    ),
    "not_enabled": (
        "Turn the Dev Fleet app on in the dashboard App Store (if it already shows on, "
        "turn it off and on again), then try again."
    ),
    "invalid_argument": "The pod call was refused as malformed.",
    "write_not_allowed": (
        "pod_api sends only GET and HEAD. A write is the owner's own "
        "`kirocrew pod api <worktree> PATCH ... --allow-write` in their terminal."
    ),
    "credential_route": (
        "This route mints, returns or manages a credential, or is a read only the pod's "
        "owner may make, so it is not sent."
    ),
    "checkout_mismatch": "The pod is not running from this worktree's checkout.",
    "no_request": _OWNER_ONLY,
    "app_token": _OWNER_ONLY,
    "not_owner": _OWNER_ONLY,
    "ownership_unproven": (
        "The gateway could not prove which process holds the pod's port, so it used "
        "no credential. Check pod_status."
    ),
    POD_FAILED: "The pod call did not complete.",
}

#: The HTTP status each code answers with: a caller that is not let in is a 403, a
#: malformed call a 400, and a pod that is not in a state to answer a 409.
_STATUSES = {
    "not_declared": 403,
    "not_approved": 403,
    "not_enabled": 403,
    "write_not_allowed": 403,
    "credential_route": 403,
    "no_request": 403,
    "app_token": 403,
    "not_owner": 403,
    "invalid_argument": 400,
    "checkout_mismatch": 409,
    "ownership_unproven": 409,
    POD_FAILED: 409,
    UNAVAILABLE: 409,
}


def seam() -> Any | None:
    """``ctx.pods`` of the bound context, or ``None`` when the gateway offers none."""
    return _host.pods()


def split(exc: BaseException) -> tuple[str, str]:
    """The seam's ``(code, detail)`` for *exc*, whose message reads ``code: detail``."""
    code = getattr(exc, "code", None)
    if not isinstance(code, str) or not code:
        code = POD_FAILED
    message = str(exc)
    detail = message[len(code) + 2 :] if message.startswith(code + ": ") else ""
    return code, detail


def failure(exc: BaseException) -> dict[str, Any]:
    """The in-band answer for a refused or failed seam call: ``ok``, ``refused``, ``error``."""
    code, detail = split(exc)
    text = _TEXTS.get(code, _TEXTS[POD_FAILED])
    return {"ok": False, "refused": code, "error": f"{text} ({detail})" if detail else text}


def status(code: object) -> int:
    """The HTTP status a refusal *code* answers with; a code not listed is a 409."""
    return _STATUSES.get(code, 409) if isinstance(code, str) else 409


async def checkout(path: str) -> str:
    """The real path of the worktree at *path*: the checkout the pod must be pinned to.

    Resolved off the loop, so a slow disk stalls only this call.
    """
    return await asyncio.to_thread(os.path.realpath, path)
