"""Dashboard handlers for Kiro Crew's own KAS engine bundle (Settings > Agent Harness).

Two routes thin over :mod:`kiro_crew.agent_sdk.kas_bundle`, plus the owner's
``POST /api/kas-bundle/kiro-cli-notice/dismiss``, which closes the one-time Kiro CLI
removal notice the status reply carries (:mod:`kiro_crew.kiro_cli_removed_notice`),
and ``POST /api/kas-bundle/kiro-cli-copied/dismiss``, which closes the one-time
banner that a gateway start copied kiro-cli's sign-in (:mod:`kiro_crew.auth.kiro_cli_adopt`):

* ``GET /api/kas-bundle`` -- the pinned version, whether it is installed, whether
  ``agent.kas_bundle`` is on and whether the last KAS spawn ran on that choice, the
  state of an install this gateway is running, and why this host cannot run the
  engine when it cannot.
* ``POST /api/kas-bundle/install`` -- install this release's pinned engine in the
  background. Owner-only and SEL-audited: it writes the gateway-owned ``engines``
  leaf and fetches ~55 MB, so a non-owner allowed user gets a coded 403.

The switch itself is NOT here. It is ``agent.kas_bundle`` and goes through the
ordinary config PATCH, so it carries the same validation, audit and
restart-required marking as every other setting.

The install runs in the GATEWAY process (outside every agent sandbox), which is
the only place the ``engines`` leaf is writable. One install per gateway at a
time: a second POST while one is running answers the running one's state rather
than starting another, so a double click cannot race two writers into the same
staging directory. The in-flight state lives on the aiohttp app, not in a module
global, so two apps in one process (tests) do not see each other's install.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import kiro_cli_removed_notice
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import (
    is_host_owner_dashboard_request,
    is_owner_dashboard_request,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_STATE_KEY = "kas_bundle_install"


def _install_state(app: web.Application) -> dict[str, Any]:
    state = app.get(_STATE_KEY)
    if not isinstance(state, dict):
        state = {"task": None, "error": "", "done": 0, "total": 0}
        app[_STATE_KEY] = state
    return state


def _installing(state: dict[str, Any]) -> bool:
    task = state.get("task")
    return isinstance(task, asyncio.Task) and not task.done()


def _status_payload(app: web.Application) -> dict[str, Any]:
    """Blocking (reads config and the engines directory); call off the loop."""
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.agent_sdk.kas_bundle import host_pin_version, pinned_version

    # Every KAS spawn runs Crew's own engine (``acp/kas_route.py``); a saved
    # ``agent.kas_bundle`` is ignored, so there is no choice to report and no
    # restart a choice could be waiting on.
    last_route = kas_bundle.last_kas_route()
    installed = kas_bundle.installed_bundle()
    state = _install_state(app)
    # The gateway's one installer also runs installs a KAS spawn started; this
    # app's own task is one of its callers, so either counts as installing.
    shared = kas_bundle.engine_install_snapshot()
    own = _installing(state)
    if own or not shared["running"]:
        done, total = int(state.get("done") or 0), int(state.get("total") or 0)
    else:
        done, total = shared["done"], shared["total"]
    host_unsupported = (
        kas_bundle.host_unsupported_reason() or shared["host_unsupported"]
        if installed is None
        else ""
    )
    error = (str(state.get("error") or "") or shared["error"]) if installed is None else ""
    return {
        "enabled": True,
        # The engine KAS runs on: always Crew's own. ``engine_only`` tells the card
        # that Kiro CLI is not an engine KAS can run on, so it offers no switch.
        "engine_choice": "engine",
        "choice_saved": True,
        "engine_only": True,
        "restart_pending": False,
        "pinned_version": host_pin_version(),
        "runs_version": pinned_version(),
        "installed": (
            {
                "version": installed.version,
                "node_version": installed.node_version,
                "bundled": installed.bundled,
            }
            if installed is not None
            else None
        ),
        "installing": own or shared["running"],
        "progress": {"done": done, "total": total},
        # A failed install, this app's own or a spawn's, is reported until the
        # engine is installed; once it is, no earlier failure is current. When the
        # host cannot run the engine, that reason is the error: an older failure
        # (an offline install, say) would only give stale advice.
        "error": (host_unsupported or error) if error else "",
        # Why this host cannot run the engine (glibc, OS or architecture, or no
        # build for it in the manifest the last install fetched), '' when it can:
        # every install here is refused, so the panel offers none.
        "host_unsupported": host_unsupported,
        # The route the last KAS spawn took (``acp/kas_route.py``), so the panel
        # can say when Crew's own engine was chosen because kiro-cli cannot run.
        # ``None`` before the first KAS spawn in this gateway.
        "route": last_route,
    }


def _chat_needs_sign_in() -> bool:
    """``agent_sdk.kas_bundle.chat_needs_sign_in``: a new chat would fail without a sign-in."""
    from kiro_crew.agent_sdk import kas_bundle

    return kas_bundle.chat_needs_sign_in()


def _kas_needs_sign_in() -> bool:
    """``agent_sdk.kas_bundle.bundle_route_lacks_sign_in``: a KAS chat would fail without one."""
    from kiro_crew.agent_sdk import kas_bundle

    return kas_bundle.bundle_route_lacks_sign_in()


def _reply_fields(
    app: web.Application, *, owner: bool, host_owner: bool, notice_owner: bool = False
) -> dict[str, Any]:
    """Blocking: the whole reply, from one read of kiro-cli's sign-in store.

    Each sign-in question below reads that store, and each read writes a
    synchronous SEL audit row; the dashboard polls this reply, so the questions
    share one read (``lts_sign_in.one_kiro_cli_store_read``).
    """
    from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in
    from kiro_crew.lts_sign_in import one_kiro_cli_store_read

    with one_kiro_cli_store_read():
        payload = _status_payload(app)
        # Owner gate: this is the Crew's state, which a teammate's Overview reads
        # too. Signing in on it is the machine owner's
        # (``kas_login._require_machine_owner``), so the dashboard offers a
        # teammate no sign-in for it.
        payload["chat_needs_sign_in"] = owner and _chat_needs_sign_in()
        # The same question for a chat that runs on KAS whatever the main harness
        # is: the chat's sign-in strip asks it once it has read the chat's harness.
        payload["kas_needs_sign_in"] = owner and _kas_needs_sign_in()
        # Owner only as well: which sign-in this host's chats run on is the owner's
        # to see. warn=False: the dashboard polls this.
        signin = engine_sign_in(warn=False) if owner else None
        payload["api_key_in_use"] = signin is not None and signin.kind == API_KEY
        payload["api_key_ignored"] = signin is not None and signin.key_ignored
        if host_owner:
            # The Kiro account form's key line: saved in .env, first, its last
            # characters. Never the key.
            from kiro_crew.dashboard.handlers.kas_api_key import key_status

            payload.update(key_status())
        # No sign-in moves chats between engines: every KAS chat runs on Crew's own.
        payload["sign_in_moves_to_engine"] = False
    # Owner only: the one-time notice that this install's Kiro CLI setup now runs on
    # Crew's own engine (kiro_cli_removed_notice). The machine owner only: a Shared
    # Crew teammate the owner gate admits never sees it, and neither does a pane the
    # relay forwards (notice_owner is False there).
    payload["kiro_cli_removed_notice"] = notice_owner and kiro_cli_removed_notice.should_show()
    # The machine owner only, as that notice: the one-time banner that a gateway
    # start copied kiro-cli's sign-in into Kiro Crew's (``auth.kiro_cli_adopt``).
    # ``kiro_cli_sign_in_copied_company`` names it: a company sign-in's host, or ""
    # for an AWS Builder ID. Reads two small markers, never kiro-cli's store.
    copied = _kiro_cli_copied_notice() if notice_owner else None
    payload["kiro_cli_sign_in_copied"] = copied is not None
    payload["kiro_cli_sign_in_copied_company"] = copied or ""
    from kiro_crew.agent_sdk.backends import FLOOR_DENIED_REFUSAL, floor_denied_by_policy

    # A policy that denies every harness keeps KAS listed only as a placeholder
    # whose spawn refuses: the onboarding tour must not call the agent ready. The
    # refusal is the spawn's own sentence, shown verbatim. Set at boot; no IO.
    denied = floor_denied_by_policy()
    payload["policy_denies_every_harness"] = denied
    payload["policy_refusal"] = FLOOR_DENIED_REFUSAL if denied else ""
    return payload


async def _reply_payload(request: web.Request) -> dict[str, Any]:
    """The status both routes answer with, so every reply carries every field.

    The dashboard stores either reply in one cache entry: an install reply that
    left ``chat_needs_sign_in`` out would hide the chat's sign-in mid-flow.
    """
    return await asyncio.to_thread(
        _reply_fields,
        request.app,
        owner=is_owner_dashboard_request(request),
        host_owner=is_host_owner_dashboard_request(request),
        notice_owner=_notice_owner(request),
    )


def _notice_owner(request: web.Request) -> bool:
    """Whether *request* is the machine owner's own, for the Kiro CLI notice.

    A pane the relay forwards presents the owner's credential for a capability
    holder, so it neither sees the notice nor closes it for the owner."""
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    return not relayed_by_pane(request) and is_host_owner_dashboard_request(request)


async def api_kas_bundle_status(request: web.Request) -> web.Response:
    return web.json_response(await _reply_payload(request))


async def api_kiro_cli_removed_notice_dismiss(request: web.Request) -> web.Response:
    """``POST /api/kas-bundle/kiro-cli-notice/dismiss``: close the notice for this install.

    The machine owner only, like the notice itself: a Shared Crew teammate the
    owner gate admits is refused too. Writes one marker in the data home, so the
    notice stays closed in every browser.
    """
    if not _notice_owner(request):
        return _owner_denial_response(
            request, "Only the dashboard owner can close the Kiro CLI notice."
        )
    if not await asyncio.to_thread(kiro_cli_removed_notice.dismiss):
        return web.json_response(
            {
                "error": "Could not save that the notice was read; see the gateway log.",
                "code": "notice_dismiss_failed",
            },
            status=500,
        )
    return web.json_response({"kiro_cli_removed_notice": False})


def _kiro_cli_copied_notice() -> str | None:
    """``kiro_cli_adopt.copied_notice`` on the gateway's vault. Blocking; never raises."""
    from kiro_crew.auth import kiro_cli_adopt
    from kiro_crew.auth.bridge import default_token_store

    try:
        return kiro_cli_adopt.copied_notice(default_token_store())
    except Exception:  # noqa: BLE001 - no vault shows no banner
        return None


async def api_kiro_cli_copied_notice_dismiss(request: web.Request) -> web.Response:
    """``POST /api/kas-bundle/kiro-cli-copied/dismiss``: close the copied-sign-in banner for good.

    The machine owner only, like the banner: a Shared Crew teammate and a pane the
    relay forwards are refused. One marker in ``<data_home>/kas/``, so it stays
    closed in every browser.
    """
    if not _notice_owner(request):
        return _owner_denial_response(
            request, "Only the dashboard owner can close the Kiro CLI sign-in notice."
        )
    from kiro_crew.auth import kiro_cli_adopt
    from kiro_crew.auth.bridge import default_token_store

    def _close() -> bool:
        try:
            return kiro_cli_adopt.close_copied_notice(default_token_store())
        except Exception:  # noqa: BLE001 - reported as the failure below
            return False

    if not await asyncio.to_thread(_close):
        return web.json_response(
            {
                "error": "Could not save that the notice was closed; see the gateway log.",
                "code": "notice_dismiss_failed",
            },
            status=500,
        )
    return web.json_response({"kiro_cli_sign_in_copied": False})


async def _audit(request: web.Request, outcome: str, error: str = "") -> None:
    user = request.get("user", "")

    def _log() -> None:
        sel().log_api_access(
            caller=str(user) if user else "dashboard-user",
            operation="kas_bundle_install",
            outcome=outcome,
            source="dashboard",
            resources=request.path,
            error=error,
        )

    try:
        await asyncio.to_thread(_log)
    except Exception:
        logger.debug("Could not audit KAS bundle install", exc_info=True)


def _run_install(state: dict[str, Any]) -> None:
    """The blocking install. Progress is summed across the two artifacts."""
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig

    totals: dict[str, tuple[int, int]] = {}

    def _on_progress(label: str, done: int, total: int) -> None:
        totals[label] = (done, total)
        state["done"] = sum(d for d, _ in totals.values())
        state["total"] = sum(t for _, t in totals.values())

    # Through the gateway's one installer, so a click while a KAS spawn is
    # installing waits for that install instead of racing it.
    kas_bundle.install_pinned_engine(
        KiroCrewConfig.load().agent.kas_bundle_url, caller="dashboard", on_progress=_on_progress
    )


async def _install_task(state: dict[str, Any]) -> None:
    from kiro_crew.agent_sdk.backend_install import forget_probe
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_bundle import KasBundleError

    try:
        await asyncio.to_thread(_run_install, state)
        # The Agent Harness panel's KAS row answers from the install probe, which
        # on the bundle route reads the engine this just laid down; its cached
        # "missing" verdict would otherwise outlive the install for the TTL.
        forget_probe(ACP_BACKEND_KAS)
    except KasBundleError as exc:
        # KasBundleError's text is the remedy and names no credential.
        state["error"] = str(exc)
        logger.warning("KAS bundle install failed: %s", exc)
    except Exception:
        state["error"] = "The KAS engine install failed; see the gateway log."
        logger.exception("KAS bundle install failed")


async def api_kas_bundle_install(request: web.Request) -> web.Response:
    if not is_owner_dashboard_request(request):
        await _audit(request, "denied", error="non-owner caller")
        # The caller is refused above. The shared tail only picks the label: 401
        # ``stale_session_reauth`` for a session signed before the owner was
        # configured, 403 ``owner_only`` for everyone else.
        return _owner_denial_response(
            request, "Only the dashboard owner can install the KAS engine."
        )
    state = _install_state(request.app)
    if not _installing(state):
        state.update(error="", done=0, total=0)
        state["task"] = asyncio.create_task(_install_task(state))
        await _audit(request, "started")
    return web.json_response(await _reply_payload(request), status=202)
