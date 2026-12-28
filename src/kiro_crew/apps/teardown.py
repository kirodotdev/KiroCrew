"""The one request-free way to stop an app's code.

Two callers need to make an app's code stop running: ``POST /api/apps/{name}/disable``
and revoking that app's third-party execution grant. Before this module the revoke
path carried a hand-maintained copy of the disable handler's sequence, and a copy is
a defect with a delay on it: any step added to the handler later would silently not
run on revoke, recreating the "revoke reported success while the backend kept
executing" bug that shipped in the first draft of the grant feature.

So the sequence lives here once, and it deliberately takes NO aiohttp request. The
disable handler's request-bound tail — notification-channel unregistration, the
builtin module's ``on_disable(app)`` hook, builtin service sync — stays in the
handler: those need ``request.app``, and none of them are what makes third-party
code stop. What does is here, in order:

1. ``on_app_disable`` — Python shutdown hooks, route deregistration, cron cleanup.
2. ``stop_app_backend`` — the backend PROCESS. Skipping this is what let a revoked
   app keep running with its app secret and its routes still proxied.
3. ``deregister_app`` — agents, skills, MCP servers.

Ordering matters: hooks first (the app gets to shut down cleanly), then the process,
then the registrations, so nothing re-registers behind us.

Both blocking steps are offloaded to the subprocess executor — ``stop_app_backend``
signals a process group and waits, ``deregister_app`` walks and rewrites registry
files — because this runs on the gateway's event loop, where a slow filesystem would
stall every other request and the heartbeat.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

# Module level, not deferred inside the function: these are the seams both callers'
# tests patch (`patch("kiro_crew.apps.teardown.on_app_disable")`), and a
# function-local import is invisible to `patch`. Safe to import eagerly because
# nothing in this dependency set imports this module back — only routes.py and the
# security handlers do, and both already depend on all of it.
from kiro_crew import platform_compat
from kiro_crew.apps.backend import (
    _PORT_PROBE_TIMEOUT,
    recorded_backend_port,
    stop_app_backend,
    unstopped_backend_port,
)
from kiro_crew.apps.bridges import deregister_app, discard_agent_copies
from kiro_crew.apps.hooks_integration import (
    is_cron_cleanup_removed_note,
    is_job_cleanup_removed_note,
    loaded_hook_manifest,
    on_app_disable,
    stop_app_startup_hooks,
)
from kiro_crew.apps.lifecycle_scripts import run_lifecycle_script
from kiro_crew.apps.worker_auto_approve import revoke_app as revoke_worker_auto_approve
from kiro_crew.executors import subprocess_executor
from kiro_crew.security import redact

logger = logging.getLogger(__name__)

#: How long a port still listening right after the stop is re-probed before it is
#: reported live. The stop signals the backend's whole process group but waits only
#: on the root it spawned, and a sandboxed backend's root is the sandbox wrapper,
#: which exits before the server inside it has closed its listening socket.
PORT_RELEASE_GRACE_SECONDS = 2.0
#: The pause between those re-probes.
PORT_RELEASE_POLL_SECONDS = 0.05


@dataclass
class TeardownResult:
    """Outcome of stopping an app's code.

    ``failures`` is the load-bearing field: a caller that must not claim success
    (revoking trust) checks it, while a caller that proceeds regardless (the
    disable handler, whose contract is "disable proceeds anyway with warnings")
    can surface everything and continue.

    The split exists because ``on_app_disable`` reports cron cleanup as PROSE in a
    single field — ``"removed 3 job(s)"`` on success and ``"failed: cron store busy
    — jobs may still be enabled"`` on failure. Treating both as a warning is how a
    contended cron store could leave an app's scheduled commands armed while the
    revoke endpoint returned 200 and reported the app switched off: the same
    "reported success while third-party code kept running" defect this module was
    extracted to kill, one layer up.
    """

    warnings: list[str]
    failures: list[str]
    # Slugs of Bot chats that could not be stopped during teardown.  Populated by
    # teardown_app_runtime when stop_app_bot_chat_servers reports failures.
    bot_stop_failures: list[str] = field(default_factory=list)
    # True when stop_app_bot_chat_servers raised an exception and the stop state is
    # unknown.  Callers must treat this as a failure and surface it even when
    # bot_stop_failures is empty (no slug list is available).
    bot_stop_errored: bool = False

    @property
    def ok(self) -> bool:
        return not self.failures


async def stop_backend_and_observe(
    name: str,
    *,
    recorded: Callable[[str], int | None] | None = None,
    stop: Callable[[str], Any] | None = None,
    probe: Callable[..., int | None] | None = None,
) -> tuple[int | None, bool]:
    """Stop *name*'s backend and report what the port probe could establish.

    The one spelling of the hint / stop / probe sequence. Disable and trust
    withdrawal reach it through :func:`teardown_app_runtime`; uninstall calls it
    directly, because the uninstall handler runs the other teardown steps itself.

    ``recorded``, ``stop`` and ``probe`` default to this module's
    ``recorded_backend_port``, ``stop_app_backend`` and ``unstopped_backend_port``,
    read at call time. The uninstall handler passes its own module's bindings of
    the same three functions, so each caller keeps the patch seams its tests use.

    Returns the port the backend is STILL listening on once
    :func:`_observe_until_released` has waited out the release grace, if any, and
    whether the probe had gateway-owned evidence of which port to look at. Both
    halves are needed, because ``None`` from the probe means "nothing observed", NOT
    "definitely stopped": with no recorded port the probe falls back to the
    declared one in ``app.json``, which sits inside the app directory and is
    writable by any app trusted to run code. An app's own lifecycle code can
    relabel that port, or drop its ``entryPoint``, so the fallback can probe the
    wrong port and answer ``None``.

    ``stop_app_backend``'s own return value is not trusted. It is ``False`` both
    for "there was nothing to stop" (never started, already dead) and for
    "something is running that I did not stop" (a fixed-port backend never
    adopted at boot, an adoption with no usable PIDs), and ``True`` only says the
    process it was TRACKING is gone, which is silent about a detached worker the
    app spawned for itself. Those need opposite handling, so the port is
    OBSERVED after every attempt, success included.

    The hint is captured BEFORE the stop because the stop drops both the live
    tracking entry and the pidfile record, and those are the only gateway-owned
    evidence of which port this backend actually used.
    """
    read_hint = recorded or recorded_backend_port
    stop_backend = stop or stop_app_backend
    observe = probe or unstopped_backend_port
    loop = asyncio.get_running_loop()
    port_hint = await loop.run_in_executor(subprocess_executor(), read_hint, name)
    await loop.run_in_executor(subprocess_executor(), stop_backend, name)
    live_port = await loop.run_in_executor(
        subprocess_executor(), lambda: _observe_until_released(observe, name, port_hint)
    )
    return live_port, port_hint is not None


def _observe_until_released(
    observe: Callable[..., int | None], name: str, port_hint: int | None
) -> int | None:
    """Probe *name*'s port until it stops listening or the grace runs out.

    The stop's group signal reaches every process in the backend's group, but its
    wait covers only the root, so the probe can run while a server inside a sandbox
    wrapper is still closing its socket, and a single probe at that moment reads a
    backend on its way out as one that is "still running ... not ours to stop".
    The port is therefore re-probed for :data:`PORT_RELEASE_GRACE_SECONDS`; a port
    still listening when that bound is reached is returned, and every caller
    reports it.

    Once a listener has been seen, a later probe that misses it is not taken as
    the release on its own word: the probe answers ``None`` on a connect timeout
    too, and the probes this loop repeats can fill the backlog of a listener that
    stopped accepting. Only :func:`port_released` confirming that port ends the
    wait early.
    """
    live_port = observe(name, port_hint=port_hint)
    deadline = time.monotonic() + PORT_RELEASE_GRACE_SECONDS
    while live_port is not None and time.monotonic() < deadline:
        time.sleep(PORT_RELEASE_POLL_SECONDS)
        if observe(name, port_hint=port_hint) is None and port_released(live_port):
            return None
    return live_port


def port_released(port: int) -> bool:
    """Whether nothing is left listening on loopback *port*, by positive evidence.

    A refused connect is that evidence. A connect that neither succeeds nor is
    refused is not: a listener whose backlog is full drops the handshake and the
    connect times out while the socket is still bound. That case is settled by a
    port->PID lookup that completes and finds no LISTEN socket, which is also what
    answers on Windows, where a refused loopback connect is reported only after
    retries that outlast the probe timeout. A lookup that cannot complete answers
    ``False``, so the port is still reported.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_PORT_PROBE_TIMEOUT):
            return False
    except ConnectionRefusedError:
        return True
    except OSError:
        pass
    listeners, completed = platform_compat.probe_port_listeners(port)
    return completed and not listeners


async def stop_sandboxed_children(name: str) -> str | None:
    """Stop the long-lived sandboxed children this process started for *name*.

    ``sandboxed_child_host.stop_app_children``: each child's own tree is ended
    (``apps/backend_sdk/children.py``). Returns a failure note naming how many trees
    did not confirm they were gone, else ``None``. Residual third-party execution, so
    a caller reports it as a failure. A spawned backend's children are not in this
    process: stopping the backend ends them, since their supervisor or Job outlives no
    owner. Never raises.
    """
    from kiro_crew.apps.sandboxed_child_host import stop_app_children

    try:
        left = await stop_app_children(name)
    except Exception as exc:  # noqa: BLE001 - the teardown must complete regardless
        logger.warning("stopping sandboxed children of %r failed", name, exc_info=True)
        return f"sandboxed children stop failed: {exc}"
    if left:
        return f"{left} sandboxed child process tree(s) did not confirm they stopped"
    return None


#: ``on_app_disable`` result keys whose ``failed:`` value is third-party code still
#: running, and how a teardown failure names each.
_RESIDUAL_EXECUTION = {
    "cron_cleanup": "cron cleanup",
    "startup_cleanup": "startup cleanup",
    "sandboxed_children": "sandboxed children stop",
}


async def _note_children_left(name: str, failures: list[str]) -> None:
    """Stop *name*'s sandboxed children when ``on_app_disable`` raised; note what is left."""
    if (note := await stop_sandboxed_children(name)) is not None:
        failures.append(redact(note))


async def run_on_disable(name: str, record: dict[str, Any]) -> str:
    """Run the app's own ``setup.onDisable``, when *record* declares one.

    Returns what went wrong, redacted, or ``""``. Never raises: no teardown is aborted on
    the app's script.
    """
    setup = (record.get("manifest") or {}).get("setup") or {}
    on_disable = setup.get("onDisable") or ""
    if not on_disable:
        return ""
    # Call time: the bound's module stays off a manifest load (the facade serves it lazily).
    from kiro_crew.apps.manifest_lifecycle_timeouts import (  # noqa: PLC0415
        lifecycle_timeout_seconds,
    )

    try:
        script_output = await run_lifecycle_script(
            name,
            on_disable,
            # The stored record keeps the manifest as written: clamp (and log) here.
            timeout=lifecycle_timeout_seconds(
                setup.get("onDisableTimeout"), app_name=name, field_name="onDisableTimeout"
            ),
            action="on_disable",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("onDisable could not be run for %s", name, exc_info=True)
        return redact(f"onDisable script could not be run: {exc}")
    if not script_output.get("failed"):
        return ""
    logger.warning("onDisable failed for %s, continuing teardown", name)
    raw = str(script_output.get("output", ""))[:200]
    return redact(f"onDisable script failed: {raw}")


async def teardown_app_runtime(
    name: str,
    record: dict[str, Any],
    *,
    withdrawing_trust: bool = False,
    ran_on_disable: bool = False,
    state: "Any | None" = None,
) -> TeardownResult:
    """Stop *name*'s running code. ``ran_on_disable``: the caller has run its script already.

    Every caller runs this inside ``bot_chat_app_tools.app_stop_fence(name)`` and
    keeps that span open until its own state write (disabled, uninstalled, trust
    revoked) is on disk, so no Bot chat can mount the app during any await here.

    Never raises for a failing step: once teardown starts, aborting halfway leaves
    the app in a worse state than pushing through and reporting. The sole preflight
    is retained startup ownership: if it cannot be proven clear, this function
    returns a retryable failure before stopping workers, running app shutdown code,
    or mutating routes, crons, backend state, and registrations.

    ``record`` is the app's installed metadata (``manager.get_app``) and is passed
    straight to the app's own shutdown hooks. Hooks and the backend stop run for
    every app unconditionally; the ONE step that varies is bridge deregistration,
    and ``withdrawing_trust`` is what selects between two genuinely different jobs:

    * ``False`` — an ordinary **disable** (a lifecycle operation). The app's
      ``resources`` field is honored: ``"app"`` means the app registered its own
      agents, skills, crons and MCP servers and owns their lifecycle, so the
      gateway must not delete them. ``deregister_app`` removes by app-name prefix
      without asking who created an entry, so calling it here would destroy
      app-owned state on a routine off-switch.
    * ``True`` — **trust withdrawal** (a security operation: revoke, or the blanket
      falling-edge sweep). Deregistration is unconditional, because ``resources``
      is a field of the app's own ``installed.json`` — writable by any app trusted
      to run code — so honoring it here would hand the app a switch for evading its
      own teardown. The trade is deliberate and only defensible in this direction:
      the operator has withdrawn permission for this app's code to be in the
      runtime at all, so leaving a registered execution surface behind is the worse
      failure, and re-granting trust re-registers it.
    """
    warnings: list[str] = []
    failures: list[str] = []
    loop = asyncio.get_running_loop()

    # A retained startup hook can recreate every resource this function removes.
    # Trust withdrawal therefore checks ownership under the caller's lifecycle lock
    # and refuses BEFORE any teardown mutation. Ordinary disable keeps its existing
    # unbounded wait contract. The proven result is passed into on_app_disable so
    # ownership cannot be checked a second time after teardown has begun.
    startup_stopped = await stop_app_startup_hooks(name, bounded=withdrawing_trust)
    if not startup_stopped:
        return TeardownResult(
            warnings=[],
            failures=[
                "startup cleanup incomplete: detached startup hook is still running; "
                "teardown made no runtime changes"
            ],
        )

    # Stand the app's in-process workers down FIRST, before anything here can block.
    #
    # Ordering is the whole point. Every later step can take real time — the app's
    # own ``onDisable`` script is third-party code, and stopping a backend process
    # waits on it — so a worker holding something time-bounded (Issue Radar's crews
    # hold an auto-approval grant) would keep that authority for the duration and
    # could take one more fully-approved turn after the operator said stop. This
    # call is first so the window is closed before it can open, and it runs before
    # ``disable_app`` writes the ``enabled`` flag, so a hook must not wait on that
    # flag to decide it has been switched off.
    await notify_app_disabled(name, state=state)

    # Stop Bot chats that have this app's servers mounted AFTER the in-process
    # workers are down.  Notify FIRST so app workers lose their authority before
    # Bot teardown (which can block on network-bound close timeouts) starts.
    # This is the ONE place the bot stop runs, so paths that never reach a route
    # handler (session_consent.py, uninstall_app_in_process, handle_migrate_cleanup)
    # are covered too.
    _bot_stop_failures: list[str] = []
    _bot_stop_errored = False
    if state is not None:
        try:
            from kiro_crew.bot_chat_app_tools import (
                revoke_app_generation,
                stop_app_bot_chat_servers,
            )

            revoke_app_generation(name)
            _bot_stopped, _bot_failed = await stop_app_bot_chat_servers(state, name)
            _bot_stop_failures = _bot_failed
            if _bot_failed:
                logger.warning(
                    "teardown_app_runtime: could not stop Bot chats for %r (slugs %s)",
                    name,
                    _bot_failed,
                )
        except Exception as exc:  # noqa: BLE001
            # stop_app_bot_chat_servers raised: we do not know which Bot chats were
            # stopped.  Mark this as a stop error so callers report incomplete cleanup
            # rather than silently claiming success.
            _bot_stop_errored = True
            logger.warning(
                "teardown_app_runtime: bot chat stop failed for %r: %s", name, exc, exc_info=True
            )

    # Every note is scrubbed HERE, as it is created, rather than by each caller.
    #
    # These strings interpolate app-controlled text: the app's own script output,
    # and exception messages raised out of app-owned cron / bridge / backend
    # teardown, which routinely carry paths and URLs. `handle_disable_app` happens
    # to put teardown notes through its own `_redact_warning` on the way out, but
    # the trust-revocation handler returns `warnings` straight on its 200 and
    # performs no redaction of its own. So a note scrubbed only by the caller was
    # scrubbed on exactly ONE of the two paths — and the unscrubbed one was the
    # security operation. Redacting at the source makes that impossible to get
    # wrong again; re-scrubbing already-clean text on the disable path is a no-op,
    # because the placeholders do not match the patterns that produced them.
    #
    # `security.redact` is the canonical DUAL-pass helper (exfiltration URLs, then
    # credentials). `redact_credentials` alone was the gap: a failing `onDisable`
    # that printed a suspicious URL had it reach the response intact.
    def _warn(msg: str) -> None:
        warnings.append(redact(msg))

    def _fail(msg: str) -> None:
        failures.append(redact(msg))

    # The app's OWN ``setup.onDisable`` script, FIRST — before the Python hooks and
    # before the backend process is stopped, because the script may need its own
    # backend alive to shut down cleanly.
    #
    # Running this step only in the disable HANDLER would make trust revocation
    # strictly WEAKER than an ordinary off-switch: `onEnable` can start something
    # the gateway never tracked (a detached helper, a daemon it spawned), and
    # `onDisable` is the only thing that knows how to stop it. Revoking trust would
    # then stop the tracked backend and hooks, return 200, and leave that helper
    # running — third-party code still executing after its permission to execute was
    # withdrawn. An inversion, since revoke is the security operation and disable is
    # merely lifecycle. It lives in the ONE shared teardown instead: a second copy
    # is how a revoke path comes to miss steps.
    #
    # Classified as a WARNING, never a failure, for both callers — the same call as
    # ``hooks_shutdown`` below and for a sharper reason: this script is the app's own
    # code, so treating its failure as fatal would let any app block the withdrawal
    # of its own trust by exiting non-zero, or stall it by hanging. The manifest's
    # ``onDisableTimeout`` bounds the hang, and the tracked teardown below runs
    # regardless, so the app still ends up stopped as far as the gateway can reach.

    # WHETHER to run the app's own code at all — the one place a persisted flag is
    # consulted, and only ever to run LESS of it.
    #
    # `onDisable` and the `on_shutdown` hook are third-party code. Running them on an
    # app that is not running turns the withdrawal of a permission into a way to
    # EXERCISE it: at this point the grant is still in place (the config write happens
    # after teardown), so the execution gate would admit a shutdown script that only
    # ever runs because someone revoked trust. A disabled app with a crafted
    # `onDisable` gets executed by the very operation meant to stop it.
    #
    # This does NOT contradict the rule that teardown must never gate on the
    # persisted `enabled` flag — that rule exists because the flag can be stale-false
    # while code is still running, so believing it would SKIP work that stops
    # something. Every stopping step below is still unconditional. The flag is used
    # here in the opposite direction, where being wrong is safe: a stale-false flag
    # means we decline to launch a script, not that we leave something running. And
    # it cannot suppress on its own — an OBSERVED backend port overrides it upward,
    # so an app that is actually live still gets its shutdown path even if its
    # metadata claims otherwise.
    #
    # `withdrawing_trust` overrides EVERYTHING here, and that resolves a genuine
    # tension between two opposite risks on this exact line:
    #
    #   (a) "revoking a disabled app LAUNCHES its code" — the security operation
    #       becoming a way to execute the app.
    #   (b) "revocation can leave DETACHED app code running" — `kirocrew app
    #       disable` is metadata-only and cross-process, so `enabled` can read
    #       false while a helper the app detached is still alive; that helper is
    #       not the tracked backend, so no port is observed either, and the only
    #       thing that knows how to stop it is the app's own `onDisable`.
    #
    # Both are real, and they cannot both be honoured on the revoke path. (b) wins:
    # leaving third-party code running after the operator revoked its permission
    # defeats the entire point of the operation, whereas (a) is not a privilege
    # escalation — the app still HOLDS the grant at this moment (the config write
    # happens after teardown), so running its own documented shutdown hook uses a
    # permission it already has, for the sole purpose of giving it up. It gains
    # nothing it did not have, and `onDisableTimeout` bounds the cost.
    #
    # (a)'s benefit is kept where it is free: on an ORDINARY disable there is no
    # security urgency, so an app that is off and has no observed port still does
    # not get its code launched.
    live_port = await loop.run_in_executor(subprocess_executor(), recorded_backend_port, name)
    app_may_be_running = withdrawing_trust or record.get("enabled") is True or live_port is not None
    if not app_may_be_running:
        logger.info(
            "skipping %r's own shutdown code: not enabled and no backend port observed",
            name,
        )

    if app_may_be_running and not ran_on_disable:
        if note := await run_on_disable(name, record):
            _warn(note)

    try:
        hooks_result = await on_app_disable(
            name,
            record,
            run_app_hooks=app_may_be_running,
            bounded_startup_cleanup=withdrawing_trust,
            startup_stopped=True,
        )
        # The outcome fields are deliberately classified DIFFERENTLY, because they
        # say different things about the postcondition this teardown exists to reach:
        #
        # ``cron_cleanup`` failing means scheduled jobs MAY STILL FIRE, while
        # ``startup_cleanup`` failing means a detached startup hook IS STILL
        # RUNNING. Both are residual third-party execution, so the postcondition
        # is not met and this is a FAILURE. The caller leaves the grant in place
        # and the client retries. The "failed:" marker is the contract in
        # hooks_integration.py.
        #
        # ``hooks_shutdown`` failing means the app's OWN ``on_shutdown`` hook did not
        # succeed, so anything it was buffering may be lost. That is data loss, not
        # continued execution: the backend stop and deregistration below still run,
        # so the app's code still ends up stopped. Blocking the revocation on it
        # would make trust UNREVOKABLE for any app whose cleanup hook is simply
        # broken — refusing to withdraw a permission is worse than the state the app
        # failed to flush — so it is a WARNING the caller surfaces rather than a
        # failure that refuses. Silence was the actual bug: the loop only inspected
        # ``cron_cleanup``, so a failed shutdown hook was neither reported nor acted
        # on and the operator had no way to learn state was dropped.
        #
        # ``job_cleanup`` is ``partial:`` when run records remain or job workers
        # are still running past the cleanup's deadline, and ``failed:`` when the
        # cleanup raised ``OSError``. Either is surfaced as a WARNING so the
        # operator learns of it; whether a worker still running should refuse a
        # trust revocation, as a failed cron cleanup does, is not decided here.
        # Its success note is the writer's own, as for ``cron_cleanup``, and any
        # other value still warns, so a new note is seen rather than dropped.
        if hooks_result:
            for key, value in hooks_result.items():
                if key in _RESIDUAL_EXECUTION and isinstance(value, str):
                    if value.startswith("failed:"):
                        _fail(f"{_RESIDUAL_EXECUTION[key]} incomplete: {value}")
                    elif key == "cron_cleanup" and is_cron_cleanup_removed_note(value):
                        # A finished step, not a warning. Any other value of no known
                        # shape still warns below, so a new note is seen, not hidden.
                        logger.info("teardown of %r: cron cleanup %s", name, value)
                    else:
                        _warn(value)
                elif key == "job_cleanup" and isinstance(value, str):
                    if value.startswith(("failed:", "partial:")):
                        _warn(f"job cleanup incomplete: {value}")
                    elif is_job_cleanup_removed_note(value):
                        logger.info("teardown of %r: job cleanup %s", name, value)
                    else:
                        _warn(value)
                elif key == "hooks_shutdown" and value == "failed":
                    logger.warning("on_shutdown hook failed for app %r", name)
                    _warn(
                        "the app's own on_shutdown hook failed, so anything it had "
                        "buffered may not have been saved — its code was still stopped"
                    )
    except Exception as exc:  # noqa: BLE001 - a failed hook must not skip the rest
        logger.warning("shutdown hooks failed for app %r: %s", name, exc, exc_info=True)
        _fail(f"hooks disable failed: {exc}")
        # ``on_app_disable`` stops the app's sandboxed children; when it raised, they
        # are stopped here, since each is third-party code still running.
        if (children_note := await stop_sandboxed_children(name)) is not None:
            _fail(children_note)

    # The backend process is stopped for EVERY app, self-managed included: it is the
    # thing actually executing third-party code.
    #
    # Only an observed live port is a failure; `stop_backend_and_observe` explains
    # why the stop's own flag is not trusted. Reporting a failure whenever the flag
    # is false would make trust UNREVOKABLE for any enabled app whose backend had
    # merely crashed, and refusing to withdraw a permission is worse than the
    # window it would close.
    try:
        live_port, _ = await stop_backend_and_observe(name)
        if live_port is not None:
            logger.warning(
                "backend for app %r is still listening on port %s after stop",
                name,
                live_port,
            )
            _fail(
                f"backend still running on port {live_port} — the gateway stopped "
                "every process it was tracking, so this one is not ours to stop"
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("stopping backend failed for app %r: %s", name, exc, exc_info=True)
        _fail(f"backend stop failed: {exc}")

    # Deregistration is the one step that varies — see the docstring. On an ordinary
    # disable the app's `resources` contract is honored; when trust is being
    # withdrawn it is ignored, because that field is app-written and would otherwise
    # let a trusted app turn off its own teardown.
    if withdrawing_trust or record.get("resources", "gateway") == "gateway":
        try:
            # `deregister_app` reports most problems SOFTLY: it catches internally
            # and returns them on `RegistrationResult.errors` rather than raising.
            # Discarding that return made a registry write failure look like a clean
            # teardown, so revoke would drop the grant while the app's agents,
            # skills, crons or MCP servers were still registered — trust removed on
            # paper, stale execution surface left behind.
            dereg = await loop.run_in_executor(subprocess_executor(), deregister_app, name)
            for err in getattr(dereg, "errors", None) or ():
                logger.warning("deregistering app %r reported: %s", name, err)
                _fail(f"deregister failed: {err}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("deregistering app %r failed: %s", name, exc, exc_info=True)
            _fail(f"deregister failed: {exc}")
    if withdrawing_trust:
        await loop.run_in_executor(subprocess_executor(), discard_agent_copies, name)

    # Reconcile after the teardown so live Bot chats that were affected reload.
    if state is not None:
        try:
            from kiro_crew.bot_chat_app_tools import after_app_change

            await after_app_change(state)
        except Exception as exc:  # noqa: BLE001
            logger.warning("teardown_app_runtime: after_app_change failed for %r: %s", name, exc)
    return TeardownResult(
        warnings=warnings,
        failures=failures,
        bot_stop_failures=_bot_stop_failures,
        bot_stop_errored=_bot_stop_errored,
    )


async def stop_app_hooks_for_uninstall(name: str, *, state: Any = None) -> TeardownResult:
    """Stop *name*'s in-process code before an uninstall removes its files.

    The uninstall handler runs its own backend stop and deregistration, so it does
    not call :func:`teardown_app_runtime`; this is the in-process half that it
    would otherwise skip. Without it an uninstalled app's ``backend.hooks`` routes
    stay in the route registry and keep answering, its ``on_shutdown`` never runs,
    and its job runs and SDK entry survive, until the hook reconciler's next tick
    notices the app is gone. Disable has no such window, because it reaches
    ``on_app_disable`` through :func:`teardown_app_runtime`.

    The CALLER holds ``app_lifecycle_lock(name)`` and has already proven retained
    startup ownership clear under it (``_refuse_while_startup_hook_runs``), which
    is why ``startup_stopped=True`` is passed instead of checking a second time.

    ``on_shutdown`` is resolved from the manifest the hooks were LOADED from and
    runs only when one is retained, the same rule the reconciler applies to an
    uninstalled app: a retained manifest exists only for an app the gateway loaded
    healthily, so an app that was never started does not get its shutdown code
    launched by its own removal. Every stopping step runs regardless.

    ``failures`` names residual execution (cron jobs that may fire, a startup hook
    still running, job workers still running); ``warnings`` names a failed
    ``on_shutdown``. Never raises.
    """
    warnings: list[str] = []
    failures: list[str] = []
    await notify_app_disabled(name, state=state)
    retained = loaded_hook_manifest(name)
    try:
        result = await on_app_disable(
            name,
            {"name": name, "manifest": retained or {}},
            run_app_hooks=retained is not None,
            bounded_startup_cleanup=True,
            startup_stopped=True,
        )
    except Exception as exc:  # noqa: BLE001 - uninstall must still remove the app
        logger.warning("in-process teardown failed for app %r: %s", name, exc, exc_info=True)
        failures.append(redact(f"hooks disable failed: {exc}"))
        await _note_children_left(name, failures)
        return TeardownResult(warnings=[], failures=failures)
    for key, value in (result.items() if isinstance(result, dict) else ()):
        if key == "hooks_shutdown":
            if value == "failed":
                warnings.append(
                    "the app's own on_shutdown hook failed, so anything it had "
                    "buffered may not have been saved — its code was still stopped"
                )
        elif isinstance(value, str) and value.startswith(("failed:", "partial:")):
            failures.append(redact(f"{key.replace('_', ' ')} incomplete: {value}"))
        else:
            logger.info("uninstall teardown of %r: %s: %s", name, key, value)
    return TeardownResult(warnings=warnings, failures=failures)


# ── the user dismissing an app-owned chat tab ───────────────────────────────
#
# A second thing that has to stop an app's work, and the reason it lives beside
# app teardown rather than in the dashboard: the ✕ on a chat tab is core UI, but
# an app-owned worker slot is only the VISIBLE half of something the app is
# driving on a timer. Closing the tab has to reach the app, and
# ``dashboard.chat_handlers`` may not import one.
#
# So the close handler dispatches on the slot's OWN ``_app`` string to whatever
# that app registered here. Core never names an app; an app never patches core.

#: Called with the app's own name when its code is being stopped. Registered per app.
AppDisableHook = Callable[..., Awaitable[Any]]

_APP_DISABLE_HOOKS: dict[str, AppDisableHook] = {}


def register_app_disable_hook(app: str, hook: AppDisableHook) -> None:
    """Ask to be told, INSIDE the disable request, that *app* is being switched off.

    Same contract as :func:`register_slot_close_hook`: idempotent by app name, and
    apps re-register from their own watchdog rather than once at boot because this
    registry is process memory.

    This exists because a periodic sweep is not an off-switch. An app whose workers
    hold anything time-bounded — an auto-approval grant, a lease, a lock — can act
    once more in the gap between the operator's click and the next poll, which is a
    whole turn's worth of authority handed out after permission was withdrawn. A
    hook fired in the request closes that gap; the app's own sweep stays as the
    backstop for a disable this process never saw (another process, a hand-edited
    ``installed.json``, a restart).
    """
    if app:
        _APP_DISABLE_HOOKS[app] = hook


def unregister_app_disable_hook(app: str) -> None:
    """Drop *app*'s hook. Safe when nothing is registered."""
    _APP_DISABLE_HOOKS.pop(app, None)


async def notify_app_disabled(app: str, *, state: Any = None) -> None:
    """Tell *app* its in-process workers must stop now.

    Never raises: the teardown has to complete whether or not the app could stand
    its workers down, for the same reason every other step here pushes through.

    The app's worker auto-approve grants end FIRST, before its own hook runs, so a
    hook that fails or stalls cannot keep one alive (``worker_auto_approve``). The
    goal loops on its slots stop next, for the same reason (``app_loops``), and so do
    the owner's browser forwards to its hosts' pods (``host_pods_sdk``).
    """
    revoke_worker_auto_approve(app)
    from kiro_crew.apps.app_loops import stop_app_loops  # noqa: PLC0415
    from kiro_crew.apps.host_pods_sdk import close_app_forwards  # noqa: PLC0415

    await stop_app_loops(app, state=state)
    await close_app_forwards(app, state=state)
    hook = _APP_DISABLE_HOOKS.get(app)
    if hook is None:
        return
    try:
        await hook(app)
    except Exception:  # noqa: BLE001 - the teardown must complete regardless
        logger.warning("app-disable hook for app %r failed", app, exc_info=True)


#: Called with the dismissed slot's key. Registered per app name.
SlotCloseHook = Callable[[str], Awaitable[None]]

_SLOT_CLOSE_HOOKS: dict[str, SlotCloseHook] = {}

#: The slots the user dismissed while their app had not started, by app and slot key, with
#: the loop to tell the app on. Process memory, like the registry.
_UNTOLD_CLOSES: dict[str, dict[str, asyncio.AbstractEventLoop]] = {}
_telling: set[asyncio.Task[bool]] = set()


def register_slot_close_hook(app: str, hook: SlotCloseHook) -> None:
    """Ask to be told when the user dismisses one of *app*'s slots.

    Idempotent by app name — re-registering replaces. Apps re-register from their
    own periodic watchdog rather than once at boot, because this registry is
    process memory: a gateway restart empties it, and an app that only registered
    at import time would go quiet after any reload. The hook is called at once for each
    slot dismissed before the app had started.
    """
    if not app:
        return
    _SLOT_CLOSE_HOOKS[app] = hook
    for slot_key, loop in _UNTOLD_CLOSES.pop(app, {}).items():
        loop.call_soon_threadsafe(_tell_late, app, slot_key)


def _tell_late(app: str, slot_key: str) -> None:
    telling = asyncio.ensure_future(notify_slot_closed(app, slot_key))
    _telling.add(telling)
    telling.add_done_callback(_telling.discard)


def unregister_slot_close_hook(app: str) -> None:
    """Drop *app*'s hook. Safe when nothing is registered."""
    _SLOT_CLOSE_HOOKS.pop(app, None)


_SLOT_CLOSE_UNDO_HOOKS: dict[str, SlotCloseHook] = {}


def register_slot_close_undo_hook(app: str, hook: SlotCloseHook) -> None:
    """Ask to be told when a dismissal *app* already recorded has to be TAKEN BACK.

    The close touches three independent stores — the in-memory slot table, the
    history file, and whatever the app itself writes — and it cannot make them
    atomic. So each committed step needs an inverse, or some ordering of the three
    always leaves a pair disagreeing when a later step fails: notify last leaves a
    live worker behind a dismissed tab, notify first leaves a stopped worker behind
    a tab that came back. Only a compensating action closes both.

    Same contract as :func:`register_slot_close_hook`: idempotent by app name, and
    re-registered from the app's watchdog because this registry is process memory.
    """
    if app:
        _SLOT_CLOSE_UNDO_HOOKS[app] = hook


def unregister_slot_close_undo_hook(app: str) -> None:
    """Drop *app*'s undo hook. Safe when nothing is registered."""
    _SLOT_CLOSE_UNDO_HOOKS.pop(app, None)


async def notify_slot_close_undone(app: str, slot_key: str) -> bool:
    """Tell *app* the dismissal of ``slot_key`` did NOT happen after all.

    Called only when the close failed AFTER :func:`notify_slot_closed` succeeded,
    so the app has recorded a stop the user is not getting. Never raises, and
    returns whether the app was told — a caller that is already reporting failure
    has nothing better to do with a second failure than log it, and the app's own
    reconciliation is what recovers from there.
    """
    if _UNTOLD_CLOSES.get(app, {}).pop(slot_key, None) is not None:
        return True
    hook = _SLOT_CLOSE_UNDO_HOOKS.get(app)
    if hook is None:
        return True
    try:
        await hook(slot_key)
    except Exception:  # noqa: BLE001 - reported to the caller, never raised
        logger.warning("slot-close UNDO hook for app %r failed on %r", app, slot_key, exc_info=True)
        return False
    return True


async def notify_slot_closed(app: str, slot_key: str) -> bool:
    """Tell *app* the user dismissed ``slot_key``.

    Only for a DELIBERATE dismissal. Idle-slot archival also persists a slot with
    ``closed=True``, and it must NOT come through here: an app cannot tell the two
    apart from the transcript afterwards (the ``closed_at`` stamp is written on both
    paths), so mixing them would make "the user asked this to stop" and "this was
    quiet for three days" the same event. An app worker that stops because it was
    merely idle is a silent failure; that is precisely what this seam exists to
    avoid, so the distinction is drawn by WHICH call site fires — not by a flag the
    hook has to interpret.

    Never raises, and returns whether the app was actually TOLD. The caller needs
    that answer because the hook is not a notification for its own sake: for a
    crew it is the write that pauses the worker. Swallowing a failure silently let
    the close finish while the crew stayed live and auto-approved, and its
    watchdog then relaunched the tab the user had just dismissed. So the failure
    is reported rather than raised — the seam keeps its promise not to blow up an
    unrelated app's teardown, and the close path decides what a lost dismissal
    means (see ``api_chat_slot_delete``, which refuses to proceed).

    An app that has not started since the gateway did has registered nothing yet, and drives
    nothing yet either. It counts as told, and is told as it registers its hook.
    """
    from kiro_crew.apps import boot_start

    if app not in _SLOT_CLOSE_HOOKS and boot_start.is_starting(app, backend=False):
        _UNTOLD_CLOSES.setdefault(app, {})[slot_key] = asyncio.get_running_loop()
        return True
    hook = _SLOT_CLOSE_HOOKS.get(app)
    if hook is None:
        return True
    try:
        await hook(slot_key)
    except Exception:  # noqa: BLE001 - reported to the caller, never raised
        logger.warning("slot-close hook for app %r failed on %r", app, slot_key, exc_info=True)
        return False
    return True


def forget_app_hooks(app: str) -> None:
    """Drop every in-process hook *app* registered. For UNINSTALL, not disable.

    The three registries above are process memory keyed by app name, and nothing
    dropped an entry: ``unregister_app_disable_hook``,
    ``unregister_slot_close_hook`` and ``unregister_slot_close_undo_hook`` existed
    with no caller. Uninstall already drops the app's other per-app process state
    (notification channels, the app-secret cache) and deletes its workspace, so a
    surviving hook is a closure over a store whose files are gone.

    That is not merely untidy, because :func:`notify_slot_closed` reports failure
    rather than swallowing it and ``api_chat_slot_delete`` REFUSES the dismissal on
    a false return. A slot belonging to an uninstalled app therefore becomes
    undismissable: the stale hook raises, the close is refused with
    ``app_close_hook_failed``, and the user is left with a tab they cannot get rid
    of for an app that does not exist. Dropping the entry restores the
    no-hook-registered path, which returns True and lets the close proceed.

    DISABLE deliberately does not call this, and the asymmetry with the
    notification channels next to it is the reason rather than an oversight:
    those ARE unregistered on both paths, because the gateway's own enable
    pipeline puts them back. These registries are not gateway-owned. They are
    repopulated only from each app's own watchdog -- ``register_app_disable_hook``
    says so -- so clearing them on disable would leave a window after a re-enable,
    before that watchdog next runs, in which a dismissal quietly fails to reach a
    worker that is live again. Uninstall has no such window: nothing re-registers
    behind it.
    """
    unregister_app_disable_hook(app)
    unregister_slot_close_hook(app)
    unregister_slot_close_undo_hook(app)
    _UNTOLD_CLOSES.pop(app, None)
