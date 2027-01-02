"""Integration-layer fixtures: the real gateway, booted in THIS process.

This directory is the middle layer of the test pyramid. A unit test in
``test/`` builds a bare ``web.Application()`` with a handful of routes and
mocks the rest; the E2E suites (``test/test_e2e_smoke.py``, ``test/e2e/``,
``test/test_playwright_e2e.py``) spawn ``kirocrew gateway`` as a subprocess
behind ``KIROCREW_E2E=1``. Neither answers "do the real modules work when
wired together?" -- that is what a test here answers:

* the real ``GatewayOrchestrator`` boot sequence (``run()``), not a hand-copied
  subset of it, so a new boot step is covered the day it lands;
* a real ``KIROCREW_HOME`` under ``tmp_path`` -- real session store, real
  config, real memory bindings, real agent-spec directory;
* the ONLY fake is the model: ``kiro_crew.testing.fake_acp_backend`` stands in
  for ``kiro-cli`` (tests MUST NOT spawn the real one);
* the HTTP client talks to the port the gateway actually bound, on loopback,
  from the same interpreter and event loop -- so an event-loop stall in one
  request is observable from another, and a "restart" is a second boot on the
  SAME home.

Why boot through ``run()`` and not through ``_init_dashboard()`` alone: the
bugs this layer exists for live in the seams BETWEEN boot steps -- memory
preparation vs workflow init, spec scanning vs tool policy, admission vs the
resource controller. A fixture that re-implements the sequence drifts from
the real one silently.

The one thing ``run()`` does that a test cannot survive is its last line:
``_shutdown_and_exit`` ends in ``os._exit``. Everything before that line is the
REAL shutdown sequence -- the run-marker settle and clear, ``_shutdown()``, the
orphaned-session cleanup, the crew-log and event-log drains, the log-queue
drain -- and a harness that re-implemented it drifted from it one leftover
at a time. So the boot helper does not re-implement it: teardown sets
``shutdown_event`` exactly as SIGTERM would, lets ``run()`` walk its own exit
path, and intercepts only ``os._exit``, which raises :class:`HarnessExit`
carrying the exit code instead of ending the interpreter. The interception is
held while a boot is live (a ``run()`` that exits on its own mid-test must
raise, not end pytest) and pinned by
``test_boot_smoke.py::test_shutdown_and_exit_ends_in_os_exit``.

The other process-ending path a boot arms is the loop-stall watchdog's
``faulthandler.dump_traceback_later(exit=True)`` timer, which
``start_dashboard`` arms because pytest enables ``faulthandler`` in every
worker. :func:`hard_exit_timer_disabled` is held for the same window and turns
the hard timer's arm into a no-op (the soft stack-dump half stays), so a
25-second loop stall is a failing test, not a dead xdist worker.

Shape: an ``async with`` helper, not an async fixture
-----------------------------------------------------
By this repo's convention (``testing-conventions.md``, "Async tests") the boot
is an ``async with booted_gateway(home)`` block inside the test rather than an
``@pytest_asyncio.fixture``: the teardown has to AWAIT the shutdown on the
test's own loop, and the pinned pytest-asyncio does not run async fixture
teardown there. ``gateway_boot`` is the sync fixture that binds the helper to
an isolated home::

    @pytest.mark.asyncio
    async def test_x(gateway_boot):
        async with gateway_boot() as gw:
            body = await gw.get_json("/api/health", auth=False)

Opt-in
------
The layer runs only with ``KIROCREW_INTEGRATION=1`` (the ``integration`` job
in ``ci.yml`` sets it). A bare ``pytest`` collects these files and skips them:
a boot per test is too slow for the per-commit unit shards, and the Windows
shards must not pay for a POSIX signal-handler dance they do not need.

This directory is a package (``__init__.py``) so this file imports as
``integration.conftest``. The unit files import ``test/conftest.py`` by the
bare name ``conftest``; a second top-level ``conftest`` would shadow it.

The boot reaches no real channel
--------------------------------
``KiroCrewConfig.load_credentials`` merges every ``CREDENTIAL_KEYS`` name from
``os.environ``, and the orchestrator opens Slack/Discord/... transports for
any it finds. A developer with ``SLACK_APP_TOKEN`` exported would otherwise
have a TEST connect their real workspace. ``integration_home`` deletes every
recognised credential variable for the test's duration, so the boot always
sees the no-channel configuration.

The boot is kept out of the developer's home
--------------------------------------------
The gateway runs in this process, so it reads the home wherever production
does: the onboarding import scan walks every foreign agent's home it finds, and
a credit refresh reads kiro-cli's credential stores. ``integration_home`` calls
``isolate_user_home``, whose docstring lists exactly what it moves, drops and
stubs; ``test_boot_smoke.py::test_a_boot_reads_nothing_from_the_outer_home``
boots under a stand-in home and fails on any read beneath it.

One process, many homes: what a boot leaves behind, and who puts it back
-------------------------------------------------------------------------
The whole layer runs in one interpreter, and every boot is a fresh
``KIROCREW_HOME``. A production gateway is one process for one home, so
startup pins home-derived state in module globals, installs process-wide
hooks and raises process limits, and never expects any of it to change or to
be undone. Left alone, the second boot in a worker inherits the first home's
copies and the last test's residue. Four mechanisms cover it. The lists ARE
the contract, and ``test_a_second_boot_touches_only_known_module_globals`` is
the witness that keeps them honest: it diffs every loaded ``kiro_crew`` module's
globals across a second boot, so a home-derived global startup grows that is
on no list goes red there, naming itself, rather than surfacing as a
cross-home flake three tests later.

1. **Reset** by ``_reset_home_bound_globals``, before every boot and at the
   end of every teardown (normal, ``restart()``, and the exceptional exit):

   * ``dashboard.token_secret._SECRET`` -- cached token signing key, read
     from ``<home>/token_signing.key``; a stale one signs tokens the new
     home's gateway still accepts.
   * ``dashboard.token_auth._revoked_store_singleton`` -- revoked-nonce store
     pinned to the first ``config_dir()``; ``_state`` and ``_app_perms_cache``
     -- nonce and permission state for the previous gateway's tokens.
   * ``dashboard.revocation_gen._gen`` -- memoised revocation generation,
     loaded from the home's counter file.
   * ``dashboard.cautious_boot._battery_started`` -- whether the boot's MCP
     servers have all been launched; a boot sets it once, seconds after ready.
   * ``crash_guard._CRASH_LOG`` -- crash-record path pinned to the home by
     ``install_loop_handler``.
   * ``safety_override`` singleton and the pushed yolo-policy verdict -- an
     override a test activates (``POST /api/chat/mode`` with ``yolo``) must
     not survive into the replacement gateway; queued breadcrumb writes are
     drained first so none lands after the home is gone.
   * ``config.live`` snapshot and subscriptions -- the process-global config
     watcher every point-of-use reader prefers over its own config.
   * ``config.bots_missing`` state -- the Bots the config watcher last saw in the
     home, and an open loss of them. With the old ones kept, the next boot does not
     begin with its own home's, and whether it replaces ``_seen`` depends on
     whether a config load runs before the boot ends.
   * the globals ``conftest_resets_config_history.config_history_fresh_values``
     names beside ``bots_missing`` -- what ``config.config_history`` remembers of
     the home's kept ``config.json`` copies (a load that finds its version held
     records that copy's write time), and whether the note for a failed copy rang.
   * ``hooks._DENIED_STATE_LAST_GOOD`` and ``_DENIED_STATE_GEN`` -- the last
     ``denied_commands.json`` text and save count per path. Where the namespace
     sandbox works, a boot's first spawn creates that file as ``{}``, so the next
     boot on the home records it; where it does not, the file stays absent.
   * ``autonudge._INSTANCE`` -- the process-global service reference the
     gateway publishes; stopped and cleared if ``_shutdown()`` left it.
   * ``platform.context`` active :class:`PlatformContext` and
     ``platform.bootstrap`` boot state -- config and governance the first
     boot composed; a ``restart()`` must compose its own.
   * ``embeddings`` shared embedder and model-download manager -- both pinned
     to the home's model path, and both already ship the "KIROCREW_HOME
     changes" reset this calls.
   * ``crew_log.emit`` caches and its shutdown-drain flag -- the real exit
     path drains the session log and marks the writer as draining for
     shutdown, which would keep the next boot's writer from starting.
   * ``sandbox._SHIM_ARGV_CACHE`` -- the spawn shim's resolved argv, derived
     from the boot's config and home.
   * ``apps.credential_masks._cache`` -- the parsed ``credentialMasks`` of
     every app manifest the boot's spawns read, keyed on the home's paths.
   * ``apps.manager_records._recorded_names_cache`` -- the apps folder's
     recorded entry names that a boot's listings reuse, keyed on its path.
   * ``apps.app_agent_tools._cache`` and ``_third_party_cache`` -- the agent
     tools the home's installed apps declare (and, for third-party apps, the
     owner approved), keyed on that home's manifests and approved sets.
   * ``apps.routes_proxy`` app-secret cache and its invalidation counts -- the
     secret the reverse proxy signs each app's requests with, keyed by app name
     only. A later home with an app of the same name would have its requests
     signed with the earlier home's secret, which its backend refuses.
   * ``config.loader`` materialized-agent snapshot (``_MATERIALIZED_AGENTS``,
     ``_MATERIALIZED_STEMS``, ``_MATERIALIZED_SEEN``, ``_MATERIALIZED_COMPLETE``, ``_MATERIALIZED_MEMO``,
     ``_MATERIALIZED_AGENTS_READY``) -- the declared names, file-name map,
     removal evidence and scan completeness of the home's
     ``kiro/agents`` directory, which the next boot would read as its own until
     its first refresh lands.
   * ``dashboard.handlers.updates._auto_effect`` -- the update loop's derived
     ``auto_update_effect``, read from the boot's install root and policy; a
     stale one is served on the next boot's status frames, and it is also what
     arms the status path's background re-derivation.
   * ``sandbox`` cgroup-counter baselines (``_SLICE_THROTTLE_PROBE_SEEN``,
     ``_SLICE_THROTTLE_EDGE_AT``, ``_SLICE_MEMHIGH_EVENTS_SEEN``,
     ``_SLICE_OOM_SEEN``) -- each is "seeded from the first read in this
     process", and a fresh process has none; a baseline carried across boots
     would let the second boot read the first one's counter climb as a live
     throttle episode.
   * ``security.paths`` resolver bookkeeping (``_path_resolve_degraded``,
     ``_path_resolve_load_probes``, ``_path_resolve_thread_waits``) -- the
     per-prefix stall cooldowns and load-probe counts, and each calling
     thread's cumulative wait allowance. A fresh process has none. Carried
     into the next boot, a cooldown charged under the temp prefix every home
     shares refuses that boot's own paths, and the event-loop thread (one
     ident across boots) starts with the last boot's spend. A wait is
     recorded only once it clears ``_PATH_RESOLVE_WAIT_FLOOR_SECS``, so how
     many entries a boot leaves depends on how loaded the host is. The
     rootdir conftest resets them per test; this resets them per boot.
   * ``dashboard.status_counts`` cache -- the cron and lesson counts the
     status snapshot serves for ``_WS_COUNTS_CACHE_TTL`` seconds after one
     store read. Within that window the next boot would serve the previous
     home's counts; past it, whether the next boot refreshes depends on how
     long the boots took.
   * ``mcp_gateway.overlay_refresh._refresher`` -- the running broker's
     overlay-refresh hook, bound to that boot's orchestrator; the broker stop
     clears it, and this covers a boot whose teardown did not reach the stop.
   * ``kas_workflows.chat._DASHBOARD_WIRING`` -- the start's KAS workflow
     hooks install, a task of that boot's event loop that a dashboard chat's
     session start waits for while it runs. The shutdown ends the task but
     keeps the handle, and the next boot records its own only after its bind,
     so a session start in between would read the last boot's; a fresh
     process has none.
   * ``metrics.inventory_gauges`` TTL cache, loader singletons and
     install-reporter claim, through its own ``reset_for_testing()`` -- the
     cached counts are the home's, and each boot claims the reporter role
     itself, as a fresh process does.
   * ``diag.threads._prev_reading`` and ``_ondemand_prev`` -- the per-thread
     CPU samples the thread ledger reports deltas against. The diag recorder
     takes one into both on every sample (``DEFAULT_SAMPLE_SECS``) and
     ``debug_threads mode=now`` takes one into ``_ondemand_prev`` on request, so
     whether a boot leaves entries depends on how long it ran; a fresh process
     has none.
   * ``notifications.resource_pressure``'s published posture, its decline step
     and the per-session growth marks -- the boot's notifier writes them from
     live host memory and disk samples, so what a boot leaves depends on the
     host's load; a fresh process has none.
   * ``platform.governance._CONFIRM_PATTERNS_MEMO`` -- the ``hooks.confirm_tools``
     patterns read from the home's config files, keyed on their fingerprint.
     Grant writers and gate checks fill it whenever no live snapshot is up,
     so whether a boot leaves one, and from which home, depends on timing; a
     fresh process has none.
   * ``recall_pool._settings_cache`` -- the home's ``memory.recall_pool_*``
     settings with the time they were read, reused for one second. Every
     recall read refreshes it, so whether a boot leaves one, and how old, depends
     on timing; a fresh process has none.
   * ``config.loader_credentials._boot_raw_env`` -- the raw ``.env`` map the
     first ``load_credentials`` of the process recorded, which the live watcher
     seeds its credential diff baseline from. It is home-derived and
     recorded-once, so a fresh boot in a different home must start without the
     prior home's map; a fresh process has none.
   * ``config.loader_credentials._env_owned_keys`` -- the keys ``.env``
     propagation actually wrote into ``os.environ`` (so a live removal pops only
     what ``.env`` owns, never an inherited value it merely matched). A boot's
     credential propagation grows it, so a fresh boot in a different home must
     start with none of the prior home's keys; a fresh process has none.
   * ``agent._main_spec_unreadable`` and ``agent._main_spec_skip_generation``
     -- whether the home's ``kirocrew.json`` could not be read, and the
     governance generation the episode's last sibling pass ran under. Both
     describe the previous home's spec, whose hold must not carry over to the
     next home's rebuild; a fresh process has neither. The episode revision and
     its warning state belong to the same episode and are cleared with it.
   * ``apps.hidden_sessions`` published sets (``_hiding_apps``, ``_app_ids``),
     its dashboard bindings and its trust-config subscription handle -- the apps
     of the home that may hide their chats, and every app id it has seen. A
     refresh that lands after a boot's snapshot would otherwise publish the
     previous home's apps into the next boot; the handle would keep the next
     boot from subscribing again once ``config.live`` dropped the subscription.
   * ``context._workspace_config_sub`` -- the ``workspaces`` subscription handle
     that drops a moved workspace's cached stores; held over, it would keep the
     next boot's ``ContextBuilder`` from subscribing on the new watcher.
   * ``notifications.resource_pressure._current_posture`` and ``_worsened``
     -- the host posture the notifier last sampled and its latest step of
     decline. Every sample replaces them with that moment's reading, so two
     boots on one runner can leave different values; a fresh process has
     neither, and the next boot's work-ledger probe must not read the last
     boot's posture before its own first sample. The rootdir conftest resets
     them per test; this resets them per boot.
   * ``memory_graph_service._GRAPHS`` -- one ``StoreGraph`` per store path of
     the home, with whether its layout build was asked yet and any build child.
     A boot's repair loop fills it on its first visit after the boot's memory
     migration ends (not on Windows), so whether a boot leaves one depends on
     timing; a fresh process has none. Cleared in place through ``forget_graphs()``, which
     also ends a build still running. The rootdir conftest resets it per test;
     this resets it per boot.
   * ``history_listing_memo._memo`` -- the last whole listing of the home's
     session folder. The Crew Mode start pass lists the sessions about two
     seconds into a boot, so whether a boot leaves one depends on how long it
     ran; a fresh process has none. The rootdir conftest resets it per test;
     this resets it per boot.

2. **Snapshot and restore** around the boot by ``booted_gateway``, on every
   exit: the SIGINT/SIGTERM/SIGHUP handlers ``run()`` installs; the event loop's
   exception handler ``crash_guard.install_loop_handler`` replaces; the
   ``RLIMIT_NOFILE`` soft limit ``raise_nofile_soft_limit`` raises; and the
   ``os.environ`` keys startup writes (``KIROCREW_BOUND_PORT`` /
   ``KIROCREW_BOUND_HOST``).

3. **Waited for** by ``_teardown_boot``: the memory-preparation worker is a
   THREAD behind a process-wide fence (``kiro_crew.memory_startup``) that
   ``_shutdown()`` cannot join, so teardown polls until the fence drops. Each
   MCP probe runs on a pooled ``mc-mcpprobe`` thread too, which outlives the
   reap's cancel until the server it spawned has exited. That server got this
   home as its ``KIROCREW_HOME`` and creates the directory as it starts, so
   one still starting would put ``<tmp_path>/home`` back after the test
   removed it; after the reap, teardown shuts that pool down and joins it.
   The hidden-chat refresh startup asks for runs on the loop's default executor,
   which nothing joins, so teardown waits until none is queued or running before
   the reset clears what it publishes. The memory repair loop's graph build pass
   runs on a pooled ``mc-membg`` thread the same way, so teardown refuses new
   passes and waits out a running one before the reset forgets the graphs.
   Every other ``asyncio.to_thread`` call outlives the reap's cancel too, and the
   Crew Mode start pass lists the home's sessions in one. Each boot therefore
   gets its own default executor, as ``run_gateway()`` gives the real one, and
   teardown joins it before the reset.

4. **Reaped** by ``_teardown_boot``: every asyncio task the boot created that
   ``_shutdown()`` did not end. Production never needs to -- ``os._exit``
   follows -- so the MCP probe, the terminal-title poller, the follow-up sweep
   and their kin keep running against a home the
   test has discarded. Teardown snapshots ``asyncio.all_tasks()`` before the
   boot, cancels every survivor the boot added, and fails the test if one
   refuses to end within ``TASK_REAP_SECS``.

A boot that times out, is cancelled, or whose ``run()`` dies reaps its own
task and runs the same teardown before the error propagates.

What this boot does NOT run
---------------------------
The only FAKE is the model. But the boot is ``GatewayOrchestrator.run()``, not
``kirocrew gateway``, and it runs with ``test_mode=True`` and ``no_crons=True``,
so these production steps are skipped here and belong to the E2E layer:

* everything ``run_gateway()`` does before it constructs the orchestrator --
  platform boot, ``_apply_slice_limits``, the agents-dir janitor, the agent
  scratch sweep, the kiro-cli log cap and the telemetry beacon;
* ``test_mode``: the kiro-cli readiness probe (``assume_kiro_ready``) and the
  policy-distribution refresher with its ceiling projection, both outbound;
* ``no_crons``: cron arming and reconciliation (jobs load, none fires).

The flags are fixed: a test that needs one of those steps is an E2E test
today, and the helper grows the flag when the first such in-tree test does.

Route coverage
--------------
Every request made through :class:`IntegrationGateway` is attributed to the
aiohttp ROUTE it resolved to (``/api/sessions/abc`` counts toward
``GET /api/sessions/{key}``). With ``KIROCREW_INTEGRATION_HITS_DIR`` set, each
pytest process writes its hit set plus the full registered-route list at
session end; ``scripts/check_integration_route_coverage.py`` unions them and
reports the share of registered routes this suite exercised. That share is
the layer's primary coverage metric (line coverage is secondary here: a route
served end-to-end proves the wiring, a line reached by a mock does not).

The dump directory must be an ABSOLUTE path OUTSIDE the repository checkout,
and the run refuses at configure time otherwise. pytest's CWD is the repo
root, so a relative value would land the dumps in the checkout -- the exact
residue the rootdir conftest exists to prevent -- and a value inside the
checkout, ignored or not, is a file the run leaves behind. CI passes
``${{ runner.temp }}``; locally use a fresh ``mktemp -d``.
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import json
import os
import re
import secrets
import signal
import sys
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterator, NoReturn

import pytest
from aiohttp import ClientSession, ClientTimeout
from conftest_resets_config_history import config_history_fresh_values

from kiro_crew import agent as agent_mod
from kiro_crew import (
    autonudge,
    context,
    crash_guard,
    embeddings,
    executors,
    github_runner,
    history_listing_memo,
    hooks,
    memory_graph_service,
    memory_startup,
    onboarding_sources,
    recall_pool,
    safety_override,
    sandbox,
    sandbox_wrap,
    shutdown_event,
    update_next_start,
    vector_memory_member,
)
from kiro_crew.acp import client as acp_client
from kiro_crew.agent_sdk import host_auth, kas_machine
from kiro_crew.apps import (
    app_agent_tools,
    credential_masks,
    execution,
    hidden_sessions,
    manager_records,
    routes_proxy,
)
from kiro_crew.apps.builtin_adoption_pins import HARNESS_PINS_ENV, load_adoption_pins
from kiro_crew.config import bots_missing
from kiro_crew.config import live as config_live
from kiro_crew.config import loader as config_loader
from kiro_crew.config.loader import CREDENTIAL_KEYS
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import (
    app_token_denials,
    cautious_boot,
    loop_watchdog,
    revocation_gen,
    status_counts,
    token_auth,
    token_secret,
)
from kiro_crew.dashboard.handlers import kiro_usage_api
from kiro_crew.dashboard.handlers import updates as dashboard_updates
from kiro_crew.diag import threads as diag_threads
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.mcp_gateway import overlay_refresh
from kiro_crew.metrics import inventory_gauges
from kiro_crew.notifications import resource_pressure
from kiro_crew.platform import bootstrap as platform_bootstrap
from kiro_crew.platform import context as platform_context
from kiro_crew.platform import governance
from kiro_crew.relay_client import provider as relay_provider
from kiro_crew.security import paths as security_paths
from kiro_crew.testing import fake_acp_backend
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

try:  # POSIX only; the layer is Linux-only in CI, but keep the import honest.
    import resource as _resource
except ImportError:  # pragma: no cover - Windows
    _resource = None  # type: ignore[assignment]

#: When a fresh process's seal began, so each boot starts sealed as a new process does.
_FRESH_SEAL_BEGAN = getattr(sandbox_wrap, "_seal_began", None)

#: Opt-in switch for the whole directory (see module docstring, "Opt-in").
INTEGRATION_ENV = "KIROCREW_INTEGRATION"

#: How long the in-process boot may take before the helper gives up. The
#: subprocess harness budgets 5-15s for the same boot plus interpreter start;
#: in-process there is no interpreter start, but memory preparation and the
#: fake-ACP probe are real work. A test that needs a different deadline passes
#: ``boot_secs`` to :func:`booted_gateway` itself.
DEFAULT_BOOT_TIMEOUT_SECS = 60.0

#: How long teardown waits for the memory-preparation thread to drop its fence
#: after ``_shutdown()``. The worker has no stop check inside its longest steps
#: (store repair, index rebuild), so this is the bound on one of those.
MEMORY_FENCE_DRAIN_SECS = 30.0

#: How long the safety-override breadcrumb worker may take to drain its queue
#: before a reset; a write still queued would land after the home is gone.
BREADCRUMB_DRAIN_SECS = 5.0

#: Env var naming the directory the route-hit / route-registry dumps go to.
HITS_DIR_ENV = "KIROCREW_INTEGRATION_HITS_DIR"

#: The checkout this file lives in; a dump directory may not resolve inside it.
_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Routes hit by every request made through :class:`IntegrationGateway`, and
#: the routes the real app registered, per process. xdist workers each write
#: their own file; the coverage script unions them.
_HIT_ROUTES: set[tuple[str, str]] = set()
_REGISTERED_ROUTES: set[tuple[str, str]] = set()

#: Type of what ``gateway_boot`` returns: call it for a fresh boot on the
#: fixture's home, ``async with`` the result.
GatewayBoot = Callable[[], "contextlib.AbstractAsyncContextManager[IntegrationGateway]"]

#: aiohttp's dynamic-segment token, ``{name}`` or ``{name:regex}``.
_ROUTE_TOKEN = re.compile(r"(\{[^}]*\})")


#: How long a boot's leftover asyncio task gets to honour cancellation before
#: teardown fails the test that booted it.
TASK_REAP_SECS = 10.0

#: How long ``run()`` gets to walk its own exit path after ``shutdown_event``
#: is set: the product's graceful budget plus its bounded drains, with room.
SHUTDOWN_PATH_SECS = 60.0


class HarnessExit(BaseException):
    """``os._exit`` intercepted at the end of ``_shutdown_and_exit``.

    A ``BaseException`` so no ``except Exception`` on the exit path can swallow
    it. ``code`` is what the gateway would have exited with.
    """

    def __init__(self, code: int) -> None:
        super().__init__(f"gateway exit intercepted (code {code})")
        self.code = code


@contextlib.contextmanager
def hard_exit_timer_disabled() -> "Iterator[None]":
    """Keep the loop-stall watchdog's C-level exit timer off while a boot is live.

    ``start_dashboard`` arms :class:`~kiro_crew.dashboard.loop_watchdog.LoopStallWatchdog`
    whenever ``faulthandler`` is enabled -- which pytest does for every worker --
    and its hard timer is ``faulthandler.dump_traceback_later(exit=True)``: 25s
    without a loop beat and the PROCESS exits, which here is the xdist worker
    and every test it still owed. A stalled loop in this layer is a test
    failure to report, not a gateway to put down. The soft half of the watchdog
    (stack dump without exit) stays armed; only the two module-level arm/cancel
    callables the hard half resolves at call time are replaced, and any timer
    already pending is cancelled on exit.
    """
    real_arm = loop_watchdog._default_arm_later
    real_cancel = loop_watchdog._default_cancel_later

    def _arm_nothing(timeout: float, file: Any = None) -> None:
        return None

    def _cancel_nothing() -> None:
        return None

    loop_watchdog._default_arm_later = _arm_nothing
    loop_watchdog._default_cancel_later = _cancel_nothing
    try:
        yield
    finally:
        loop_watchdog._default_arm_later = real_arm
        loop_watchdog._default_cancel_later = real_cancel
        faulthandler.cancel_dump_traceback_later()


def hard_exit_timer_is_disabled() -> bool:
    """Whether :func:`hard_exit_timer_disabled` is in force."""
    return loop_watchdog._default_arm_later.__name__ == "_arm_nothing"


@contextlib.contextmanager
def intercepted_os_exit() -> "Iterator[None]":
    """Turn ``os._exit`` into :class:`HarnessExit` for the duration.

    Process-wide by necessity (``gateway.py`` calls the ``os`` module's
    attribute), so it is held only while a boot is live. Another ``os._exit``
    inside that window raises too, which in a test process is the better
    outcome: a killed interpreter reports nothing.
    """
    real_exit = os._exit

    def _raise(code: int = 0) -> "NoReturn":
        raise HarnessExit(int(code))

    os._exit = _raise  # type: ignore[assignment]
    try:
        yield
    finally:
        os._exit = real_exit


def resolve_dump_dir(raw: str | None) -> Path | None:
    """The validated dump directory, or ``None`` when dumps are off.

    Refuses a relative path and any path that resolves inside the repository
    checkout (module docstring, "Route coverage"). Raises ``pytest.UsageError``
    so a misconfigured run stops before it boots anything.
    """
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise pytest.UsageError(
            f"{HITS_DIR_ENV} must be an absolute path outside the checkout, got {raw!r}: "
            "pytest's CWD is the repository root, so a relative value writes the route "
            "dumps into the checkout"
        )
    resolved = candidate.resolve()
    if resolved == _REPO_ROOT or _REPO_ROOT in resolved.parents:
        raise pytest.UsageError(
            f"{HITS_DIR_ENV}={raw!r} resolves inside the repository checkout {_REPO_ROOT}; "
            "point it at a temporary directory outside the checkout (CI uses runner.temp)"
        )
    return resolved


def pytest_configure(config: pytest.Config) -> None:
    """Fail a misconfigured dump directory before any gateway boots."""
    resolve_dump_dir(os.environ.get(HITS_DIR_ENV))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip this directory unless the layer was asked for."""
    if os.environ.get(INTEGRATION_ENV):
        return
    here = Path(__file__).resolve().parent
    skip = pytest.mark.skip(reason=f"integration layer; set {INTEGRATION_ENV}=1 to run")
    for item in items:
        if Path(str(item.path)).resolve().is_relative_to(here):
            item.add_marker(skip)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Flush this process's route-hit set and route registry for the script."""
    directory = resolve_dump_dir(os.environ.get(HITS_DIR_ENV))
    if directory is None or not _REGISTERED_ROUTES:
        return
    directory.mkdir(parents=True, exist_ok=True)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    stem = f"{worker}-{os.getpid()}"
    (directory / f"hits-{stem}.json").write_text(
        json.dumps(sorted(list(pair) for pair in _HIT_ROUTES)), encoding="utf-8"
    )
    (directory / f"routes-{stem}.json").write_text(
        json.dumps(sorted(list(pair) for pair in _REGISTERED_ROUTES)), encoding="utf-8"
    )


def _canonical_path(resource: Any) -> str | None:
    info = resource.get_info()
    return info.get("path") or info.get("formatter") or None


def _token_pattern(token: str) -> str:
    """``{name}`` -> one path segment; ``{name:regex}`` -> that regex."""
    inner = token[1:-1]
    return "(" + (inner.split(":", 1)[1] if ":" in inner else "[^/]+") + ")"


def _path_matches(canonical: str, concrete: str) -> bool:
    """Match a concrete request path against an aiohttp resource path.

    Handles the literal, ``{name}`` and ``{name:regex}`` forms. The literal
    spans are regex-escaped so a metachar in a fixed segment (a ``.`` in a
    filename route) cannot over-match; only the tokens become groups. Static
    prefix mounts (``PrefixResource``) carry no ``path``/``formatter`` and are
    not counted as routes: serving a bundled asset is not a contract this
    layer is about.
    """
    if canonical == concrete:
        return True
    if "{" not in canonical:
        return False
    pattern = "".join(
        _token_pattern(piece) if _ROUTE_TOKEN.fullmatch(piece) else re.escape(piece)
        for piece in _ROUTE_TOKEN.split(canonical)
    )
    return re.fullmatch(pattern, concrete) is not None


def registered_routes(app: Any) -> frozenset[tuple[str, str]]:
    """Every ``(METHOD, canonical path)`` the live router serves.

    The same reading the coverage metric is measured against, so a test that
    sweeps "every route of a kind" and the ratchet that counts it agree on what
    a route is: static prefix mounts carry no path and are not routes; HEAD and
    OPTIONS are aiohttp's own and not contracts of this layer.
    """
    routes: set[tuple[str, str]] = set()
    for resource in app.router.resources():
        canonical = _canonical_path(resource)
        if not canonical:
            continue
        for route in resource:
            if route.method in ("HEAD", "OPTIONS"):
                continue
            routes.add((route.method, canonical))
    return frozenset(routes)


def _record_registered_routes(app: Any) -> None:
    _REGISTERED_ROUTES.update(registered_routes(app))


@dataclass
class IntegrationGateway:
    """Handle on one in-process gateway boot.

    ``home`` outlives a ``restart()``; the orchestrator, port and token do not.
    """

    home: Path
    orchestrator: Any
    port: int
    token: str
    _run_task: "asyncio.Task[None]"
    _client: ClientSession
    _boot_secs: float
    _tasks_before: frozenset["asyncio.Task[Any]"]
    _cookie: str = ""

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def state(self) -> Any:
        """The live ``DashboardState`` -- for assertions on in-memory state."""
        return self.orchestrator.dashboard_state

    @property
    def app(self) -> Any:
        """The real ``web.Application`` the orchestrator built."""
        runner = self.orchestrator._dashboard_runner
        return runner.app if runner is not None else None

    def registered_routes(self) -> frozenset[tuple[str, str]]:
        """``(METHOD, canonical path)`` for every route this boot serves."""
        return registered_routes(self.app)

    def _note_hit(self, method: str, path: str) -> None:
        # "Hit" means REQUESTED, whatever the status came back: the metric
        # measures which contracts the suite exercised, and a 4xx a test
        # proves on purpose is one of them.
        app = self.app
        if app is None:
            return
        for resource in app.router.resources():
            canonical = _canonical_path(resource)
            if not canonical or not _path_matches(canonical, path):
                continue
            for route in resource:
                if route.method in (method, "*"):
                    _HIT_ROUTES.add((route.method, canonical))
                    return

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        auth: bool = True,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        **kwargs: Any,
    ) -> Any:
        """One HTTP request against the live gateway. Returns the response.

        ``auth=True`` (default) sends the dashboard session cookie ``_boot``
        minted from the boot token; pass ``auth=False`` to prove the 401/403
        side of a contract. The cookie, not ``?token=``: the link token is a
        one-use nonce that the ``mixed_internal`` routes (``/api/chat/slots``
        among them) refuse once any ordinary route has minted the cookie, and
        aiohttp's jar does not keep cookies set by an IP host, so the harness
        carries it as a header the way the E2E ``_Client`` carries its jar.
        """
        url = f"{self.base_url}{path}"
        params = dict(kwargs.pop("params", {}) or {})
        headers = dict(headers or {})
        if auth:
            headers["Cookie"] = self._cookie
        self._note_hit(method.upper(), path.split("?", 1)[0])
        return await self._client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=ClientTimeout(total=timeout),
            **kwargs,
        )

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return await self.request("POST", path, json_body=json_body, **kw)

    async def put(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return await self.request("PUT", path, json_body=json_body, **kw)

    async def patch(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return await self.request("PATCH", path, json_body=json_body, **kw)

    async def delete(self, path: str, **kw: Any) -> Any:
        return await self.request("DELETE", path, **kw)

    def mcp_headers(self, session_key: str) -> dict[str, str]:
        """The headers a managed MCP server sends on the session's behalf.

        The launcher's half of the session-token handshake, done in-process:
        mint a token, publish its signed ``token -> session_key`` record the way
        ``session/new`` does, and hand back the three headers the internal
        routes authenticate on (``X-Internal-Secret`` proves the loopback
        process, ``X-Session-Token`` attests the ``X-Session-Key``). Use with
        ``auth=False``: these routes are for processes, not the dashboard user.
        """
        from kiro_crew.session_token_sig import publish_session_token

        token = secrets.token_hex(16)
        publish_session_token(token, session_key)
        return {
            "X-Internal-Secret": self.app["local_secret"],
            "X-Session-Key": session_key,
            "X-Session-Token": token,
        }

    async def get_json(self, path: str, *, expect: int = 200, **kw: Any) -> Any:
        resp = await self.get(path, **kw)
        body = await resp.text()
        assert resp.status == expect, f"GET {path} -> {resp.status}: {body[:500]}"
        return json.loads(body) if body else None

    async def post_json(
        self, path: str, json_body: Any = None, *, expect: int = 200, **kw: Any
    ) -> Any:
        resp = await self.post(path, json_body=json_body, **kw)
        body = await resp.text()
        assert resp.status == expect, f"POST {path} -> {resp.status}: {body[:500]}"
        return json.loads(body) if body else None

    async def shutdown(self) -> None:
        """Stop this boot gracefully (no ``os._exit``). ``home`` is kept.

        The client closes whatever the teardown reports: a task that refused
        cancellation is a test failure, not a reason to leak a connector.
        """
        try:
            await _teardown_boot(self.orchestrator, self._run_task, self._tasks_before)
        finally:
            await self._client.close()

    async def restart(self) -> "IntegrationGateway":
        """Stop and boot again on the SAME home -- what ``kirocrew restart`` does.

        The handle is updated in place so the enclosing ``async with`` closes
        the new boot. Everything a real restart loses (in-memory state) is lost
        here too, which is the point: the home-bound globals are reset between
        the two boots exactly as a new process would start without them.
        """
        await self.shutdown()
        fresh = await _boot(self.home, boot_secs=self._boot_secs)
        self.orchestrator = fresh.orchestrator
        self.port = fresh.port
        self.token = fresh.token
        self._run_task = fresh._run_task
        self._client = fresh._client
        self._cookie = fresh._cookie
        self._tasks_before = fresh._tasks_before
        return self


#: The signals ``run()`` puts a shutdown handler on (SIGHUP only where it exists).
SHUTDOWN_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)
)


@dataclass
class _ProcessSnapshot:
    """What ``booted_gateway`` puts back on every exit (docstring, item 2)."""

    signals: dict[int, Any]
    environ: dict[str, str]
    loop_exception_handler: Any
    nofile_limit: tuple[int, int] | None

    @classmethod
    def take(cls, loop: asyncio.AbstractEventLoop) -> "_ProcessSnapshot":
        return cls(
            signals={sig: signal.getsignal(sig) for sig in SHUTDOWN_SIGNALS},
            environ=dict(os.environ),
            loop_exception_handler=loop.get_exception_handler(),
            nofile_limit=(
                _resource.getrlimit(_resource.RLIMIT_NOFILE) if _resource is not None else None
            ),
        )

    def restore(self, loop: asyncio.AbstractEventLoop) -> None:
        for sig, handler in self.signals.items():
            with contextlib.suppress(Exception):
                loop.remove_signal_handler(sig)
            with contextlib.suppress(Exception):
                signal.signal(sig, handler)
        loop.set_exception_handler(self.loop_exception_handler)
        if _resource is not None and self.nofile_limit is not None:
            with contextlib.suppress(Exception):
                _resource.setrlimit(_resource.RLIMIT_NOFILE, self.nofile_limit)
        _restore_environ(self.environ)


def _restore_environ(before: dict[str, str]) -> None:
    """Put ``os.environ`` back to exactly ``before`` -- added keys go, changed
    values revert. Startup writes ``KIROCREW_BOUND_PORT`` and friends and has
    no teardown for them; this is that teardown."""
    for key in set(os.environ) - set(before):
        del os.environ[key]
    for key, value in before.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


def _reset_home_bound_globals() -> None:
    """Forget every module global a boot derives from its home (docstring, item 1).

    Mirrors what ``test/conftest.py``, ``test/test_token_auth.py`` and the
    rootdir conftest's ``_reset_path_resolver_degradation`` isolate per test,
    gathered in one place because a ``restart()`` needs it BETWEEN two boots
    inside one test, where no fixture boundary runs.
    """
    # Platform context first: dropping it fires the ceiling-invalidation
    # callbacks, and safety_override's re-creates its singleton to answer
    # them -- so it must go before the singleton reset, not after.
    platform_context.reset_context()
    platform_bootstrap._reset_boot_state()
    # Drain before reset: a queued breadcrumb publish that runs after the
    # singleton is gone would write into a home the test already discarded.
    safety_override.flush_breadcrumb_writes(BREADCRUMB_DRAIN_SECS)
    safety_override.reset_singleton()
    safety_override.reset_yolo_policy_state()
    token_secret._SECRET = None
    token_auth._revoked_store_singleton = None
    token_auth._state.clear_all()
    token_auth._app_perms_cache.clear()
    token_auth._app_perms_denied.clear()
    revocation_gen._gen = None
    cautious_boot._battery_started = False
    # The first boot's shutdown closed the refusal table, and a new process starts
    # with it open and empty, so the next boot's first refusal is a row again.
    app_token_denials._reset()
    crash_guard._CRASH_LOG = None
    # The machine token fence's config.json read, keyed on the home's file.
    kas_machine._fence_config = None
    config_live.reset_for_tests()
    # One list with the unit suite's per-test reset, so a global added there is
    # forgotten between boots too.
    # Only ``bots_missing`` has a lock of its own.
    for module, name, value in config_history_fresh_values():
        with bots_missing._lock if module is bots_missing else contextlib.nullcontext():
            setattr(module, name, value)
    # Cleared in place: the second-boot witness compares each dict's identity.
    with hooks._DENIED_STATE_LOCK:
        hooks._DENIED_STATE_LAST_GOOD.clear()
        hooks._DENIED_STATE_GEN.clear()
    # The once-per-process boot ``.env`` record: a fresh boot in a different
    # home must not keep the prior home's credential map as its diff baseline,
    # so the harness forgets it between boots. ``config_live.reset_for_tests``
    # deliberately leaves it alone (its own docstring explains why), so it is
    # cleared explicitly here, like every other home-derived boot global.
    config_loader.reset_boot_raw_env()
    # The ``.env`` ownership set (which keys .env propagation actually wrote into
    # os.environ) is grown by every boot's credential propagation, so a fresh
    # boot in a different home must start with none of the prior home's keys.
    config_loader.reset_env_owned_keys()
    embeddings.reset_shared_embedder()
    embeddings.reset_download_manager()
    crew_log_emit.reset_caches()
    sandbox._SLICE_THROTTLE_PROBE_SEEN = None
    sandbox._SLICE_THROTTLE_EDGE_AT = None
    sandbox._SLICE_MEMHIGH_EVENTS_SEEN = None
    sandbox._SLICE_OOM_SEEN = None
    sandbox._SHIM_ARGV_CACHE.clear()
    sandbox_wrap._unsealed_spawn = False
    if hasattr(sandbox_wrap, "_seal_began"):
        sandbox_wrap._seal_began = _FRESH_SEAL_BEGAN
    credential_masks.clear_cache()
    manager_records._recorded_names_cache.clear()
    with app_agent_tools._cache_lock:
        app_agent_tools._cache = None
        app_agent_tools._third_party_cache = None
    with routes_proxy._app_secret_lock:
        routes_proxy._app_secret_cache.clear()
        routes_proxy._app_secret_generation.clear()
    execution.invalidate_shipped_builtin_apps()
    vector_memory_member._IDENTITY_CACHE.clear()
    # Under the refresh lock, so a refresh still publishing finishes first and
    # cannot write the old home's sets back after this clears them.
    with hidden_sessions._refresh_lock:
        hidden_sessions.bind_listing(None, None)
        hidden_sessions._hiding_apps = None
        hidden_sessions._app_ids = frozenset()
        # ``config_live.reset_for_tests`` above dropped the subscription itself.
        hidden_sessions._trust_config_sub = None
    context._workspace_config_sub = None
    config_loader._MATERIALIZED_AGENTS = frozenset()
    config_loader._MATERIALIZED_STEMS.clear()
    config_loader._MATERIALIZED_SEEN.clear()
    config_loader._MATERIALIZED_COMPLETE = False
    config_loader._MATERIALIZED_MEMO = None
    config_loader._MATERIALIZED_AGENTS_READY = False
    governance._CONFIRM_PATTERNS_MEMO = None
    recall_pool._settings_cache = None
    resource_pressure._current_posture = None
    resource_pressure._worsened = None
    # The kept-grant boot state (verdict, recorders, the chats prompt writer): a
    # second boot reads its own home's records, as a fresh process would.
    from kiro_crew import kept_grants, kept_yolo
    from kiro_crew.dashboard import chat_trust_restart, dev_switches_at_start

    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    chat_trust_restart._reset_for_tests()
    # The switch values the last boot started with, read from its home's config.
    dev_switches_at_start._at_start = None
    # And the start facts of ``channel_servers.watches_on_events`` read beside them.
    from kiro_crew.dashboard import watches_on_events

    watches_on_events._facts = None
    watches_on_events._gateway = None
    watches_on_events._ran.clear()
    dashboard_updates._auto_effect = None
    dashboard_updates._auto_effect_task = None
    dashboard_updates._shape_effect = None
    update_next_start._differs_memo = None
    # The ingress a boot publishes for the relay provider belongs to that
    # boot's app; the next boot publishes its own.
    relay_provider.publish_gateway_ingress(None)
    # The KAS workflow hooks install a boot's start records is a task of that
    # boot's event loop; the next boot records its own.
    kas_chat.note_dashboard_wiring(None)
    # Cleared in place, never rebound: the security facade re-exports
    # ``_path_resolve_degraded`` by identity, and the second-boot witness
    # compares each container's identity.
    with security_paths._path_resolve_lock:
        security_paths._path_resolve_degraded.clear()
        security_paths._path_resolve_load_probes.clear()
        security_paths._path_resolve_thread_waits.clear()
    status_counts._counts_cache = (None, None)
    status_counts._counts_cache_ts = float("-inf")
    status_counts._counts_cache_failures = 0
    status_counts._counts_refresh_inflight = False
    overlay_refresh.set_overlay_refresher(None)
    status_counts._last_counts_warn_monotonic = None
    inventory_gauges.reset_for_testing()
    # The host posture the resource-pressure notifier publishes on each sample, as
    # ``test/conftest_resets.py`` drops it per test. Whether a boot's first sample lands
    # before its teardown is timing, so a boot may or may not leave one set.
    resource_pressure._current_posture = None
    resource_pressure._worsened = None
    resource_pressure._worker_growth.clear()
    resource_pressure._session_marks.clear()
    with diag_threads._prev_lock:
        diag_threads._prev_reading.clear()
        diag_threads._ondemand_prev.clear()
    resource_pressure._current_posture = None
    resource_pressure._worsened = None
    # Cleared in place, never rebound: the second-boot witness compares each
    # container's identity.
    resource_pressure._worker_growth.clear()
    resource_pressure._session_marks.clear()
    agent_mod._main_spec_unreadable = False
    agent_mod._main_spec_episode_revision = 0
    agent_mod._main_spec_skip_generation = None
    agent_mod._main_spec_warned.clear()
    live_nudge = autonudge._INSTANCE
    if live_nudge is not None:
        with contextlib.suppress(Exception):
            live_nudge.stop()
        autonudge._INSTANCE = None
    # Shared crew: the tailnet allowlist snapshot, the access set read from the
    # home, what this boot's tailnet setup resolved to, and the boot's host hooks.
    from kiro_crew.dashboard import tailnet_live_allowlist
    from kiro_crew.shared_crew import access as shared_crew_access
    from kiro_crew.shared_crew import access_set as shared_crew_access_set
    from kiro_crew.shared_crew import admission_gate as shared_crew_admission

    tailnet_live_allowlist.reset_for_tests()
    shared_crew_access_set.reset_for_tests()
    shared_crew_access._reset_setup_paths_for_tests()
    shared_crew_admission.install_host_hooks(None)
    # Shared crew: the admission service a boot builds from its home's limits and
    # work store. Left in place, the next boot on the same loop keeps it (and the
    # first home's store), and its cancelled ticker is never restarted.
    ticker = shared_crew_admission._ticker
    if ticker is not None and not ticker.done():
        ticker.cancel()
    shared_crew_admission._ticker = None
    shared_crew_admission.install_service(None)
    shared_crew_admission._last_config_at = 0.0
    shared_crew_admission._SERVICE_LOCK = shared_crew_admission.LoopBoundLock()
    with history_listing_memo._lock:
        history_listing_memo._memo.clear()
    # Cleared in place, never rebound: the second-boot witness compares the
    # dict's identity. Last, so a build child that fails to end skips no other reset.
    memory_graph_service.forget_graphs()


def home_bound_globals_are_clear() -> bool:
    """Whether no home-derived module global is currently populated."""
    from kiro_crew.shared_crew import admission_gate as shared_crew_admission

    return (
        shared_crew_admission._SERVICE is None
        and token_secret._SECRET is None
        and token_auth._revoked_store_singleton is None
        and revocation_gen._gen is None
        and not token_auth._app_perms_cache
        and not routes_proxy._app_secret_cache
        and crash_guard._CRASH_LOG is None
        and autonudge._INSTANCE is None
        and platform_context._ACTIVE is None
        and safety_override._singleton is None
        and embeddings._shared_embedder is None
        and embeddings._download_manager is None
        and sandbox._SLICE_THROTTLE_PROBE_SEEN is None
        and sandbox._SLICE_THROTTLE_EDGE_AT is None
        and not sandbox._SHIM_ARGV_CACHE
        and not config_loader._MATERIALIZED_AGENTS
        and hidden_sessions._hiding_apps is None
        and not hidden_sessions._app_ids
        and not config_loader._MATERIALIZED_STEMS
        and not config_loader._MATERIALIZED_SEEN
        and not config_loader._MATERIALIZED_COMPLETE
        and config_loader._MATERIALIZED_MEMO is None
        and not config_loader._MATERIALIZED_AGENTS_READY
        and governance._CONFIRM_PATTERNS_MEMO is None
        and config_loader._boot_raw_env is None
        and not config_loader._env_owned_keys
        and dashboard_updates._auto_effect is None
        and not agent_mod._main_spec_unreadable
        and agent_mod._main_spec_episode_revision == 0
        and agent_mod._main_spec_skip_generation is None
        and not agent_mod._main_spec_warned
        and not memory_graph_service._GRAPHS
        and not history_listing_memo._memo
    )


def memory_fence_held() -> bool:
    """Whether a memory-preparation owner still holds the process-wide fence."""
    return memory_startup._active is not None


async def _drain_memory_fence() -> None:
    """Wait for the memory-preparation thread to release its fence.

    ``_shutdown()`` fences new work and cancels the awaiter, but the worker
    thread keeps running to the end of its current step and only then clears
    the module-level owner. Polled rather than joined: the orchestrator holds
    no handle on the thread, only on the ``to_thread`` awaiter it cancelled.
    A worker still holding the fence at the deadline fails the teardown by
    name -- it is still writing to a home the test is done with, and the next
    boot on this worker would be refused with "Another gateway is still
    preparing memory" -- rather than being left to surface as that refusal.
    """
    try:
        await async_wait_until(
            lambda: not memory_fence_held(),
            timeout=MEMORY_FENCE_DRAIN_SECS,
            interval=0.05,
        )
    except AssertionError as exc:
        raise RuntimeError(
            "the memory-preparation worker still held its fence "
            f"{MEMORY_FENCE_DRAIN_SECS}s after shutdown; it may still be writing "
            "to the discarded home"
        ) from exc


#: Hidden-chat refreshes inside ``refresh_hiding_apps`` right now, so teardown can
#: wait for one that has left the queue but not yet published.
_hiding_refreshes_running = 0
_hiding_refreshes_lock = threading.Lock()
_real_refresh_hiding_apps = hidden_sessions.refresh_hiding_apps


def _counted_hiding_refresh() -> None:
    """``refresh_hiding_apps``, counted while it runs; ``_boot`` installs it for the boot.

    The gateway calls the refresh through the module attribute
    (``slots_push.refresh_app_state``), so this sees every refresh a boot runs.
    """
    global _hiding_refreshes_running
    with _hiding_refreshes_lock:
        _hiding_refreshes_running += 1
    try:
        _real_refresh_hiding_apps()
    finally:
        with _hiding_refreshes_lock:
            _hiding_refreshes_running -= 1


async def _drain_hidden_chat_refresh() -> None:
    """Wait for every hidden-chat refresh the boot asked for to finish publishing.

    ``bind_serving_loop`` asks for one at startup and it runs on the loop's default
    executor, where nothing joins it. One still queued or running when the reset
    clears the published sets would write this home's apps back into the next boot.
    A queued refresh holds ``_refresh_queued`` until it is inside
    ``refresh_hiding_apps``, where ``_counted_hiding_refresh`` already counts it, so
    the two together leave no gap. A boot asks for one refresh per built-in app it
    registers, and they run one at a time. A refresh still pending at the deadline
    fails the teardown by name.
    """
    try:
        await async_wait_until(
            lambda: not hidden_sessions._refresh_queued and not _hiding_refreshes_running,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    except AssertionError as exc:
        raise RuntimeError(
            "the hidden-chat refresh the boot queued had not finished "
            f"{FALLBACK_TIMEOUT_SECS}s after shutdown"
        ) from exc


#: Memory graph build passes inside ``start_due_build`` right now, and whether
#: teardown has closed the door on new ones, so it can wait out a pass that got
#: past the repair loop's stop check before the reset forgets the graphs.
_graph_passes_running = 0
_graph_passes_closed = False
_graph_passes_lock = threading.Lock()
_real_start_due_build = memory_graph_service.start_due_build


def _counted_graph_build_pass(*args: Any, **kwargs: Any) -> bool:
    """``start_due_build``, counted while it runs; ``_boot`` installs it for the boot.

    The repair loop imports it from the module at each call, so this sees every
    pass a boot runs. Once teardown closes the door a pass does nothing, as the
    loop's own stop check would have made it do.
    """
    global _graph_passes_running
    with _graph_passes_lock:
        if _graph_passes_closed:
            return False
        _graph_passes_running += 1
    try:
        return _real_start_due_build(*args, **kwargs)
    finally:
        with _graph_passes_lock:
            _graph_passes_running -= 1


def _open_graph_build_passes() -> None:
    """Install the counted ``start_due_build`` for a boot, with the door open."""
    global _graph_passes_closed
    with _graph_passes_lock:
        _graph_passes_closed = False
    memory_graph_service.start_due_build = _counted_graph_build_pass


async def _drain_graph_build_passes() -> None:
    """Refuse new memory graph build passes and wait for the running ones to end.

    The repair loop runs each pass on a pooled ``mc-membg`` thread that the reap's
    cancel does not stop. A pass that got past the loop's stop check before the
    stop would put this home's store back into ``memory_graph_service._GRAPHS``
    after the reset forgot it, and could start a build child nothing ends.
    ``forget_graphs()`` in the reset then ends any child such a pass started. A
    pass still running at the deadline fails the teardown by name.
    """
    global _graph_passes_closed
    with _graph_passes_lock:
        _graph_passes_closed = True
    try:
        await async_wait_until(lambda: not _graph_passes_running, timeout=FALLBACK_TIMEOUT_SECS)
    except AssertionError as exc:
        raise RuntimeError(
            "a memory graph build pass had not finished " f"{FALLBACK_TIMEOUT_SECS}s after shutdown"
        ) from exc
    finally:
        memory_graph_service.start_due_build = _real_start_due_build


async def _drain_mcp_probes() -> None:
    """Shut the MCP probe pool down and join its threads (docstring, item 3).

    The next boot's first probe creates a fresh pool.
    """
    with executors._lock:
        pool, executors._mcp_probe_pool = executors._mcp_probe_pool, None
    if pool is not None:
        await finished(
            asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True),
            "the MCP probe threads",
        )


#: The running boot's own default executor, so teardown can join its threads.
_boot_default_pool: EnqueueOnlyThreadPoolExecutor | None = None


def _install_default_pool() -> EnqueueOnlyThreadPoolExecutor:
    """Give the running loop a fresh default executor, the kind the gateway runs on."""
    pool = EnqueueOnlyThreadPoolExecutor(max_workers=None, thread_name_prefix="mc-default")
    asyncio.get_running_loop().set_default_executor(pool)
    return pool


async def _drain_default_pool() -> None:
    """Join the boot's ``asyncio.to_thread`` calls (docstring, item 3).

    The reap cancels the tasks awaiting them, not the threads. The loop gets a fresh
    executor first: the join runs on it, and so does whatever the test does next.
    A call still running at the deadline fails the teardown by name.
    """
    global _boot_default_pool
    pool, _boot_default_pool = _boot_default_pool, None
    if pool is None:
        return
    _install_default_pool()
    await finished(
        asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True),
        "the boot's default executor threads",
    )


def _live_tasks() -> set["asyncio.Task[Any]"]:
    return {t for t in asyncio.all_tasks() if not t.done()}


async def _reap_boot_tasks(tasks_before: frozenset["asyncio.Task[Any]"]) -> None:
    """Cancel every task the boot added and ``_shutdown()`` left running.

    Production relies on ``os._exit`` to end the gateway's background loops, so
    ``_shutdown()`` cancels only what it owns. Here the process lives on, and a
    loop still polling a discarded home is residue by definition (docstring,
    item 4). A survivor that ignores cancellation for ``TASK_REAP_SECS`` fails
    the boot's teardown by name -- silence would only move the failure.
    """
    current = asyncio.current_task()
    leftover = [t for t in _live_tasks() - tasks_before if t is not current]
    if not leftover:
        return
    for task in leftover:
        task.cancel()
    _done, pending = await asyncio.wait(leftover, timeout=TASK_REAP_SECS)
    if pending:
        names = sorted(f"{t.get_name()} ({t.get_coro()!r})" for t in pending)
        raise RuntimeError(
            f"{len(pending)} task(s) the boot started did not end within "
            f"{TASK_REAP_SECS}s of cancellation: {names}"
        )


async def _teardown_boot(
    orchestrator: Any,
    run_task: "asyncio.Task[None]",
    tasks_before: frozenset["asyncio.Task[Any]"],
) -> None:
    """Let ``run()`` shut the gateway down its own way, then clean up the process.

    ``shutdown_event`` is set the way a SIGTERM would set it; ``run()`` then
    runs ``_shutdown_and_exit`` -- the real sequence, not a copy -- until its
    ``os._exit``, which :func:`intercepted_os_exit` (held by ``booted_gateway``
    for the whole boot) turns into :class:`HarnessExit`. A ``run()`` that does
    not reach its exit within ``SHUTDOWN_PATH_SECS`` (a boot wedged before it
    can observe the event), or that already ended on its own without passing
    through ``_shutdown_and_exit``, gets ``_shutdown()`` awaited directly, and
    the error that ended it is what the test sees.

    Every step runs whatever the earlier ones did: the reap and the reset are
    the residue guarantees, and a failure in one must not skip the other. The
    first error is re-raised once everything has run.
    """
    failure: BaseException | None = None
    shutdown_owed = False
    if not run_task.done():
        shutdown_event.set()
        try:
            await asyncio.wait_for(asyncio.shield(run_task), timeout=SHUTDOWN_PATH_SECS)
        except HarnessExit:
            pass
        except asyncio.TimeoutError:
            failure = RuntimeError(
                f"run() did not reach its exit within {SHUTDOWN_PATH_SECS}s of "
                "shutdown_event; cancelled instead"
            )
            run_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception, HarnessExit):
                await run_task
            shutdown_owed = True
        except (asyncio.CancelledError, Exception) as exc:
            failure = exc
    if run_task.done() and not run_task.cancelled():
        exit_error = run_task.exception()
        if exit_error is None or not isinstance(exit_error, HarnessExit):
            # run() ended on its own -- returned, or died on an exception -- so
            # it never reached _shutdown_and_exit and its _shutdown() never ran.
            # The dashboard, the task-store writer thread and its SQLite
            # connection are still up; shut them down here, and keep the error
            # that ended run() as the one the test sees.
            shutdown_owed = True
            if exit_error is not None:
                failure = failure or exit_error
    if shutdown_owed:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(orchestrator._shutdown(), timeout=30)
    runner = getattr(orchestrator, "_dashboard_runner", None)
    if runner is not None:
        with contextlib.suppress(Exception):
            await finished(runner.cleanup(), "the dashboard runner's cleanup", timeout=15)
    try:
        await _drain_memory_fence()
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    try:
        await _reap_boot_tasks(tasks_before)
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    try:
        await _drain_mcp_probes()
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    try:
        await _drain_hidden_chat_refresh()
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    try:
        await _drain_graph_build_passes()
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    try:
        await _drain_default_pool()
    except BaseException as exc:  # noqa: BLE001 -- re-raised below, after the reset
        failure = failure or exc
    hidden_sessions.refresh_hiding_apps = _real_refresh_hiding_apps
    _reset_home_bound_globals()
    if failure is not None:
        raise failure


async def _boot(home: Path, *, boot_secs: float) -> IntegrationGateway:
    """Boot one gateway on ``home`` and return a handle once it serves HTTP.

    The orchestrator flags are the offline boot (``no_crons=True``,
    ``test_mode=True``; see the module docstring, "What this boot does NOT run").

    Every exceptional exit -- the deadline, a ``run()`` that died, a
    cancellation from outside -- reaps the boot before the error propagates
    (module docstring, "One process, many homes").
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard.token_auth import MAX_SESSION_TTL_SECS, generate_token
    from kiro_crew.slack.gateway import GatewayOrchestrator

    shutdown_event.clear()
    _reset_home_bound_globals()
    hidden_sessions.refresh_hiding_apps = _counted_hiding_refresh
    _open_graph_build_passes()
    global _boot_default_pool
    _boot_default_pool = _install_default_pool()
    tasks_before = frozenset(_live_tasks())

    cfg = KiroCrewConfig.load()
    orchestrator = GatewayOrchestrator(
        cfg,
        no_crons=True,
        no_open=True,
        port_override="auto",
        approval_mode="reads",
        test_mode=True,
    )
    run_task = asyncio.create_task(orchestrator.run(), name="integration-gateway-run")

    client = ClientSession()

    async def _serving_http() -> bool:
        if run_task.done():
            exc = run_task.exception() if not run_task.cancelled() else None
            raise RuntimeError(f"gateway run() ended during boot: {exc!r}")
        port = getattr(orchestrator, "_dashboard_port", 0)
        if not (port and orchestrator.dashboard_state is not None):
            return False
        try:
            async with client.get(
                f"http://127.0.0.1:{port}/api/health", timeout=ClientTimeout(total=2)
            ) as resp:
                return resp.status < 500
        except Exception:
            return False

    try:
        try:
            await async_wait_until(_serving_http, timeout=boot_secs, interval=0.05)
        except AssertionError as exc:
            raise RuntimeError(f"gateway did not serve HTTP within {boot_secs}s") from exc
    except BaseException:
        await client.close()
        await _teardown_boot(orchestrator, run_task, tasks_before)
        raise

    handle = IntegrationGateway(
        home=home,
        orchestrator=orchestrator,
        port=int(orchestrator._dashboard_port),
        token=generate_token(
            orchestrator._owner_id or "local-startup", ttl_seconds=MAX_SESSION_TTL_SECS
        ),
        _run_task=run_task,
        _client=client,
        _boot_secs=boot_secs,
        _tasks_before=tasks_before,
    )
    if handle.app is not None:
        _record_registered_routes(handle.app)
    try:
        async with client.get(
            f"{handle.base_url}/api/status",
            params={"token": handle.token},
            timeout=ClientTimeout(total=10),
        ) as resp:
            set_cookie = resp.headers.get("Set-Cookie", "")
            if resp.status != 200 or not set_cookie.startswith("mc_token_"):
                raise RuntimeError(
                    f"boot token did not mint a session cookie: {resp.status} {set_cookie[:60]!r}"
                )
            handle._cookie = set_cookie.split(";", 1)[0]
            # Every boot exercises this route; count it like any other request.
            handle._note_hit("GET", "/api/status")
    except BaseException:
        await client.close()
        await _teardown_boot(orchestrator, run_task, tasks_before)
        raise
    return handle


@asynccontextmanager
async def booted_gateway(
    home: Path, *, boot_secs: float = DEFAULT_BOOT_TIMEOUT_SECS
) -> AsyncIterator[IntegrationGateway]:
    """The real gateway, booted in-process on ``home``, for one ``async with``.

    Every boot is a fresh boot, on purpose: the bugs this layer chases are
    state bugs, and a shared boot would let one test's residue explain
    another's failure. Boot cost (~2s here) is the price of that isolation.
    """
    loop = asyncio.get_running_loop()
    # Snapshot BEFORE the boot installs the gateway's own handlers, raises the
    # fd limit and writes its bound-address variables; restore the snapshot
    # after -- a restart() in between must not make the gateway's own state
    # the thing we "restore" to.
    snapshot = _ProcessSnapshot.take(loop)

    def _put_back() -> None:
        snapshot.restore(loop)
        shutdown_event.clear()

    # Both held for the WHOLE boot, not just the teardown: a run() that exits on
    # its own during the test body (a fatal config it refuses to serve, an early
    # owner stop) reaches os._exit then, and must raise instead of ending pytest;
    # and the watchdog's hard timer is armed by the boot and re-armed by every
    # heartbeat, so it must find no-ops from the first arm to the last.
    with intercepted_os_exit(), hard_exit_timer_disabled():
        try:
            handle = await _boot(home, boot_secs=boot_secs)
        except BaseException:
            _put_back()
            raise
        try:
            yield handle
        finally:
            # Nested: a teardown that raises (a task refusing cancellation, a
            # fence that never drops) is a test failure, and the process
            # snapshot is put back regardless -- otherwise the next boot's
            # snapshot would record this gateway's handlers as the baseline and
            # the drift would be permanent for the worker.
            try:
                await handle.shutdown()
            finally:
                _put_back()


#: Home-override variables production reads that neither the agent auth table
#: nor the import sources declare: the OpenClaw adapter's config, workspace and
#: profile selectors (``onboarding_sources/openclaw.py``) and mise's data,
#: config and state roots (``env.mise_data_dir``; a gateway child inherits all
#: three from ``env_mise._pin_mise_dirs``).
_UNDECLARED_HOME_OVERRIDES = (
    "OPENCLAW_CONFIG_PATH",
    "OPENCLAW_WORKSPACE_DIR",
    "OPENCLAW_PROFILE",
    "MISE_DATA_DIR",
    "MISE_CONFIG_DIR",
    "MISE_STATE_DIR",
)


def isolate_user_home(monkeypatch: pytest.MonkeyPatch, user_home: Path) -> None:
    """Point an in-process boot's view of the developer's home at ``user_home``.

    What it covers, and nothing more:

    * ``HOME`` and ``USERPROFILE`` (plus ``HOMEDRIVE``/``HOMEPATH`` on Windows),
      ``APPDATA``/``LOCALAPPDATA`` and ``XDG_DATA_HOME``/``XDG_CACHE_HOME``/
      ``XDG_STATE_HOME`` are set under ``user_home`` on every OS.
    * Every home-override variable production declares is dropped: the agent
      auth table's (``host_auth.home_override_env_vars()``), each builtin import
      source's, and :data:`_UNDECLARED_HOME_OVERRIDES`. ``XDG_CONFIG_HOME`` is
      kept: the rootdir conftest already points it at its own per-session (one
      per xdist worker) tmp dir.
    * ``PATH``, when one is inherited, leads with this interpreter's own
      directory (an empty one stays empty). ``HOME`` and
      ``PATH`` are a pair: a version-manager shim first on an inherited
      ``PATH`` finds no tool state under the new home, and the fake backend's
      ``#!/usr/bin/env python3`` would reach it.
    * The usage reader, which takes kiro-cli's bearer token for the credit pill,
      is stubbed to find no candidate (``kiro_usage_api._candidate_tokens``).
      The store paths it reads were bound at import from the real home and are
      a security anchor, so the reader is stubbed and the anchor left alone.

    The other bindings production takes from the home at import time and writes
    through are the rootdir conftest's ``_SHARED_KIRO_PATHS`` pin, per test.
    """
    pinned = {
        "HOME": user_home,
        "USERPROFILE": user_home,
        "APPDATA": user_home / "AppData" / "Roaming",
        "LOCALAPPDATA": user_home / "AppData" / "Local",
        "XDG_DATA_HOME": user_home / ".local" / "share",
        "XDG_CACHE_HOME": user_home / ".cache",
        "XDG_STATE_HOME": user_home / ".local" / "state",
    }
    for key, value in pinned.items():
        monkeypatch.setenv(key, str(value))
    if os.name == "nt":
        monkeypatch.setenv("HOMEDRIVE", user_home.drive)
        monkeypatch.setenv("HOMEPATH", str(user_home)[len(user_home.drive) :])
    overrides = {
        *host_auth.home_override_env_vars(),
        *(key for source in onboarding_sources._core_sources() for key in source.env_vars),
        *_UNDECLARED_HOME_OVERRIDES,
    }
    for key in sorted(overrides - set(pinned) - {"XDG_CONFIG_HOME"}):
        monkeypatch.delenv(key, raising=False)
    inherited_path = os.environ.get("PATH", "")
    if inherited_path:
        monkeypatch.setenv(
            "PATH", os.pathsep.join([os.path.dirname(sys.executable), inherited_path])
        )
    monkeypatch.setattr(kiro_usage_api, "_candidate_tokens", lambda: [])


#: AWS identity the environment can select or carry inline, besides the
#: credential pointers ``acp.client.CREDENTIAL_POINTER_ENV_VARS`` declares.
_AWS_IDENTITY_ENV = (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_ROLE_ARN",
)


def isolate_credentials(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Keep the credentials the environment carries out of an in-process boot.

    * Channel credentials (``CREDENTIAL_KEYS``) are dropped: the orchestrator
      would open their transports (module docstring, "The boot reaches no real
      channel").
    * AWS: the cloud routes shell the real ``aws`` CLI, so a sweep that reaches
      ``/api/cloud/preflight`` on a developer machine would exercise their
      account. The CLI's two files point at paths that do not exist under
      *home*; every other credential pointer
      ``acp.client.CREDENTIAL_POINTER_ENV_VARS`` declares (the web-identity
      token file, the container credential endpoint and its bearer) is
      dropped, with the profile selectors, inline keys and ``AWS_ROLE_ARN``
      (:data:`_AWS_IDENTITY_ENV`). Every ``aws`` call then fails to resolve
      credentials before it reaches the network.
    * GitHub: the ``GH_``/``GITHUB_`` names ``github_runner.GH_ENV_PASSTHROUGH``
      forwards to ``gh`` (its tokens, host and ``GH_CONFIG_DIR``) are dropped.
      ``gh``'s default login directory sits under ``XDG_CONFIG_HOME``, which
      the rootdir conftest moves.
    """
    for key in CREDENTIAL_KEYS:
        monkeypatch.delenv(key, raising=False)
    aws_files = {
        "AWS_CONFIG_FILE": home / "no-aws" / "config",
        "AWS_SHARED_CREDENTIALS_FILE": home / "no-aws" / "credentials",
    }
    github = {key for key in github_runner.GH_ENV_PASSTHROUGH if key.startswith(("GH_", "GITHUB_"))}
    dropped = {*acp_client.CREDENTIAL_POINTER_ENV_VARS, *_AWS_IDENTITY_ENV, *github}
    for key in sorted(dropped - set(aws_files)):
        monkeypatch.delenv(key, raising=False)
    for key, path in aws_files.items():
        monkeypatch.setenv(key, str(path))


@pytest.fixture
def integration_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unpinned_agent_spec_home: Any
) -> Iterator[Path]:
    """A fresh, isolated ``KIROCREW_HOME`` with the fake model wired in.

    Modelled on ``kiro_crew.testing.harness.spawn_feature_gateway``'s
    environment, so a test that passes here and fails in E2E mostly differs in
    the process boundary. This boot runs in the test process, though, so it also
    keeps out what that subprocess gateway inherits from its caller: the
    developer's home (``isolate_user_home``), channel credentials and the AWS
    profile.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    # The developer's own home stays out of the boot too (``isolate_user_home``
    # lists what that covers): the gateway runs in this process, so without it
    # the onboarding import scan walks their foreign agents' homes and the
    # credit pill reads kiro-cli's credential store.
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    isolate_user_home(monkeypatch, user_home)
    # Isolate the agent-spec home too: boot rewrites managed MCP specs under
    # ``kiro_agents_dir()``, which must never be the operator's ``~/.kiro/agents``.
    monkeypatch.setenv("KIRO_HOME", str(home / "kiro"))
    # ``unpinned_agent_spec_home`` (rootdir conftest) is requested above: the
    # rootdir pins the WRITE side of the agent-spec seam (the ``KIRO_AGENTS_DIR``
    # hooks) to its own per-test directory while the READ side
    # (``config.paths.kiro_agents_dir``) follows ``KIRO_HOME``, so under the pin
    # the boot writes ``kirocrew.json`` where no request will read it. That
    # fixture releases the pin; with ``KIRO_HOME`` set above, both sides resolve
    # to ``<home>/kiro/agents`` -- the private target the shared-home write guard
    # exempts -- so its "read-only use" caveat (writes would reach the operator's
    # live agents) does not apply here.
    monkeypatch.setenv("KIROCREW_KIRO_BIN", str(fake_acp_backend.__file__))
    # Every KAS spawn runs Kiro Crew's own engine, never ``KIROCREW_KIRO_BIN``:
    # point it at the fake engine root so no chat downloads or runs the real one.
    for name, value in fake_kas_engine_env(tmp_path / "kas-engine").items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    # Unsandboxed consent, for THIS disposable home only, written as the operator
    # would write it. The agent binary is the fake above -- a stdlib echo stub --
    # so OS isolation guards nothing this layer asserts, and the CI container
    # refuses ``unshare(CLONE_NEWUSER)`` at the runtime policy level, which no
    # sysctl can lift. Without it every spawn (a chat turn, ``--list-models``,
    # the sandboxed ``aws configure list-profiles``) fails with a sandbox
    # refusal instead of running the stub. The E2E suite grants the same
    # consent for the same reason; a sandboxed spawn doing real work stays
    # proven by the ``e2e-private-namespace`` and ``e2e-boot-matrix`` lanes.
    # A test that pins more config merges into this file rather than replacing
    # it, or the consent goes with it.
    (home / "config.local.json").write_text(
        json.dumps({"agent": {"sandbox_allow_unsandboxed_exec": True}}), encoding="utf-8"
    )
    # Strict on-loop persistence, set HERE rather than in the CI job's env: the
    # rootdir conftest deletes this name before every test body, so a job-level
    # value never reaches the boot. Set per test it makes an on-loop store write
    # raise instead of warn, the same discipline the other gateway-booting jobs
    # enforce.
    monkeypatch.setenv("KIROCREW_STRICT_ON_LOOP_PERSIST", "1")
    # The memory index is on by default; a boot here must not pip-install usearch
    # into the interpreter running the tests.
    monkeypatch.setenv("KIROCREW_SKIP_MEMORY_INDEX_INSTALL", "1")
    # The adoption pin table is this test's own (``harness_environment`` sets the
    # same name for a subprocess gateway): absent, so empty, unless the test
    # writes a fixture pin to ``tmp_path / "adoption-pins.json"``. Read once per
    # process, so the cache is cleared on the way in and on the way out.
    monkeypatch.setenv(HARNESS_PINS_ENV, str(tmp_path / "adoption-pins.json"))
    load_adoption_pins.cache_clear()
    # Nor any credential the environment carries (``isolate_credentials``).
    isolate_credentials(monkeypatch, home)
    yield home
    load_adoption_pins.cache_clear()


@pytest.fixture
def gateway_boot(integration_home: Path) -> GatewayBoot:
    """``async with gateway_boot() as gw:`` -- a fresh boot on this test's home."""
    return lambda: booted_gateway(integration_home)
