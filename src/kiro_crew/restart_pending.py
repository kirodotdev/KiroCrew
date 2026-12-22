"""A restart of this gateway and the work it must not overlap: who holds what, and who waits.

A restart re-execs the gateway, and its successor reaps every app backend. So a restart
must not land while an app backend runs ``git worktree remove`` under a removal lease,
or while a cutover holds the live target or has scheduled its own restart; and once a
restart is under way, a cutover must not start staging the live-target pointer and the
service definition, and no app backend may be granted a lease for a removal the restart
would cut half way.

Both directions meet here:

* :func:`refusal` is what every in-gateway restart reads before it accepts: the removal
  leases (:mod:`kiro_crew.gateway_cutover.leases`) and the cutover's lock and committed
  latch (:mod:`kiro_crew.gateway_cutover.cutover`), which stay the cutover's own.
* :func:`hold` / :func:`release` record a restart as claimed or pending, from the
  moment it is accepted until it execs or gives up: ``POST /api/restart``'s restart
  task, the restart's own claim (``dashboard/handlers/updates_apply._restart_gateway``)
  and Slack's ``/kirocrew restart``. :func:`hold_for` is the same hold for a restart
  another process performs, the desktop app's stop and respawn, with a deadline because
  that process may never act: :func:`redeem` commits it when the stop arrives, and
  :func:`give_back` ends it. :func:`held` is what the removal-lease grant
  reads, and :func:`cutover_refusal` the cutover's answer while one is held.

The holders and the readers all run on the gateway's event loop, and each reads the
other side's state and takes its own with no await between, so a check and a claim are
one step. A hold belongs to the loop it was taken on: a loop that has closed holds
nothing, so a restart abandoned with its loop (a test's, or a gateway restarted
in-process) never blocks the next one. Stdlib only, so every reader can import it.
"""

from __future__ import annotations

import asyncio
import secrets
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

#: holder -> the event loop it was taken on.
_HOLDERS: dict[object, asyncio.AbstractEventLoop] = {}


def hold(holder: object) -> None:
    """Record *holder*'s restart as claimed or pending, on the running loop."""
    _HOLDERS[holder] = asyncio.get_running_loop()


def release(holder: object) -> None:
    """End *holder*'s hold; idempotent."""
    _HOLDERS.pop(holder, None)


@dataclass(eq=False)
class _Claim:
    """The holder :func:`hold_for` records. ``settled`` once redeemed or being ended."""

    token: str
    on_end: Callable[[], Awaitable[None]]
    settled: bool = False
    expiry: asyncio.Task[None] | None = None


def hold_for(
    secs: float, *, keep: Callable[[], bool], on_end: Callable[[], Awaitable[None]]
) -> str:
    """Hold a restart that another process performs, and return the claim for it.

    :func:`redeem` with the claim commits it: it then stands until this process exits.
    :func:`give_back` ends it, and so does the end of *secs*, unless *keep* answers
    ``True`` then: a stop is under way without the claim. *on_end* undoes what the caller
    took for the restart; it runs once, before the hold itself ends.
    """
    claim = _Claim(secrets.token_urlsafe(16), on_end)
    hold(claim)

    def _expire() -> None:
        if not keep():
            claim.expiry = asyncio.ensure_future(give_back(claim.token))

    asyncio.get_running_loop().call_later(secs, _expire)
    return claim.token


def _open_claim(token: str) -> _Claim | None:
    """The claim *token* names while it can still be redeemed or given back."""
    for holder in _HOLDERS:
        if isinstance(holder, _Claim) and holder.token == token and not holder.settled:
            return holder
    return None


def redeem(token: str) -> bool:
    """Commit the restart *token* claims, or ``False`` when no such claim stands.

    Not a coroutine: the caller starts its stop with no await after this, so the claim
    cannot expire between the check and the stop.
    """
    claim = _open_claim(token)
    if claim is None:
        return False
    claim.settled = True
    return True


async def give_back(token: str) -> None:
    """End the claim *token* names; nothing for an unknown, redeemed or ended one."""
    claim = _open_claim(token)
    if claim is None:
        return
    claim.settled = True
    try:
        await claim.on_end()
    finally:
        release(claim)


def held() -> bool:
    """Whether a restart is claimed or pending on the running loop."""
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    for holder, owner in list(_HOLDERS.items()):
        if owner.is_closed():
            _HOLDERS.pop(holder, None)
    return any(owner is loop for owner in _HOLDERS.values())


def cutover_refusal() -> dict[str, object] | None:
    """The cutover's answer while a restart is held, or ``None``.

    ``restart_pending``, the code the cutover already gives while a restart it
    scheduled itself is pending, so a caller handles both the same way.
    """
    if not held():
        return None
    return {
        "ok": False,
        "code": "restart_pending",
        "error": "the gateway is restarting — retry after it comes back",
    }


def refusal(*, committed: bool = True) -> tuple[str, str] | None:
    """``(code, sentence)`` while a restart must not start, else ``None``.

    ``removal_in_progress`` while a removal lease is live or inside its grace barrier;
    ``cutover_in_progress`` while the cutover's lock is held or its committed latch is
    set. A caller reads this after its last await and :func:`hold` s its restart with no
    await between. ``committed=False`` leaves the latch out, for a stop of the gateway:
    a committed cutover has finished its writes, so only another restart must wait for
    the one it scheduled.

    Both are read off the modules already loaded, never imported here: a restart after
    an update apply must load no code from the replaced tree, and a module that never
    loaded holds no lease and no cutover.
    """
    leases = sys.modules.get("kiro_crew.gateway_cutover.leases")
    if leases is not None and leases.removal_in_progress():
        return (
            "removal_in_progress",
            "Cannot restart: a worktree removal is in progress. "
            "Restart again once it has finished.",
        )
    cutover = sys.modules.get("kiro_crew.gateway_cutover.cutover")
    if cutover is not None and (
        cutover._MAKE_LIVE_LOCK.locked() or (committed and cutover._MAKE_LIVE_COMMITTED)
    ):
        return (
            "cutover_in_progress",
            "Cannot restart: a cutover is in progress. Restart again once it has finished.",
        )
    return None


__all__ = (
    "cutover_refusal",
    "give_back",
    "held",
    "hold",
    "hold_for",
    "redeem",
    "refusal",
    "release",
)
