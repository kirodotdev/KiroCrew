"""The supervisor (``browser_harness/supervisor.py``) without a browser: status shape,
the helper allowlist, the IPC leaves, the DevTools port probe and the worker protocol.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX

from kiro_crew import sandbox_leaves, sandbox_precreate
from kiro_crew.browser_harness import (
    HARNESS_VERSION,
    chromium_stderr,
    helper_worker,
    local_network,
    supervisor,
)
from kiro_crew.browser_harness.relay import RelayClosed
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.security import paths_lists
from kiro_crew.testing.wait import async_wait_until, await_until

try:
    from kiro_crew.browser_harness import user_browser_proof
except ImportError:  # prove.py's run with the fix reverted
    user_browser_proof = None  # type: ignore[assignment]


def _held_outside_the_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every port a fake ``DevToolsActivePort`` names is held outside the agent's sandbox."""
    if user_browser_proof is not None:
        monkeypatch.setattr(user_browser_proof, "listener_refusal", lambda *_: "")


#: The cases that start a real interpreter share one worker under ``-n auto --dist
#: loadgroup``, so they never cold-start interpreters side by side.
_REAL_INTERPRETER = pytest.mark.xdist_group(name="browser_harness_supervisor_interpreter")


@pytest.fixture
def short_home() -> Any:
    """A data home short enough for the daemon's AF_UNIX socket path.

    pytest's ``tmp_path`` is deeper than :data:`supervisor._MAX_SOCKET_PATH` allows,
    and the supervisor refuses such a home rather than relocating the socket.
    """
    base = None if sys.platform == "win32" else "/tmp"
    home = Path(tempfile.mkdtemp(prefix="kc", dir=base))
    try:
        yield home
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_the_hidden_leaves_are_spelled_the_same_in_every_fence() -> None:
    for leaf in (supervisor.IPC_LEAF, supervisor.PROFILE_LEAF):
        assert leaf in sandbox_leaves._CREW_HIDDEN_LEAVES, leaf
        assert leaf in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES, leaf
        assert leaf in paths_lists._CREW_SECRET_LEAVES, leaf
    assert supervisor.IPC_LEAF == "browser-harness-ipc"
    assert supervisor.PROFILE_LEAF == "browser-profile"


def test_the_supervisor_allowlist_matches_the_worker_allowlist() -> None:
    worker = {name: accepted for name, (_fn, accepted) in helper_worker._ALLOWLIST.items()}
    assert dict(supervisor.HELPERS) == worker
    for forbidden in ("browser_js", "browser_cdp", "run", "upload_file"):
        assert forbidden not in supervisor.HELPERS


def test_status_on_an_empty_home_has_the_contract_shape(tmp_path: Path) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {"choice": "headless"})
    status = sup.status()
    assert set(status) >= {"installed", "version", "browser", "connection", "detail"}
    assert status["installed"] is False and status["version"] is None
    assert status["wanted_version"] == HARNESS_VERSION
    assert status["browser"] == {"kind": "kiro_chromium", "headless": True}
    assert status["connection"] == supervisor.DISCONNECTED
    assert status["agent_tabs"] == 0
    assert sup.relay is None and sup.connected is False


@pytest.mark.asyncio
async def test_ensure_refuses_before_install_and_says_so_in_status(tmp_path: Path) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    with pytest.raises(supervisor.HarnessNotInstalled):
        await sup.ensure()
    assert sup.status()["connection"] == supervisor.DISCONNECTED
    assert "not installed" in sup.status()["detail"]


@pytest.mark.asyncio
async def test_call_refuses_an_unlisted_helper_or_argument_before_connecting(
    tmp_path: Path,
) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    with pytest.raises(supervisor.HelperError):
        await sup.call("upload_file", path="/etc/hosts")
    with pytest.raises(supervisor.HelperError):
        await sup.call("goto", url="https://example.invalid", referrer="x")
    with pytest.raises(supervisor.HarnessNotInstalled):
        await sup.call("goto", url="https://example.invalid")


@pytest.mark.asyncio
async def test_test_reports_the_state_reached_within_its_wait(tmp_path: Path) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    report = await sup.test(wait_secs=1.0)
    assert report["connection"] == supervisor.DISCONNECTED
    assert report["installed"] is False


@pytest.mark.asyncio
async def test_stop_on_a_fresh_supervisor_is_a_no_op(tmp_path: Path) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    await sup.stop()
    assert sup.status()["connection"] == supervisor.DISCONNECTED


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX path limit is POSIX-only")
@pytest.mark.asyncio
async def test_a_data_home_too_deep_for_the_socket_is_refused_not_relocated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The socket stays inside the HIDDEN leaf or does not exist: never in system temp."""
    short = HarnessSupervisor(Path("/tmp/k"))
    assert short.runtime_dir() == Path("/tmp/k") / supervisor.IPC_LEAF / "run"
    deep = HarnessSupervisor(tmp_path / ("x" * 120), config_reader=lambda: {})
    with pytest.raises(supervisor.BrowserUnavailable, match="too deep .* limit 100"):
        deep.runtime_dir()
    # The refusal reaches ensure() as the connection error, and stop() stays a no-op.
    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda home: supervisor.install.InstallState(
            prefix=home,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=supervisor.install.chromium.chromium_state(home),
        ),
    )
    with pytest.raises(supervisor.BrowserUnavailable, match="too deep"):
        await deep.ensure()
    assert deep.status()["connection"] == supervisor.ERROR
    assert "too deep" in deep.status()["detail"]
    await deep.stop()
    assert not list(Path(tempfile.gettempdir()).glob("kirocrew-bh-*"))


@pytest.mark.asyncio
async def test_the_devtools_port_file_is_trusted_only_when_something_listens(
    tmp_path: Path,
) -> None:
    assert await supervisor._devtools_ws_url(tmp_path) is None
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
            f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
        )
        assert (
            await supervisor._devtools_ws_url(tmp_path)
            == f"ws://127.0.0.1:{port}/devtools/browser/abc"
        )
        (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
            f"{port}\nnot-a-path\n", encoding="utf-8"
        )
        assert await supervisor._devtools_ws_url(tmp_path) is None
    finally:
        listener.close()
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )
    assert await supervisor._devtools_ws_url(tmp_path) is None


def test_the_port_probe_never_runs_on_the_event_loop() -> None:
    """Rule ``no-blocking-call-on-event-loop``: no synchronous socket connect in the module."""
    source = Path(supervisor.__file__).read_text(encoding="utf-8")
    assert "socket.create_connection" not in source
    assert "import socket" not in source


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe launcher is POSIX-only")
@pytest.mark.asyncio
async def test_the_pipe_launcher_puts_the_relay_on_fds_3_and_4_and_opens_no_port(
    tmp_path: Path,
) -> None:
    """Run the real ``/bin/sh`` remap with a Python stand-in for Chromium.

    The stand-in reads one ``\\0``-terminated message on fd 3 and answers on fd 4 the
    way ``--remote-debugging-pipe`` does, then exits; the gateway side is the real
    :class:`PipeUpstream`. A flat ``--remote-debugging-port`` must not be in argv.
    """
    # The stand-in is this interpreter, so it keeps the loader path a shared-library
    # Python build needs to start at all (hosted CI pythons set LD_LIBRARY_PATH).
    env = {"PATH": "/usr/bin:/bin"}
    for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    sup = HarnessSupervisor(tmp_path, base_env=env)
    seen: list[list[str]] = []
    original = sup._spawn

    async def _spy(argv: list[str], **kw: Any) -> Any:
        seen.append(list(argv))
        return await original(argv, **kw)

    sup._spawn = _spy  # type: ignore[method-assign]
    errlog = tmp_path / "stand-in.err"
    fake_chromium = [
        sys.executable,
        "-c",
        "import os,json,sys,traceback\n"
        f"sys.stderr=open({str(errlog)!r},'w',buffering=1)\n"
        "sys.excepthook=lambda *a: traceback.print_exception(*a)\n"
        "print('started', os.fstat(3), os.fstat(4), file=sys.stderr)\n"
        "buf=b''\n"
        "while not buf.endswith(b'\\0'): buf+=os.read(3,1)\n"
        "req=json.loads(buf[:-1])\n"
        "os.write(4, json.dumps({'id':req['id'],'result':{'product':'fake/1'}}).encode()+b'\\0')\n"
        # Like Chromium, hold fd 3 open until the gateway closes its end: exiting right
        # after the reply could close fd 3 before ``send`` drains and fail it as reset.
        "os.close(4)\n" "while os.read(3,4096): pass\n",
    ]
    proc, upstream = await sup._launch_chromium_pipe(fake_chromium)
    try:
        argv = seen[-1]
        assert argv[0] == supervisor._SH and argv[-1] == supervisor._CHROMIUM_PIPE_ARG
        assert not any(a.startswith("--remote-debugging-port") for a in argv)
        assert int(argv[4]) >= supervisor._FIRST_SAFE_FD
        assert int(argv[5]) >= supervisor._FIRST_SAFE_FD
        try:
            await upstream.send(json.dumps({"id": 7, "method": "Browser.getVersion"}))
        except ConnectionResetError:
            code = await asyncio.wait_for(proc.wait(), 30)
            log = errlog.read_text() if errlog.exists() else "<stand-in never started>"
            pytest.fail(f"the stand-in closed its pipe: exit={code} argv={argv!r} log={log}")
        replies = []
        async for raw in upstream.messages():
            replies.append(raw)
            break
    finally:
        await upstream.close()
        await supervisor._stop_process(proc)
    assert json.loads(replies[0]) == {"id": 7, "result": {"product": "fake/1"}}


def test_the_remap_takes_no_shell_fd_redirection_of_a_multi_digit_fd() -> None:
    """dash (``/bin/sh`` on Debian and Ubuntu) rejects ``3<&15`` as a bad fd number,
    and the gateway's pipe ends are usually 10 or above, so the remap reopens them by
    path. Pinned on the string because a bash or zsh ``/bin/sh`` accepts both forms."""
    assert "<&" not in supervisor._SH_REMAP and ">&" not in supervisor._SH_REMAP
    assert '3</dev/fd/"$1"' in supervisor._SH_REMAP
    assert '4>/dev/fd/"$2"' in supervisor._SH_REMAP


def test_chromium_argv_has_no_flat_debugging_port_on_posix() -> None:
    assert "--remote-debugging-port=0" not in supervisor._CHROMIUM_ARGS
    assert supervisor._CHROMIUM_PIPE_ARG == "--remote-debugging-pipe"
    assert supervisor._CHROMIUM_PORT_ARG == "--remote-debugging-port=0"


@pytest.mark.asyncio
async def test_the_daemon_is_started_in_isolated_mode(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``-I`` keeps the gateway's cwd off ``sys.path``: a project's ``browser_harness/``
    directory can never shadow the pinned package the daemon imports."""
    sup = HarnessSupervisor(short_home, base_env={"PATH": "/usr/bin"})
    seen: list[list[str]] = []

    class _Gone:
        returncode = 1

    async def _spawn(argv: list[str], **kw: Any) -> Any:
        seen.append(list(argv))
        return _Gone()

    async def _no_ping() -> bool:
        return False

    monkeypatch.setattr(sup, "_spawn", _spawn)
    monkeypatch.setattr(sup, "_ipc_ping", _no_ping)
    with pytest.raises(supervisor.BrowserUnavailable):
        await sup._start_daemon(Path(sys.executable), "http://127.0.0.1:1/s")
    if supervisor.platform_compat.IS_LINUX or supervisor.platform_compat.IS_MACOS:
        launcher = Path(supervisor.__file__).with_name("daemon_launch.py")
        assert seen[0][1:] == ["-I", str(launcher)]
    else:
        assert seen[0][1:] == ["-I", "-m", "browser_harness.daemon"]


async def _daemon_spawn_as(
    sup: HarnessSupervisor, monkeypatch: pytest.MonkeyPatch, *, linux: bool, macos: bool
) -> dict[str, Any]:
    """Start the daemon with the platform flags stubbed; record its argv, its env and
    what its stdin descriptor held at spawn time (read before the parent closes it)."""
    seen: dict[str, Any] = {}

    class _Gone:
        returncode = 1

    async def _spawn(argv: list[str], *, env: dict[str, str], stdin: int, **kw: Any) -> Any:
        seen["argv"] = list(argv)
        seen["env"] = dict(env)
        seen["stdin"] = os.read(stdin, 4096) if stdin >= 0 else stdin
        return _Gone()

    async def _no_ping() -> bool:
        return False

    monkeypatch.setattr(supervisor.platform_compat, "IS_LINUX", linux)
    monkeypatch.setattr(supervisor.platform_compat, "IS_MACOS", macos)
    monkeypatch.setattr(sup, "_spawn", _spawn)
    monkeypatch.setattr(sup, "_ipc_ping", _no_ping)
    with pytest.raises(supervisor.BrowserUnavailable):
        await sup._start_daemon(Path(sys.executable), "http://127.0.0.1:1/secret")
    return seen


@pytest.mark.skipif(sys.platform == "win32", reason="the stdin socket pair is POSIX-only")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("linux", "macos"), [(False, True), (True, False)], ids=["darwin", "linux"]
)
async def test_the_relay_url_goes_on_the_launchers_stdin_never_in_its_env(
    short_home: Path, monkeypatch: pytest.MonkeyPatch, linux: bool, macos: bool
) -> None:
    """On macOS too the relay URL (the relay's only credential) reaches the
    daemon on stdin, since a same-user process can read an exec environment there
    (``ps eww``). The Linux case pins the route Linux already had."""
    sup = HarnessSupervisor(short_home, base_env={"PATH": "/usr/bin"})
    seen = await _daemon_spawn_as(sup, monkeypatch, linux=linux, macos=macos)
    launcher = Path(supervisor.__file__).with_name("daemon_launch.py")
    assert seen["argv"] == [sys.executable, "-I", str(launcher)]
    assert supervisor.CDP_URL_ENV not in seen["env"]
    assert "http://127.0.0.1:1/secret" not in "".join(seen["env"].values())
    assert seen["stdin"] == b"http://127.0.0.1:1/secret\n"


# A stand-in for ``browser_harness.daemon``: what a same-user process can read of the
# launcher's exec environment (``/proc/self/environ`` on Linux, root-owned once the
# launcher is non-dumpable; ``ps eww`` on macOS), and whether the URL reached the
# module's own ``os.environ``.
_FAKE_DAEMON = (
    "import os, subprocess, sys\n"
    "url = os.environ.get('BU_CDP_URL', '')\n"
    "if sys.platform == 'linux':\n"
    "    try:\n"
    "        with open('/proc/self/environ', 'rb') as f:\n"
    "            seen = f.read().decode('utf-8', 'replace')\n"
    "    except PermissionError:\n"
    "        seen = 'unreadable'\n"
    "else:\n"
    "    seen = subprocess.run(['ps', 'eww', '-o', 'command=', '-p', str(os.getpid())],\n"
    "                          capture_output=True, text=True, encoding='utf-8',\n"
    "                          check=True).stdout\n"
    "print(repr((url, 'SECRETPART' in seen, bool(seen.strip()))))\n"
)


@_REAL_INTERPRETER
@pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"), reason="the stdin launcher runs on Linux and macOS"
)
def test_the_real_launcher_hands_the_url_to_the_daemon_and_no_exec_environment_shows_it(
    tmp_path: Path,
) -> None:
    """A real child on the host it runs on: on macOS the launcher must not
    stop at the Linux-only ``PR_SET_DUMPABLE`` prctl, and on both the URL reaches the
    daemon module while the process's exec environment never carries it."""
    from kiro_crew.browser_harness.env import relay_url_stdin
    from kiro_crew.testing.wait import default_timeout

    pkg = tmp_path / "browser_harness"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "daemon.py").write_text(_FAKE_DAEMON, encoding="utf-8")
    launcher = Path(supervisor.__file__).with_name("daemon_launch.py")
    url = "http://127.0.0.1:1/SECRETPART"
    fd = relay_url_stdin(url)
    try:
        # No ``-I`` here, unlike the supervisor's spawn: the stand-in package is found
        # through PYTHONPATH instead of a venv.
        done = subprocess.run(
            [sys.executable, str(launcher)],
            stdin=fd,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(tmp_path)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        os.close(fd)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == repr((url, False, True))


@pytest.mark.asyncio
async def test_off_linux_and_macos_the_daemon_still_reads_the_url_from_its_env(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows keeps its route until it has had a real run (the ``shortcut`` note)."""
    sup = HarnessSupervisor(short_home, base_env={"PATH": "/usr/bin"})
    seen = await _daemon_spawn_as(sup, monkeypatch, linux=False, macos=False)
    assert seen["argv"] == [sys.executable, "-I", "-m", "browser_harness.daemon"]
    assert seen["env"][supervisor.CDP_URL_ENV] == "http://127.0.0.1:1/secret"
    assert seen["stdin"] == subprocess.DEVNULL


def test_get_supervisor_is_one_per_home(tmp_path: Path) -> None:
    supervisor._reset_supervisors_for_tests()
    try:
        a = supervisor.get_supervisor(tmp_path)
        assert supervisor.get_supervisor(tmp_path) is a
        assert supervisor.get_supervisor(tmp_path / "other") is not a
    finally:
        supervisor._reset_supervisors_for_tests()


def test_the_daemon_env_pins_name_and_hidden_roots(short_home: Path) -> None:
    tmp_path = short_home
    sup = HarnessSupervisor(tmp_path, base_env={"PATH": "/usr/bin", "BU_CDP_WS": "ws://evil"})
    env = sup._daemon_env()
    assert env["BU_NAME"] == supervisor.DAEMON_NAME != "default"
    assert "BU_CDP_URL" not in env
    assert "BU_CDP_WS" not in env
    assert Path(env["BH_HOME"]) == tmp_path / supervisor.IPC_LEAF
    assert Path(env["BH_RUNTIME_DIR"]) == sup.runtime_dir()
    assert Path(env["BH_AGENT_WORKSPACE"]).is_dir()
    assert env["BH_TELEMETRY"] == "false"


@pytest.mark.asyncio
async def test_kiro_chromium_is_launched_with_a_mock_keystore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: without ``--use-mock-keychain`` a fresh Chrome for Testing on macOS
    blocks its network service on a Keychain prompt nobody can answer headless, and
    every http(s) ``Page.navigate`` hangs forever (``data:`` pages still load).
    """
    from kiro_crew.browser_harness import chromium, discover, install

    exe = tmp_path / "chrome"
    exe.write_text("", encoding="utf-8")
    spawned: list[list[str]] = []

    class _Proc:
        returncode: int | None = None

    # Both launch paths receive the same base argv; capture it at the seam
    # _launch_chromium hands it to, so the test holds on every OS.
    async def fake_launch(self: HarnessSupervisor, argv: list[str], *_rest: Any) -> Any:
        spawned.append(argv)
        return _Proc(), "ws://127.0.0.1:1/x"

    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_pipe", fake_launch)
    # ``raising=False``: prove.py runs this against the base, which has no such method.
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_io_pipes", fake_launch, raising=False)
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_port", fake_launch)
    monkeypatch.setattr(supervisor.platform_compat, "effective_uid", lambda: 501)
    sup = HarnessSupervisor(tmp_path, base_env={})
    state = install.InstallState(
        prefix=tmp_path,
        installed=True,
        version=HARNESS_VERSION,
        python=None,
        chromium=chromium.ChromiumState(
            version="x", platform="mac-arm64", present=True, executable=exe
        ),
    )
    for headless in (True, False):
        spawned.clear()
        choice = discover.BrowserChoice(
            kind="kiro_chromium", executable=exe, headless=headless, user_data_dir=None
        )
        _proc, url = await sup._launch_chromium(choice, state)
        assert url == "ws://127.0.0.1:1/x"
        (argv,) = spawned
        assert argv[0] == str(exe)
        for flag in supervisor._KEYSTORE_ARGS:
            assert flag in argv, flag
        assert "--use-mock-keychain" in argv and "--password-store=basic" in argv
        assert "--disable-component-extensions-with-background-pages" in argv
        assert (supervisor._HEADLESS_ARG in argv) is headless
        # A headless tab must not composite through SwiftShader's GPU process,
        # which an animated page grows without bound; a window keeps its GPU.
        assert ("--disable-gpu" in argv) is headless
        assert supervisor._NO_SANDBOX_ARG not in argv
        assert f"--user-data-dir={sup.profile_dir}" in argv
        # The cloud metadata endpoints are classed as loopback, so the
        # local-network grant never opens them: exactly these two, nothing else.
        overrides = [a for a in argv if a.startswith("--ip-address-space-overrides")]
        assert overrides == list(local_network.METADATA_LAUNCH_ARGS)
        assert "169.254.0.0/16=loopback" in overrides[0]


@pytest.mark.asyncio
async def test_kiro_chromium_launch_clears_the_tabs_it_would_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kiro's profile has no restore setting, so Chromium reopens whatever tabs its
    session files hold -- pages from chats already closed. The session files go
    before the browser starts; cookies and preferences stay.
    """
    from kiro_crew.browser_harness import chromium, discover, install

    exe = tmp_path / "chrome"
    exe.write_text("", encoding="utf-8")
    seen_at_spawn: list[bool] = []

    class _Proc:
        returncode: int | None = None

    sup = HarnessSupervisor(tmp_path / "home", base_env={})
    default = sup.profile_dir / "Default"
    sessions = default / "Sessions"
    sessions.mkdir(parents=True)
    tabs = sessions / "Tabs_13350000000000000"
    session = sessions / "Session_13350000000000000"
    for path in (tabs, session):
        path.write_bytes(b"SNSS")
    legacy = [default / name for name in supervisor._SESSION_RESTORE_FILES]
    for path in legacy:
        path.write_bytes(b"SNSS")
    cookies = default / "Cookies"
    cookies.write_bytes(b"cookie-db")
    prefs = default / "Preferences"
    prefs.write_text("{}", encoding="utf-8")

    async def fake_launch(self: HarnessSupervisor, argv: list[str], *_rest: Any) -> Any:
        seen_at_spawn.append(any(p.exists() for p in (tabs, session, *legacy)))
        return _Proc(), "ws://127.0.0.1:1/x"

    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_pipe", fake_launch)
    # ``raising=False``: prove.py runs this against the base, which has no such method.
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_io_pipes", fake_launch, raising=False)
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_port", fake_launch)
    monkeypatch.setattr(supervisor.platform_compat, "effective_uid", lambda: 501)
    state = install.InstallState(
        prefix=tmp_path,
        installed=True,
        version=HARNESS_VERSION,
        python=None,
        chromium=chromium.ChromiumState(
            version="x", platform="mac-arm64", present=True, executable=exe
        ),
    )
    choice = discover.BrowserChoice(
        kind="kiro_chromium", executable=exe, headless=True, user_data_dir=None
    )
    await sup._launch_chromium(choice, state)

    assert seen_at_spawn == [False]
    assert sessions.is_dir()
    assert cookies.read_bytes() == b"cookie-db"
    assert prefs.read_text(encoding="utf-8") == "{}"


def test_clearing_the_restored_session_never_follows_a_link(tmp_path: Path) -> None:
    """A link inside ``Sessions`` is removed, not followed; a linked ``Default`` is
    left as it is. Nothing outside the profile is removed either way."""
    outside = tmp_path / "outside"
    (outside / "Sessions").mkdir(parents=True)
    victim = outside / "Sessions" / "Session_1"
    victim.write_bytes(b"not Kiro's")

    profile = tmp_path / "profile"
    (profile / "Default" / "Sessions").mkdir(parents=True)
    linked = profile / "Default" / "Sessions" / "Session_link"
    linked.symlink_to(victim)
    supervisor._clear_restored_session(profile)
    assert not linked.is_symlink()
    assert victim.read_bytes() == b"not Kiro's"

    linked_profile = tmp_path / "linked-profile"
    linked_profile.mkdir()
    (linked_profile / "Default").symlink_to(outside, target_is_directory=True)
    supervisor._clear_restored_session(linked_profile)
    assert victim.read_bytes() == b"not Kiro's"


# ── the worker's protocol, with a fake helpers module ──


def _fake_helpers() -> types.ModuleType:
    mod = types.ModuleType("helpers")
    mod.page_info = lambda: {"url": "about:blank"}  # type: ignore[attr-defined]

    def boom(*_a, **_kw):
        raise RuntimeError("Session with given id not found")

    def cdp(method, **params):
        if method == "Page.navigate":
            return {"frameId": "f", "url": params["url"]}
        return boom()

    mod.click_at_xy = boom  # type: ignore[attr-defined]
    mod.cdp = cdp  # type: ignore[attr-defined]
    mod.upload_file = lambda path: "never"  # type: ignore[attr-defined]
    return mod


def test_the_worker_runs_only_allowlisted_helpers_with_allowlisted_arguments() -> None:
    helpers = _fake_helpers()
    ok = helper_worker._handle(helpers, {"id": 1, "helper": "goto", "kwargs": {"url": "https://a"}})
    assert ok == {"id": 1, "ok": True, "result": {"frameId": "f", "url": "https://a"}}
    assert helper_worker._handle(helpers, {"id": 2, "ping": True})["result"] == {"pong": True}
    denied = helper_worker._handle(
        helpers, {"id": 3, "helper": "upload_file", "kwargs": {"path": "x"}}
    )
    assert denied["ok"] is False and "not allowed" in denied["error"]
    extra = helper_worker._handle(
        helpers, {"id": 4, "helper": "goto", "kwargs": {"url": "x", "evil": 1}}
    )
    assert extra["ok"] is False and "unexpected arguments" in extra["error"]
    failed = helper_worker._handle(
        helpers, {"id": 5, "helper": "click", "kwargs": {"x": 1, "y": 2}}
    )
    assert failed["ok"] is False and "Session with given id" in failed["error"]
    assert "Traceback" not in failed["error"]


#: A worker stand-in: answers pings and helpers at once, except ``wait_for_load``,
#: whose reply it HOLDS until the next request arrives, then writes both in order.
#: That is the shape of a cancelled screenshot whose result lands during the next op.
_HOLDING_WORKER = (
    "import sys, json\n"
    "held = None\n"
    "for line in sys.stdin:\n"
    "    req = json.loads(line)\n"
    "    if req.get('ping'):\n"
    "        print(json.dumps({'id': req['id'], 'ok': True, 'result': {'pong': True}}), flush=True)\n"
    "        continue\n"
    "    if req['helper'] == 'wait_for_load':\n"
    "        held = req\n"
    "        continue\n"
    "    if held is not None:\n"
    "        print(json.dumps({'id': held['id'], 'ok': True, 'result': 'OLD'}), flush=True)\n"
    "        held = None\n"
    "    print(json.dumps({'id': req['id'], 'ok': True, 'result': req['helper']}), flush=True)\n"
)


class _WorkerOnlySupervisor(HarnessSupervisor):
    """``ensure()`` hands back a handle with no browser; the worker is the stand-in above."""

    def __init__(self, home: Path) -> None:
        super().__init__(home, config_reader=lambda: {})
        self.handle = supervisor.HarnessHandle(
            choice=supervisor.discover.BrowserChoice("kiro_chromium", None, True, None),
            relay=supervisor.CdpRelay(),
            daemon=None,
            worker=None,
            browser=None,
        )
        self._handle = self.handle  # the live handle, as the real ensure() returns
        self.workers_started = 0

    async def ensure(self) -> supervisor.HarnessHandle:
        return self.handle

    async def _start_worker(self, handle: supervisor.HarnessHandle) -> Any:
        self.workers_started += 1
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _HOLDING_WORKER,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_timed_out_helper_never_answers_the_next_call(tmp_path: Path) -> None:
    """The held ``wait_for_load`` reply must not become ``page_info``'s result."""
    sup = _WorkerOnlySupervisor(tmp_path)
    sup.call_timeout = 0.3
    try:
        with pytest.raises(supervisor.HelperError, match="timed out"):
            await sup.call("wait_for_load", timeout=1)
        assert sup.handle.worker is None, "a worker that owes a reply is discarded"
        assert await sup.call("page_info") == "page_info"
        assert sup.workers_started == 2
    finally:
        await supervisor._stop_process(sup.handle.worker)


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_call_pinned_to_a_replaced_relay_is_refused_before_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An isolated op pins its helpers to the relay it bound on: a restart that gave
    # ``ensure()`` a new relay refuses the call without reaching the worker. The
    # worker is a stub: the check under test sits before any child is started.
    sup = _WorkerOnlySupervisor(tmp_path)
    requests: list[str] = []

    async def start_worker(handle: supervisor.HarnessHandle) -> Any:
        sup.workers_started += 1
        return SimpleNamespace(returncode=None)

    async def worker_request(worker: Any, request: dict[str, Any], timeout: float) -> Any:
        requests.append(request["helper"])
        return {"ok": True, "result": request["helper"]}

    monkeypatch.setattr(sup, "_start_worker", start_worker)
    monkeypatch.setattr(supervisor, "_worker_request", worker_request)
    bound = sup.handle.relay
    assert await sup.call("page_info", relay=bound) == "page_info"
    sup.handle.relay = supervisor.CdpRelay()
    with pytest.raises(supervisor.BrowserRestarted):
        await sup.call("page_info", relay=bound)
    assert requests == ["page_info"] and sup.workers_started == 1
    assert await sup.call("page_info") == "page_info"  # unpinned (shared) still runs
    assert requests == ["page_info", "page_info"]


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_cancelled_helper_discards_the_worker(tmp_path: Path) -> None:
    sup = _WorkerOnlySupervisor(tmp_path)
    try:
        task = asyncio.ensure_future(sup.call("wait_for_load", timeout=1))
        # The request is on the pipe once the worker has been started.
        while sup.handle.worker is None:
            await asyncio.sleep(0)
        held = sup.handle.worker
        ended: list[tuple[int, bool]] = []
        # Once the worker is gone, so nothing can attach after it.
        sup.handle.relay.end_call = lambda call: ended.append((call, held.returncode is not None))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sup.handle.worker is None and held.returncode is not None
        assert ended == [(1, True)]
        assert await sup.call("page_info") == "page_info"
    finally:
        await supervisor._stop_process(sup.handle.worker)


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_worker_request_matches_replies_by_id() -> None:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _HOLDING_WORKER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert proc.stdin is not None
        # Park a reply the worker will write before the next one.
        proc.stdin.write(b'{"id": 1, "helper": "wait_for_load"}\n')
        await proc.stdin.drain()
        reply = await supervisor._worker_request(proc, {"id": 2, "helper": "page_info"}, 10.0)
        assert reply == {"id": 2, "ok": True, "result": "page_info"}
    finally:
        await supervisor._stop_process(proc)


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_the_worker_script_reports_a_missing_harness_instead_of_hanging() -> None:
    """Run the real script under the gateway's interpreter, which has no ``browser_harness``."""
    script = Path(helper_worker.__file__)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        reply = await supervisor._worker_request(proc, {"id": 0, "ping": True}, 30.0)
    finally:
        await supervisor._stop_process(proc)
    assert reply["ok"] is False
    assert "import failed" in reply["error"]
    assert json.dumps(reply)


# Writes a null-id import-failed reply on startup, closes its stdin read end, and
# exits -- it never reads the request. The closed read end makes a later write to
# stdin a broken pipe, which forces the write-loses-the-race path deterministically.
_EXITS_BEFORE_READING_STDIN = (
    "import sys, json, os\n"
    "sys.stdout.write(json.dumps({'id': None, 'error': 'import failed: no browser_harness'}) + '\\n')\n"
    "sys.stdout.flush()\n"
    "os.close(0)\n"
    "sys.exit(0)\n"
)


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_worker_that_exits_before_reading_stdin_still_surfaces_its_reply() -> None:
    """A worker that writes "import failed" and exits without reading stdin makes the
    request's drain() raise ConnectionResetError. The reply it already wrote is still
    read and surfaced, not hidden behind "helper worker is gone"."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _EXITS_BEFORE_READING_STDIN,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        # Wait for the child to exit so the stdin write/drain fails deterministically,
        # with no sleep. A padded body guarantees the write reaches the closed pipe.
        await proc.wait()
        body = {"id": 1, "helper": "page_info", "kwargs": {}, "pad": "x" * 200_000}
        reply = await supervisor._worker_request(proc, body, 10.0)
    finally:
        await supervisor._stop_process(proc)
    assert reply.get("id") is None
    assert "import failed" in reply["error"]
    assert "helper worker is gone" not in reply.get("error", "")


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_worker_gone_with_no_reply_still_reports_it_is_gone() -> None:
    """When the write fails and stdout has nothing, the fallback message is unchanged."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import os, sys; os.close(0); os.close(1); sys.exit(0)\n",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        await proc.wait()
        body = {"id": 1, "helper": "page_info", "kwargs": {}, "pad": "x" * 200_000}
        reply = await supervisor._worker_request(proc, body, 10.0)
    finally:
        await supervisor._stop_process(proc)
    assert reply["ok"] is False and reply["fatal"] is True
    assert "helper worker is gone" in reply["error"]


_BIG_REPLY_WORKER = (
    "import sys, json\n"
    "for line in sys.stdin:\n"
    "    req = json.loads(line)\n"
    "    n = int(req['kwargs']['n'])\n"
    "    print(json.dumps({'id': req['id'], 'ok': True, 'result': 'x' * n}), flush=True)\n"
)


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_reply_longer_than_asyncios_default_line_is_read_whole() -> None:
    """A 100 KB snapshot reply (600 links with long names) is an ordinary page, not an error.

    asyncio's default stream limit is 64 KiB; ``_spawn`` raises it to
    ``WORKER_LINE_LIMIT`` for the worker pipe.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _BIG_REPLY_WORKER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=supervisor.WORKER_LINE_LIMIT,
    )
    try:
        reply = await supervisor._worker_request(
            proc, {"id": 1, "helper": "js", "kwargs": {"n": 100_000}}, 10.0
        )
    finally:
        await supervisor._stop_process(proc)
    assert reply["ok"] is True and len(reply["result"]) == 100_000


@_REAL_INTERPRETER
@pytest.mark.asyncio
async def test_a_reply_past_the_line_limit_is_fatal_not_reusable() -> None:
    """Over the limit ``readline`` raises mid-line; the worker is marked fatal so the
    bytes still in the pipe can never be read as the next call's reply."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _BIG_REPLY_WORKER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=4096,
    )
    try:
        reply = await supervisor._worker_request(
            proc, {"id": 1, "helper": "js", "kwargs": {"n": 10_000}}, 10.0
        )
    finally:
        await supervisor._stop_process(proc)
    assert reply["ok"] is False and reply["fatal"] is True
    assert "too long" in reply["error"]


def test_the_spawn_raises_the_pipe_limit_and_the_worker_caps_below_it() -> None:
    source = Path(supervisor.__file__).read_text(encoding="utf-8")
    assert 'kwargs["limit"] = WORKER_LINE_LIMIT' in source
    assert helper_worker.REPLY_CAP_BYTES < supervisor.WORKER_LINE_LIMIT
    too_big = {"id": 1, "ok": True, "result": "x" * (helper_worker.REPLY_CAP_BYTES + 1)}
    bounded = helper_worker._bounded(too_big)
    assert bounded["ok"] is False and bounded["id"] == 1 and "too large" in bounded["error"]
    small = {"id": 2, "ok": True, "result": "fine"}
    assert helper_worker._bounded(small) is small


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX path limit is POSIX-only")
def test_the_socket_path_guard_measures_the_resolved_home(tmp_path: Path) -> None:
    """Harness binds ``Path(BH_RUNTIME_DIR).resolve()``: a short symlink to a deep real
    path passes a check on the spelling and fails at bind. Measure what will bind."""
    deep = tmp_path / ("d" * 120)
    deep.mkdir()
    # pytest's tmp_path is itself too long for the premise; the SHORT side of the
    # link lives directly under /tmp and is removed below.
    # The run-owned short root is itself too long here, so this uses the shared /tmp.
    short_root = Path(tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX + "bh-", dir="/tmp"))
    try:
        link = short_root / "k"
        link.symlink_to(deep, target_is_directory=True)
        assert len(str(link / supervisor.IPC_LEAF / "run" / supervisor._SOCK_FILE)) <= 100
        sup = HarnessSupervisor(link, config_reader=lambda: {})
        with pytest.raises(supervisor.BrowserUnavailable, match="too deep") as info:
            sup.runtime_dir()
        assert str(deep.resolve()) in str(info.value), "the message names the path that binds"
        # A short real path behind a short symlink is fine, and the preferred
        # (unresolved) spelling is what the daemon is told.
        real = short_root / "r"
        real.mkdir()
        (short_root / "s").symlink_to(real, target_is_directory=True)
        assert HarnessSupervisor(short_root / "s").runtime_dir() == (
            short_root / "s" / supervisor.IPC_LEAF / "run"
        )
    finally:
        shutil.rmtree(short_root, ignore_errors=True)


@pytest.mark.asyncio
async def test_a_daemon_started_before_the_worker_failed_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_start`` spawned the daemon, then ``_start_worker`` raised: the daemon must
    not be left running in its own session holding the hidden socket."""
    stopped: list[Any] = []

    async def fake_stop(proc: Any) -> None:
        stopped.append(proc)

    monkeypatch.setattr(supervisor, "_stop_process", fake_stop)
    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda home: supervisor.install.InstallState(
            prefix=home,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=supervisor.install.chromium.chromium_state(home),
        ),
    )
    sup = HarnessSupervisor(tmp_path / "h", config_reader=lambda: {})
    monkeypatch.setattr(sup, "runtime_dir", lambda: tmp_path / "h" / "run")  # tmp_path is deep
    choice = supervisor.discover.BrowserChoice("user_chrome", Path("/x/chrome"), False, None)
    monkeypatch.setattr(sup, "_choose", lambda state: choice)

    async def ws_url(_choice: Any) -> str:
        return "ws://127.0.0.1:1/devtools/browser/x"

    class FakeRelay:
        on_upstream_closed: Any = None
        closed = False

        def session_context_ids(self) -> list[str]:
            return []

        async def start(self, upstream: Any, check: Any = None) -> str:
            return "http://127.0.0.1:1/s"

        async def close(self) -> None:
            self.closed = True

    relay = FakeRelay()
    monkeypatch.setattr(supervisor, "CdpRelay", lambda: relay)
    monkeypatch.setattr(sup, "_user_browser_ws_url", ws_url)
    daemon = object()

    async def start_daemon(python: Any, relay_url: str, browser: Any) -> Any:
        return daemon

    async def start_worker(handle: Any) -> Any:
        raise supervisor.BrowserUnavailable("the helper worker did not start")

    monkeypatch.setattr(sup, "_start_daemon", start_daemon)
    monkeypatch.setattr(sup, "_start_worker", start_worker)
    with pytest.raises(supervisor.BrowserUnavailable, match="helper worker"):
        await sup.ensure()
    assert daemon in stopped
    assert relay.closed
    assert sup.status()["connection"] == supervisor.ERROR


class _Child:
    """A spawned child as the launchers see it: alive until stopped."""

    returncode: int | None = None
    stdin = None


async def _start_with_a_chromium_that_exits(
    short_home: Path,
    exe: Path,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    *,
    closed_relay: bool = False,
) -> tuple[HarnessSupervisor, list[object]]:
    """Run a start whose Kiro's Chromium is the script *exe*, which exits *code*.

    The daemon is a fake that never pings, so the browser's exit is what fails the
    start. With *closed_relay* the relay already reads as closed at the start's first
    request, as it does when the browser dies at load, and no daemon is launched.
    Returns the supervisor and the children the start stopped.
    """
    exe.chmod(0o755)
    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda home: supervisor.install.InstallState(
            prefix=home,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=supervisor.install.chromium.ChromiumState(
                version="x", platform="linux64", present=True, executable=exe
            ),
        ),
    )
    sup = HarnessSupervisor(
        short_home,
        base_env={"PATH": "/usr/bin:/bin"},
        config_reader=lambda: {},
    )
    choice = supervisor.discover.BrowserChoice("kiro_chromium", exe, True, None)
    monkeypatch.setattr(sup, "_choose", lambda state: choice)

    class FakeRelay:
        on_upstream_closed: Any = None
        closed = False

        def session_context_ids(self) -> list[str]:
            return []

        async def start(self, upstream: Any, check: Any = None) -> str:
            self.upstream = upstream
            return "http://127.0.0.1:1/s"

        async def send(self, method: str, params: Any = None, *_a: Any, **_k: Any) -> Any:
            # The local-network grant at start, on the pipe of a browser that is gone.
            if closed_relay:
                raise RelayClosed("relay is not connected")
            return {}

        async def close(self) -> None:
            await self.upstream.close()

    monkeypatch.setattr(supervisor, "CdpRelay", FakeRelay)
    real_spawn = sup._spawn
    daemon = _Child()

    async def spawn(argv: list[str], **kw: Any) -> Any:
        return await real_spawn(argv, **kw) if argv[0] == supervisor._SH else daemon

    async def no_ping() -> bool:
        return False

    stopped: list[object] = []

    async def stop(proc: Any) -> None:
        stopped.append(proc)

    monkeypatch.setattr(sup, "_spawn", spawn)
    monkeypatch.setattr(sup, "_ipc_ping", no_ping)
    monkeypatch.setattr(supervisor, "_stop_process", stop)
    with pytest.raises((supervisor.BrowserUnavailable, RelayClosed)) as failed:
        await sup.ensure()
    assert isinstance(failed.value, supervisor.BrowserUnavailable), failed.value
    assert f"exited with code {code}" in str(failed.value)
    assert (daemon in stopped) is not closed_relay
    return sup, stopped


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe launcher is POSIX-only")
@pytest.mark.parametrize("closed_relay", [False, True])
@pytest.mark.asyncio
async def test_a_chromium_missing_a_library_fails_the_start_naming_it(
    short_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closed_relay: bool
) -> None:
    """Kiro's Chromium exits 127 at load when a shared library is missing. The start
    reports that at once with the loader's line, instead of waiting out the daemon's
    deadline for "the Harness daemon did not start in time", or answering with the
    closed relay's "relay is not connected"."""
    exe = tmp_path / "chrome"
    exe.write_text(
        "#!/bin/sh\n"
        'echo "$0: error while loading shared libraries: libnss3.so:'
        ' cannot open shared object file: No such file or directory" >&2\n'
        "exit 127\n",
        encoding="utf-8",
    )
    sup, _ = await _start_with_a_chromium_that_exits(
        short_home, exe, monkeypatch, 127, closed_relay=closed_relay
    )
    assert "error while loading shared libraries: libnss3.so" in sup.status()["detail"]


#: What a step of the start raises when the browser is gone: the closed relay, or the
#: sign-in interception that could not be turned on over it.
_GONE_BROWSER_ERRORS = [
    RelayClosed("relay is not connected"),
    supervisor.BrowserUnavailable("could not turn on the browser's sign-in interception"),
]


@pytest.mark.parametrize("error", _GONE_BROWSER_ERRORS, ids=["relay", "sign_in"])
@pytest.mark.parametrize("browser", ["none", "running", "exited"])
@pytest.mark.asyncio
async def test_a_failed_step_names_the_exit_only_of_a_browser_that_exited(
    monkeypatch: pytest.MonkeyPatch, browser: str, error: Exception
) -> None:
    """The person's own browser, or a Kiro's Chromium that is still running, has no
    exit code to name: the step's own error stands."""

    class Browser:
        async def wait(self) -> int:
            if browser == "running":
                await asyncio.Event().wait()
            return 127

    if browser == "running":
        monkeypatch.setattr(chromium_stderr, "EXIT_WAIT_SECS", 0)
    proc: Any = None if browser == "none" else Browser()
    with pytest.raises((supervisor.BrowserUnavailable, RelayClosed)) as failed:
        async with chromium_stderr.naming_exit(proc, lambda code: f"exited with code {code}"):
            raise error
    if browser == "exited":
        assert str(failed.value) == "exited with code 127"
    else:
        assert failed.value is error


#: Chromium's zygote line on a host that refuses it a user namespace, as it writes
#: it: its own text suggests ``--no-sandbox``, which the detail's hint answers.
_NO_USABLE_SANDBOX = (
    "[4242:4242:1123/141530.123456:FATAL:zygote_host_impl_linux.cc(129)] No usable sandbox!"
    " If you are running on Ubuntu 23.10+ or another Linux distro that has disabled"
    " unprivileged user namespaces with AppArmor, see"
    " https://chromium.googlesource.com/chromium/src/+/main/docs/security/"
    "apparmor-userns-restrictions.md. If you want to live dangerously and need an"
    " immediate workaround, you can try using --no-sandbox."
)
#: The ``ERROR:`` lines every headless start writes before anything of interest.
_BUS_ERROR = (
    "[4242:4242:1123/141530.000001:ERROR:bus.cc(407)] Failed to connect to the bus:"
    " Could not parse server address"
)


def _register_dump(lines: int) -> list[str]:
    """*lines* of the register and stack dump Chromium writes after a FATAL, each
    distinct, together longer than the tail buffer when *lines* is large."""
    return [f"r{i:03d}: 0x{i * 7919:016x} | {i * 104729:016x} | r{i + 1:03d}" for i in range(lines)]


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe launcher is POSIX-only")
@pytest.mark.asyncio
async def test_a_fatal_line_survives_the_dump_that_follows_it(
    short_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kiro's Chromium writes the cause FIRST and then a register dump longer than
    the tail buffer. The detail still names the cause, with the remedy, and still
    ends with the newest lines."""
    dump = _register_dump(200)
    body = [_BUS_ERROR, _NO_USABLE_SANDBOX, *dump, "[end of stack trace]"]
    assert sum(len(line) + 1 for line in body) > 2 * chromium_stderr.STDERR_TAIL_BYTES
    exe = tmp_path / "chrome"
    exe.write_text(
        "#!/bin/sh\n" + "".join(f"echo '{line}' >&2\n" for line in body) + "exit 134\n",
        encoding="utf-8",
    )
    sup, _ = await _start_with_a_chromium_that_exits(short_home, exe, monkeypatch, 134)
    detail = sup.status()["detail"]
    assert detail.startswith(f"Kiro's Chromium exited with code 134: {_NO_USABLE_SANDBOX} | ...")
    assert f"{dump[-1]} | [end of stack trace]. {chromium_stderr.NO_SANDBOX_HINT}" in detail
    assert _BUS_ERROR not in detail, "a FATAL line is quoted ahead of the bus ERROR lines"


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe launcher is POSIX-only")
@pytest.mark.asyncio
async def test_the_stderr_reader_keeps_the_oldest_and_the_newest_bytes() -> None:
    """The head stops growing at its cap; the tail keeps only the newest bytes."""
    head_cap = chromium_stderr.STDERR_HEAD_BYTES
    tail_cap = chromium_stderr.STDERR_TAIL_BYTES
    payload = b"".join(f"line {i:05d} {'x' * 40}\n".encode() for i in range(400))
    assert len(payload) > head_cap + tail_cap
    read_end, write_end = os.pipe()
    stat = os.fstat(read_end)
    pipe_identity = (stat.st_dev, stat.st_ino)
    head, tail = chromium_stderr.keep_ends(read_end)

    def write() -> None:
        with open(write_end, "wb", buffering=0) as pipe:
            for at in range(0, len(payload), 1500):
                pipe.write(payload[at : at + 1500])

    def reader_saw_eof() -> bool:
        # The reader closes its end at EOF. A closed number can be reused by a
        # later open, so the pipe's identity, not the number, is what is checked.
        try:
            now = os.fstat(read_end)
        except OSError:
            return True
        return (now.st_dev, now.st_ino) != pipe_identity

    writer = asyncio.ensure_future(asyncio.to_thread(write))
    try:
        await asyncio.wait_for(asyncio.shield(writer), timeout=30)
        await async_wait_until(reader_saw_eof)
    finally:
        if not reader_saw_eof():
            # A reader that stopped draining leaves the writer blocked on a full
            # pipe: closing the read end fails its write, so the thread ends.
            asyncio.get_running_loop().remove_reader(read_end)
            os.close(read_end)
        with contextlib.suppress(OSError):
            await writer
    assert bytes(head) == payload[:head_cap]
    assert bytes(tail) == payload[-tail_cap:]


def _overflowed(sup: HarnessSupervisor, text: str) -> None:
    """Give *sup* the buffers the reader leaves after *text*, longer than the tail."""
    data = text.encode()
    assert len(data) > chromium_stderr.STDERR_TAIL_BYTES
    sup._chromium_stderr_head = bytearray(data[: chromium_stderr.STDERR_HEAD_BYTES])
    sup._chromium_stderr = bytearray(data[-chromium_stderr.STDERR_TAIL_BYTES :])


def test_the_head_is_quoted_only_once_the_tail_has_dropped_bytes(short_home: Path) -> None:
    """A short stderr fits the tail whole, so the head would only repeat it: the
    detail is the last lines alone, as when there is no head buffer at all. On
    Windows, where stderr is not captured, both buffers stay empty."""
    sup = HarnessSupervisor(short_home, base_env={}, config_reader=lambda: {})
    short = f"{_NO_USABLE_SANDBOX}\ntwo\nthree\nfour\n"
    sup._chromium_stderr_head = bytearray(short.encode())
    sup._chromium_stderr = bytearray(short.encode())
    assert sup._chromium_exit_detail(1) == "Kiro's Chromium exited with code 1: two | three | four"
    sup._chromium_stderr_head = bytearray()
    sup._chromium_stderr = bytearray()
    assert sup._chromium_exit_detail(21) == "Kiro's Chromium exited with code 21"


def test_the_head_excerpt_quotes_fatal_lines_only_and_skips_what_the_tail_quotes(
    short_home: Path,
) -> None:
    sup = HarnessSupervisor(short_home, base_env={}, config_reader=lambda: {})
    dump = _register_dump(200)
    # Two bus errors, then two FATAL lines: the FATAL lines are quoted, in order,
    # and the bus errors are not, though they come first.
    second_fatal = "[4242:4242:1123/141530.123457:FATAL:zygote_main_linux.cc(10)] giving up"
    _overflowed(sup, "\n".join([_BUS_ERROR, _BUS_ERROR, _NO_USABLE_SANDBOX, second_fatal, *dump]))
    detail = sup._chromium_exit_detail(-6)
    assert detail.startswith(
        f"Kiro's Chromium exited with code -6: {_NO_USABLE_SANDBOX} | {second_fatal} | ... |"
    )
    assert _BUS_ERROR not in detail
    # With no FATAL line the head quotes nothing: the ERROR lines every start writes
    # would only mislead, and the detail is the tail's last lines, as before.
    third = _BUS_ERROR.replace("bus.cc(407)", "bus.cc(408)")
    _overflowed(sup, "\n".join([_BUS_ERROR, third, _BUS_ERROR, *dump]))
    detail = sup._chromium_exit_detail(-6)
    assert detail == f"Kiro's Chromium exited with code -6: {' | '.join(dump[-3:])}"
    assert chromium_stderr.NO_SANDBOX_HINT not in detail
    # A head whose FATAL line is also among the tail's last three lines is not
    # quoted twice: a filler, the FATAL line, then two lines that together take
    # the stream past the tail's cap while leaving the FATAL line whole inside it.
    long_two = ["a" * 1700, "b" * 1700]
    stream = "\n".join(["z" * 400, _NO_USABLE_SANDBOX, *long_two])
    tail_cap = chromium_stderr.STDERR_TAIL_BYTES
    assert len(stream) > tail_cap > len("\n".join([_NO_USABLE_SANDBOX, *long_two]))
    _overflowed(sup, stream)
    detail = sup._chromium_exit_detail(-6)
    assert detail.count(_NO_USABLE_SANDBOX) == 1
    assert "| ... |" not in detail, "nothing is left to quote from the head"
    # A head that filled its buffer ends mid-line; that piece is never quoted.
    cut_at = chromium_stderr.STDERR_HEAD_BYTES
    long_fatal = "[1:1:1123/1.1:FATAL:a.cc(1)] " + "z" * cut_at
    _overflowed(sup, "\n".join([long_fatal, *dump]))
    assert "FATAL:a.cc" not in sup._chromium_exit_detail(-6)


def test_a_key_in_the_head_withholds_the_whole_excerpt(short_home: Path) -> None:
    """The head is judged with the tail: a secret in the first bytes, wrapped across
    two lines or not, withholds everything, though the quoted tail lines are clean;
    and a secret the tail buffer holds outside its last lines still withholds them."""
    from kiro_crew.acp.stderr_tail import STDERR_WITHHELD
    from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

    key = SAMPLE_AWS_SECRET
    sup = HarnessSupervisor(short_home, base_env={}, config_reader=lambda: {})
    dump = _register_dump(200)
    wrapped = [
        f"[1:1:1123/1.1:FATAL:a.cc(1)] aws_secret_access_key={key[:18]}",
        f"{key[18:]} rejected",
    ]
    _overflowed(sup, "\n".join([*wrapped, *dump]))
    assert (
        sup._chromium_exit_detail(-6) == f"Kiro's Chromium exited with code -6: {STDERR_WITHHELD}"
    )
    _overflowed(
        sup,
        "\n".join([_NO_USABLE_SANDBOX, *dump[:150], f"aws_secret_access_key={key}", *dump[150:]]),
    )
    assert (
        sup._chromium_exit_detail(-6) == f"Kiro's Chromium exited with code -6: {STDERR_WITHHELD}"
    )


def test_a_key_chromium_wrapped_across_lines_withholds_its_stderr(short_home: Path) -> None:
    """A secret split over two stderr lines matches no pattern line by line, so the
    whole tail is withheld rather than published in two halves."""
    from kiro_crew.acp.stderr_tail import STDERR_WITHHELD
    from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

    key = SAMPLE_AWS_SECRET
    sup = HarnessSupervisor(short_home, base_env={}, config_reader=lambda: {})
    sup._chromium_stderr = bytearray(
        f"aws_secret_access_key={key[:18]}\n{key[18:]} rejected\n".encode()
    )
    detail = sup._chromium_exit_detail(1)
    assert detail == f"Kiro's Chromium exited with code 1: {STDERR_WITHHELD}"
    sup._chromium_stderr = bytearray(b"one\ntwo\nthree\nfour\n")
    assert sup._chromium_exit_detail(1) == "Kiro's Chromium exited with code 1: two | three | four"
    # A full buffer starts mid-line where the cap cut it; that piece is never shown.
    cut = b"x" * (chromium_stderr.STDERR_TAIL_BYTES - 4) + b"\nok\n"
    sup._chromium_stderr = bytearray(cut)
    assert sup._chromium_exit_detail(1) == "Kiro's Chromium exited with code 1: ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("launcher", ["port", "daemon"])
async def test_a_launch_cancelled_mid_start_stops_the_child_it_spawned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launcher: str
) -> None:
    """A disconnect or shutdown that cancels a start must not leave the child running.

    Until a launcher returns, it is the only owner of what it spawned: the caller
    never got the process, so nobody else could stop it.
    """
    sup = HarnessSupervisor(tmp_path, base_env={"PATH": "/usr/bin"})
    child = _Child()
    stopped: list[object] = []
    waiting = asyncio.Event()

    async def _spawn(argv: list[str], **kw: Any) -> Any:
        return child

    async def _never(*_a: Any, **_k: Any) -> Any:
        waiting.set()
        await asyncio.Event().wait()

    async def _stop(proc: Any) -> None:
        stopped.append(proc)

    sup._spawn = _spawn  # type: ignore[method-assign]
    monkeypatch.setattr(supervisor, "_stop_process", _stop)
    if launcher == "port":
        monkeypatch.setattr(supervisor, "_devtools_ws_url", _never)
        task = asyncio.ensure_future(sup._launch_chromium_port(["chromium"], tmp_path))
    else:
        sup._shutdown_stray_daemon = lambda: asyncio.sleep(0)  # type: ignore[method-assign]
        sup._daemon_env = lambda: {}  # type: ignore[method-assign]
        sup._ipc_ping = _never  # type: ignore[method-assign]
        task = asyncio.ensure_future(sup._start_daemon(Path("python"), "ws://relay"))
    await await_until(waiting, what="the launcher to reach its wait")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == [child]


@pytest.mark.asyncio
async def test_a_cancel_during_the_unowned_stop_waits_for_it_then_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stop finishes before the launcher unwinds, and the cancel is not dropped."""
    started = asyncio.Event()
    release = asyncio.Event()
    done: list[bool] = []

    async def _slow_stop(_proc: Any) -> None:
        started.set()
        await release.wait()
        done.append(True)

    monkeypatch.setattr(supervisor, "_stop_process", _slow_stop)
    task = asyncio.ensure_future(supervisor._stop_unowned(_Child()))  # type: ignore[arg-type]
    await await_until(started, what="the stop to start")
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done(), "returned before the child was stopped"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done == [True]


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe upstream is POSIX-only")
@pytest.mark.asyncio
@pytest.mark.parametrize("fail_at", ["connect_read_pipe", "connect_write_pipe"])
async def test_a_pipe_upstream_that_fails_closes_both_gateway_ends(
    monkeypatch: pytest.MonkeyPatch, fail_at: str
) -> None:
    import os

    from kiro_crew.browser_harness import relay as relay_mod

    to_r, to_w = os.pipe()
    from_r, from_w = os.pipe()
    loop = asyncio.get_running_loop()

    async def _boom(*_a: Any, **_k: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(loop, fail_at, _boom)
    try:
        with pytest.raises(asyncio.CancelledError):
            await relay_mod.pipe_upstream_from_fds(from_r, to_w)
        for fd in (from_r, to_w):
            with pytest.raises(OSError):
                os.fstat(fd)
    finally:
        for fd in (to_r, from_w):
            os.close(fd)


def test_a_headless_shell_build_is_chosen_headless_even_with_a_display(tmp_path, monkeypatch):
    """The headless shell has no window, so a windowed pin on a display host is still headless.

    Status, the live card and the startup warm all read ``choice.headless``; they must
    not offer a window the launched binary cannot show.
    """
    discover = supervisor.discover
    chromium = supervisor.install.chromium
    monkeypatch.setattr(discover, "probe_host", lambda *a, **kw: discover.HostFacts())
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {"choice": "kiro_chromium"})

    def state(build: str) -> Any:
        return supervisor.install.InstallState(
            prefix=tmp_path,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=chromium.ChromiumState(
                chromium.CHROMIUM_VERSION, "linux64", True, tmp_path / "exe", build
            ),
        )

    full = sup._choose(state(chromium.BUILD_FULL))
    assert full is not None and full.headless is False
    shell = sup._choose(state(chromium.BUILD_HEADLESS_SHELL))
    assert shell is not None and shell.kind == "kiro_chromium" and shell.headless is True
    # Only Kiro's own Chromium is affected: the person's Chrome keeps its window.
    chrome = tmp_path / "chrome"
    monkeypatch.setattr(discover, "probe_host", lambda *a, **kw: discover.HostFacts(chrome=chrome))
    sup_auto = HarnessSupervisor(tmp_path, config_reader=lambda: {"choice": "auto"})
    user = sup_auto._choose(state(chromium.BUILD_HEADLESS_SHELL))
    assert user is not None and user.kind == "user_chrome" and user.headless is False


# ── "Automatic" falls back to Kiro's Chromium when Chrome cannot connect ──


def _auto_fallback_sup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, choice: str, chromium_exe: Path | None
) -> tuple[HarnessSupervisor, list[str], dict[str, str | None]]:
    """A supervisor on a display host with Chrome found; records which browser each start used."""
    discover = supervisor.discover
    chromium = supervisor.install.chromium
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    facts = discover.HostFacts(chrome=tmp_path / "chrome", chrome_profile=profile)
    monkeypatch.setattr(discover, "probe_host", lambda *a, **kw: facts)
    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda home: supervisor.install.InstallState(
            prefix=home,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=chromium.ChromiumState(
                chromium.CHROMIUM_VERSION,
                "linux64",
                chromium_exe is not None,
                chromium_exe,
                chromium.BUILD_FULL,
            ),
        ),
    )
    sup = HarnessSupervisor(tmp_path / "h", config_reader=lambda: {"choice": choice})
    monkeypatch.setattr(sup, "runtime_dir", lambda: tmp_path / "h" / "run")
    chrome_url: dict[str, str | None] = {"url": None}

    async def devtools(_profile: Path) -> str | None:
        return chrome_url["url"]

    monkeypatch.setattr(supervisor, "_devtools_ws_url", devtools)
    _held_outside_the_sandbox(monkeypatch)
    used: list[str] = []

    async def launch(choice_: Any, state: Any, names: Any = frozenset()) -> Any:
        used.append(f"kiro_chromium headless={choice_.headless}")
        raise supervisor.BrowserUnavailable("stop after the launch was chosen")

    real_user_url = sup._user_browser_ws_url

    async def user_url(choice_: Any) -> str:
        used.append(choice_.kind)
        await real_user_url(choice_)
        raise supervisor.BrowserUnavailable("stop after the connect was chosen")

    real_launch = sup._launch_chromium
    if chromium_exe is not None:
        monkeypatch.setattr(sup, "_launch_chromium", launch)
    else:

        async def launch_missing(choice_: Any, state: Any, names: Any = frozenset()) -> Any:
            used.append(f"kiro_chromium headless={choice_.headless}")
            return await real_launch(choice_, state, names)

        monkeypatch.setattr(sup, "_launch_chromium", launch_missing)
    monkeypatch.setattr(sup, "_user_browser_ws_url", user_url)
    return sup, used, chrome_url


@pytest.mark.asyncio
async def test_automatic_uses_kiro_chromium_when_chrome_remote_debugging_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "kiro-chrome"
    sup, used, chrome_url = _auto_fallback_sup(
        tmp_path, monkeypatch, choice="auto", chromium_exe=exe
    )
    assert sup.status()["browser"]["kind"] == "user_chrome"
    with pytest.raises(supervisor.BrowserUnavailable, match="launch was chosen"):
        await sup.ensure()
    assert used == ["kiro_chromium headless=False"]
    assert sup.status()["browser"] == {"kind": "kiro_chromium", "headless": False}
    # Remote debugging turned on: the next start goes back to the person's Chrome.
    chrome_url["url"] = "ws://127.0.0.1:1/devtools/browser/x"
    with pytest.raises(supervisor.BrowserUnavailable, match="connect was chosen"):
        await sup.ensure()
    assert used[-1] == "user_chrome"
    assert sup.status()["browser"]["kind"] == "user_chrome"


@pytest.mark.asyncio
async def test_automatic_fallback_without_a_downloaded_chromium_offers_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status names Kiro's Chromium as missing, which is what puts Install on the card."""
    sup, used, _ = _auto_fallback_sup(tmp_path, monkeypatch, choice="auto", chromium_exe=None)
    with pytest.raises(supervisor.BrowserUnavailable, match="switched to its own Chromium"):
        await sup.ensure()
    status = sup.status()
    assert status["browser"]["kind"] == "kiro_chromium"
    assert status["chromium"]["present"] is False
    assert "Install" in status["detail"]


@pytest.mark.asyncio
async def test_a_hand_picked_chrome_still_fails_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup, used, _ = _auto_fallback_sup(
        tmp_path, monkeypatch, choice="user_chrome", chromium_exe=tmp_path / "kiro-chrome"
    )
    with pytest.raises(supervisor.BrowserUnavailable, match="Chrome is not accepting"):
        await sup.ensure()
    assert used == ["user_chrome"]
    assert sup.status()["browser"]["kind"] == "user_chrome"


# ── "Automatic" on Windows tries Edge before Kiro's Chromium ──


def _win_auto_sup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    edge: bool,
    live: set[str],
    choice: str = "auto",
    chromium_present: bool = True,
    key: str = "win32",
    chrome: bool = True,
) -> tuple[HarnessSupervisor, list[str], set[str]]:
    """A display host with Chrome and Edge, each unless turned off.

    *live* names the browsers with a live port. *key* is the platform the discovery
    sees. Returns the supervisor, the browsers each start used, and *live* itself so a
    test can turn a browser's debugging on later.
    """
    discover = supervisor.discover
    chromium = supervisor.install.chromium
    profiles = {"user_chrome": tmp_path / "chrome-profile", "edge": tmp_path / "edge-profile"}
    for profile in profiles.values():
        profile.mkdir()
    facts = discover.HostFacts(
        chrome=tmp_path / "chrome.exe" if chrome else None,
        chrome_profile=profiles["user_chrome"] if chrome else None,
        edge=tmp_path / "msedge.exe" if edge else None,
        edge_profile=profiles["edge"] if edge else None,
    )
    monkeypatch.setattr(discover, "probe_host", lambda *a, **kw: facts)
    real_key = discover.platform_key
    monkeypatch.setattr(
        discover, "platform_key", lambda system=None: key if system is None else real_key(system)
    )
    exe = tmp_path / "kiro-chrome" if chromium_present else None
    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda home: supervisor.install.InstallState(
            prefix=home,
            installed=True,
            version=HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=chromium.ChromiumState(
                chromium.CHROMIUM_VERSION, "win64", exe is not None, exe, chromium.BUILD_FULL
            ),
        ),
    )
    sup = HarnessSupervisor(tmp_path / "h", config_reader=lambda: {"choice": choice})
    monkeypatch.setattr(sup, "runtime_dir", lambda: tmp_path / "h" / "run")

    async def devtools(profile: Path) -> str | None:
        kind = next(k for k, p in profiles.items() if p == profile)
        return f"ws://127.0.0.1:1/devtools/browser/{kind}" if kind in live else None

    monkeypatch.setattr(supervisor, "_devtools_ws_url", devtools)
    _held_outside_the_sandbox(monkeypatch)
    used: list[str] = []
    real_launch = sup._launch_chromium
    real_user_url = sup._user_browser_ws_url

    async def launch(choice_: Any, state: Any, names: Any = frozenset()) -> Any:
        used.append(f"kiro_chromium headless={choice_.headless}")
        if state.chromium.executable is None:
            return await real_launch(choice_, state)
        raise supervisor.BrowserUnavailable("stop after the launch was chosen")

    async def user_url(choice_: Any) -> str:
        used.append(choice_.kind)
        await real_user_url(choice_)
        raise supervisor.BrowserUnavailable("stop after the connect was chosen")

    monkeypatch.setattr(sup, "_launch_chromium", launch)
    monkeypatch.setattr(sup, "_user_browser_ws_url", user_url)
    return sup, used, live


@pytest.mark.asyncio
async def test_automatic_on_windows_uses_edge_when_chrome_remote_debugging_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup, used, live = _win_auto_sup(tmp_path, monkeypatch, edge=True, live={"edge"})
    assert sup.status()["browser"]["kind"] == "user_chrome"
    with pytest.raises(supervisor.BrowserUnavailable, match="connect was chosen"):
        await sup.ensure()
    assert used == ["edge"]
    # No browser is held after the stub stops the start: status re-picks, and must
    # name the browser the start used, not Chrome and not Kiro's Chromium.
    assert sup.status()["browser"] == {"kind": "edge", "headless": False}
    # Chrome's remote debugging turned on: the next start goes back to Chrome.
    live.add("user_chrome")
    with pytest.raises(supervisor.BrowserUnavailable, match="connect was chosen"):
        await sup.ensure()
    assert used[-1] == "user_chrome"
    assert sup.status()["browser"]["kind"] == "user_chrome"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edge", "chrome"),
    [(True, True), (False, True), (True, False)],
    ids=["edge-off", "no-edge", "edge-only-off"],
)
async def test_automatic_on_windows_uses_kiro_chromium_when_edge_cannot_connect_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edge: bool, chrome: bool
) -> None:
    sup, used, _ = _win_auto_sup(tmp_path, monkeypatch, edge=edge, live=set(), chrome=chrome)
    with pytest.raises(supervisor.BrowserUnavailable, match="launch was chosen"):
        await sup.ensure()
    assert used == ["kiro_chromium headless=False"]
    assert sup.status()["browser"] == {"kind": "kiro_chromium", "headless": False}


@pytest.mark.asyncio
async def test_automatic_on_windows_with_edge_off_still_offers_the_chromium_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup, used, _ = _win_auto_sup(
        tmp_path, monkeypatch, edge=True, live=set(), chromium_present=False
    )
    with pytest.raises(supervisor.BrowserUnavailable, match="switched to its own Chromium"):
        await sup.ensure()
    assert used == ["kiro_chromium headless=False"]
    status = sup.status()
    assert status["browser"]["kind"] == "kiro_chromium"
    assert status["chromium"]["present"] is False
    assert "Install" in status["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "live", "expected", "stop"),
    [
        ("user_chrome", {"edge"}, "user_chrome", "Chrome is not accepting"),
        ("auto", {"user_chrome", "edge"}, "user_chrome", "connect was chosen"),
    ],
    ids=["hand-picked-chrome-fails", "chrome-live-wins"],
)
async def test_windows_chrome_rows_are_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    live: set[str],
    expected: str,
    stop: str,
) -> None:
    sup, used, _ = _win_auto_sup(tmp_path, monkeypatch, edge=True, live=live, choice=choice)
    with pytest.raises(supervisor.BrowserUnavailable, match=stop):
        await sup.ensure()
    assert used == [expected]
    assert sup.status()["browser"]["kind"] == expected


@pytest.mark.asyncio
async def test_windows_edge_only_still_picks_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup, used, _ = _win_auto_sup(tmp_path, monkeypatch, edge=True, live={"edge"}, chrome=False)
    with pytest.raises(supervisor.BrowserUnavailable, match="connect was chosen"):
        await sup.ensure()
    assert used == ["edge"]
    assert sup.status()["browser"]["kind"] == "edge"


@pytest.mark.asyncio
async def test_automatic_off_windows_never_tries_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup, used, _ = _win_auto_sup(tmp_path, monkeypatch, edge=True, live={"edge"}, key="linux")
    with pytest.raises(supervisor.BrowserUnavailable, match="launch was chosen"):
        await sup.ensure()
    assert used == ["kiro_chromium headless=False"]
    assert sup.status()["browser"]["kind"] == "kiro_chromium"
