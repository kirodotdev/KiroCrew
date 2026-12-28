"""Tests for the ``kiro_crew._bootstrap`` console-entry self-heal.

The bootstrap closes the git-pull gap for editable installs: a commit that
adds a runtime dependency must not leave ``kirocrew`` dying on a raw
``ModuleNotFoundError`` when one ``pip install -e .`` fixes it. These tests
stub the import and the pip spawn — no real installs, no network.
"""

from __future__ import annotations

import ast
import builtins
import errno
import gc
import importlib.util
import io
import os
import subprocess
import sys
from configparser import ConfigParser
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from kiro_crew import _bootstrap

#: The real function, for the tests below that drive it against a faked process.
_REAL_REEXEC = _bootstrap.reexec_in_utf8_mode


@pytest.fixture(autouse=True)
def _no_utf8_reexec(_floor_monkeypatch):
    """Keep ``main()`` and the ``__main__`` block from exec'ing over pytest.

    On a host whose locale names a legacy codeset the real function would
    replace the test process. Its crash hook for a set PYTHONPATH goes with the test.
    """
    _floor_monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    _floor_monkeypatch.setattr(_bootstrap, "reexec_in_utf8_mode", lambda: None)


# ── Helpers ──


def _venv_maps(monkeypatch):
    """Answer the install path's foreign-venv guard with "it maps".

    ``dep_sync.sync_or_reinstall`` refuses a venv serving a DIFFERENT checkout
    before it picks a branch, and it answers that by RUNNING the target
    interpreter — which these tests stub. Without this the guard's refusal would
    stand in for the outcome each test is actually asserting, and two of them
    would pass for the wrong reason. The guard itself is covered in
    test/test_dep_sync.py.
    """
    from kiro_crew import dep_sync

    monkeypatch.setattr(dep_sync, "installed_package_origin", lambda target: "<stub>")
    monkeypatch.setattr(dep_sync, "venv_not_mapped_to", lambda origin, repo: None)


def _fail_then_succeed(calls: list[str], sentinel):
    """Import stub failing with ModuleNotFoundError once, then succeeding."""

    def _import():
        calls.append("import")
        if len([c for c in calls if c == "import"]) == 1:
            raise ModuleNotFoundError("No module named 'defusedxml'", name="defusedxml")
        return sentinel

    return _import


# ── main() flow ──


def test_happy_path_never_spawns_pip(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(_bootstrap, "_import_cli", lambda: lambda: ran.append("cli"))
    monkeypatch.setattr(_bootstrap, "_self_heal", lambda missing: pytest.fail("heal must not run"))
    _bootstrap.main()
    assert ran == ["cli"]


def test_missing_dep_heals_once_and_retries(monkeypatch):
    calls: list[str] = []
    ran: list[str] = []
    monkeypatch.setattr(
        _bootstrap, "_import_cli", _fail_then_succeed(calls, lambda: ran.append("cli"))
    )
    monkeypatch.setattr(
        _bootstrap, "_self_heal", lambda missing: calls.append(f"heal:{missing}") or True
    )
    _bootstrap.main()
    assert calls == ["import", "heal:defusedxml", "import"]
    assert ran == ["cli"]


def test_heal_failure_exits_with_guidance(monkeypatch, capsys):
    def _always_fail():
        raise ModuleNotFoundError("No module named 'defusedxml'", name="defusedxml")

    monkeypatch.setattr(_bootstrap, "_import_cli", _always_fail)
    monkeypatch.setattr(_bootstrap, "_self_heal", lambda missing: False)
    with pytest.raises(SystemExit) as exc_info:
        _bootstrap.main()
    assert exc_info.value.code == 1
    # A heal that ran printed dep-sync's own step, which this line defers to; the
    # reinstall it names otherwise comes after stopping the gateway.
    assert capsys.readouterr().err.endswith(
        "Fix with the step a dep-sync line above names; with none named, stop the "
        "gateway and run: pip install -e <path to your Kiro Crew checkout>\n"
    )


def test_still_missing_after_heal_exits_without_looping(monkeypatch, capsys):
    """The heal is attempted exactly once — no retry loop."""
    imports: list[str] = []
    heals: list[str] = []

    def _always_fail():
        imports.append("import")
        raise ModuleNotFoundError("No module named 'defusedxml'", name="defusedxml")

    monkeypatch.setattr(_bootstrap, "_import_cli", _always_fail)
    monkeypatch.setattr(_bootstrap, "_self_heal", lambda missing: heals.append("heal") or True)
    with pytest.raises(SystemExit) as exc_info:
        _bootstrap.main()
    assert exc_info.value.code == 1
    assert imports == ["import", "import"]
    assert heals == ["heal"]
    assert "still failing" in capsys.readouterr().err


def test_slim_mcp_start_heals_a_missing_dep_and_retries(monkeypatch):
    """A stdio MCP server's slim start heals a stale install like the CLI does:
    the import fails before the server reads stdin, so one heal and a retry
    start it without ever importing the CLI."""
    from kiro_crew import mcp_entry

    calls: list[str] = []
    ran: list[str] = []
    monkeypatch.setattr(_bootstrap.sys, "argv", ["kirocrew", "mcp-guide"])
    load = _fail_then_succeed(calls, lambda: ran.append("server"))
    monkeypatch.setattr(mcp_entry, "slim_server", lambda argv: load())
    monkeypatch.setattr(
        _bootstrap, "_self_heal", lambda missing: calls.append(f"heal:{missing}") or True
    )
    monkeypatch.setattr(_bootstrap, "_import_cli", lambda: pytest.fail("CLI must not load"))
    _bootstrap.main()
    assert calls == ["import", "heal:defusedxml", "import"]
    assert ran == ["server"]


def test_module_entry_heals_a_slim_mcp_start_too(monkeypatch):
    """``python -OO -m kiro_crew mcp-<x>`` (how the gateway launches its chat
    servers) heals a stale install exactly as the console script does."""
    import runpy
    import sys

    from kiro_crew import (
        _llama_lib_path,
        _ssl_compat,
        desktop_stdio,
        inherited_signal_ignores,
        mcp_entry,
        platform_compat,
        stdlib_shadow,
    )

    for mod, name in (
        (desktop_stdio, "redirect_desktop_stdio"),
        (platform_compat, "ensure_utf8_console"),
        (_ssl_compat, "_ensure_ssl_certs"),
        (_llama_lib_path, "drop_inherited_lib_path"),
        (inherited_signal_ignores, "release_inherited_ignores"),
        (stdlib_shadow, "refuse_if_stdlib_shadowed"),
    ):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, lambda: None)
    calls: list[str] = []
    ran: list[str] = []
    monkeypatch.setattr(sys, "argv", ["-m", "mcp-guide"])
    load = _fail_then_succeed(calls, lambda: ran.append("server"))
    monkeypatch.setattr(mcp_entry, "slim_server", lambda argv: load())
    monkeypatch.setattr(
        _bootstrap, "_self_heal", lambda missing: calls.append(f"heal:{missing}") or True
    )
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("kiro_crew.__main__", run_name="__main__")
    assert exc_info.value.code == 0
    assert calls == ["import", "heal:defusedxml", "import"]
    assert ran == ["server"]


def test_slim_mcp_start_heal_failure_exits_with_guidance(monkeypatch, capsys):
    from kiro_crew import mcp_entry

    def _always_fail(argv):
        raise ModuleNotFoundError("No module named 'defusedxml'", name="defusedxml")

    monkeypatch.setattr(_bootstrap.sys, "argv", ["kirocrew", "mcp-guide"])
    monkeypatch.setattr(mcp_entry, "slim_server", _always_fail)
    monkeypatch.setattr(_bootstrap, "_self_heal", lambda missing: False)
    with pytest.raises(SystemExit) as exc_info:
        _bootstrap.main()
    assert exc_info.value.code == 1
    assert "pip install -e" in capsys.readouterr().err


def test_non_mcp_argv_takes_the_cli_path(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(_bootstrap.sys, "argv", ["kirocrew", "gateway"])
    monkeypatch.setattr(_bootstrap, "_import_cli", lambda: lambda: ran.append("cli"))
    try:
        _bootstrap.main()
    finally:
        gc.enable()  # `gateway` leaves it off for run() to turn back on after bind
    assert ran == ["cli"]


def test_the_port_check_imports_the_standard_library_only():
    """``main`` imports it before the CLI, so before any missing dependency can heal."""
    from kiro_crew import port_env

    tree = ast.parse(Path(port_env.__file__).read_text(encoding="utf-8"))
    roots = {a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    roots |= {str(n.module) for n in tree.body if isinstance(n, ast.ImportFrom)}
    assert {r.split(".")[0] for r in roots} <= set(sys.stdlib_module_names) | {"__future__"}


@pytest.mark.parametrize(
    "argv, gc_on_during_import",
    [
        pytest.param(["kirocrew", "gateway"], False, id="gateway"),
        pytest.param(["kirocrew", "status"], True, id="other-command"),
    ],
)
def test_gateway_imports_the_cli_with_cyclic_gc_off(monkeypatch, argv, gc_on_during_import):
    """Only ``gateway`` imports its module graph with GC off; boot turns it back on after bind."""
    seen: list[bool] = []

    def _import():
        seen.append(gc.isenabled())
        return lambda: None

    monkeypatch.setattr(_bootstrap.sys, "argv", argv)
    monkeypatch.setattr(_bootstrap, "_import_cli", _import)
    was_enabled = gc.isenabled()
    gc.enable()
    try:
        _bootstrap.main()
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()
    assert seen == [gc_on_during_import]


@pytest.mark.parametrize(
    "platform, code, path, gone",
    [("linux", errno.EPIPE, None, True), ("win32", errno.EINVAL, None, True)]
    + [("win32", errno.EINVAL, "C:\\x", False), ("linux", errno.EINVAL, None, False)],
)
def test_only_a_closed_pipe_write_means_its_reader_left(monkeypatch, platform, code, path, gone):
    """``OSError(errno.EPIPE, ...)`` is a BrokenPipeError; Windows reports that write as EINVAL,
    and an error about a path names its file."""
    monkeypatch.setattr(_bootstrap.sys, "platform", platform)
    assert _bootstrap._reader_gone(OSError(code, "Broken pipe or bad argument", path)) is gone


@pytest.mark.parametrize(
    "reader_left, printed, fails", [(False, "x", 2), (True, "x", 2), (True, "", 2), (True, "x", 1)]
)
def test_a_broken_pipe_ends_quietly_only_when_stdouts_own_reader_left(
    monkeypatch, tmp_path, reader_left, printed, fails
):
    """Another pipe breaks alike: it surfaces, and a reader still there gets what was printed."""
    read_end, write_end = os.pipe()
    if reader_left:
        os.close(read_end)
    exc = BrokenPipeError(errno.EPIPE, "Broken pipe")
    cli = mock.Mock(side_effect=exc)
    # A stderr whose write fails another way stays where it was (Windows' EINVAL is a catch-all).
    err_fd = os.open(tmp_path / "err", os.O_WRONLY | os.O_CREAT)
    flush = mock.Mock(side_effect=[OSError(errno.EINVAL, "Invalid argument")] * fails + [None])
    err = mock.Mock(fileno=mock.Mock(return_value=err_fd), flush=flush)
    monkeypatch.setattr(_bootstrap.sys, "stderr", err)
    with open(write_end, "w", encoding="utf-8") as stdout:
        monkeypatch.setattr(_bootstrap.sys, "stdout", stdout)
        print(printed, end="")
        with pytest.raises((BrokenPipeError, SystemExit)) as raised:
            _bootstrap.run_cli(cli)
    assert raised.value.code == 141 if reader_left else raised.value is exc
    os.write(err_fd, b"kept")
    os.close(err_fd)
    assert (tmp_path / "err").read_bytes() == b"kept"
    # A retry that goes through spares stderr Windows' no-byte write, which a reader may end on.
    assert err.fileno.called == (sys.platform == "win32" and fails == 2)
    if not reader_left:
        assert os.read(read_end, 64) == printed.encode()
        os.close(read_end)


def _exit_code(cli) -> object:
    """What ``run_cli(cli)`` ends with: 0 for a plain return, else the ``SystemExit`` code."""
    try:
        _bootstrap.run_cli(cli)
    except SystemExit as exc:
        return exc.code
    return 0


@pytest.mark.parametrize(
    "cli, code",
    [
        (lambda: None, 0),
        (lambda: print("answer"), "kirocrew: stdout is closed, so the output was lost"),
        (
            lambda: sys.stdout.buffer.write(b"answer"),
            "kirocrew: stdout is closed, so the output was lost",
        ),
        (lambda: (print("answer"), sys.exit(3)), 3),
        (
            lambda: input("Delete it? "),
            "kirocrew: stdout is closed, so the question cannot be shown",
        ),
    ],
    ids=["silent", "printed", "bytes", "own-status", "asks"],
)
def test_a_closed_stdout_loses_output_and_refuses_a_question(monkeypatch, cli, code) -> None:
    """The process cases in test_cli_entry_ends_cleanly.py, in process; both swaps are undone."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    ask = builtins.input
    assert _exit_code(cli) == code
    assert sys.stdout is None
    assert builtins.input is ask


@pytest.mark.skipif(sys.platform == "win32", reason="poll() on a pipe is POSIX")
@pytest.mark.parametrize("flush, code", [(False, 1), (True, 141)], ids=["at-exit", "midway"])
def test_a_gone_stderr_reader_leaves_nothing_to_fail_at_exit(monkeypatch, flush, code) -> None:
    def cli() -> None:
        print("bad", file=sys.stderr, flush=flush)
        sys.exit(1)

    read_end, write_end = os.pipe()
    os.close(read_end)
    with os.fdopen(write_end, "w") as err:
        monkeypatch.setattr(sys, "stderr", err)
        assert _exit_code(cli) == code
        err.flush()  # as CPython does at exit, where a failure makes the status 120


# ── _self_heal ──


def test_self_heal_refuses_outside_source_checkout(monkeypatch):
    monkeypatch.setattr(_bootstrap, "_source_checkout_root", lambda: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("pip must not run"))
    assert _bootstrap._self_heal("defusedxml") is False


def test_self_heal_runs_on_windows_through_the_dependency_only_path(monkeypatch, tmp_path):
    """Windows heals through the dependency-only path.

    The blanket skip was there because pip cannot replace the running
    ``kirocrew.exe`` — but a dependency install never touches that wrapper, and a
    missing dependency is the only thing that brings us here. Skipping left the
    platform whose users hit this most with nothing but a printed one-liner.
    """
    from kiro_crew import dep_sync

    monkeypatch.setattr(_bootstrap.sys, "platform", "win32")
    monkeypatch.setattr(_bootstrap, "_source_checkout_root", lambda: tmp_path)
    _venv_maps(monkeypatch)
    monkeypatch.setattr(
        dep_sync, "locked_console_scripts", lambda target: [r"C:\v\Scripts\kirocrew.exe"]
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("the reinstall must not run")
    )
    seen: dict = {}

    def _fake_sync(repo, target_py, emit=None, timeout=None):
        seen["repo"] = repo
        seen["timeout"] = timeout
        return 0

    monkeypatch.setattr(dep_sync, "sync", _fake_sync)
    assert _bootstrap._self_heal("defusedxml") is True
    assert seen["repo"] == tmp_path
    # The substitute is bounded too — an unbounded dependency install would hang
    # the console entry point with no way out.
    assert seen["timeout"] == _bootstrap._PIP_TIMEOUT_SECS


def test_retry_invalidates_import_caches(monkeypatch):
    """The just-installed package must be visible to the retry import."""
    calls: list[str] = []

    def _sentinel_cli() -> None:
        return None

    def _import():
        calls.append("import")
        if calls.count("import") == 1:
            raise ModuleNotFoundError("No module named 'defusedxml'", name="defusedxml")
        return _sentinel_cli

    monkeypatch.setattr(_bootstrap, "_import_cli", _import)
    monkeypatch.setattr(_bootstrap, "_self_heal", lambda missing: True)
    monkeypatch.setattr(
        _bootstrap.importlib, "invalidate_caches", lambda: calls.append("invalidate")
    )
    _bootstrap.main()
    assert calls == ["import", "invalidate", "import"]


def test_self_heal_runs_fixed_pip_argv(monkeypatch, tmp_path):
    """A full reinstall heals dependencies and satisfies its artifact contract."""
    from kiro_crew import dep_sync

    monkeypatch.setattr(_bootstrap.sys, "platform", "linux")
    monkeypatch.setattr(_bootstrap, "_source_checkout_root", lambda: tmp_path)
    _venv_maps(monkeypatch)
    monkeypatch.setattr(dep_sync, "locked_console_scripts", lambda target: [])
    script = tmp_path / "venv" / "bin" / "kirocrew"
    monkeypatch.setattr(dep_sync, "console_script_path", lambda target: script)
    seen: dict = {}

    def _fake_run(argv, **kwargs):
        if argv[1:3] == ["-m", "pip"]:
            seen["argv"] = argv
            seen["timeout"] = kwargs.get("timeout")
            script.parent.mkdir(parents=True)
            script.write_text("#!/bin/sh\n")
            script.chmod(0o755)
        elif argv[1:] == ["-I", "-X", "utf8", "-c", "import kiro_crew"]:
            seen["import_checked"] = True

        class _P:
            returncode = 0
            stdout = b""
            stderr = b""

        return _P()

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert _bootstrap._self_heal("defusedxml") is True
    assert seen["argv"][1:] == ["-m", "pip", "install", "-e", str(tmp_path), "--quiet"]
    assert seen["timeout"] == _bootstrap._PIP_TIMEOUT_SECS
    assert seen["import_checked"] is True


def test_self_heal_reports_pip_failure(monkeypatch, tmp_path):
    from kiro_crew import dep_sync

    monkeypatch.setattr(_bootstrap.sys, "platform", "linux")  # POSIX heal path
    monkeypatch.setattr(_bootstrap, "_source_checkout_root", lambda: tmp_path)
    _venv_maps(monkeypatch)
    monkeypatch.setattr(dep_sync, "locked_console_scripts", lambda target: [])

    def _fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs.get("timeout"))

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert _bootstrap._self_heal("defusedxml") is False


def test_self_heal_output_stays_ascii(monkeypatch, tmp_path, capsys):
    """Every line this module prints must survive a cp1252 pipe.

    The heal now relays pip's output and filesystem paths, neither of which is
    ASCII by nature, and it prints before ensure_utf8_console() has run.
    """
    from kiro_crew import dep_sync

    monkeypatch.setattr(_bootstrap.sys, "platform", "linux")
    monkeypatch.setattr(_bootstrap, "_source_checkout_root", lambda: tmp_path)
    _venv_maps(monkeypatch)
    monkeypatch.setattr(dep_sync, "locked_console_scripts", lambda target: [])

    def _fake_run(argv, **kwargs):
        class _P:
            returncode = 1
            stdout = b""
            stderr = "pip a\u00e9choue \u2014 pas de distribution".encode()

        return _P()

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert _bootstrap._self_heal("defusedxml") is False
    err = capsys.readouterr().err
    assert err  # the failure was reported, not swallowed
    err.encode("ascii")  # raises UnicodeEncodeError if anything slipped through


# ── _source_checkout_root ──


def test_source_checkout_root_detects_this_repo():
    """Running from the repo's own tree, the root must resolve here."""
    root = _bootstrap._source_checkout_root()
    assert root is not None
    assert (root / "setup.cfg").is_file()
    assert Path(_bootstrap.__file__).is_relative_to(root)


# ── console_scripts targets ──


def test_every_console_script_target_resolves():
    """Every ``console_scripts`` target must name a module that exists.

    Packaging metadata is not imported by the suite, so a target left behind by
    a deleted module passes every other gate and fails only in a user's shell:
    pip still writes the shim onto PATH, and running it raises
    ModuleNotFoundError. ``find_spec`` is used rather than a real import so the
    check stays free of import side effects.
    """
    root = _bootstrap._source_checkout_root()
    assert root is not None
    cfg = ConfigParser()
    cfg.read(root / "setup.cfg", encoding="utf-8")
    entries = [
        line.strip()
        for line in cfg["options.entry_points"]["console_scripts"].splitlines()
        if line.strip()
    ]
    assert entries, "setup.cfg declares no console scripts"
    for entry in entries:
        script, _, target = entry.partition("=")
        module = target.strip().partition(":")[0]
        try:
            spec = importlib.util.find_spec(module)
        except ModuleNotFoundError:
            spec = None
        assert (
            spec is not None
        ), f"console script {script.strip()!r} names missing module {module!r}"


# ── UTF-8 mode re-exec ──

_EXE = "/venv/bin/python3"
_ORIG_ARGV = [_EXE, "-OO", "-m", "kiro_crew", "gateway"]
_REEXEC = [_EXE.encode(), b"-X", b"utf8", b"-OO", b"-m", b"kiro_crew", b"gateway"]


def _fake_process(
    monkeypatch,
    tmp_path,
    *,
    utf8_mode=0,
    fsenc="iso8859-1",
    os_name="posix",
    environ=None,
    frozen=False,
    cmdline=b"python3\0-OO\0-m\0kiro_crew\0gateway\0",
    orig_argv=None,
    argv=("kiro_crew", "gateway"),
):
    """Stand in ``_bootstrap``'s ``sys``, ``os`` and cmdline; return execv calls and env."""
    execs: list[tuple[str, list[bytes]]] = []
    env = {} if environ is None else environ
    fake_sys = SimpleNamespace(
        flags=SimpleNamespace(utf8_mode=utf8_mode),
        getfilesystemencoding=lambda: fsenc,
        executable=_EXE,
        orig_argv=list(_ORIG_ARGV if orig_argv is None else orig_argv),
        argv=list(argv),
    )
    if frozen:
        fake_sys.frozen = True
    fake_os = SimpleNamespace(
        name=os_name,
        environ=env,
        fsencode=os.fsencode,
        execv=lambda path, argv: execs.append((path, argv)),
    )
    cmdline_file = tmp_path / "cmdline"
    if cmdline is not None:
        cmdline_file.write_bytes(cmdline)
    monkeypatch.setattr(_bootstrap, "sys", fake_sys)
    monkeypatch.setattr(_bootstrap, "os", fake_os)
    monkeypatch.setattr(_bootstrap, "_CMDLINE", str(cmdline_file))
    return execs, env


@pytest.mark.parametrize("fsenc", ["iso8859-1", "euc_jp", "ISO-8859-15"])
def test_legacy_locale_reexecs_in_utf8_mode_with_the_same_argv(monkeypatch, tmp_path, fsenc):
    execs, env = _fake_process(monkeypatch, tmp_path, fsenc=fsenc)
    _REAL_REEXEC()
    assert execs == [(_EXE, _REEXEC)]
    assert env["PYTHONUTF8"] == "1"


def test_reexec_hands_back_the_argv_bytes_unchanged(monkeypatch, tmp_path):
    """UTF-8 argument bytes reach the successor as given, whatever the codec."""
    arg = "日本語 🎉".encode()
    execs, _env = _fake_process(
        monkeypatch,
        tmp_path,
        fsenc="euc_jp",
        cmdline=b"python3\0/venv/bin/kirocrew\0" + arg + b"\0",
        # What EUC-JP made of those bytes: not what the successor must get.
        orig_argv=[_EXE, "/venv/bin/kirocrew", "\udce6\x97"],
    )
    _REAL_REEXEC()
    assert execs == [(_EXE, [_EXE.encode(), b"-X", b"utf8", b"/venv/bin/kirocrew", arg])]


def test_reexec_without_proc_falls_back_to_orig_argv(monkeypatch, tmp_path):
    execs, _env = _fake_process(monkeypatch, tmp_path, cmdline=None)
    _REAL_REEXEC()
    assert execs == [(_EXE, _REEXEC)]


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"fsenc": "utf-8"}, id="utf8-locale"),
        pytest.param({"fsenc": "UTF8"}, id="utf8-alias"),
        pytest.param({"utf8_mode": 1}, id="already-utf8-mode"),
        pytest.param({"environ": {"PYTHONUTF8": "1"}}, id="pythonutf8-inherited"),
        pytest.param({"os_name": "nt"}, id="windows"),
        pytest.param({"frozen": True}, id="frozen"),
        pytest.param({"argv": ("kirocrew", "mcp-core")}, id="mcp-stdio-server"),
    ],
)
def test_no_reexec_outside_a_legacy_posix_locale(monkeypatch, tmp_path, kwargs):
    execs, _env = _fake_process(monkeypatch, tmp_path, **kwargs)
    _REAL_REEXEC()
    assert execs == []


def test_failed_reexec_keeps_running(monkeypatch, tmp_path):
    _execs, env = _fake_process(monkeypatch, tmp_path)

    def _refuse(path, argv):
        raise PermissionError(path)

    monkeypatch.setattr(_bootstrap.os, "execv", _refuse)
    _REAL_REEXEC()
    assert env["PYTHONUTF8"] == "1"


def test_main_releases_ignores_then_reexecs_before_anything_else(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(_bootstrap, "release_inherited_ignores", lambda: calls.append("release"))
    monkeypatch.setattr(_bootstrap, "reexec_in_utf8_mode", lambda: calls.append("reexec"))
    monkeypatch.setattr(_bootstrap, "redirect_desktop_stdio", lambda: calls.append("stdio"))
    monkeypatch.setattr(_bootstrap, "_import_cli", lambda: lambda: calls.append("cli"))
    _bootstrap.main()
    assert calls[:3] == ["release", "reexec", "stdio"]
    assert calls[-1] == "cli"


def test_short_proc_cmdline_falls_back_to_orig_argv(monkeypatch, tmp_path):
    """An empty or truncated ``/proc`` read never drops arguments from the exec."""
    execs, _env = _fake_process(monkeypatch, tmp_path, cmdline=b"python3\0-OO\0")
    _REAL_REEXEC()
    assert execs == [(_EXE, _REEXEC)]


def test_reexec_runs_inside_kept_across_exec(monkeypatch, tmp_path):
    """The successor gets back the SIGTERM ignore this process released."""
    import contextlib

    events: list[str] = []

    @contextlib.contextmanager
    def _kept():
        events.append("enter")
        yield ()
        events.append("exit")

    execs, _env = _fake_process(monkeypatch, tmp_path)
    monkeypatch.setattr(_bootstrap, "kept_across_exec", _kept)
    monkeypatch.setattr(
        _bootstrap.os, "execv", lambda path, argv: events.append("exec") or execs.append(1)
    )
    _REAL_REEXEC()
    assert events == ["enter", "exec", "exit"]
