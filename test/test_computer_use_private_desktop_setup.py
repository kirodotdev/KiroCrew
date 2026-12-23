"""The private desktop in Settings: its block, the document's state, Start and Stop.

The owner is a fake that records what setup asked of it; the owner itself is tested in
``test_computer_use_private_desktop``. Each row shows one seam: the block a status read
builds, the state the document gets from it, the two actions and what they write, the
desktop check on the private desktop, and the route's gate and shape.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import check_record, desktop_check, desktop_session, enable_state
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_setup as pds
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    AppRef,
    DriverResult,
    PolicyConfig,
)
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader_document import PendingEditBlocksSave
from kiro_crew.dashboard.handlers import computer_use_setup as setup_api
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, await_until

OWNER = "U0OWNER0000"
_MISSING = host.Availability(
    False,
    host.REFUSED_MISSING,
    "The private desktop needs programs this computer does not have: Xvfb.",
    ("Xvfb",),
    "Install them with: sudo dnf install -y xorg-x11-server-Xvfb.",
)
_ROOT = host.Availability(False, host.REFUSED_ROOT, host.ERR_ROOT)
_FOLDER = host.Availability(False, host.REFUSED_FOLDER_CHANGED, "the folder changed")
_UNCONFINED = host.Availability(False, host.REFUSED_UNCONFINED_SESSION, host.ERR_UNCONFINED_SESSION)
_IDENTITY = (("private", "1"), ("vendor", "The X.Org Foundation"))


class _Owner:
    """What setup reaches of the owner, recorded."""

    def __init__(self) -> None:
        self.snapshot = pd.Snapshot(pd.STATE_IDLE)
        self.offered = pd.Offer(True, host.Availability(True))
        self.host = host.Availability(True)
        self.fresh: list[bool] = []
        self.started: list[str] = []
        self.ensured: list[str] = []

    def offer(self, *, fresh: bool = False) -> pd.Offer:
        self.fresh.append(fresh)
        return self.offered

    def availability(self) -> host.Availability:
        return self.host

    def status(self) -> pd.Snapshot:
        return self.snapshot

    def request_start(self, trigger: str) -> None:
        self.started.append(trigger)

    def ensure(self, _deadline: float, trigger: str) -> pd.Snapshot:
        self.ensured.append(trigger)
        return self.snapshot


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> _Owner:
    fake = _Owner()
    monkeypatch.setattr(pd, "gateway_owner", lambda: fake)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    return fake


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    writes: list[dict] = []
    monkeypatch.setattr(enable_state, "save_state", lambda state: writes.append(dict(state)))
    return writes


def _never(*_args: object, **_kwargs: object) -> Any:
    raise AssertionError("the owner was asked something it must not be asked")


# The block a status read builds.


def test_no_block_off_linux_without_an_owner_or_beside_a_desktop(
    owner, monkeypatch, caplog
) -> None:
    owner.offered = pd.Offer(False, host.Availability(True))
    with caplog.at_level(logging.DEBUG, logger=pds.logger.name):
        assert pds.view({}) is None
    # A desktop session found here is an answer, not a block that could not be read.
    assert not [r for r in caplog.records if r.name == pds.logger.name]
    owner.offered = pd.Offer(True, host.Availability(True))
    assert pds.view({}) is not None
    monkeypatch.setattr(pd, "gateway_owner", lambda: None)
    assert pds.view({}) is None
    monkeypatch.setattr(pd, "gateway_owner", lambda: owner)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    assert pds.view({}) is None


def test_a_process_that_is_not_the_gateway_has_no_block_and_starts_nothing(
    owner, saved, monkeypatch
) -> None:
    """``kirocrew computer setup`` is not the gateway, so it reaches no owner."""
    monkeypatch.setattr(pd, "gateway_owner", lambda: None)
    assert pds.view({"enabled": True}) is None
    assert pds.view({"enabled": True, "virtual_desktop": True}) is None
    assert pds.start(lambda: {"enabled": True}) == pds.ERR_NO_OWNER
    assert saved == [] and owner.started == [] and owner.fresh == []


def test_the_key_off_reads_the_offer_again(owner) -> None:
    found = pds.view({"enabled": True})
    assert found is not None and owner.fresh == [True]
    assert (found.on, found.refusal) == (False, "")
    assert found.block == {
        "offered": True,
        "state": pd.STATE_OFF,
        "display": "",
        "size": "",
        "missing": [],
        "install_hint": "",
        "apps": 0,
        "reason": "",
        "restart": "",
    }


@pytest.mark.parametrize(
    "available, offered",
    [(_MISSING, True), (_ROOT, False), (_FOLDER, True)],
    ids=["missing", "refused-for-good", "refused-now"],
)
def test_the_key_off_block_says_what_the_host_lacks(owner, available, offered) -> None:
    owner.offered = pd.Offer(True, available)
    found = pds.view({})
    assert found is not None and found.refusal == available.refusal
    assert found.block["offered"] is offered
    assert found.block["reason"] == available.reason
    assert found.block["missing"] == list(available.missing)
    assert found.block["install_hint"] == available.install_hint


@pytest.mark.parametrize("on", [False, True], ids=["key-off", "key-on"])
@pytest.mark.parametrize(
    "available, restart",
    [
        (_UNCONFINED, "gateway"),
        (_FOLDER, "gateway"),
        (_MISSING, ""),
        (_ROOT, ""),
        (host.Availability(True), ""),
    ],
    ids=["unconfined-session", "folder-changed", "missing", "refused-for-good", "allowed"],
)
def test_the_block_names_the_restart_a_refusal_waits_on(owner, on, available, restart) -> None:
    """A session started while the sandbox was off, and a folder removed while the gateway
    ran, each hold the start until the gateway restarts; Settings offers that restart
    beside the reason. A restart of the chat sessions leaves the gateway's shared
    background runtime running, which the first one counts too."""
    owner.offered = pd.Offer(True, available)
    owner.host = available
    found = pds.view({"virtual_desktop": on})
    assert found is not None and found.block["restart"] == restart


def test_the_key_off_shows_no_desktop_even_while_one_still_stops(owner) -> None:
    owner.snapshot = pd.Snapshot(pd.STATE_RUNNING, "stopping", display=7, apps=1)
    found = pds.view({})
    assert found is not None
    block = found.block
    assert (block["state"], block["display"], block["size"]) == (pd.STATE_OFF, "", "")
    assert (block["apps"], block["reason"]) == (0, "")


def test_the_block_names_at_most_six_programs(owner) -> None:
    names = tuple(f"program{n}" for n in range(9))
    owner.offered = pd.Offer(True, host.Availability(False, host.REFUSED_MISSING, "x", names))
    found = pds.view({})
    assert found is not None and found.block["missing"] == list(names[: pds.MAX_MISSING])


def test_the_key_on_never_looks_for_a_desktop(owner, monkeypatch) -> None:
    monkeypatch.setattr(owner, "offer", _never)
    owner.snapshot = pd.Snapshot(pd.STATE_RUNNING, display=7, apps=2)
    found = pds.view({"virtual_desktop": True})
    assert found is not None and found.on
    assert found.block == {
        "offered": False,
        "state": pd.STATE_RUNNING,
        "display": ":7",
        "size": "3200x2000",
        "missing": [],
        "install_hint": "",
        "apps": 2,
        "reason": "",
        "restart": "",
    }
    # A desktop the key asks for keeps its block under the open-source driver too, so its
    # owner can still stop it there.
    assert pds.view({"virtual_desktop": True, "driver": "upstream"}) == found


def test_a_desktop_that_does_not_run_shows_no_display(owner) -> None:
    owner.snapshot = pd.Snapshot(pd.STATE_FAILED, "Xvfb ended", display=7, apps=3)
    owner.host = _MISSING
    found = pds.view({"virtual_desktop": True})
    assert found is not None and found.refusal == host.REFUSED_MISSING
    block = found.block
    assert (block["display"], block["size"], block["apps"]) == ("", "", 0)
    # The refusal that holds now, not the start that failed before it.
    assert block["reason"] == _MISSING.reason and block["missing"] == ["Xvfb"]
    owner.snapshot = pd.Snapshot(pd.STATE_IDLE)
    block = pds.view({"virtual_desktop": True}).block  # type: ignore[union-attr]
    assert block["reason"] == _MISSING.reason


def test_start_reads_the_native_drivers_offer_whatever_the_driver(owner, saved) -> None:
    assert pds.start(lambda: {"enabled": True, "driver": "upstream"}) == ""
    assert owner.fresh == [True] and saved[0]["driver"] == "native"


def test_an_owner_that_cannot_answer_gives_no_block(owner, monkeypatch) -> None:
    def broken() -> pd.Snapshot:
        raise RuntimeError("owner gone")

    monkeypatch.setattr(owner, "status", broken)
    assert pds.view({}) is None


# The document's state.


def _view(on: bool, state: str = pd.STATE_OFF, refusal: str = "", **block: Any) -> pds.View:
    full = {
        "offered": not on,
        "state": state,
        "display": "",
        "size": "",
        "missing": [],
        "install_hint": "",
        "apps": 0,
        "reason": "",
        "restart": "",
    }
    full.update(block)
    return pds.View(on, refusal, full)


@pytest.mark.parametrize(
    "found, expected",
    [
        (_view(False), ("not_configured", pds.TEXT_START, "")),
        (
            _view(False, refusal=host.REFUSED_MISSING, reason="needs Xvfb", install_hint="dnf"),
            ("error", "dnf", pds.PROBLEM_MISSING),
        ),
        (
            _view(False, refusal=host.REFUSED_MISSING, reason="needs Xvfb"),
            ("error", pds.TEXT_INSTALL, pds.PROBLEM_MISSING),
        ),
        (
            _view(False, refusal=host.REFUSED_ROOT, reason=host.ERR_ROOT, offered=False),
            ("unsupported", host.ERR_ROOT, pds.PROBLEM_UNAVAILABLE),
        ),
        (
            _view(False, refusal=host.REFUSED_FOLDER_CHANGED, reason="moved"),
            ("error", "moved", pds.PROBLEM_FAILED),
        ),
        (_view(True, pd.STATE_IDLE), ("not_configured", pd.TEXT_NOT_STARTED, "")),
        (
            _view(True, pd.STATE_IDLE, reason=pd.TEXT_STOPPED),
            ("not_configured", pd.TEXT_STOPPED, ""),
        ),
        (_view(True, pd.STATE_STARTING, reason=pd.TEXT_STARTING), ("not_configured", "", "")),
        (
            _view(True, pd.STATE_LATCHED, reason=pd.TEXT_LATCHED),
            ("error", pds.TEXT_START, pds.PROBLEM_CRASH_LOOP),
        ),
        (
            _view(True, pd.STATE_STUCK, reason=pd.TEXT_STUCK),
            ("error", pd.TEXT_STUCK, pds.PROBLEM_STUCK),
        ),
        (
            _view(True, pd.STATE_FAILED, reason="Xvfb ended"),
            ("error", pds.TEXT_START_AGAIN, pds.PROBLEM_FAILED),
        ),
        (
            _view(True, pd.STATE_FAILED, host.REFUSED_MISSING, reason="needs Xvfb"),
            ("error", pds.TEXT_INSTALL, pds.PROBLEM_MISSING),
        ),
        (
            _view(True, pd.STATE_UNAVAILABLE, host.REFUSED_ROOT, reason=host.ERR_ROOT),
            ("unsupported", host.ERR_ROOT, pds.PROBLEM_UNAVAILABLE),
        ),
        (
            _view(True, pd.STATE_UNAVAILABLE),
            ("error", pds.TEXT_START_AGAIN, pds.PROBLEM_FAILED),
        ),
        (
            _view(True, pd.STATE_FAILED, host.REFUSED_FOLDER_CHANGED, reason="moved"),
            ("error", "moved", pds.PROBLEM_FAILED),
        ),
    ],
    ids=[
        "offer",
        "missing-with-hint",
        "missing",
        "refused-for-good",
        "refused-now",
        "idle",
        "stopped",
        "starting",
        "latched",
        "stuck",
        "failed",
        "failed-missing",
        "unavailable-for-good",
        "unavailable",
        "failed-refused-now",
    ],
)
def test_the_private_desktop_decides_the_document_until_it_runs(found, expected) -> None:
    decided = pds.outcome(found, native=True, session_supported=False)
    assert decided is not None
    assert (decided.state, decided.user_action, decided.problem) == expected
    # A refused action keeps every problem the private desktop decides.
    assert decided.problem in pds.OUTCOME_PROBLEMS | {""}


def test_a_starting_desktop_has_no_step_and_waits_on_the_check_step() -> None:
    """Settings reads the document again while it starts (``setupPollInterval``), so the
    document names no step that would be stale a moment later."""
    found = _view(True, pd.STATE_STARTING, reason=pd.TEXT_STARTING)
    doc = _status(found)
    assert (doc["state"], doc["user_action"], doc["problem"]) == ("not_configured", "", None)
    assert doc["steps"] == [
        {"id": "verify", "status": "current"},
        {"id": "ready", "status": "pending"},
    ]
    assert doc["private_desktop"]["state"] == pd.STATE_STARTING


def test_a_running_desktop_leaves_the_state_to_the_desktop_check() -> None:
    running = _view(True, pd.STATE_RUNNING)
    assert pds.outcome(running, native=True, session_supported=True) is None
    broken = pds.outcome(running, native=True, session_supported=False)
    assert broken is not None
    assert (broken.state, broken.problem, broken.detail) == (
        "error",
        pds.PROBLEM_FAILED,
        pds.ERR_SESSION_FAILED,
    )
    other = pds.outcome(running, native=False, session_supported=True)
    assert other is not None and (other.state, other.user_action) == (
        "not_configured",
        pds.TEXT_START,
    )


#: Each host refusal with the reason the host check gives for it.
_REFUSAL_REASONS = {
    host.REFUSED_NOT_LINUX: host.ERR_NOT_LINUX,
    host.REFUSED_ROOT: host.ERR_ROOT,
    host.REFUSED_NO_PIDFD: host.ERR_NO_PIDFD,
    host.REFUSED_PIDFD_BLOCKED: host.ERR_PIDFD_BLOCKED,
    host.REFUSED_NO_SANDBOX: host.ERR_NO_SANDBOX,
    host.REFUSED_UNSAFE_A11Y_CONFIG: host.ERR_UNSAFE_A11Y_CONFIG.format(
        path="/usr/share/defaults/at-spi2/accessibility.conf", detail="it includes another file"
    ),
    host.REFUSED_A11Y_BUS_OUTSIDE: host.ERR_A11Y_BUS_OUTSIDE.format(
        path="/usr/libexec/at-spi-bus-launcher"
    ),
    host.REFUSED_UNSAFE_PROGRAM: host.ERR_UNSAFE_PROGRAM.format(program="Xvfb", path="/opt/Xvfb"),
    host.REFUSED_PATH_TOO_LONG: host.ERR_PATH_TOO_LONG.format(length=130, limit=100),
    host.REFUSED_UNCONFINED_SESSION: host.ERR_UNCONFINED_SESSION,
    host.REFUSED_MISSING: host.ERR_MISSING.format(programs="Xvfb"),
    host.REFUSED_FOLDER_CHANGED: host.ERR_FOLDER_CHANGED.format(path="/h/computer-use-desktop"),
}
_HINT = "Install them with: sudo dnf install -y xorg-x11-server-Xvfb."
#: The first word of a sentence that tells the owner what to do.
_STEP_WORDS = frozenset(
    "Ask Check Close Fix Install Log Restart Restore Run Start Stop Try Use".split()
)


def _problem_rows() -> list[Any]:
    """Every problem :func:`pds.outcome` gives, with the texts its inputs really carry."""
    rows = []
    for code, reason in _REFUSAL_REASONS.items():
        hint = _HINT if code == host.REFUSED_MISSING else ""
        state = pd.STATE_UNAVAILABLE if code in host.PERMANENT_REFUSALS else pd.STATE_FAILED
        off = _view(False, refusal=code, reason=reason, install_hint=hint)
        rows.append(pytest.param(off, id=f"off-{code}"))
        rows.append(
            pytest.param(_view(True, state, code, reason=reason, install_hint=hint), id=code)
        )
    for name in ("ERR_PROBE", "ERR_STRAYS", "ERR_HELPER_ENDED", "ERR_PINNED"):
        rows.append(pytest.param(_view(True, pd.STATE_FAILED, reason=getattr(pd, name)), id=name))
    for state in (pd.STATE_FAILED, pd.STATE_UNAVAILABLE):
        rows.append(pytest.param(_view(True, state), id=f"{state}-no-reason"))
    rows.append(pytest.param(_view(True, pd.STATE_LATCHED, reason=pd.TEXT_LATCHED), id="latched"))
    rows.append(pytest.param(_view(True, pd.STATE_STUCK, reason=pd.TEXT_STUCK), id="stuck"))
    # Running, and the session check cannot use it.
    rows.append(pytest.param(_view(True, pd.STATE_RUNNING), id="running"))
    return rows


def _shown(decided: pds.Outcome) -> str:
    """The problem as Settings shows it: its message alone, the reason or else the step.

    ``problemText`` in ``website/src/pages/settings/computerUseSetup.ts`` never adds the
    ``user_action``; the view's heading and buttons say the step.
    """
    return decided.detail or decided.user_action


def test_every_refusal_of_the_host_check_has_its_reason_here() -> None:
    codes = {value for name, value in vars(host).items() if name.startswith("REFUSED_")}
    assert set(_REFUSAL_REASONS) == codes


@pytest.mark.parametrize("on", [False, True], ids=["key-off", "key-on"])
@pytest.mark.parametrize("refusal", sorted(_REFUSAL_REASONS))
def test_a_refusal_asks_for_a_restart_only_where_the_block_offers_it(owner, on, refusal) -> None:
    """A refusal line that asks for a restart asks for Kiro Crew's, the one Settings
    offers beside it, and the block offers that restart for no line that does not ask.
    No line asks for a restart of the chat sessions: that leaves the gateway's shared
    background runtime running."""
    reason = _REFUSAL_REASONS[refusal]
    available = host.Availability(False, refusal, reason)
    owner.offered = pd.Offer(True, available)
    owner.host = available
    found = pds.view({"virtual_desktop": on})
    assert found is not None and found.block["reason"] == reason
    asks = "Restart " in reason
    assert asks == (found.block["restart"] == pds.RESTART_GATEWAY), reason
    if asks:
        assert "Restart Kiro Crew" in reason or "Restart the gateway" in reason, reason


@pytest.mark.parametrize("found", _problem_rows())
def test_each_problem_says_one_next_step(found: pds.View) -> None:
    """A reason that names its own step is the whole answer, so no second step is added;
    and the document is read in Settings > Computer Use, so it never sends the owner there."""
    decided = pds.outcome(found, native=True, session_supported=False)
    assert decided is not None and decided.problem, decided
    shown = _shown(decided)
    sentences = shown.replace("? ", ". ").split(". ")
    steps = [s for s in sentences if s.split(" ", 1)[0] in _STEP_WORDS]
    assert len(steps) <= 1, shown
    assert "Settings > Computer Use" not in shown


@pytest.mark.parametrize("found", _problem_rows())
def test_every_problem_fails_the_check_step(found: pds.View) -> None:
    """Every problem fails the check step, the one a Start leaves current, and leaves
    Ready pending, a host refused for good included, so the steps read the same for each."""
    decided = pds.outcome(found, native=True, session_supported=False)
    assert decided is not None and decided.problem, decided
    assert (decided.failed, decided.current) == ("verify", "")


_PRIVATE_SESSION = desktop_session.SessionInfo(
    kind=desktop_session.KIND_X11,
    detail="the private desktop",
    supported=True,
    check_identity=_IDENTITY,
)
_NO_SESSION = desktop_session.SessionInfo(
    kind=desktop_session.KIND_NONE,
    detail="no desktop session",
    supported=False,
    limitations=("No desktop session was found.",),
)


def _status(private: "pds.View | None", **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(
        platform=PLATFORM_LINUX,
        choice="native",
        keystone_enabled=True,
        locked=False,
        install_state=install_mod.InstallState(installed=False, detail="not installed"),
        install_progress={},
        session=_NO_SESSION,
        progress={},
        private=private,
    )
    args.update(kw)
    return setup.build_status(**args)


def _check(passed: bool, detail: str = "") -> check_record.CheckEntry:
    return check_record.CheckEntry(_IDENTITY, "1", passed, 0.0, detail)


def test_the_document_carries_the_block_and_its_state() -> None:
    found = _view(False, refusal=host.REFUSED_MISSING, reason="needs Xvfb")
    doc = _status(found, choice="auto")
    assert doc["private_desktop"] == found.block
    assert doc["state"] == "error" and doc["problem"]["code"] == pds.PROBLEM_MISSING
    assert doc["problem"]["message"] == "needs Xvfb" and doc["problem"]["recoverable"]
    assert [s["id"] for s in doc["steps"]] == ["verify", "ready"]
    offered = _status(_view(False), choice="auto")
    assert offered["steps"] == [
        {"id": "verify", "status": "current"},
        {"id": "ready", "status": "pending"},
    ]
    refused = _status(_view(False, refusal=host.REFUSED_ROOT, reason=host.ERR_ROOT))
    assert refused["problem"]["recoverable"] is False
    # Refused for good fails the check step, as every other problem here does.
    assert refused["steps"] == [
        {"id": "verify", "status": "failed"},
        {"id": "ready", "status": "pending"},
    ]
    assert "private_desktop" not in _status(None)


@pytest.mark.parametrize("on", [False, True], ids=["key-off", "key-on"])
@pytest.mark.parametrize("stop", [pd.STATE_IDLE, pd.STATE_FAILED], ids=["stopped", "start-refused"])
@pytest.mark.parametrize("refusal", [host.REFUSED_UNCONFINED_SESSION, host.REFUSED_FOLDER_CHANGED])
def test_a_refusal_now_is_the_line_beside_the_restart_it_waits_on(owner, on, stop, refusal) -> None:
    """A desktop that stopped for one refusal and meets another now shows the one that
    holds, beside the restart that clears it: the block's reason and restart, and the
    document's message and step, all come from the host check's verdict."""
    reason = _REFUSAL_REASONS[refusal]
    available = host.Availability(False, refusal, reason)
    owner.offered = pd.Offer(True, available)
    owner.host = available
    owner.snapshot = pd.Snapshot(stop, host.ERR_NO_SANDBOX)
    found = pds.view({"virtual_desktop": on})
    assert found is not None
    assert (found.block["reason"], found.block["restart"]) == (reason, pds.RESTART_GATEWAY)
    doc = _status(found)
    assert doc["problem"] == {"code": pds.PROBLEM_FAILED, "message": reason, "recoverable": True}
    assert doc["user_action"] == reason


@pytest.mark.parametrize(
    "available",
    [
        host.Availability(True),
        host.Availability(False),
        # Text with no refusal code: the code decides, as it decides the restart.
        host.Availability(False, "", "a note that names no refusal"),
    ],
    ids=["allowed", "unchecked", "no-code"],
)
@pytest.mark.parametrize(
    "snapshot, message, step",
    [
        (pd.Snapshot(pd.STATE_IDLE, pd.TEXT_STOPPED), None, pd.TEXT_STOPPED),
        (pd.Snapshot(pd.STATE_FAILED, "Xvfb ended"), "Xvfb ended", pds.TEXT_START_AGAIN),
        (pd.Snapshot(pd.STATE_LATCHED, pd.TEXT_LATCHED), pds.TEXT_LATCHED_STOPS, pds.TEXT_START),
    ],
    ids=["stopped", "start-failed", "latched"],
)
def test_with_no_refusal_now_the_owners_last_stop_reason_shows(
    owner, available, snapshot, message, step
) -> None:
    owner.host = available
    owner.snapshot = snapshot
    found = pds.view({"virtual_desktop": True})
    assert found is not None
    assert (found.block["reason"], found.block["restart"]) == (snapshot.reason, "")
    doc = _status(found)
    assert ((doc["problem"] or {}).get("message"), doc["user_action"]) == (message, step)


@pytest.mark.parametrize(
    "available",
    [_UNCONFINED, host.Availability(False, host.REFUSED_NO_SANDBOX, host.ERR_NO_SANDBOX)],
    ids=["unconfined-session", "no-sandbox"],
)
def test_a_stuck_desktop_keeps_its_own_line_while_a_refusal_holds(owner, available) -> None:
    """Stuck is the owner's state now, not a stop's leftover, and its view offers the
    restart its own line names; the block still names the refusal and its restart."""
    owner.host = available
    owner.snapshot = pd.Snapshot(pd.STATE_STUCK, pd.TEXT_STUCK)
    found = pds.view({"virtual_desktop": True})
    assert found is not None and found.block["reason"] == available.reason
    doc = _status(found)
    assert doc["problem"]["code"] == pds.PROBLEM_STUCK
    assert doc["problem"]["message"] == doc["user_action"] == pd.TEXT_STUCK


def _step_at(doc: dict[str, Any]) -> str:
    """The step a document is on: its current or failed one."""
    return next(s["id"] for s in doc["steps"] if s["status"] in ("current", "failed"))


@pytest.mark.parametrize(
    "found, choice",
    [
        pytest.param(_view(False), "auto", id="offer"),
        pytest.param(
            _view(False, refusal=host.REFUSED_MISSING, reason="needs Xvfb"), "auto", id="missing"
        ),
        pytest.param(
            _view(False, refusal=host.REFUSED_FOLDER_CHANGED, reason="moved"),
            "auto",
            id="refused-now",
        ),
        pytest.param(_view(True, pd.STATE_IDLE), "upstream", id="start-again-on-another-driver"),
    ],
)
def test_start_and_its_refusals_sit_on_the_step_a_start_leaves_current(found, choice) -> None:
    """The offer, and each refusal that a fix and Check again turn back into it, are on
    the check step, where a starting and an idle desktop are: the steps never go back
    after Start."""
    before = _status(found, choice=choice)
    starting = _status(_view(True, pd.STATE_STARTING, reason=pd.TEXT_STARTING))
    idle = _status(_view(True, pd.STATE_IDLE))
    assert _step_at(before) == _step_at(starting) == _step_at(idle) == "verify"
    assert before["steps"][-1] == {"id": "ready", "status": "pending"}


def test_the_policy_answers_first_and_the_enable_once_the_key_is_on() -> None:
    """Start is offered while Computer Use is off; Turn on comes once the key is on."""
    locked = _status(_view(False), locked=True)
    assert locked["state"] == "disabled" and "policy" in locked["user_action"]
    off = _status(
        _view(True, pd.STATE_IDLE, reason=pd.TEXT_COMPUTER_USE_OFF), keystone_enabled=False
    )
    assert (off["state"], off["user_action"]) == ("disabled", setup.TEXT_TURN_ON)
    offered = _status(_view(False), keystone_enabled=False)
    assert (offered["state"], offered["user_action"]) == ("not_configured", pds.TEXT_START)


@pytest.mark.parametrize(
    "check, state, problem",
    [
        (None, "not_configured", None),
        (_check(False, pds.ERR_NO_APPS), "error", pds.PROBLEM_NO_APPS),
        (_check(False, "the capture brought no image"), "error", setup.PROBLEM_VERIFY_FAILED),
        (_check(True), "ready", None),
    ],
    ids=["never-checked", "no-apps", "failed", "passed"],
)
def test_a_running_desktop_is_ready_only_after_its_check(check, state, problem) -> None:
    doc = _status(_view(True, pd.STATE_RUNNING), session=_PRIVATE_SESSION, check=check)
    assert doc["state"] == state
    assert (doc["problem"] or {}).get("code") == problem


@pytest.mark.parametrize(
    "check, state, steps",
    [
        (None, "not_configured", ["current", "pending"]),
        (_check(False, pds.ERR_NO_APPS), "not_configured", ["current", "pending"]),
        (_check(True), "ready", ["done", "done"]),
    ],
    ids=["never-checked", "failed-earlier", "passed-earlier"],
)
def test_a_waiting_desktop_is_ready_once_a_check_on_it_passed(check, state, steps) -> None:
    """A check holds across starts, so a desktop that waits for the next call keeps the
    Ready a check on an earlier start gave it; an earlier failure is not shown again."""
    doc = _status(_view(True, pd.STATE_IDLE), check=check)
    assert (doc["state"], doc["user_action"], doc["problem"]) == (
        state,
        pd.TEXT_NOT_STARTED,
        None,
    )
    assert [s["status"] for s in doc["steps"]] == steps
    # Computer Use off still answers first, and a running check is still shown.
    off = _status(_view(True, pd.STATE_IDLE), check=check, keystone_enabled=False)
    assert off["state"] == "disabled"
    assert _status(_view(True, pd.STATE_IDLE), check=check, verifying=True)["state"] == (
        "validating"
    )


def test_a_status_read_finds_the_check_a_waiting_desktop_passed(monkeypatch, tmp_path) -> None:
    """No session names a desktop that waits, so the private desktop's own identity
    finds its check."""
    identity = (("private", "1"), ("xvfb", "7:8:9:10"), ("uid", "1000"))
    keystone = {"enabled": True, "driver": "native", "virtual_desktop": True}
    monkeypatch.setattr(setup, "_keystone", lambda: dict(keystone))
    monkeypatch.setattr(pds, "view", lambda _state: _view(True, pd.STATE_IDLE))
    monkeypatch.setattr(pd, "check_identity", lambda *_args: identity)
    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(setup, "_session", lambda _platform, _kind: _NO_SESSION)
    assert setup.get_setup_status(tmp_path)["state"] == "not_configured"
    directory = setup._check_dir(tmp_path)
    directory.mkdir(parents=True, exist_ok=True)
    check_record.record(
        directory, identity, setup._product_version(), passed=True, detail="", at=0.0
    )
    doc = setup.get_setup_status(tmp_path)
    assert (doc["state"], doc["private_desktop"]["state"]) == ("ready", pd.STATE_IDLE)


def test_a_running_desktop_the_session_check_refuses_keeps_that_reason_a_limitation() -> None:
    """The session's reason gives a desktop session's advice, so it is not the problem."""
    advice = "no bus answers. Log in to a desktop session that starts it"
    refused = desktop_session.SessionInfo(
        kind=desktop_session.KIND_X11,
        detail="X11 display :7",
        supported=False,
        limitations=(advice,),
    )
    doc = _status(_view(True, pd.STATE_RUNNING), session=refused)
    assert doc["problem"]["message"] == pds.ERR_SESSION_FAILED
    assert doc["user_action"] == pds.TEXT_START_AGAIN
    assert doc["limitations"] == [advice]


@pytest.mark.parametrize(
    "found",
    [
        pytest.param(_view(False), id="offer"),
        pytest.param(_view(True, pd.STATE_LATCHED, reason=pd.TEXT_LATCHED), id="latched"),
        pytest.param(_view(True, pd.STATE_FAILED, reason="Xvfb ended"), id="failed"),
        pytest.param(_view(True, pd.STATE_STARTING, reason=pd.TEXT_STARTING), id="starting"),
    ],
)
def test_a_running_check_is_shown_over_the_private_desktop(found: pds.View) -> None:
    """A check that runs has not failed: the document is the check's, so the dialog
    shows it instead of an error or a Start that would only be refused."""
    doc = _status(found, verifying=True)
    assert (doc["state"], doc["user_action"], doc["problem"]) == ("validating", "", None)
    assert doc["steps"] == [
        {"id": "verify", "status": "current"},
        {"id": "ready", "status": "pending"},
    ]
    assert doc["private_desktop"] == found.block
    assert _status(found)["state"] != "validating"


def test_a_filtered_pidfd_open_is_not_called_a_linux_too_old() -> None:
    """A seccomp filter that refuses pidfd_open is not cured by a newer Linux, so
    Settings shows the reason, which names the filter."""
    reason = host.ERR_PIDFD_BLOCKED
    doc = _status(_view(False, refusal=host.REFUSED_PIDFD_BLOCKED, reason=reason))
    assert doc["problem"]["message"] == reason != pds.TEXT_TOO_OLD
    assert doc["problem"]["recoverable"] is False


@pytest.mark.parametrize("code", [host.REFUSED_A11Y_BUS_OUTSIDE, host.REFUSED_NO_PIDFD])
def test_settings_shows_a_linux_too_old_as_that_alone_and_keeps_why(code: str) -> None:
    """The reason names a program or a kernel feature; Settings shows one plain line, and
    the reason stays the document's next step and the block's, where the agent reads it."""
    reason = _REFUSAL_REASONS[code]
    for found in (
        _view(False, refusal=code, reason=reason, offered=False),
        _view(True, pd.STATE_UNAVAILABLE, code, reason=reason),
    ):
        doc = _status(found)
        assert doc["problem"]["code"] == pds.PROBLEM_UNAVAILABLE
        assert doc["problem"]["message"] == pds.TEXT_TOO_OLD
        assert doc["user_action"] == reason == doc["private_desktop"]["reason"]
    # Every other refusal for good is its own reason, which says what to change.
    root = _status(_view(False, refusal=host.REFUSED_ROOT, reason=host.ERR_ROOT))
    assert root["problem"]["message"] == host.ERR_ROOT


def test_latched_names_its_state_and_leaves_the_step_to_start() -> None:
    decided = pds.outcome(
        _view(True, pd.STATE_LATCHED, reason=pd.TEXT_LATCHED), native=True, session_supported=False
    )
    assert decided is not None
    assert _shown(decided) == pds.TEXT_LATCHED_STOPS
    assert decided.user_action == pds.TEXT_START
    assert pds.TEXT_LATCHED_STOPS.split(" ", 1)[0] not in _STEP_WORDS


def test_the_no_apps_text_is_the_private_desktops_alone() -> None:
    doc = _status(None, session=_PRIVATE_SESSION, check=_check(False, pds.ERR_NO_APPS))
    assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED


def test_a_status_read_carries_the_block_it_was_given(monkeypatch, tmp_path: Path) -> None:
    seen: list[dict] = []
    keystone = {"enabled": True, "virtual_desktop": False}

    def view(state: dict) -> pds.View:
        seen.append(state)
        return _view(False)

    monkeypatch.setattr(setup, "_keystone", lambda: dict(keystone))
    monkeypatch.setattr(pds, "view", view)
    # The document is built for a fixed computer, never from the suite's own session.
    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(setup, "_session", lambda _platform, _kind: _NO_SESSION)
    doc = setup.get_setup_status(tmp_path)
    assert seen == [keystone] and doc["private_desktop"] == _view(False).block


# Start and Stop.


def test_start_turns_the_key_on_with_the_native_driver(owner, saved) -> None:
    keystone = {"enabled": True, "driver": "auto", "allowed_apps": ["gedit"]}
    assert pds.start(lambda: dict(keystone)) == ""
    assert saved == [
        {"enabled": True, "driver": "native", "allowed_apps": ["gedit"], "virtual_desktop": True}
    ]
    assert owner.fresh == [True] and owner.started == [pd.TRIGGER_OWNER]


@pytest.mark.parametrize(
    "offer, text",
    [
        (pd.Offer(False, host.Availability(True)), pds.ERR_DESKTOP_FOUND),
        (pd.Offer(True, _MISSING), _MISSING.reason),
        (pd.Offer(True, _ROOT), host.ERR_ROOT),
        (
            pd.Offer(True, host.Availability(False, host.REFUSED_NO_PIDFD, host.ERR_NO_PIDFD)),
            pds.TEXT_TOO_OLD,
        ),
        (pd.Offer(True, host.Availability(False)), pd.TEXT_NOT_RUNNING),
    ],
    ids=["desktop-found", "missing", "refused-for-good", "linux-too-old", "no-reason"],
)
def test_start_refuses_where_the_desktop_could_not_run(owner, saved, offer, text) -> None:
    owner.offered = offer
    assert pds.start(lambda: {"enabled": True}) == text
    assert saved == [] and owner.started == []


def test_start_with_the_key_on_asks_for_a_start_without_an_offer(owner, saved, monkeypatch):
    monkeypatch.setattr(owner, "offer", _never)
    assert pds.start(lambda: {"virtual_desktop": True, "driver": "auto"}) == ""
    assert saved == [{"virtual_desktop": True, "driver": "native"}]
    assert owner.started == [pd.TRIGGER_OWNER]


def test_start_needs_the_gateways_owner_on_linux(owner, saved, monkeypatch) -> None:
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    assert pds.start(_never) == pds.ERR_NO_OWNER
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(pd, "gateway_owner", lambda: None)
    assert pds.start(_never) == pds.ERR_NO_OWNER
    assert saved == [] and owner.started == []
    pds.ensure_for_check()
    assert owner.ensured == []


def test_stop_turns_the_key_off_and_keeps_the_driver(saved, monkeypatch) -> None:
    monkeypatch.setattr(pd, "gateway_owner", lambda: None)
    pds.stop(lambda: {"enabled": True, "driver": "native", "virtual_desktop": True})
    assert saved == [{"enabled": True, "driver": "native", "virtual_desktop": False}]


@pytest.fixture
def actions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """``run_setup_action`` with its keystone, status and backend reset recorded."""
    seen = SimpleNamespace(keystone={"enabled": True}, resets=0, root=tmp_path)

    def reset() -> None:
        seen.resets += 1

    monkeypatch.setattr(setup, "_keystone_for_update", lambda: dict(seen.keystone))
    monkeypatch.setattr(setup, "get_setup_status", lambda _home=None: {"state": "status"})
    monkeypatch.setattr(setup, "_reset_backend", reset)
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    return seen


def test_the_setup_actions_save_and_reset_the_backend(actions, owner, saved) -> None:
    assert setup.run_setup_action(pds.ACTION_START, actions.root) == {"state": "status"}
    assert saved[-1]["virtual_desktop"] is True and actions.resets == 1
    assert setup.run_setup_action(pds.ACTION_STOP, actions.root) == {"state": "status"}
    assert saved[-1]["virtual_desktop"] is False and actions.resets == 2


def test_start_during_a_check_answers_the_check_and_writes_nothing(actions, owner, saved) -> None:
    """A running check has not failed: Start answers the document as it is, which shows
    the check (``test_a_running_check_is_shown_over_the_private_desktop``), not a problem."""
    setup._verify_running.set()
    try:
        doc = setup.run_setup_action(pds.ACTION_START, actions.root)
    finally:
        setup._verify_running.clear()
    assert doc == {"state": "status"} and saved == []
    assert owner.started == [] and actions.resets == 0


def test_a_start_refusal_is_the_documents_problem(actions, owner, saved) -> None:
    owner.offered = pd.Offer(False, host.Availability(True))
    doc = setup.run_setup_action(pds.ACTION_START, actions.root)
    assert doc["problem"] == {
        "code": setup.PROBLEM_ACTION_FAILED,
        "message": pds.ERR_DESKTOP_FOUND,
        "recoverable": True,
    }
    assert saved == [] and actions.resets == 0


def test_only_stop_runs_under_the_policy(actions, owner, saved, monkeypatch) -> None:
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: True)
    assert setup.run_setup_action(pds.ACTION_START, actions.root) == {"state": "status"}
    assert saved == [] and owner.started == []
    setup.run_setup_action(pds.ACTION_STOP, actions.root)
    assert saved == [{"enabled": True, "virtual_desktop": False}]


def _crash_loop_doc(_home: object = None) -> dict[str, Any]:
    """A document the private desktop decided: latched, with its own problem."""
    return {
        "state": "error",
        "problem": {"code": pds.PROBLEM_CRASH_LOOP, "message": "it stopped", "recoverable": True},
    }


def _pending(_state: dict) -> None:
    raise PendingEditBlocksSave(lp.LEAF_COMPUTER_USE)


def _write_failed(_state: dict) -> None:
    raise OSError("no space left on device")


@pytest.mark.parametrize(
    "action, cause, text",
    [
        (pds.ACTION_START, "pending", lp.PENDING_SAVE_REFUSED),
        (pds.ACTION_STOP, "pending", lp.PENDING_SAVE_REFUSED),
        (pds.ACTION_START, "write", f"{pds.ACTION_START} failed: no space left on device"),
        (pds.ACTION_STOP, "write", f"{pds.ACTION_STOP} failed: no space left on device"),
    ],
    ids=["start-pending", "stop-pending", "start-write", "stop-write"],
)
def test_a_refused_action_keeps_the_problem_the_private_desktop_decided(
    actions, owner, monkeypatch, action, cause, text
) -> None:
    """Only the text changes, so the dialog keeps the private desktop's view, never the
    driver's error view, whose Reset removes the open-source driver's install."""
    actions.keystone = {"enabled": True, "virtual_desktop": True}
    monkeypatch.setattr(setup, "get_setup_status", _crash_loop_doc)
    if cause == "pending":
        monkeypatch.setattr(enable_state, "save_state", _pending)
    else:
        monkeypatch.setattr(enable_state, "save_state", _write_failed)
    doc = setup.run_setup_action(action, actions.root)
    assert doc["problem"] == {
        "code": pds.PROBLEM_CRASH_LOOP,
        "message": text,
        "recoverable": True,
    }
    assert owner.started == [] and actions.resets == 0


@pytest.mark.parametrize(
    "shown, code, recoverable",
    [
        (pds.PROBLEM_UNAVAILABLE, pds.PROBLEM_UNAVAILABLE, False),
        (pds.PROBLEM_FAILED, pds.PROBLEM_FAILED, True),
        (setup.PROBLEM_VERIFY_FAILED, setup.PROBLEM_ACTION_FAILED, True),
        (pds.PROBLEM_NO_APPS, setup.PROBLEM_ACTION_FAILED, True),
    ],
    ids=["refused-for-good", "failed", "check-failed", "no-apps"],
)
def test_only_the_private_desktops_own_problem_keeps_its_code(
    actions, owner, saved, monkeypatch, shown, code, recoverable
) -> None:
    """A failed desktop check is the check's view, so a refusal over it is the action's."""
    owner.offered = pd.Offer(False, host.Availability(True))
    monkeypatch.setattr(
        setup,
        "get_setup_status",
        lambda _home=None: {"problem": {"code": shown, "message": "x", "recoverable": True}},
    )
    doc = setup.run_setup_action(pds.ACTION_START, actions.root)
    assert doc["problem"] == {
        "code": code,
        "message": pds.ERR_DESKTOP_FOUND,
        "recoverable": recoverable,
    }
    assert saved == []


def test_stop_while_a_hand_edit_is_pending_says_so_and_writes_nothing(
    monkeypatch, tmp_path: Path
) -> None:
    """Only Apply or Discard writes a pending file, as for every other save of it."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    monkeypatch.setattr(setup, "get_setup_status", lambda _home=None: {"state": "ready"})
    monkeypatch.setattr(setup, "_reset_backend", _never)
    endorsed = b'{\n  "enabled": true,\n  "virtual_desktop": true\n}\n'
    edited = b'{\n  "enabled": true,\n  "virtual_desktop": true,\n  "note": 1\n}\n'
    lp.record(lp.LEAF_COMPUTER_USE, endorsed, strict=True)
    path = enable_state.computer_use_state_path()
    path.write_bytes(edited)
    doc = setup.run_setup_action(pds.ACTION_STOP, tmp_path)
    assert doc["problem"] == {
        "code": setup.PROBLEM_ACTION_FAILED,
        "message": lp.PENDING_SAVE_REFUSED,
        "recoverable": True,
    }
    assert path.read_bytes() == edited
    assert lp.endorsed_bytes(lp.LEAF_COMPUTER_USE) == endorsed


@pytest.mark.parametrize("action", pds.ACTIONS)
def test_an_unreadable_keystone_is_never_overwritten(
    actions, owner, saved, monkeypatch, action
) -> None:
    def unreadable() -> dict:
        raise setup.KeystoneUnreadable("computer_use.json is not valid JSON")

    monkeypatch.setattr(setup, "_keystone_for_update", unreadable)
    doc = setup.run_setup_action(action, actions.root)
    assert doc["problem"]["code"] == setup.PROBLEM_KEYSTONE_UNREADABLE
    assert saved == [] and owner.started == []


def _unreadable() -> dict:
    raise setup.KeystoneUnreadable("computer_use.json is not valid JSON")


@pytest.mark.parametrize("decided", [None, pds.PROBLEM_CRASH_LOOP], ids=["offer", "latched"])
@pytest.mark.parametrize(
    "action, cause",
    [
        (pds.ACTION_START, "desktop-found"),
        (pds.ACTION_START, "pending"),
        (pds.ACTION_STOP, "pending"),
        (pds.ACTION_START, "write"),
        (pds.ACTION_STOP, "unreadable"),
    ],
)
def test_a_refused_action_says_its_next_step_once(
    actions, owner, monkeypatch, action, cause, decided
) -> None:
    """The refusal's own text is the whole answer, so the document's next step for the
    state the action did not change ("Start the private desktop.") is not added to it."""
    problem = decided and {"code": decided, "message": "it stopped", "recoverable": True}
    monkeypatch.setattr(
        setup,
        "get_setup_status",
        lambda _home=None: {"state": "error", "user_action": pds.TEXT_START, "problem": problem},
    )
    if cause == "desktop-found":
        owner.offered = pd.Offer(False, host.Availability(True))
    elif cause == "pending":
        monkeypatch.setattr(enable_state, "save_state", _pending)
    elif cause == "write":
        monkeypatch.setattr(enable_state, "save_state", _write_failed)
    elif cause == "unreadable":
        monkeypatch.setattr(setup, "_keystone_for_update", _unreadable)
    doc = setup.run_setup_action(action, actions.root)
    assert doc["problem"]["message"] and doc["problem"]["message"] != "it stopped"
    assert doc["user_action"] == ""


# The desktop check on the private desktop.


def test_the_check_starts_the_private_desktop_and_says_its_own_no_target(
    actions, owner, monkeypatch
) -> None:
    asked: list[str] = []

    def run(_backend: object, _cfg: object, *, capture: bool, no_target: str) -> Any:
        asked.append(no_target)
        return desktop_check.CheckOutcome(False, no_target)

    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(setup, "_keystone", lambda: {"driver": "native"})
    monkeypatch.setattr(setup, "_native_linux_session", lambda: _PRIVATE_SESSION)
    monkeypatch.setattr(pd, "wanted", lambda state=None: True)
    monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: object())
    monkeypatch.setattr(enable_state, "load_policy_config", PolicyConfig)
    monkeypatch.setattr(desktop_check, "run", run)
    setup.run_setup_action("verify", actions.root)
    assert owner.ensured == [pd.TRIGGER_VERIFY] and asked == [pds.ERR_NO_APPS]
    entry = check_record.lookup(setup._check_dir(actions.root), _IDENTITY, setup._product_version())
    assert entry is not None and entry.detail == pds.ERR_NO_APPS
    monkeypatch.setattr(pd, "wanted", lambda state=None: False)
    setup.run_setup_action("verify", actions.root)
    assert owner.ensured == [pd.TRIGGER_VERIFY] and asked[-1] == desktop_check.ERR_NO_TARGET


@pytest.mark.parametrize("note", ["", "Some apps could not be read in full"])
def test_the_desktop_check_names_the_text_it_is_given_for_no_window(note: str) -> None:
    """The private desktop's own text, then the listing's note when it could not read all."""
    listed = DriverResult(
        ok=True, text=note, apps=(AppRef(name="x", pid=UNALLOCATABLE_PID, window_id=0),)
    )
    backend = SimpleNamespace(list_apps=lambda: listed)
    outcome = desktop_check.run(backend, PolicyConfig(), no_target=pds.ERR_NO_APPS)  # type: ignore[arg-type]
    detail = f"{pds.ERR_NO_APPS} {note}." if note else pds.ERR_NO_APPS
    assert outcome == desktop_check.CheckOutcome(False, detail)
    # An app may be open that the listing left out, so only a full listing is "empty".
    assert pds.check_problem(outcome.detail) == ("" if note else pds.PROBLEM_NO_APPS)


# The route.


def _identity(user: str, app: str):
    @web.middleware
    async def middleware(request: web.Request, handler):
        request["user"] = user
        request["app"] = app
        return await handler(request)

    return middleware


class _Setup:
    """Stands in for the setup module; a verify waits on ``release``."""

    def __init__(self) -> None:
        self.actions: list[str] = []
        self.release = threading.Event()
        self.release.set()

    def get_setup_status(self) -> object:
        return {"state": "validating"}

    def run_setup_action(self, action: str) -> object:
        self.actions.append(action)
        if action == "verify":
            assert self.release.wait(30), "the check was never released"
        return {"state": "not_configured"}


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = _Setup()
    module = types.ModuleType(setup_api.SETUP_MODULE)
    module.get_setup_status = fake.get_setup_status  # type: ignore[attr-defined]
    module.run_setup_action = fake.run_setup_action  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, setup_api.SETUP_MODULE, module)
    audits: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        setup_api,
        "_audit",
        lambda _req, op, outcome, resources="": audits.append((op, outcome, resources)),
    )
    monkeypatch.setattr(setup_api, "_inflight", None)
    fake.audits = audits  # type: ignore[attr-defined]
    yield fake
    fake.release.set()


def _app(user: str = OWNER, app: str = "") -> web.Application:
    made = web.Application(middlewares=[_identity(user, app)])
    made["state"] = SimpleNamespace(owner_id=OWNER)
    made.router.add_post("/api/computer-use/setup", setup_api.api_computer_use_setup_post)
    return made


@pytest.mark.asyncio
@pytest.mark.parametrize("action", pds.ACTIONS)
@pytest.mark.parametrize(
    "user, app, code",
    [(OWNER, "crew-tunnel", "dashboard_user_required"), ("U0SOMEONEELSE", "", "owner_only")],
    ids=["app-token", "non-owner"],
)
async def test_only_the_owner_starts_or_stops_it(route, action, user, app, code) -> None:
    async with TestClient(TestServer(_app(user, app))) as client:
        response = await client.post("/api/computer-use/setup", json={"action": action})
        assert response.status == 403
        assert (await response.json())["code"] == code
    assert route.actions == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", pds.ACTIONS)
async def test_the_owner_starts_and_stops_it_audited(route, action) -> None:
    async with TestClient(TestServer(_app())) as client:
        response = await client.post("/api/computer-use/setup", json={"action": action})
        assert response.status == 200
    assert route.actions == [action]
    assert route.audits == [
        (setup_api.OP_SETUP_ACTION, "allowed", f"action={action} state=not_configured")
    ]


@pytest.mark.asyncio
async def test_start_and_stop_run_while_a_check_holds_the_slot(route) -> None:
    route.release.clear()
    async with TestClient(TestServer(_app())) as client:
        check = asyncio.ensure_future(
            client.post("/api/computer-use/setup", json={"action": "verify"})
        )
        await async_wait_until(lambda: route.actions == ["verify"])
        for action in pds.ACTIONS:
            response = await client.post("/api/computer-use/setup", json={"action": action})
            assert (await response.json())["state"] == "not_configured"
        assert route.actions == ["verify", *pds.ACTIONS]
        route.release.set()
        await await_until(check)


def test_the_route_shapes_the_block() -> None:
    raw = {
        "state": "error",
        "private_desktop": {
            "offered": "yes",
            "state": "dancing",
            "display": ":7 and more",
            "size": "3200x2000x24",
            "missing": ["Xvfb", "", 42, "p" * 40, *[f"q{n}" for n in range(8)]],
            "install_hint": "  sudo   dnf install -y xvfb  " + "x" * 400,
            "apps": True,
            "reason": "why",
            "restart": "everything",
            "cookie": "never shown",
        },
    }
    block = setup_api.shape_document(raw)["private_desktop"]
    assert block == {
        "offered": False,
        "state": "unavailable",
        "display": "",
        "size": "",
        "missing": ["Xvfb", "p" * 32, "q0", "q1", "q2", "q3"],
        "install_hint": ("sudo dnf install -y xvfb " + "x" * 400)[: setup_api.MAX_HINT],
        "apps": 0,
        "reason": "why",
        "restart": "",
    }
    bare = setup_api.shape_document({"private_desktop": {"display": "77"}})["private_desktop"]
    assert bare["display"] == ""
    unicode = {"display": ":\u00b2", "size": "\u00b2x2"}
    assert (
        setup_api.shape_document({"private_desktop": unicode})["private_desktop"]["display"] == ""
    )
    assert setup_api.shape_document({"private_desktop": unicode})["private_desktop"]["size"] == ""
    good = {"offered": True, "state": "running", "display": ":12", "size": "3200x2000", "apps": 12}
    shaped = setup_api.shape_document({"private_desktop": good})["private_desktop"]
    assert (shaped["offered"], shaped["state"], shaped["display"], shaped["size"]) == (
        True,
        "running",
        ":12",
        "3200x2000",
    )
    assert shaped["apps"] == 12
    # The one restart a refusal waits on is the gateway's; any other word names none.
    for restart, kept in ((pds.RESTART_GATEWAY, pds.RESTART_GATEWAY), ("sessions", "")):
        held = {"state": "failed", "restart": restart}
        shaped_held = setup_api.shape_document({"private_desktop": held})["private_desktop"]
        assert shaped_held["restart"] == kept
    assert (
        setup_api.shape_document({"private_desktop": dict(good, apps=13)})["private_desktop"][
            "apps"
        ]
        == 0
    )
    assert "private_desktop" not in setup_api.shape_document({"private_desktop": "x"})


def test_the_dialog_gives_each_problem_the_private_desktop_decides_its_own_view() -> None:
    source = Path(__file__).resolve().parents[1] / "website/src/pages/settings/computerUseSetup.ts"
    text = source.read_text(encoding="utf-8")
    listed = text.split("const PRIVATE_DESKTOP_PROBLEMS = new Set([", 1)[1].split("])", 1)[0]
    names = {item.strip().strip("'") for item in listed.split(",") if item.strip()}
    assert names == pds.OUTCOME_PROBLEMS


def test_the_route_and_setup_name_the_same_actions_and_codes() -> None:
    assert set(pds.ACTIONS) <= set(setup_api.SETUP_ACTIONS) & set(setup.ACTIONS)
    assert set(pds.ACTIONS) <= setup_api._KEYSTONE_ACTIONS
    assert setup_api._SLOTLESS_ACTIONS == frozenset(pds.ACTIONS)
    assert set(pds.PROBLEM_CODES) <= setup_api._PROBLEM_CODES
    assert setup_api._PRIVATE_STATES == frozenset(
        {
            pd.STATE_OFF,
            pd.STATE_UNAVAILABLE,
            pd.STATE_IDLE,
            pd.STATE_STARTING,
            pd.STATE_RUNNING,
            pd.STATE_FAILED,
            pd.STATE_LATCHED,
            pd.STATE_STUCK,
        }
    )
    assert setup_api.MAX_APPS == pd.MAX_APPS
