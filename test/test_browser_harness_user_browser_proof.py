"""Which program holding the person's browser debugging port the start attaches
(``browser_harness/user_browser_proof.py``), through the supervisor's two start checks."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import plistlib
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from test_browser_harness_relay import FakeBrowser

from kiro_crew import cli_server_peer, platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.browser_harness import supervisor
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import wait_until

try:
    from kiro_crew.browser_harness import user_browser_proof
    from kiro_crew.browser_harness.relay import UpstreamRefused
except ImportError:  # prove.py's run with the fix reverted
    user_browser_proof = None  # type: ignore[assignment]


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("relation", "wide", "attached"),
    [
        (platform_compat.UserNamespaceRelation.SAME, False, True),
        (platform_compat.UserNamespaceRelation.OUTSIDE, False, True),
        (platform_compat.UserNamespaceRelation.DESCENDANT, True, True),
        (platform_compat.UserNamespaceRelation.DESCENDANT, False, False),
        (platform_compat.UserNamespaceRelation.SAME_MAP, False, False),
        (None, False, False),
    ],
)
async def test_a_debugging_port_held_inside_the_agents_sandbox_is_never_attached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relation: Any,
    wide: bool,
    attached: bool,
) -> None:
    """Only a holder in the gateway's namespace, outside it, or in a container mapping more
    than one uid (no namespace below the one-uid sandbox can) is attached."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    url = f"ws://127.0.0.1:{port}/devtools/browser/abc"
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )

    def placed(pid: int, *, pidfd: Any = None, proof: Any = None) -> Any:
        assert pid == UNALLOCATABLE_PID and proof is not None and proof(pid)
        return relation

    monkeypatch.setattr(platform_compat, "get_tcp_peer_pid", lambda **_kw: UNALLOCATABLE_PID)
    monkeypatch.setattr(platform_compat, "user_namespace_relation", placed)
    if user_browser_proof is not None:
        monkeypatch.setattr(user_browser_proof, "_maps_more_than_one_uid", lambda pid: wide)
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    auto = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    picked = HarnessSupervisor(tmp_path / "p", config_reader=lambda: {"choice": "user_chrome"})
    try:
        assert await auto._auto_falls_back(choice) is not attached
        if attached:
            assert await picked._user_browser_ws_url(choice) == url
        else:
            with pytest.raises(supervisor.BrowserUnavailable, match="debugging port is not used"):
                await picked._user_browser_ws_url(choice)
            assert picked._detail.startswith("Chrome's debugging port is not used: ")
    finally:
        listener.close()


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
async def test_a_port_that_drops_the_connection_before_its_holder_is_read_is_not_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A connection reset while its holder is looked up reads as remote debugging off."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )

    def reset(_sock: socket.socket) -> int | None:
        raise ConnectionResetError("the holder dropped the connection")

    monkeypatch.setattr(cli_server_peer, "_connected_tcp_peer_pid", reset)
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    auto = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    try:
        with caplog.at_level("INFO", logger="kiro_crew.browser_harness.supervisor"):
            assert await auto._auto_falls_back(choice) is True
    finally:
        listener.close()
    assert "debugging port is not attached: it did not accept a connection" in caplog.text


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
async def test_a_port_this_process_holds_is_attached_through_the_real_holder_lookup(
    tmp_path: Path,
) -> None:
    """Nothing stubbed: the holder is read through the socket and placed in this process's
    own namespace, so the port is attached."""
    held: list[asyncio.StreamWriter] = []

    async def hold(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    picked = HarnessSupervisor(tmp_path / "p", config_reader=lambda: {"choice": "user_chrome"})
    try:
        url = await picked._user_browser_ws_url(choice)
    finally:
        for writer in held:
            writer.close()
        server.close()
        await server.wait_closed()
    assert url == f"ws://127.0.0.1:{port}/devtools/browser/abc"


#: Who holds the port off Linux, and whether the start attaches it. A running Chrome is at "its own
#: copy" once an update has replaced its file: on macOS its signature still tells what it is.
HOLDERS = {
    "the browser discovery found": ("found", True),
    "a copy of it in another of its places": ("copy", True),
    "the browser after its own update": ("Google Chrome.app.bundle", True),
    "a program elsewhere with its name": ("elsewhere", False),
    "a program that cannot be read": ("", False),
    "one that changed while it was read": ("found", False),
    "one that drops the connection meanwhile": ("found", False),
    "no holder": (None, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("system", ["darwin", "win32"])
@pytest.mark.parametrize("holder", HOLDERS)
async def test_off_linux_only_the_browser_discovery_looks_for_is_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, holder: str
) -> None:
    """The process tables are stand-ins; the connection and the files are real."""
    where, attached = HOLDERS[holder]
    if holder == "the browser after its own update":
        attached = system == "darwin"
    names = ("found", "copy", "Google Chrome.app.bundle", "elsewhere")
    files = {name: tmp_path / name / "chrome.exe" for name in names}
    for path in files.values():
        path.parent.mkdir()
        path.write_bytes(b"")
    image = str(files[where]) if where else None
    pids = [None] if where is None else [UNALLOCATABLE_PID, UNALLOCATABLE_PID]
    if "changed" in holder:
        pids[-1] = UNALLOCATABLE_PID + 1
    asked: list[Any] = []

    def peer(_sock: socket.socket) -> int | None:
        asked.append(None)
        if "drops" in holder and len(asked) % 2 == 0:
            raise ConnectionResetError("the holder dropped the connection")
        return pids[(len(asked) - 1) % len(pids)]

    monkeypatch.setattr(cli_server_peer, "_connected_tcp_peer_pid", peer)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", system == "win32")
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "1")
    monkeypatch.setattr(platform_compat, "windows_process_image_path", lambda pid, start: image)
    monkeypatch.setattr(platform_compat, "IS_MACOS", system == "darwin")
    signed = None if not image else where != "elsewhere"
    if hasattr(user_browser_proof, "running_signature"):
        monkeypatch.setattr(
            user_browser_proof.running_signature, "runs_as", lambda pid, requirement: signed
        )
    monkeypatch.setattr(
        supervisor.discover,
        "windows_programs",
        lambda kind: [files["found"], files["copy"]],
        raising=False,
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )
    choice = supervisor.discover.BrowserChoice("user_chrome", files["found"], False, tmp_path)
    auto = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    picked = HarnessSupervisor(tmp_path / "p", config_reader=lambda: {"choice": "user_chrome"})
    try:
        assert await auto._auto_falls_back(choice) is not attached
        if attached:
            url = await picked._user_browser_ws_url(choice)
            assert url == f"ws://127.0.0.1:{port}/devtools/browser/abc"
        else:
            with pytest.raises(supervisor.BrowserUnavailable, match="port is not used: .* open it"):
                await picked._user_browser_ws_url(choice)
            assert "turn on" not in picked._detail
    finally:
        listener.close()


_LISTEN = """
import os, socket, sys
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(8)
open(sys.argv[1] + ".part", "w").write(str(s.getsockname()[1])); os.replace(sys.argv[1] + ".part", sys.argv[1])
held = []
while True: held.append(s.accept())
"""


@contextlib.contextmanager
def _listening(program: Path, tmp_path: Path) -> Iterator[str]:
    """The debugging address of a child that runs *program*, a Python, and holds a port."""
    told, errors = tmp_path / "port", tmp_path / "errors"
    with errors.open("wb") as stderr:
        child = subprocess.Popen(
            [str(program), "-S", "-c", _LISTEN, str(told)], cwd=tmp_path, stderr=stderr
        )
    try:
        wait_until(
            lambda: told.exists() or child.poll() is not None,
            describe=lambda: f"no port from the listener; exit code {child.poll()}",
        )
        assert told.exists(), (child.poll(), errors.read_text(errors="replace"))
        yield f"ws://127.0.0.1:{told.read_text()}/devtools/browser/abc"
    finally:
        child.kill()
        child.wait(10)


@pytest.mark.skipif(sys.platform != "win32", reason="its own process table")
def test_the_real_holder_of_a_port_is_told_from_another_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing of the lookup stubbed: a child of this host's own tables holds the port."""
    start = platform_compat.get_process_start_id(os.getpid())
    me = platform_compat.windows_process_image_path(os.getpid(), start) if start else None
    assert me and os.path.isfile(me)
    monkeypatch.setenv("PYTHONHOME", sys.base_prefix)
    other = tmp_path / "other"
    other.write_bytes(b"")
    with _listening(Path(me), tmp_path) as url:
        for programs, why in (
            ([other, Path(me)], ""),
            ([other], user_browser_proof.REFUSED_OTHER_PROGRAM),
            ([], user_browser_proof.REFUSED_OTHER_PROGRAM),
        ):
            monkeypatch.setattr(
                supervisor.discover, "windows_programs", lambda kind, them=programs: them
            )
            assert user_browser_proof.listener_refusal(url, "user_chrome") == why


def _update(app: Path, program: Path, tmp_path: Path) -> None:
    """Replace *program* of *app* while it runs, as an update does, after the running one has made
    the copy of itself that Chrome makes at each start: the app, with the same program file."""
    copy = tmp_path / "copy" / f"{app.name}.bundle"
    copy.parent.mkdir()
    subprocess.run(["/bin/cp", "-cR", str(app), str(copy)], check=True, cwd=tmp_path)
    linked = copy / program.relative_to(app)
    linked.unlink()
    os.link(program, linked)
    # Another program, signed as something else: only the running one can be taken for the browser.
    shutil.copy2(platform_compat.process_executable_path(os.getpid()) or "", tmp_path / "new")
    replace_with_retry(tmp_path / "new", program)
    assert not os.path.samefile(linked, program)


@pytest.mark.skipif(sys.platform != "darwin", reason="asks the macOS code signing services")
def test_a_running_program_is_told_by_its_signature_also_after_its_own_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing stubbed but who the browser is: an app that is signed on the spot, with this
    interpreter as its program, named and placed as Chrome is."""
    name = "dev.kiro.crew.test-browser"
    me = Path(platform_compat.process_executable_path(os.getpid()) or "")
    app = tmp_path / "Google Chrome.app"
    program = app / "Contents" / "MacOS" / "Google Chrome"
    program.parent.mkdir(parents=True)
    shutil.copy2(me, program)
    about = {"CFBundleIdentifier": name, "CFBundleExecutable": program.name}
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(about))
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--sign", "-", "--identifier", name, str(app)],
        check=True,
        cwd=tmp_path,
    )
    # An interpreter may look for its library beside its own folder.
    make_dir_link(app / "Contents" / "lib", me.parent.parent / "lib")
    monkeypatch.setenv("PYTHONHOME", sys.base_prefix)
    with _listening(program, tmp_path) as url:
        # By name and place it is Chrome, and it is not signed as Chrome.
        assert (
            user_browser_proof.listener_refusal(url, "user_chrome")
            == user_browser_proof.REFUSED_OTHER_PROGRAM
        )
        monkeypatch.setitem(user_browser_proof._SIGNED, "user_chrome", f'identifier "{name}"')
        assert user_browser_proof.listener_refusal(url, "user_chrome") == ""
        _update(app, program, tmp_path)
        assert user_browser_proof.listener_refusal(url, "user_chrome") == ""


@pytest.mark.parametrize(
    ("status", "missing", "runs"),
    [
        (0, "", True),
        (-67062, "", False),  # signed by nobody
        (-67050, "", False),  # signed by somebody else
        (-67034, "", None),  # its file was changed under it
        (0, "SecCodeCopyGuestWithAttributes", None),
        (0, "SecRequirementCreateWithString", None),
        (0, "CFNumberCreate", None),
        (0, "CFDictionaryCreate", None),
    ],
)
def test_what_the_system_answers_of_a_signature_and_that_all_it_gave_is_released(
    monkeypatch: pytest.MonkeyPatch, status: int, missing: str, runs: bool | None
) -> None:
    """The system's own libraries are stand-ins, so the steps run on every host."""
    signature = user_browser_proof.running_signature
    given, released, asked = [100], [], dict[str, Any]()

    class Pointer(ctypes.c_void_p):
        in_dll = classmethod(lambda cls, library, name: cls(7))  # type: ignore[assignment]

    def make(name: str) -> Any:
        def call(*args: Any) -> int:
            if name == missing:
                return 0
            asked[name] = args[2]._obj.value if name == "CFNumberCreate" else args[1]
            given.append(given[-1] + 1)
            return given[-1]

        return call

    def fill(name: str) -> Any:
        def call(*args: Any) -> int:
            if name == missing:
                return -1
            given.append(given[-1] + 1)
            args[-1]._obj.value = asked[name] = given[-1]
            return 0

        return call

    def check(code: Any, flags: int, rule: Any) -> int:
        asked["judged"] = (code.value, rule.value)
        return status

    def release(thing: Any) -> None:
        released.append(getattr(thing, "value", thing))

    libraries = {
        "CoreFoundation": SimpleNamespace(
            CFNumberCreate=make("CFNumberCreate"),
            CFStringCreateWithCString=make("CFStringCreateWithCString"),
            CFDictionaryCreate=make("CFDictionaryCreate"),
            CFRelease=release,
        ),
        "Security": SimpleNamespace(
            SecRequirementCreateWithString=fill("SecRequirementCreateWithString"),
            SecCodeCopyGuestWithAttributes=fill("SecCodeCopyGuestWithAttributes"),
            SecCodeCheckValidity=check,
        ),
    }
    fake = SimpleNamespace(
        CDLL=lambda path: libraries[path.rsplit("/", 1)[-1]],
        addressof=lambda thing: 1,
        byref=ctypes.byref,
        c_char=Pointer,
    )
    monkeypatch.setattr(signature, "ctypes", fake)
    monkeypatch.setattr(signature, "c_void_p", Pointer)
    signature._frameworks.cache_clear()
    try:
        assert signature.runs_as(41, 'identifier "a"') is runs
    finally:
        signature._frameworks.cache_clear()
    assert sorted(released) == given[1:]
    # It is this process that is judged, by this rule, and nothing is judged where a step failed.
    if missing:
        assert "judged" not in asked
    else:
        assert asked["CFNumberCreate"] == 41
        assert asked["CFStringCreateWithCString"] == b'identifier "a"'
        assert asked["judged"] == (
            asked["SecCodeCopyGuestWithAttributes"],
            asked["SecRequirementCreateWithString"],
        )


CHROME = Path("/Applications/Google Chrome.app")


@pytest.mark.skipif(
    not (sys.platform == "darwin" and os.environ.get("CI") and CHROME.is_dir()),
    reason="starts the Chrome of a macOS CI runner",
)
def test_a_real_chrome_is_attached_before_and_after_its_own_update(tmp_path: Path) -> None:
    """A copy of the runner's Chrome, with a profile of its own, whose program is replaced."""
    app, profile = tmp_path / CHROME.name, tmp_path / "profile"
    subprocess.run(["/bin/cp", "-cR", str(CHROME), str(app)], check=True, cwd=tmp_path)
    program = app / "Contents" / "MacOS" / "Google Chrome"
    flags = ["--headless=new", "--remote-debugging-port=0", "--no-first-run", "--use-mock-keychain"]
    chrome = subprocess.Popen(
        [str(program), *flags, f"--user-data-dir={profile}", "about:blank"], cwd=tmp_path
    )
    try:
        told = profile / supervisor.DEVTOOLS_PORT_FILE
        wait_until(
            lambda: (told.exists() and len(told.read_text().split()) == 2)
            or chrome.poll() is not None,
            describe=lambda: f"no port from Chrome; exit code {chrome.poll()}",
        )
        assert chrome.poll() is None
        port, path = told.read_text().split()
        url = f"ws://127.0.0.1:{port}{path}"
        assert user_browser_proof.listener_refusal(url, "user_chrome") == ""
        assert (
            user_browser_proof.listener_refusal(url, "edge")
            == user_browser_proof.REFUSED_OTHER_PROGRAM
        )
        try:
            _update(app, program, tmp_path)
        except PermissionError as exc:
            pytest.xfail(f"macOS lets only its maker change a signed app: {exc}")
        assert user_browser_proof.listener_refusal(url, "user_chrome") == ""
    finally:
        chrome.kill()
        chrome.wait(30)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["", "another program holds it"])
async def test_the_relay_asks_who_holds_its_own_connection_before_it_sends_a_command(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """The port can change hands after the start looked at it: nothing is sent to the next."""
    browser = FakeBrowser()
    await browser.start()
    asked: list[tuple[str, int]] = []
    audited: list[dict[str, Any]] = []

    def holder(sock: Any, kind: str) -> str:
        asked.append(sock.getpeername()[:2])
        return why

    monkeypatch.setattr(user_browser_proof, "_holder_refusal", holder)
    row = SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: row)
    relay = CdpRelay()
    try:
        check = user_browser_proof.peer_check("user_chrome")
        if why:
            with pytest.raises(UpstreamRefused, match=why):
                await relay.start(browser.ws_url, check)
            assert browser.seen == []
        else:
            await relay.start(browser.ws_url, check)
            assert browser.seen
    finally:
        await relay.close()
        await browser.stop()
    assert asked == [("127.0.0.1", urlsplit(browser.ws_url).port)]
    assert [kw["outcome"] for kw in audited] == ["denied" if why else "allowed"]
    assert user_browser_proof.peer_check("kiro_chromium") is None


@pytest.mark.asyncio
async def test_a_port_that_changed_hands_before_the_relay_used_it_is_looked_at_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second start picks again: Automatic passes over that browser, and never for ever."""
    sup = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    handle = object()
    answers: list[Any] = [UpstreamRefused("another program"), handle]

    async def start() -> Any:
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(sup, "_start", start)
    assert await sup.ensure() is handle
    answers[:] = [UpstreamRefused("another program"), UpstreamRefused("another program"), handle]
    with pytest.raises(UpstreamRefused):
        await sup.ensure()
    assert answers == [handle]


def test_a_port_that_may_be_attached_leaves_a_row_before_the_browser_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person may say no to the browser's own question, and the relay then asks nothing."""
    audited: list[dict[str, Any]] = []
    row = SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: row)
    monkeypatch.setattr(user_browser_proof, "_holder_refusal", lambda sock, kind: "")
    with socket.create_server(("127.0.0.1", 0)) as held:
        url = f"ws://127.0.0.1:{held.getsockname()[1]}/devtools/browser/abc"
        assert user_browser_proof.listener_refusal(url, "edge") == ""
    assert [(kw["outcome"], kw["resources"]) for kw in audited] == [
        ("allowed", "browser=edge check=port")
    ]


def test_a_port_that_takes_no_connection_leaves_a_denied_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audited: list[dict[str, Any]] = []
    row = SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: row)
    with socket.socket() as held:  # bound and not listening: a connection is refused
        held.bind(("127.0.0.1", 0))
        url = f"ws://127.0.0.1:{held.getsockname()[1]}/devtools/browser/abc"
        why = user_browser_proof.listener_refusal(url, "edge")
    assert why == user_browser_proof.REFUSED_UNREACHABLE
    assert [(kw["outcome"], kw["resources"]) for kw in audited] == [
        ("denied", f"browser=edge check=port reason={why}")
    ]
