"""Per-test resets of the kiro-cli and KAS state the gateway keeps for the process.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each guard as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import importlib

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_host_unservable_backends(_floor_monkeypatch):
    """Give every test its own copy of the host's KAS-floor verdicts.

    The gateway's KAS floor records what it learned about this host's kiro-cli as
    process state: ``mark_backend_unservable`` drops KAS, and
    ``confirm_kiro_cli_offers_kas`` moves a Kiro CLI pick onto KAS. A test that
    drives the floor would otherwise leave either verdict to every later test in
    the worker. Rebound per test, so a verdict made in one test is gone in the next.
    """
    from kiro_crew.agent_sdk import backends

    _floor_monkeypatch.setattr(backends, "_selectable", set(backends._selectable))
    _floor_monkeypatch.setattr(backends, "_host_unservable", dict(backends._host_unservable))
    _floor_monkeypatch.setattr(backends, "_kiro_cli_offers_kas", False)
    # ``raising=False``: a tree with the production change reverted (prove.py) has no
    # such flag, and the guard must not turn every test there into a setup error.
    _floor_monkeypatch.setattr(backends, "_kiro_cli_kas_started", False, raising=False)
    _floor_monkeypatch.setattr(backends, "_kiro_cli_kas_probed", False)
    # The gateway floor asks again about an unknown Kiro CLI pick after minutes; a
    # test that drives the floor opts into those asks with delays of its own.
    from kiro_crew.agent_sdk import kas_floor_wait

    _floor_monkeypatch.setattr(
        kas_floor_wait, "KIRO_PICK_VERDICT_RETRY_SECS", ()  # flake-ok: no ask, no wait
    )
    # Background backend policies are process state an edition registers at boot, and
    # an ignored answer is logged once per change. Imported here, so a test that first
    # imports the module in its body still starts and ends empty; a tree with the
    # production change reverted (prove.py) has no such module.
    try:
        background_backend = importlib.import_module("kiro_crew.background_backend")
    except ImportError:
        background_backend = None
    if background_backend is not None:
        _floor_monkeypatch.setattr(background_backend, "_POLICIES", {})
        _floor_monkeypatch.setattr(background_backend, "_last_logged", "")


@per_test_guard
def _no_kiro_signin_hold(_floor_monkeypatch):
    """Start every test with the warm pool's signed-out hold released.

    A pool start that fails on ``AcpAuthRequired`` records the hold as process
    state, so it would otherwise keep a later test's pool from filling.
    """
    from kiro_crew.acp import kiro_signin_hold

    _floor_monkeypatch.setattr(kiro_signin_hold, "_HELD", {})


@per_test_guard
def _relay_unless_a_test_opens_the_kas_route(_floor_monkeypatch):
    """Start every test with KAS's automatic bundle switch closed and no install state.

    A KAS spawn takes Crew's own engine automatically when kiro-cli's relay cannot
    run on the host (``acp/kas_route.py``), and the gateway then installs the engine
    from the network. Whether that happens depends on the runner's own kiro-cli and
    its sign-in store, so it is pinned closed here: a test that spawns KAS gets the
    relay or the configured route, as it states them. The tests of the switch open
    it with their own ``monkeypatch``. The last spawn's route and the installer's
    state are process slots, rebound per test so one test's spawn is not the next
    one's.
    """
    from kiro_crew.acp import kas_build_default, kas_engine_install, kas_route

    _floor_monkeypatch.setattr(kas_route, "automatic_switch_allowed", lambda pin="": False)
    _floor_monkeypatch.setattr(kas_build_default, "_FIRST_SWITCH_FAILED_AT", 0.0)
    _floor_monkeypatch.setattr(kas_build_default, "_ENGINE_RAN", False)
    _floor_monkeypatch.setattr(kas_route, "_PREVIEW_BUNDLE_FAILED", "")
    _floor_monkeypatch.setattr(kas_route, "_PREVIEW_BUNDLE_FAILED_AT", 0.0)
    _floor_monkeypatch.setattr(kas_route, "_PREVIEW_SKIP_LOGGED", "")
    _floor_monkeypatch.setattr(kas_route, "_LAST_SPAWN_ROUTE", None)
    _floor_monkeypatch.setattr(
        kas_engine_install,
        "_STATE",
        {"running": False, "done": 0, "total": 0, "error": ""},
    )


@per_test_guard
def _registry_governance_reachability_unknown(_floor_monkeypatch):
    """Answer "governance may reach this sign-in" unless a test says otherwise.

    The real answer reads the runner's kiro-cli store and runs ``kiro-cli
    whoami``, so registry-mode tests would depend on who is signed in on the host.
    "May reach" keeps the registry marker on every managed server, which is what
    a registry-mode spec carried before the control-plane exception. The tests of
    that exception and of the probe set their own answer with ``monkeypatch``.
    """
    from kiro_crew import kiro_cli

    _floor_monkeypatch.setattr(kiro_cli, "registry_governance_known_unreachable", lambda: False)
    _floor_monkeypatch.setattr(kiro_cli, "_governance_unreachable_cache", None)
    _floor_monkeypatch.setattr(kiro_cli, "_governance_warm_running", False)


@per_test_guard
def _tool_deferral_state_starts_empty(_floor_monkeypatch):
    """Start every test with no tools-list refusal on record and no PATH probe answer.

    Both are process slots that decide whether a kiro-cli spawn defers Kiro Crew's
    own MCP servers: a refusal one test feeds the error classifier would keep
    every later test's spawn on the full list, and the probe would run the
    runner's own kiro-cli inside the sandbox on a thread. The boot hook that
    warms the probe starts that thread from any test that boots a gateway, and it
    would outlive the test, so it is off here too. The tests of each put their
    own answer in with ``monkeypatch``.
    """
    from kiro_crew import kiro_cli, kiro_cli_path_probe

    _floor_monkeypatch.setattr(kiro_cli, "_tools_list_refused_at", None)
    _floor_monkeypatch.setattr(kiro_cli_path_probe, "_versions", {})
    _floor_monkeypatch.setattr(kiro_cli_path_probe, "_in_flight", set())
    _floor_monkeypatch.setattr(kiro_cli_path_probe, "_sandboxed_version", lambda _binary: None)
    _floor_monkeypatch.setattr(kiro_cli_path_probe, "warm", lambda: None)
