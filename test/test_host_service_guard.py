"""The host-mutation floor guards itself.

Two jobs:

* **Behaviour** — prove the root ``conftest.py`` fixtures are actually armed, that
  they catch the argv shapes this codebase really produces, and that they do NOT
  interfere with an ordinary spawn. A guard nobody exercises is a guard that
  silently stops working after a refactor.
* **Ratchet** — pin the guarded set against the service managers production
  actually shells out to, so a NEW host-mutating call site in ``src/`` cannot land
  outside the guard's coverage. Same shape as ``test_spawn_preexec_guard.py``'s
  ``_ALLOWED``.
"""

from __future__ import annotations

import ast
import asyncio
import functools
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

import conftest_floor_tmp
import pytest
import source_corpus
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.testing.wait import default_timeout

# One xdist worker for the whole module: every test here derives from ONE module-cached
# scan of src/ (rglob + ast.parse, ~30s). Under `--dist loadgroup` an unmarked module is
# spread across workers and each worker re-pays that scan -- measured at 5 workers x 40-75s
# per full run for this file alone. Grouping keeps the cache single-copy per run.
pytestmark = pytest.mark.xdist_group(name="tree_scan_test_host_service_guard")
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_ROOT_CONFTEST = _REPO_ROOT / "conftest.py"
_SRC = _REPO_ROOT / "src" / "kiro_crew"


def _load_root_conftest():
    """Import the rootdir conftest under its own module name.

    pytest already loads it as a plugin, but reaching it through the plugin
    manager depends on the name pytest happened to register. Loading it by path
    is deterministic, and the fixtures it defines are inert in this namespace
    (a ``@pytest.fixture`` decorator only marks a function; nothing collects
    them from here).
    """
    spec = importlib.util.spec_from_file_location("_kirocrew_root_conftest", _ROOT_CONFTEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_root = _load_root_conftest()

#: Every program that could plausibly control a host service, across the init
#: systems this product might ever run under. Deliberately WIDER than what the
#: guard acts on, so that adding e.g. an ``initctl`` call site to production fails
#: the ratchet below until someone decides guard-or-exclude.
#:
#: Generic words are excluded on purpose. ``"service"`` as a bare literal is
#: almost always a dict key or a log message, and ``"systemd"`` / ``"launchd"`` in
#: this codebase are manager LABELS (``gateway_service.py`` ``kind = "launchd"``,
#: ``service/common.py`` ``LAUNCHD = "launchd"``), never ``argv[0]``.
_SERVICE_TOOL_VOCABULARY = frozenset(
    {
        "systemctl",
        "systemd-run",
        "launchctl",
        "apparmor_parser",
        "sudo",
        "pkexec",
        "doas",
        "initctl",
        "telinit",
        "rc-service",
        "update-rc.d",
        "chkconfig",
        "svcadm",
        "rcctl",
        "sc.exe",
    }
)

#: Tools present in ``src/`` that the guard intentionally lets through, with the
#: reason. Reviewed as part of this test rather than buried in a comment.
_DELIBERATELY_UNGUARDED = {
    # sandbox wraps nearly EVERY subprocess in `systemd-run --user --scope
    # --slice=kirocrew-agents.slice -p MemoryMax=...` to apply cgroup limits.
    # Refusing it refuses an ordinary `git config` spawn. Its one service-control
    # use passes `systemctl restart` as the wrapped command, caught on the inner
    # token instead -- pinned by test_wrapped_service_restart_is_refused below.
    "systemd-run": "cgroup scope wrapper, not a service-control verb",
    # A privilege prefix, not an action. `sudo systemctl restart` is caught on
    # `systemctl`; `sudo` alone says nothing about whether state changes.
    "sudo": "privilege prefix; the wrapped command carries the action",
    # The BSD-family equivalent of `sudo`, and excluded for the identical reason.
    # Its only appearance in src/ is as a KEY in the auto-improvement app's
    # `_COMMAND_WRAPPERS` table (`spine/agent_runner_gate.py`), which exists to STRIP
    # privilege/wrapper prefixes so the shell denylist inspects the real command
    # behind them — a detector of `doas`, not a spawn of it. `doas systemctl
    # restart` is still caught on the inner `systemctl` token.
    "doas": "privilege prefix; the wrapped command carries the action",
    # The polkit equivalent, and excluded for the identical reason. Its only
    # appearance in src/ is as a MEMBER of `name_grant._DISPATCHERS`, the table
    # that refuses to vouch for a program which runs another program named in
    # its arguments -- a detector of `pkexec`, not a spawn of it. `pkexec
    # systemctl restart` is still caught on the inner `systemctl` token.
    "pkexec": "privilege prefix; the wrapped command carries the action",
}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """ids() of string-literal nodes that are docstrings, so prose is skipped."""
    out: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            if isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


@functools.lru_cache(maxsize=1)
def _service_tools_referenced_in_src() -> dict[str, tuple[str, ...]]:
    """Map each vocabulary program name -> where ``src/`` names it as a literal.

    Whitespace-bearing literals are skipped: a rendered unit file or a sentence
    mentioning ``systemctl --user`` is documentation or file content, not an argv
    token. An argv token never contains a space, so this keeps prose out without
    needing to model every call shape -- the codebase spawns through several
    wrappers (``_run_cmd``, ``_systemctl``, ``sandboxed_spawn_argv``), so a scan
    anchored on stdlib call sites alone would miss most of them.

    No single literal narrows this gate (any vocabulary word could appear
    without any other), so it walks the whole tree via
    ``source_corpus.parsed_candidates()`` -- one shared read of the source text
    and one parse per module, instead of this file re-reading and re-parsing
    ``src/`` on its own. The RESULT (file:line strings) is tiny and safe to
    keep memoized for the rest of this module; the corpus's own ~160 MB text
    cache is what ``test/conftest.py``'s module-scoped
    ``_release_source_corpus_after_module`` drops at teardown.
    """
    found: dict[str, list[str]] = {}
    with source_corpus.untraced():
        for path, _text, tree in source_corpus.parsed_candidates():
            if "_vendor" in path.parts:
                continue
            skip = _docstring_nodes(tree)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                    continue
                if id(node) in skip:
                    continue
                token = node.value
                if not token or any(c.isspace() for c in token):
                    continue
                name = pathlib.PurePath(token.replace("\\", "/")).name
                if name in _SERVICE_TOOL_VOCABULARY:
                    site = f"{path.relative_to(_REPO_ROOT)}:{node.lineno}"
                    found.setdefault(name, []).append(site)
    # Frozen on the way out: the result is cached and shared by every caller.
    return {name: tuple(sites) for name, sites in found.items()}


class TestRatchet:
    def test_every_service_tool_in_src_is_guarded_or_explicitly_excluded(self) -> None:
        """A new service-control tool in production must be a conscious decision.

        Without this, someone adding an ``initctl`` or ``pkexec`` call site would
        land a spawn the floor does not recognise, and the next such regression would look
        exactly like the first one.
        """
        accounted = (
            _root._SERVICE_MANAGERS
            | _root._ALWAYS_REFUSED
            | frozenset(_DELIBERATELY_UNGUARDED)
        )
        unaccounted = {
            name: sites
            for name, sites in _service_tools_referenced_in_src().items()
            if name not in accounted
        }
        assert not unaccounted, (
            "src/ names service-control tools the host-mutation guard neither "
            "covers nor explicitly excludes. Either add each to _SERVICE_MANAGERS "
            "(with its mutating verbs in _MUTATING_VERBS) / _ALWAYS_REFUSED in "
            "test/conftest_floor_services.py, or add it to _DELIBERATELY_UNGUARDED here with a "
            f"reason:\n{unaccounted}"
        )

    def test_exclusions_are_still_real(self) -> None:
        """Drop an exclusion once production stops using the tool.

        Keeps ``_DELIBERATELY_UNGUARDED`` from accumulating stale entries that
        quietly widen the hole for a tool nobody calls any more.
        """
        referenced = _service_tools_referenced_in_src()
        stale = [name for name in _DELIBERATELY_UNGUARDED if name not in referenced]
        assert not stale, f"src/ no longer uses these, so stop excluding them: {stale}"

    def test_scan_actually_finds_something(self) -> None:
        """Guards the ratchet against silently scanning nothing.

        If ``_SRC`` moved or the AST walk broke, the assertions above would pass
        vacuously on an empty result. Production is known to invoke systemctl and
        launchctl, so an empty scan means the detector is broken, not that the
        codebase got clean.
        """
        referenced = _service_tools_referenced_in_src()
        assert "systemctl" in referenced
        assert "launchctl" in referenced

    #: The only modules allowed to drive a real service manager: the opt-in
    #: end-to-end suites. Pinned as an exact set so an addition is a reviewed
    #: change to this file, not a silent widening.
    EXPECTED_ALLOWLIST = frozenset(
        {
            "e2e.scenarios.test_cron_fire",
            "e2e.scenarios.test_service_install_dry_run",
            "e2e.scenarios.test_settings_save",
            "e2e.scenarios.test_subagent_spawn",
            "e2e.scenarios.test_wheel_install",
            "test_pod_windows_boot",
        }
    )

    def test_exec_allowlist_names_only_the_opt_in_e2e_suites(self) -> None:
        """Adding a real-service test needs review, and every entry must exist."""
        assert _root._HOST_SERVICE_EXEC_ALLOWED_MODULES == self.EXPECTED_ALLOWLIST
        test_dir = pathlib.Path(__file__).resolve().parent
        for name in self.EXPECTED_ALLOWLIST:
            path = test_dir.joinpath(*name.split(".")).with_suffix(".py")
            assert path.exists(), f"allowlisted module has no file: {path}"

    def test_every_allowlisted_suite_is_opt_in(self) -> None:
        """A listed module skips itself unless its operator variable is set."""
        test_dir = pathlib.Path(__file__).resolve().parent
        scenarios_conftest = (test_dir / "e2e" / "scenarios" / "conftest.py").read_text(
            encoding="utf-8"
        )
        assert "KIROCREW_E2E_SCENARIOS" in scenarios_conftest
        canary = (test_dir / "test_pod_windows_boot.py").read_text(encoding="utf-8")
        assert 'os.environ.get("KIROCREW_E2E_POD_WINDOWS") != "1"' in canary

    def test_live_target_reexecs_through_the_guarded_funnel(self) -> None:
        """The guard traps ``execve`` only; pin that this is still the funnel used.

        ``maybe_reexec`` replacing the pytest process with a real gateway is the
        thing worth blocking, and it is reachable only through ``os.execve``.
        ``os.execv`` is left unguarded so the exec shim's own contract stays
        testable. If ``live_target`` ever switches funnel, that reasoning breaks
        silently and the re-exec becomes unguarded -- so fail here instead.
        """
        source = (_SRC / "service" / "live_target.py").read_text(encoding="utf-8")
        used = set()
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr.startswith("exec"):
                used.add(func.attr)
        assert used, "no os.exec* call found in live_target.py -- has it moved?"
        assert used <= {"execve"}, (
            "live_target now execs through a funnel the root conftest does not trap: "
            f"{sorted(used)}. Either guard it there, or update this test's reasoning."
        )


class TestRefusalReason:
    """``_refusal_reason`` decides what counts as host service mutation."""

    def test_a_mutating_verb_is_refused(self) -> None:
        assert _root._refusal_reason(["systemctl", "--user", "restart", "x"])

    def test_daemon_reload_is_refused(self) -> None:
        assert _root._refusal_reason(["systemctl", "--user", "daemon-reload"])

    def test_an_absolute_path_is_matched(self) -> None:
        """``gateway_cutover.host_tools.run_tool`` rewrites argv[0] to a trusted absolute path."""
        assert _root._refusal_reason(["/usr/bin/systemctl", "--user", "stop", "x"])

    def test_a_read_only_query_is_allowed(self) -> None:
        """The verb matters, not just the binary.

        Tests legitimately run these through the sandbox to inspect the
        environment they are running in, and they change nothing.
        """
        assert _root._refusal_reason(["systemctl", "--user", "show", "x", "--value"]) is None
        assert _root._refusal_reason(["systemctl", "--user", "cat", "x"]) is None
        assert _root._refusal_reason(["systemctl", "is-active", "x"]) is None
        assert _root._refusal_reason(["launchctl", "list"]) is None

    def test_a_cgroup_scope_wrapper_is_allowed(self) -> None:
        """The regression that keying on binaries alone caused.

        ``sandbox`` wraps nearly every spawn in ``systemd-run --scope`` for cgroup
        limits, so a binary-keyed guard refused an ordinary ``git config``. This is
        the exact argv shape that failed 27 tests before the guard learned verbs.
        """
        argv = [
            "/usr/bin/systemd-run", "--user", "--scope", "-q",
            "--slice=kirocrew-agents.slice", "-p", "MemoryMax=82386M",
            "--", "/usr/bin/git", "config", "branch.main.remote",
        ]
        assert _root._refusal_reason(argv) is None

    def test_wrapped_service_restart_is_refused(self) -> None:
        """...but the real cutover, wrapped the same way, must still be caught.

        ``SystemdBackend.restart_detached`` invokes through ``systemd-run``, so the
        dangerous verb is nested two wrappers deep. This is the pair that makes
        the exclusion of ``systemd-run`` safe.
        """
        argv = [
            "/usr/bin/systemd-run", "--user", "--scope", "-q",
            "--", "/usr/bin/systemctl", "--user", "restart", "kirocrew-gateway.service",
        ]
        assert _root._refusal_reason(argv)

    def test_sudo_wrapped_mutation_is_refused(self) -> None:
        assert _root._refusal_reason(["sudo", "systemctl", "stop", "kirocrew.service"])

    def test_sudo_alone_is_allowed(self) -> None:
        """A privilege prefix is not an action."""
        assert _root._refusal_reason(["sudo", "cat", "/etc/hosts"]) is None

    def test_apparmor_parser_is_always_refused(self) -> None:
        """No read-only mode worth allowing: any invocation rewrites policy."""
        assert _root._refusal_reason(["apparmor_parser", "-r", "/etc/apparmor.d/x"])

    def test_a_shell_string_is_matched(self) -> None:
        assert _root._refusal_reason("systemctl --user daemon-reload", shell=True)

    def test_a_lookalike_token_is_ignored(self) -> None:
        """A flag or message that merely CONTAINS a name is not a spawn."""
        assert _root._refusal_reason(["git", "log", "--grep=systemctl"]) is None
        assert _root._refusal_reason(["echo", "restart the service"]) is None

    def test_a_unit_filename_is_ignored(self) -> None:
        assert _root._refusal_reason(["cat", "kirocrew-gateway.service"]) is None

    def test_a_verb_before_the_manager_is_ignored(self) -> None:
        """Only the tail is scanned, so a wrapper's own flags cannot be the action."""
        assert _root._refusal_reason(["restart-helper", "--", "systemctl", "show", "x"]) is None

    def test_the_pod_cli_mutating_verbs_are_refused(self) -> None:
        """A child ``kirocrew pod up`` reaches a service manager one process away."""
        assert _root._refusal_reason(["python", "-m", "kiro_crew", "pod", "up", "wt", "--json"])
        assert _root._refusal_reason(["/x/.venv/bin/kirocrew", "pod", "down", "wt"])
        assert _root._refusal_reason(["C:\\v\\Scripts\\kirocrew.exe", "pod", "install"])
        assert _root._refusal_reason(["kirocrew", "pod", "prune", "--all"])

    def test_the_pod_cli_read_only_verbs_are_allowed(self) -> None:
        assert _root._refusal_reason(["kirocrew", "pod", "ls", "--json"]) is None
        assert _root._refusal_reason(["python", "-m", "kiro_crew", "pod", "status", "wt"]) is None
        assert _root._refusal_reason(["kirocrew", "pod", "api", "wt", "GET", "health"]) is None

    def test_pod_as_an_argument_to_another_program_is_ignored(self) -> None:
        assert _root._refusal_reason(["git", "pod", "up"]) is None
        assert _root._refusal_reason(["python", "-m", "other", "pod", "up"]) is None

    def test_schtasks_mutating_switches_are_refused(self) -> None:
        """Task Scheduler is a service manager too; its verbs are `/Create`-style."""
        assert _root._refusal_reason(["schtasks", "/Create", "/F", "/TN", "x", "/TR", "y"])
        assert _root._refusal_reason(["C:\\Windows\\System32\\schtasks.exe", "/Run", "/TN", "x"])
        assert _root._refusal_reason(["schtasks", "/delete", "/TN", "x", "/F"])

    def test_schtasks_query_is_allowed(self) -> None:
        assert _root._refusal_reason(["schtasks", "/Query", "/TN", "x"]) is None

    def test_an_ordinary_spawn_is_allowed(self) -> None:
        assert _root._refusal_reason(["git", "status", "--porcelain"]) is None

    def test_an_unrecognised_argv_shape_is_tolerated(self) -> None:
        """Positive matches only -- an exotic argv can never fail a random test."""
        assert _root._refusal_reason(None) is None
        assert _root._refusal_reason(12345) is None
        assert _root._refusal_reason([None, 7]) is None

    def test_a_pathlike_is_matched(self) -> None:
        assert _root._refusal_reason([pathlib.Path("/bin/launchctl"), "unload", "x"])


class TestGuardIsArmed:
    """End-to-end: the autouse fixture is live during this very test.

    These do not patch anything -- they call the real stdlib APIs and rely on the
    root conftest's autouse fixture being in effect. That makes them a mutation
    test of the fixture itself: disarm it and every assertion here fails.
    """

    def test_sync_spawn_is_refused(self) -> None:
        with pytest.raises(AssertionError, match="mutates host service state"):
            subprocess.run(["systemctl", "--user", "restart", "x"], capture_output=True)

    def test_popen_is_refused(self) -> None:
        with pytest.raises(AssertionError, match="mutates host service state"):
            subprocess.Popen(["/usr/bin/launchctl", "unload", "x"])

    def test_check_output_is_refused(self) -> None:
        """``check_output`` never touches ``subprocess.run``; it funnels via Popen."""
        with pytest.raises(AssertionError, match="mutates host service state"):
            subprocess.check_output(["systemctl", "--user", "daemon-reload"])

    def test_async_spawn_is_refused(self) -> None:
        async def go():
            await asyncio.create_subprocess_exec(
                "/usr/bin/systemctl", "--user", "daemon-reload",
                stdout=asyncio.subprocess.PIPE,
            )

        with pytest.raises(AssertionError, match="mutates host service state"):
            asyncio.run(go())

    def test_async_shell_spawn_is_refused(self) -> None:
        async def go():
            await asyncio.create_subprocess_shell("systemctl --user restart x")

        with pytest.raises(AssertionError, match="mutates host service state"):
            asyncio.run(go())

    def test_os_execve_is_refused(self) -> None:
        """``live_target.maybe_reexec`` would replace the pytest process."""
        with pytest.raises(AssertionError, match="REPLACE the pytest process"):
            os.execve("/bin/true", ["/bin/true"], {})

    def test_os_execv_is_left_alone(self) -> None:
        """The exec shim's own 127-on-failure contract must still be testable.

        ``spawn/exec_shim`` uses ``execv`` deliberately (it passes its inherited
        env through untouched) and its real exec happens in a child process, so
        trapping ``execv`` in the pytest process protects nothing and breaks the
        shim's unit tests. A nonexistent path must still surface as ``OSError``,
        which is what the shim catches to return 127.
        """
        with pytest.raises(OSError):
            os.execv("/nonexistent/binary/for/this/test", ["x"])

    def test_an_ordinary_spawn_still_works(self) -> None:
        """Delegation is intact: the guard must not break git/npm/python spawns.

        Without this the whole fixture could be a blanket refusal and the suite
        above would still pass.
        """
        res = subprocess.run(
            [sys.executable, "-c", "print('ok')"], capture_output=True, text=True, encoding="utf-8"
        )
        assert res.returncode == 0
        assert res.stdout.strip() == "ok"

    def test_an_ordinary_async_spawn_still_works(self) -> None:
        async def go():
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "print('ok')", stdout=asyncio.subprocess.PIPE,
            )
            out, _ = await proc.communicate()
            return out

        assert asyncio.run(go()).strip() == b"ok"


class TestLaunchdRedirect:
    """The macOS half does not resolve through XDG, so it needs its own pins."""

    def _assert_under(self, value, root) -> None:
        """Assert *value* lives inside the session tmp root.

        Containment in the tmp root, NOT "outside ``Path.home()``": on Windows the
        pytest temp dir is ``C:\\Users\\<user>\\AppData\\Local\\Temp\\pytest-of-...``,
        which is legitimately *inside* the home directory, so an "outside home"
        assertion encodes a POSIX-only assumption. Asserting the redirect target
        directly is both platform-correct and a stronger claim.
        """
        resolved = pathlib.Path(value).resolve()
        root = pathlib.Path(root).resolve()
        assert root == resolved or root in resolved.parents, f"{resolved} is not under {root}"

    def test_every_macos_install_path_is_redirected(self, _xdg_config_root) -> None:
        from kiro_crew.service import macos

        for attr in ("PLIST_DIR", "PLIST_PATH", "LOG_DIR", "STDOUT_LOG", "STDERR_LOG",
                     "LIVE_PROGRAM"):
            self._assert_under(getattr(macos, attr), _xdg_config_root)

    def test_the_launcher_path_helper_is_redirected(self, _xdg_config_root) -> None:
        """``LaunchdBackend.live_program()`` calls the function, not the constant."""
        from kiro_crew.service.common import launchd_live_program

        self._assert_under(launchd_live_program(), _xdg_config_root)

    def test_install_writes_the_launcher_into_tmp_not_the_real_home(
        self, _xdg_config_root, monkeypatch
    ) -> None:
        """The exact leak raised in review: install() ignores the PLIST_* pins.

        ``macos.install()`` calls ``write_live_program(render_live_program(...))``
        with no path argument, so before this fixture existed the launcher landed on
        the real ``LIVE_PROGRAM`` even when a test had pinned every ``PLIST_*``
        constant. Subprocess is stubbed here because ``launchctl load`` is a
        mutating verb the execution guard would (correctly) refuse.
        """
        from service_helpers import pin_posix_installer_path

        from kiro_crew.service import macos

        pin_posix_installer_path(monkeypatch)
        with mock.patch.object(macos, "_launchctl", return_value=SimpleNamespace(
            returncode=0, stdout="", stderr=""
        )), mock.patch.object(macos, "kirocrew_bin", return_value="/usr/bin/true"), \
                mock.patch.object(macos, "_BOOTOUT_SETTLE_SECS", 0.0):
            macos.install()

        self._assert_under(macos.LIVE_PROGRAM, _xdg_config_root)
        assert macos.LIVE_PROGRAM.exists(), "install() should have written the tmp launcher"
        assert macos.PLIST_PATH.exists(), "install() should have written the tmp plist"


class TestXdgRedirect:
    def test_xdg_config_home_is_set_and_not_the_real_home(self) -> None:
        """The systemd drop-in path resolves from this variable."""
        xdg = os.environ.get("XDG_CONFIG_HOME")
        assert xdg, "XDG_CONFIG_HOME must be pinned so no test writes a real unit file"
        assert pathlib.Path(xdg).resolve() != (pathlib.Path.home() / ".config").resolve()

    def test_the_dropin_path_lands_outside_the_real_config_dir(self) -> None:
        """The exact call that caused the incident, now provably harmless.

        ``_dropin_path()`` is unstubbed here on purpose -- that is the whole point.
        A test that forgets to stub it must not be able to name the
        operator's real unit directory.
        """
        from kiro_crew.gateway_cutover import service as mod

        dropin = mod._dropin_path().resolve()
        real = (pathlib.Path.home() / ".config" / "systemd" / "user").resolve()
        assert real not in dropin.parents, f"{dropin} is inside the operator's real config dir"


class TestRepositoryRootResidueGuard:
    """The checkout is host state, and this is the only layer that guards it.

    A test writing into the repository is invisible to every other check: the test
    passes, CI is green, and the review bots see nothing, because the write happens
    in a grandchild process against an inherited CWD with no ``touch`` or ``open``
    in the test's own source. So what these pin is the guard's judgement, in both
    directions -- it must name a real artifact, and it must stay silent on anything
    the runner or git already owns, because a guard that cries wolf gets deleted
    and then protects nothing.
    """

    def test_it_reports_a_name_git_does_not_ignore(self) -> None:
        root = _load_root_conftest()

        assert root._not_ignored({"INJECTED"}) == ["INJECTED"]

    def test_it_stays_silent_on_names_git_ignores(self) -> None:
        """Toolchain scratch is declared ignorable, so it is not residue.

        Deferred to `git check-ignore` rather than a pattern list in the guard,
        which is what keeps the two from drifting apart.
        """
        root = _load_root_conftest()

        assert root._not_ignored({".pytest_cache"}) == []

    def test_an_ignored_name_round_trips_whatever_its_spelling(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Git's answer is matched against the name the root listing produced.

        In its line-oriented output git quotes a path that carries a byte outside
        printable ASCII (``core.quotePath``, on by default), so the printed spelling
        of an ignored name never equals the one ``iterdir`` returned and a correctly
        ignored artifact is reported as residue. The guard asks in NUL-delimited
        mode, where the name comes back byte for byte. The ASCII name goes through
        the same channel, and the unignored one proves the verdict still reads.
        """
        git = shutil.which("git")
        if git is None:
            pytest.skip("git is unavailable")
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(
            [git, "init", "-q", str(repo)], check=True, timeout=default_timeout(), cwd=str(repo)
        )
        (repo / ".gitignore").write_text("*.scratch\n", encoding="utf-8")
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_REPO_ROOT", repo)

        residue = root._not_ignored({"測試.scratch", "plain.scratch", "kept.txt"})

        assert residue == ["kept.txt"]

    def test_an_empty_set_needs_no_subprocess(self) -> None:
        root = _load_root_conftest()

        with mock.patch.object(
            root.subprocess, "run", side_effect=AssertionError("must not spawn")
        ):
            assert root._not_ignored(set()) == []

    @pytest.mark.parametrize(
        "boom",
        [OSError("no git"), subprocess.SubprocessError("broken")],
        ids=["git-missing", "spawn-failed"],
    )
    def test_it_reports_unclassifiable_when_git_cannot_be_run(self, boom: Exception) -> None:
        """``None`` is a third answer: git never looked, so neither verdict holds."""
        root = _load_root_conftest()

        with mock.patch.object(root.subprocess, "run", side_effect=boom):
            assert root._not_ignored({"INJECTED", ".pytest_cache"}) is None

    def test_a_fatal_git_exit_is_not_read_as_nothing_ignored(self) -> None:
        """The route the real cases take, and the one an exception test misses.

        MEASURED: `check-ignore` exits 1 with empty stdout when nothing is
        ignored, and 128 with empty stdout when it could not look at all -- a
        non-git export, or a checkout git refuses for dubious ownership. Reading
        128 as "nothing is ignored" would report every toolchain artifact as
        residue and fail the whole suite on such a host.
        """
        root = _load_root_conftest()
        fatal = subprocess.CompletedProcess(args=[], returncode=128, stdout=b"", stderr=b"fatal")

        with mock.patch.object(root.subprocess, "run", return_value=fatal):
            assert root._not_ignored({"INJECTED", ".pytest_cache"}) is None

    def test_nothing_ignored_is_distinguished_from_cannot_look(self) -> None:
        """Exit 1 with the same empty stdout means every name IS residue."""
        root = _load_root_conftest()
        none_ignored = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"")

        with mock.patch.object(root.subprocess, "run", return_value=none_ignored):
            assert root._not_ignored({"INJECTED"}) == ["INJECTED"]

    def test_an_unclassifiable_root_does_not_fail_the_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A guard that reds the suite on an unanswerable question gets deleted,
        and then it protects nothing."""
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {"INJECTED"})
        monkeypatch.setattr(root, "_not_ignored", lambda names: None)
        session = self._session_with_residue(root, pytest.ExitCode.OK)

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        assert session.exitstatus == pytest.ExitCode.OK

    def test_runner_scratch_is_exempt_regardless_of_what_git_says(self) -> None:
        """MEASURED: the same `.pytest_cache` at the same commit reports ignored on
        Linux and NOT ignored on the Windows runner. Leaning only on git therefore
        failed three Windows shards on which every test passed. pytest and coverage
        create these, so they are outside what this guard looks for."""
        root = _load_root_conftest()

        assert root._runner_owned(".pytest_cache") is True
        assert root._runner_owned(".coverage") is True
        assert root._runner_owned(".cache") is True
        # Coverage writes one file per process, so an exact-name list would miss them.
        assert root._runner_owned(".coverage.fv-az1234.4321.XmYqRt") is True

    def test_a_test_written_file_is_not_exempt(self) -> None:
        root = _load_root_conftest()

        assert root._runner_owned("INJECTED") is False
        assert root._runner_owned("scratch.txt") is False

    def test_runner_scratch_never_reaches_the_verdict(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The exemption is applied BEFORE git is consulted, so a host where git
        misclassifies the cache cannot fail the run over it. Asserted on the spawn
        rather than the helper: the helper short-circuits an empty set, and it is
        the subprocess that would carry the misclassification."""
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {".pytest_cache", ".coverage"})
        monkeypatch.setattr(
            root.subprocess, "run", lambda *a, **k: pytest.fail("git spawned for runner scratch")
        )
        session = self._session_with_residue(root, pytest.ExitCode.OK)

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        assert session.exitstatus == pytest.ExitCode.OK

    def test_a_real_artifact_still_fails_alongside_runner_scratch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Exempting the cache must not exempt what shipped next to it."""
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {".pytest_cache", "INJECTED"})
        seen: list[set[str]] = []
        monkeypatch.setattr(
            root, "_not_ignored", lambda names: seen.append(names) or sorted(names)
        )
        session = self._session_with_residue(root, pytest.ExitCode.OK)

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        assert seen == [{"INJECTED"}], "runner scratch must be filtered before git"
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED

    def test_only_the_controller_snapshots(self) -> None:
        """Every xdist worker shares this filesystem. Letting each one snapshot
        and report would turn one stray file into one failure per worker."""
        root = _load_root_conftest()
        worker = SimpleNamespace(config=SimpleNamespace(workerinput={}))
        before = root._ROOT_BASELINE

        with mock.patch.object(root.subprocess, "run", side_effect=AssertionError("git ran")):
            root.pytest_sessionstart(worker)

        assert root._ROOT_BASELINE is before

    def _session_with_residue(self, root, exitstatus: int):
        """A finished session whose run left one residue entry."""
        session = SimpleNamespace(
            config=SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda _n: None)),
            exitstatus=exitstatus,
        )
        return session

    @pytest.mark.parametrize(
        "exitstatus",
        [
            pytest.ExitCode.INTERRUPTED,
            pytest.ExitCode.INTERNAL_ERROR,
            pytest.ExitCode.USAGE_ERROR,
            pytest.ExitCode.NO_TESTS_COLLECTED,
        ],
        ids=["interrupted", "internal-error", "usage-error", "no-tests"],
    )
    def test_it_does_not_overwrite_a_more_specific_exit_status(
        self, monkeypatch: pytest.MonkeyPatch, exitstatus: pytest.ExitCode
    ) -> None:
        """INTERRUPTED and INTERNAL_ERROR say the run did not finish. Reporting
        TESTS_FAILED instead would tell a caller it completed and failed, which is
        a different fact, so a residue report must not launder one into the other.
        """
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {"INJECTED"})
        monkeypatch.setattr(root, "_not_ignored", lambda names: sorted(names))
        session = self._session_with_residue(root, exitstatus)

        root.pytest_sessionfinish(session, exitstatus)

        assert session.exitstatus == exitstatus

    def test_it_promotes_only_a_clean_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {"INJECTED"})
        monkeypatch.setattr(root, "_not_ignored", lambda names: sorted(names))
        session = self._session_with_residue(root, pytest.ExitCode.OK)

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED

    def test_a_clean_root_leaves_the_exit_status_alone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The guard must be inert on the overwhelmingly common path."""
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", {"src"})
        monkeypatch.setattr(root, "_root_entries", lambda: {"src"})
        session = self._session_with_residue(root, pytest.ExitCode.OK)

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        assert session.exitstatus == pytest.ExitCode.OK

    def test_a_residue_folder_is_shown_by_its_leaves_and_their_times(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A bare ``tmp`` names no writer; the leaf inside it names the test that made it."""
        root = _load_root_conftest()
        leaf = tmp_path / "tmp" / "pytest-of-ci" / "test_the_writer0" / "probe.pyc"
        leaf.parent.mkdir(parents=True)
        leaf.write_bytes(b"")
        os.utime(leaf, (1_700_000_000, 1_700_000_000))

        shown = os.path.join("tmp", "pytest-of-ci", "test_the_writer0", "probe.pyc")
        assert root._root_residue_leaves(tmp_path / "tmp") == [f"{shown}  2023-11-14T22:13:20Z"]

    def test_the_report_prints_each_entrys_leaves_under_its_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_ROOT_BASELINE", set())
        monkeypatch.setattr(root, "_root_entries", lambda: {"INJECTED"})
        monkeypatch.setattr(root, "_not_ignored", lambda names: sorted(names))
        monkeypatch.setattr(root, "_root_residue_leaves", lambda entry: [f"{entry.name}/leaf  T"])
        lines: list[str] = []
        reporter = SimpleNamespace(write_sep=lambda *_a, **_k: None, write_line=lines.append)
        session = SimpleNamespace(
            config=SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda _n: reporter)),
            exitstatus=pytest.ExitCode.OK,
        )

        root.pytest_sessionfinish(session, pytest.ExitCode.OK)

        named = lines.index("    INJECTED")
        assert lines[named + 1] == "        INJECTED/leaf  T", lines

    # ── below the root: what `git status` says about the whole checkout ──────

    def _git(self, repo: pathlib.Path, *argv: str) -> None:
        subprocess.run(
            ["git", *argv],
            check=True,
            capture_output=True,
            timeout=default_timeout(),
            cwd=str(repo),
        )

    def _committed_repo(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
        """A repository under *tmp_path* with ``README.md`` and ``src/a.txt`` committed."""
        if shutil.which("git") is None:
            pytest.skip("git is unavailable")
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "README.md").write_text("readme\n", encoding="utf-8")
        (repo / "src" / "a.txt").write_text("a\n", encoding="utf-8")
        self._git(repo, "init", "-q")
        self._git(repo, "add", "-A")
        self._git(
            repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c"
        )
        return repo

    def _started_on(self, repo: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
        """The root conftest aimed at *repo*, after a controller's session start."""
        root = _load_root_conftest()
        monkeypatch.setattr(root, "_REPO_ROOT", repo)
        root.pytest_sessionstart(SimpleNamespace(config=SimpleNamespace()))
        return root

    def _finished(self, root, exitstatus: pytest.ExitCode = pytest.ExitCode.OK):
        """Finish the session; the exit status it ends with and every line it reported."""
        lines: list[str] = []
        reporter = SimpleNamespace(
            write_sep=lambda _sep, title, **_k: lines.append(f"== {title}"),
            write_line=lines.append,
        )
        session = SimpleNamespace(
            config=SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda _n: reporter)),
            exitstatus=exitstatus,
        )
        root.pytest_sessionfinish(session, exitstatus)
        return session.exitstatus, lines

    @pytest.mark.parametrize(
        ("path", "content", "change"),
        [
            ("README.md", "changed\n", "modified"),
            ("src/a.txt", None, "deleted"),
            ("src/new.txt", "new\n", "a new file"),
        ],
        ids=["tracked-file-rewritten", "tracked-file-deleted", "new-file-in-an-existing-folder"],
    )
    def test_a_change_inside_the_checkout_fails_the_run_and_names_the_file(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
        content: str | None,
        change: str,
    ) -> None:
        """The root listing compares only the root's names, and none of these adds one.

        The rewritten README is the measured case: a code-channel test whose bind made no
        worktree joined ``README.md`` onto an empty path, the checkout's README went from
        244218 bytes to 8, and the guard said nothing. A developer saving a file while the
        suite runs looks the same from here, so the report names that cause as well.
        """
        repo = self._committed_repo(tmp_path, monkeypatch)
        root = self._started_on(repo, monkeypatch)
        target = repo / path
        if content is None:
            target.unlink()
        else:
            target.write_text(content, encoding="utf-8")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert "== repository checkout changed" in lines
        assert any(line.startswith(f"    {path}: {change}") for line in lines), lines
        assert any("while the suite ran" in line for line in lines), lines

    #: Git commands a test can run in the checkout that leave ``git status`` clean at both
    #: ends, and the start of the report line each must produce.
    _REPOSITORY_CHANGES = {
        "commit": "HEAD: branch main at ",
        "reset-to-an-earlier-commit": "HEAD: branch main at ",
        "branch-switch": "HEAD: branch main at ",
        "detach": "HEAD: branch main at ",
        "config-write": "git config user.signingkey: added",
        "hooks-folder-moved": "git config core.hookspath: added",
    }

    def _change_the_repository(self, repo: pathlib.Path, change: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        if change == "commit":
            (repo / "src" / "new.txt").write_text("new\n", encoding="utf-8")
            self._git(repo, "add", "-A")
            self._git(repo, *identity, "commit", "-qm", "a test's commit")
        elif change == "reset-to-an-earlier-commit":
            self._git(repo, "reset", "-q", "--hard", "HEAD~1")
        elif change == "branch-switch":
            self._git(repo, "checkout", "-q", "-b", "other")
        elif change == "detach":
            self._git(repo, "checkout", "-q", "--detach")
        elif change == "config-write":
            self._git(repo, "config", "user.signingkey", "test")
        else:
            self._git(repo, "config", "core.hooksPath", "nowhere")

    @pytest.mark.parametrize("change", sorted(_REPOSITORY_CHANGES))
    def test_git_run_in_the_checkout_fails_the_run_though_its_status_stays_the_same(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change: str
    ) -> None:
        """Each status compares the work tree with the HEAD of its own moment, so a test
        child that runs ``git add -A && git commit`` in the checkout leaves both clean, and
        so do a reset, a branch switch and a config write. HEAD, the branch and the
        repository's own config are read at both ends too. A moved hooks folder is named
        by its config line alone, not by every hook of both folders."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        self._git(repo, "checkout", "-q", "-B", "main")
        if change == "reset-to-an-earlier-commit":
            (repo / "src" / "second.txt").write_text("second\n", encoding="utf-8")
            self._git(repo, "add", "-A")
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            self._git(repo, *identity, "commit", "-qm", "second")
        root = self._started_on(repo, monkeypatch)
        self._change_the_repository(repo, change)
        expected = self._REPOSITORY_CHANGES[change]

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert "== repository checkout changed" in lines
        reported = [line.strip() for line in lines if line.startswith("    ")]
        assert any(line.startswith(expected) for line in reported), lines
        if change == "commit":
            assert any(line.endswith(" a test's commit") for line in reported), lines
        if change == "hooks-folder-moved":
            assert reported == ["git config core.hookspath: added"], lines

    @pytest.mark.parametrize(
        ("change", "named"),
        [("commit", "src/new.txt"), ("reset-to-an-earlier-commit", "src/second.txt")],
        ids=["commit", "reset-to-an-earlier-commit"],
    )
    def test_a_moved_head_names_the_files_that_differ_between_its_commits(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change: str, named: str
    ) -> None:
        """A commit or a hard reset leaves ``git status`` clean at both ends, so the HEAD
        line is the only place the report can name the checkout file the test changed."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        if change == "reset-to-an-earlier-commit":
            (repo / "src" / "second.txt").write_text("second\n", encoding="utf-8")
            self._git(repo, "add", "-A")
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            self._git(repo, *identity, "commit", "-qm", "second")
        root = self._started_on(repo, monkeypatch)
        self._change_the_repository(repo, change)

        status, lines = self._finished(root)

        reported = [line.strip() for line in lines if line.startswith("    ")]
        assert status == pytest.ExitCode.TESTS_FAILED, lines
        differ = reported.index("Files that differ between those two commits:")
        assert reported[differ + 1 :] == [named], lines

    #: Files under ``.git`` a test can write that change what the developer's next git
    #: command does, and how the report names each.
    _GIT_FOLDER_WRITES = {
        "hook": ("hooks/pre-commit", "a new file"),
        "info-exclude": ("info/exclude", "modified"),
        "info-attributes": ("info/attributes", "a new file"),
    }

    @pytest.mark.parametrize("written", sorted(_GIT_FOLDER_WRITES))
    def test_a_hook_or_exclude_written_into_the_checkouts_git_fails_the_run(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, written: str
    ) -> None:
        """A hook runs on the developer's next commit, an exclude hides a file from both
        status snapshots, and an attributes file changes how git reads every file's content;
        none is a path ``git status`` lists. The report joins the path with ``/`` on every
        platform, as git prints its own."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        name, change = self._GIT_FOLDER_WRITES[written]
        target = repo / ".git" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if written == "info-exclude":
            target.write_text("# the developer's own excludes\n", encoding="utf-8")
        root = self._started_on(repo, monkeypatch)
        if written == "hook":
            target.write_text("#!/bin/sh\n", encoding="utf-8")
        elif written == "info-attributes":
            target.write_text("* -text\n", encoding="utf-8")
        else:
            with target.open("a", encoding="utf-8") as exclude:
                exclude.write("src/hidden.txt\n")
            (repo / "src" / "hidden.txt").write_text("hidden\n", encoding="utf-8")

        status, lines = self._finished(root)

        reported = [line.strip() for line in lines if line.startswith("    ")]
        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert reported == [f".git/{name}: {change}"]

    @pytest.mark.skipif(sys.platform == "win32", reason="git reads the executable bit on POSIX")
    def test_a_hook_made_executable_fails_the_run(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``chmod +x`` on a sample hook keeps its size and mtime and makes git run it on
        the developer's next commit, so the fingerprint holds the mode too."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\n", encoding="utf-8")
        hook.chmod(0o644)
        root = self._started_on(repo, monkeypatch)
        hook.chmod(0o755)

        status, lines = self._finished(root)

        reported = [line.strip() for line in lines if line.startswith("    ")]
        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert reported == [".git/hooks/pre-commit: modified"]

    def test_a_removed_git_folder_fails_the_run_instead_of_skipping_the_check(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Git cannot answer at the end because the run took its repository away, which is
        a change to the checkout, not a question git could not answer."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        root = self._started_on(repo, monkeypatch)
        (repo / ".git").rename(tmp_path / "moved.git")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert "    .git: replaced or removed during the run" in lines

    @pytest.mark.parametrize("replacement", ["empty-folder", "new-repository"])
    def test_a_git_folder_replaced_by_another_fails_the_run(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, replacement: str
    ) -> None:
        """A ``.git`` moved away and replaced by another folder is still a folder, so the
        check compares which folder it is. Git cannot read an empty one, and reads a new
        repository's status as every file untracked; either way the replacement is named."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        root = self._started_on(repo, monkeypatch)
        (repo / ".git").rename(tmp_path / "moved.git")
        if replacement == "empty-folder":
            (repo / ".git").mkdir()
        else:
            self._git(repo, "init", "-q")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert "    .git: replaced or removed during the run" in lines

    @pytest.mark.parametrize(
        "change", ["config-unparseable", "head-file-deleted", "made-bare", "worktree-elsewhere"]
    )
    def test_git_that_answers_with_an_error_at_the_end_fails_the_run(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change: str
    ) -> None:
        """A config line git cannot parse, a deleted ``HEAD`` file, ``core.bare``, or
        ``core.worktree`` naming another folder leaves git answering at the end, with an
        error or for another work tree. That is the run's change to the repository, not a
        slow git, so the run fails and the report gives git's answer."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        root = self._started_on(repo, monkeypatch)
        if change == "config-unparseable":
            with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
                config.write("[core\n")
        elif change == "head-file-deleted":
            (repo / ".git" / "HEAD").unlink()
        elif change == "made-bare":
            self._git(repo, "config", "core.bare", "true")
        else:
            self._git(repo, "config", "core.worktree", str(elsewhere))

        status, lines = self._finished(root)

        reported = [line.strip() for line in lines if line.startswith("    ")]
        assert status == pytest.ExitCode.TESTS_FAILED, lines
        if change == "worktree-elsewhere":
            assert any(line.startswith("git: takes ") for line in reported), lines
            assert "git config core.worktree: added" in reported, lines
        else:
            assert any(
                line.startswith("git can no longer read the checkout: exit 128: ")
                for line in reported
            ), lines
        if change == "made-bare":
            assert "git config core.bare: changed" in reported, lines

    @pytest.mark.parametrize(
        "answer",
        [
            subprocess.TimeoutExpired("git", 30),
            subprocess.CompletedProcess(args=[], returncode=-9, stdout=b"", stderr=b""),
        ],
        ids=["timed-out", "killed"],
    )
    def test_what_other_worktrees_and_a_slow_git_change_is_no_checkout_change(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, answer: object
    ) -> None:
        """Every linked worktree shares the local config, and ``git worktree add -b`` or
        ``git push -u`` in another one writes its ``branch.<name>`` keys there while this run
        goes on; a tag or a stash entry is shared the same way. A git that times out or is
        killed at the end while ``.git`` is unchanged gave no answer, so it only skips the
        check."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        root = self._started_on(repo, monkeypatch)
        self._git(repo, "config", "branch.elsewhere.remote", "origin")
        self._git(repo, "tag", "elsewhere")

        assert self._finished(root) == (pytest.ExitCode.OK, [])

        root = self._started_on(repo, monkeypatch)

        def git(*_args, **_kwargs):
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(conftest_floor_tmp.subprocess, "run", side_effect=git):
            status, lines = self._finished(root)

        assert status == pytest.ExitCode.OK, lines
        assert any(line.startswith("repository checkout change check skipped") for line in lines)

    @pytest.mark.parametrize("rewritten", [False, True], ids=["left-alone", "rewritten"])
    def test_a_file_already_changed_at_the_start_counts_only_when_the_run_writes_it(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, rewritten: bool
    ) -> None:
        """A developer's own edit lists the same before and after, so git's code alone
        cannot see a test rewriting it: the size and mtime taken at the start do. The
        rewrite keeps the size, so the mtime is what tells it apart."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        edited = repo / "README.md"
        edited.write_text("my edit\n", encoding="utf-8")
        os.utime(edited, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        root = self._started_on(repo, monkeypatch)
        if rewritten:
            edited.write_text("written\n", encoding="utf-8")
            os.utime(edited, ns=(1_700_000_100_000_000_000, 1_700_000_100_000_000_000))

        status, lines = self._finished(root)

        if rewritten:
            assert status == pytest.ExitCode.TESTS_FAILED, lines
            assert any(line.startswith("    README.md: written during the run") for line in lines)
        else:
            assert status == pytest.ExitCode.OK, lines
            assert "== repository checkout changed" not in lines

    def test_a_new_root_entry_is_reported_once_by_the_root_check(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Git lists the files inside a new root folder too, and the root report already
        names that folder with its leaves."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        root = self._started_on(repo, monkeypatch)
        (repo / "INJECTED").mkdir()
        (repo / "INJECTED" / "leaf.txt").write_text("x\n", encoding="utf-8")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.TESTS_FAILED, lines
        assert "== repository root residue" in lines
        assert "== repository checkout changed" not in lines

    def test_runner_scratch_inside_the_checkout_is_not_a_change(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pytest rewrites its own cache during every run. Where git does not ignore it
        (the measured Windows case above), that rewrite must not fail the run."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        cache = repo / ".pytest_cache" / "v" / "cache" / "lastfailed"
        cache.parent.mkdir(parents=True)
        cache.write_text("{}\n", encoding="utf-8")
        root = self._started_on(repo, monkeypatch)
        cache.write_text('{"test_x": true}\n', encoding="utf-8")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.OK, lines
        assert "== repository checkout changed" not in lines

    @pytest.mark.parametrize(
        "exitstatus",
        [pytest.ExitCode.INTERRUPTED, pytest.ExitCode.INTERNAL_ERROR],
        ids=["interrupted", "internal-error"],
    )
    def test_a_change_keeps_a_more_specific_exit_status(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        exitstatus: pytest.ExitCode,
    ) -> None:
        repo = self._committed_repo(tmp_path, monkeypatch)
        root = self._started_on(repo, monkeypatch)
        (repo / "README.md").write_text("changed\n", encoding="utf-8")

        status, lines = self._finished(root, exitstatus)

        assert status == exitstatus
        assert "== repository checkout changed" in lines

    @pytest.mark.parametrize("above", ["nothing", "a-repository-past-the-ceiling"])
    def test_a_folder_git_cannot_read_skips_the_check_out_loud(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, above: str
    ) -> None:
        """Git exits 128 outside a checkout, and an unanswerable question must not red
        the run: both checks say they skipped.

        The ``GIT_CEILING_DIRECTORIES`` the session started with stays in git's environment,
        so git never climbs past it to a repository above, such as one that holds a host's
        temp root, which the floor fences the same way. Without it git answered for that
        repository, and the export's new ``README.md`` read as root residue.
        """
        if shutil.which("git") is None:
            pytest.skip("git is unavailable")
        monkeypatch.delenv("GIT_DIR", raising=False)
        parent = tmp_path
        if above == "a-repository-past-the-ceiling":
            parent = self._committed_repo(tmp_path, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(parent))
        export = parent / "export"
        export.mkdir()
        root = self._started_on(export, monkeypatch)
        (export / "README.md").write_text("changed\n", encoding="utf-8")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.OK, lines
        assert any(line.startswith("repository checkout change check skipped") for line in lines)
        assert any(line.startswith("repository-root residue check skipped") for line in lines)

    @pytest.mark.parametrize("layout", ["export-inside-a-repository", "folder-of-a-repository"])
    def test_a_root_that_is_not_gits_top_level_is_not_read_as_the_repository_around_it(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, layout: str
    ) -> None:
        """Asked from a source export inside another checkout, or from a folder of a larger
        repository (a vendored copy), git answers for the repository around it, with paths
        relative to that repository's top. An edit anywhere in it then read as a change to
        this checkout, so the check skips and says so."""
        outer = self._committed_repo(tmp_path, monkeypatch)
        inner = outer / ("src" if layout == "folder-of-a-repository" else "export")
        inner.mkdir(exist_ok=True)
        (inner / "kept.txt").write_text("kept\n", encoding="utf-8")
        if layout == "folder-of-a-repository":
            self._git(outer, "add", "-A")
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            self._git(outer, *identity, "commit", "-qm", "v")
        root = self._started_on(inner, monkeypatch)
        (outer / "README.md").write_text("edited in the outer repository\n", encoding="utf-8")

        status, lines = self._finished(root)

        assert status == pytest.ExitCode.OK, lines
        assert any(line.startswith("repository checkout change check skipped") for line in lines)
        assert "== repository checkout changed" not in lines

    @pytest.mark.parametrize("beside", [False, True], ids=["temp-files-only", "beside-them"])
    def test_the_runs_own_temp_files_inside_the_checkout_are_not_a_change(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, beside: bool
    ) -> None:
        """With the temp dir in a folder of the checkout, pytest's basetemp is still there
        when this check runs, because pytest removes it in a ``pytest_sessionfinish`` that
        runs later, and an earlier run's numbered folder may be cleaned away. That is the
        run's temp space, not the checkout; a file written beside it still counts."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        earlier = repo / "tmp" / "pytest-of-ci" / "pytest-4" / "old.txt"
        earlier.parent.mkdir(parents=True)
        earlier.write_text("an earlier run\n", encoding="utf-8")
        monkeypatch.setattr(tempfile, "tempdir", str(repo / "tmp"))
        root = self._started_on(repo, monkeypatch)
        earlier.unlink()
        session_dir = repo / "tmp" / "pytest-of-ci" / "pytest-5" / "git-global0"
        session_dir.mkdir(parents=True)
        (session_dir / "inherit.gitconfig").write_text("[include]\n", encoding="utf-8")
        if beside:
            (repo / "src" / "new.txt").write_text("new\n", encoding="utf-8")

        status, lines = self._finished(root)

        named = [line.split(":")[0].strip() for line in lines if line.startswith("    ")]
        if beside:
            assert (status, named) == (pytest.ExitCode.TESTS_FAILED, ["src/new.txt"]), lines
        else:
            assert (status, lines) == (pytest.ExitCode.OK, [])

    @pytest.mark.parametrize(
        "answer",
        [
            OSError("no git"),
            subprocess.SubprocessError("broken"),
            subprocess.CompletedProcess(args=[], returncode=128, stdout=b"", stderr=b"fatal"),
            subprocess.CompletedProcess(args=[], returncode=129, stdout=b"", stderr=b"usage"),
        ],
        ids=["git-missing", "spawn-failed", "not-a-checkout", "git-too-old"],
    )
    def test_git_that_cannot_answer_gives_no_status_rather_than_a_clean_one(
        self, answer: object
    ) -> None:
        """An exit 128 or 129 comes back with empty stdout, which would parse as a clean
        checkout, so the exit code is what says git never looked."""
        root = _load_root_conftest()

        def git(*_args, **_kwargs):
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(root.subprocess, "run", side_effect=git):
            assert conftest_floor_tmp._checkout_status(_REPO_ROOT, ("git", {})) is None

    def test_the_status_lists_one_path_per_record_byte_for_byte(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A staged rename lists as its two paths, a name keeps its spaces and non-ASCII
        bytes, and an ignored file is absent, so a path can be looked up on disk as given."""
        repo = self._committed_repo(tmp_path, monkeypatch)
        (repo / ".gitignore").write_bytes(b"*.log\n")
        self._git(repo, "mv", "README.md", "READ ME.md")
        added = repo / "src" / "測試.txt"
        added.write_bytes(b"x\n")
        (repo / "src" / "run.log").write_bytes(b"x\n")
        git = conftest_floor_tmp._checkout_git(os.environ)

        listed = conftest_floor_tmp._checkout_status(repo, git)

        assert listed is not None
        assert sorted(listed) == [".gitignore", "READ ME.md", "README.md", "src/測試.txt"]
        assert listed["README.md"] == ("D ", None)
        assert listed["READ ME.md"][0] == "A "
        on_disk = os.lstat(added)
        fingerprint = (on_disk.st_mode, on_disk.st_size, on_disk.st_mtime_ns)
        assert listed["src/測試.txt"] == ("??", fingerprint)

    def test_a_long_report_names_the_first_paths_and_counts_the_rest(
        self, tmp_path: pathlib.Path
    ) -> None:
        changes = [(f"src/f{n:02}.txt", "", "??") for n in range(23)]

        lines = conftest_floor_tmp._checkout_report(tmp_path, changes)

        assert lines[0] == f"23 paths in {tmp_path} changed during this run:"
        assert lines[1] == "    src/f00.txt: a new file"
        assert lines[20] == "    src/f19.txt: a new file"
        assert lines[21] == "    and 3 more"

    #: How the environment git reads can change between the guard's two snapshots, as
    #: (variables when the session starts, variables changed before it finishes); ``None``
    #: removes one. In the values, ``ignore`` lists ``src/notes.txt``, ``config`` is a git
    #: config whose ``core.excludesFile`` is that list, ``safe`` trusts every directory,
    #: ``home`` and ``xdg`` are where git finds a developer's own config and excludes
    #: unasked, and ``elsewhere`` is an empty folder.
    _ENVIRONMENT_CHANGES = {
        "global-config-swapped": (
            {"GIT_CONFIG_GLOBAL": "{config}"},
            {"GIT_CONFIG_GLOBAL": "{empty}"},
        ),
        "safe-directory-lost": (
            {"GIT_CONFIG_GLOBAL": "{safe}", "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"},
            {"GIT_CONFIG_GLOBAL": "{empty}"},
        ),
        "system-config-dropped": (
            {"GIT_CONFIG_NOSYSTEM": None, "GIT_CONFIG_SYSTEM": "{config}"},
            {"GIT_CONFIG_NOSYSTEM": "1"},
        ),
        "config-entries-added": (
            {"GIT_CONFIG_COUNT": None},
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "core.excludesFile",
                "GIT_CONFIG_VALUE_0": "{ignore}",
            },
        ),
        "config-parameters-removed": (
            {"GIT_CONFIG_PARAMETERS": "'core.excludesfile'='{ignore}'"},
            {"GIT_CONFIG_PARAMETERS": None},
        ),
        "home-moved": ({"GIT_CONFIG_GLOBAL": None, "HOME": "{home}"}, {"HOME": "{elsewhere}"}),
        "xdg-config-moved": (
            {"GIT_CONFIG_GLOBAL": None, "HOME": "{elsewhere}", "XDG_CONFIG_HOME": "{xdg}"},
            {"XDG_CONFIG_HOME": "{elsewhere}"},
        ),
        "index-file-removed": ({"GIT_INDEX_FILE": "{elsewhere}/index"}, {"GIT_INDEX_FILE": None}),
        "ceiling-set": ({}, {"GIT_CEILING_DIRECTORIES": "{parent}"}),
        "path-without-git": ({}, {"PATH": "{elsewhere}"}),
        "working-directory-moved": ({}, {}),
    }

    @staticmethod
    def _set_environment(
        monkeypatch: pytest.MonkeyPatch, changes: dict[str, str | None], paths: dict[str, str]
    ) -> None:
        """Apply *changes*, then put back the floor's maintenance-off config entries, which
        a case that rewrites ``GIT_CONFIG_COUNT`` drops."""
        for name, value in changes.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value.format(**paths))
        for name, value in git_maintenance_off_entries(os.environ).items():
            monkeypatch.setenv(name, value)

    @pytest.mark.parametrize("change", sorted(_ENVIRONMENT_CHANGES))
    def test_an_environment_change_between_the_snapshots_is_no_checkout_change(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change: str
    ) -> None:
        """Both snapshots ask the same git with the environment the session started with.

        The session-scoped ``_git_global_config`` swaps ``GIT_CONFIG_GLOBAL``, adds
        ``GIT_CONFIG_COUNT`` entries and removes ``GIT_CONFIG_PARAMETERS`` and the location
        variables, and is still in place at ``pytest_sessionfinish`` in a run an interrupt
        cuts short; a per-test floor moves ``XDG_CONFIG_HOME``, a test that drives these
        hooks itself changes the environment in between, and a test that sets ``os.environ``
        without ``monkeypatch`` leaves its change for the rest of the session. Each case
        hides the unchanged ``src/notes.txt`` from one snapshot only, or takes git's
        configuration or the program away at the end. Asked under the environment of each
        moment, git reported a change that never happened, or could not answer.
        """
        repo = self._committed_repo(tmp_path, monkeypatch)
        (repo / "src" / "notes.txt").write_text("the developer's notes\n", encoding="utf-8")
        for folder in ("elsewhere", "home", "xdg/git"):
            (tmp_path / folder).mkdir(parents=True)
        ignore = tmp_path / "ignore"
        ignore.write_text("src/notes.txt\n", encoding="utf-8")
        excludes = f"[core]\n\texcludesFile = {ignore.as_posix()}\n"
        (tmp_path / "config").write_text(excludes, encoding="utf-8")
        (tmp_path / "home" / ".gitconfig").write_text(excludes, encoding="utf-8")
        (tmp_path / "xdg" / "git" / "ignore").write_text("src/notes.txt\n", encoding="utf-8")
        (tmp_path / "safe").write_text("[safe]\n\tdirectory = *\n", encoding="utf-8")
        (tmp_path / "empty").write_text("", encoding="utf-8")
        names = ("parent", "elsewhere", "home", "xdg", "ignore", "config", "safe", "empty")
        paths = {name: (tmp_path / name).as_posix() for name in names}
        paths["parent"] = tmp_path.as_posix()
        at_start, before_finish = self._ENVIRONMENT_CHANGES[change]
        self._set_environment(monkeypatch, at_start, paths)
        root = self._started_on(repo, monkeypatch)
        self._set_environment(monkeypatch, before_finish, paths)
        if change == "working-directory-moved":
            monkeypatch.chdir(tmp_path / "elsewhere")

        status, lines = self._finished(root)

        assert (status, lines) == (pytest.ExitCode.OK, [])

    def test_the_root_check_judges_ignored_by_the_environment_the_session_started_with(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A new root folder the developer's own excludes cover is left out of the report.

        Asked with a configuration that changed before the end (``_git_global_config``'s,
        still in place in a run an interrupt cuts short, or an ``os.environ`` change a test
        left), git called it residue. The status check leaves a new root folder's files to
        this check, so the two must agree on what is ignored or a folder one of them ignores
        is never named.
        """
        repo = self._committed_repo(tmp_path, monkeypatch)
        ignore = tmp_path / "ignore"
        ignore.write_text(".direnv/\n", encoding="utf-8")
        own = tmp_path / "own.gitconfig"
        own.write_text(f"[core]\n\texcludesFile = {ignore.as_posix()}\n", encoding="utf-8")
        swapped = tmp_path / "session.gitconfig"
        swapped.write_text("", encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(own))
        root = self._started_on(repo, monkeypatch)
        (repo / ".direnv").mkdir()
        (repo / ".direnv" / "state").write_text("x\n", encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(swapped))

        status, lines = self._finished(root)

        assert (status, lines) == (pytest.ExitCode.OK, [])

    def test_the_guard_drops_only_the_variables_that_point_git_elsewhere_and_finds_git(
        self, tmp_path: pathlib.Path
    ) -> None:
        """The developer's configuration stays, so git sees what their own ``git status``
        sees, and so does ``GIT_CEILING_DIRECTORIES``, which only stops git's upward search.
        The other location variables the product strips go, so git finds the repository from
        the checkout root and not from a hook's ``GIT_DIR`` or ``GIT_INDEX_FILE``."""
        from kiro_crew.platform import update_governance

        program = tmp_path / ("git.bat" if sys.platform == "win32" else "git")
        program.write_bytes(b"")
        program.chmod(0o700)
        kept = {"PATH": str(tmp_path), "HOME": "h", "GIT_CONFIG_GLOBAL": "g"}
        kept["GIT_CONFIG_PARAMETERS"] = "'core.excludesfile'='x'"
        kept["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
        located = {name: "inherited" for name in update_governance._GIT_LOCATION_VARS}
        del located["GIT_CEILING_DIRECTORIES"]

        found, env = conftest_floor_tmp._checkout_git({**kept, **located})

        assert env == kept
        assert os.path.normcase(found) == os.path.normcase(str(program))
