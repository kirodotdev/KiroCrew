"""Tests for the Windows Task Scheduler pod backend.

Most tests fake ``schtasks`` at the module boundary and pin the argv, so they run on
every platform (as ``test_pod_systemd.py`` fakes ``systemctl``). The few under
``skipif(not IS_WINDOWS)`` create a real throwaway task, the only way to learn whether
this user can supervise a pod at all.
"""

from __future__ import annotations

import html
import locale
import logging
import re
import subprocess
from pathlib import Path

import pytest
from test_pod_windows_liveness import supervisor as supervisor
from test_pod_windows_run import contained
from test_pod_windows_run import model as model

from kiro_crew import gateway_lock, platform_compat
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.pod import _windows_launch as launch
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_lifecycle
from kiro_crew.pod import windows as win
from kiro_crew.pod.config import EXIT_REFUSED_UNRECOVERABLE, PodConfig
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.clock import ManualClock

__all__ = ["model", "supervisor"]

requires_windows = pytest.mark.skipif(
    not IS_WINDOWS, reason="drives the real schtasks.exe, which only exists on win32"
)


def _no_successor(tmp_path):
    """A gateway pid sidecar path with nothing at it.

    ``supervise_gateway`` reads it after exit to find an ``os.execv`` successor; an
    absent file means "no successor", the ordinary spawn-and-exit case.
    """
    return tmp_path / "no-such-gateway.pid"


def _cp(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> PodConfig:
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows Path.home() reads USERPROFILE, not HOME. Same reason the launchd
    # suite sets both: without it the plane resolves into the runner's real
    # profile and one test's leftovers change another's verdict.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "pods-env"))
    monkeypatch.setenv("KIROCREW_POD_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    c = PodConfig.load()
    c.pods_dir.mkdir(parents=True, exist_ok=True)
    return c


#: The real gate, kept before the autouse fixture below stubs it out.
_REAL_REQUIRE_BACKEND = win.require_backend


@pytest.fixture(autouse=True)
def _no_real_schtasks(monkeypatch):
    """Never shell out to a real schtasks, and let the gate pass.

    Scoped to the module's own symbol so a test that WANTS the real binary (the
    ``requires_windows`` group) can undo it by calling through
    ``win._schtasks_raw`` with an explicitly resolved path.
    """
    monkeypatch.setattr(win, "require_backend", lambda: None)


#: The SID every test here runs as, so task paths read the same on every platform.
_SID = "S-1-5-21-1000-2000-3000-1001"
_FOLDER = rf"{win.TASK_FOLDER_ROOT}\{_SID}"


@pytest.fixture(autouse=True)
def _one_user(_floor_monkeypatch):
    _floor_monkeypatch.setattr(platform_compat, "current_user_sid", lambda: _SID)


# The generated .cmd wrapper
def test_the_wrapper_pins_the_pod_plane_because_a_task_carries_no_env(cfg):
    """The whole reason the wrapper exists.

    A scheduled task has no ``Environment=`` / ``EnvironmentVariables`` analogue,
    so a plane the CLI resolved would be lost and the booted gateway would read a
    DIFFERENT PodConfig. Every non-default key must therefore appear as a `set`.
    """
    body = win.render_task_script(cfg, "smoke")
    from kiro_crew.pod.config import environment_vars

    selected = environment_vars(cfg)
    assert selected, "the hermetic fixture plane must differ from the defaults"
    for key, value in selected.items():
        assert f'set "{key}={value}"' in body, f"{key} is not pinned into the wrapper"


def test_the_wrapper_boots_the_named_pod_through_python(cfg):
    body = win.render_task_script(cfg, "smoke")
    # Boot logic stays in kiro_crew.pod.runtime.boot; the wrapper only re-enters
    # the entry point, exactly as the systemd ExecStart and the launchd
    # ProgramArguments do. Nothing shell-shaped is shipped.
    assert 'pod _run "smoke"' in body


def test_the_wrapper_writes_no_sidecar_and_the_producer_records_the_exit_code(cfg):
    """``unit_state``'s crash signal is the result file, written by ``pod _run``.

    Task Scheduler exposes no locale-independent exit state. The claimed producer
    writes it, never ``cmd.exe``, whose write has no identity for ``stop`` to retire
    and could land after teardown.
    """
    body = win.render_task_script(cfg, "smoke")
    result = str(win.result_path(cfg, "smoke"))
    assert result not in body
    assert "del " not in body
    assert body.rstrip().endswith("exit /b %ERRORLEVEL%")
    win.record_result(cfg, "smoke", 3)
    assert win.last_result(cfg, "smoke") == 3
    assert win.unit_state(cfg, "smoke") == ("failed", 1)


def test_the_wrapper_routes_logs_to_files_since_there_is_no_journal(cfg):
    body = win.render_task_script(cfg, "smoke")
    out, err = win.log_paths(cfg, "smoke")
    assert f'>> "{out}"' in body
    assert f'2>> "{err}"' in body
    # The gateway child inherits these handles (supervise_gateway does not
    # redirect), which is what puts its output in `pod logs`.
    assert f'if not exist "{out.parent}" mkdir "{out.parent}"' in body


def test_the_wrapper_disables_delayed_expansion(monkeypatch, tmp_path):
    """A `!` in a pod-plane path stays literal."""
    weird = tmp_path / "pod!root"
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(weird))
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    body = win.render_task_script(cfg, "smoke")
    assert body.splitlines()[2] == "setlocal DisableDelayedExpansion"
    assert f'set "KIROCREW_POD_ROOT={weird}"' in body


def test_a_percent_in_the_plane_is_escaped_not_expanded(cfg, monkeypatch, tmp_path):
    """`%` is the one cmd.exe metacharacter a path can legally contain."""
    weird = tmp_path / "pod%root"
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(weird))
    c = PodConfig.load()
    c.pods_dir.mkdir(parents=True, exist_ok=True)
    body = win.render_task_script(c, "smoke")
    assert "pod%%root" in body
    assert "pod%root" not in body.replace("pod%%root", "")


def test_a_quote_in_the_plane_is_refused_at_up_not_at_boot(cfg, monkeypatch, tmp_path):
    """cmd.exe has no escape for a quote inside a quoted token.

    Emitting it anyway would silently change the value the gateway is booted
    with, so this must fail loudly while the operator is still at the `pod up`
    prompt.
    """
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / 'pod"root'))
    c = PodConfig.load()
    with pytest.raises(win.WindowsTaskError, match="cmd.exe cannot quote"):
        win.render_task_script(c, "smoke")


def test_the_wrapper_lands_in_an_owner_only_pods_dir(cfg, monkeypatch):
    """The pod folder is locked before the wrapper is created in it.

    A new file takes its folder's inherited ACL on Windows, so the folder's
    owner-only ``(OI)(CI)`` grant is what keeps another account from editing the
    ``.cmd`` the task runs and the ``.xml`` ``start`` writes beside it.
    """
    seen: list[tuple[Path, bool]] = []
    monkeypatch.setattr(
        platform_compat,
        "restrict_dir_to_owner",
        lambda p: seen.append((Path(p), win.task_script_path(cfg, "smoke").exists())),
    )
    win.write_task_script(cfg, "smoke")
    assert seen == [(cfg.pods_dir, False)]


def test_the_wrapper_is_written_per_pod_beside_the_env_file(cfg):
    dst = win.write_task_script(cfg, "smoke")
    assert dst.parent == cfg.pods_dir
    assert dst.name == "kirocrew-pod.smoke.cmd"
    # CRLF: a batch file with bare LF line endings is not reliably parsed by
    # cmd.exe, and newline="" keeps Python from translating what is already CRLF.
    # Asserted on BYTES: read_text() universal-newline-translates CRLF back to LF
    # on POSIX, so a text read here would pass even if the writer had emitted LF.
    assert b"\r\n" in dst.read_bytes()
    assert b"\n\n" not in dst.read_bytes()


def test_the_task_name_honours_a_hermetic_unit_prefix(cfg, monkeypatch):
    """A test plane must not be able to collide with a developer's real pods.

    Same property cfg.unit_prefix buys on the other two backends: the prefix is
    its own folder segment, so no plane's task path is a prefix of another's.
    """
    monkeypatch.setenv("KIROCREW_POD_UNIT_PREFIX", "kctest-pod")
    c = PodConfig.load()
    assert win.task_name(c, "smoke") == rf"{_FOLDER}\kctest-pod\smoke"
    assert win.task_script_path(c, "smoke").name == "kctest-pod.smoke.cmd"


def test_two_users_get_two_tasks_for_one_pod_name(cfg, monkeypatch):
    """Task Scheduler folders are one tree per machine, so the path carries the SID."""
    mine = win.task_name(cfg, "demo")
    assert mine == win.task_name(cfg, "demo")
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: "S-1-5-21-1000-2000-3000-1002")
    assert win.task_name(cfg, "demo") != mine


def test_an_unread_sid_on_windows_refuses_rather_than_share_the_root(cfg, monkeypatch):
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: None)
    with pytest.raises(win.WindowsTaskError, match="SID"):
        win.task_name(cfg, "demo")


# The supervised pid record — this platform's MainPID
def test_the_pid_record_proves_its_own_freshness(cfg):
    """A bare pid is not an identity; a recycled one must not attest."""
    import os

    win.record_supervised_pid(cfg, "smoke", os.getpid())
    assert win.supervised_pid(cfg, "smoke") == os.getpid()
    assert win.main_pid(cfg, "smoke") == os.getpid()
    assert win.is_active(cfg, "smoke") is True


def test_a_record_whose_start_identity_does_not_match_is_refused(cfg):
    """The PID-reuse guard: fail CLOSED, never report the wrong process."""
    import os

    win.pid_record_path(cfg, "smoke").write_text(f"{os.getpid()}\nnot-the-real-token\n")
    assert win.supervised_pid(cfg, "smoke") is None
    assert win.is_active(cfg, "smoke") is False


def test_a_record_with_no_start_identity_is_refused(cfg):
    """ "This host would not say" must read as unproven, not as a match."""
    import os

    win.pid_record_path(cfg, "smoke").write_text(f"{os.getpid()}\n")
    assert win.supervised_pid(cfg, "smoke") is None


def test_a_missing_or_junk_record_reads_as_no_process(cfg):
    assert win.supervised_pid(cfg, "smoke") is None
    win.pid_record_path(cfg, "smoke").write_text("not-a-pid\n")
    assert win.supervised_pid(cfg, "smoke") is None
    win.pid_record_path(cfg, "smoke").write_text("")
    assert win.supervised_pid(cfg, "smoke") is None


def test_clearing_the_record_reports_the_pod_down(cfg):
    import os

    win.record_supervised_pid(cfg, "smoke", os.getpid())
    win.clear_supervised_pid(cfg, "smoke")
    assert win.main_pid(cfg, "smoke") is None


# unit_state — the crash signal without a restart counter
def test_unit_state_reports_active_while_the_gateway_lives(cfg):
    import os

    win.record_supervised_pid(cfg, "smoke", os.getpid())
    assert win.unit_state(cfg, "smoke") == ("active", 0)


def test_unit_state_derives_failed_from_a_nonzero_result_and_a_dead_pid(cfg):
    """The signal `_wait_healthy` stops on, since nothing restarts a crashed pod."""
    win.result_path(cfg, "smoke").write_text("1\n")
    assert win.unit_state(cfg, "smoke") == ("failed", 1)


def test_unit_state_is_inactive_on_a_clean_exit(cfg):
    win.result_path(cfg, "smoke").write_text("0\n")
    assert win.unit_state(cfg, "smoke") == ("inactive", 0)


def test_unit_state_is_active_while_a_boot_producer_lives_before_its_gateway(cfg, monkeypatch):
    """Worktree removal refuses only an active pod, and a boot is using its
    checkout before any gateway pid exists. A dead producer is not a boot."""
    record = {"state": "preparing", "publisher": [4242, "77"]}
    monkeypatch.setattr(win.runs, "read", lambda c, n: record)
    monkeypatch.setattr(win.jobs, "close_identity", lambda handle: None)
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: 9)
    assert win.unit_state(cfg, "smoke") == ("active", 0)
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: None)
    assert win.unit_state(cfg, "smoke") == ("inactive", 0)
    record["state"] = "finished"
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: pytest.fail("not a boot"))
    assert win.unit_state(cfg, "smoke") == ("inactive", 0)
    # The producer writes the pid before `ready`, so the run must be read FIRST:
    # a read that then misses `preparing` still finds the pid.
    order: list[str] = []
    monkeypatch.setattr(win.runs, "read", lambda c, n: order.append("run") or record)
    monkeypatch.setattr(win, "supervised_pid", lambda c, n: order.append("pid"))
    win.unit_state(cfg, "smoke")
    assert order == ["run", "pid"]


def test_active_names_counts_a_boot_before_its_gateway_pid(cfg, monkeypatch):
    """Removal with a working backend lists active names; a boot has only a run record."""
    record = {"state": "preparing", "publisher": [4242, "77"]}
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    win.runs.path(cfg, "smoke").write_text("{}")
    monkeypatch.setattr(win.runs, "read", lambda c, n: record)
    monkeypatch.setattr(win.jobs, "close_identity", lambda handle: None)
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: 9)
    assert win.active_names(cfg) == {"smoke"}
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: None)
    assert win.active_names(cfg) == set()


def test_unit_state_is_inactive_when_nothing_was_ever_recorded(cfg):
    assert win.unit_state(cfg, "smoke") == ("inactive", 0)


def test_a_live_pid_outranks_a_stale_failure_record(cfg):
    """A restarted name must not read as failed because an older boot did."""
    import os

    win.result_path(cfg, "smoke").write_text("70\n")
    win.record_supervised_pid(cfg, "smoke", os.getpid())
    assert win.unit_state(cfg, "smoke") == ("active", 0)


def test_last_result_ignores_a_non_numeric_body(cfg):
    win.result_path(cfg, "smoke").write_text("ECHO is off.\n")
    assert win.last_result(cfg, "smoke") is None


# U+00B2 SUPERSCRIPT TWO passes isdigit but int() refuses it; b"\xff" is not UTF-8.
@pytest.mark.parametrize(
    "body",
    ["\u00b2\n".encode(), b"--1\n", b"\xff\xfe1\n", b"9" * 5000],
    ids=["sup2", "dash", "bytes", "long"],
)
def test_last_result_reads_a_torn_or_foreign_body_as_unknown(cfg, body):
    win.result_path(cfg, "smoke").write_bytes(body)
    assert win.last_result(cfg, "smoke") is None
    assert win.unit_state(cfg, "smoke") == ("inactive", 0)


def test_last_result_still_reads_a_negative_code(cfg):
    win.result_path(cfg, "smoke").write_text("-1\n")
    assert win.last_result(cfg, "smoke") == -1


@pytest.mark.parametrize("first", ["\u00b2", "9" * 5000], ids=["sup2", "long"])
def test_a_pid_record_int_refuses_reads_as_no_process(cfg, first):
    win.pid_record_path(cfg, "smoke").parent.mkdir(parents=True, exist_ok=True)
    win.pid_record_path(cfg, "smoke").write_text(f"{first}\ntoken\n", encoding="utf-8")
    assert win.supervised_pid(cfg, "smoke") is None


# Enumeration and logs
def test_active_names_lists_only_pods_with_a_live_process(cfg):
    """Not a schtasks listing: its status column is localized (fail-OPEN)."""
    import os

    win.record_supervised_pid(cfg, "alive", os.getpid())
    win.pid_record_path(cfg, "stale").write_text("999999999\nbogus\n")
    assert win.active_names(cfg) == {"alive"}


def test_active_names_ignores_another_planes_records(cfg, monkeypatch):
    import os

    win.record_supervised_pid(cfg, "mine", os.getpid())
    (cfg.pods_dir / "other-plane.theirs.winpid").write_text(f"{os.getpid()}\nx\n")
    assert win.active_names(cfg) == {"mine"}


def test_active_names_handles_a_dotted_pod_name(cfg):
    """validate_name allows '.', and the plane prefix is fixed, so this is exact."""
    import os

    win.record_supervised_pid(cfg, "feat.win", os.getpid())
    assert win.active_names(cfg) == {"feat.win"}


def test_recent_journal_tails_the_pod_log_files(cfg):
    out, err = win.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("boot line\n")
    err.write_text("FATAL: nope\n")
    text = win.recent_journal(cfg, "smoke")
    assert "FATAL: nope" in text and "boot line" in text


@pytest.mark.parametrize("with_mark", [False, True])
def test_recent_journal_reads_utf8_with_a_legacy_host_locale(cfg, monkeypatch, with_mark):
    out, err = win.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes("José — stdout\n".encode("utf-8") + b"invalid: \xff\n")
    err.write_bytes("李 — stderr\n".encode("utf-8"))

    original_read_text = Path.read_text

    def read_text_with_legacy_default(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        return original_read_text(path, encoding=encoding or "cp1252", errors=errors)

    monkeypatch.setattr(Path, "read_text", read_text_with_legacy_default)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda _setlocale=False: "cp1252")
    mark = {out.name: 0, err.name: 0} if with_mark else None

    text = win.recent_journal(cfg, "smoke", since=mark)

    assert "José — stdout" in text
    assert "李 — stderr" in text
    assert "invalid: �" in text


def test_recent_journal_says_why_it_is_empty(cfg):
    assert "no pod log yet" in win.recent_journal(cfg, "smoke")


def _earlier_failed_start(cfg) -> tuple:
    """Log files as an earlier refused boot left them (the wrapper appends)."""
    out, err = win.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"kirocrew-pod: name=smoke earlier boot\r\n")
    err.write_bytes(b"FATAL: no built dist for smoke (build the worktree first)\r\n")
    return out, err


def test_journal_since_mark_leaves_out_an_earlier_starts_fatal(cfg):
    """A start that wrote nothing is not blamed on an earlier start's FATAL."""
    _earlier_failed_start(cfg)
    mark = win.journal_mark(cfg, "smoke")
    text = win.recent_journal(cfg, "smoke", since=mark)
    assert "FATAL" not in text and "earlier boot" not in text
    assert "no pod log from this start" in text
    assert "kirocrew pod logs smoke" in text
    # Negative control: without the mark the same files still yield the stale line.
    assert "FATAL: no built dist" in win.recent_journal(cfg, "smoke")


def test_journal_since_mark_keeps_this_starts_fatal(cfg):
    """A FATAL this start wrote is still shown, and only this start's lines."""
    out, err = _earlier_failed_start(cfg)
    mark = win.journal_mark(cfg, "smoke")
    with out.open("ab") as fh:
        fh.write(b"kirocrew-pod: name=smoke this boot\r\n")
    with err.open("ab") as fh:
        fh.write(b"FATAL: venv missing for smoke\r\n")
    text = win.recent_journal(cfg, "smoke", since=mark)
    assert "FATAL: venv missing for smoke" in text and "this boot" in text
    assert "no built dist" not in text and "earlier boot" not in text


def test_journal_mark_of_absent_logs_reads_a_first_start_whole(cfg):
    """No log yet marks at 0, so the first start's own output is all shown."""
    mark = win.journal_mark(cfg, "smoke")
    assert mark == {"pod.out.log": 0, "pod.err.log": 0}
    out, err = win.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    err.write_bytes(b"FATAL: first boot\r\n")
    assert "FATAL: first boot" in win.recent_journal(cfg, "smoke", since=mark)


def test_journal_since_mark_reads_a_replaced_file_whole(cfg):
    """A log that shrank since the mark was replaced; all of it is this start's."""
    _out, err = _earlier_failed_start(cfg)
    mark = win.journal_mark(cfg, "smoke")
    err.write_bytes(b"FATAL: new\r\n")
    assert "FATAL: new" in win.recent_journal(cfg, "smoke", since=mark)


# The exit-code contract
def test_the_runtime_wrapper_does_not_translate_on_windows(cfg, monkeypatch):
    """The launchd twin translates 78 to 0; this platform must NOT.

    Pinned on ``terminal_exit_code``, the function callers reach. The rendered task
    has no restart policy, so a non-zero exit already stays down.
    """
    from kiro_crew.pod.config import TERMINAL_BOOT_EXIT_CODES

    monkeypatch.setattr(rt, "IS_MACOS", False)
    for code in (*TERMINAL_BOOT_EXIT_CODES, 0, 1, 42):
        assert rt.terminal_exit_code(cfg, "smoke", code) == code


# schtasks argv — pinned, because the fakes are the only thing asserting it
@pytest.mark.parametrize("launcher", ["host", "found"])
def test_start_creates_a_manual_run_only_task_then_runs_it(cfg, monkeypatch, launcher):
    """The trigger is already in the past, so Task Scheduler never fires it on its
    own — that keeps a pod transient, like `systemctl start` (never `enable`) and
    launchd's refusal to install under LaunchAgents.

    Neither `/RU` nor `/RP` is passed and the definition names no user: that is the
    "current logged-on user" form and the only one that never prompts for a password.

    Run with this host's own launcher lookup (none off Windows, ``pythonw.exe`` on a
    Windows runner) and with a found one, so both action forms are checked everywhere.
    """
    if launcher == "found":
        monkeypatch.setattr(launch, "windowless_launcher", lambda: (_FAKE_PYTHONW, _FAKE_CMD))
    calls: list[tuple[str, ...]] = []
    definitions: list[bytes] = []

    def task(*args):
        if args[0] == "/Query":
            return _cp(returncode=1)
        calls.append(args)
        if args[0] == "/Create":
            definitions.append(Path(args[-1]).read_bytes())
        return _cp()

    monkeypatch.setattr(win, "schtasks", task)
    assert win.start(cfg, "smoke").returncode == 0
    script = win.task_script_path(cfg, "smoke")
    definition = script.with_suffix(".xml")
    assert calls[0] == (
        "/Create",
        "/F",
        "/TN",
        rf"{_FOLDER}\kirocrew-pod\smoke",
        "/XML",
        str(definition),
    )
    assert calls[1] == ("/Run", "/TN", rf"{_FOLDER}\kirocrew-pod\smoke")
    assert "/RU" not in calls[0] and "/RP" not in calls[0]
    assert script.exists(), "the wrapper must exist before the task points at it"
    assert not definition.exists(), "the definition file is spent once /Create returns"
    xml = definitions[0].decode("utf-16")
    _assert_the_action_runs(xml, script)
    assert "<UserId>" not in xml
    assert _element(xml, "LogonType") == "InteractiveToken"
    assert _element(xml, "StartBoundary") < "2001"


def _element(xml: str, tag: str) -> str:
    """Text of the one *tag* element in a rendered task definition."""
    found = re.findall(rf"<{tag}>([^<]*)</{tag}>", xml)
    assert len(found) == 1, f"expected one <{tag}> in {xml!r}"
    return html.unescape(found[0])


def _assert_the_action_runs(xml: str, script: Path) -> None:
    """The definition's action runs the wrapper at *script*, in the form this host gets.

    Where a windowless launcher is found (a Windows runner with ``pythonw.exe``), the
    action is that launcher with the wrapper as its last argument; elsewhere it is the
    wrapper itself. Both forms are asserted exactly, so a Windows runner checks the
    launcher form ``start`` really registers there.
    """
    launcher = launch.windowless_launcher()
    if launcher is None:
        assert _element(xml, "Command") == str(script)
        assert "<Arguments>" not in xml
        return
    pythonw, cmd = launcher
    assert _element(xml, "Command") == pythonw
    assert _element(xml, "Arguments") == subprocess.list2cmdline(
        ["-I", "-c", launch.LAUNCHER_PROGRAM, cmd, str(script)]
    )


def test_a_pod_task_runs_at_normal_priority_not_the_task_default(cfg):
    """Task Scheduler's default priority 7 is BELOW_NORMAL, and the whole pod tree
    inherits it. Busy CPUs then starve the boot past the readiness budget."""
    xml = win.render_task_xml(win.task_script_path(cfg, "smoke"))
    assert _element(xml, "Priority") == "5"


def test_a_pod_task_starts_and_keeps_running_on_battery_power(cfg):
    """Task Scheduler's defaults refuse to start a task on battery power and end
    it when the laptop is unplugged; a systemd or launchd pod does neither."""
    xml = win.render_task_xml(win.task_script_path(cfg, "smoke"))
    assert _element(xml, "DisallowStartIfOnBatteries") == "false"
    assert _element(xml, "StopIfGoingOnBatteries") == "false"


_FAKE_PYTHONW = r"C:\Program Files\Kiro Crew\python\pythonw.exe"
_FAKE_CMD = r"C:\Windows\System32\cmd.exe"


def test_the_task_definition_escapes_the_wrapper_path(tmp_path, monkeypatch):
    """With no windowless launcher the action is the wrapper itself, as before."""
    monkeypatch.setattr(launch, "windowless_launcher", lambda: None)
    script = tmp_path / "a&b<c>" / "kirocrew-pod.smoke.cmd"
    xml = win.render_task_xml(script)
    assert "a&amp;b&lt;c&gt;" in xml
    assert _element(xml, "Command") == str(script)
    assert "<Arguments>" not in xml


def test_the_task_action_starts_the_wrapper_through_the_windowless_launcher(tmp_path, monkeypatch):
    """A task in the user's logon session that runs the ``.cmd`` itself shows its
    console window for the pod's whole life, and closing that window ends the
    gateway. The action is ``pythonw.exe``, which has no console."""
    monkeypatch.setattr(launch, "windowless_launcher", lambda: (_FAKE_PYTHONW, _FAKE_CMD))
    script = tmp_path / "a&b (c)" / "kirocrew-pod.smoke.cmd"
    xml = win.render_task_xml(script)
    assert _element(xml, "Command") == _FAKE_PYTHONW
    assert _element(xml, "Arguments") == subprocess.list2cmdline(
        ["-I", "-c", launch.LAUNCHER_PROGRAM, _FAKE_CMD, str(script)]
    )
    assert "a&amp;b (c)" in xml
    assert _element(xml, "LogonType") == "InteractiveToken"


def test_start_preserves_a_stale_result_until_its_run_is_retired(cfg, monkeypatch):
    """A stale result is prior-writer evidence, not permission to start over it."""
    monkeypatch.setattr(win, "schtasks", lambda *_a: pytest.fail("prior evidence blocks start"))
    win.result_path(cfg, "smoke").write_text("70\n")
    assert win.start(cfg, "smoke").returncode == 1
    assert win.last_result(cfg, "smoke") == 70


def test_start_does_not_run_a_task_it_could_not_create(cfg, monkeypatch):
    calls: list[tuple[str, ...]] = []

    def fake(*a):
        if a[0] == "/Query":
            return _cp(returncode=1)
        calls.append(a)
        return _cp(returncode=1, stderr="ERROR: Access is denied.")

    monkeypatch.setattr(win, "schtasks", fake)
    cp = win.start(cfg, "smoke")
    assert cp.returncode == 1
    assert len(calls) == 1, "a failed /Create must not be followed by /Run"


@pytest.fixture
def drainable_stop_root(cfg, model):
    """Deletion tests traverse publisher retirement and the contained Job drain."""
    _config, state = model
    contained(cfg, "smoke")
    yield state
    assert state.active == 0
    assert state.events.count("close_identity") == 2
    assert state.events.count("close_job") == 1


def test_stop_ends_then_deletes_and_drops_the_wrapper(cfg, monkeypatch, drainable_stop_root):
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(win, "schtasks", lambda *a: calls.append(a) or _cp())
    win.write_task_script(cfg, "smoke")
    win.result_path(cfg, "smoke").write_text("0\n")
    cp = win.stop(cfg, "smoke")
    assert cp.returncode == 0
    tn = rf"{_FOLDER}\kirocrew-pod\smoke"
    assert calls == [("/End", "/TN", tn), ("/Delete", "/TN", tn, "/F")]
    # Per-pod state must not outlive the pod: a leftover wrapper makes
    # orphan_homes read the HOME as "installed, not orphaned" and never collect
    # it, and leaves a definition that could be re-run later.
    assert not win.task_script_path(cfg, "smoke").exists()


@pytest.mark.parametrize("recycled", [False, True])
def test_stop_waits_for_the_supervised_pid_before_deleting_anything(model, monkeypatch, recycled):
    cfg, state = model
    contained(cfg)
    monkeypatch.setattr(
        win.jobs, "open_identity", lambda pid, token: None if recycled and pid == 4242 else 8100
    )
    assert win.stop(cfg, "demo").returncode == 0
    assert (
        state.events.index("retire")
        < state.events.index("job_zero")
        < state.events.index("/Delete")
    )
    assert state.events.count("close_identity") == (1 if recycled else 2)
    assert state.active == 0


def test_stop_preserves_everything_when_the_gateway_will_not_die(model, monkeypatch):
    cfg, state = model
    contained(cfg)
    wrapper = win.write_task_script(cfg, "demo")

    def survives(*_a, **_kw):
        raise TimeoutError("contained process remains active")

    monkeypatch.setattr(win.jobs.PodJob, "terminate_and_wait", survives)
    cp = win.stop(cfg, "demo")
    assert cp.returncode == 1 and "remains active" in cp.stderr
    assert "/Delete" not in state.events
    assert state.active == 1 and wrapper.exists()
    assert win.runs.read(cfg, "demo")["state"] == "ready"


def test_stop_reports_a_task_it_could_not_delete(cfg, monkeypatch, drainable_stop_root):
    def fake(*a):
        if a[0] == "/Delete":
            return _cp(returncode=1, stderr="ERROR: Access is denied.")
        return _cp()  # /End and the /Query existence probe both succeed

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    cp = win.stop(cfg, "smoke")
    assert cp.returncode == 1
    assert "could not be deleted" in cp.stderr
    assert win.task_script_path(cfg, "smoke").exists()


def test_deleting_a_task_that_is_already_gone_is_a_no_op_not_a_failure(
    cfg, monkeypatch, drainable_stop_root
):
    """Judged by re-probing absence, never by /Delete's own localized error.

    "Already gone" means ``/Query /TN <task>`` is non-zero while the plane-folder
    query is zero (the service answered); see
    ``test_stop_keeps_the_task_when_query_cannot_confirm_absence``.
    """

    def fake(*a):
        if a[0] == "/Delete":
            return _cp(returncode=1, stderr="ERROR: The system cannot find the file specified.")
        if a == _FOLDER_QUERY:
            return _cp(returncode=0)  # the service answered
        if a[0] == "/Query":
            return _cp(returncode=1)  # no such task
        return _cp()

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    assert win.stop(cfg, "smoke").returncode == 0


_FOLDER_QUERY = ("/Query", "/TN", _FOLDER + "\\")


def test_stop_deletes_the_task_an_older_build_left_at_the_shared_path(
    cfg, monkeypatch, drainable_stop_root
):
    """A pod started before the SID folder is still removed by ``pod down``."""
    record = win.runs.read(cfg, "smoke")
    del record["user_folder"]  # an older build's record carries no mark
    win.runs.publish(cfg, "smoke", record)
    shared = rf"{win.TASK_FOLDER_ROOT}\kirocrew-pod\smoke"
    held = {shared}
    calls: list[tuple[str, ...]] = []

    def fake(*a):
        calls.append(a)
        if a == _FOLDER_QUERY:
            return _cp()
        if a[0] in {"/Query", "/Delete"}:
            if a[2] not in held:
                return _cp(returncode=1)
            if a[0] == "/Delete":
                held.discard(a[2])
        return _cp()

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    assert win.stop(cfg, "smoke").returncode == 0
    deletes = [a[2] for a in calls if a[0] == "/Delete"]
    assert deletes == [win.task_name(cfg, "smoke"), shared] and not held


def test_a_retry_of_a_run_this_build_started_leaves_the_shared_path_alone(cfg, monkeypatch, model):
    """A first ``pod down`` deleted this run's task; another account holds the shared path."""
    win.runs.drained(cfg, "smoke", contained(cfg, "smoke"))
    shared = rf"{win.TASK_FOLDER_ROOT}\kirocrew-pod\smoke"
    calls: list[tuple[str, ...]] = []

    def fake(*a):
        calls.append(a)
        if a[0] == "/End" or a == _FOLDER_QUERY:
            return _cp()
        return _cp(returncode=0 if shared in a else 1)

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    assert win.stop(cfg, "smoke").returncode == 0
    assert all(shared not in a for a in calls)


def test_stop_with_no_run_of_its_own_leaves_the_shared_path_task_alone(cfg, monkeypatch):
    """Another account's pod from an older build holds the shared path."""
    shared = rf"{win.TASK_FOLDER_ROOT}\kirocrew-pod\smoke"
    calls: list[tuple[str, ...]] = []

    def fake(*a):
        calls.append(a)
        return _cp(returncode=0 if a == _FOLDER_QUERY else 1)

    monkeypatch.setattr(win, "schtasks", fake)
    assert win.stop(cfg, "smoke").returncode == 0
    assert all(shared not in a for a in calls)


def test_absence_is_proven_without_listing_every_task(cfg, monkeypatch, drainable_stop_root):
    """A bare ``/Query`` is never asked: under full CPU load it outlives the budget.

    A bare ``/Query`` took 120 s on a busy host while one folder or task query
    took about 3 s. The fake times the bare form out the way the 30 s
    budget does, so asking it at all fails teardown.
    """

    def fake(*a):
        if a == ("/Query",):
            raise subprocess.TimeoutExpired(["schtasks", "/Query"], 30)
        if a[0] == "/Delete":
            return _cp(returncode=1, stderr="ERROR: The system cannot find the file specified.")
        if a == _FOLDER_QUERY:
            return _cp(returncode=0)
        if a[0] == "/Query":
            return _cp(returncode=1)  # no such task
        return _cp()

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    assert win.stop(cfg, "smoke").returncode == 0
    assert not win.task_script_path(cfg, "smoke").exists()


def test_a_scheduler_probe_that_times_out_is_not_read_as_absence(
    cfg, monkeypatch, drainable_stop_root
):
    """An unanswered service still fails closed when the probe itself times out."""

    def fake(*a):
        if a[0] == "/Delete":
            return _cp(returncode=1, stderr="ERROR: Access is denied.")
        if a == _FOLDER_QUERY:
            raise subprocess.TimeoutExpired(["schtasks", *a], 30)
        if a[0] == "/Query":
            return _cp(returncode=1)
        return _cp()

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    cp = win.stop(cfg, "smoke")
    assert cp.returncode == 1
    assert "NOT proven zero-residue" in cp.stderr
    assert win.task_script_path(cfg, "smoke").exists()


def test_stop_keeps_the_task_when_query_cannot_confirm_absence(
    cfg, monkeypatch, drainable_stop_root
):
    """A /Delete failure plus an UNANSWERED /Query is not proof the task is gone.

    ``schtasks /Query /TN`` is non-zero both for "no such task" and "no answer", so
    teardown fails closed: rc 1, the wrapper kept for ``orphan_homes``, and the
    retirement receipt unconsumed.
    """

    def fake(*a):
        if a[0] == "/Delete":
            return _cp(returncode=1, stderr="ERROR: Access is denied.")
        if a[0] == "/Query":
            return _cp(returncode=1)  # both the per-task and folder query are unanswered
        return _cp()

    monkeypatch.setattr(win, "schtasks", fake)
    win.write_task_script(cfg, "smoke")
    cp = win.stop(cfg, "smoke")
    assert cp.returncode == 1
    assert "could not be deleted" in cp.stderr
    assert win.task_script_path(cfg, "smoke").exists()


def test_task_exists_reads_the_exit_code_not_the_localized_output(cfg, monkeypatch):
    monkeypatch.setattr(
        win, "schtasks", lambda *a: _cp(stdout="Aufgabe wird ausgeführt", returncode=0)
    )
    assert win.task_exists(cfg, "smoke") is True
    monkeypatch.setattr(win, "schtasks", lambda *a: _cp(stdout="egal", returncode=1))
    assert win.task_exists(cfg, "smoke") is False


class _FakeClock:
    """Monotonic that advances a second per read, so bounded waits do not sleep."""

    def __init__(self) -> None:
        self._t = 0.0

    def monotonic(self) -> float:
        self._t += 1.0
        return self._t

    def time(self) -> float:
        return self._t

    def sleep(self, _s: float) -> None:
        return None


# Runtime dispatch — Linux and macOS must be byte-identical
def test_runtime_dispatches_to_the_windows_backend_on_win32(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(rt, "systemctl", lambda *a, **k: pytest.fail("systemd must not be touched"))
    monkeypatch.setattr(win, "is_active", lambda c, n: True)
    monkeypatch.setattr(win, "main_pid", lambda c, n: 4242)
    monkeypatch.setattr(win, "unit_state", lambda c, n: ("active", 0))
    monkeypatch.setattr(win, "active_names", lambda c: {"smoke"})
    monkeypatch.setattr(win, "recent_journal", lambda c, n, lines=30, since=None: "log")
    assert rt.is_active(cfg, "smoke") is True
    assert rt.main_pid(cfg, "smoke") == 4242
    assert rt.unit_state(cfg, "smoke") == ("active", 0)
    assert rt.active_names(cfg) == {"smoke"}
    assert rt.recent_journal(cfg, "smoke") == "log"


def test_runtime_threads_the_journal_mark_to_the_windows_backend(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    mark = {"pod.out.log": 5, "pod.err.log": 0}
    seen: list = []
    monkeypatch.setattr(win, "journal_mark", lambda c, n: mark)
    monkeypatch.setattr(
        win, "recent_journal", lambda c, n, lines=30, since=None: (seen.append(since), "log")[1]
    )
    assert rt.journal_mark(cfg, "smoke") is mark
    assert rt.recent_journal(cfg, "smoke", since=mark) == "log"
    assert seen == [mark]


def test_journal_mark_does_not_touch_the_windows_backend_off_win32(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(win, "journal_mark", lambda c, n: pytest.fail("windows only"))
    assert set(rt.journal_mark(cfg, "smoke")) == {rt.JOURNAL_SINCE_USEC}


def test_runtime_does_not_touch_the_windows_backend_off_win32(cfg, monkeypatch):
    """The Linux and macOS paths must be provably unchanged by this backend."""
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    monkeypatch.setattr(rt, "IS_MACOS", False)
    for fn in ("is_active", "main_pid", "unit_state", "active_names", "start", "stop"):
        monkeypatch.setattr(
            win, fn, lambda *a, **k: pytest.fail(f"windows.{fn} must not run off win32")
        )
    monkeypatch.setattr(rt, "systemctl", lambda *a, **k: _cp(stdout="MainPID=7\n"))
    assert rt.main_pid(cfg, "smoke") == 7


def test_require_backend_translates_the_windows_error_to_a_pod_error(monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(
        win, "require_backend", lambda: (_ for _ in ()).throw(win.WindowsTaskError("no schtasks"))
    )
    with pytest.raises(rt.PodError, match="no schtasks"):
        rt.require_backend()


def test_a_refused_task_create_means_the_pod_backend_is_absent(monkeypatch):
    """Only the scheduler's own refusal is "absent"; a missing schtasks stays a PodError."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "require_backend", _REAL_REQUIRE_BACKEND)
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "_PROBE_OK", False)
    monkeypatch.setattr(win, "schtasks_bin", lambda: r"C:\Windows\System32\schtasks.exe")
    monkeypatch.setattr(
        win, "_schtasks_raw", lambda *a: _cp(returncode=1, stderr="Access is denied.")
    )
    with pytest.raises(rt.PodBackendAbsent, match="Access is denied"):
        rt.require_backend()
    monkeypatch.setattr(win, "schtasks_bin", lambda: None)
    with pytest.raises(rt.PodError) as exc:
        rt.require_backend()
    assert not isinstance(exc.value, rt.PodBackendAbsent)


def _arm_the_real_probe(monkeypatch, raw):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "require_backend", _REAL_REQUIRE_BACKEND)
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "_PROBE_OK", False)
    monkeypatch.setattr(win, "schtasks_bin", lambda: r"C:\Windows\System32\schtasks.exe")
    monkeypatch.setattr(win, "_schtasks_raw", raw)


@pytest.mark.parametrize("silent_verb", ["/Create", "/Delete"])
def test_a_probe_call_that_times_out_is_a_pod_error_not_absent(monkeypatch, silent_verb):
    """A scheduler that did not answer is no proof of none, as with systemctl."""

    def raw(exe, *args):
        if args[0] == silent_verb:
            raise subprocess.TimeoutExpired([exe, *args], 30)
        return _cp()

    _arm_the_real_probe(monkeypatch, raw)
    with pytest.raises(rt.PodError, match="Task Scheduler did not answer within 30s") as exc:
        rt.require_backend()
    assert not isinstance(exc.value, rt.PodBackendAbsent)
    assert win._PROBE_OK is False


@pytest.mark.parametrize("delete_rc, warnings", [(1, 1), (0, 0)])
def test_a_refused_probe_delete_passes_the_gate_and_names_the_task(
    monkeypatch, caplog, delete_rc, warnings
):
    """The create proved the gate; a task left behind is logged, once."""

    def raw(exe, *args):
        if args[0] == "/Delete":
            return _cp(returncode=delete_rc, stderr="Access is denied." if delete_rc else "")
        return _cp()

    _arm_the_real_probe(monkeypatch, raw)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.pod.windows"):
        rt.require_backend()
    assert win._PROBE_OK is True
    logged = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.pod.windows" and r.levelno == logging.WARNING
    ]
    assert len(logged) == warnings
    assert all(rf"{_FOLDER}\_probe_" in m and "Access is denied." in m for m in logged)


def test_install_backend_writes_nothing_on_windows(cfg, monkeypatch):
    """Task Scheduler has no template concept, so there is nothing to install."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(
        rt, "_write_and_load_unit", lambda c: pytest.fail("no unit is written on Windows")
    )
    msg, reload_cp = rt.install_backend(cfg)
    assert reload_cp is None
    assert "nothing to install on Windows" in msg


def test_orphan_homes_skips_a_pod_with_an_installed_wrapper(cfg, monkeypatch):
    """A wrapper on disk means "installed" (a name mid-`up`), not orphaned."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(rt, "active_names", lambda c: set())
    (cfg.pod_root / "installed").mkdir(parents=True)
    (cfg.pod_root / "orphan").mkdir(parents=True)
    win.write_task_script(cfg, "installed")
    assert rt.orphan_homes(cfg) == ["orphan"]


def test_stop_pod_reaps_the_home_on_windows(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)
    home = cfg.home_dir("smoke")
    home.mkdir(parents=True)
    (home / "state.json").write_text("{}")
    assert rt.stop_pod(cfg, "smoke").returncode == 0
    assert not home.exists()


def test_orphan_homes_skips_a_home_a_gateway_still_serves_on_windows(cfg, monkeypatch):
    """A gateway started by hand has no wrapper or task, so only its lock shows it."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(rt, "active_names", lambda c: set())
    for name in ("orphan", "served"):
        cfg.home_dir(name).mkdir(parents=True)
    with gateway_lock.GatewayLock(cfg.home_dir("served")):
        assert rt.orphan_homes(cfg) == ["orphan"]
    assert rt.orphan_homes(cfg) == ["orphan", "served"]


def test_stop_pod_keeps_a_home_a_gateway_still_serves_on_windows(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = cfg.home_dir("smoke")
    home.mkdir(parents=True)
    (home / "state.json").write_text("{}")
    with gateway_lock.GatewayLock(home):
        cp = rt.stop_pod(cfg, "smoke")
        assert cp.returncode == 1
        assert "gateway.lock" in cp.stderr and "NOT deleted" in cp.stderr
        assert rt.HOME_IN_USE_MARKER in cp.stdout
        assert (home / "state.json").exists()
    assert rt.stop_pod(cfg, "smoke").returncode == 0
    assert not home.exists()


class _ReleasingClock(ManualClock):
    """A clock whose first wait is when Windows frees the ended gateway's lock."""

    def __init__(self, gateway: gateway_lock.GatewayLock) -> None:
        super().__init__()
        self._gateway = gateway

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        self._gateway.release()


def test_stop_pod_waits_out_the_lock_release_of_the_gateway_it_ended_on_windows(cfg, monkeypatch):
    """Windows frees an ended process's lock a beat after the stop returns."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    home = cfg.home_dir("smoke")
    home.mkdir(parents=True)
    lock = gateway_lock.GatewayLock(home)
    lock.acquire()
    _ReleasingClock(lock).install(monkeypatch, runtime_lifecycle)
    assert rt.stop_pod(cfg, "smoke").returncode == 0
    assert not home.exists()


def test_stop_pod_hands_over_a_claimed_name_whose_lock_is_held_on_windows(cfg, monkeypatch):
    """A lock held by the new pod that claimed the name is the hand-over, not a refusal."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = cfg.home_dir("smoke")
    home.mkdir(parents=True)
    with gateway_lock.GatewayLock(home):
        win.write_task_script(cfg, "smoke")
        cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 0
    assert rt.RECLAIMED_MARKER in cp.stdout
    assert home.exists()


def test_stop_pod_does_not_reap_the_home_when_the_stop_failed(cfg, monkeypatch):
    """A pod that may still be live must keep its state."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp(returncode=1, stderr="still running"))
    home = cfg.home_dir("smoke")
    home.mkdir(parents=True)
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 1
    assert home.exists()


def test_stop_pod_hands_over_when_a_new_pod_claims_the_name(cfg, monkeypatch):
    """A new `up` writes the wrapper BEFORE creating the task, so its presence is
    the claim marker for any writer that bypasses the mutex. The old pod is gone
    but the env file now pins the NEW pod's checkout and must be left alone."""
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    win.write_task_script(cfg, "smoke")
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 0
    assert rt.RECLAIMED_MARKER in cp.stdout


def test_stop_pod_clears_the_recorded_result_so_a_reused_name_starts_clean(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "stop", lambda c, n: _cp())
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)
    win.result_path(cfg, "smoke").write_text("70\n")
    assert rt.stop_pod(cfg, "smoke").returncode == 0
    assert win.last_result(cfg, "smoke") is None


def test_boot_supervises_instead_of_exec_on_windows(supervisor):
    cfg, state, run = supervisor
    state.argv = ["gateway", "--no-crons"]
    state.env = {"A": "b"}
    state.exit_code = 3
    assert run() == 3
    assert state.spawn_args[0][1:] == state.argv
    assert state.spawn_kwargs["env"] == state.env
    assert (
        state.spawn_kwargs["creationflags"] == win.CREATE_NEW_PROCESS_GROUP | win.CREATE_SUSPENDED
    )
    assert win.supervised_pid(cfg, "demo") is None


def test_the_ceiling_is_attached_while_the_gateway_is_still_suspended(supervisor, monkeypatch):
    cfg, state, run = supervisor
    monkeypatch.setattr(
        win, "apply_windows_resource_ceiling", lambda _pid: state.events.append("ceiling") or True
    )

    def resume(_pid):
        assert win.runs.read(cfg, "demo")["state"] == "ready"
        state.events.append("resume")
        return True

    monkeypatch.setattr(win, "resume_process_main_thread", resume)
    assert run() == 0
    order = [item for item in state.events if item in {"spawn", "assign", "ceiling", "resume"}]
    assert order == ["spawn", "assign", "ceiling", "resume"]


def test_a_gateway_that_cannot_be_resumed_is_killed_not_left_frozen(supervisor, monkeypatch):
    cfg, state, run = supervisor
    monkeypatch.setattr(win, "resume_process_main_thread", lambda _pid: False)
    assert run() == EXIT_REFUSED_UNRECOVERABLE
    assert state.events.count("kill_original") == 1
    assert state.active == 0
    assert win.supervised_pid(cfg, "demo") is None
    assert win.runs.read(cfg, "demo")["state"] == "drained"


def test_a_missing_ceiling_does_not_fail_the_boot(supervisor, monkeypatch):
    cfg, state, run = supervisor
    monkeypatch.setattr(win, "apply_windows_resource_ceiling", lambda _pid: False)
    assert run() == 0
    assert "assign" in state.events
    assert win.runs.read(cfg, "demo")["state"] == "drained"


# Real win32 — the only tests that can answer "can this user supervise a pod"
@requires_windows
def test_schtasks_resolves_from_a_trusted_system_directory():
    """A bare argv name would resolve through a PATH that can lead with a
    same-user-writable directory, and this binary is handed a command line that
    boots a gateway."""
    assert win.schtasks_bin() is not None


# The two tests that drive the REAL Task Scheduler (the creation probe and the
# create/run/delete round trip) live in test_pod_windows_boot.py: that module is
# opt-in (KIROCREW_E2E_POD_WINDOWS=1) and on the root conftest's host-service
# allowlist, so an ordinary Windows `pytest` never registers a scheduled task.


@requires_windows
def test_the_wrapper_a_real_pod_would_boot_is_a_parsable_batch_file(cfg):
    """Runs the generated wrapper's own env block through a real cmd.exe.

    The pod itself is not booted (that needs a provisioned worktree); what is
    proven here is that the quoting this backend emits is something cmd.exe
    actually accepts, which no amount of string assertion can establish.
    """
    body = win.render_task_script(cfg, "smoke")
    env_only = [ln for ln in body.splitlines() if ln.startswith(("@echo", "setlocal", 'set "'))]
    probe = cfg.pods_dir / "envprobe.cmd"
    probe.write_text("\r\n".join([*env_only, "echo %KIROCREW_POD_ROOT%"]) + "\r\n", newline="")
    cp = subprocess.run([str(probe)], capture_output=True, timeout=30, **UTF8_TEXT)
    assert cp.returncode == 0, cp.stderr
    assert str(cfg.pod_root) in cp.stdout


def test_the_wrapper_is_written_in_the_console_code_page_and_refuses_what_it_cannot_spell(
    tmp_path, monkeypatch
):
    """cmd.exe reads a batch file in the OEM code page, never UTF-8, so a wrapper
    written as UTF-8 would hand cmd.exe different bytes for any non-ASCII path.
    The write encodes in that page strictly and refuses rather than misspell."""
    monkeypatch.setattr(win, "_script_encoding", lambda: "cp437")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "pods-env"))
    monkeypatch.setenv("KIROCREW_POD_ARTIFACTS_DIR", str(tmp_path / "artifacts"))

    # A Latin-1 letter is inside cp437, so this plane still renders and writes.
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "caf\u00e9" / "pods"))
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    path = win.write_task_script(cfg, "smoke")
    body = path.read_bytes().decode("cp437")
    assert body.startswith("@echo off") and "caf\u00e9" in body

    # A CJK character is not, so the write refuses with the offending text named.
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "\u4e2d\u6587" / "pods"))
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(win.WindowsTaskError) as info:
        win.write_task_script(cfg, "smoke")
    assert "console code page" in str(info.value)
    assert "\u4e2d" in str(info.value)


def test_the_wrapper_encoding_is_oem_on_windows_and_utf8_elsewhere(monkeypatch):
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    assert win._script_encoding() == "oem"
    monkeypatch.setattr(win, "IS_WINDOWS", False)
    assert win._script_encoding() == "utf-8"


def _child_writing(payload: bytes, monkeypatch) -> None:
    """Make ``_schtasks_raw`` see a child that wrote *payload* to stderr and exited 1.

    The stand-in decodes the bytes with the ``encoding`` / ``errors`` the call asked
    for, as ``subprocess`` does, so no real child is started.
    """

    def run(argv, *, encoding, errors, **_kw):
        return _cp(returncode=1, stderr=payload.decode(encoding, errors))

    monkeypatch.setattr(win.subprocess, "run", run)


def test_schtasks_output_is_decoded_in_the_oem_code_page(monkeypatch):
    """the OEM bytes of ``/Z`` plus three accented letters survive."""
    _child_writing("/Z \u00e9\u00fc\u00e8".encode("cp437"), monkeypatch)
    monkeypatch.setattr(win, "_script_encoding", lambda: "cp437")
    done = win._schtasks_raw("schtasks.exe", "/Query")
    assert done.stderr == "/Z \u00e9\u00fc\u00e8"


def test_a_localized_refusal_reaches_the_operator_unchanged(monkeypatch):
    """a French cp850 ``/Create`` refusal keeps its accents in the error."""
    french = "ERREUR\u00a0: Acc\u00e8s refus\u00e9."
    _child_writing(french.encode("cp850"), monkeypatch)
    monkeypatch.setattr(win, "_script_encoding", lambda: "cp850")
    monkeypatch.setattr(win, "require_backend", _REAL_REQUIRE_BACKEND)
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "_PROBE_OK", False)
    monkeypatch.setattr(win, "schtasks_bin", lambda: r"C:\Windows\System32\schtasks.exe")
    with pytest.raises(win.WindowsTaskCreateRefused) as exc:
        win.require_backend()
    assert french in str(exc.value)
    assert "\ufffd" not in str(exc.value)


def test_an_ascii_refusal_reads_the_same_in_the_oem_page(monkeypatch):
    _child_writing(b"Access is denied.", monkeypatch)
    monkeypatch.setattr(win, "_script_encoding", lambda: "cp437")
    assert win._schtasks_raw("schtasks.exe", "/Query").stderr == "Access is denied."


def test_stop_reports_refused_probe_without_traceback(cfg, monkeypatch):
    _child_writing(b"ERROR: Access is denied.", monkeypatch)
    monkeypatch.setattr(win, "_script_encoding", lambda: "cp437")
    monkeypatch.setattr(win, "require_backend", _REAL_REQUIRE_BACKEND)
    monkeypatch.setattr(win, "IS_WINDOWS", True)
    monkeypatch.setattr(win, "_PROBE_OK", False)
    monkeypatch.setattr(win, "schtasks_bin", lambda: r"C:\Windows\System32\schtasks.exe")
    done = win.stop(cfg, "demo")
    assert done.returncode == 1
    assert "pod 'demo':" in done.stderr
    assert "Access is denied." in done.stderr
    assert "HOME and remaining task/run evidence were preserved" in done.stderr
