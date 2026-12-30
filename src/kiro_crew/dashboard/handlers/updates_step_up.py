"""The in-app update step-up: an agent or the panel arms an update, a human approves it.

``POST /api/update/arm``, its status and disarm routes, ``POST /api/update/approve``,
the packaged desktop app's arm path, and the audit every step-up route writes. A
same-channel newer release the dashboard owner arms installs with that click
(:func:`_one_click_hold`); every other arm waits for the host approval.

Served through :mod:`kiro_crew.dashboard.handlers.updates`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast

from aiohttp import web

from kiro_crew import __version__ as _running_version
from kiro_crew import update_next_start, update_restart_ready
from kiro_crew.dashboard.handlers.updates_check import _do_update_check
from kiro_crew.dashboard.handlers.updates_verdict import (
    _display_local_version,
    _display_version,
    _downgrade_target_below_min_version,
    _is_newer,
    _update_info,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.platform.update_capability import CHECK_FAILED
from kiro_crew.platform.update_layout import release_channel as _release_channel
from kiro_crew.platform.update_provider import resolve_provider

logger = logging.getLogger("kiro_crew.dashboard.handlers.updates")

#: The longest ``offered`` an arm request may carry. A version string is a few
#: dozen characters; anything longer is not one, and is refused unparsed.
_OFFERED_MAX_CHARS = 64


# ── In-app wheel update: arm + host-local approve (RFC OQ7) ──


def _loopback_peer(request: web.Request) -> bool:
    """Did this request arrive from the host? Defence in depth, not authority.

    The NONCE is the authority — it proves the caller read the gateway host's
    filesystem. This check just refuses the obviously-remote shape early, and
    is knowingly imperfect behind same-host proxies, which is exactly why it is
    not the boundary.

    Composed from the SHARED predicates rather than a bespoke IP list: an
    AF_UNIX caller has an EMPTY ``request.remote`` (token_auth documents
    this), so an IP-only test would 403 the CLI's PREFERRED transport — the
    unix socket, whose SO_PEERCRED check is stronger host-locality evidence
    than any IP. The auth middleware's ``internal_auth`` / ``peer_verified``
    marks are honoured too, so a local-secret-authenticated caller passes
    however it connected.
    """
    from kiro_crew.dashboard.origin import (
        is_ssm_request,
        is_trusted_front_request,
        request_is_unix_socket,
    )
    from kiro_crew.dashboard.urls import is_loopback

    if is_ssm_request(request) or is_trusted_front_request(request):
        return False
    if request.get("internal_auth") or request.get("peer_verified"):
        return True

    if request_is_unix_socket(request):
        return True
    return is_loopback(request.remote or "")


async def _audit_update_event(
    request: web.Request,
    *,
    operation: str,
    outcome: str,
    error: str = "",
    resources: str = "",
    required: bool = False,
    caller: str = "",
) -> None:
    """Write one update event to SEL without blocking the gateway loop.

    A granted approval is audit-or-deny when ``required`` is true. Denials stay
    best-effort: failure to record a refusal must never turn it into permission.
    *caller* names who acted when the transport does not (a dashboard session's
    principal); empty means the transport identity.
    """

    def _write() -> None:
        # Function-local: keep SEL initialization/import work off the boot path.
        from kiro_crew.sel import sel as _sel

        try:
            _sel().log_api_access(
                caller=caller
                or ("host-cli" if request.get("internal_auth") else (request.remote or "unix")),
                operation=operation,
                outcome=outcome,
                source="dashboard",
                resources=resources,
                error=error,
                critical=True,
            )
        except Exception:
            if required:
                raise
            logger.debug("SEL audit for %s failed", operation, exc_info=True)

    # A CRITICAL SEL write flushes inline on its calling thread by design.
    await asyncio.to_thread(_write)


async def _arm_packaged_app(request: web.Request) -> web.Response:
    """Arm an update REQUEST for a packaged desktop install (dmg/appimage/deb/rpm/nsis).

    Not a step-up. The managed-venv lane needs one because the gateway itself
    performs the apply, so something has to prove a human authorised it. On a
    packaged install the gateway performs nothing: the bytes belong to the
    desktop app's updater, and the only control that starts it is the click in
    Settings › About inside the app's own renderer. That click IS the approval.
    So the record this writes is a nudge with context — which version, who
    asked, when — and carries no nonce, no token, nothing an approval could
    present. There is no gateway endpoint that turns it into an install, which
    is what makes agent self-approval impossible by construction rather than by
    fence: an agent can read its own request and gain nothing from doing so.

    The requester may NAME a version (``{"version": "0.6.0"}``); absent, the
    request is for whatever the feed offers. Display-only either way — the
    app's updater decides what downloads, and the panel says when they differ.
    """
    from kiro_crew.platform.app_update_request import get_app_update_requests

    if resolve_provider() is not None:
        error = "updates on this host are managed by policy"
        await _audit_update_event(request, operation="update.arm", outcome="denied", error=error)
        return web.json_response(
            {"error": error, "code": "arm_policy_managed", "governance": True}, status=409
        )
    try:
        body = await request.json()
    except Exception:
        body = None
    version = ""
    if isinstance(body, dict):
        raw = body.get("version")
        if raw is not None and not isinstance(raw, str):
            return web.json_response(
                {"error": "version must be a string", "code": "invalid_version"}, status=400
            )
        version = (raw or "").strip()
    if version and _downgrade_target_below_min_version(
        version, await asyncio.to_thread(_release_channel)
    ):
        error = "selected release is below the required minimum version"
        await _audit_update_event(
            request, operation="update.arm", outcome="denied", error=error, resources=f"v{version}"
        )
        return web.json_response(
            {"error": error, "code": "arm_below_min_version", "governance": True}, status=409
        )
    # Who asked, for the panel. A session key names the agent conversation; a
    # user mark names a dashboard login; neither is trusted for anything but
    # display, so a spoofed value costs nothing.
    requested_by = str(request.get("user") or request.headers.get("X-Session-Key") or "dashboard")[
        :64
    ]
    req, is_new_ask = await asyncio.to_thread(
        get_app_update_requests().arm, target_version=version, requested_by=requested_by
    )
    state: DashboardState = request.app["state"]
    label = f"v{version}" if version else "the latest version"
    if is_new_ask:
        # The existing notification path: this is what reaches a chat-only
        # user's bell, so their next visit to the app lands on the request.
        # Once per distinct ask — a looping agent turn re-arming the same
        # request must not ring the bell once per iteration.
        state.notify(
            "update",
            "An agent requested an app update",
            f"{requested_by} asked to update Kiro Crew to {label}. Approve it in Settings › About.",
            url="/settings/about",
            waits_on_person=True,
        )
    await _audit_update_event(
        request,
        operation="update.arm",
        outcome="granted",
        resources=f"{label} (app lane, by {requested_by})",
    )
    return web.json_response({"ok": True, **req.to_public(time.time())})


async def api_update_arm(request: web.Request) -> web.Response:
    """POST /api/update/arm — arm a pending in-app update (SPA-callable).

    Which lane the arm records is derived from the INSTALL SHAPE, through the
    one derivation every update surface shares. A packaged desktop install gets
    a nonce-free request that the app's own About panel turns into an install
    with a human click (see :func:`_arm_packaged_app`). A managed venv gets the
    step-up below.

    On the managed venv, the machine owner's arm for a newer release of this
    build's own channel installs at once (:func:`_one_click_hold`). Every other arm
    grants nothing: it records the request and writes the approval nonce to a file
    only the host can read, and the response NEVER carries the nonce. Refused for every other shape, when a
    downgrade would cross below the active minimum-version floor, and when
    neither a newer update nor a pending channel move is cached — an arm must
    name the version the check reported, not whatever the feed happens to
    serve later (the apply re-verifies against the signed manifest anyway).

    The managed-venv lane RE-CHECKS FIRST, because the version armed here is the
    version installed:
    ``_update_info`` is refreshed by a background poll only every 12 hours, and
    the apply refuses outright when the feed has moved past the armed version
    (``wheel_engine._apply_locked``). Arming a half-day-old verdict therefore
    either pins the user to a build the feed has already superseded or dead-ends
    the whole flow — arm, host approval, refusal, start over. One request against
    the live feed here is what makes an approval mean "install the newest". It
    FAILS CLOSED: a check that cannot reach the feed refuses the arm
    (``arm_check_failed``), because the apply fetches the signed manifest before it
    installs anything — an arm the feed cannot confirm now is an approval the apply
    cannot honour a moment later.

    The panel sends the version its button offered (``{"offered": "0.4.8"}``). It
    is what tells an upgrade click from a channel-move click, which the fresh
    verdict alone cannot say; a caller that sends none (the CLI, an older bundle)
    is judged by the verdict cached when the request arrived.
    """
    # Function-local: boot-path rule, same as _restart_gateway's import.
    from kiro_crew.platform import update_stepup
    from kiro_crew.platform.update_capability import MANAGED_BY_ELECTRON, derive_capability
    from kiro_crew.platform.wheel_engine import running_from_managed_venv

    # Offloaded: the derivation shells out to git and touches disk.
    capability = await asyncio.to_thread(derive_capability)
    if capability.managed_by == MANAGED_BY_ELECTRON:
        return await _arm_packaged_app(request)

    if not await asyncio.to_thread(running_from_managed_venv):
        return web.json_response(
            {
                "error": (
                    "in-app update applies only to the cli.sh managed-venv install "
                    "and the packaged desktop app"
                ),
                "code": "arm_wrong_shape",
            },
            status=409,
        )
    if resolve_provider() is not None:
        return web.json_response(
            {
                "error": "updates on this host are managed by policy",
                "code": "arm_policy_managed",
            },
            status=409,
        )
    # Validated before the re-check, so a malformed request costs no feed round
    # trip. Only ever compared, never stored or echoed: it can withdraw an offer
    # (below), never arm a version the fresh verdict does not name.
    try:
        body = await request.json()
    except Exception:
        body = None
    offered = ""
    if isinstance(body, dict):
        raw_offered = body.get("offered")
        if raw_offered is not None and (
            not isinstance(raw_offered, str) or len(raw_offered) > _OFFERED_MAX_CHARS
        ):
            return web.json_response(
                {"error": "offered must be a version string", "code": "invalid_offered"},
                status=400,
            )
        offered = (raw_offered or "").strip()
    # AFTER the shape/policy refusals above: neither can be changed by a check,
    # and a host that cannot apply an update at all should not pay a feed round
    # trip to be told so.
    #
    # The check is a SHARED AWAITED TASK (`_do_update_check`): a status poll that
    # already holds the worker does not turn this call into a no-op that returns the
    # cache — the very stale verdict this re-check exists to replace, armed silently
    # and then rejected later by approval. The await below joins the running check
    # and reads ITS answer, and re-runs when a channel switch superseded it — the
    # same contract the Electron twin gives the click via `checkInFlight` in
    # website/electron/runtime/update/feed-lane.js.
    #
    # A check that cannot reach the feed leaves the FAILED result in the cache
    # (`_set_update_info` replaces it wholesale, so `update_available` is blank) and
    # the arm refuses with its own code. There is no fallback to the snapshot taken
    # before the await: unlike the desktop updater, whose staged bytes are already
    # on disk, the managed-venv apply fetches the signed manifest first
    # (`wheel_engine._apply_locked`), so an arm the feed could not confirm is an
    # approval the apply cannot carry out. The panel reads the same cache off the
    # status frame and shows why the check failed.
    #
    # The snapshot survives for one judgement only: whether the click was an
    # UPGRADE, which the fresh verdict alone cannot say (below).
    clicked_info = dict(_update_info)
    await _do_update_check()
    if _update_info.get("check_status") == CHECK_FAILED:
        # Not the no-verdict refusal below: a check just ran, so "run a check
        # first" would misstate what happened, and trying again is the remedy.
        return web.json_response(
            {
                "error": "the update check failed, so nothing was armed — try again",
                "code": "arm_check_failed",
            },
            status=409,
        )
    available = _update_info.get("update_available")
    move_pending = _update_info.get("channel_move_pending")
    version = str(_update_info.get("latest_version") or "")
    channel = str(_update_info.get("channel") or "")
    # Was the click an UPGRADE? The version the button offered says so directly.
    # The panel names every version folded for display (`_display_version`), so
    # a click naming the move the fresh verdict offers is that move. Any other
    # click was an upgrade when what it named outranks the running build as the
    # panel shows it, which is unfolded while a move is pending: the only time
    # the answer matters. A cache that held an upgrade when the click arrived
    # also makes it an upgrade, whatever label either carries. That errs toward
    # refusing, and the next status frame offers the move. A caller that names
    # nothing is judged by that cache alone, which can hold a verdict the user
    # never saw.
    #
    # shortcut: a same-label rollback already in the cache when the click
    # arrives reads as the move and arms; have the panel send the raw build if
    # that ever ships.
    if offered:
        clicked_upgrade = (
            offered != _display_version(version, channel)
            and _is_newer(offered, _display_local_version()) is True
        ) or clicked_info.get("update_available") is True
    else:
        clicked_upgrade = clicked_info.get("update_available") is True
    # If the fresh verdict is only a pending channel move, the lane was rolled
    # back below the running build in between, and arming it would turn an
    # upgrade click into a downgrade nobody chose. The clicked offer is
    # withdrawn, but "you're already up to date" would be false one status
    # frame later, when the panel offers that move, so it has its own code.
    if available is False and move_pending is True and clicked_upgrade:
        return web.json_response(
            {"error": "This update is no longer offered", "code": "arm_offer_withdrawn"},
            status=409,
        )
    if available is False and move_pending is not True:
        # A POSITIVE "nothing for you" — the re-check above reached the feed and the
        # offer the user clicked is gone (withdrawn, or they are already current).
        # Kept apart from the no-verdict refusal below because a check just ran
        # and another gives the same answer. The offer itself also disappears from
        # every session within one 5s status frame (the re-check left
        # `update_available: False` in the cache), so a message telling the user
        # to re-check for it would send them after something already gone.
        #
        # `move_pending` excuses the same `available is False`: a pending channel
        # move is armable on its own, and it reads as False here precisely because
        # the target lane offers no version-bearing update. Firing this refusal on
        # it would report a withdrawn offer for a move the feed never offered one
        # for, so the pending move is what the guard below judges instead.
        return web.json_response(
            {
                "error": "This update is no longer offered — you're already up to date",
                "code": "arm_no_longer_offered",
            },
            status=409,
        )
    if (available is not True and move_pending is not True) or not version:
        # A check that ran without failing and still named nothing to install.
        return web.json_response(
            {
                "error": "no update-available verdict to arm",
                "code": "arm_no_verdict",
            },
            status=409,
        )
    if _downgrade_target_below_min_version(version, channel):
        error = "selected release is below the required minimum version"
        await _audit_update_event(
            request,
            operation="update.arm",
            outcome="denied",
            error=error,
            resources=f"v{version} ({channel})",
        )
        return web.json_response(
            {
                "error": error,
                "code": "arm_below_min_version",
                "governance": True,
            },
            status=409,
        )
    # A newer release of this build's own channel, from the official CDN, asked
    # for by the dashboard owner, installs now: the same checks, lock, audit and
    # apply the host approval runs, minus the nonce. Every other arm records the
    # request for `kirocrew update approve` below.
    hold = await asyncio.to_thread(
        _one_click_hold, request, version, channel, move_pending=move_pending is True
    )
    if not hold:

        async def _this_version() -> tuple[str, str]:
            return version, channel

        response = await _start_approved_apply(request, _ONE_CLICK_LANE, _this_version)
        if response.status < 300:
            # Display-only, as on the armed answer below: the panel names what is
            # installing, folded the way it names every version.
            # `web.json_response` always sets the body to the encoded bytes.
            payload = json.loads(cast(bytes, response.body))
            payload["version_display"] = _display_version(version, channel)
            if response.status == 202:  # armed for the next start (stable link)
                return web.json_response(payload, status=202)
            return web.json_response(payload)
        return response
    try:
        pending = await asyncio.to_thread(update_stepup.arm, version, channel, source="dashboard")
    except update_stepup.StepUpError as exc:
        return web.json_response({"error": str(exc), "code": "arm_failed"}, status=500)
    return web.json_response(
        {
            "ok": True,
            **update_stepup.public_view(pending),
            # The re-check above can arm a NEWER version than the button the user
            # clicked named (that label comes from a verdict up to 12 hours old),
            # so the armed panel has to be able to say what will actually
            # install. Display-only sibling of the raw `version` in the view,
            # same fold and same reason as `latest_version_display`: the raw
            # stamp of a promoted stable build reads `0.4.1rc1`, and naming a
            # prerelease the user never chose is its own dishonesty.
            "version_display": _display_version(pending.version, pending.channel),
        }
    )


async def api_update_arm_status(request: web.Request) -> web.Response:
    """GET /api/update/arm — the armed request, SPA-safe projection.

    Either lane's record, whichever exists; arm dispatches on install shape so
    at most one does. The packaged-app projection carries ``managed_by:
    "electron"`` so the About panel can offer the in-app Install click rather
    than the host command the managed-venv lane needs.
    """
    from kiro_crew.platform import update_stepup
    from kiro_crew.platform.app_update_request import get_app_update_requests

    # clear_expired=True: this runs inside the gateway, where the expiry
    # cleanup is serialized against arm under the module mutex.
    pending = await asyncio.to_thread(lambda: update_stepup.read_pending(clear_expired=True))
    if pending is not None:
        # `version_display` as on the arm answer: a panel that adopts this arm
        # names the release the approval installs, folded as every version is.
        return web.json_response(
            {
                **update_stepup.public_view(pending),
                "managed_by": "kirocrew",
                "version_display": _display_version(pending.version, pending.channel),
            }
        )
    requests = get_app_update_requests()
    req = await asyncio.to_thread(requests.current)
    if req is None:
        next_start = await asyncio.to_thread(update_next_start.read)
        if next_start.armed:
            # An approval that armed the next start consumed its request; say so
            # rather than reading as an expired one.
            return web.json_response(
                {"armed": False, "next_start_armed": True, "version": next_start.armed_version}
            )
        return web.json_response({"armed": False})
    # Policy is re-checked at PUBLISH, not only at arm. The record lives in a
    # file an agent can write, so a request that would have been refused at arm
    # — a policy-pinned host, a version below the floor — must not surface a
    # card just because it arrived by another route. A refused record is also
    # dropped, so the card does not flicker back on the next poll.
    if resolve_provider() is not None or (
        req.target_version
        and _downgrade_target_below_min_version(
            req.target_version, await asyncio.to_thread(_release_channel)
        )
    ):
        await asyncio.to_thread(requests.clear)
        await _audit_update_event(
            request,
            operation="update.arm",
            outcome="denied",
            error="request refused by update policy at publish",
            resources=f"v{req.target_version or 'latest'} ({req.request_id})",
        )
        return web.json_response({"armed": False})
    return web.json_response(req.to_public(time.time()))


async def api_update_disarm(request: web.Request) -> web.Response:
    """DELETE /api/update/arm?request_id=… — decline a packaged-app update request.

    SPA-callable for the same reason arming is: it removes a nudge rather than
    granting anything. Without it the About panel's request card would offer
    only the control that installs, for the whole TTL, which is pressure and
    not consent.

    ``request_id`` is REQUIRED and names the request the panel SHOWED. Only that
    request is removed: a click on a card rendering request A must not erase a
    request B an agent made after the render, because B is a decision the user
    has not seen. A stale id is not an error — the answer says what is live
    now, and the panel's next poll renders it.

    Packaged lane only. The managed-venv step-up's nonce file is a different
    record with its own lifecycle and is not touched here.
    """
    from kiro_crew.platform.app_update_request import get_app_update_requests

    request_id = request.query.get("request_id", "")
    if not request_id:
        return web.json_response(
            {"error": "request_id is required", "code": "invalid_request_id"}, status=400
        )
    requests = get_app_update_requests()
    removed = await asyncio.to_thread(requests.decline, request_id)
    if removed:
        await _audit_update_event(
            request, operation="update.disarm", outcome="success", resources=request_id
        )
    still = await asyncio.to_thread(requests.current)
    return web.json_response({"ok": True, "armed": still is not None, "dismissed": removed})


@dataclass(frozen=True)
class _ApplyLane:
    """How one route that starts the shadow apply names its refusals and audit.

    Two routes start the apply: ``POST /api/update/approve`` (the host approval)
    and ``POST /api/update/arm`` when one click installs (:func:`_one_click_hold`).
    They run the same checks in the same order (:func:`_start_approved_apply`), so
    only the words differ: the error-code prefix, the SEL operation, what the
    person does again after a refusal that clears by itself, and who an arm's log
    line names.
    """

    prefix: str
    operation: str
    again: str
    after_restart: str
    #: Audit the dashboard session's principal rather than the transport. The host
    #: approval's caller is the nonce holder on the host; a one-click install's is
    #: the signed-in person, which is who the audit must name.
    audit_session_user: bool
    #: ``update_next_start.arm``'s *by*: the host approval comes from ``kirocrew update approve``.
    armed_by: str


_APPROVE_LANE = _ApplyLane(
    "approve",
    "update.approve",
    "arm and approve the update again",
    "approve the update again",
    False,
    "cli",
)
_ONE_CLICK_LANE = _ApplyLane(
    "arm", "update.one_click", "start the update again", "start the update again", True, "dashboard"
)


class _ClaimRefused(Exception):
    """The lane's own grant was refused (a wrong or spent nonce): audited, lock released."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


#: Why an arm still needs the host approval, by :func:`_one_click_hold`'s answer.
#: The panel shows the command for every one of them, and the arm logs which.
HOLD_CALLER = "caller"
HOLD_CHANNEL_MOVE = "channel_move"
HOLD_DOWNGRADE = "downgrade"
HOLD_UPDATE_SOURCE = "update_source"
HOLD_POLICY = "policy"


def _settle_channel_move(installed_channel: str) -> None:
    """Forget a recorded channel move once *installed_channel* is the one followed.

    A switch made again since the install was armed keeps the record. Best-effort:
    a record left in place only costs the next update a host approval.
    """
    from kiro_crew.platform import update_channel_move

    try:
        update_channel_move.settle(installed_channel)
    except OSError:
        logger.warning("Could not clear the channel move record", exc_info=True)


def _build_on_channel(channel: str) -> bool:
    """Could the RUNNING build have come from *channel*'s feed?

    An LTS build is only on ``lts``. Otherwise read off the version stamp (:func:`kiro_crew.release_channel.channel`): a
    nightly stamp is only on nightly, and a bare release stamp only on stable. An
    rc stamp may be on insider or on stable, because a promoted stable release keeps
    its insider stamp (``0.4.1rc1``); the channel move record
    (:mod:`kiro_crew.platform.update_channel_move`) tells those two apart.
    """
    from kiro_crew.edition import is_lts
    from kiro_crew.release_channel import channel as stamped_channel

    # An LTS build follows `lts` whatever its stamp says (RFC LTS edition D11).
    if is_lts():
        return channel == "lts"
    lane = stamped_channel(_running_version)
    if lane == "insider":
        return channel in ("insider", "stable")
    return lane == channel


def _one_click_hold(request: web.Request, version: str, channel: str, *, move_pending: bool) -> str:
    """Why this managed-venv arm still needs ``kirocrew update approve``, or ``""``.

    ``""`` means one click installs it (decision entry "a same-channel signed update
    installs with one click"): a newer release of the channel this build came from,
    from the official update CDN, asked for by the dashboard owner, on a host whose
    policy lets updates install unattended. Those are the releases "Update the
    gateway automatically" installs with no approval at all, and the owner can turn
    that on from the same sign-in, so a host step there protects nothing.

    Everything else keeps the host approval, and the answer names which case:

    * ``caller``: not the machine owner's own dashboard session. A Shared Crew
      teammate, an agent presenting ``X-Internal-Secret`` (this route admits it, to
      ask for an update) and any other caller can only ask.
    * ``channel_move``: the verdict is a pending channel move, the channel was
      switched since this install came from it (the record survives a restart), or
      this build's stamp is not on that channel.
    * ``downgrade``: the release is not newer than the running build.
    * ``update_source``: ``KIROCREW_CDN_BASE`` overrides the update source.
    * ``policy``: the security policy turned unattended installs off
      (``updates.unattended_apply: false``). A command provider never reaches here:
      the arm refuses it first.

    Sync: reads the channel file, the environment and the security policy, so the
    caller offloads it.
    """
    import os

    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.platform.update_governance import unattended_apply_allowed

    if request.get("internal_auth") or not is_host_owner_dashboard_request(request):
        return HOLD_CALLER
    from kiro_crew.platform import update_channel_move

    if move_pending or update_channel_move.moved_from() or not _build_on_channel(channel):
        return HOLD_CHANNEL_MOVE
    if _is_newer(version, _running_version) is not True:
        return HOLD_DOWNGRADE
    if (os.environ.get("KIROCREW_CDN_BASE") or "").strip():
        return HOLD_UPDATE_SOURCE
    if not unattended_apply_allowed():
        return HOLD_POLICY
    return ""


async def api_update_approve(request: web.Request) -> web.Response:
    """POST /api/update/approve — consume the nonce and run the shadow apply.

    Called by ``kirocrew update approve`` on the gateway host, which read the
    nonce from the data home. On success the apply runs as a background task
    through :func:`kiro_crew.platform.wheel_apply.run_wheel_apply`, the path the
    gateway's unattended apply runs too: shadow build + verify + promote (all
    off-loop), then STAGES the promoted tree ("update ready, restart to use it"):
    it never restarts the gateway. Progress goes on the update SSE feed. A
    shutdown or an exec restart stops it first.
    """
    if not _loopback_peer(request):
        return web.json_response(
            {
                "error": "approval is accepted from the gateway host only",
                "code": "approve_not_local",
            },
            status=403,
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict) or not isinstance(body.get("nonce"), str):
        return web.json_response(
            {"error": "nonce must be a string", "code": "invalid_nonce"}, status=400
        )
    from kiro_crew.platform import update_stepup

    nonce = body["nonce"]

    async def _consume() -> tuple[str, str]:
        try:
            pending = await asyncio.to_thread(update_stepup.consume, nonce)
        except update_stepup.StepUpError as exc:
            raise _ClaimRefused(403, str(exc)) from exc
        return pending.version, pending.channel

    return await _start_approved_apply(request, _APPROVE_LANE, _consume)


async def _start_approved_apply(
    request: web.Request,
    lane: _ApplyLane,
    claim: Callable[[], Awaitable[tuple[str, str]]],
) -> web.Response:
    """Run every check an approved install needs, then start the shadow apply.

    *claim* names what installs, ``(version, channel)``: the approve route consumes
    the nonce, the one-click arm returns the version it re-checked. It runs only
    after the checks that do not depend on it, with the update lock held, so a
    refused attempt leaves a nonce unspent; raising :class:`_ClaimRefused` refuses
    the install, audited. The checks after it, the audit and the launch are the
    same for both routes.
    """
    # Function-local: boot-path rule, same as the other update handlers.
    from kiro_crew.platform import wheel_apply
    from kiro_crew.platform.wheel_engine import (
        WheelUpdateError,
        check_release_version,
        hold_update_lock,
        release_update_lock,
    )

    prefix = lane.prefix
    # A policy-defined command provider OWNS updates on this host, and its
    # commands never read the built-in mechanism this endpoint drives. Checked
    # here, not just at arm: a provider installed in the window between the two
    # must win — the armed request predates the policy, and a host approval is
    # not authority to bypass it.
    if resolve_provider() is not None:
        return web.json_response(
            {
                "error": "updates on this host are managed by policy",
                "code": f"{prefix}_policy_managed",
                "governance": True,
            },
            status=409,
        )
    # Every refusal that does not depend on the claim itself runs BEFORE it, so a
    # refused attempt leaves an armed request intact: the preflight (a pinned
    # fleet's policy decides where this host may take code from, and an approval
    # is not that authority), the memory copy's readiness, and the update lock,
    # which is then HELD through the apply so "is another update running" is
    # decided exactly once.
    try:
        feed_base, artifact_base = wheel_apply.preflight_bases()
    except wheel_apply.WheelApplyRefused as exc:
        if exc.code == "blocked_by_policy":
            logger.warning("In-app update approval refused by source pin: %s", exc.message)
            return web.json_response(
                {"error": exc.message, "code": f"{prefix}_blocked_by_policy", "governance": True},
                status=403,
            )
        return web.json_response({"error": exc.message, "code": f"{prefix}_bad_cdn"}, status=409)
    try:
        await asyncio.to_thread(wheel_apply.check_memory_ready)
    except WheelUpdateError as exc:
        outcome = wheel_apply.classify(exc)
        code = f"{prefix}_memory_preparing" if outcome.status == "deferred" else f"{prefix}_memory"
        return web.json_response({"error": outcome.message, "code": code}, status=409)
    state: DashboardState = request.app["state"]
    if (
        state._gateway_restart_in_progress is True
        or getattr(state, "_restart_commit_hold", None) is not None
    ):
        # A restart under way, or promised by a committed `restart --when-idle`,
        # would stop the apply before it could be audited.
        return web.json_response(
            {
                "error": f"the gateway is restarting; {lane.again} once it is back",
                "code": f"{prefix}_restarting",
            },
            status=409,
        )
    try:
        lock_fd = await asyncio.to_thread(hold_update_lock)
    except WheelUpdateError as exc:
        outcome = wheel_apply.classify(exc)
        code = f"{prefix}_busy" if outcome.status == "busy" else f"{prefix}_lock_failed"
        return web.json_response({"error": outcome.message, "code": code}, status=409)

    # SEL-audited at every verdict: an approval is a code-install
    # authorization, which is exactly the class of event the audit chain
    # exists to reconstruct. `caller` is the transport identity — the nonce
    # proves host-locality, not a person; a one-click install is the dashboard
    # owner's session.
    async def _audit(
        outcome: str, error: str = "", resources: str = "", required: bool = False
    ) -> None:
        await _audit_update_event(
            request,
            operation=lane.operation,
            outcome=outcome,
            error=error,
            resources=resources,
            required=required,
            caller=str(request.get("user") or "") if lane.audit_session_user else "",
        )

    async def _refuse(response: web.Response) -> web.Response:
        await asyncio.shield(asyncio.to_thread(release_update_lock, lock_fd))
        return response

    try:
        version, channel = await claim()
    except _ClaimRefused as exc:
        await _audit("denied", error=exc.error)
        return await _refuse(
            web.json_response({"error": exc.error, "code": f"{prefix}_refused"}, status=exc.status)
        )
    try:
        check_release_version(version)
    except WheelUpdateError as exc:
        await _audit("denied", error=str(exc))
        return await _refuse(
            web.json_response({"error": str(exc), "code": f"{prefix}_refused"}, status=409)
        )
    if _downgrade_target_below_min_version(version, channel):
        error = "selected release is below the required minimum version"
        await _audit("denied", error=error, resources=f"v{version} ({channel})")
        return await _refuse(
            web.json_response(
                {"error": error, "code": f"{prefix}_below_min_version", "governance": True},
                status=409,
            )
        )
    # The request names a channel; a policy pinned since (``updates.channel``)
    # decides which channel this host may take code from, as the source pin does.
    # The same check the engine runs under the lock, asked here so the refusal is
    # audited and named before the apply starts.
    from kiro_crew.platform.wheel_engine import check_policy_channel

    try:
        await asyncio.to_thread(check_policy_channel, channel)
    except WheelUpdateError as exc:
        error = str(exc)
        await _audit("denied", error=error, resources=f"v{version} ({channel})")
        return await _refuse(
            web.json_response(
                {"error": error, "code": f"{prefix}_blocked_by_policy", "governance": True},
                status=403,
            )
        )
    try:
        await _audit("granted", resources=f"v{version} ({channel})", required=True)
    except Exception:
        # The fail-closed direction: no code install proceeds without its audit
        # record. A consumed nonce is single-use, so this costs a re-arm.
        logger.error(
            "%s audit could not be written; refusing unaudited install",
            lane.operation,
            exc_info=True,
        )
        return await _refuse(
            web.json_response(
                {
                    "error": "approval audit could not be recorded; the update was not started",
                    "code": f"{prefix}_audit_failed",
                },
                status=503,
            )
        )

    if await asyncio.to_thread(wheel_apply.relaunch_before_apply):
        # This gateway loads its code through the stable link: promoting under it
        # would mix the new version's modules into a process that keeps serving,
        # and a clicked update never restarts one. The approval arms the update
        # instead, and the boot-time apply promotes before the listeners bind.
        if _is_newer(version, _running_version) is not True:
            # The boot-time `kirocrew update` installs the newest release and
            # finds nothing newer than this one, so an arm for a channel move or
            # a downgrade would be cleared as applied. Say so rather than arm it.
            error = (
                "this gateway runs from the stable link; restart the gateway, "
                f"then {lane.after_restart}"
            )
            await _audit("denied", error=error, resources=f"v{version}")
            return await _refuse(
                web.json_response({"error": error, "code": "restart_first"}, status=409)
            )
        await asyncio.to_thread(update_next_start.arm, version, by=lane.armed_by)
        await _audit("success", resources=f"v{version} armed for the next start")
        # The terminal frame the approval consumers render: the panel shows it as
        # staged, and the CLI prints it, instead of waiting on an install that
        # will not start in this process.
        state.push_update_progress("done", f"v{version} is armed. It installs at the next start.")
        state.push_refresh("update_available")
        return await _refuse(
            web.json_response(
                {"ok": True, "status": "armed", "armed": True, "version": version},
                status=202,
            )
        )

    # Asked before the promotion moves the launcher it compares against.
    reattach = await asyncio.to_thread(wheel_apply.userns_reattach_needed, version)

    restart_pending_error = f"a restart is pending; {lane.again} once it is back"

    async def _apply() -> None:
        # The install is counted in flight only from `run_wheel_apply` on, so a
        # restart admitted between the launch and this step found nothing to wait for.
        # That includes one that closed turn admission for its last count of
        # running work (the overnight restart) and has not started yet.
        if (
            getattr(state, "_restart_commit_hold", None) is not None
            or state._gateway_restart_in_progress is True
            or getattr(getattr(state, "sessions", None), "admission_closed", False) is True
        ):
            await asyncio.shield(asyncio.to_thread(release_update_lock, lock_fd))
            await _audit("denied", error=restart_pending_error, resources=f"v{version}")
            # A dashboard restart has already pushed `restarting`, and a failure
            # after it reads as that restart refused.
            if state._gateway_restart_in_progress is not True:
                state.push_update_progress("failed", restart_pending_error)
                state.push_refresh("update_failed")
            return
        state.push_refresh("updating")
        outcome = await wheel_apply.run_wheel_apply(
            channel=channel,
            version=version,
            feed_base=feed_base,
            artifact_base=artifact_base,
            state=state,
            held_lock_fd=lock_fd,
        )
        resources = f"v{version}"
        if outcome.status == "promoted":
            await _audit("success", resources=f"{resources} promoted")
            if reattach:
                state.notify(
                    "update",
                    f"Kiro Crew {version}: re-attach the sandbox profile",
                    wheel_apply.userns_reattach_after_apply(version),
                    waits_on_person=True,
                )
            if not await asyncio.to_thread(wheel_apply.restart_reaches, version):
                # A restart would exec the running version again; say so instead.
                remedy = wheel_apply.restart_unreachable_remedy(version, channel)
                logger.error("In-app wheel update to v%s: %s", version, remedy)
                state.push_update_progress("failed", remedy)
                state.push_refresh("update_failed")
                return
            # Promoted and approved by a person, and STAGED only: a running
            # gateway is never restarted for an update (decision entry "updates
            # never restart a running gateway"). The new version starts at the
            # next stop or restart a person chooses.
            logger.info(
                "In-app wheel update to v%s promoted; it starts at the next restart", version
            )
            update_restart_ready.mark(update_restart_ready.REASON_STAGED, version=version)
            # An approved install from the channel this install follows: from now
            # on it came from that channel, so its next release is same-channel.
            await asyncio.to_thread(_settle_channel_move, channel)
            state.push_update_progress("done", f"v{version} installed. Restart to use it.")
            state.push_refresh("update_available")
            return
        if outcome.status == "cancelled":
            # A deliberate stop (a shutdown, an exec), not a failed install: no
            # failure is pushed over the restart or shutdown the stop belongs to.
            await _audit("cancelled", error=outcome.message, resources=resources)
            return
        await _audit("failed", error=outcome.message, resources=resources)
        detail = outcome.message
        if outcome.status == "incompatible":
            detail = f"{detail}. {wheel_apply.incompatible_remedy(channel)}"
        state.push_update_progress("failed", detail)
        state.push_refresh("update_failed")

    # Read again with no await before the launch: a committed `restart
    # --when-idle` hold or a dashboard restart begun during the awaits above
    # would stop the install partway, and the check at the top ran before them.
    if (
        getattr(state, "_restart_commit_hold", None) is not None
        or state._gateway_restart_in_progress is True
    ):
        await _audit("denied", error=restart_pending_error, resources=f"v{version}")
        return await _refuse(
            web.json_response(
                {"error": restart_pending_error, "code": "restart_pending"}, status=409
            )
        )
    task = asyncio.create_task(_apply())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return web.json_response({"ok": True, "status": "applying", "version": version})
