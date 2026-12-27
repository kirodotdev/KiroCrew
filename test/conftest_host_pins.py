"""Pins that keep the host's own state out of a test: its user manager and linger record,
keyring, telemetry destination, config content check, Windows ACLs and harness mask,
admission service, CPU reading, extra skill roots and timezone.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module, never
collected. The guards run in the order of their names (``conftest_guards``), not of this file.
"""

from __future__ import annotations

import sys

import pytest
from conftest_guards import per_test_guard

from kiro_crew import platform_compat

#: Test modules that cover the user-manager and linger helpers themselves; each stubs
#: every host call it reaches (``subprocess``, the cgroup, the unit file) on its own.
_REAL_USER_MANAGER_HELPER_MODULES = frozenset(
    {"test_acp_user_manager_exit", "test_service_linger_keep"}
)


@per_test_guard
def _no_real_linger_or_user_manager_calls(request, _floor_monkeypatch):
    """Keep every test away from the host's ``loginctl enable-linger`` and user manager.

    A test that boots the gateway outside test mode schedules
    ``linger_keep.catch_up_once``, which runs ``loginctl enable-linger`` when the test
    process sits inside an installed ``kirocrew.service`` (a crew whose agent runs this
    suite); a start that dies at scope admission asks ``systemctl --user`` for the
    manager's state. Here the catch-up does nothing and the manager reads as running.
    The helpers' own test modules (``_REAL_USER_MANAGER_HELPER_MODULES``) keep them.
    """
    module = getattr(request, "module", None)
    if module is not None and (
        module.__name__.rpartition(".")[2] in _REAL_USER_MANAGER_HELPER_MODULES
    ):
        return
    from kiro_crew.acp import user_manager_exit
    from kiro_crew.service import linger_keep

    _floor_monkeypatch.setattr(linger_keep, "catch_up_once", lambda: linger_keep.NOT_APPLICABLE)
    _floor_monkeypatch.setattr(user_manager_exit, "manager_state", lambda: "running")


@per_test_guard
def _linger_record_in_the_test_data_home(_floor_monkeypatch):
    """Keep the service linger record out of the developer's own home, for every test.

    ``service.linger_keep.record_path`` reads the account's home from the password
    database, not ``HOME``, so the data-home pin does not move it; any test that drives
    ``kirocrew service install`` as a non-root user would write it there. The tests of
    the record path itself set ``_home_for_tests`` back to ``None`` with their own
    ``monkeypatch``.
    """
    from kiro_crew.config.paths import config_dir
    from kiro_crew.service import linger_keep

    _floor_monkeypatch.setattr(linger_keep, "_home_for_tests", config_dir() / "account-home")


@per_test_guard
def _krb5_keyring_check_done(_floor_monkeypatch):
    """Mark the once-per-process KEYRING ccache check as already run, for every test.

    Every spawn a test drives reaches ``env.resolve_krb5_ccname``, which runs the
    check in ``env_krb5_keyring``. Left armed, the first one on a worker would read
    the HOST's krb5 config, log a WARNING into whichever test is capturing, and flip
    the module flag for the rest of the run, so the outcome would depend on the host
    and on test order. Tests of the check
    itself re-arm it through their own ``monkeypatch``.
    """
    from kiro_crew import env_krb5_keyring

    _floor_monkeypatch.setattr(env_krb5_keyring, "_KRB5_KEYRING_CHECKED", True)


@per_test_guard
def _no_kiro_telemetry_destination(_floor_monkeypatch):
    """Keep the built-in Kiro telemetry destination out of every test.

    The public provider returns it next to the configured entries, and it posts to
    a real endpoint. Off here, so a test that builds a live recorder never reaches
    the network and every existing destination count stays what it was. The tests
    of the destination turn it back on with their own ``monkeypatch``.
    """
    from kiro_crew.metrics import kiro_export

    _floor_monkeypatch.setattr(kiro_export, "_suppressed_for_tests", True)
    _floor_monkeypatch.setattr(kiro_export, "_last_build_kept", False)


@per_test_guard
def _config_content_check_off_unless_a_test_turns_it_on(_floor_monkeypatch):
    """Turn the config content check off for tests that do not ask for it.

    The real answer is "on" on a Linux runner with user namespaces and "off" elsewhere,
    so whether every
    config read serves the endorsed copy would differ between a Linux and a macOS or
    Windows run. The provenance tests force the check on with
    ``monkeypatch.setattr(lp, "enforcement_active", ...)``. The cached host answer is
    pre-set too, so a gateway boot's ``prime_host_verdict`` never runs a real namespace
    probe; a test that wants the probe sets ``lp._host_verdict`` back to ``None``.
    """
    from kiro_crew.config import loosening_provenance

    _floor_monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    _floor_monkeypatch.setattr(loosening_provenance, "_host_verdict", False)


@pytest.fixture(autouse=True)
def _windows_restrict_to_owner_stub(request, _floor_monkeypatch):
    """On Windows, no-op the secret lockdown for hermetic tests.

    Many tests stub ``subprocess.run`` (or strip PATH) for hermeticity, or
    monkeypatch the SID resolver; ``restrict_to_owner``'s DELIBERATE fail-loud
    OSError then cascades into hundreds of unrelated
    tests. The real Windows implementation keeps direct coverage in
    test_platform_compat / test_spawn_audit (exempted here) and the
    POSIX chmod path keeps full coverage on the Linux matrix. Product
    call sites that bound the symbol by value (tips.py) are unaffected
    by this module-attr patch -- acceptable: they surface as at most a
    handful of failures, handled individually.

    ``restrict_dir_to_owner`` is stubbed alongside it and must stay that
    way: it is the directory twin that ``make_owner_only_dir`` routes
    through, so stubbing only the file helper would leave every test that
    creates an owner-only directory writing a real DACL.

    Note the lockdown does not spawn anything -- it applies the DACL through
    ``advapi32`` in-process -- so the subprocess-stub collision this fixture was
    built for is mostly gone. The stub is kept because a hermetic test that
    patches the SID resolver or the writer seam can still trip the fail-loud
    OSError, and narrowing it is a change to hundreds of tests' blast radius
    rather than part of the DACL swap.
    """
    if not platform_compat.IS_WINDOWS or request.module.__name__ in (
        "test_platform_compat",
        # The topic siblings of test_platform_compat: every test of that family runs
        # against the real lockdown, whichever file holds it.
        "test_platform_compat_filesystem",
        "test_platform_compat_kill_reap",
        "test_platform_compat_listening_ports",
        "test_platform_compat_owner_only",
        "test_platform_compat_pinned_tools",
        "test_platform_compat_process_identity",
        "test_platform_compat_process_tree",
        "test_platform_compat_resources",
        "test_platform_compat_trusted_bins",
        "test_platform_compat_windows_tree",
        # Exempted for the same reason as test_platform_compat: these modules own
        # the direct Windows-branch coverage for the owner-only lockdown, so a
        # stub would make their assertions vacuous. They were passing on Linux
        # (where the fixture is inert) and silently asserting nothing on Windows.
        "test_platform_compat_coverage_filesystem",
        "test_config_rmw_preserves_settings",
        "test_sel_log_lockdown",
        "test_spawn_audit",
    ):
        yield
        return
    _floor_monkeypatch.setattr(platform_compat, "restrict_to_owner", lambda p: None)
    _floor_monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lambda p: None)
    yield


@pytest.fixture(autouse=True)
def _windows_harness_mask_absent(request, _floor_monkeypatch):
    """On Windows, start every test on a host the Windows harness mask says nothing about.

    The enforced-harness floor tests pin "no sandbox backend" and expect a refusal.
    On a Windows runner the harness mask (``kiro_crew.sandbox_windows``) would answer
    for the real machine and admit three of those harnesses, so their verdict would
    depend on the runner. ``test_sandbox_windows_mask`` owns the mask's coverage and
    sets the verdict itself. Inert off Windows, where the verdict is ``None`` already.
    """
    if platform_compat.IS_WINDOWS and request.module.__name__ != "test_sandbox_windows_mask":
        from kiro_crew import sandbox_windows

        _floor_monkeypatch.setattr(sandbox_windows, "mask_refusal", lambda mode: None)
    yield


@per_test_guard
def _no_inherited_admission_service(_floor_monkeypatch):
    """Start every test without a Shared Crew admission service another test built.

    ``admission_gate`` keeps the gateway's service process-wide. A chat send a
    test drives builds one, and a later test in the same worker would then run
    every turn through it, config re-reads included. Rebound only when the
    module is already imported; the inherited value is restored at teardown.
    """
    gate = sys.modules.get("kiro_crew.shared_crew.admission_gate")
    if gate is not None:
        _floor_monkeypatch.setattr(gate, "_SERVICE", None)
        _floor_monkeypatch.setattr(gate, "_SERVICE_LOOP", None)
        _floor_monkeypatch.setattr(gate, "_SERVICE_LOCK", gate.LoopBoundLock())
    yield


@per_test_guard
def _no_host_cpu_reading(_floor_monkeypatch):
    """Give every test a host with no CPU signal (``resource_status_cpu``).

    The CPU level reads the host's own load average and CPU pressure, so on a busy
    machine or CI runner every probe would raise a ``[RESOURCES]`` line and a test
    asserting none would pass or fail with the host's load. Here the inputs read as
    absent (level ``unknown``), and the last level and the top-tree cache start
    empty. A test about the CPU level patches ``read_cpu_inputs`` itself.
    """
    from kiro_crew import resource_status_cpu, resource_status_cpu_top

    _floor_monkeypatch.setattr(resource_status_cpu, "read_cpu_inputs", lambda _cpus: (None, None))
    # Each module-level cache by name: the last level, the scan baseline and its result.
    _floor_monkeypatch.setattr(resource_status_cpu, "_last_level", resource_status_cpu.CPU_UNKNOWN)
    _floor_monkeypatch.setattr(resource_status_cpu_top, "_baseline", None)
    _floor_monkeypatch.setattr(resource_status_cpu_top, "_top", ())
    _floor_monkeypatch.setattr(resource_status_cpu_top, "_top_at", None)
    yield


@per_test_guard
def _isolate_aim_skills_dir(_floor_monkeypatch):
    """Prevent SkillsLoader from discovering edition-contributed skill roots.

    SkillsLoader takes extra skill roots from the CPP seam
    ``McpToolingProvider.extra_skills()`` (public Default ``[]``). Pin the Default to
    ``[]`` so a developer with a
    composed companion (or leftover roots) can't inflate session context beyond
    _MAX_CONTEXT_CHARS and cause silent truncation / non-deterministic xdist
    failures.

    Does NOT request ``tmp_path``: this fixture only patches a method, and being
    autouse it made every one of the suite's ~26k tests allocate a temp directory it
    never touched -- the single largest fixed cost in the suite's setup path.
    """
    from kiro_crew.platform.defaults import DefaultMcpToolingProvider

    _floor_monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: [])


@per_test_guard
def _undetected_host_timezone():
    """Give every test a host zone that was never detected (``kiro_crew.host_timezone``).

    An unset cron or config zone follows the host's zone, which is the zone of
    whichever machine runs the suite. Undetected, it resolves to UTC on every
    machine, as an unset zone did before ``local`` existed. A test about the
    host zone publishes one (``publish_host_timezone``) or detects it
    (``detect_host_timezone``, which this does not touch).
    """
    from kiro_crew import host_timezone

    host_timezone.reset_host_timezone()
    host_timezone.freeze_host_timezone("")
    yield
    host_timezone.reset_host_timezone()
