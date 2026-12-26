"""Under a dynamic loader every helper starts with the loader start the gateway had.

A runtime that starts Python as ``ld-linux-x86-64.so.2 --library-path <libs> python``
can keep shared libraries its interpreter finds only through that ``--library-path``
(the ctypes extension's ``libffi``, say). ``supervised_tree`` reads that start once, at
import (``_LOADER_START``), and every helper (the spawn shim, the process-group
supervisors, the namespace probe and launcher) starts with it: the self-exec'd ones by
``/proc/self/exe``, the launcher and probe by ``/proc/<this pid>/exe``. With no loader
start each head is exactly today's one interpreter. These cases record a loader start
by hand and read each start's argv; ``test_loader_started_interpreter.py`` runs the
real processes.
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import sys
from pathlib import Path

import pytest

from kiro_crew import kiro_prerequisite, sandbox, sandbox_probe, sandbox_spawn, supervised_tree
from kiro_crew.acp.install_removed import is_own_install_removed
from kiro_crew.apps.backend_sdk import children, spawn
from kiro_crew.platform_compat import _is_root_owned_path
from kiro_crew.session_pid import (
    _argv_tokens,
    _is_orphan_mcp,
    _sandbox_launcher_wrapped_argv,
    _without_dynamic_loader,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="a dynamic loader start is Linux's")

_LIBS = "/farm/lib"


@pytest.fixture
def program(tmp_path: Path) -> str:
    """A runtime's interpreter the test owns, outside any virtual environment."""
    path = tmp_path / "cache" / "bin" / "python3.12"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    return str(path)


def _cmdline(*tokens: str) -> bytes:
    """``/proc/<pid>/cmdline`` of *tokens*: each followed by a NUL."""
    return b"".join(os.fsencode(token) + b"\0" for token in tokens)


@pytest.fixture
def under_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str) -> tuple[str, str]:
    """This process recorded as started by a loader with ``--library-path /farm/lib``.

    ``/proc/self/exe`` is a symlink to a loader file the test owns, so the base reads the
    same loader as this one does. Returns ``(loader path, program)``.
    """
    loader = tmp_path / "ld-linux-x86-64.so.2"
    loader.write_bytes(b"loader")
    running = tmp_path / "exe"
    running.symlink_to(loader)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    monkeypatch.setattr(
        supervised_tree,
        "_LOADER_START",
        (str(loader), ("--library-path", _LIBS), program, program),
        raising=False,
    )
    monkeypatch.setattr(supervised_tree, "_ARGV0_FILE", "", raising=False)
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    return str(loader), program


def _self_head(program: str) -> list[str]:
    return [supervised_tree._RUNNING_PROGRAM, "--library-path", _LIBS, program]


# ── reading the loader start ──


@linux_only
def test_the_library_path_is_carried_without_empty_entries_and_argv0_is_dropped(
    tmp_path: Path, program: str
) -> None:
    farm = tmp_path / "farm" / "bin" / "python3.12"
    farm.parent.mkdir(parents=True)
    farm.symlink_to(program)
    raw = _cmdline(
        "/lib64/ld-linux-x86-64.so.2",
        "--library-path",
        "/a:;/b;",
        "--argv0",
        str(farm),
        str(farm),
        "-B",
        "-m",
        "kiro_crew",
    )
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") == (
        "/l/ld.so",
        ("--library-path", "/a:/b"),
        os.path.realpath(program),
        str(farm),
    )


@linux_only
def test_an_empty_library_path_is_carried_empty(program: str) -> None:
    raw = _cmdline("/l/ld.so", "--library-path", "", program, "-c", "")
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") == (
        "/l/ld.so",
        ("--library-path", ""),
        program,
        program,
    )


@linux_only
@pytest.mark.parametrize(
    "options",
    [
        ["--library-path", "/a", "--library-path", ""],
        ["--library-path", "/a", "--library-path", ":"],
    ],
    ids=["library-path", "library-path-of-empty-entries"],
)
def test_an_empty_last_value_is_carried_so_it_still_overrides_the_earlier_one(
    program: str, options: list[str]
) -> None:
    raw = _cmdline("/l/ld.so", *options, program)
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") == (
        "/l/ld.so",
        (*options[:-1], ""),
        program,
        program,
    )


@linux_only
def test_the_other_options_are_carried_as_written(program: str) -> None:
    raw = _cmdline(
        "/l/ld.so",
        "--inhibit-cache",
        "--glibc-hwcaps-mask",
        "x86-64-v3",
        "--",
        program,
    )
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") == (
        "/l/ld.so",
        ("--inhibit-cache", "--glibc-hwcaps-mask", "x86-64-v3"),
        program,
        program,
    )


@linux_only
@pytest.mark.parametrize(
    "options",
    [
        ["--library-path", "/a", "--preload", "{tmp}/a.so"],
        ["--audit", "{tmp}/a.so"],
        ["--preload", ""],
    ],
    ids=["preload", "audit", "empty-preload"],
)
def test_a_preload_or_audit_records_no_loader_start(
    tmp_path: Path, program: str, options: list[str]
) -> None:
    raw = _cmdline("/l/ld.so", *(option.format(tmp=tmp_path) for option in options), program)
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") is None


@linux_only
@pytest.mark.parametrize(
    "options",
    [
        ["--library-path", "rel/lib:/a"],
        ["--library-path", "/a;rel/lib"],
        ["--library-path", "/a:/opt/rt/${LIB}"],
        ["--glibc-hwcaps-prepend", "x86-64-v3$$"],
        ["--glibc-hwcaps-prepend", "../../x"],
        ["--list"],
        ["--library-path"],
    ],
    ids=[
        "relative-entry",
        "relative-entry-after-semicolon",
        "dollar-token-library-path",
        "dollar-hwcaps-prepend",
        "slash-hwcaps-prepend",
        "unknown-option",
        "no-value",
    ],
)
def test_a_value_a_helper_cannot_repeat_records_no_loader_start(
    program: str, options: list[str]
) -> None:
    raw = _cmdline("/l/ld.so", *options, *([program] if options[-1] != "--library-path" else []))
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") is None


@linux_only
def test_a_relative_or_missing_program_records_no_loader_start() -> None:
    assert supervised_tree._parse_loader_start(_cmdline("/l/ld.so", "bin/python3"), "/l") is None
    assert (
        supervised_tree._parse_loader_start(_cmdline("/l/ld.so", "--inhibit-cache"), "/l") is None
    )


@linux_only
def test_a_program_beside_pyvenv_cfg_records_no_loader_start(tmp_path: Path) -> None:
    venv_python = tmp_path / "venv" / "bin" / "python3"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"")
    (tmp_path / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    raw = _cmdline("/l/ld.so", "--library-path", "/a", str(venv_python))
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") is None


@linux_only
@pytest.mark.parametrize("linked", [False, True], ids=["dollar-in-path", "dollar-after-resolving"])
def test_a_program_path_with_a_dollar_records_no_loader_start(tmp_path: Path, linked: bool) -> None:
    program = tmp_path / "rt$$" / "bin" / "python3.12"
    program.parent.mkdir(parents=True)
    program.write_bytes(b"")
    given = program
    if linked:
        given = tmp_path / "python3.12"
        given.symlink_to(program)
    raw = _cmdline("/l/ld.so", "--library-path", "/a", str(given))
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") is None


def _root_owned_program() -> str:
    """``env``'s file, when root owns it down its whole path and this account is not root."""
    found = shutil.which("env")
    program = os.path.realpath(found) if found else ""
    if not program or os.geteuid() == 0 or not _is_root_owned_path(program):
        pytest.skip("needs an env that root owns down its whole path, run by another account")
    return program


@linux_only
def test_a_root_owned_program_carries_no_library_value_the_account_can_write(
    tmp_path: Path,
) -> None:
    program = _root_owned_program()
    library = tmp_path / "lib"
    library.mkdir()
    raw = _cmdline("/l/ld.so", "--library-path", str(library), program)
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") is None


@linux_only
def test_a_root_owned_program_carries_a_root_owned_library_path() -> None:
    program = _root_owned_program()
    folder = os.path.dirname(program)
    raw = _cmdline("/l/ld.so", "--library-path", folder, program)
    assert supervised_tree._parse_loader_start(raw, "/l/ld.so") == (
        "/l/ld.so",
        ("--library-path", folder),
        program,
        program,
    )


@linux_only
def test_off_a_loader_no_loader_start_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interpreter = tmp_path / "python3.12"
    interpreter.write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(interpreter)
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    assert supervised_tree._read_loader_start() is None


# ── the two heads ──


def test_with_no_loader_start_each_head_is_todays_one_interpreter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervised_tree, "_LOADER_START", None, raising=False)
    assert supervised_tree.supervisor_interpreter_prefix() == [
        supervised_tree.supervisor_interpreter()
    ]
    assert supervised_tree.running_interpreter_prefix() == [
        supervised_tree.running_interpreter_path()
    ]


@linux_only
def test_under_a_loader_start_the_heads_repeat_it(under_loader: tuple[str, str]) -> None:
    _loader, program = under_loader
    assert supervised_tree.supervisor_interpreter_prefix() == _self_head(program)
    assert supervised_tree.running_interpreter_prefix() == [
        f"/proc/{os.getpid()}/exe",
        "--library-path",
        _LIBS,
        program,
    ]


# ── each start site ──


@linux_only
def test_the_spawn_shim_starts_with_the_loader_start(under_loader: tuple[str, str]) -> None:
    _loader, program = under_loader
    shim = list(sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL))
    assert shim[:8] == [*_self_head(program), "-I", "-S", "-c", sandbox._SPAWN_SHIM_CODE]


@linux_only
def test_the_process_group_supervisor_starts_with_the_loader_start(
    under_loader: tuple[str, str],
) -> None:
    _loader, program = under_loader
    argv = supervised_tree.supervisor_argv(
        ["/bin/true"], control_fd=5, stop_grace=FALLBACK_TIMEOUT_SECS
    )
    assert argv[:8] == [*_self_head(program), "-I", "-S", "-c", supervised_tree.SUPERVISOR_CODE]


@linux_only
@pytest.mark.skipif(
    not supervised_tree.can_stop_a_tree(), reason="the kiro-cli supervisor needs a Linux pidfd"
)
def test_the_one_shot_kiro_cli_supervisor_keeps_its_flags_under_the_loader_start(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _loader, program = under_loader
    seen: list[list[str]] = []

    async def captured(*argv: str, **_kwargs: object) -> None:
        seen.append(list(argv))

    monkeypatch.setattr(kiro_prerequisite, "create_subprocess_limited", captured)
    asyncio.run(kiro_prerequisite.spawn_supervised_oneshot(["/bin/true"], env={}))
    assert seen and seen[0][:7] == [*_self_head(program), "-I", "-S", "-c"]
    assert seen[0][7] == kiro_prerequisite._PROCESS_GROUP_SUPERVISOR_CODE


@linux_only
def test_the_kiro_cli_probe_supervisor_keeps_its_flags_under_the_loader_start(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _loader, program = under_loader
    seen: list[list[str]] = []

    async def unwrapped(argv, *, env, **_kwargs):
        return list(argv), env, None

    async def captured(*argv: str, **_kwargs: object) -> None:
        seen.append(list(argv))
        raise OSError(errno.ENOENT, "captured")

    monkeypatch.setattr(kiro_prerequisite, "_prepare_sandboxed_spawn", unwrapped)
    monkeypatch.setattr(kiro_prerequisite.asyncio, "create_subprocess_exec", captured)
    asyncio.run(
        kiro_prerequisite._run_process("/bin/true", [], env={}, timeout_secs=FALLBACK_TIMEOUT_SECS)
    )
    assert seen and seen[0][:7] == [*_self_head(program), "-I", "-S", "-c"]
    assert seen[0][7] == kiro_prerequisite._PROCESS_GROUP_SUPERVISOR_CODE


@linux_only
def test_the_app_child_supervisor_starts_with_the_loader_start(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _loader, program = under_loader
    seen: list[list[str]] = []

    async def unwrapped(argv, mode, *, env, **_options):
        return list(argv), dict(env), None

    async def captured(*argv: str, **_kwargs: object) -> None:
        seen.append(list(argv))
        raise OSError(errno.ENOENT, "captured")

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", unwrapped)
    monkeypatch.setattr(sandbox, "create_subprocess_limited", captured)
    with pytest.raises(OSError, match="captured"):
        asyncio.run(
            children._launch(
                "loader-app",
                ["/bin/true"],
                mode="strict",
                env={},
                strip_python_env=False,
                cwd=None,
                masks=spawn.SpawnMasks(hidden=()),
                merge_stderr=False,
                has_input=False,
                stop_grace=0,
                source="app_context",
            )
        )
    assert seen and seen[0][:7] == [*_self_head(program), "-I", "-S", "-c"]
    assert seen[0][7] == children._SUPERVISOR_CODE


@linux_only
def test_the_namespace_probe_starts_with_the_gateways_loader_by_pid(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _loader, program = under_loader
    seen: list[list[str]] = []

    def captured(argv: list[str], **_kwargs: object) -> None:
        seen.append(list(argv))
        raise OSError(errno.EAGAIN, "captured")

    monkeypatch.setattr(sandbox_probe.subprocess, "Popen", captured)
    sandbox_probe._probe_unshare_via_spawn()
    head = [f"/proc/{os.getpid()}/exe", "--library-path", _LIBS, program]
    assert seen == [[*head, "-I", "-S", "-c", seen[0][-1]]]
    assert seen[0][-1] == sandbox_probe._PROBE_SHIM_CODE


@pytest.fixture
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home of its own, so the launcher's run folder touches no real one."""
    home = (tmp_path / "crew").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@linux_only
def test_a_launcher_built_while_the_loader_file_is_in_place_runs_the_gateways_loader_by_pid(
    under_loader: tuple[str, str], data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wrap built the launcher while the loader file was in place; an update then
    removed that file before the launcher started. The head names the loader this process
    runs by its pid, which the removal leaves running, and the spawn still records it."""
    loader, program = under_loader
    head = [f"/proc/{os.getpid()}/exe", "--library-path", _LIBS, program]
    assert supervised_tree.running_interpreter_prefix() == head
    argv = sandbox.namespace_argv(["/usr/local/bin/kiro-cli", "acp"], "standard")
    script = sandbox._launcher_script_of(argv)
    try:
        assert argv[:7] == [*head, "-I", "-S", script]
        assert os.path.basename(script).startswith("kirocrew_sandbox_")
        Path(loader).unlink()
        assert supervised_tree.running_interpreter_prefix() == head
        cmdline = b"\0".join(os.fsencode(token) for token in argv)
        assert _sandbox_launcher_wrapped_argv(_argv_tokens(cmdline)) == [
            b"/usr/local/bin/kiro-cli",
            b"acp",
        ]
        monkeypatch.setattr(sandbox_spawn, "_NAMESPACE_LAUNCHERS", {})
        sandbox.remember_namespace_launcher(os.getpid(), argv, script)
        assert list(sandbox_spawn._NAMESPACE_LAUNCHERS) == [os.getpid()]
    finally:
        os.unlink(script)


@linux_only
def test_once_the_loader_file_is_replaced_the_launcher_runs_that_loader_by_the_gateways_pid(
    under_loader: tuple[str, str], data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update replaced the loader: this process still runs the old file, which the
    kernel's ``/proc/self/exe`` keeps naming, and the path names the new one. The launcher
    runs the old file by this process's pid, with the same options and program, and its
    readers still know it."""
    loader, program = under_loader
    old = Path(loader).parent / "old" / "ld-linux-x86-64.so.2"
    old.parent.mkdir()
    old.write_bytes(Path(loader).read_bytes())
    running = Path(supervised_tree._RUNNING_PROGRAM)
    running.unlink()
    running.symlink_to(old)
    Path(loader).write_bytes(b"another loader")
    head = [f"/proc/{os.getpid()}/exe", "--library-path", _LIBS, program]
    assert supervised_tree.running_interpreter_prefix() == head
    argv = sandbox.namespace_argv(["/usr/local/bin/kiro-cli", "acp"], "standard")
    script = sandbox._launcher_script_of(argv)
    try:
        assert argv[:7] == [*head, "-I", "-S", script]
        cmdline = b"\0".join(os.fsencode(token) for token in argv)
        wrapped = [b"/usr/local/bin/kiro-cli", b"acp"]
        assert _sandbox_launcher_wrapped_argv(_argv_tokens(cmdline)) == wrapped
        assert _is_orphan_mcp(cmdline)
        monkeypatch.setattr(sandbox_spawn, "_NAMESPACE_LAUNCHERS", {})
        sandbox.remember_namespace_launcher(os.getpid(), argv, script)
        assert list(sandbox_spawn._NAMESPACE_LAUNCHERS) == [os.getpid()]
        empty = _cmdline(argv[0], "--library-path", "", *argv[3:])
        assert _sandbox_launcher_wrapped_argv(_argv_tokens(empty)) == wrapped
        off_a_loader = [b"/proc/42/exe", b"-I", b"-S", b"s.py", b"kiro-cli"]
        assert _without_dynamic_loader(off_a_loader) == off_a_loader
    finally:
        os.unlink(script)


@linux_only
def test_a_launcher_built_before_the_loader_file_was_replaced_is_still_recorded(
    under_loader: tuple[str, str], data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wrap built the launcher; an update then replaced the loader before the spawn
    recorded it. The head names the loader by this pid both times, so the record still
    matches."""
    loader, program = under_loader
    argv = sandbox.namespace_argv(["/usr/local/bin/kiro-cli", "acp"], "standard")
    script = sandbox._launcher_script_of(argv)
    try:
        old = Path(loader).parent / "old" / "ld-linux-x86-64.so.2"
        old.parent.mkdir()
        old.write_bytes(Path(loader).read_bytes())
        running = Path(supervised_tree._RUNNING_PROGRAM)
        running.unlink()
        running.symlink_to(old)
        Path(loader).write_bytes(b"another loader")
        assert supervised_tree.running_interpreter_prefix() == [
            f"/proc/{os.getpid()}/exe",
            "--library-path",
            _LIBS,
            program,
        ]
        monkeypatch.setattr(sandbox_spawn, "_NAMESPACE_LAUNCHERS", {})
        sandbox.remember_namespace_launcher(os.getpid(), argv, script)
        assert list(sandbox_spawn._NAMESPACE_LAUNCHERS) == [os.getpid()]
        monkeypatch.setattr(sandbox_spawn, "_NAMESPACE_LAUNCHERS", {})
        other = ["/nonexistent/bin/python3", "-I", "-S", script, "/usr/local/bin/kiro-cli"]
        sandbox.remember_namespace_launcher(os.getpid(), other, script)
        assert sandbox_spawn._NAMESPACE_LAUNCHERS == {}
    finally:
        os.unlink(script)


@linux_only
def test_the_launcher_script_is_found_after_a_loader_head() -> None:
    argv = ["/proc/42/exe", "--library-path", "/a", "/p/python3.12", "-I", "-S"]
    assert sandbox._launcher_script_of([*argv, "/run/l.py", "kiro-cli"]) == "/run/l.py"


# ── the readers of a start ──


@linux_only
def test_a_shim_start_under_the_loader_reads_as_a_removed_install(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gone = str(tmp_path / "0.14.1.1" / "bin" / "python3.12")
    monkeypatch.setattr(sys, "executable", gone)
    # The version folder the loader start named is gone; the program it resolved to is not.
    loader, options, program, _given = supervised_tree._LOADER_START
    monkeypatch.setattr(supervised_tree, "_LOADER_START", (loader, options, program, gone))
    cmd = [*sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL), "/bin/true"]
    with pytest.raises(FileNotFoundError) as caught:
        sandbox._fail_as_a_removed_interpreter(cmd)
    assert caught.value.filename == gone
    assert sandbox._is_transient_interpreter_enoent(caught.value, cmd) is True
    # A user's command that starts with the same program, without the loader head, is
    # not the shim's start: its ENOENT is its own.
    users = [under_loader[1], "-I", "-S", "-c", "pass"]
    sandbox._fail_as_a_removed_interpreter(users)
    assert sandbox._is_transient_interpreter_enoent(caught.value, users) is False


@linux_only
def test_an_argv0_label_that_names_no_file_does_not_read_as_a_removed_install(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``ld.so --argv0 <label>`` makes ``sys.executable`` the label, which need not name a
    file; the program the loader start names is still there, so the shim's start goes ahead."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "label"))
    cmd = [*sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL), "/bin/true"]
    assert cmd[:4] == _self_head(under_loader[1])
    sandbox._fail_as_a_removed_interpreter(cmd)
    unnamed = FileNotFoundError(errno.ENOENT, "x")
    assert sandbox._is_transient_interpreter_enoent(unnamed, cmd) is False
    assert not is_own_install_removed(unnamed)


@linux_only
def test_a_bare_argv0_label_not_on_path_keeps_the_shim_and_the_removed_install_check(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``ld.so --argv0 <name>`` with a bare name on no ``PATH`` folder leaves
    ``sys.executable`` empty. The starts read the loader start alone, so the shim, the
    removed-install check and the namespace probe run; with no loader start recorded, an
    empty ``sys.executable`` turns the shim and the spawn probe off."""
    loader, program = under_loader
    gone = str(tmp_path / "0.14.1.1" / "bin" / "python3.12")
    monkeypatch.setattr(sys, "executable", "")
    monkeypatch.setattr(supervised_tree, "_ARGV0_FILE", "")
    monkeypatch.setattr(
        supervised_tree, "_LOADER_START", (loader, ("--library-path", _LIBS), program, gone)
    )
    cmd = [*sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL), "/bin/true"]
    assert cmd[:4] == _self_head(program)
    with pytest.raises(FileNotFoundError) as caught:
        sandbox._fail_as_a_removed_interpreter(cmd)
    assert caught.value.filename == gone
    assert sandbox._is_transient_interpreter_enoent(caught.value, cmd) is True
    assert is_own_install_removed(caught.value)
    unnamed_path = FileNotFoundError(errno.ENOENT, "x", "")
    assert sandbox._is_transient_interpreter_enoent(unnamed_path, cmd) is False
    seen: list[list[str]] = []

    def captured(argv: list[str], **_kwargs: object) -> None:
        seen.append(list(argv))
        raise OSError(errno.EAGAIN, "captured")

    monkeypatch.setattr(sandbox_probe.subprocess, "Popen", captured)
    sandbox_probe._probe_unshare_via_spawn()
    head = [f"/proc/{os.getpid()}/exe", "--library-path", _LIBS, program]
    assert seen == [[*head, "-I", "-S", "-c", sandbox_probe._PROBE_SHIM_CODE]]

    monkeypatch.setattr(supervised_tree, "_LOADER_START", None)
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    monkeypatch.setattr(sandbox, "_SHIM_UNAVAILABLE_LOGGED", False)
    monkeypatch.setattr(sandbox_probe, "_probe_spawn_unavailable_logged", False)
    assert sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL) == ()
    assert sandbox_probe._probe_unshare_via_spawn() is None


@linux_only
@pytest.mark.parametrize("removed", ["program", "argv0-file", "resolved-program"])
def test_under_a_loader_start_the_path_that_is_gone_reads_as_the_removed_install(
    under_loader: tuple[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, removed: str
) -> None:
    """Under a loader start the program as given, the file it resolves to (which the
    helpers start) and an ``--argv0`` label that named a file at start-up each read as a
    removed install once gone, and the error names the one that is gone."""
    gone = str(tmp_path / "0.14.1.1" / "bin" / "python3.12")
    kept = tmp_path / "bin" / "kiro-crew"
    kept.parent.mkdir()
    kept.write_bytes(b"")
    loader, options, program, _given = supervised_tree._LOADER_START
    resolved, given, label = {
        "program": (program, gone, str(kept)),
        "argv0-file": (program, program, gone),
        "resolved-program": (gone, program, program),
    }[removed]
    monkeypatch.setattr(sys, "executable", label)
    monkeypatch.setattr(supervised_tree, "_ARGV0_FILE", "" if label == given else label)
    monkeypatch.setattr(supervised_tree, "_LOADER_START", (loader, options, resolved, given))
    cmd = [*sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL), "/bin/true"]
    with pytest.raises(FileNotFoundError) as caught:
        sandbox._fail_as_a_removed_interpreter(cmd)
    assert caught.value.filename == gone
    assert sandbox._is_transient_interpreter_enoent(caught.value, cmd) is True
    assert is_own_install_removed(caught.value)
    present = str(kept) if removed == "program" else program
    assert not is_own_install_removed(FileNotFoundError(errno.ENOENT, "x", present))
