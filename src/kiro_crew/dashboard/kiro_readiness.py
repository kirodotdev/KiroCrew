"""Shared pre-enqueue guard for Kiro-backed dashboard sessions.

Readiness is probed once at gateway start and then only on an explicit user
action (see ``kiro_prerequisite.KiroPrerequisiteService.session_ready``), so the
latched value can be arbitrarily stale. That splits the callers in two:

* **Ordinary sends are UNGATED.** A stale not-ready value must never block a
  send: the real ACP attempt is the authority, and it reports a signed-out CLI as
  an actionable ``AcpAuthRequired`` error in the chat transcript. Blocking on
  latched state was the stuck case — a user who signed in from a terminal stayed
  locked out until something re-probed. These handlers mutate nothing before the
  turn, so a failed turn costs only an error card.
* **Endpoints that act BEFORE the turn still BLOCK**
  (:func:`reject_if_kiro_unverified`) — the poll-driven ``kiro-cli`` spawn sites
  and the destructive reruns. Neither can rely on the ACP attempt as its
  authority: one has no turn at all, the other has already rewritten durable
  history by the time the turn fails. See
  ``docs/system-specs/modules/acp-client.md`` § "Poll-driven spawn sites are
  readiness-gated". The reruns and ``POST /v1/chat/completions`` block only
  while their turn runs on a harness that signs in via kiro-cli
  (:func:`rerun_signs_in_via_kiro_cli`). The callers that only start a session
  turn are also authorized by Crew's own sign-in when that turn runs on the KAS
  engine bundle or a relay entered through ``kiro-cli-chat`` on Crew's vault,
  neither of which needs kiro-cli's sign-in (:func:`kas_crew_signin_ready`).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.acp_backends import backends_retired_by_host_logout
from kiro_crew.kiro_prerequisite import (
    KiroPrerequisiteService,
    _combine_identity_fingerprints,
    _identity_components,
    identity_component_dropped,
    identity_stamp_mismatch,
    spawn_identity_of,
    spawned_under,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.session import SessionManager

logger = logging.getLogger(__name__)

# The one 503 ``code`` every "Kiro CLI must be signed in" refusal carries, so a
# client can tell a sign-in wall from any other degraded answer. Public because a
# SECOND spawn site reaches the same verdict a different way: ``GET /api/models``
# detects an EXPIRED mid-session login from ``--list-models`` auth stderr (the
# readiness latch is stale-true there, so this gate's own refusal never fires) and
# must answer with the identical code so the dashboard shows one sign-in message.
KIRO_PREREQUISITE_REQUIRED_CODE = "kiro_prerequisite_required"
_KIRO_NOT_READY_RESPONSE = {
    "error": "Kiro CLI setup or sign-in is required before starting a session.",
    "code": KIRO_PREREQUISITE_REQUIRED_CODE,
}
# A probe that timed out is not a sign-in wall, so it must not carry that code: the
# dashboard would tell a user whose CLI may be installed and signed in to sign in.
KIRO_PROBE_TIMED_OUT_CODE = "kiro_probe_timed_out"
_KIRO_PROBE_TIMED_OUT_RESPONSE = {
    "error": "The Kiro CLI check timed out. The CLI may be installed and signed in; "
    "try again in a moment.",
    "code": KIRO_PROBE_TIMED_OUT_CODE,
}
# A KAS turn Crew's own sign-in may not serve (:func:`kas_turn_verdict`). kiro-cli is
# never asked for it, so this is not kiro-cli's code: the remedy is another sign-in.
KAS_TURN_REFUSED_CODE = "kas_turn_refused"

#: :func:`kas_turn_verdict`'s answers.
KAS_TURN_READY = "ready"
KAS_TURN_REFUSED = "refused"
KAS_TURN_NOT_KAS_ROUTE = "not_kas_route"


def is_probe_timeout_refusal(refusal: web.Response) -> bool:
    """Whether *refusal* is the gate's timed-out answer, not its sign-in wall.

    Read from the answer the gate gave, never from the service again: a probe
    can land between the gate's read and a second one.
    """
    try:
        body = json.loads(refusal.text or "")
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("code") == KIRO_PROBE_TIMED_OUT_CODE


# When was the current refusal last reported at WARNING? ``None`` means "not yet, warn
# now". Module-level because the gate must work with no service at all (the fail-closed
# path has no object to hang state on), matching ``mcp_discovery``'s module-level
# warn-once ledgers. See :func:`_warn_refused_once` for why it is one cell rather than
# a per-path ledger.
_refusal_warned_at: float | None = None

# Longest an ongoing outage may stay silent at WARNING. Clearing on authorize
# (:func:`_clear_refusal_warning`) re-arms immediately when a gated caller OBSERVES the
# recovery, but nothing observes a recovery on a gateway whose dashboard is closed and
# whose pollers have stopped, and the flag would then still be set when the NEXT outage
# began — the subtler silence this whole mechanism exists to avoid. A floor makes the
# guarantee unconditional: no outage is ever quiet for longer than this, whether or not
# a recovery was ever seen. 30 minutes is ~2 lines/hour against a 1000-entry ring, four
# orders below what one line per refused request costs.
_REFUSAL_REWARN_SECS = 1800.0

# Indirected so a test can advance it without touching the ``time`` module globally,
# the same clock-injection shape ``KiroPrerequisiteService`` uses for its own staleness.
_clock = time.monotonic

# How stale a probe may be and still authorize a DESTRUCTIVE rerun. Small enough
# that an external logout cannot linger behind this gate before history is
# rewritten, large enough that a burst of callers collapses onto one probe. The
# reruns are rare and human-paced, so the tight bound costs nothing here.
_VERIFY_MAX_AGE_SECS = 30.0

# How stale a probe may be and still authorize the ``/api/sessions/usage``
# poll gate. The 30s bound above is a poison for it: that bound expires at almost
# every tick, so whichever request lands first after expiry runs a full
# ``whoami`` probe INLINE and waits seconds on it, which is the credit pill
# periodically hanging. The gate exists only to keep a signed-out gateway from
# spawning a browser-opening CLI on a timer, and that threat tolerates a wide
# window: the worst case of a longer bound is one such spawn up to this long
# after an external logout, where the tight bound is one every poll interval. A
# real logout is also caught sooner by the identity-change re-probe and by
# Refresh. The usage spawn is itself throttled to one fetch per
# ``_USAGE_REFRESH_SECS`` (600s), so the wide window cannot storm it; five
# minutes is comfortably longer than the poll interval, so a healthy latch
# authorizes many polls between probes and the periodic probe keeps the single
# service-wide latch warm for the tight-bound callers.
_POLL_GATE_MAX_AGE_SECS = 300.0


async def kiro_session_ready(service: object) -> bool:
    """Return the service's latched readiness. Fails closed on a bad service."""

    if not isinstance(service, KiroPrerequisiteService):
        return False
    return await service.session_ready()


async def kiro_verified_ready(
    service: object, *, max_age_secs: float = _VERIFY_MAX_AGE_SECS
) -> bool:
    """Return readiness backed by a probe no older than *max_age_secs*.

    The latch alone cannot authorize these callers. It is written at boot and
    narrowed only when a chat turn observes ``AcpAuthRequired``, so an external
    logout with no chat turn in between leaves it ``ready=True`` indefinitely —
    and every one of this gate's callers acts irreversibly on that answer
    (deletes history, or spawns a browser-opening ``kiro-cli``). "Probe at boot
    only" is the right rule for the send path, which risks nothing; it is the
    wrong rule for authorization.

    So this re-probes when the latch is older than *max_age_secs*. That is
    bounded work — it happens only on a destructive rerun or a poll tick, never
    on the message hot path — and the service's own short cache collapses bursts
    (e.g. the three destructive routes, or several pollers firing together) into
    one probe.

    The bound is the CALLER's to pass, because the two caller classes carry
    different freshness needs. A destructive rerun rewrites persisted history, so
    it reads on ``_VERIFY_MAX_AGE_SECS`` — tight, since a stale ``ready=True``
    there drops prior turns. A poll-driven spawn site only guards against a
    timed browser login, so it reads on ``_POLL_GATE_MAX_AGE_SECS`` — wide, since
    a tight bound there expires at every poll and forces the probe inline.
    """

    if not isinstance(service, KiroPrerequisiteService):
        return False
    return await service.verified_ready(max_age_secs=max_age_secs)


def _kas_bundle_turn_sync(
    session_key: str | None, config: object = None, *, install_ok: bool = False
) -> bool:
    """True when the turn on *session_key* runs on Crew's installed KAS engine.

    Every KAS spawn runs Crew's own engine (``acp/kas_route.py``), with its
    credential from Crew's own sign-in, never kiro-cli's store. So the conditions
    are two, read per session (:func:`_kas_turn_sync`):

    * the session's own backend is KAS, through ``select_provider_backend``, the
      gate the provider factory uses, with the same inputs: the harness the
      session was created on (``session_backend_pick``) as ``backend_override``,
      which outranks a crewmate pin, and *config*, the session manager's applied
      configuration (``config.json`` runs ahead of it until the watcher applies a
      write; it selects only when no applied one is given). A member thread runs on
      ``agent.member_acp_backend``, so the default backend alone does not name
      the harness its rerun will start on (``None`` is a new or unknown slot,
      which takes the default);
    * an engine is installed, since a spawn with nothing installed installs first
      and may refuse. *install_ok* (a turn that cuts no history) also accepts an
      engine this host can install, which that spawn then installs.

    Blocking (config reads and a stat of the engine record); never raises.
    """
    return _kas_turn_sync(session_key, config, install_ok=install_ok)


def _workload_active() -> bool:
    from kiro_crew import workload_identity

    return workload_identity.active()


def _kas_turn_sync(
    session_key: str | None, config: object = None, *, install_ok: bool = False
) -> bool:
    """True when the turn on *session_key* starts on the KAS harness and can start.

    The backend is the slot handlers' own selection; the engine must be installed,
    or, with *install_ok*, installable here (the spawn installs it).
    Blocking (config reads and a stat); never raises, and an unreadable answer is
    False.
    """
    try:
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

        if config is None:
            config = KiroCrewConfig.load()
        # A pin this gateway cannot start raises here; the except answers False.
        if configured_backend_for_session(session_key, config) == ACP_BACKEND_KAS:
            if kas_bundle.installed_bundle() is not None:  # type: ignore[misc]
                return True
            if install_ok:
                from kiro_crew.agent_sdk.backend_install import _engine_installable_here

                return _engine_installable_here()
        return False
    except Exception as exc:  # noqa: BLE001 - an unreadable answer is not a KAS turn
        logger.debug("Kiro readiness: KAS route probe failed (%s)", type(exc).__name__)
        return False


def _pin_unavailable_sync(session_key: str | None, config: object = None) -> str:
    """The refusal a cold start of *session_key* would get for its Bot's harness pin.

    ``configured_backend_for_session`` raises ``CrewmateHarnessUnavailable`` for a
    pin this gateway cannot start; that text, which names the pin, is the answer.
    ``""`` when the pin can start or no pin applies. Blocking (config reads);
    never raises (any other failure is ``""``, which leaves the old gate).
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

        cfg = config if config is not None else KiroCrewConfig.load()
        try:
            configured_backend_for_session(session_key, cfg)
        except CrewmateHarnessUnavailable as exc:
            return str(exc)
        return ""
    except Exception as exc:  # noqa: BLE001 - the allocation still refuses
        logger.debug("Kiro readiness: pin probe failed (%s)", type(exc).__name__)
        return ""


def _floor_denied_turn_sync(session_key: str | None, config: object = None) -> bool:
    """True when the turn on *session_key* starts on KAS and a policy denies every harness.

    :func:`~kiro_crew.agent_sdk.backends.floor_denied_by_policy` is set at boot, so
    no KAS process of this gateway predates it: the configured selection names the
    turn. Blocking (config reads); never raises, and an unreadable answer is False,
    which leaves the spawn's own refusal to answer.
    """
    try:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, floor_denied_by_policy

        if not floor_denied_by_policy():
            return False
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

        if config is None:
            config = KiroCrewConfig.load()
        return configured_backend_for_session(session_key, config) == ACP_BACKEND_KAS
    except Exception as exc:  # noqa: BLE001 - the spawn still refuses
        logger.debug("Kiro readiness: floor-denied probe failed (%s)", type(exc).__name__)
        return False


def turn_gate_target(state: object, slot_key: object) -> tuple[bool, str | None]:
    """``(harness_turn, session_key)`` for a gate in front of a turn on *slot_key*.

    The session is the one the slot's turns run on (``effective_session_key``);
    a slot that does not exist yet is ``None``, the default backend's session.
    A state or slot this cannot read answers ``(False, None)``: the caller keeps
    the kiro-cli gate rather than being judged as a default-backend session.
    Never raises, so the gate still answers before the handler touches state.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        slots = getattr(state, "_slots", None)
        if slots is None:
            return False, None
        slot = slots.get(slot_key) if slot_key else None
        return True, (effective_session_key(slot) if slot is not None else None)
    except Exception as exc:  # noqa: BLE001 - an unreadable slot keeps the kiro-cli gate
        logger.debug("Kiro readiness: turn session unreadable (%s)", type(exc).__name__)
        return False, None


def provider_runtime(provider: object) -> object:
    """The ACP runtime a live session's provider runs on, or ``None``.

    The session map holds the ``AcpProvider`` wrapper; the runtime lives on the
    ``AcpSessionProvider`` it exposes as ``client``. A bare session provider
    carries the runtime itself. Any other shape reads no runtime. Public because
    the Computer Use inline-image facts (``handlers/computer_use_inline``) read the
    same runtime.
    """
    inner = provider
    if getattr(provider, "_runtime", None) is None:
        inner = getattr(provider, "client", None)
    return getattr(inner, "_runtime", None)


def live_turn_backend(state: object, session_key: str | None) -> str | None:
    """The harness the LIVE session on *session_key* runs on, or ``None`` (no live
    session, or one this cannot read). Reads only in-memory state. Never raises."""
    try:
        sessions = getattr(state, "sessions", None)
        if sessions is None or session_key is None:
            return None
        provider = sessions.get_provider(session_key)
        backend = getattr(provider_runtime(provider), "acp_backend", None)
        return backend if isinstance(backend, str) else None
    except Exception as exc:  # noqa: BLE001 - unreadable reads as no live session
        logger.debug("Kiro readiness: live session backend unreadable (%s)", type(exc).__name__)
        return None


def _live_session_retiring(sessions: Any, session_key: str | None) -> bool:
    """Whether *session_key*'s live session is marked to restart at its next turn
    (``SessionManager.is_retiring``), so a new process, not this one, runs that turn on
    whichever harness. The key is folded as ``get_provider`` folds it. Reads only in-memory
    state. Never raises."""
    try:
        return (
            session_key is not None
            and sessions.is_retiring(sessions._fold_key(session_key)) is True
        )
    except Exception as exc:  # noqa: BLE001 - unknown is not marked
        logger.debug("Kiro readiness: restart mark unreadable (%s)", type(exc).__name__)
        return False


async def _live_provider_dead(state: object, session_key: str | None) -> bool:
    """Whether *session_key*'s provider process has exited, as ``get_or_create`` asks
    (``SessionManager.is_provider_alive``). Unknown (no session, unreadable) is
    not dead, so the live reads below decide as before. Never raises."""
    sessions = getattr(state, "sessions", None)
    if session_key is None or sessions is None:
        return False
    try:
        return await sessions.is_provider_alive(session_key) is False
    except Exception as exc:  # noqa: BLE001 - unknown is not dead
        logger.debug("Kiro readiness: provider liveness unreadable (%s)", type(exc).__name__)
        return False


def live_machine_auth(state: object, session_key: str | None) -> object:
    """The KAS machine-mode settings the LIVE session's process was started with
    (``AcpRuntime._kas_machine_auth``), or None. Reads only in-memory state. Never
    raises."""
    try:
        sessions = getattr(state, "sessions", None)
        if sessions is None or session_key is None:
            return None
        from kiro_crew.agent_sdk.kas_machine import runs_machine_auth

        runtime = provider_runtime(sessions.get_provider(session_key))
        machine = getattr(runtime, "_kas_machine_auth", None)
        return machine if runs_machine_auth(runtime) else None
    except Exception as exc:  # noqa: BLE001 - unreadable reads as callback mode
        logger.debug("Kiro readiness: live machine mode unreadable (%s)", type(exc).__name__)
        return None


def live_key_sign_in(state: object, session_key: str | None) -> bool | None:
    """How the LIVE session's process on Crew's KAS engine bundle signs in, as its launch
    planned: True when the launch handed it ``KIRO_API_KEY`` (``agent.kas_api_key_sign_in``:
    ``AcpRuntime._kas_host_auth`` False with no machine mode), False when Crew's vault
    answers its credential callback, None for no live bundle process, a machine-mode one,
    or one this cannot read. Reads only in-memory state. Never raises."""
    try:
        sessions = getattr(state, "sessions", None)
        if sessions is None or session_key is None:
            return None
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

        runtime = provider_runtime(sessions.get_provider(session_key))
        if (
            getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS
            and getattr(runtime, "_kas_engine_bundle", False) is True
            and getattr(runtime, "_kas_machine_auth", None) is None
        ):
            return getattr(runtime, "_kas_host_auth", None) is False
        return None
    except Exception as exc:  # noqa: BLE001 - unreadable reads as no live bundle process
        logger.debug("Kiro readiness: live sign-in plan unreadable (%s)", type(exc).__name__)
        return None


def live_turn_route(state: object, session_key: str | None) -> bool | None:
    """Whether the LIVE session on *session_key* is served by Crew's sign-in.

    A session that already has a provider runs its next turn on that provider:
    ``SessionManager.get_or_create`` reuses it with no backend check, and
    changing ``agent.acp_backend`` retires only the background runtime. So the
    configured backend does not name the route of a live session's turn; the
    running process does, and this reads it from the spawn plan it recorded
    (``AcpRuntime._kas_engine_bundle`` and ``AcpRuntime._kas_host_auth``).

    * ``None``: no live session (no session map, no key, no provider). The turn
      cold-starts, and the configured selection decides its route.
    * ``True``: the live process is the engine bundle, so its turn spawns no
      kiro-cli; or a KAS relay spawned with ``host_auth`` and not through
      kiro-cli's launcher, whose credential callback Crew answers from the vault
      (the reader loop answers it only then); or, on a workload host, any KAS
      runtime, whose token Crew answers with the Crew's JWT-SVID.
    * ``False``: a live session on any other route, or one whose route cannot be
      read (another provider type, a runtime not spawned yet). It keeps the
      kiro-cli gate: a retained kiro-cli session would fail auth after the
      rerun had already rewritten history.

    Reads only in-memory state on the event loop. Never raises.
    """
    if session_key is None:
        return None
    try:
        sessions = getattr(state, "sessions", None)
        if sessions is None:
            return None
        provider = sessions.get_provider(session_key)
        if provider is None:
            return None
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

        runtime = provider_runtime(provider)
        on_kas = getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS
        if on_kas and _workload_active():
            # On a workload host every KAS runtime, relay included, asks Crew for
            # its token, which is the Crew's JWT-SVID (``kiro_crew.workload_identity``).
            return True
        # Crew's own engine asks Crew for its credential, never kiro-cli.
        crew_served = (
            getattr(runtime, "_kas_engine_bundle", False) is True
            or getattr(runtime, "_kas_host_auth", False) is True
        )
        return on_kas and crew_served
    except Exception as exc:  # noqa: BLE001 - an unreadable live session keeps the gate
        logger.debug("Kiro readiness: live session route unreadable (%s)", type(exc).__name__)
        return False


async def kas_crew_signin_ready(
    session_key: str | None,
    live_route: bool | None = None,
    *,
    config: object = None,
    live_keyed: bool | None = None,
    fresh: bool = True,
    pod_refusal: list[str] | None = None,
    not_renewed: list[bool] | None = None,
) -> bool:
    """True when the turn on *session_key* needs no kiro-cli and Crew's sign-in can serve it.

    *live_route* is :func:`live_turn_route` for that session. A live session is
    judged by the process it is running, never by the configuration: ``False``
    refuses the bypass, ``True`` skips the configured-route check. Only ``None``
    (a cold start) reads the configured selection, from *config* (the session
    manager's applied configuration) when given.

    The turn-starting gate's counterpart of :func:`kiro_verified_ready` for a
    session that runs on the KAS engine bundle or a Crew-owned relay
    (:func:`_kas_bundle_turn_sync`). There the kiro-cli probe answers
    a question the turn never asks (on a host with no kiro-cli it is never
    ready), so the authority is what the engine will ask Crew for:
    :class:`~kiro_crew.auth.provider.KasAuthProvider` resolves it from the vault
    and refreshes it under the identity's lock, the same call that answers the
    engine's ``_kiro/auth/getAccessToken``. With no stored identity, a bundle pod
    given its host's socket asks the host for a token instead. A rejected or
    unattemptable refresh, or no stored identity and no host lend, answers False,
    so a destructive rerun is still refused before history is rewritten -- unless
    the engine signs in with ``KIRO_API_KEY`` instead (``agent.kas_api_key_sign_in``).
    A cold start reads that from the setting
    (:func:`kiro_crew.auth.bridge.api_key_sign_in_applies`); a live process the turn
    keeps from its own launch, *live_keyed* (:func:`live_key_sign_in`; ``None`` for
    one of either owner the turn replaces), which also binds a live process a rerun
    may keep (*live_route* ``None``): ``False`` there needs the vault. Fresh on every
    call; only a caller that rewrites no history passes ``fresh=False``, which lets a
    recent host lend answer (``pod_host_sign_in.READY_CACHE_SECS``) instead of asking
    the host for a token each turn. When that host refuses, the reason is appended to
    *pod_refusal*: the turn is on the bundle and needs the host's sign-in, so no
    kiro-cli sign-in can serve it either. When the sign-in could not be renewed but
    was not refused, *not_renewed* gets whether the organization's own rule was why.
    Never raises.
    """
    from kiro_crew import workload_identity

    if live_route is False:
        return False
    if workload_identity.active():
        # On a workload host every KAS route asks Crew for the token, relay
        # included, and Crew answers with the Crew's JWT-SVID, never the vault.
        # A turn on any other harness, live or cold, keeps the kiro-cli gate.
        if live_route is None and not await asyncio.to_thread(
            functools.partial(_kas_turn_sync, session_key, config, install_ok=not fresh)
        ):
            return False
        return await asyncio.to_thread(workload_identity.ready)
    if live_route is None and not await asyncio.to_thread(
        functools.partial(_kas_bundle_turn_sync, session_key, config, install_ok=not fresh)
    ):
        return False
    try:
        # Deferred: kiro_crew.auth pulls the ``cryptography`` wheel, which must
        # not load on the handlers' import path (see kiro_crew.acp.kas_host_auth).
        from kiro_crew.auth.bridge import api_key_sign_in_applies, default_token_store
        from kiro_crew.auth.provider import (
            KasAuthProvider,
            NotAuthenticated,
            renewal_may_work_later,
        )
        from kiro_crew.auth.refresh import RefreshBlockedByOrganization

        if live_route or live_keyed is False:
            # A live process signs in as its launch planned, whatever the setting is now.
            keyed = live_keyed is True
        else:
            # Every KAS spawn runs Crew's own engine, which signs in with the key
            # whenever the setting applies, agent.kas_api_key_first included.
            keyed = await asyncio.to_thread(api_key_sign_in_applies, os.environ)
        if keyed:
            # The engine signs in with KIRO_API_KEY itself.
            return True
        try:
            await KasAuthProvider(default_token_store(), allow_env_api_key=False).current()
        except NotAuthenticated:
            from kiro_crew import pod_host_sign_in

            # An empty vault spawns no Crew-owned relay, and a sign-out retires a
            # live one, so this turn is on the bundle: a pod given its host's
            # socket asks the host.
            if not pod_host_sign_in.active():
                raise
            if await asyncio.to_thread(pod_host_sign_in.ready, fresh=fresh):
                return True
            if pod_refusal is not None:
                pod_refusal.append(pod_host_sign_in.last_refusal())
            return False
        except Exception as exc:
            if not_renewed is not None and renewal_may_work_later(exc):
                not_renewed.append(isinstance(exc, RefreshBlockedByOrganization))
            raise
    except Exception as exc:  # noqa: BLE001 - an unusable sign-in is not ready
        # Type only: a refresh error's message can carry response bytes.
        logger.debug("Kiro readiness: Crew sign-in cannot serve the turn (%s)", type(exc).__name__)
        return False
    return True


def _stored_sign_in_registered() -> bool:
    """``endpoints.stored_sign_in_registered``, imported off the loop (kiro_crew.auth)."""
    from kiro_crew.auth.login.endpoints import stored_sign_in_registered

    return stored_sign_in_registered()


def _registered_kas_turn_sync(
    session_key: str | None,
    live_route: bool | None,
    config: object,
    live_backend: str | None,
    may_replace: bool,
) -> bool:
    """Whether the turn runs on KAS while the stored sign-in is an edition's own.

    That sign-in is one no local agent may run on (``KasHarness.resolve_spawn``
    refuses it before any route). The backend is chosen as the spawn's provider
    factory chooses it, with no route or install asked: the refusal holds on every
    route, and before the engine is installed. A turn that only reuses a live
    process (*may_replace* False) is judged by that process's own harness
    (*live_backend*): a retained kiro-cli session is not this refusal's. Blocking;
    never raises (an unreadable backend keeps the kiro-cli gate, as on ``main``).
    """
    from kiro_crew.auth.login.endpoints import stored_sign_in_registered

    if not stored_sign_in_registered():
        return False
    return _turn_on_kas(session_key, live_route, config, live_backend, may_replace)


def _turn_on_kas(
    session_key: str | None,
    live_route: bool | None,
    config: object,
    live_backend: str | None,
    may_replace: bool,
) -> bool:
    """Whether the turn runs on KAS, as ``get_or_create`` will start or reuse it.

    A live bundle process is KAS. A turn that only reuses a live process is judged by
    its harness; any other is judged by the backend the provider factory would
    choose. Blocking; never raises (unreadable is not KAS).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    if live_route:
        return True
    if not may_replace and live_backend is not None:
        return live_backend == ACP_BACKEND_KAS
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

        cfg = config if config is not None else KiroCrewConfig.load()
        return configured_backend_for_session(session_key, cfg) == ACP_BACKEND_KAS
    except Exception as exc:  # noqa: BLE001 - an unreadable answer keeps the kiro-cli gate
        logger.debug("Kiro readiness: KAS backend probe failed (%s)", type(exc).__name__)
        return False


def _machine_turn_verdict_sync(
    session_key: str | None,
    live_route: bool | None,
    config: object,
    live_backend: str | None,
    may_replace: bool,
    live_machine: object,
) -> tuple[str, str] | None:
    """The verdict on a turn under KAS machine mode (``agent_sdk/kas_machine.py``) with
    the refusal's text (``""`` when ready), or None when machine mode does not decide it.

    A turn that only reuses a live process is judged by the machine settings that
    process was started with (*live_machine*), whatever the configuration says now.
    Any other KAS turn is judged as ``KasHarness.resolve_spawn`` would start it:
    refused when the token file or cell is unusable; else ready, with no vault and no
    kiro-cli asked. Blocking; never raises.
    """
    from kiro_crew.agent_sdk import kas_machine

    if isinstance(live_machine, kas_machine.MachineAuth) and not may_replace:
        refusal = kas_machine.spawn_refusal(live_machine)
    else:
        if not may_replace and (live_route is not None or live_backend is not None):
            # A live process started without machine mode serves this turn as on main.
            return None
        machine = kas_machine.configured_machine_auth()
        if machine is None or not _turn_on_kas(
            session_key, live_route, config, live_backend, may_replace
        ):
            return None
        refusal = kas_machine.spawn_refusal(machine)
    return (KAS_TURN_REFUSED, refusal) if refusal else (KAS_TURN_READY, "")


def _machine_configured() -> bool:
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

    return configured_machine_auth() is not None


async def kas_turn_verdict(
    session_key: str | None,
    live_route: bool | None = None,
    *,
    config: object = None,
    live_backend: str | None = None,
    may_replace: bool = True,
    live_dead: Callable[[], Awaitable[bool]] | None = None,
    live_machine: object = None,
    live_keyed: bool | None = None,
    fresh: bool = True,
) -> tuple[str, str]:
    """Who authorizes the turn on *session_key*, and whether it may start, with the
    text a refusal answers (``""`` for the other verdicts).

    * :data:`KAS_TURN_REFUSED`: the turn runs on KAS while the stored sign-in is on
      an edition's own start URL, or under a KAS machine mode the spawn refuses
      (``crew_client`` preview), or a pod's bundle turn whose host refused to lend
      its sign-in. The caller answers 503 before any history is cut; kiro-cli is
      never asked.
    * :data:`KAS_TURN_READY`: machine mode serves the turn, or
      :func:`kas_crew_signin_ready`.
    * :data:`KAS_TURN_NOT_KAS_ROUTE`: every other turn, which the kiro-cli gate
      decides exactly as on ``main``.

    Arguments as :func:`kas_crew_signin_ready`, plus *live_backend*
    (:func:`live_turn_backend`) and *may_replace*: whether the turn may start a new
    process in place of the live one (a rewind, edit or regenerate does),
    *live_machine*, the machine settings the live process was started with, and
    *live_dead*, asked only under an edition sign-in or machine mode: a dead provider
    is replaced from the config (``SessionManager.get_or_create``), so its route,
    backend and settings do not name the turn. *fresh* goes to
    :func:`kas_crew_signin_ready`. Never raises.
    """
    # A policy that denies every harness leaves KAS listed but refuses its spawn: say
    # so here, before a rerun cuts any history for a turn that cannot start.
    if await asyncio.to_thread(_floor_denied_turn_sync, session_key, config):
        from kiro_crew.agent_sdk.backends import FLOOR_DENIED_REFUSAL

        return KAS_TURN_REFUSED, FLOOR_DENIED_REFUSAL
    # A Bot pin this gateway cannot start (a migrated "kiro" pin on a denied KAS,
    # say): the replacement turn would be refused at allocation, so refuse it here,
    # before a rerun cuts history, instead of asking kiro-cli's sign-in about it.
    if live_route is None or may_replace:
        unavailable = await asyncio.to_thread(_pin_unavailable_sync, session_key, config)
        if unavailable:
            return KAS_TURN_REFUSED, unavailable
    # Asked whatever the live process is: a live relay session (``live_route`` False)
    # can still be replaced by a rerun's new spawn, which refuses this sign-in.
    registered = await asyncio.to_thread(_stored_sign_in_registered)
    machine_mode = live_machine is not None or await asyncio.to_thread(_machine_configured)
    if registered or machine_mode:
        dead = live_dead is not None and await live_dead()
        route, backend = (None, None) if dead else (live_route, live_backend)
        if registered and await asyncio.to_thread(
            _registered_kas_turn_sync, session_key, route, config, backend, may_replace
        ):
            # No text: the caller answers with the edition sign-in's own.
            return KAS_TURN_REFUSED, ""
        if machine_mode:
            verdict = await asyncio.to_thread(
                _machine_turn_verdict_sync,
                session_key,
                route,
                config,
                backend,
                may_replace,
                None if dead else live_machine,
            )
            if (
                verdict is not None
                and verdict[0] == KAS_TURN_READY
                and (route is None or may_replace)
            ):
                # A machine credential cannot start an engine this turn cannot have.
                missing = await asyncio.to_thread(
                    functools.partial(_kas_engine_refusal_sync, rewrites_history=fresh)
                )
                if missing:
                    on_kas: bool = await asyncio.to_thread(
                        _turn_on_kas_sync, session_key, route, config, may_replace
                    )
                    if on_kas:
                        return KAS_TURN_REFUSED, missing
            if verdict is not None:
                return verdict
    pod_refusal: list[str] = []
    not_renewed: list[bool] = []
    if await kas_crew_signin_ready(
        session_key,
        live_route,
        config=config,
        live_keyed=live_keyed,
        fresh=fresh,
        pod_refusal=pod_refusal,
        not_renewed=not_renewed,
    ):
        return KAS_TURN_READY, ""
    if pod_refusal:
        # A pod's bundle turn on its host's lent sign-in: the host refused, and
        # the engine asks nothing else, so kiro-cli's sign-in must not pass it.
        return KAS_TURN_REFUSED, pod_refusal[0]
    # A live process on another harness answers False above without reading the
    # vault. When the rerun may replace it, the replacement is a cold spawn, so
    # its sign-in is judged as a cold start's.
    replacement_signed_in = (
        live_route is False
        and may_replace
        and await kas_crew_signin_ready(
            session_key, None, config=config, fresh=fresh, not_renewed=not_renewed
        )
    )
    refusal = await asyncio.to_thread(
        functools.partial(
            _kas_turn_refusal_sync,
            session_key,
            live_route,
            config,
            may_replace=may_replace,
            rewrites_history=fresh,
            signed_in=replacement_signed_in,
            not_renewed=bool(not_renewed),
            organization_blocked=any(not_renewed),
        )
    )
    if refusal:
        # The turn runs on KAS, which reads no kiro-cli sign-in, so the kiro-cli gate
        # must not admit it: refuse before a rerun cuts any history.
        return KAS_TURN_REFUSED, refusal
    if replacement_signed_in and not _live_process_reads_kiro_cli_sign_in(live_backend):
        # The replacement KAS spawn can start, and the process the rerun may keep
        # runs a harness that reads no kiro-cli sign-in: the kiro-cli gate answers
        # neither of them.
        return KAS_TURN_READY, ""
    return KAS_TURN_NOT_KAS_ROUTE, ""


def _live_process_reads_kiro_cli_sign_in(live_backend: str | None) -> bool:
    """Whether a live process on *live_backend* signs in through kiro-cli.

    The Kiro CLI harness does, and a process whose harness this cannot read
    (``None``) keeps the kiro-cli gate too. Positive: the Kiro CLI identity,
    never the absence of another harness."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

    return live_backend is None or live_backend == ACP_BACKEND_KIRO


#: A rerun that would cut history while no engine is installed yet. A plain new
#: message installs it (the spawn does), so the rerun can follow.
KAS_ENGINE_NOT_INSTALLED_RERUN = (
    "Kiro Crew's KAS engine is not installed yet, so this would cut the chat's history "
    "before anything could answer. Send a new message to install the engine, then try "
    "again."
)


def _turn_on_kas_sync(
    session_key: str | None,
    live_route: bool | None,
    config: object,
    may_replace: bool = False,
) -> bool:
    """Whether the turn on *session_key* runs on KAS: its live process does
    (*live_route* True), or the configured selection is KAS and the turn starts a
    process: cold (``None``), or *may_replace*, whose replacement spawn takes the
    configured harness whatever the live process runs. Blocking; never raises (an
    unreadable answer is False)."""
    if live_route is True:
        return True
    if live_route is not None and not may_replace:
        return False
    try:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

        cfg = config if config is not None else KiroCrewConfig.load()
        return configured_backend_for_session(session_key, cfg) == ACP_BACKEND_KAS
    except Exception as exc:  # noqa: BLE001 - an unreadable answer is not a KAS turn
        logger.debug("Kiro readiness: KAS turn probe failed (%s)", type(exc).__name__)
        return False


def _kas_engine_refusal_sync(*, rewrites_history: bool) -> str:
    """Why a KAS turn that starts a process cannot have an engine, or ``""``.

    An installed engine answers ``""``. With none, the cause the install itself
    would give comes first: a version override that only a manual install lays
    down (``unpinned_selection_message``), then a host that cannot run the engine
    (``host_unsupported_reason``, or no published build for its platform). A
    supported host gets ``""`` for a turn that cuts no history (its spawn installs
    the engine) and :data:`KAS_ENGINE_NOT_INSTALLED_RERUN` for one that rewrites
    history, which must not cut it before an install that may still fail.
    Blocking; never raises.
    """
    try:
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.agent_sdk.backend_install import _engine_installable_here
        from kiro_crew.agent_sdk.kas_bundle import (
            host_unsupported_message,
            unpinned_selection_message,
        )

        if kas_bundle.installed_bundle() is not None:  # type: ignore[misc]
            return ""
        selected, pin = kas_bundle.pinned_version(), kas_bundle.host_pin_version()
        if selected != pin:
            return unpinned_selection_message(selected, pin)
        host = kas_bundle.host_unsupported_reason()
        if host:
            return host
        if not _engine_installable_here():
            return host_unsupported_message("there is no engine build for this computer")
        return KAS_ENGINE_NOT_INSTALLED_RERUN if rewrites_history else ""
    except Exception as exc:  # noqa: BLE001 - the spawn still refuses
        logger.debug("Kiro readiness: KAS engine probe failed (%s)", type(exc).__name__)
        return ""


def _kas_turn_refusal_sync(
    session_key: str | None,
    live_route: bool | None,
    config: object,
    *,
    may_replace: bool,
    rewrites_history: bool,
    signed_in: bool = False,
    not_renewed: bool = False,
    organization_blocked: bool = False,
) -> str:
    """The refusal for a turn on KAS that Crew's own engine and sign-in cannot serve.

    Asked after :func:`kas_crew_signin_ready` said no. ``""`` for a turn on another
    harness, which the kiro-cli gate still decides. On KAS the kiro-cli gate never
    answers, since KAS reads no kiro-cli sign-in: the cause is the engine when the
    turn may start a process (cold, or *may_replace*) and has none
    (:func:`_kas_engine_refusal_sync`), else Crew's sign-in. *signed_in* is the
    replacement spawn's own sign-in verdict for a live non-KAS process the rerun
    may replace: with it, only the engine can refuse, and the live process's own
    gate decides the rest. *not_renewed* says the sign-in is still good but could not
    be renewed now. Blocking; never raises.
    """
    if not _turn_on_kas_sync(session_key, live_route, config, may_replace):
        return ""
    if live_route is None or may_replace:
        engine = _kas_engine_refusal_sync(rewrites_history=rewrites_history)
        if engine:
            return engine
    if signed_in:
        return ""
    try:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.host_auth import renewal_failure, signed_out_message

        if not_renewed:
            return renewal_failure(organization_blocked)[0]
        return signed_out_message(ACP_BACKEND_KAS)
    except Exception as exc:  # noqa: BLE001 - an unreadable answer keeps the old gate
        logger.debug("Kiro readiness: KAS sign-in text failed (%s)", type(exc).__name__)
        return ""


async def workload_turns_ready() -> bool:
    """Whether a workload host can serve a new chat turn with no kiro-cli login.

    True when ``KIROCREW_WORKLOAD_IDENTITY`` is set, a new turn starts on KAS and
    the JWT-SVID file is usable now (:func:`kas_crew_signin_ready` for a cold
    start). The setup gate reads it beside the kiro-cli probe, so the people a
    relay brings in to a fresh pod reach the chat instead of "The gateway owner
    needs to finish setup". The probe itself stays kiro-cli's own answer. Blocking
    reads run in a thread; never raises.
    """
    from kiro_crew import workload_identity

    if not workload_identity.active():
        return False
    return await kas_crew_signin_ready(None)


def _log_safe_path(request: object) -> str:
    """The request path, rendered so it cannot forge a log line.

    ``aiohttp``'s ``Request.path`` is URL-DECODED, so ``%0A`` in a path segment
    arrives as a real newline, and the dynamic-route pattern for ``{slot}``
    excludes only ``/{}`` — a newline matches it and reaches this gate. Logging
    that verbatim lets a caller append arbitrary lines to ``gateway.log``, which
    would defeat the entire reason the refusal is logged at all: the log is meant
    to be evidence, and forgeable evidence is worse than none.

    Scope of the threat, stated exactly, because the halves differ. Only
    U+000A/U+000D put a real byte ``0a``/``0d`` in the file, so only those forge a
    physical line there. ``%C2%85``/``%E2%80%A8``/``%E2%80%A9`` decode to
    U+0085/U+2028/U+2029, which are multi-byte UTF-8 and therefore leave the FILE
    one line — but they are ``str.splitlines()`` boundaries, so any Python consumer
    that re-splits the log sees the forged line, and a rendered view may break on
    them too. Invisible formatting characters forge nothing structurally and reorder
    what a human reads. Every route ends at the same place: a line the reader cannot
    trust.

    ``repr`` does the escaping rather than a hand-written character class, because a
    class narrow enough to write out is narrower than the threat. ``Cc``/``Cf``/``Zl``/
    ``Zp`` alone misses four categories that ``yarl``'s percent-decoding can deliver:
    ``%C2%A0`` and ``%E3%80%80`` are ``Zs``, ``%EE%80%80`` is ``Co``, ``%CD%B8`` is
    ``Cn``. ``str.__repr__`` escapes everything ``str.isprintable()`` rejects, which is
    all of those plus ``Cs``, and it takes that from the interpreter's own Unicode
    tables rather than from a list somebody has to remember to extend. ``Cs`` is not
    reachable here — ``yarl`` leaves an invalid escape like ``%ED%A0%80`` as literal
    text rather than decoding it to a lone surrogate — but it matters that ``repr``
    covers it anyway: a raw surrogate is a string a UTF-8 log handler cannot encode,
    and ``logging`` swallows handler errors, so the line would vanish. Losing the line
    is the one outcome this function exists to prevent.

    ESCAPED rather than rejected, unlike dev_fleet's ``reject_unsafe``: this runs
    on the fail-CLOSED branch, where raising would turn a correct 503 into a 500.
    Escaped rather than stripped, too — a caller who sent one of these is exactly
    what the reader wants to see, so the evidence is preserved, just rendered inert.
    Visible non-ASCII survives (``repr`` escapes only the unprintable), so a path is
    not ASCII-folded for the operators most likely to need to read it. The quotes
    ``repr`` adds are wanted: they delimit the value, so trailing whitespace or an
    empty path is visible instead of blending into the message. Non-``str``
    (attribute absent, or a request-like double) degrades to the placeholder for the
    same no-raise reason.
    """
    raw = getattr(request, "path", None)
    if not isinstance(raw, str):
        return "<unknown path>"
    return repr(raw)


def _warn_refused_once(path: str, code: str) -> None:
    """WARNING on the transition into refusing, DEBUG thereafter.

    Mirrors ``mcp_discovery._warn_probe_sandbox_unavailable_once``, and for the same
    reason. Every post-spawn failure branch in ``api_models`` logs a WARNING, so a
    reader who greps the log for that endpoint and finds nothing concludes it is
    healthy. A silent refusal here therefore inverts the diagnosis rather than merely
    withholding it. An absent line gets read as evidence; it is not. So the refusal
    must be visible.

    It must ALSO not be visible 570 times an hour. A signed-out gateway with an open
    dashboard polls ``/api/models`` every 8s and ``/api/sessions/usage`` every 30s,
    and every one of those refuses HERE — the sibling branches that log in
    ``api_models`` (``dashboard/handlers/agents.py``) sit BELOW its call to this gate
    and are never reached in that state, so one line per refused request is
    not "the same order of magnitude as its siblings" — it is 570 lines/hour against
    their none. The dashboard log ring is ``deque(maxlen=1000)``
    (``handlers/updates_streams.py::_log_ring``), which that rate churns end to end every ~1.8
    hours, evicting the genuine diagnostics an operator came to read. A line meant to
    make the log trustworthy must not be the thing that empties it.

    One line per outage is the honest amount: the condition reported is
    gateway-global ("the CLI is not verified ready"), not per-endpoint, so the flag
    is global too and the message names whichever caller hit it first. Deliberately
    NOT keyed on the path — that is caller-controlled, and a per-path ledger would
    grow without bound on request.
    """
    global _refusal_warned_at

    now = _clock()
    if _refusal_warned_at is not None and now - _refusal_warned_at < _REFUSAL_REWARN_SECS:
        logger.debug("%s refused with 503 %s (already reported)", path, code)
        return
    _refusal_warned_at = now
    logger.warning(
        "%s refused with 503 %s: Kiro CLI is not verified ready. Further refusals log "
        "at DEBUG until it recovers or %.0fs elapse. Check the prerequisite snapshot "
        "for which condition — a missing binary, a sandbox refusal and a timed-out "
        "probe are three different failures.",
        path,
        code,
        _REFUSAL_REWARN_SECS,
    )


def _clear_refusal_warning() -> None:
    """Forget the reported refusal once the gate authorizes again.

    Without this the first outage after boot would consume the only WARNING the
    process ever emits, and every LATER outage would be silent — the original
    defect back in a subtler form, which is exactly why
    ``mcp_discovery._clear_unresolvable`` exists alongside its warn-once.

    This half only fires when a gated caller OBSERVES the recovery, which is why it
    is not the whole answer: on a gateway whose dashboard is closed the pollers stop,
    nothing calls this, and the flag would still be set when the next outage began.
    ``_REFUSAL_REWARN_SECS`` bounds that case; this one makes an observed recovery
    re-arm immediately rather than waiting the floor out.
    """
    global _refusal_warned_at

    _refusal_warned_at = None


def _service(request: web.Request) -> object:
    service = request.app.get("kiro_prerequisite_service")
    if service is None:
        service = getattr(request.app.get("state"), "kiro_prerequisite_service", None)
    return service


async def live_kiro_identity(request: web.Request, *, fresh: bool = False) -> str:
    """The signed-in account's identity fingerprint, or ``""`` when it cannot be read.

    :meth:`KiroPrerequisiteService.current_identity_fingerprint` with its short
    cache (*fresh* reads past it, as the turn's identity sweep does): a local read of
    the stable claims in kiro-cli's store and Crew's vault, no spawn and no API call,
    so a poll may ask it every time. Token refreshes and chat traffic do not move it;
    a sign-in to another account does. Never raises.
    """
    reader = getattr(_service(request), "current_identity_fingerprint", None)
    if reader is None:
        return ""
    try:
        return str(await (reader(allow_cached=False) if fresh else reader()) or "")
    except Exception:  # noqa: BLE001 - an unreadable identity is "unknown", never an error
        logger.debug("Kiro identity fingerprint read failed", exc_info=True)
        return ""


async def track_kiro_identity(request: web.Request, baseline: str) -> tuple[str, bool]:
    """Read the identity and compare it with *baseline*: ``(new baseline, moved)``.

    ``moved`` is :func:`identity_stamp_mismatch`: a part (kiro-cli store, API key,
    Crew vault) that differs while present on both sides. A read missing a part (a
    locked store, or the gap between `kiro-cli logout` and the next login) is no
    move, and the new baseline keeps that part's last value, so the login after
    it is still compared with the account before the logout. Never raises.
    """
    live = await live_kiro_identity(request)
    if not live:
        return baseline, False
    parts = [
        now or was for now, was in zip(_identity_components(live), _identity_components(baseline))
    ]
    store, api_key, vault = parts
    merged = _combine_identity_fingerprints(store, vault, api_key)
    return merged, identity_stamp_mismatch(baseline, live)


async def providers_for_live_account(request: web.Request, providers: list) -> list:
    """*providers* without the ones spawned under another account than the live one.

    Such a child holds the previous account's model list, and re-probing it asks the
    same old process. Unstamped children and an unreadable store keep everything.
    """
    live = await live_kiro_identity(request)
    return [p for p in providers if not identity_stamp_mismatch(spawn_identity_of(p), live)]


async def _live_process_serves_turn(
    request: web.Request, state: object, session_key: str | None, keyed: bool
) -> bool:
    """Whether the live bundle process runs the turn, or is replaced by a cold start.

    An exited one never does. A *keyed* one does only when the turn's identity sweep
    spares it (:func:`spawned_under`, on the same fresh read); a vault-owned one unless
    a sign-in its own stamp names is gone from a readable identity (a ``kirocrew kas
    logout``) and the sweep does not spare it. Each owner's unknown falls to its own
    refusing side: a keyed process to its cold start, a vault one to the vault. Never
    raises."""
    try:
        if await _live_provider_dead(state, session_key):
            return False
        sessions = getattr(state, "sessions", None)
        provider = None if sessions is None else sessions.get_provider(session_key)
        live = await live_kiro_identity(request, fresh=True)
        if keyed:
            return spawned_under(provider, live)
        dropped = bool(live) and identity_component_dropped(spawn_identity_of(provider), live)
        return not dropped or spawned_under(provider, live)
    except Exception as exc:  # noqa: BLE001 - unknown is judged on its refusing side
        logger.debug("Kiro readiness: live process unreadable (%s)", type(exc).__name__)
        return not keyed


async def reject_if_kiro_unverified(
    request: web.Request,
    *,
    max_age_secs: float = _VERIFY_MAX_AGE_SECS,
    harness_turn: bool = False,
    session_key: str | None = None,
    turn_reuses_session: bool = True,
    may_keep_live_process: bool = False,
    rewrites_history: bool = True,
) -> web.Response | None:
    """Return 503 for the endpoints that must fail closed on a stale latch.

    Two classes qualify, both because the ACP attempt cannot be their authority:

    * **Poll-driven ``kiro-cli`` spawn sites** (``/api/models``,
      ``/api/sessions/usage``) — they shell out on a timer with no turn to report
      into, and an unauthenticated spawn opens an interactive browser login (and
      ``kiro-cli chat`` hangs) on every poll interval.
    * **Destructive reruns** (regenerate, edit-resend, rewind) — they truncate
      and PERSIST session history *before* the background turn starts, so a
      signed-out install would drop prior turns while returning 200. There is no
      later error card that can undo a durable rewrite, so the check has to
      happen before the mutation.
    * **``POST /v1/chat/completions``** — no transcript the caller reads. Its
      collectors take only ``chunk``/``assistant`` roles, so an ``AcpAuthRequired``
      turn's ``error`` card is invisible and the request would answer 200 with
      empty content, which an SDK client cannot tell apart from a model that said
      nothing. Like the reruns, it asks only when its turn runs on a harness that
      signs in via kiro-cli.

    Ordinary sends are deliberately NOT gated: they mutate nothing up front, so a
    stale latch must not block them (see the module docstring). That includes
    ``POST /api/chat/slots/{slot}/continue``, which only queues a synthetic
    continuation for the runner to dispatch — it is a send with a machine-written
    body, not a fourth class. A missing or invalid service fails closed here.

    These callers must not trust the latch in EITHER direction, so this uses
    :func:`kiro_verified_ready` — a stale ``ready=True`` is as dangerous as a
    stale ``ready=False`` here (it authorizes the history rewrite or the
    browser-opening spawn), and only these paths pay for the re-probe.

    *max_age_secs* is how stale the backing probe may be. The default fits the
    destructive reruns and ``/v1/chat/completions``, which carry the tight
    freshness need. The poll-driven spawn sites pass
    :data:`_POLL_GATE_MAX_AGE_SECS` instead: their only risk is a timed browser
    login, which a wide window still contains, and the tight default would expire
    at nearly every poll and run the probe inline — the latency this gate's own
    pollers would otherwise pay on each tick.

    *harness_turn* says the caller's only kiro-cli dependency is the session
    turn it starts (the destructive reruns and ``/v1/chat/completions``), and
    *session_key* names the session that turn runs on (``None`` for a slot that
    does not exist yet). Such a caller is also authorized by
    :func:`kas_crew_signin_ready`: when that session runs on the KAS engine
    bundle or a Crew-owned relay, its turn needs no kiro-cli sign-in and is
    served by Crew's, so the
    kiro-cli probe is not its authority. It is checked
    first because it reads only local state unless the vault token needs a
    refresh, and it spares a host that never runs kiro-cli the probe. A caller
    that spawns kiro-cli itself (the ``/api/models`` catalog off the bundle
    route, the usage scrape) leaves it False and stays gated on kiro-cli.

    *turn_reuses_session* says whether that turn runs on the session's live
    provider. Regenerate and ``/v1/chat/completions`` reuse it, so a live
    session is judged by its own running process (:func:`live_turn_route`).
    Edit-resend and rewind discard the conversation before their turn, so the
    turn cold-starts from the current configuration; they pass False and are
    judged on the configured route.

    *may_keep_live_process* is for a rerun that may instead keep the live
    process: a rewind with sub-agents attached swaps the conversation on it
    (``swap_conversation``), and which path runs is decided later, under the
    slot lock. Both routes must then serve the turn, so a live process Crew's
    sign-in does not serve keeps the kiro-cli gate, and otherwise the configured route is
    judged together with the sign-in the live process was launched with
    (:func:`live_key_sign_in`). A live bundle process the turn will not keep (exited,
    or retired by the identity sweep on a key or sign-in change) is judged as its
    cold start, as is a session on any harness that is marked to restart.

    *rewrites_history* is False only for a turn that cuts no persisted history
    (``/v1/chat/completions``, ``/v1/responses``, and regenerate, which keeps the
    previous reply until a replacement succeeds): its spawn installs a missing
    engine instead of a refusal here, and a pod's borrowed host sign-in
    may then be answered from a recent lend, so a turn per request does not spend
    the host's rate budget the engine's own token requests need. Edit-resend
    and rewind keep the default and ask the host fresh before their mutation.
    """

    state = request.app.get("state")
    live_route = None
    live_backend = None
    live_machine = None
    live_keyed = None
    if (turn_reuses_session or may_keep_live_process) and not _live_session_retiring(
        getattr(state, "sessions", None), session_key
    ):
        live_route = live_turn_route(state, session_key)
        live_backend = live_turn_backend(state, session_key)
        live_machine = live_machine_auth(state, session_key)
        live_keyed = live_key_sign_in(state, session_key)
        if live_keyed is not None and not await _live_process_serves_turn(
            request, state, session_key, live_keyed
        ):
            # Replaced by a cold start, so the configuration names its route and key.
            live_route = live_backend = live_keyed = None
    if not turn_reuses_session and live_route:
        live_route = None
    # The configuration the provider factory allocates the turn's session from.
    applied = getattr(getattr(state, "sessions", None), "_cfg", None)
    body = None
    if harness_turn:
        verdict, refusal = await kas_turn_verdict(
            session_key,
            live_route,
            config=applied,
            live_backend=live_backend,
            may_replace=not turn_reuses_session or may_keep_live_process,
            live_dead=lambda: _live_provider_dead(state, session_key),
            live_machine=live_machine,
            live_keyed=live_keyed,
            fresh=rewrites_history,
        )
        if verdict == KAS_TURN_READY:
            _clear_refusal_warning()
            return None
        if verdict == KAS_TURN_REFUSED:
            # Crew's own sign-in alone decides this turn: kiro-cli is not asked, and a
            # rerun's history is not cut for a turn the spawn would refuse. A machine-mode
            # refusal names its own cause; an edition sign-in's has none. Deferred:
            # kiro_crew.auth must not load on the handlers' import path.
            from kiro_crew.auth.login.endpoints import LOCAL_AGENT_UNAVAILABLE

            body = {"error": refusal or LOCAL_AGENT_UNAVAILABLE, "code": KAS_TURN_REFUSED_CODE}
    if body is None:
        service = _service(request)
        if await kiro_verified_ready(service, max_age_secs=max_age_secs):
            _clear_refusal_warning()
            return None
        timed_out = isinstance(service, KiroPrerequisiteService) and service.probe_timed_out
        body = _KIRO_PROBE_TIMED_OUT_RESPONSE if timed_out else _KIRO_NOT_READY_RESPONSE
    _warn_refused_once(_log_safe_path(request), body["code"])
    return web.json_response(body, status=503)


async def kiro_latched_ready(request: web.Request) -> bool:
    """The request app's latched readiness: no probe, fails closed.

    For a read that spawns nothing and only has to notice a KNOWN sign-out (a
    refused refresh probe or a chat turn's auth failure narrows the latch), so
    it can fall back to :func:`reject_if_kiro_unverified` instead of paying its
    re-probe on every call.
    """

    return await kiro_session_ready(_service(request))


async def rerun_signs_in_via_kiro_cli(
    sessions: SessionManager | None, slot: _ChatSlot | None, *, reuses_live: bool = False
) -> bool:
    """Whether a rerun or completion on *slot* starts its turn on a harness that signs in via kiro-cli.

    The latch :func:`reject_if_kiro_unverified` reads is a kiro-cli verdict, so it
    describes only the harnesses in ``backends_retired_by_host_logout()``. On any
    other harness the rerun's own turn is the sign-in authority, as for a send.

    The backend is the one a fresh session for the slot would start on
    (``_configured_backend_for_slot``: crewmate pin, member route, then default),
    selected from *sessions*' applied config: its provider factory was built
    from that config and allocates the rerun's session, while ``config.json``
    runs ahead of it until the config watcher applies a write. Edit-resend and
    rewind discard the live conversation, so their turn starts there. Regenerate
    keeps the live session, but rewrites nothing unless its turn replies
    (``regenerate_swap``). A caller whose turn reuses the live session
    (*reuses_live*, ``/v1/chat/completions``) also reads the provider already
    registered for it: a live one runs the turn whatever the config now
    selects, so its backend decides, and one that names no backend keeps the
    gate. No slot, no session manager, or no readable answer keeps the gate.
    """
    if slot is None or sessions is None:
        return True
    try:
        # Deferred: importing chat_handlers loads this module.
        from kiro_crew.agent_sdk.capabilities import SessionCapabilities
        from kiro_crew.dashboard.chat_handlers import _configured_backend_for_slot
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        backend = await _configured_backend_for_slot(slot, sessions._cfg)
        provider = None
        if reuses_live:
            key = effective_session_key(slot)
            provider = sessions.get_provider(key)
            # A dead provider, or one marked to restart, is replaced from the config,
            # so only a live one that stays names the harness of this turn.
            if provider is not None and (
                _live_session_retiring(sessions, key)
                or await sessions.is_provider_alive(key) is not True
            ):
                provider = None
    except Exception:  # noqa: BLE001 - an unreadable selection keeps the gate
        logger.debug("Rerun backend unreadable; keeping the kiro-cli gate", exc_info=True)
        return True
    kiro_cli = backends_retired_by_host_logout()
    if provider is not None:
        # The live provider runs this turn, whatever the config now selects.
        # One that names no backend keeps the gate.
        caps = getattr(provider, "capabilities", None)
        if not isinstance(caps, SessionCapabilities):
            return True
        return caps.backend in kiro_cli
    return backend in kiro_cli


def refuse_rerun_after_signed_out_turn(slot: _ChatSlot) -> web.Response | None:
    """503 when *slot*'s last turn ended signed out, for a rerun the gate skipped.

    Edit-resend and rewind cut history before their turn runs. On a harness the
    kiro-cli gate does not cover, the one sign-in fact held here is the slot's
    last outcome, ``_last_turn_auth_required``: rewritten as each turn ends, kept
    in memory only, so it covers a turn this process ran on the slot.
    """
    if slot._last_turn_auth_required:
        return web.json_response(
            {
                "error": "The last turn here ended because the coding agent is signed out. "
                "Sign in, then send a message before rewriting this conversation.",
                "code": "harness_sign_in_required",
            },
            status=503,
        )
    return None
