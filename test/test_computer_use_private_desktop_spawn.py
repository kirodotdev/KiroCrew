"""What the private desktop's programs start with (``private_desktop_spawn``), and its
hold on its own display (``x11_wire`` peer guards and requests).

Builders and readers only, so every row runs without starting a program: the argv and
config rows compare text, the cookie rows read the bytes back with the X client's own
authority parser, the reader rows use real pipes, and the census reads a fixture process
table under ``tmp_path``. "Root-owned chain" is the module's ``secure_chain``, replaced by
a predicate that records what it accepted, because a test cannot make a root-owned
folder. The sealed memfd needs Linux and its row is skipped elsewhere.

The display rows:

* A peer guard registered for a display number decides every socket that connects for
  that display, before a byte is sent: a refusal raises at once, without trying the
  next candidate, and a pass is used as it is. Displays with no guard are unchanged.
* ``admits_without_auth`` is the start check that a server with no readable authority,
  which would let every local client in, is never published.
* ``move_window`` is ConfigureWindow with x and y only.

Their listeners are real unix sockets under the suite's short socket root; the setup rows
use the fake X server over a socketpair with an injected clock.
"""

from __future__ import annotations

import errno
import importlib
import os
import socket
import stat
import struct
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeXServer, connect_fake, fake_failed_reply, fake_setup_reply
from defusedxml import ElementTree

from kiro_crew.computer_use import x11_wire
from kiro_crew.computer_use.types import PLATFORM_MACOS
from kiro_crew.dbus_client import parse_address
from kiro_crew.testing import synthetic_credentials
from kiro_crew.testing.wait import default_timeout

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="pipes, poll and modes are POSIX")
_POSIX_PATHS = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the private desktop's paths, bus addresses and os.pread are POSIX",
)


_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="a sealed memfd is Linux only"
)


def _memfd_refusal(*, through_libc: bool = False) -> "int | None":
    """``None`` when this host makes a memfd with the cookie's flags, else the errno a start gets.

    It allocates one, through ``os`` unless *through_libc* or ``os`` has none, so a missing
    API (``ENOTSUP``) and a host that denies the call, such as a seccomp profile, both read.
    """
    import ctypes

    flags = 0x0003  # MFD_CLOEXEC | MFD_ALLOW_SEALING
    create = None if through_libc else getattr(os, "memfd_create", None)
    try:
        if create is not None:
            os.close(create("kirocrew-probe", flags))
            return None
        libc_create = getattr(ctypes.CDLL(None, use_errno=True), "memfd_create", None)
    except OSError as exc:
        return exc.errno if create is not None else errno.ENOTSUP
    if libc_create is None:
        return errno.ENOTSUP
    fd = libc_create(b"kirocrew-probe", ctypes.c_uint(flags))
    if fd < 0:
        return ctypes.get_errno()
    os.close(fd)
    return None


def _refused_for_want_of_memfd(spawn, cookie: bytes, refusal: "int | None") -> bool:
    """Where this host makes no memfd, assert the start is refused with its errno and say so."""
    if refusal is None:
        return False
    with pytest.raises(OSError) as raised:
        spawn.sealed_cookie_fd(cookie)
    assert raised.value.errno == refusal
    return True


_HIGH_FD = 1500


def _frozen() -> float:
    """The readers' clock: frozen, so a deadline of ``default_timeout()`` only bounds a hang."""
    return 0.0


#: System folders, as their real paths read here (``/etc`` is ``/private/etc`` on macOS).
_SYSTEM = ("/usr", "/bin", "/sbin", "/etc", "/private/etc")


@pytest.fixture
def spawn(monkeypatch: pytest.MonkeyPatch):
    module = importlib.import_module("kiro_crew.computer_use.private_desktop_spawn")
    accepted: set[str] = set()

    def system_only(path: Path) -> bool:
        ok = str(path).startswith(_SYSTEM)
        if ok:
            accepted.add(str(path))
        return ok

    monkeypatch.setattr(module, "secure_chain", system_only)
    module.accepted = accepted
    return module


@pytest.fixture
def gen(spawn, tmp_path: Path):
    leaf = tmp_path / "computer-use-desktop"
    leaf.mkdir(mode=0o700)
    generation = spawn.Generation(leaf=str(leaf), token="0a1b2c3d")
    os.mkdir(generation.root, 0o700)
    for name in (generation.run, generation.home, generation.tmp):
        os.mkdir(name, 0o700)
    return generation


_APP = "/usr/bin/gedit\0gedit"


def _base() -> dict[str, str]:
    return {
        "PATH": "/home/someone/.local/bin:/usr/bin",
        "HOME": "/home/someone",
        "TMPDIR": "/home/someone/tmp",
        "USER": "someone",
        "LOGNAME": "someone",
        "LANG": "en_US.UTF-8",
        "LC_TIME": "C",
        "TZ": "UTC",
        "DISPLAY": "localhost:10.0",
        "WAYLAND_DISPLAY": "wayland-0",
        "XAUTHORITY": "/home/someone/.Xauthority",
        "XDG_DATA_DIRS": "/home/someone/.local/share/flatpak/exports/share:/usr/share",
        "XDG_CONFIG_HOME": "/home/someone/.config",
        "XDG_CURRENT_DESKTOP": "GNOME",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        "AT_SPI_BUS_ADDRESS": "unix:path=/run/user/1000/at-spi/bus",
        "NO_AT_BRIDGE": "1",
        "GTK_MODULES": "/home/someone/evil.so",
        "PYTHONPATH": "/home/someone/py",
        "LD_PRELOAD": "/home/someone/hook.so",
        "AWS_SECRET_ACCESS_KEY": synthetic_credentials.aws_secret(),
        "GITHUB_TOKEN": synthetic_credentials.github_classic(),
        "SLACK_BOT_TOKEN": synthetic_credentials.SAMPLE_SLACK_BOT_TOKEN,
    }


# Xvfb and the cookie.


def test_xvfb_argv_is_exact_and_names_no_display(spawn) -> None:
    argv = spawn.xvfb_argv("/usr/bin/Xvfb", displayfd=7, auth_fd=9)
    assert argv == [
        "/usr/bin/Xvfb",
        "-displayfd",
        "7",
        "-auth",
        "/proc/self/fd/9",
        "-nolisten",
        "tcp",
        "-noreset",
        "-s",
        "0",
        "-dpms",
        "-extension",
        "MIT-SHM",
        "-screen",
        "0",
        "3200x2000x24",
    ]
    # Another gateway's discovery adopts only a server whose command line names :N.
    assert not any(arg.startswith(":") and arg[1:].isdecimal() for arg in argv)
    assert "-ac" not in argv and "-listen" not in argv
    assert argv[argv.index("-extension") + 1] == "MIT-SHM"


def test_the_apps_copy_is_found_by_the_client_for_its_display_only(spawn, gen) -> None:
    # A line feed and a carriage return inside the cookie: the copy is written and read
    # as bytes, so neither may be translated on any platform.
    cookie = b"\x8f\n\r7j\xb8\xfbW\x82\nY\x99B#*\xe2"
    assert len(cookie) == x11_wire.COOKIE_LENGTH
    spawn.write_apps_cookie(gen, cookie, display=42)
    data = Path(gen.xauthority).read_bytes()
    found = x11_wire.find_cookie(data, hostname="any-host", display=42)
    assert found is not None and found.data == cookie
    assert x11_wire.find_cookie(data, hostname="any-host", display=43) is None


def test_the_servers_entry_matches_any_display(spawn) -> None:
    cookie = spawn.new_cookie()
    entry = spawn.authority_entry(cookie)
    for number in (0, 7, 65535):
        found = x11_wire.find_cookie(entry, hostname="h", display=number)
        assert found is not None and found.data == cookie


def test_two_starts_get_different_cookies_and_tokens(spawn) -> None:
    assert spawn.new_cookie() != spawn.new_cookie()
    assert len(spawn.new_cookie()) == x11_wire.COOKIE_LENGTH
    first, second = spawn.new_token(), spawn.new_token()
    assert first != second and len(first) == 8 and int(first, 16) >= 0


def test_a_cookie_of_another_length_is_refused(spawn) -> None:
    with pytest.raises(ValueError):
        spawn.authority_entry(b"short")


@_POSIX_ONLY
def test_the_apps_copy_is_private_new_and_never_through_a_link(spawn, gen) -> None:
    cookie = spawn.new_cookie()
    spawn.write_apps_cookie(gen, cookie, display=1)
    assert stat.S_IMODE(os.lstat(gen.xauthority).st_mode) == 0o600
    with pytest.raises(FileExistsError):
        spawn.write_apps_cookie(gen, cookie, display=1)
    os.unlink(gen.xauthority)
    target = Path(gen.root) / "elsewhere"
    os.symlink(target, gen.xauthority)
    with pytest.raises(OSError):
        spawn.write_apps_cookie(gen, cookie, display=1)
    assert not target.exists()


@_LINUX_ONLY
def test_the_servers_memfd_is_sealed_against_every_change(spawn) -> None:
    import fcntl

    cookie = spawn.new_cookie()
    if _refused_for_want_of_memfd(spawn, cookie, _memfd_refusal()):
        return
    fd = spawn.sealed_cookie_fd(cookie)
    try:
        assert os.pread(fd, 4096, 0) == spawn.authority_entry(cookie)
        # SHRINK, GROW, WRITE and SEAL by Linux's own values, which a Python built against
        # older headers does not name.
        seals = 0x000F
        assert fcntl.fcntl(fd, 1034) & seals == seals
        assert fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC
        for change in (
            lambda: os.pwrite(fd, b"\0" * 4, 0),
            lambda: os.ftruncate(fd, 0),
            lambda: os.ftruncate(fd, 4096),
            lambda: fcntl.fcntl(fd, 1033, 0),
        ):
            with pytest.raises(PermissionError):
                change()
        with open(f"/proc/self/fd/{fd}", "rb") as reopened:
            assert reopened.read() == spawn.authority_entry(cookie)
    finally:
        os.close(fd)


#: The fcntl and os names a Python built against older headers may lack.
_SEAL_NAMES = (
    "F_ADD_SEALS",
    "F_GET_SEALS",
    "F_SEAL_SEAL",
    "F_SEAL_SHRINK",
    "F_SEAL_GROW",
    "F_SEAL_WRITE",
)
_MFD_NAMES = ("MFD_ALLOW_SEALING", "MFD_CLOEXEC")


@_POSIX_PATHS
def test_the_memfd_takes_linuxs_values_when_this_python_names_none(
    spawn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build with ``memfd_create`` but no seal names still seals with the kernel's values."""
    calls: list[tuple[int, int]] = []
    made: list[tuple[int, int]] = []

    def fcntl_call(_fd: int, cmd: int, arg: int = 0) -> int:
        calls.append((cmd, arg))
        return 0x000F if cmd == 1034 else 0

    def memfd_create(_name: str, flags: int) -> int:
        fd = os.open(tmp_path / f"memfd{len(made)}", os.O_RDWR | os.O_CREAT, 0o600)
        made.append((fd, flags))
        return fd

    bare = types.ModuleType("fcntl")
    bare.fcntl = fcntl_call  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fcntl", bare)
    monkeypatch.setattr(spawn.sys, "platform", "linux")
    monkeypatch.setattr(spawn.os, "memfd_create", memfd_create, raising=False)
    for name in _MFD_NAMES:
        monkeypatch.delattr(spawn.os, name, raising=False)
    cookie = spawn.new_cookie()
    fd = spawn.sealed_cookie_fd(cookie)
    try:
        assert made == [(fd, 0x0003)]
        assert calls == [(1033, 0x000F), (1034, 0)]
        assert os.pread(fd, 4096, 0) == spawn.authority_entry(cookie)
    finally:
        os.close(fd)


#: The seals F_GET_SEALS may report: the four requested, the same plus F_SEAL_EXEC (0x20),
#: which a kernel with ``vm.memfd_noexec`` adds by itself, and one with WRITE missing.
@_POSIX_PATHS
@pytest.mark.parametrize("reported, accepted", [(0x000F, True), (0x002F, True), (0x0007, False)])
def test_the_seal_check_wants_the_four_seals_and_allows_more(
    spawn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: int, accepted: bool
) -> None:
    def fcntl_call(_fd: int, cmd: int, arg: int = 0) -> int:
        return reported if cmd == 1034 else 0

    def memfd_create(_name: str, _flags: int) -> int:
        return os.open(tmp_path / "memfd", os.O_RDWR | os.O_CREAT, 0o600)

    bare = types.ModuleType("fcntl")
    bare.fcntl = fcntl_call  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fcntl", bare)
    monkeypatch.setattr(spawn.sys, "platform", "linux")
    monkeypatch.setattr(spawn.os, "memfd_create", memfd_create, raising=False)
    if not accepted:
        with pytest.raises(OSError) as raised:
            spawn.sealed_cookie_fd(spawn.new_cookie())
        assert raised.value.errno == errno.EPERM
        return
    fd = spawn.sealed_cookie_fd(spawn.new_cookie())
    os.close(fd)


@_LINUX_ONLY
def test_the_kernel_seals_the_memfd_by_those_values(spawn, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    for name in _SEAL_NAMES:
        monkeypatch.delattr(fcntl, name, raising=False)
    for name in _MFD_NAMES:
        monkeypatch.delattr(os, name, raising=False)
    cookie = spawn.new_cookie()
    if _refused_for_want_of_memfd(spawn, cookie, _memfd_refusal()):
        return
    fd = spawn.sealed_cookie_fd(cookie)
    try:
        assert fcntl.fcntl(fd, 1034) & 0x000F == 0x000F
        assert fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC
        with pytest.raises(PermissionError):
            os.pwrite(fd, b"\0", 0)
    finally:
        os.close(fd)


@_LINUX_ONLY
def test_a_python_without_memfd_create_seals_through_libcs_own(
    spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    monkeypatch.delattr(os, "memfd_create", raising=False)
    cookie = spawn.new_cookie()
    if _refused_for_want_of_memfd(spawn, cookie, _memfd_refusal(through_libc=True)):
        return
    fd = spawn.sealed_cookie_fd(cookie)
    try:
        assert os.pread(fd, 4096, 0) == spawn.authority_entry(cookie)
        assert fcntl.fcntl(fd, 1034) & 0x000F == 0x000F
        assert fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC
        assert os.readlink(f"/proc/self/fd/{fd}").startswith(f"/memfd:{spawn.MEMFD_NAME}")
    finally:
        os.close(fd)


@_POSIX_PATHS
def test_a_system_with_no_memfd_create_refuses_with_an_os_error(
    spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spawn.sys, "platform", "linux")
    monkeypatch.delattr(spawn.os, "memfd_create", raising=False)
    monkeypatch.setattr(spawn, "_libc", lambda: types.SimpleNamespace())
    with pytest.raises(OSError) as raised:
        spawn.sealed_cookie_fd(spawn.new_cookie())
    assert raised.value.errno == errno.ENOTSUP


@_POSIX_PATHS
def test_an_interpreter_with_no_libc_to_load_refuses_with_enotsup(
    spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_libc() -> None:
        raise OSError("no dynamic libc")

    monkeypatch.setattr(spawn.sys, "platform", "linux")
    monkeypatch.delattr(spawn.os, "memfd_create", raising=False)
    monkeypatch.setattr(spawn, "_libc", no_libc)
    with pytest.raises(OSError) as raised:
        spawn.sealed_cookie_fd(spawn.new_cookie())
    assert raised.value.errno == errno.ENOTSUP


def test_the_memfd_is_refused_off_linux(spawn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spawn.sys, "platform", "darwin")
    with pytest.raises(OSError):
        spawn.sealed_cookie_fd(spawn.new_cookie())


# The session bus and the accessibility bus.


@_POSIX_PATHS
def test_the_session_bus_config_listens_on_one_path_and_activates_nothing(spawn, gen) -> None:
    root = ElementTree.fromstring(spawn.session_conf(gen))
    assert root.tag == "busconfig"
    assert [e.text for e in root.iter("type")] == ["session"]
    assert [e.text for e in root.iter("auth")] == ["EXTERNAL"]
    listens = [e.text for e in root.iter("listen")]
    assert listens == [spawn.bus_address(gen)]
    assert parse_address(listens[0]) == [("path", gen.bus)]
    tags = {e.tag for e in root.iter()}
    assert not tags & {"servicedir", "standard_session_servicedirs", "include", "includedir"}


def test_the_session_bus_policy_lets_its_clients_send_receive_and_own(spawn, gen) -> None:
    # With no receive rule dbus-daemon drops every reply to its clients, Hello's included.
    root = ElementTree.fromstring(spawn.session_conf(gen))
    (policy,) = root.iter("policy")
    assert policy.attrib == {"context": "default"}
    rules = [(e.tag, e.attrib) for e in policy]
    assert rules == [
        ("allow", {"send_destination": "*"}),
        ("allow", {"receive_sender": "*"}),
        ("allow", {"own": "*"}),
    ]


@_POSIX_PATHS
def test_the_bus_paths_are_escaped_for_both_xml_and_dbus(spawn, tmp_path: Path) -> None:
    leaf = tmp_path / "a b&c<d>'e\"f,g;h=%"
    generation = spawn.Generation(leaf=str(leaf), token="00000000")
    text = spawn.session_conf(generation)
    root = ElementTree.fromstring(text)
    (listen,) = [e.text for e in root.iter("listen")]
    assert parse_address(listen) == [("path", generation.bus)]
    assert ";" not in listen and "," not in listen and " " not in listen
    for markup in "&<>'\"":
        assert markup not in listen


def test_dbus_daemon_argv_is_exact(spawn, gen) -> None:
    assert spawn.dbus_argv("/usr/bin/dbus-daemon", gen, print_fd=11) == [
        "/usr/bin/dbus-daemon",
        "--nofork",
        "--nopidfile",
        f"--config-file={gen.session_conf}",
        "--print-address=11",
    ]
    assert spawn.launcher_argv("/usr/libexec/at-spi-bus-launcher") == [
        "/usr/libexec/at-spi-bus-launcher",
        "--launch-immediately",
    ]


@_POSIX_PATHS
def test_an_accessibility_address_under_run_is_accepted(spawn, gen) -> None:
    address = f"unix:path={gen.run}/at-spi/bus_0,guid=0123456789abcdef"
    assert spawn.a11y_address(address, gen) == address


@pytest.mark.parametrize(
    "address",
    [
        "unix:abstract=/tmp/dbus-x",
        "tcp:host=127.0.0.1,port=1",
        "unix:path={run}/at-spi/bus_0;unix:path={run}/at-spi/bus_1",
        "unix:path=/run/user/1000/at-spi/bus_0",
        "unix:path={run}/../evil/bus",
        "unix:path={run}",
        "unix:path={run}x/bus",
        "unix:path=%zz",
        "",
        "unix:abstract={run}/at-spi/bus_0",
        "tcp:host=127.0.0.1,port=1;unix:path={run}/at-spi/bus_0",
    ],
    ids=[
        "abstract",
        "tcp",
        "two",
        "outside",
        "dotdot",
        "run-itself",
        "sibling",
        "bad-escape",
        "empty",
        "abstract-under-run",
        "tcp-first",
    ],
)
def test_any_other_accessibility_address_fails_the_start(spawn, gen, address: str) -> None:
    """Each is the launcher's own choice, so each is the one failure a retry cannot clear."""
    with pytest.raises(spawn.A11yBusOutside) as failed:
        spawn.a11y_address(address.format(run=gen.run), gen)
    assert isinstance(failed.value, spawn.StartFailed)


# Environments.


def _path_entries(env: dict[str, str]) -> list[str]:
    entries = []
    for name, value in env.items():
        if name == "DBUS_SESSION_BUS_ADDRESS" or name == "AT_SPI_BUS_ADDRESS":
            entries.extend(path for _kind, path in parse_address(value))
            continue
        entries.extend(part for part in value.split(os.pathsep) if part.startswith("/"))
    return entries


def _all_envs(spawn, gen) -> dict[str, dict[str, str]]:
    a11y = f"unix:path={gen.run}/at-spi/bus_3"
    return {
        "helper": spawn.helper_env(gen, _base()),
        "launcher": spawn.launcher_env(gen, _base(), display=3),
        "app": spawn.app_env(gen, _base(), _APP, display=3, a11y=a11y),
    }


@_POSIX_PATHS
def test_every_path_is_inside_the_start_or_on_a_root_owned_chain(spawn, gen) -> None:
    for which, env in _all_envs(spawn, gen).items():
        for entry in _path_entries(env):
            inside = entry == gen.root or entry.startswith(gen.root + os.sep)
            assert inside or entry in spawn.accepted, (which, entry)


@_POSIX_PATHS
def test_no_secret_and_no_session_of_the_gateway_reaches_a_program(spawn, gen) -> None:
    secrets = {
        _base()[name] for name in ("AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "SLACK_BOT_TOKEN")
    }
    for which, env in _all_envs(spawn, gen).items():
        joined = "\n".join(f"{k}={v}" for k, v in env.items())
        assert not any(secret in joined for secret in secrets), which
        for name in ("GTK_MODULES", "PYTHONPATH", "LD_PRELOAD", "NO_AT_BRIDGE", "WAYLAND_DISPLAY"):
            assert name not in env, (which, name)
        assert "/home/someone" not in joined, which
        assert env["HOME"] == gen.home and env["TMPDIR"] == gen.tmp
        assert env["XDG_CONFIG_HOME"].startswith(gen.home + os.sep)
        assert env["LANG"] == "en_US.UTF-8" and env["LC_TIME"] == "C"


@_POSIX_PATHS
def test_the_apps_environment_names_the_private_desktop_only(spawn, gen) -> None:
    a11y = f"unix:path={gen.run}/at-spi/bus_3"
    env = spawn.app_env(gen, _base(), _APP, display=3, a11y=a11y)
    assert env["DISPLAY"] == ":3"
    assert env["XAUTHORITY"] == gen.xauthority
    assert env["DBUS_SESSION_BUS_ADDRESS"] == spawn.bus_address(gen)
    assert env["AT_SPI_BUS_ADDRESS"] == a11y
    assert env["XDG_RUNTIME_DIR"] == gen.run
    assert env["XDG_SESSION_TYPE"] == "x11"
    assert env["GSETTINGS_BACKEND"] == "memory"
    assert env["GSK_RENDERER"] == "cairo"
    assert "XDG_CURRENT_DESKTOP" not in env


@_POSIX_PATHS
def test_the_launcher_gets_the_display_and_keeps_gsettings_in_memory(spawn, gen) -> None:
    env = spawn.launcher_env(gen, _base(), display=5)
    assert env["DISPLAY"] == ":5" and env["XAUTHORITY"] == gen.xauthority
    assert env["GSETTINGS_BACKEND"] == "memory"
    assert "AT_SPI_BUS_ADDRESS" not in env
    helper = spawn.helper_env(gen, _base())
    assert "DISPLAY" not in helper and "DBUS_SESSION_BUS_ADDRESS" not in helper


def test_a_bad_accessibility_address_never_reaches_an_app(spawn, gen) -> None:
    with pytest.raises(spawn.StartFailed):
        spawn.app_env(gen, _base(), _APP, display=3, a11y="unix:abstract=/tmp/x")


@_POSIX_PATHS
def test_system_folders_off_a_root_owned_chain_are_dropped(spawn, monkeypatch) -> None:
    monkeypatch.setattr(spawn, "secure_chain", lambda path: str(path) == "/usr/share")
    assert spawn.system_dirs(("/opt/evil", "/usr/share")) == "/usr/share"
    with pytest.raises(spawn.StartFailed):
        spawn.system_dirs(("/opt/evil",))


def test_without_session_drops_every_session_name(spawn) -> None:
    kept = spawn.without_session({**_base(), "SWAYSOCK": "/x", "XDG_RUNTIME_DIR": "/run/user/1"})
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
        assert name not in kept
    assert not any(name.startswith("XDG_") for name in kept)
    assert "SWAYSOCK" not in kept and kept["LANG"] == "en_US.UTF-8"


# Readers.


def _pipe_with(data: bytes) -> int:
    read_end, write_end = os.pipe()
    os.write(write_end, data)
    os.close(write_end)
    return read_end


@_POSIX_ONLY
def test_the_reader_works_past_descriptor_1023(spawn) -> None:
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard <= _HIGH_FD:
        pytest.skip(f"the hard RLIMIT_NOFILE ({hard}) leaves no descriptor {_HIGH_FD}")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, _HIGH_FD + 1), hard))
    read_end = _pipe_with(b"17\n")
    try:
        os.dup2(read_end, _HIGH_FD)
        os.close(read_end)
        assert spawn.read_display_number(_HIGH_FD, deadline=default_timeout(), clock=_frozen) == 17
    finally:
        os.close(_HIGH_FD)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@_POSIX_ONLY
@pytest.mark.parametrize(
    "data",
    [b"", b"abc\n", b"65536\n", b"1234567\n", b"\n", b"123456789", b"-1\n", b"\xff\n"],
    ids=["eof", "letters", "too-high", "seven-digits", "empty", "no-newline", "sign", "binary"],
)
def test_a_display_answer_that_is_not_a_number_fails(spawn, data: bytes) -> None:
    fd = _pipe_with(data)
    try:
        with pytest.raises(spawn.StartFailed):
            spawn.read_display_number(fd, deadline=default_timeout(), clock=_frozen)
    finally:
        os.close(fd)


@_POSIX_ONLY
def test_a_display_number_is_read(spawn) -> None:
    for data, number in ((b"0\n", 0), (b"65535\n", 65535), (b"12\nrest", 12)):
        fd = _pipe_with(data)
        try:
            assert (
                spawn.read_display_number(fd, deadline=default_timeout(), clock=_frozen) == number
            )
        finally:
            os.close(fd)


@_POSIX_ONLY
@pytest.mark.parametrize(
    "data, limit, line",
    [(b"1234567\n", 8, b"1234567"), (b"12345678\n", 8, None), (b"12", 8, None)],
    ids=["fits", "one-past", "eof-mid-line"],
)
def test_a_line_fits_its_limit_with_the_newline(spawn, data: bytes, limit: int, line) -> None:
    fd = _pipe_with(data)
    try:
        if line is None:
            with pytest.raises(spawn.StartFailed):
                spawn.read_line(fd, limit=limit, deadline=default_timeout(), clock=_frozen)
        else:
            assert (
                spawn.read_line(fd, limit=limit, deadline=default_timeout(), clock=_frozen) == line
            )
    finally:
        os.close(fd)


@_POSIX_ONLY
def test_a_watched_process_ending_first_fails_the_read(spawn) -> None:
    read_end, write_end = os.pipe()
    ended = _pipe_with(b"x")
    try:
        with pytest.raises(spawn.StartFailed, match="ended"):
            spawn.read_display_number(
                read_end, deadline=default_timeout(), clock=_frozen, watch=(ended,)
            )
    finally:
        for fd in (read_end, write_end, ended):
            os.close(fd)


@_POSIX_ONLY
def test_a_passed_deadline_fails_the_read_without_waiting(spawn) -> None:
    read_end, write_end = os.pipe()
    try:
        with pytest.raises(spawn.StartFailed, match="in time"):
            spawn.read_line(read_end, limit=8, deadline=0, clock=_frozen)
    finally:
        os.close(read_end)
        os.close(write_end)


@_POSIX_ONLY
def test_the_bus_address_must_be_the_one_it_was_given(spawn, gen) -> None:
    good = f"{spawn.bus_address(gen)},guid=0123456789abcdef0123456789abcdef\n".encode()
    fd = _pipe_with(good)
    try:
        assert spawn.read_bus_address(
            fd, gen, deadline=default_timeout(), clock=_frozen
        ) == spawn.bus_address(gen)
    finally:
        os.close(fd)
    for bad in (b"unix:path=/tmp/other,guid=1\n", b"unix:abstract=/x\n", b"x" * 2048):
        fd = _pipe_with(bad)
        try:
            with pytest.raises(spawn.StartFailed):
                spawn.read_bus_address(fd, gen, deadline=default_timeout(), clock=_frozen)
        finally:
            os.close(fd)


# The group census.


def _proc(
    root: Path, pid: int, *, ppid: int, pgrp: int, sid: int, comm: str = "x", state: str = "S"
) -> None:
    folder = root / str(pid)
    folder.mkdir()
    tail = " ".join(["0"] * 30)
    line = f"{pid} ({comm}) {state} {ppid} {pgrp} {sid} {tail}\n"
    (folder / "stat").write_bytes(line.encode())


def test_the_census_counts_by_group_session_and_parent(spawn, tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    _proc(proc, 1, ppid=0, pgrp=1, sid=1)
    _proc(proc, 100, ppid=1, pgrp=100, sid=100, comm="python) S 1 1 1")
    _proc(proc, 101, ppid=100, pgrp=100, sid=100)
    _proc(proc, 150, ppid=1, pgrp=100, sid=100, comm="at-spi2-registryd")
    _proc(proc, 160, ppid=101, pgrp=160, sid=100)
    _proc(proc, 170, ppid=101, pgrp=170, sid=170)
    _proc(proc, 180, ppid=1, pgrp=180, sid=100)
    _proc(proc, 200, ppid=1, pgrp=200, sid=200)
    (proc / "self").mkdir()
    found = spawn.census(100, proc_root=proc)
    assert found == spawn.Census(members=(100, 101, 150, 160, 170, 180), strays=(160, 170, 180))


def test_the_census_leaves_out_an_ended_process_as_the_supervisor_does(spawn, tmp_path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    _proc(proc, 100, ppid=1, pgrp=100, sid=100, state="Z")  # the supervisor, not reaped yet
    _proc(proc, 101, ppid=1, pgrp=100, sid=100, state="Z")
    _proc(proc, 102, ppid=1, pgrp=102, sid=100, state="X")
    assert spawn.census(100, proc_root=proc) == spawn.Census(members=(), strays=())
    _proc(proc, 103, ppid=1, pgrp=103, sid=100, state="D")
    assert spawn.census(100, proc_root=proc) == spawn.Census(members=(103,), strays=(103,))


def test_the_census_is_unknown_when_proc_cannot_be_read_in_full(
    spawn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    for pid in (10, 11, 12):
        _proc(proc, pid, ppid=1, pgrp=pid, sid=pid)
    assert spawn.census(10, proc_root=proc, limit=2) is None
    assert spawn.census(10, proc_root=tmp_path / "absent") is None
    monkeypatch.setattr(spawn.backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    listed: list[str] = []
    real_scandir = os.scandir

    def scandir(path: Any = ".") -> Any:
        listed.append(str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert spawn.census(10) is None
    assert "/proc" not in listed


# The private desktop's hold on its own display: peer guards.
needs_path_sockets = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX") or sys.platform == "win32", reason="needs unix path sockets"
)
needs_abstract_sockets = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="abstract unix sockets are Linux only"
)
_NUMBER = 41


@pytest.fixture
def socket_dir(short_sock_dir: Path) -> str:
    return str(short_sock_dir)


@pytest.fixture
def guard_slot() -> Iterator[list]:
    """Unregisters whatever a test registered, so no guard outlives it."""
    unregisters: list = []
    yield unregisters
    for unregister in unregisters:
        unregister()


def _listen(address: str) -> socket.socket:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(address)
    listener.listen(8)
    return listener


def _connect(socket_dir: str, number: int = _NUMBER) -> socket.socket:
    return x11_wire.connect_socket(
        x11_wire.DisplayAddress(number, 0, f":{number}"),
        deadline=default_timeout(),
        clock=lambda: 0.0,
        socket_dir=socket_dir,
    )


def _nothing_was_sent(listener: socket.socket) -> bool:
    listener.settimeout(5)
    peer, _ = listener.accept()
    try:
        peer.settimeout(5)
        return peer.recv(1) == b""
    finally:
        peer.close()


@needs_path_sockets
def test_a_guard_that_refuses_closes_before_any_byte(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))
    seen: list[socket.socket] = []

    def refuse(sock: socket.socket) -> bool:
        seen.append(sock)
        return False

    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, refuse))
        with pytest.raises(x11_wire.X11ForeignSocket):
            _connect(socket_dir)
        assert len(seen) == 1
        assert _nothing_was_sent(listener)
    finally:
        listener.close()


@needs_path_sockets
def test_a_guard_that_raises_refuses(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))

    def broken(_sock: socket.socket) -> bool:
        raise OSError("unreadable")

    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, broken))
        with pytest.raises(x11_wire.X11ForeignSocket):
            _connect(socket_dir)
    finally:
        listener.close()


@needs_path_sockets
def test_a_guard_must_answer_true_itself(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))
    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, lambda _sock: 1))  # type: ignore[arg-type,return-value]
        with pytest.raises(x11_wire.X11ForeignSocket):
            _connect(socket_dir)
    finally:
        listener.close()


@needs_path_sockets
def test_a_guard_that_passes_is_used(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))
    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, lambda _sock: True))
        sock = _connect(socket_dir)
        sock.sendall(b"ok")
        peer, _ = listener.accept()
        assert peer.recv(2) == b"ok"
        peer.close()
        sock.close()
    finally:
        listener.close()


@needs_path_sockets
@needs_abstract_sockets
def test_on_a_guarded_display_a_refused_candidate_is_the_last(socket_dir: str, guard_slot) -> None:
    path = os.path.join(socket_dir, f"X{_NUMBER}")
    abstract = _listen("\0" + path)
    real = _listen(path)
    asked: list[str] = []

    def only_the_path(sock: socket.socket) -> bool:
        peer = sock.getpeername()
        asked.append(peer)
        return not str(peer).startswith(("\0", "b'\\x00"))

    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, only_the_path))
        with pytest.raises(x11_wire.X11ForeignSocket):
            _connect(socket_dir)
        assert len(asked) == 1
        assert _nothing_was_sent(abstract)
        real.settimeout(0)
        with pytest.raises(BlockingIOError):
            real.accept()
    finally:
        abstract.close()
        real.close()


@needs_path_sockets
@needs_abstract_sockets
def test_on_a_guarded_display_a_passing_candidate_skips_the_other(
    socket_dir: str, guard_slot
) -> None:
    path = os.path.join(socket_dir, f"X{_NUMBER}")
    abstract = _listen("\0" + path)
    real = _listen(path)
    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, lambda _sock: True))
        sock = _connect(socket_dir)
        assert sock.getpeername() == ("\0" + path).encode()
        sock.close()
        real.settimeout(0)
        with pytest.raises(BlockingIOError):
            real.accept()
    finally:
        abstract.close()
        real.close()


@needs_path_sockets
def test_a_guard_holds_only_its_own_display(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER + 1}"))
    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, lambda _sock: False))
        _connect(socket_dir, _NUMBER + 1).close()
    finally:
        listener.close()


@needs_path_sockets
def test_unregister_removes_only_its_own_guard(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))
    try:
        first = x11_wire.register_peer_guard(_NUMBER, lambda _sock: True)
        second = x11_wire.register_peer_guard(_NUMBER, lambda _sock: False)
        guard_slot.append(second)
        first()
        with pytest.raises(x11_wire.X11ForeignSocket):
            _connect(socket_dir)
        second()
        _connect(socket_dir).close()
        second()
        _connect(socket_dir).close()
    finally:
        listener.close()


# The start check: no setup without the cookie.


def _setup_through(monkeypatch: pytest.MonkeyPatch, server: FakeXServer) -> None:
    monkeypatch.setattr(x11_wire, "connect_socket", lambda *_a, **_k: server.client)


def test_a_server_that_refuses_a_setup_with_no_cookie_admits_nothing(monkeypatch) -> None:
    with FakeXServer(setup=fake_failed_reply(b"Authorization required")) as server:
        _setup_through(monkeypatch, server)
        display = x11_wire.DisplayAddress(3, 0, ":3")
        assert (
            x11_wire.admits_without_auth(display, deadline=default_timeout(), clock=lambda: 0.0)
            is False
        )
        request = server.setup_request
        assert request is not None and request.auth_name == b"" and request.auth_data == b""


def test_a_server_that_completes_a_setup_with_no_cookie_admits_anyone(monkeypatch) -> None:
    with FakeXServer(setup=fake_setup_reply()) as server:
        _setup_through(monkeypatch, server)
        display = x11_wire.DisplayAddress(3, 0, ":3")
        assert (
            x11_wire.admits_without_auth(display, deadline=default_timeout(), clock=lambda: 0.0)
            is True
        )


@needs_path_sockets
def test_the_no_cookie_check_goes_through_the_guard(socket_dir: str, guard_slot) -> None:
    listener = _listen(os.path.join(socket_dir, f"X{_NUMBER}"))
    try:
        guard_slot.append(x11_wire.register_peer_guard(_NUMBER, lambda _sock: False))
        display = x11_wire.DisplayAddress(_NUMBER, 0, f":{_NUMBER}")
        with pytest.raises(x11_wire.X11ForeignSocket):
            x11_wire.admits_without_auth(
                display, deadline=default_timeout(), clock=lambda: 0.0, socket_dir=socket_dir
            )
        assert _nothing_was_sent(listener)
    finally:
        listener.close()


# Placement: x and y only.


def test_move_window_sends_x_and_y_and_nothing_else() -> None:
    with FakeXServer(handlers={x11_wire.OP_CONFIGURE_WINDOW: lambda _req: None}) as server:
        with connect_fake(server) as conn:
            conn.move_window(0x00A00005, 1600, -20)
            conn.sync()
        (request,) = [r for r in server.requests if r.opcode == x11_wire.OP_CONFIGURE_WINDOW]
        assert request.raw == struct.pack(
            "<BxHIH2xii", 12, 5, 0x00A00005, x11_wire.CONFIGURE_X | x11_wire.CONFIGURE_Y, 1600, -20
        )
        assert [r.opcode for r in server.requests] == [
            x11_wire.OP_CONFIGURE_WINDOW,
            x11_wire.OP_GET_INPUT_FOCUS,
        ]


@pytest.mark.parametrize("x, y", [(32768, 0), (0, -32769)])
def test_move_window_refuses_a_position_past_int16(x: int, y: int) -> None:
    with FakeXServer() as server, connect_fake(server) as conn:
        with pytest.raises(ValueError):
            conn.move_window(0x00A00005, x, y)
        conn.sync()
        assert [r.opcode for r in server.requests] == [x11_wire.OP_GET_INPUT_FOCUS]
