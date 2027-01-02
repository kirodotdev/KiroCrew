"""No accessibility request leaves this process while its own grant reads false.

A process that does not hold the grant and makes its first trust check with an
accessibility request gets macOS's "Accessibility Access" alert. Only the person's
click on a setup step may raise it, so the two functions that make a root element (``macos_ffi.ax_app_element``
and ``macos_ffi.ax_system_wide``) read the grant first and, without it, hand out
``macos_ffi.AX_NOT_GRANTED``. The read is ``AXIsProcessTrusted()`` in this process when
it says yes, and a child process's fresh reading when it says no, because HIServices
keeps that process's first answer (``ax_trust_probe``; faked here by ``child``, so
nothing is spawned). Every FFI function
answers that element ``kAXErrorAPIDisabled`` without a call, the answer macOS gives
such a process, so each reader answers what it answered to a refused request. The
setup step's Run check is the one block that sends regardless
(``macos_ffi.ax_setup_click``).

Here: the grant read (in this process every time; on a no, the child's answer, kept
for two seconds, one child at a time, and a child that cannot answer reads as yes), the
two creators,
every FFI function against the ungranted element, one read per root element, the Run
check, the readers nobody asked for with a click (the summon, the wait for the person, the
live stream), and a scan that fails any new creator outside the gate. Each tool path
answering as a refused request did is pinned in
``test_computer_use_no_accessibility_prompt_paths.py``. The fake frameworks of
``test_computer_use_ffi.py`` stand in for macOS, so no real framework loads.
"""

from __future__ import annotations

import ast
import functools
import importlib
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _TID_ELEMENT, _FakeFn, _Fakes, _num

from kiro_crew.computer_use import (
    apps_macos,
)
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import (
    capture_macos,
    desktop_session,
    enable_state,
    live_source,
    macos_driver,
    macos_ffi,
    policy,
    private_desktop,
    service,
    session_macos,
    setup,
    snapshot_macos,
)
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    PLATFORM_MACOS,
    AppRef,
    DriverResult,
    PolicyConfig,
    SnapshotRequest,
)
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desktop_agent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles", "child")

_ROOT = Path(__file__).resolve().parents[1]
_PACKAGE = _ROOT / "src" / "kiro_crew"
_FFI_AX = _PACKAGE / "computer_use" / "macos_ffi_ax.py"
_FFI_BATCH = _PACKAGE / "computer_use" / "macos_ffi_batch.py"
_FFI_BIND = _PACKAGE / "computer_use" / "macos_ffi_bind.py"
#: Bounds every wait on the Run check's worker, so no test can block forever.
_JOIN_SECS = 10.0

#: Every accessibility call that makes, reads, writes or acts on an element. The trust
#: read and the two type ids the binder reads at load are not among them.
ELEMENT_CALLS = (
    "AXUIElementCreateApplication",
    "AXUIElementCreateSystemWide",
    "AXUIElementCopyAttributeValue",
    "AXUIElementCopyMultipleAttributeValues",
    "AXUIElementSetAttributeValue",
    "AXUIElementCopyActionNames",
    "AXUIElementPerformAction",
    "AXUIElementSetMessagingTimeout",
    "AXUIElementIsAttributeSettable",
    "AXUIElementCopyElementAtPosition",
    "AXUIElementGetPid",
    "_AXUIElementGetWindow",
)
_CREATORS = ("AXUIElementCreateApplication", "AXUIElementCreateSystemWide")

_CREW_PID, _NOTES_PID, _MAIL_PID = 11, 12, 13
#: Front to back: Kiro Crew's own window, then Notes, then Mail.
_WINDOWS = (
    macos_ffi.WindowInfo(
        window_id=1, pid=_CREW_PID, owner_name="Kiro Crew", title="Kiro Crew", layer=0
    ),
    macos_ffi.WindowInfo(
        window_id=2, pid=_NOTES_PID, owner_name="Notes", title="Groceries", layer=0
    ),
    macos_ffi.WindowInfo(window_id=3, pid=_MAIL_PID, owner_name="Mail", title="Inbox", layer=0),
)
_BUNDLES = {
    _CREW_PID: "dev.kiro.crew.app",
    _NOTES_PID: "com.apple.Notes",
    _MAIL_PID: "com.apple.mail",
}
_NOTES_FRONT = desktop_agent.FrontApp("Notes", "com.apple.Notes", "Groceries", _NOTES_PID, 2)
_MAIL_FRONT = desktop_agent.FrontApp("Mail", "com.apple.mail", "Inbox", _MAIL_PID, 3)


class ElementCalls:
    """The element calls and trust reads made on the fake frameworks.

    An element call fails the test while ``fakes.ax.trusted`` is False: without the
    grant no request may leave. With ``refused`` set it answers as macOS answers a
    process without the grant, the way every request was answered before the gate:
    the two creators still make an element, the messaging timeout is set, and every
    request is ``kAXErrorAPIDisabled``. Otherwise it reaches the fake frameworks.
    """

    def __init__(self, fakes: _Fakes) -> None:
        self._fakes = fakes
        self.made: list[str] = []
        self.trust_reads = 0
        self.refused = False
        #: The grant macOS holds when it is not what ``AXIsProcessTrusted()`` reads here:
        #: a read HIServices kept from before the grant. ``None`` while the two agree.
        self.held: "bool | None" = None
        #: The fake each watched call forwards to while the grant is held.
        self.real: dict[str, Any] = {}
        for name in ELEMENT_CALLS:
            fn = getattr(fakes.ax, name, None)
            if fn is None:
                continue
            self.real[name] = fn
            setattr(fakes.ax, name, _FakeFn(functools.partial(self._call, name)))
        self._trusted = fakes.ax.AXIsProcessTrusted
        fakes.ax.AXIsProcessTrusted = _FakeFn(self._read_trust)

    def _read_trust(self) -> Any:
        self.trust_reads += 1
        return self._trusted()

    def _call(self, name: str, *args: Any) -> Any:
        self.made.append(name)
        held = self._fakes.ax.trusted if self.held is None else self.held
        if not held:
            raise AssertionError(f"{name} was called without the Accessibility grant")
        if not self.refused:
            return self.real[name](*args)
        if name in _CREATORS:
            return self._fakes.heap.new(_TID_ELEMENT, None)
        if name == "AXUIElementSetMessagingTimeout":
            return 0
        return macos_ffi.AX_ERR_API_DISABLED


def keep_the_ungranted_element_out(fakes: _Fakes) -> None:
    """Fail the test if ``AX_NOT_GRANTED`` reaches any function of a fake framework."""
    for lib in (fakes.ax, fakes.cf, fakes.cg):
        for name, fn in list(vars(lib).items()):
            if callable(fn) and hasattr(fn, "argtypes"):
                setattr(lib, name, _FakeFn(functools.partial(_refuse_ungranted, name, fn)))


def _refuse_ungranted(name: str, fn: Any, *args: Any) -> Any:
    if any(arg is macos_ffi.AX_NOT_GRANTED for arg in args):
        raise AssertionError(f"{name} was handed the ungranted element")
    return fn(*args)


@pytest.fixture
def calls(fakes: _Fakes) -> ElementCalls:
    """The fake frameworks with every element call watched; the grant starts withheld."""
    fakes.ax.trusted = False
    watched = ElementCalls(fakes)
    keep_the_ungranted_element_out(fakes)
    return watched


@dataclass
class ChildReads:
    """The child the gate asks when this process's own grant read says no, faked.

    Nothing is spawned: ``ax_trust_probe._spawn`` answers *out*, or raises *error*, and
    keeps each argv. The child's answer ages on *now*, which only a test moves.
    """

    probe: Any
    out: bytes = b"missing\n"
    error: "BaseException | None" = None
    now: float = 1000.0
    argvs: "list[list[str]]" = field(default_factory=list)
    #: The shipped ``_spawn`` this fake stands in for.
    shipped_spawn: Any = None

    def spawn(self, argv: "list[str]") -> bytes:
        self.argvs.append(list(argv))
        if self.error is not None:
            raise self.error
        return self.out

    @property
    def spawns(self) -> int:
        return len(self.argvs)

    @property
    def module(self) -> Any:
        """``ax_trust_probe`` itself; a tree without it fails the asking test here."""
        assert self.probe is not None, "kiro_crew.computer_use.ax_trust_probe is missing"
        return self.probe


@pytest.fixture
def child(monkeypatch: pytest.MonkeyPatch) -> Iterator[ChildReads]:
    """The fake child, answering ``missing`` until a test says otherwise; no answer kept."""
    # Resolved here, not imported at the top, and a tree without the module gets an
    # empty fake, so each test asserts against that tree rather than erroring in setup.
    try:
        probe = importlib.import_module("kiro_crew.computer_use.ax_trust_probe")
    except ModuleNotFoundError:
        yield ChildReads(None)
        return
    fake = ChildReads(probe, shipped_spawn=probe._spawn)
    monkeypatch.setattr(probe, "_spawn", fake.spawn)
    monkeypatch.setattr(probe, "_monotonic", lambda: fake.now)
    probe.reset()
    yield fake
    probe.reset()


def _stage_front(fakes: _Fakes, calls: ElementCalls, front: "dict[int, bool]") -> None:
    """Give each pid its own application element, answering ``AXFrontmost`` with *front*."""
    elements = {pid: fakes.heap.new(_TID_ELEMENT, None) for pid in front}
    for pid, active in front.items():
        fakes.ax.attrs[(elements[pid], apps_macos.AX_FRONTMOST)] = fakes.new_bool(active)
    calls.real["AXUIElementCreateApplication"] = _FakeFn(lambda pid: elements[_num(pid)])


# ── the grant read ──


def test_the_grant_is_read_on_every_call(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    assert macos_ffi.accessibility_trusted() is False
    fakes.ax.trusted = True
    assert macos_ffi.accessibility_trusted() is True, "a grant counts on the next read"
    fakes.ax.trusted = False
    assert macos_ffi.accessibility_trusted() is False, "so does a revoked one"
    assert calls.trust_reads == 3
    assert child.spawns == 1, "the two noes share one child's answer"
    assert calls.made == []


def test_a_true_read_in_this_process_asks_no_child(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    fakes.ax.trusted = True
    with macos_ffi.ax_application(_APP.pid) as app_elem:
        assert app_elem is not macos_ffi.AX_NOT_GRANTED
    with macos_ffi.ax_system_wide() as system_wide:
        assert system_wide is not macos_ffi.AX_NOT_GRANTED
    assert child.spawns == 0


def test_a_grant_made_while_this_process_reads_no_opens_the_gate_at_the_next_element(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    """HIServices keeps this process's first no; a child reads the grant anew."""
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    assert calls.made == [] and child.spawns == 1

    calls.held, child.out = True, b"granted\n"  # the person turns the switch on
    child.now += _answer_ttl(child)
    with macos_ffi.ax_application(_APP.pid) as app_elem:
        assert app_elem is not macos_ffi.AX_NOT_GRANTED and app_elem.value == _H_ELEMENT
    assert fakes.ax.trusted is False, "this process still reads no"
    assert calls.made[0] == "AXUIElementCreateApplication"
    assert child.spawns == 2


def test_a_child_that_reads_no_grant_lets_nothing_out(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    with macos_ffi.ax_system_wide() as system_wide:
        assert system_wide is macos_ffi.AX_NOT_GRANTED
    child.now += _answer_ttl(child)
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    assert child.spawns == 2 and calls.made == []


def test_a_grant_read_that_fails_here_asks_the_child(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    def broken() -> bool:
        raise OSError("AXIsProcessTrusted could not be read")

    fakes.ax.AXIsProcessTrusted = _FakeFn(broken)
    assert macos_ffi.accessibility_trusted() is False
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    with macos_ffi.ax_system_wide() as system_wide:
        assert system_wide is macos_ffi.AX_NOT_GRANTED
    assert child.spawns == 1 and calls.made == []


#: Each way the child can fail to answer: what it printed, and what its spawn raised.
_CHILD_FAILURES = pytest.mark.parametrize(
    "out, error",
    [
        (b"", subprocess.TimeoutExpired(["python"], 3.0)),
        (b"", OSError("no interpreter")),
        (b"", None),
        (b"unknown\n", None),
        (b"\xff\xfe not a token", None),
    ],
    ids=["timeout", "spawn-error", "no-output", "unknown", "garbage"],
)


@_CHILD_FAILURES
def test_a_child_that_cannot_answer_counts_as_the_grant_held(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads, out: bytes, error: Any
) -> None:
    """Fail open: the gate sends as it did before it existed."""
    child.out, child.error, calls.held = out, error, True
    assert macos_ffi.accessibility_trusted() is True
    with macos_ffi.ax_application(_APP.pid) as app_elem:
        assert app_elem is not macos_ffi.AX_NOT_GRANTED
    assert calls.made[0] == "AXUIElementCreateApplication"


@_CHILD_FAILURES
def test_a_child_that_cannot_answer_is_asked_again_after_two_seconds(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads, out: bytes, error: Any
) -> None:
    """A failed read counts the grant held for 2 s only; it is never kept like a grant."""
    ttl = _answer_ttl(child)
    child.out, child.error = out, error
    assert macos_ffi.accessibility_trusted() is True
    child.now += ttl - 0.1
    assert macos_ffi.accessibility_trusted() is True and child.spawns == 1
    child.out, child.error = b"missing\n", None
    child.now += 0.1
    assert macos_ffi.accessibility_trusted() is False, "read again, and this time no"
    assert child.spawns == 2


def test_a_child_argv_that_cannot_be_built_counts_as_the_grant_held(
    monkeypatch: pytest.MonkeyPatch, fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    """The argv is built inside the read's fail-open, so the gate never raises from it."""

    builds: "list[tuple[str, ...]]" = []

    def no_interpreter(*args: str) -> "list[str]":
        builds.append(args)
        raise TypeError("no interpreter path to spawn")

    monkeypatch.setattr(child.module.platform_compat, "isolated_python_argv", no_interpreter)
    assert macos_ffi.accessibility_trusted() is True
    child.now += _answer_ttl(child)
    assert macos_ffi.accessibility_trusted() is True
    assert child.spawns == 0 and len(builds) == 2, "tried again once the answer ages out"


def test_a_child_no_stands_for_two_seconds_and_no_longer(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    ttl = _answer_ttl(child)
    assert ttl == 2.0
    macos_ffi.ax_app_element(_APP.pid)
    child.now += ttl - 0.1
    macos_ffi.ax_app_element(_APP.pid)
    assert child.spawns == 1, "two root elements within the TTL spawn one child"
    child.now += 0.1
    macos_ffi.ax_app_element(_APP.pid)
    assert child.spawns == 2, "past it, a new child"
    child.now += ttl
    macos_ffi.ax_app_element(_APP.pid)
    assert child.spawns == 3
    assert macos_ffi.accessibility_trusted() is False
    assert calls.made == []


def test_a_child_grant_is_kept_for_the_life_of_the_process(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    """After a grant the child runs once, then never again, as an in-process yes."""
    calls.held, child.out = True, b"granted\n"
    for _ in range(12):
        with macos_ffi.ax_application(_APP.pid) as app_elem:
            assert app_elem is not macos_ffi.AX_NOT_GRANTED
        child.now += _answer_ttl(child) * 5
    assert child.spawns == 1, "a child's yes is not read again"
    assert fakes.ax.trusted is False, "while this process still reads no"
    child.out = b"missing\n"  # a revoke now goes unseen, as it does for an in-process yes
    assert macos_ffi.accessibility_trusted() is True and child.spawns == 1


def test_a_reset_forgets_a_child_grant(
    fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    child.out = b"granted\n"
    assert macos_ffi.accessibility_trusted() is True
    child.module.reset()
    child.out = b"missing\n"
    assert macos_ffi.accessibility_trusted() is False and child.spawns == 2


def test_one_child_runs_while_callers_arrive_together(
    monkeypatch: pytest.MonkeyPatch, fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    probe = child.module
    entered, release = threading.Event(), threading.Event()
    waiting: list[int] = []
    arrived = threading.Condition()
    real_wait_on = probe._wait_on

    def held_spawn(argv: "list[str]") -> bytes:
        entered.set()
        assert release.wait(_JOIN_SECS), "the test never released the child"
        return child.spawn(argv)

    def counted_wait_on(started: Any) -> bool:
        with arrived:
            waiting.append(1)
            arrived.notify_all()
        return real_wait_on(started)

    monkeypatch.setattr(probe, "_spawn", held_spawn)
    monkeypatch.setattr(probe, "_wait_on", counted_wait_on)
    # The callers wait on the held child for the suite's lost-run bound, not the
    # shipped ``_WAIT_SECS``: a loaded runner can spend that before the last caller
    # arrives. ``test_a_caller_that_waits_past_the_bound_counts_the_grant_held``
    # drives its expiry.
    monkeypatch.setattr(probe, "_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    answers: list[Any] = []
    workers = [
        threading.Thread(target=lambda: answers.append(macos_ffi.ax_app_element(_APP.pid)))
        for _ in range(4)
    ]
    workers[0].start()
    assert entered.wait(_JOIN_SECS)
    for worker in workers[1:]:
        worker.start()
    with arrived:
        assert arrived.wait_for(lambda: len(waiting) == 3, _JOIN_SECS)
    release.set()
    for worker in workers:
        worker.join(_JOIN_SECS)
    assert answers == [macos_ffi.AX_NOT_GRANTED] * 4
    assert child.spawns == 1 and calls.made == []


def test_a_caller_that_waits_past_the_bound_counts_the_grant_held(
    monkeypatch: pytest.MonkeyPatch, fakes: _Fakes, calls: ElementCalls, child: ChildReads
) -> None:
    probe = child.module
    entered, release = threading.Event(), threading.Event()

    def held_spawn(argv: "list[str]") -> bytes:
        entered.set()
        assert release.wait(_JOIN_SECS), "the test never released the child"
        return child.spawn(argv)

    monkeypatch.setattr(probe, "_spawn", held_spawn)
    monkeypatch.setattr(probe, "_WAIT_SECS", 0.0)
    first: list[bool] = []
    worker = threading.Thread(target=lambda: first.append(macos_ffi.accessibility_trusted()))
    worker.start()
    try:
        assert entered.wait(_JOIN_SECS)
        assert macos_ffi.accessibility_trusted() is True, "a bounded wait, then yes"
    finally:
        release.set()
        worker.join(_JOIN_SECS)
    assert first == [False] and child.spawns == 1


def test_the_child_is_spawned_as_the_permission_probe_child_is(
    monkeypatch: pytest.MonkeyPatch, child: ChildReads
) -> None:
    """This interpreter, ``-P``, the module, a 3 s bound, no stdin, stdout read."""
    probe = child.module
    seen: dict[str, Any] = {}

    def run(argv: "list[str]", **kwargs: Any) -> Any:
        seen.update(argv=list(argv), **kwargs)
        return SimpleNamespace(stdout=b"missing\n", returncode=0)

    monkeypatch.setattr(probe.subprocess, "run", run)
    assert child.shipped_spawn(["x"]) == b"missing\n"
    assert seen["argv"] == ["x"] and seen["timeout"] == probe.CHILD_TIMEOUT_SECS == 3.0
    assert probe._WAIT_SECS > probe.CHILD_TIMEOUT_SECS, "a waiter outlasts the child it waits on"
    assert seen["stdin"] is subprocess.DEVNULL and seen["stdout"] is subprocess.PIPE
    assert seen["stderr"] is subprocess.DEVNULL
    assert "encoding" not in seen and "text" not in seen, "bytes, decoded by the reader"
    monkeypatch.setattr(probe, "_spawn", child.shipped_spawn)
    assert probe.fresh_reading() is False
    assert seen["argv"] == probe.platform_compat.isolated_python_argv(
        "-P", "-m", "kiro_crew.computer_use.ax_trust_probe"
    )


def test_the_child_prints_its_own_reading_as_one_token(
    fakes: _Fakes, child: ChildReads, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = child.module
    fakes.ax.trusted = True
    assert probe.main() == 0 and capsys.readouterr().out == "granted\n"
    fakes.ax.trusted = False
    assert probe.main() == 0 and capsys.readouterr().out == "missing\n"

    def broken() -> bool:
        raise OSError("AXIsProcessTrusted could not be read")

    fakes.ax.AXIsProcessTrusted = _FakeFn(broken)
    assert probe.main() == 0 and capsys.readouterr().out == "unknown\n"


def _answer_ttl(child: ChildReads) -> float:
    """How long the child's answer stands, read from the module under test."""
    return float(child.module.CHILD_ANSWER_TTL_SECS)


# ── the two creators ──


def test_without_the_grant_no_root_element_is_made(fakes: _Fakes, calls: ElementCalls) -> None:
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    with macos_ffi.ax_application(_APP.pid) as app_elem:
        assert app_elem is macos_ffi.AX_NOT_GRANTED
    with macos_ffi.ax_system_wide() as system_wide:
        assert system_wide is macos_ffi.AX_NOT_GRANTED
    assert calls.made == []
    assert fakes.calls_named(fakes.cf, "CFRelease") == [], "nothing was made to release"


def test_with_the_grant_each_creator_makes_its_element_after_one_read(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    fakes.ax.trusted = True
    with macos_ffi.ax_application(_APP.pid) as app_elem:
        assert app_elem is not macos_ffi.AX_NOT_GRANTED and app_elem.value == _H_ELEMENT
    with macos_ffi.ax_system_wide() as system_wide:
        assert system_wide is not macos_ffi.AX_NOT_GRANTED and system_wide.value
    assert [name for name in calls.made if name in _CREATORS] == list(_CREATORS)
    assert calls.trust_reads == 2, "one grant read per root element"


def test_a_snapshot_reads_the_grant_once_for_its_whole_walk(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    """All AX traffic starts at the root element, so its one read covers every read."""
    fakes.ax.trusted = True
    _stage_window(fakes, children=[{"role": "AXButton", "title": f"B{n}"} for n in range(20)])
    snap = snapshot_macos.build_snapshot(_APP, _req())
    assert len(snap.elements) > 20
    assert calls.made.count("AXUIElementCopyMultipleAttributeValues") > 40
    assert calls.trust_reads == 1


# ── every FFI function against the ungranted element ──

#: ``kAXErrorAPIDisabled``, written out so the table does not take it from the code.
_API_DISABLED = -25211
#: Stands for :data:`macos_ffi.AX_NOT_GRANTED` itself in an expected answer. The
#: element is read when a test runs, so a tree without it fails each test rather
#: than the collection of this file.
_UNGRANTED = "the ungranted element"


def _d() -> Any:
    return macos_ffi.AX_NOT_GRANTED


def _owned_attr() -> Any:
    with macos_ffi.ax_owned_attr(_d(), "AXRole") as answer:
        return answer


#: Each FFI function that takes an element, and what it answers the ungranted one:
#: the answer it gives ``kAXErrorAPIDisabled``, with no call into a framework.
_UNGRANTED_ANSWERS: "dict[str, tuple[Callable[[], Any], Any]]" = {
    "ax_bound": (lambda: macos_ffi.ax_bound(_d()), _UNGRANTED),
    "ax_attr": (lambda: macos_ffi.ax_attr(_d(), "AXRole"), (None, _API_DISABLED)),
    "ax_owned_attr": (_owned_attr, (None, _API_DISABLED)),
    "ax_str": (lambda: macos_ffi.ax_str(_d(), "AXTitle"), ""),
    "ax_text_or_number": (lambda: macos_ffi.ax_text_or_number(_d(), "AXValue"), ("", None)),
    "ax_range": (lambda: macos_ffi.ax_range(_d(), "AXSelectedTextRange"), None),
    "ax_set_range": (
        lambda: macos_ffi.ax_set_range(_d(), "AXSelectedTextRange", 1, 0),
        _API_DISABLED,
    ),
    "ax_range_length": (lambda: macos_ffi.ax_range_length(_d(), "AXSelectedTextRange"), None),
    "ax_url": (lambda: macos_ffi.ax_url(_d(), "AXURL"), ""),
    "ax_bool": (lambda: macos_ffi.ax_bool(_d(), "AXEnabled"), True),
    "ax_bool_opt": (lambda: macos_ffi.ax_bool_opt(_d(), "AXFrontmost"), None),
    "ax_switch_opt": (lambda: macos_ffi.ax_switch_opt(_d(), "AXValue"), (None, False)),
    "ax_is_settable": (lambda: macos_ffi.ax_is_settable(_d(), "AXValue"), False),
    "ax_settable_opt": (lambda: macos_ffi.ax_settable_opt(_d(), "AXValue"), None),
    "ax_parent": (lambda: macos_ffi.ax_parent(_d()), None),
    "ax_label_text": (lambda: macos_ffi.ax_label_text(_d(), "AXTitleUIElement"), ""),
    "same_element": (lambda: macos_ffi.same_element(_d(), _d()), False),
    "element_number": (lambda: macos_ffi.element_number(_d()), None),
    "ax_frame": (lambda: macos_ffi.ax_frame(_d()), None),
    "ax_children": (lambda: macos_ffi.ax_children(_d()), []),
    "ax_retained_elements": (lambda: macos_ffi.ax_retained_elements(_d(), "AXWindows"), []),
    "ax_pid": (lambda: macos_ffi.ax_pid(_d()), 0),
    "ax_visible_run": (
        lambda: macos_ffi.ax_visible_run(_d(), "AXRows", "AXVisibleRows"),
        None,
    ),
    "ax_array_part": (lambda: macos_ffi.ax_array_part(_d(), "AXRows", 0, 5), (0, [])),
    "retain": (lambda: macos_ffi.retain(_d()), _UNGRANTED),
    "ax_attr_error": (
        lambda: macos_ffi.ax_attr_error(_d(), "AXWindows"),
        (False, _API_DISABLED),
    ),
    "release_all": (lambda: macos_ffi.release_all([_d()]), None),
    "ax_actions": (lambda: macos_ffi.ax_actions(_d()), ()),
    "ax_perform": (lambda: macos_ffi.ax_perform(_d(), "AXPress"), _API_DISABLED),
    "ax_perform_bounded": (
        lambda: macos_ffi.ax_perform_bounded(_d(), "AXPress"),
        (_API_DISABLED, False),
    ),
    "ax_set_true_bounded": (
        lambda: macos_ffi.ax_set_true_bounded(_d(), "AXFocused"),
        (_API_DISABLED, False),
    ),
    "ax_set_only_bounded": (
        lambda: macos_ffi.ax_set_only_bounded(_d(), "AXSelectedRows", _d()),
        (_API_DISABLED, False),
    ),
    "ax_set_str": (lambda: macos_ffi.ax_set_str(_d(), "AXValue", "text"), _API_DISABLED),
    "ax_set_true": (lambda: macos_ffi.ax_set_true(_d(), "AXFocused"), _API_DISABLED),
    "ax_set_bool": (lambda: macos_ffi.ax_set_bool(_d(), "AXHidden", False), _API_DISABLED),
    "ax_window_id": (lambda: macos_ffi.ax_window_id(_d()), 0),
    "ax_app_element_at": (
        lambda: macos_ffi.ax_app_element_at(_d(), 10.0, 20.0, _APP.window_id),
        None,
    ),
    "ax_element_at": (lambda: macos_ffi.ax_element_at(_d(), 10.0, 20.0, _APP.pid), None),
}

#: First-parameter names of an FFI function that is handed an element.
_ELEMENT_PARAMETERS = frozenset({"elem", "element", "window", "system_wide", "a", "ref", "refs"})


@pytest.mark.parametrize("name", sorted(_UNGRANTED_ANSWERS))
def test_every_ffi_function_answers_the_ungranted_element_without_a_call(
    name: str, fakes: _Fakes, calls: ElementCalls
) -> None:
    fakes.hit.enable_window_ids()
    keep_the_ungranted_element_out(fakes)
    run, answer = _UNGRANTED_ANSWERS[name]
    cf_before = list(fakes.cf.calls)
    assert run() == (_d() if answer == _UNGRANTED else answer)
    assert calls.made == []
    assert fakes.cf.calls == cf_before


def test_several_attributes_are_not_asked_of_the_ungranted_element(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    batch = macos_ffi.AttributeBatch()
    keep_the_ungranted_element_out(fakes)
    cf_before = list(fakes.cf.calls)
    assert batch.ask(_d(), ("AXRole", "AXTitle")) is False
    batch.close()
    assert (calls.made, fakes.cf.calls) == ([], cf_before)


def test_a_set_of_elements_does_not_take_the_ungranted_one(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    elements = macos_ffi.ElementSet()
    keep_the_ungranted_element_out(fakes)
    cf_before = list(fakes.cf.calls)
    assert (elements.add(_d()), elements.add(None)) == (False, False)
    elements.close()
    assert (calls.made, fakes.cf.calls) == ([], cf_before)


def test_every_ffi_function_given_an_element_is_in_the_table() -> None:
    """A new AX function says what it answers the ungranted element, or this fails."""
    tree = ast.parse(_FFI_AX.read_text(encoding="utf-8"))
    takers = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and node.args.args
        and node.args.args[0].arg in _ELEMENT_PARAMETERS
    }
    assert takers == set(_UNGRANTED_ANSWERS)


# ── the one exception: the setup step's Run check ──


def test_the_setup_click_scope_sends_without_reading_the_grant(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    fakes.ax.trusted = True  # so the watched creator may answer inside the scope
    calls.trust_reads = 0
    with macos_ffi.ax_setup_click():
        fakes.ax.trusted = False
        calls.made.clear()
        with pytest.raises(AssertionError, match="without the Accessibility grant"):
            macos_ffi.ax_app_element(_APP.pid)
        assert calls.made == ["AXUIElementCreateApplication"], "the scope sends regardless"
        assert calls.trust_reads == 0

        other: list[Any] = []
        worker = threading.Thread(target=lambda: other.append(macos_ffi.ax_app_element(1)))
        worker.start()
        worker.join(_JOIN_SECS)
        assert other == [macos_ffi.AX_NOT_GRANTED], "another thread is gated as before"
    calls.made.clear()
    assert macos_ffi.ax_app_element(_APP.pid) is macos_ffi.AX_NOT_GRANTED
    assert calls.made == []


@dataclass
class _RunCheckBackend:
    """Answers the Run check's two reads; its snapshot makes a root element."""

    apps: tuple[AppRef, ...] = (
        AppRef(name="TextEdit", pid=40, bundle_id="com.apple.TextEdit", window_id=7),
    )
    granted: list[bool] = field(default_factory=list)

    def list_apps(self) -> DriverResult:
        return DriverResult(ok=True, apps=self.apps)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        with macos_ffi.ax_application(app.pid) as app_elem:
            self.granted.append(app_elem is not macos_ffi.AX_NOT_GRANTED)
        return DriverResult(ok=False, text="unread")

    def verify_anchor(self, app: AppRef) -> "str | None":
        return None


def test_the_run_check_is_the_one_caller_that_sends_without_the_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fakes: _Fakes
) -> None:
    fakes.ax.trusted = False
    backend = _RunCheckBackend()
    session = desktop_session.SessionInfo(
        kind=desktop_session.KIND_AQUA,
        detail="macOS desktop session",
        supported=True,
        check_identity=(("host", "desktop_app"), ("macos", "26")),
    )
    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_MACOS)
    monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True})
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    monkeypatch.setattr(enable_state, "load_policy_config", lambda state=None: PolicyConfig())
    monkeypatch.setattr(desktop_session, "detect_macos", lambda: session)
    monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: backend)
    monkeypatch.setattr(capture_macos, "measure_snapshot_image", lambda snap: snap)
    monkeypatch.setattr(setup, "_product_version", lambda: "0.16.0")
    monkeypatch.setattr(setup, "_macos_check", None)
    setup.run_setup_action("verify", tmp_path)
    check = setup._macos_check
    assert check is not None and check.finished.wait(_JOIN_SECS)
    assert backend.granted == [True]
    assert fakes.calls_named(fakes.ax, "AXUIElementCreateApplication") == [(40,)]
    assert backend.snapshot(backend.apps[0], SnapshotRequest()).ok is False
    assert backend.granted == [True, False], "the same read outside the check is gated"


# ── the reads nobody asked for with a click ──


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, calls: ElementCalls) -> ElementCalls:
    """A Mac with Computer Use on: the window list, identities and policy are staged.

    The service and the macOS driver run as they ship; only what lies outside the
    accessibility question is stubbed: the keystone, the window list, each pid's
    bundle, the desktop session and the target policy.
    """
    monkeypatch.setattr(enable_state, "load_state", lambda: {})
    monkeypatch.setattr(enable_state, "is_enabled", lambda _state=None: True)
    monkeypatch.setattr(
        enable_state, "load_policy_config", lambda _state=None: SimpleNamespace(bot_name="")
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(_WINDOWS))
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(bundle_id=_BUNDLES.get(pid, "")),
    )
    monkeypatch.setattr(session_macos, "dispatch_cause", lambda: None)
    monkeypatch.setattr(private_desktop, "offer_refusal", lambda _state, _backend: None)
    monkeypatch.setattr(policy, "check_app", lambda *_args, **_kwargs: None)
    svc = ComputerUseService(backend=macos_driver.MacOSBackend())
    monkeypatch.setattr(service, "get_shared_service", lambda: svc)
    return calls


def test_the_frontmost_probe_is_unknown_without_the_grant(
    fakes: _Fakes, calls: ElementCalls
) -> None:
    _stage_front(fakes, calls, {_NOTES_PID: True, _MAIL_PID: False})
    assert apps_macos.is_frontmost(_NOTES_PID) is None
    assert macos_driver.MacOSBackend().frontmost(AppRef(name="Notes", pid=_NOTES_PID)) is None
    assert calls.made == []
    fakes.ax.trusted = True
    assert apps_macos.is_frontmost(_NOTES_PID) is True
    assert apps_macos.is_frontmost(_MAIL_PID) is False


def test_the_summon_reads_the_window_list_alone_without_the_grant(
    fakes: _Fakes, desk: ElementCalls
) -> None:
    """Mail is the active app, but nothing may ask it, so the summon answers Notes: the
    first app in window order that is not Kiro Crew, as when no probe answers."""
    _stage_front(fakes, desk, {_CREW_PID: False, _NOTES_PID: False, _MAIL_PID: True})
    assert desktop_agent.read_front_app() == _NOTES_FRONT
    assert desk.made == []
    fakes.ax.trusted = True
    assert desktop_agent.read_front_app() == _MAIL_FRONT
    fakes.ax.trusted = False
    desk.made.clear()
    assert desktop_agent.read_front_app() == _NOTES_FRONT, "a revoked grant counts too"
    assert desk.made == []


@pytest.mark.asyncio
async def test_the_summon_route_sends_nothing_without_the_grant(
    fakes: _Fakes, desk: ElementCalls
) -> None:
    """The route's own read, on the dispatch pool the gateway runs it on."""
    _stage_front(fakes, desk, {_CREW_PID: False, _NOTES_PID: False, _MAIL_PID: True})
    assert await desktop_agent._read_front_app() == _NOTES_FRONT
    assert desk.made == []


def test_the_wait_for_the_person_reads_the_target_as_unknown_without_the_grant(
    monkeypatch: pytest.MonkeyPatch, fakes: _Fakes, calls: ElementCalls
) -> None:
    """Unknown is its own answer to a read that fails: the app counts as in front."""
    # The app runs: its number is made up, and may be no process or any on this machine.
    monkeypatch.setattr(hold_mod.platform_compat, "pid_exists", lambda _pid: True)
    _stage_front(fakes, calls, {_MAIL_PID: False})
    poll = hold_mod.Hold(idle_reader=lambda _type: 1_000.0, clock=lambda: 50.0)
    assert poll._app_frontmost(_MAIL_PID) is None
    assert calls.made == []
    fakes.ax.trusted = True
    assert poll._app_frontmost(_MAIL_PID) is False


def test_the_live_stream_holds_its_frame_without_the_grant(
    monkeypatch: pytest.MonkeyPatch, fakes: _Fakes, calls: ElementCalls
) -> None:
    monkeypatch.setattr(session_macos, "screen_locked", lambda: False)
    _stage_window(fakes, children=[{"role": "AXButton", "title": "OK"}])
    result = macos_driver.MacOSBackend().live_frame(_APP, _req(want_image=True))
    assert result.ok is False
    assert live_source.held(result.text).reason == live_source.REASON_WINDOW_UNAVAILABLE
    assert calls.made == []
    fakes.ax.trusted = True
    macos_driver.MacOSBackend().live_frame(_APP, _req(want_image=True))
    assert "AXUIElementCreateApplication" in calls.made


# ── no element is made anywhere but behind the gate ──

#: The FFI functions that make a root element, each behind ``_may_send``.
_GATED_CREATORS = frozenset({"ax_app_element", "ax_system_wide"})


@functools.lru_cache(maxsize=1)
def _ax_sources() -> "tuple[tuple[Path, str], ...]":
    """Each package module that names an ``AXUIElement`` call, with its text."""
    found = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "AXUIElement" in text:
            found.append((path, text))
    return tuple(found)


def _docstrings(tree: ast.AST) -> "set[int]":
    """The ids of the string nodes that are docstrings or bare string statements."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def test_an_element_is_made_only_behind_the_gate() -> None:
    """Every ``AXUIElementCreate*`` call sits in a gated creator, after its gate.

    A creator anywhere else, an attribute call or a name looked up by string, fails
    here: it would send a request the grant read never saw.
    """
    attribute_sites: list[str] = []
    string_sites: list[str] = []
    for path, text in _ax_sources():
        if "AXUIElementCreate" not in text:
            continue
        tree = ast.parse(text)
        skip = _docstrings(tree)
        rel = path.relative_to(_PACKAGE).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and "AXUIElementCreate" in node.attr:
                attribute_sites.append(f"{rel}:{node.lineno}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "AXUIElementCreate" in node.value
                and id(node) not in skip
            ):
                string_sites.append(rel)
    assert sorted(set(string_sites)) == ["computer_use/macos_ffi_bind.py"], "the binding table"

    tree = ast.parse(_FFI_AX.read_text(encoding="utf-8"))
    gated: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        creates = [
            sub.lineno
            for sub in ast.walk(node)
            if isinstance(sub, ast.Attribute) and "AXUIElementCreate" in sub.attr
        ]
        if not creates:
            continue
        gates = [
            sub.lineno
            for sub in ast.walk(node)
            if isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Name)
            and sub.func.id == "_may_send"
        ]
        assert gates and min(gates) < min(creates), f"{node.name} creates before its gate"
        gated.append(node.name)
    assert set(gated) == _GATED_CREATORS
    assert len(attribute_sites) == len(_GATED_CREATORS)
    assert all(site.startswith("computer_use/macos_ffi_ax.py:") for site in attribute_sites)


def test_no_module_but_the_ffi_sends_an_element_request() -> None:
    """The ``AXUIElement*`` calls live in ``macos_ffi_ax`` and ``macos_ffi_batch``, which answer
    the ungranted element without a call; the binding table names them."""
    outside: list[str] = []
    for path, text in _ax_sources():
        if path in (_FFI_AX, _FFI_BATCH, _FFI_BIND):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute) and "AXUIElement" in node.attr:
                outside.append(f"{path.relative_to(_PACKAGE).as_posix()}:{node.lineno}")
    assert outside == []
