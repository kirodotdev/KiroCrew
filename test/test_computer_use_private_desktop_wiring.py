"""How the Linux drivers, the service and the setup session read the private desktop,
and the owner against the real programs.

The owner itself is tested in ``test_computer_use_private_desktop``; here it is a fake
that records what the drivers asked of it, so each row shows one seam: the driver's
environment, its status, the dispatch start, the offer, a launch on the private desktop,
the setup session's check identity and what ``kirocrew computer`` says of it. The rows
that show which driver an offer answers for run the real offer and its real search.

The last rows run the real owner with Xvfb, the session bus and AT-SPI, with every port
it ships with except three facts the unit tests own: the keystone asks for the desktop,
no agent runtime of this gateway is live, and no desktop session was found. The host
check runs whole apart from its sandbox read, which needs a gateway's config and is
replaced. What they show and nothing else does: Xvfb reads the sealed cookie it is
handed, so a setup with the apps' copy of the cookie is accepted and a setup with none
is refused; a process that owns a desktop and is killed with SIGKILL leaves no
program of it running, which bounded waits on a pidfd of each one show; and a start
in a second process on the same data home leaves the first one's start folder whole
until that process is killed, then removes it at its next start. They run on
Linux only, as a user other than root, and only where the private desktop's required
programs are installed (``private_desktop_host.REQUIRED``); elsewhere each skips and
says which.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX

from kiro_crew import _process_group_supervisor, platform_compat, supervised_tree
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import desktop_session, launch_linux, linux_session
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn
from kiro_crew.computer_use import service, x11_discovery, x11_wire
from kiro_crew.computer_use.backend import UnsupportedBackend
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    AppRef,
    DriverResult,
    SnapshotRequest,
)
from kiro_crew.computer_use.x11_windows import X11Window
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

_PRIVATE = {"DISPLAY": ":7", "XAUTHORITY": "/data/computer-use-desktop/g1/Xauthority"}
_TARGET = "/usr/bin/gedit\0gedit"
_CELL = (1600, 0)
_XID = 0x400001


class _Owner:
    """What the drivers reach of the owner, recorded."""

    def __init__(self) -> None:
        self.snapshot = pd.Snapshot(pd.STATE_RUNNING, display=7)
        self.offered: Any = pd.Offer(True, host.Availability(False, host.REFUSED_FOLDER_CHANGED))
        self.offers = 0
        self.owned = True
        self.ensured: list[str] = []
        self.spawned: list[tuple[str, Mapping[str, str]]] = []
        self.start = 1

    def session_env(self, base: Mapping[str, str]) -> dict[str, str]:
        return dict(_PRIVATE)

    def ensure(self, _deadline: float, trigger: str) -> pd.Snapshot:
        self.ensured.append(trigger)
        return self.snapshot

    def status(self) -> pd.Snapshot:
        return self.snapshot

    def offer(self, *, fresh: bool = False) -> pd.Offer:
        self.offers += 1
        return self.offered

    def owns(self, env: Mapping[str, str]) -> bool:
        return self.owned and dict(env) == _PRIVATE

    def spawn_app(self, target: str, env: Mapping[str, str]) -> tuple[int, int]:
        if not self.owns(env):
            raise pd.Refused(pd.ERR_STALE)
        self.spawned.append((target, dict(env)))
        return _CELL

    def start_number(self) -> int:
        return self.start


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> _Owner:
    fake = _Owner()
    monkeypatch.setattr(pd, "get_shared", lambda: fake)
    monkeypatch.setattr(pd, "peek_shared", lambda: fake)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    return fake


@pytest.fixture
def key_on(monkeypatch: pytest.MonkeyPatch, owner: _Owner) -> _Owner:
    monkeypatch.setattr(pd, "wanted", lambda state=None: True)
    return owner


@pytest.fixture
def key_off(monkeypatch: pytest.MonkeyPatch, owner: _Owner) -> _Owner:
    monkeypatch.setattr(pd, "wanted", lambda state=None: False)
    return owner


def _no_discovery(*_args: object, **_kwargs: object) -> Mapping[str, str]:
    raise AssertionError("discovery ran while the private desktop was asked for")


def _verdict(
    supported: bool, kind: str = desktop_session.KIND_NONE
) -> linux_session.SessionVerdict:
    code = "" if supported else linux_session.CODE_NO_DESKTOP_SESSION
    return linux_session.SessionVerdict(
        supported=supported,
        code=code,
        kind=kind,
        reason="" if supported else "no desktop session",
        route=linux_session.ROUTE_X if supported else linux_session.ROUTE_NONE,
        display=":7" if supported else "",
        vendor="The X.Org Foundation" if supported else "",
    )


# The driver's environment.


def test_the_driver_reads_only_the_private_desktop_while_the_key_is_on(key_on, monkeypatch):
    monkeypatch.setattr(x11_discovery, "session_env", _no_discovery)
    before = dict(os.environ)
    assert dict(LinuxBackend()._environ()) == _PRIVATE
    assert dict(os.environ) == before


def test_the_driver_discovers_as_before_while_the_key_is_off(key_off, monkeypatch):
    found = {"DISPLAY": ":1"}
    monkeypatch.setattr(x11_discovery, "session_env", lambda _env, **_kw: found)
    assert LinuxBackend()._environ() is found


def test_an_injected_environment_never_reaches_the_owner(monkeypatch) -> None:
    def never(*_args: object) -> bool:
        raise AssertionError("the owner was asked about an injected environment")

    monkeypatch.setattr(pd, "wanted", never)
    monkeypatch.setattr(pd, "get_shared", never)
    monkeypatch.setattr(pd, "dispatch_refusal", never)
    monkeypatch.setattr(pd, "current_start", never)
    backend = LinuxBackend(env={"DISPLAY": ":3"})
    assert backend._environ() == {"DISPLAY": ":3"}
    assert backend.session_refusal() is None and backend._private_start() == -1
    assert backend.session_refusal_for_call() is None


# The dispatch start.


def test_a_call_starts_the_desktop_through_the_drivers_refusal(key_on) -> None:
    assert LinuxBackend().session_refusal_for_call() is None
    assert key_on.ensured == [pd.TRIGGER_DISPATCH]


@pytest.mark.parametrize(
    "state, reason, text",
    [
        (pd.STATE_RUNNING, "", None),
        (pd.STATE_STARTING, pd.TEXT_STARTING, pd.TEXT_STARTING),
        (pd.STATE_IDLE, pd.TEXT_STOPPED, pd.TEXT_STOPPED),
        (pd.STATE_LATCHED, pd.TEXT_LATCHED, pd.TEXT_LATCHED),
        (pd.STATE_FAILED, "", pd.TEXT_NOT_STARTED),
    ],
    ids=["running", "starting", "stopped", "latched", "no-reason"],
)
def test_a_read_of_the_drivers_refusal_never_starts_the_desktop(
    key_on, state, reason, text
) -> None:
    key_on.snapshot = pd.Snapshot(state, reason)
    assert LinuxBackend().session_refusal() == text
    assert key_on.ensured == []


def test_a_read_with_the_key_off_or_no_owner_starts_nothing(key_off, monkeypatch) -> None:
    assert LinuxBackend().session_refusal() is None and key_off.ensured == []

    def gone() -> pd.Owner:
        raise RuntimeError("owner gone")

    monkeypatch.setattr(pd, "wanted", lambda state=None: True)
    monkeypatch.setattr(pd, "get_shared", gone)
    assert LinuxBackend().session_refusal() == pd.TEXT_NOT_RUNNING


def test_the_live_view_reads_the_desktop_and_only_a_call_starts_it(key_on, monkeypatch) -> None:
    from kiro_crew.computer_use import enable_state, gate, live_source
    from kiro_crew.computer_use.types import OBS_SCREENSHOT

    monkeypatch.setattr(enable_state, "load_state", lambda: {"virtual_desktop": True})
    monkeypatch.setattr(enable_state, "is_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr(
        gate, "permitted_observation_channels", lambda **_k: frozenset({OBS_SCREENSHOT})
    )
    key_on.snapshot = pd.Snapshot(pd.STATE_IDLE, pd.TEXT_STOPPED)
    # What the owner gives while it does not run: no display to open.
    monkeypatch.setattr(key_on, "session_env", lambda _base: {})
    svc = service.ComputerUseService(backend=LinuxBackend())
    app = AppRef(name="gedit", pid=UNALLOCATABLE_PID)
    frame = svc.live_frame(app, SnapshotRequest(max_nodes=50), session_key="dashboard:main")
    assert frame.reason == live_source.REASON_WINDOW_UNAVAILABLE
    assert key_on.ensured == []
    assert svc.session_refusal_for_call({"virtual_desktop": True}) == pd.TEXT_STOPPED
    assert key_on.ensured == [pd.TRIGGER_DISPATCH]


@pytest.mark.parametrize(
    "state, reason, text",
    [
        (pd.STATE_STARTING, pd.TEXT_STARTING, pd.TEXT_STARTING),
        (pd.STATE_LATCHED, pd.TEXT_LATCHED, pd.TEXT_LATCHED),
        (pd.STATE_UNAVAILABLE, host.ERR_ROOT, host.ERR_ROOT),
        (pd.STATE_FAILED, "", pd.TEXT_NOT_RUNNING),
    ],
    ids=["starting", "latched", "refused", "no-reason"],
)
def test_a_desktop_that_is_not_running_refuses_the_call(key_on, state, reason, text) -> None:
    key_on.snapshot = pd.Snapshot(state, reason)
    assert pd.dispatch_refusal() == text


def test_the_key_off_starts_nothing(key_off) -> None:
    assert pd.dispatch_refusal() is None and key_off.ensured == []


def test_a_start_that_cannot_be_asked_for_refuses(key_on, monkeypatch) -> None:
    def broken(_deadline: float, _trigger: str) -> pd.Snapshot:
        raise RuntimeError("owner gone")

    monkeypatch.setattr(key_on, "ensure", broken)
    assert pd.dispatch_refusal() == pd.TEXT_NOT_RUNNING


# Status.


def _status(monkeypatch, verdict: linux_session.SessionVerdict, **kwargs: Any) -> Any:
    monkeypatch.setattr(x11_discovery, "session_env", lambda env, **_kw: env)
    return LinuxBackend(classify=lambda _env, **_kw: verdict, **kwargs).status()


def test_status_answers_for_the_private_desktop_only_when_no_desktop_was_found(
    key_off, monkeypatch
) -> None:
    asked: list[int] = []
    monkeypatch.setattr(pd, "status_answer", lambda: asked.append(1) or (True, "offer"))
    assert _status(monkeypatch, _verdict(True)).supported and asked == []
    answer = _status(monkeypatch, _verdict(False))
    assert (answer.supported, answer.reason, answer.platform_id) == (True, "offer", PLATFORM_LINUX)
    injected = _status(monkeypatch, _verdict(False), env={"DISPLAY": ":3"})
    assert not injected.supported and len(asked) == 1
    monkeypatch.setattr(pd, "status_answer", lambda: None)
    assert _status(monkeypatch, _verdict(False)).reason == "no desktop session"


@pytest.mark.parametrize(
    "state, reason, text",
    [
        (pd.STATE_RUNNING, "", ""),
        (pd.STATE_IDLE, "", "TEXT_NOT_STARTED"),
        (pd.STATE_IDLE, pd.TEXT_STOPPED, pd.TEXT_STOPPED),
        (pd.STATE_UNAVAILABLE, host.ERR_ROOT, host.ERR_ROOT),
    ],
    ids=["running", "not-started", "stopped", "refused"],
)
def test_status_with_the_key_on_is_supported_in_every_state(key_on, state, reason, text) -> None:
    key_on.snapshot = pd.Snapshot(state, reason)
    expected = getattr(pd, text) if text.startswith("TEXT_") else text
    assert pd.status_answer() == (True, expected)


@pytest.mark.parametrize(
    "no_desktop, refusal, answer",
    [
        (True, host.REFUSED_FOLDER_CHANGED, (True, "TEXT_OFFER")),
        (True, host.REFUSED_MISSING, (True, "TEXT_OFFER_MISSING")),
        (True, host.REFUSED_ROOT, (False, host.ERR_ROOT)),
        (False, host.REFUSED_ROOT, None),
    ],
    ids=["offer", "missing", "refused-for-good", "desktop-found"],
)
def test_status_with_the_key_off_follows_the_offer(key_off, no_desktop, refusal, answer) -> None:
    key_off.offered = pd.Offer(no_desktop, host.Availability(False, refusal, host.ERR_ROOT))
    if answer is not None and answer[1].startswith("TEXT_"):
        answer = (answer[0], getattr(pd, answer[1]))
    assert pd.status_answer() == answer


def test_status_answers_nothing_off_linux_or_when_the_owner_fails(key_off, monkeypatch) -> None:
    def broken() -> pd.Offer:
        raise RuntimeError("no owner")

    monkeypatch.setattr(key_off, "offer", broken)
    assert pd.status_answer() is None
    monkeypatch.setattr(key_off, "offer", lambda: pd.Offer(True, host.Availability(False)))
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    assert pd.status_answer() is None


# The offer a call gets.


@pytest.fixture
def no_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A Linux gateway with no owner made yet; the data home its files would go to."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr("kiro_crew.computer_use.lifecycle_hooks._gateway", True)
    monkeypatch.setattr(pd, "_shared", None)
    return home


def _keystone(home: Path, **state: bool) -> None:
    (home / "computer_use.json").write_text(json.dumps({"enabled": True, **state}))


@pytest.mark.parametrize("none_found", [True, False])
def test_the_live_view_looks_for_a_desktop_and_starts_nothing(
    no_owner: Path, monkeypatch, none_found: bool
) -> None:
    _keystone(no_owner)
    looks: list[int] = []
    monkeypatch.setattr(pd, "_no_desktop_found", lambda: bool(looks.append(1)) or none_found)
    svc = service.ComputerUseService(backend=LinuxBackend())
    files, threads = sorted(no_owner.rglob("*")), set(threading.enumerate())
    for _ in range(3):
        block = svc.live_block(session_key="chat-1")
        assert block == ("no_desktop_session" if none_found else "")
    assert pd.peek_shared() is None
    assert set(threading.enumerate()) <= threads
    assert sorted(no_owner.rglob("*")) == files
    assert looks == [1], "one look serves the checks of the next 30 s"
    # A forwarded display is the one the driver keeps to, and it cannot use it.
    monkeypatch.setenv("DISPLAY", "localhost:10.0")
    assert svc.live_block(session_key="chat-1") == "no_desktop_session"


def test_a_desktop_that_appears_ends_the_line(no_owner: Path, monkeypatch) -> None:
    _keystone(no_owner)
    clock = ManualClock()
    monkeypatch.setattr(pd, "time", clock.as_time_module())
    found = [True]
    monkeypatch.setattr(pd, "_no_desktop_found", lambda: found[0])
    svc = service.ComputerUseService(backend=LinuxBackend())
    assert svc.live_block(session_key="chat-1") == "no_desktop_session"
    found[0] = False
    clock.advance(pd.OFFER_CACHE_SECS)
    assert svc.live_block(session_key="chat-1") == ""


@pytest.mark.parametrize("read", [True, False])
def test_a_window_the_driver_reads_ends_the_line(no_owner: Path, monkeypatch, read: bool) -> None:
    _keystone(no_owner)
    found = [True]
    monkeypatch.setattr(pd, "_no_desktop_found", lambda: found[0])
    backend = LinuxBackend()
    svc = service.ComputerUseService(backend=backend)
    assert svc.live_block(session_key="chat-1") == "no_desktop_session"
    found[0] = False
    monkeypatch.setattr(backend, "_frames_lane", lambda: True)
    monkeypatch.setattr(backend, "_frame_snapshot", lambda _app, _req: DriverResult(ok=read))
    app = AppRef(name="gedit", pid=UNALLOCATABLE_PID)
    backend.snapshot(app, SnapshotRequest(max_nodes=50))
    assert svc.live_block(session_key="chat-1") == ("" if read else "no_desktop_session")


def test_a_window_read_during_a_look_outdates_it(no_owner: Path, monkeypatch) -> None:
    _keystone(no_owner)

    def look() -> bool:
        pd.window_seen()
        return True

    monkeypatch.setattr(pd, "_no_desktop_found", look)
    svc = service.ComputerUseService(backend=LinuxBackend())
    assert svc.live_block(session_key="chat-1") == ""


@pytest.mark.parametrize(
    "state, block",
    [
        ("idle", ""),
        ("starting", ""),
        ("failed", ""),
        ("running", ""),
        ("latched", "no_desktop_session"),
        ("stuck", "no_desktop_session"),
        ("unavailable", "no_desktop_session"),
    ],
)
def test_a_private_desktop_is_out_of_reach_only_where_no_call_starts_it(
    no_owner: Path, monkeypatch, state: str, block: str
) -> None:
    _keystone(no_owner, virtual_desktop=True)

    def looked() -> bool:
        raise AssertionError("looked for a desktop session while the private one is on")

    monkeypatch.setattr(pd, "_no_desktop_found", looked)
    svc = service.ComputerUseService(backend=LinuxBackend())
    assert svc.live_block(session_key="chat-1") == ""
    assert pd.peek_shared() is None, "a desktop no call asked for yet"
    made = pd.Owner()
    made._snapshot = pd.Snapshot(state, "why")
    monkeypatch.setattr(pd, "_shared", made)
    assert svc.live_block(session_key="chat-1") == block
    assert not made.armed()


@pytest.mark.parametrize("refusal, block", [(None, ""), ("no session", "no_desktop_session")])
def test_another_driver_answers_for_its_own_desktop(
    no_owner: Path, monkeypatch, refusal: "str | None", block: str
) -> None:
    _keystone(no_owner)
    other = UnsupportedBackend(PLATFORM_LINUX, "no driver")
    monkeypatch.setattr(other, "session_refusal", lambda: refusal)
    svc = service.ComputerUseService(backend=other)
    assert svc.live_block(session_key="chat-1") == block
    assert pd.peek_shared() is None


@pytest.mark.parametrize(
    "backend, offered",
    [(LinuxBackend(), True), (UnsupportedBackend(PLATFORM_LINUX, "no driver"), False)],
    ids=["native", "other"],
)
def test_the_offer_reaches_a_call_under_the_native_linux_driver_only(key_off, backend, offered):
    expected = pd.TEXT_OFFER if offered else None
    assert pd.offer_refusal({"enabled": True}, backend) == expected
    assert key_off.offers == (1 if offered else 0)


def test_the_open_source_driver_gets_no_offer_and_keeps_its_own_answer(
    key_off, monkeypatch, tmp_path
) -> None:
    # Main never offered a private desktop under the open-source driver, and neither does
    # this: not to its calls, not in Settings, not by the doctor, though the owner would
    # offer one. Its call answers what it answers on main.
    from kiro_crew.computer_use import private_desktop_setup as pds
    from kiro_crew.computer_use import tools as cu_tools
    from kiro_crew.computer_use.driver_runtime import backend as cua_backend
    from kiro_crew.computer_use.driver_runtime import install as install_mod
    from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_LIST_APPS

    state = {"enabled": True, "driver": "upstream"}
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "computer_use.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(pd, "gateway_owner", lambda: key_off)
    monkeypatch.setattr(cu_cli, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(install_mod.PROGRESS, "error", "")
    driver = CuaBackend(home=tmp_path, os_id="linux", session=_no_session_read)
    svc = service.ComputerUseService(backend=driver)
    monkeypatch.setattr(service, "get_shared_service", lambda: svc)
    assert pd.offer_refusal(state, driver) is None
    assert (svc.session_refusal(state), svc.session_refusal_for_call(state)) == (None, None)
    assert pds.view(state) is None and cu_cli._private_desktop_report(state) is None
    out = cu_tools.dispatch_tool(TOOL_LIST_APPS, {}, session_key="dashboard:main")
    assert out == f"{ERROR_PREFIX}{cua_backend.ERR_NOT_INSTALLED}"
    assert key_off.offers == 0 and key_off.ensured == []


def _no_session_read() -> Any:
    raise AssertionError("the open-source driver read a session before its install")


def test_no_offer_while_the_key_is_on_or_the_offer_is_closed(key_off, monkeypatch) -> None:
    state = {"enabled": True, "virtual_desktop": True}
    assert pd.offer_refusal(state, LinuxBackend()) is None
    key_off.offered = pd.Offer(False, host.Availability(True))
    assert pd.offer_refusal({"enabled": True}, LinuxBackend()) is None
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    key_off.offered = pd.Offer(True, host.Availability(False))
    assert pd.offer_refusal({"enabled": True}, LinuxBackend()) is None


def test_the_offer_reads_the_keystone_when_no_state_is_given(key_off, monkeypatch) -> None:
    from kiro_crew.computer_use import enable_state

    monkeypatch.setattr(enable_state, "load_state", lambda: {"virtual_desktop": True})
    assert pd.offer_refusal(None, LinuxBackend()) is None
    monkeypatch.setattr(enable_state, "load_state", lambda: {})
    assert pd.offer_refusal(None, LinuxBackend()) == pd.TEXT_OFFER


def test_the_service_answers_the_offer_before_the_backends_own_refusal(key_off) -> None:
    class _Refusing(LinuxBackend):
        def session_refusal(self) -> "str | None":
            return "the backend's own"

        def session_refusal_for_call(self) -> "str | None":
            return "the backend's own for a call"

    svc = service.ComputerUseService(backend=_Refusing())
    assert svc.session_refusal({"enabled": True}) == pd.TEXT_OFFER
    assert svc.session_refusal_for_call({"enabled": True}) == pd.TEXT_OFFER
    key_off.offered = pd.Offer(False, host.Availability(True))
    assert svc.session_refusal({"enabled": True}) == "the backend's own"
    assert svc.session_refusal_for_call({"enabled": True}) == "the backend's own for a call"


@pytest.mark.parametrize(
    "display, offered",
    [
        ("localhost:10.0", True),
        ("/tmp/launch-x/org.xquartz:0", False),
        (":abc", True),
        ("", True),
    ],
    ids=["network", "socket-path", "malformed", "none"],
)
def test_the_offer_reaches_a_call_only_where_the_native_driver_cannot_use_the_display(
    monkeypatch, display: str, offered: bool
) -> None:
    # The real owner and its real search; only discovery and the host check are stubbed.
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(pd.os, "environ", {"DISPLAY": display} if display else {})
    monkeypatch.setattr(x11_discovery, "session_env", lambda env, **_kw: env)
    ports = pd.Ports(
        availability=lambda **_kw: host.Availability(True),
        live_pids=lambda: (),
        gateway=lambda: False,
    )
    owner = pd.Owner(ports)
    monkeypatch.setattr(pd, "get_shared", lambda: owner)
    expected = pd.TEXT_OFFER if offered else None
    assert pd.offer_refusal({"enabled": True}, LinuxBackend()) == expected


# Looking for a desktop.


@pytest.mark.parametrize(
    "display, searched",
    [("localhost:10.0", None), (":0", ":0"), ("", None)],
    ids=["forwarded", "local", "none"],
)
def test_a_forwarded_display_is_searched_past(monkeypatch, display: str, searched) -> None:
    seen: list[Mapping[str, str]] = []
    monkeypatch.setattr(pd.os, "environ", {"DISPLAY": display, "HOME": "/h"} if display else {})

    def found(env: Mapping[str, str], **_kw: object) -> Mapping[str, str]:
        seen.append(dict(env))
        return env

    monkeypatch.setattr(x11_discovery, "session_env", found)
    monkeypatch.setattr(linux_session, "classify", lambda _env, **_kw: _verdict(False))
    assert pd._no_desktop_found() is True
    assert seen[0].get("DISPLAY") == searched


@pytest.mark.parametrize(
    "verdict, none",
    [
        (_verdict(False), True),
        (_verdict(True), False),
        (_verdict(False, desktop_session.KIND_X11), False),
    ],
    ids=["no-desktop", "desktop", "desktop-with-a-problem"],
)
def test_only_no_desktop_at_all_opens_the_offer(monkeypatch, verdict, none: bool) -> None:
    monkeypatch.setattr(pd.os, "environ", {})
    monkeypatch.setattr(x11_discovery, "session_env", lambda env, **_kw: env)
    monkeypatch.setattr(linux_session, "classify", lambda _env, **_kw: verdict)
    assert pd._no_desktop_found() is none


# The shared AT-SPI client.


def test_the_atspi_client_is_reopened_for_a_new_start(key_off, monkeypatch) -> None:
    monkeypatch.setattr(x11_discovery, "session_env", lambda env, **_kw: env)
    opened: list[object] = []

    def open_atspi(*_args: object, **_kwargs: object) -> object:
        client = SimpleNamespace(closed=False, close=lambda: None)
        opened.append(client)
        return client

    backend = LinuxBackend(open_atspi=open_atspi)
    for _ in range(2):
        with backend._client(backend._clock() + 5):
            pass
    assert len(opened) == 1
    key_off.start = 2
    with backend._client(backend._clock() + 5) as client:
        assert client is opened[-1]
    assert len(opened) == 2


# A launch on the private desktop.


class _Conn:
    def __init__(self) -> None:
        self.moves: list[tuple[int, int, int]] = []

    def move_window(self, window: int, x: int, y: int) -> None:
        self.moves.append((window, x, y))


def _window() -> X11Window:
    return X11Window(
        xid=_XID,
        frame=_XID,
        pid=UNALLOCATABLE_PID,
        title="Untitled",
        wm_instance="gedit",
        wm_class="Gedit",
        comm="gedit",
        exe_name="gedit",
        flatpak_id="",
        bounds=(0, 0, 800, 600),
        viewable=True,
        hidden=False,
        stack_index=0,
    )


@pytest.fixture
def launch_world(key_on, monkeypatch) -> Iterator[SimpleNamespace]:
    world = SimpleNamespace(conn=_Conn(), windows=[], detached=[])
    sess = SimpleNamespace(route=linux_session.ROUTE_X, conn=world.conn, close=lambda: None)

    @contextlib.contextmanager
    def session(_self: LinuxBackend, _deadline: float) -> Iterator[SimpleNamespace]:
        yield sess

    original = key_on.spawn_app

    def spawn_app(target: str, env: Mapping[str, str]) -> tuple[int, int]:
        world.windows.append(_window())
        return original(target, env)

    monkeypatch.setattr(key_on, "spawn_app", spawn_app)
    monkeypatch.setattr(LinuxBackend, "_session", session)
    monkeypatch.setattr(LinuxBackend, "_list", lambda _self, _sess: list(world.windows))
    monkeypatch.setattr(LinuxBackend, "_await_tree", lambda *_a: None)
    monkeypatch.setattr(launch_linux, "resolve_target", lambda _q: (_TARGET, "Gedit"))

    def detached(target: str, env: Mapping[str, str]) -> None:
        world.detached.append(target)
        world.windows.append(_window())

    monkeypatch.setattr(launch_linux, "spawn_detached", detached)
    yield world


def test_a_launch_on_the_private_desktop_goes_through_its_owner(launch_world, key_on) -> None:
    result = LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit")
    assert result.ok, result.text
    assert key_on.spawned == [(_TARGET, _PRIVATE)] and launch_world.detached == []
    assert launch_world.conn.moves == [(_XID, *_CELL)]


def test_a_launch_while_the_key_is_on_never_starts_detached(launch_world, key_on) -> None:
    key_on.owned = False
    result = LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit")
    assert (result.ok, result.text) == (False, pd.ERR_STALE)
    assert key_on.spawned == [] and launch_world.detached == []
    assert launch_world.conn.moves == []


def test_a_launch_the_owner_owns_goes_through_it_after_the_key_turned_off(
    launch_world, key_on, monkeypatch
) -> None:
    monkeypatch.setattr(pd, "wanted", lambda state=None: False)
    monkeypatch.setattr(LinuxBackend, "_environ", lambda _self: dict(_PRIVATE))
    result = LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit")
    assert result.ok, result.text
    assert key_on.spawned == [(_TARGET, _PRIVATE)] and launch_world.detached == []


def test_a_launch_with_the_key_off_on_another_desktop_starts_detached(
    launch_world, key_on, monkeypatch
) -> None:
    monkeypatch.setattr(pd, "wanted", lambda state=None: False)
    monkeypatch.setattr(LinuxBackend, "_environ", lambda _self: {"DISPLAY": ":0"})
    result = LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit")
    assert result.ok, result.text
    assert key_on.spawned == [] and launch_world.detached == [_TARGET]
    assert launch_world.conn.moves == []


def test_an_injected_environment_launches_detached_even_one_the_owner_owns(
    launch_world, key_on
) -> None:
    result = LinuxBackend(env=dict(_PRIVATE), exe_trusted=lambda _path: True).launch_app("gedit")
    assert result.ok, result.text
    assert key_on.spawned == [] and launch_world.detached == [_TARGET]


def test_an_owner_refusal_is_the_launchs_answer(launch_world, key_on, monkeypatch) -> None:
    def refuse(_target: str, _env: Mapping[str, str]) -> tuple[int, int]:
        raise pd.Refused(pd.ERR_OWN_SANDBOX)

    monkeypatch.setattr(key_on, "spawn_app", refuse)
    result = LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit")
    assert (result.ok, result.text) == (False, pd.ERR_OWN_SANDBOX)
    assert launch_world.conn.moves == [] and launch_world.detached == []


def test_a_window_that_cannot_be_moved_leaves_the_launch_a_success(launch_world) -> None:
    def broken(*_args: object) -> None:
        raise OSError("the connection closed")

    launch_world.conn.move_window = broken
    assert LinuxBackend(exe_trusted=lambda _path: True).launch_app("gedit").ok


# The setup session's check identity.


def test_the_private_desktops_check_identity_names_no_display(key_on, monkeypatch) -> None:
    seen: list[Mapping[str, str]] = []
    monkeypatch.setattr(x11_discovery, "session_env", _no_discovery)

    def classify(env: Mapping[str, str], **_kw: object) -> linux_session.SessionVerdict:
        seen.append(dict(env))
        return _verdict(True)

    monkeypatch.setattr(linux_session, "classify", classify)
    info = linux_session.setup_session_info(uid=1000)
    assert seen == [_PRIVATE]
    assert info.check_identity == pd.check_identity(1000)
    names = dict(info.check_identity)
    # Nothing only a running desktop says, so setup names it while it waits too.
    assert names["private"] == "1" and "display" not in names and "vendor" not in names


def test_an_injected_session_is_never_the_private_desktop(key_on, monkeypatch) -> None:
    seen: list[Mapping[str, str]] = []

    def classify(env: Mapping[str, str], **_kw: object) -> linux_session.SessionVerdict:
        seen.append(dict(env))
        return _verdict(True)

    monkeypatch.setattr(linux_session, "classify", classify)
    info = linux_session.setup_session_info({"DISPLAY": ":3"}, uid=1000)
    assert seen == [{"DISPLAY": ":3"}] and "private" not in dict(info.check_identity)


def test_a_real_desktops_check_identity_is_unchanged(key_off, monkeypatch) -> None:
    monkeypatch.setattr(x11_discovery, "session_env", lambda env, **_kw: {"DISPLAY": ":7"})
    monkeypatch.setattr(linux_session, "classify", lambda _env, **_kw: _verdict(True))
    names = dict(linux_session.setup_session_info(uid=1000).check_identity)
    assert names["display"] == ":7" and "private" not in names


def test_the_check_identity_follows_the_xvfb_file(monkeypatch, tmp_path: Path) -> None:
    program = tmp_path / "Xvfb"
    program.write_bytes(b"one")
    monkeypatch.setattr(host, "find_programs", lambda: ({"Xvfb": str(program)}, ()))
    first = pd.check_identity(1000)
    assert first == pd.check_identity(1000)
    program.write_bytes(b"other")
    assert pd.check_identity(1000) != first
    monkeypatch.setattr(host, "find_programs", lambda: ({}, ()))
    assert dict(pd.check_identity(None))["xvfb"] == ""


# Outside the gateway: ``kirocrew computer``.

_HINT = "Install them with: sudo dnf install -y xorg-x11-server-Xvfb."
_MISSING = host.Availability(
    False, host.REFUSED_MISSING, "needs Xvfb", missing=("Xvfb",), install_hint=_HINT
)


class _HostOwner:
    """The owner as the doctor reaches it: the host check, and the offer while off."""

    def __init__(self, offered: "pd.Offer | None" = None) -> None:
        self.offered = offered
        self.fresh: list[bool] = []

    def availability(self) -> host.Availability:
        return _MISSING

    def offer(self, *, fresh: bool = False) -> pd.Offer:
        if self.offered is None:
            raise AssertionError("the doctor looked for a desktop while the key is on")
        self.fresh.append(fresh)
        return self.offered


@pytest.fixture
def doctor_on_linux(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(cu_cli, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    return monkeypatch


def test_a_call_outside_the_gateway_is_told_whose_desktop_it_is(monkeypatch) -> None:
    unarmed = pd.Owner()
    monkeypatch.setattr(pd, "get_shared", lambda: unarmed)
    monkeypatch.setattr(pd, "wanted", lambda state=None: True)
    assert LinuxBackend().session_refusal_for_call() == pd.ERR_GATEWAY_ONLY
    assert pd.dispatch_refusal() == pd.ERR_GATEWAY_ONLY
    assert not unarmed.armed()


def test_the_doctor_reads_the_host_while_the_key_is_on(doctor_on_linux) -> None:
    doctor_on_linux.setattr(pd, "get_shared", lambda: _HostOwner())
    assert cu_cli._private_desktop_report({"virtual_desktop": True}) == {
        "on": True,
        "missing": ["Xvfb"],
        "install_hint": _HINT,
    }


def test_the_doctor_reads_the_offer_while_the_key_is_off(doctor_on_linux) -> None:
    found = _HostOwner(pd.Offer(True, _MISSING))
    doctor_on_linux.setattr(pd, "get_shared", lambda: found)
    assert cu_cli._private_desktop_report({"virtual_desktop": "true"}) == {
        "on": False,
        "missing": ["Xvfb"],
        "install_hint": _HINT,
    }
    assert cu_cli._private_desktop_report({"driver": "native"}) is not None
    assert found.fresh == [False, False]


def test_the_doctor_says_nothing_beside_a_desktop_or_off_linux(doctor_on_linux) -> None:
    doctor_on_linux.setattr(pd, "get_shared", lambda: _HostOwner(pd.Offer(False, _MISSING)))
    assert cu_cli._private_desktop_report({}) is None
    doctor_on_linux.setattr(pd, "get_shared", lambda: _HostOwner())
    doctor_on_linux.setattr(cu_cli, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    assert cu_cli._private_desktop_report({"virtual_desktop": True}) is None


def test_a_doctor_check_that_fails_says_nothing(doctor_on_linux) -> None:
    def broken() -> Any:
        raise RuntimeError("no owner")

    doctor_on_linux.setattr(pd, "get_shared", broken)
    assert cu_cli._private_desktop_report({"virtual_desktop": True}) is None


def test_the_doctor_report_carries_the_part_from_its_one_keystone_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "computer_use.json").write_text(
        json.dumps({"enabled": False, "virtual_desktop": True}), encoding="utf-8"
    )
    fake = SimpleNamespace(
        status=lambda: SimpleNamespace(supported=True, reason="", platform_id=PLATFORM_LINUX),
        probe_permissions=lambda: SimpleNamespace(
            accessibility="unknown", screen_recording="unknown", responsible_hint=""
        ),
    )
    monkeypatch.setattr(service, "get_shared_service", lambda: fake)
    seen: list[dict] = []
    part = {"on": True, "missing": [], "install_hint": ""}

    def report(state: dict) -> "dict | None":
        seen.append(dict(state))
        return part

    monkeypatch.setattr(cu_cli, "_private_desktop_report", report)
    assert cu_cli.build_doctor_report()[cu_cli.REPORT_KEY_PRIVATE_DESKTOP] == part
    assert seen == [{"enabled": False, "virtual_desktop": True}]
    monkeypatch.setattr(cu_cli, "_private_desktop_report", lambda _state: None)
    assert cu_cli.REPORT_KEY_PRIVATE_DESKTOP not in cu_cli.build_doctor_report()


def _doctor_text(monkeypatch: pytest.MonkeyPatch, capsys, part: "dict | None") -> str:
    report = {
        "platform": PLATFORM_LINUX,
        "supported": True,
        "reason": "",
        "enabled": True,
        "permissions": {},
        "blocked_apps": [],
        "errors": [],
    }
    if part is not None:
        report[cu_cli.REPORT_KEY_PRIVATE_DESKTOP] = part
    monkeypatch.setattr(cu_cli, "build_doctor_report", lambda: report)
    with pytest.raises(SystemExit) as excinfo:
        cu_cli.run_computer(["doctor"])
    assert excinfo.value.code == cu_cli._EXIT_OK
    return capsys.readouterr().out


def test_the_doctor_prints_the_setting_the_missing_programs_and_where_its_state_is(
    monkeypatch, capsys
) -> None:
    out = _doctor_text(
        monkeypatch, capsys, {"on": True, "missing": ["Xvfb"], "install_hint": _HINT}
    )
    assert (
        "\nPrivate desktop: on\n  Missing programs: Xvfb\n"
        f"  {_HINT}\n  {cu_cli.TEXT_GATEWAY_OWNS}\n"
    ) in out
    out = _doctor_text(monkeypatch, capsys, {"on": False, "missing": [], "install_hint": ""})
    assert f"\nPrivate desktop: off\n  {cu_cli.TEXT_GATEWAY_OWNS}\n" in out
    assert "Missing programs" not in out
    assert "Private desktop" not in _doctor_text(monkeypatch, capsys, None)


# What the agent reads about it.

_REFUSALS = (
    Path(pd.__file__).resolve().parents[1]
    / "builtin_skills"
    / "computer-use"
    / "references"
    / "refusals.md"
)


def test_the_skill_quotes_every_answer_a_call_gets_from_the_private_desktop() -> None:
    table = _REFUSALS.read_text(encoding="utf-8")
    for text in (
        pd.TEXT_OFFER,
        pd.TEXT_STARTING,
        pd.TEXT_STOPPED,
        pd.TEXT_STUCK,
        pd.TEXT_TOO_MANY_APPS,
        pd.ERR_STALE,
        pd.TEXT_STOPPING,
        pd.ERR_GATEWAY_ONLY,
    ):
        assert f"`{text}`" in table, text
    # A long answer is quoted up to a cut, which must still be its own opening words.
    for text in (pd.TEXT_OFFER_MISSING, pd.TEXT_LATCHED, pd.ERR_OWN_SANDBOX):
        start = table.index(f"`{text[:40]}") + 1
        shown = table[start : table.index("`", start)]
        assert shown.endswith(" …") and text.startswith(shown[: -len(" …")]), shown


def test_the_private_desktop_asks_the_selector_and_never_sys_platform() -> None:
    """``select_default_backend`` stays the one platform branch the spec names.

    Each Linux-only check asks ``platform_id_for_current_os``; the flags themselves are
    pinned by ``test_platform_flags_are_read_only_where_documented``.

    The one read left is the sealed memfd's guard, which mypy needs to type the
    Linux-only calls after it.
    """
    import ast

    from kiro_crew.computer_use import (
        cli,
        linux_driver_apps,
        private_desktop_host,
        private_desktop_setup,
        private_desktop_spawn,
    )

    found: list[tuple[str, int]] = []
    for module in (
        pd,
        private_desktop_host,
        private_desktop_setup,
        private_desktop_spawn,
        linux_driver_apps,
        cli,
    ):
        source = Path(module.__file__).read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute) and node.attr == "platform":
                if isinstance(node.value, ast.Name) and node.value.id == "sys":
                    found.append((module.__name__.rsplit(".", 1)[-1], node.lineno))
    assert [name for name, _line in found] == ["private_desktop_spawn"], found


# ── Against the real programs ─────────────────────────────────────────────────


def _skip_reason() -> str:
    if not sys.platform.startswith("linux"):
        return "the private desktop runs only on Linux"
    if platform_compat.effective_uid() in (None, 0):
        return "the private desktop refuses to start as root"
    if not supervised_tree.can_stop_a_tree():
        return "this kernel cannot tie a supervisor to its parent (no pidfd)"
    try:
        _present, missing = host.find_programs()
    except host.UnsafeProgram as exc:
        return str(exc)
    if missing:
        return "not installed here: " + ", ".join(req.program for req in missing)
    return ""


_SKIP = _skip_reason()
_NEEDS_PROGRAMS = pytest.mark.skipif(bool(_SKIP), reason=_SKIP or "runs here")
_REAL_GROUP = pytest.mark.xdist_group("private_desktop_real")

#: The programs a start must have running, by the name the kernel gives each one.
_PROGRAMS = {"Xvfb", "dbus-daemon", "at-spi-bus-laun"}

#: Starts a private desktop in a process of its own, prints one JSON line naming every
#: program of it and its start folder, then waits on stdin until it is killed (or the
#: test ends and closes it).
_OWNER_CHILD = r"""
import json, os, sys
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
sys.path.insert(0, sys.argv[2])
from test_computer_use_private_desktop_wiring import _members, _ports, _wait_running

host._sandbox_in_effect = lambda: True
owner = pd.Owner(_ports([]))
owner.arm()
snap = _wait_running(owner, float(sys.argv[1]))
members = _members(os.getpid())
folder = owner._running.gen.root if owner._running is not None else ""
report = {"state": snap.state, "reason": snap.reason, "members": members, "folder": folder}
print(json.dumps(report), flush=True)
sys.stdin.read()
"""


def _ports(audit: list[tuple[str, str]]) -> pd.Ports:
    return pd.Ports(
        wanted=lambda: True,
        live_pids=list,
        no_desktop=lambda: True,
        audit=lambda outcome, trigger, _detail: audit.append((outcome, trigger)),
    )


def _wait_running(owner: pd.Owner, budget: float) -> pd.Snapshot:
    """The owner's state once its start ends, an owner action asking; at most *budget* s."""
    deadline = time.monotonic() + budget
    while True:
        snap = owner.ensure(deadline, pd.TRIGGER_OWNER)
        if snap.state != pd.STATE_STARTING or time.monotonic() >= deadline:
            return snap


def _children(parent: int) -> list[int]:
    found = []
    with os.scandir("/proc") as entries:
        for entry in entries:
            if entry.name.isdecimal():
                stat = platform_compat.read_proc_stat(int(entry.name))
                if stat is not None and stat.ppid == parent:
                    found.append(int(entry.name))
    return found


def _members(owner_pid: int, before: Iterable[int] = ()) -> list[list[object]]:
    """``[pid, start_ticks, name]`` of every process in the supervisors *owner_pid* started.

    The supervisors are its children not in *before*; each one's members are its group,
    its session and everything below it (``private_desktop_spawn.census``).
    """
    known = set(before)
    pids: set[int] = set()
    for leader in _children(owner_pid):
        if leader in known:
            continue
        census = spawn.census(leader)
        assert census is not None, "/proc could not be read"
        pids.update(census.members)
    rows: list[list[object]] = []
    for pid in sorted(pids):
        stat = platform_compat.read_proc_stat(pid)
        try:
            name = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if stat is not None and stat.start_ticks is not None:
            rows.append([pid, stat.start_ticks, name])
    return rows


def _pin(rows: Iterable[list[object]]) -> dict[int, tuple[int, str]]:
    """A pidfd for each row, opened only when the pid is still the process listed.

    Opened and signalled the way the host check that enabled these tests opens one, so an
    interpreter without the ``os`` and ``signal`` wrappers runs them too."""
    fds: dict[int, tuple[int, str]] = {}
    for pid, ticks, name in rows:
        assert isinstance(pid, int) and isinstance(name, str)
        fd = _process_group_supervisor._pidfd_open(pid)
        stat = platform_compat.read_proc_stat(pid)
        if stat is None or stat.start_ticks != ticks:
            os.close(fd)
            continue
        fds[fd] = (pid, name)
    return fds


def _still_running(fds: dict[int, tuple[int, str]], budget: float) -> list[str]:
    """The programs whose pidfd is not readable within *budget* seconds."""
    poller = select.poll()
    for fd in fds:
        poller.register(fd, select.POLLIN)
    waiting = set(fds)
    deadline = time.monotonic() + budget
    while waiting:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        for fd, _event in poller.poll(max(1, int(remaining * 1000))):
            waiting.discard(fd)
            poller.unregister(fd)
    return sorted(f"{fds[fd][1]} (pid {fds[fd][0]})" for fd in waiting)


def _end(fds: dict[int, tuple[int, str]]) -> None:
    """Teardown: SIGKILL any program still running through its pidfd, then close them."""
    for fd in fds:
        try:
            _process_group_supervisor._pidfd_send_signal(fd, signal.SIGKILL)
        except OSError:
            pass
        os.close(fd)


def _names(rows: Iterable[list[object]]) -> set[str]:
    return {str(row[2]) for row in rows}


@pytest.fixture
def real_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The host check as shipped but for its sandbox read; yields the data home's leaf.

    The data home is a short folder of its own: the per-test one is too long for the
    accessibility bus's socket path, which the host check holds to 100 bytes.
    """
    # nosemgrep: kirocrew.test-shared-tmp-dir -- a short AF_UNIX socket path, removed below
    home = tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX + "pd-", dir="/tmp")
    try:
        monkeypatch.setenv("KIROCREW_HOME", home)
        monkeypatch.setattr(host, "_sandbox_in_effect", lambda: True)
        leaf = host.leaf_path()
        length = len(os.fsencode(str(leaf / host.LONGEST_SOCKET_TAIL)))
        assert length <= host.MAX_SOCKET_PATH_BYTES, f"the data home is too long ({leaf})"
        yield leaf
    finally:
        shutil.rmtree(home, ignore_errors=True)


@_NEEDS_PROGRAMS
@_REAL_GROUP
def test_a_real_start_admits_its_cookie_and_refuses_a_setup_with_none(real_host: Path) -> None:
    audit: list[tuple[str, str]] = []
    owner = pd.Owner(_ports(audit))
    before = _children(os.getpid())
    fds: dict[int, tuple[int, str]] = {}
    owner.arm()
    try:
        snap = _wait_running(owner, default_timeout())
        assert snap.state == pd.STATE_RUNNING, snap.reason
        rows = _members(os.getpid(), before)
        assert _PROGRAMS <= _names(rows), rows
        fds = _pin(rows)
        env = owner.session_env({})
        assert env["DISPLAY"] == f":{snap.display}"
        deadline = time.monotonic() + default_timeout()
        with x11_wire.open_display(
            env, deadline=deadline
        ) as conn:  # flake-ok: absolute deadline from default_timeout
            assert conn.screen.root_depth == spawn.SCREEN_DEPTH
        address = x11_wire.parse_display(env["DISPLAY"])
        assert not x11_wire.admits_without_auth(
            address, deadline=deadline
        )  # flake-ok: absolute deadline from default_timeout
    finally:
        owner.shutdown()
        left = _still_running(fds, default_timeout())
        _end(fds)
    assert left == []
    assert (pd.OUTCOME_START, pd.TRIGGER_OWNER) in audit
    assert (pd.OUTCOME_STOP, pd.TRIGGER_SHUTDOWN) in audit
    assert not [p.name for p in real_host.iterdir() if p.name.startswith(spawn.GENERATION_PREFIX)]


def _owner_process(budget: float) -> "subprocess.Popen[bytes]":
    """A process of its own that starts a private desktop on this test's data home."""
    return subprocess.Popen(
        [sys.executable, "-c", _OWNER_CHILD, str(budget / 2), str(Path(__file__).resolve().parent)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=os.environ["KIROCREW_HOME"],
        start_new_session=True,
    )


def _running_report(child: "subprocess.Popen[bytes]", budget: float) -> dict[str, Any]:
    """The owner process's report once its desktop runs with every program it needs."""
    assert child.stdout is not None
    ready, _w, _x = select.select([child.stdout], [], [], budget)
    assert ready, "the owner process said nothing"
    report: dict[str, Any] = json.loads(child.stdout.readline() or b"{}")
    assert report.get("state") == pd.STATE_RUNNING, report
    assert _PROGRAMS <= _names(report["members"]), report
    return report


def _reap(child: "subprocess.Popen[bytes]", budget: float) -> None:
    if child.returncode is None:
        # Not reaped yet, so the group id is still the child's own.
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(budget)
    for stream in (child.stdin, child.stdout):
        if stream is not None:
            stream.close()


@_NEEDS_PROGRAMS
@_REAL_GROUP
def test_a_killed_owner_leaves_no_program_of_its_desktop_running(real_host: Path) -> None:
    budget = default_timeout()
    child = _owner_process(budget)
    fds: dict[int, tuple[int, str]] = {}
    left: list[str] = []
    try:
        report = _running_report(child, budget)
        fds = _pin(report["members"])
        assert len(fds) == len(report["members"]), "a program ended before the owner did"
        child.kill()
        child.wait(budget)
        left = _still_running(fds, budget)
    finally:
        _end(fds)
        _reap(child, budget)
    assert left == []


@_NEEDS_PROGRAMS
@_REAL_GROUP
def test_a_start_leaves_the_folder_of_another_process_desktop_until_it_is_killed(
    real_host: Path,
) -> None:
    """Two gateways on one data home: this process starts its desktop while another
    process's desktop runs, and that one's start folder stays whole; once that process
    is killed with SIGKILL, the next start here removes it."""
    budget = default_timeout()
    child = _owner_process(budget)
    fds: dict[int, tuple[int, str]] = {}
    try:
        report = _running_report(child, budget)
        folder = Path(report["folder"])
        assert folder.parent == real_host, report
        fds = _pin(report["members"])
        assert len(fds) == len(report["members"]), "a program ended before the owner did"
        here = pd.Owner(_ports([]))
        here.arm()
        try:
            snap = _wait_running(here, budget)
            assert snap.state == pd.STATE_RUNNING, snap.reason
            assert here._running is not None and here._running.gen.root != str(folder)
            assert (folder / "Xauthority").is_file() and (folder / "run" / "bus").exists()
            assert (folder / "home").is_dir() and (folder / spawn.SESSION_CONF).is_file()
            watch = select.poll()
            for fd in fds:
                watch.register(fd, select.POLLIN)
            assert watch.poll(0) == [], "a program of the other desktop ended"
        finally:
            here.shutdown()
        assert folder.is_dir()
        child.kill()
        child.wait(budget)
        assert _still_running(fds, budget) == []
        assert folder.is_dir()
        again = pd.Owner(_ports([]))
        again.arm()
        try:
            assert _wait_running(again, budget).state == pd.STATE_RUNNING
            assert not folder.exists()
        finally:
            again.shutdown()
    finally:
        _end(fds)
        _reap(child, budget)
