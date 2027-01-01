"""The built-in macOS driver's desktop check: what it is keyed by, what it measures, its bound.

The owner's Run check on macOS runs ``desktop_check.run`` with
``capture_macos.measure_snapshot_image`` as its capture, and setup records the
outcome per install (``desktop_session.macos_check_identity``). The capture is the
direct one that, on macOS 15 and later, makes macOS ask whether the responsible app
may capture the screen, so the check is bounded by ``MACOS_CHECK_TIMEOUT_SECS``.
Runs on every platform: the backend is a stub, the capture is injected, and no
framework loads.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest_resets_computer_use import _fresh_computer_use_process_state

from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import (
    capture_identity,
    capture_macos,
    check_record,
    desktop_check,
    desktop_session,
    enable_state,
    floors,
    live_source,
    macos_driver,
    macos_ffi,
    permissions,
    session_macos,
    setup,
)
from kiro_crew.computer_use.blank_frame import BlankFrame
from kiro_crew.computer_use.capture_identity import WindowIdentity
from kiro_crew.computer_use.types import (
    IMAGE_OMITTED_NOTES,
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_NO_GRANT,
    OMITTED_WINDOW_CHANGED,
    PLATFORM_MACOS,
    AppRef,
    DriverResult,
    ElementRec,
    PolicyConfig,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.links import make_dir_link

#: Bounds every wait on the worker thread, so no test can block forever.
JOIN_SECS = 10.0
TEXTEDIT = AppRef(name="TextEdit", pid=40, bundle_id="com.apple.TextEdit", window_id=7)
ELEMENTS = (ElementRec(index=0, role="AXWindow"), ElementRec(index=1, role="AXButton"))
JPEG = b"\xff\xd8 measured"
#: The window as it reads before and after a steady capture, and once it has moved.
STEADY = WindowIdentity(pid=TEXTEDIT.pid, layer=0, bounds=(0.0, 0.0, 320.0, 200.0))
MOVED = replace(STEADY, bounds=(40.0, 0.0, 320.0, 200.0))
IDENTITY = (("host", "desktop_app"), ("python", "/Applications/Copy.app/python3"), ("macos", "26"))
#: The session read before a test's fixture replaces it.
_REAL_DETECT_MACOS = desktop_session.detect_macos
(HOLDER_PID,) = unallocatable_pids(1)
TERMINAL_BUNDLE = "/System/Applications/Utilities/Terminal.app"
ITERM_BUNDLE = "/Applications/iTerm.app"


def _snap(app: AppRef = TEXTEDIT, **kw: Any) -> Snapshot:
    kw.setdefault("elements", ELEMENTS)
    return Snapshot(app=app, **kw)


# ── the identity a pass is recorded for ──


@pytest.fixture(autouse=True)
def _the_title_of_the_window_passes(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases are about the capture; ``test_computer_use_other_space_macos.py`` has the title."""
    elsewhere = capture_macos.other_space_macos
    _floor_monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)


class TestTheCheckIsKeyedByTheInstall:
    @pytest.mark.parametrize(("flag", "host"), [("1", "desktop_app"), ("", "process")])
    def test_names_the_host_the_interpreter_and_the_macos_major(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str, host: str
    ) -> None:
        # The interpreter is reached through a linked directory: a junction on
        # Windows, which needs no privilege, so the case runs on every runner.
        real_dir = tmp_path / "install" / "bin"
        real_dir.mkdir(parents=True)
        real = real_dir / "python3"
        real.write_text("")
        linked_dir = tmp_path / "linked-bin"
        make_dir_link(linked_dir, real_dir)
        through_link = linked_dir / "python3"
        assert str(through_link) != str(real.resolve())
        monkeypatch.setenv("KIROCREW_DESKTOP_GATEWAY", flag)
        monkeypatch.setattr(desktop_session.sys, "executable", str(through_link))
        monkeypatch.setattr(desktop_session.platform_mod, "mac_ver", lambda: ("26.7.3", "", ""))
        asked: list[int] = []
        monkeypatch.setattr(
            permissions,
            "holder_identity",
            lambda pid: asked.append(pid) or (permissions.HOLDER_APP, ITERM_BUNDLE),
        )
        assert desktop_session.macos_check_identity() == (
            ("host", host),
            ("python", str(real.resolve())),
            ("macos", "26"),
            ("holder", permissions.HOLDER_APP),
            ("holder_path", ITERM_BUNDLE),
        )
        # The holder is this process's: the gateway's, where setup runs.
        assert asked == [os.getpid()]

    def test_a_supported_session_carries_it_and_a_refused_one_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(session_macos.os, "getuid", lambda: 501, raising=False)
        monkeypatch.setattr(session_macos, "window_server_session", lambda: True)
        monkeypatch.setattr(desktop_session, "macos_check_identity", lambda: IDENTITY)
        assert desktop_session.detect_macos(console_uid=501).check_identity == IDENTITY
        assert desktop_session.detect_macos(console_uid=0).check_identity == ()


# ── the measure-only capture ──


class TestTheCaptureIsMeasuredAndNeverKept:
    @pytest.fixture
    def captured(self, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []

        def capture(window_id: int, *, max_px: int, quality: float) -> tuple[bytes, int, int]:
            calls.append({"window_id": window_id, "max_px": max_px})
            return JPEG, 320, 200

        def never_spooled(raw: bytes) -> str:
            raise AssertionError("the desktop check spooled its frame")

        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", capture)
        monkeypatch.setattr(macos_ffi, "window_identity", lambda window_id: STEADY)
        monkeypatch.setattr(capture_macos, "persist_jpeg", never_spooled)
        return calls

    def test_a_frame_is_kept_in_memory_only(self, captured: list[dict[str, Any]]) -> None:
        snap = capture_macos.measure_snapshot_image(_snap())
        assert (snap.image_jpeg, snap.image_width, snap.image_height) == (JPEG, 320, 200)
        assert snap.image_path == "" and snap.image_omitted == ""
        # At the smallest encode size: only its size is read.
        assert captured == [{"window_id": 7, "max_px": MIN_SCREENSHOT_MAX_PX}]

    @pytest.mark.parametrize("answer", [False, OSError("no framework")])
    def test_without_the_grant_only_the_owners_check_captures(
        self, captured: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, answer: Any
    ) -> None:
        """A capture without it makes macOS ask, which only the person's own click may do."""

        def preflight() -> bool:
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", preflight)
        kept = capture_macos.capture_snapshot_image(_snap())
        live = capture_macos.capture_window_frame(_snap(), max_px=800, quality=60)
        assert captured == [], "no capture, so no question"
        assert (kept.image_omitted, live.image_omitted) == (OMITTED_NO_GRANT, OMITTED_NO_GRANT)
        assert "at most once" in IMAGE_OMITTED_NOTES[OMITTED_NO_GRANT]
        # The live view names the permission, not a window that is gone, before a picture too.
        assert macos_driver.MacOSBackend().may_capture() is False
        assert floors.live_hold_reason(live) == live_source.REASON_NO_SCREEN_RECORDING
        assert live_source.REASON_NO_SCREEN_RECORDING in live_source.PAUSE_REASONS
        assert capture_macos.measure_snapshot_image(_snap()).image_jpeg == JPEG

    @pytest.mark.parametrize(
        "snap",
        [
            pytest.param(_snap(has_secure=True), id="secure"),
            pytest.param(_snap(truncated=True), id="incomplete"),
            pytest.param(_snap(app=replace(TEXTEDIT, window_id=0)), id="no-window"),
        ],
    )
    def test_a_window_the_floor_withholds_is_never_captured(
        self, captured: list[dict[str, Any]], snap: Snapshot
    ) -> None:
        assert capture_macos.measure_snapshot_image(snap) == snap
        assert captured == []

    def test_a_capture_with_no_bytes_says_so(
        self, captured: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def closed(window_id: int, *, max_px: int, quality: float) -> tuple[bytes, int, int]:
            raise OSError("the window closed")

        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", closed)
        snap = capture_macos.measure_snapshot_image(_snap())
        assert snap.image_omitted == OMITTED_CAPTURE_FAILED and snap.image_jpeg == b""

    def test_a_blank_frame_fails_the_check_and_says_so(
        self, captured: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def blank(window_id: int, *, max_px: int, quality: float) -> tuple[bytes, int, int]:
            raise BlankFrame("one colour")

        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", blank)
        snap = capture_macos.measure_snapshot_image(_snap())
        assert snap.image_omitted == OMITTED_BLANK_FRAME and snap.image_jpeg == b""
        outcome = desktop_check.run(
            StubBackend(), PolicyConfig(), measure=capture_macos.measure_snapshot_image  # type: ignore[arg-type]
        )
        assert not outcome.passed
        assert desktop_check.CAPTURE_REASONS[OMITTED_BLANK_FRAME] in outcome.detail

    def test_a_window_that_changes_across_the_capture_fails_the_check_and_says_so(
        self, captured: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = iter([STEADY, MOVED, STEADY, MOVED])
        monkeypatch.setattr(macos_ffi, "window_identity", lambda window_id: next(reads))
        snap = capture_macos.measure_snapshot_image(_snap())
        assert snap.image_omitted == OMITTED_WINDOW_CHANGED and snap.image_jpeg == b""
        # Both tries captured, and neither frame was kept.
        assert len(captured) == capture_identity.CAPTURE_ATTEMPTS
        reads = iter([STEADY, MOVED, STEADY, MOVED])
        outcome = desktop_check.run(
            StubBackend(), PolicyConfig(), measure=capture_macos.measure_snapshot_image  # type: ignore[arg-type]
        )
        assert not outcome.passed
        assert desktop_check.CAPTURE_REASONS[OMITTED_WINDOW_CHANGED] in outcome.detail


# ── the check with a capture of its own ──


@dataclass
class StubBackend:
    """Answers the two reads the check makes; any other call fails the test."""

    apps: tuple[AppRef, ...] = (TEXTEDIT,)
    snap: Snapshot = field(default_factory=_snap)
    requests: list[SnapshotRequest] = field(default_factory=list)

    def list_apps(self) -> DriverResult:
        return DriverResult(ok=True, apps=self.apps)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.requests.append(req)
        return DriverResult(ok=True, snapshot=replace(self.snap, app=app))

    def verify_anchor(self, app: AppRef) -> "str | None":
        return None

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"the desktop check called {name}, which it must never do")


class TestTheCheckMeasuresThroughItsOwnCapture:
    def test_asks_the_driver_for_the_tree_alone_and_measures_the_hardened_snapshot(
        self,
    ) -> None:
        backend = StubBackend()
        seen: list[Snapshot] = []

        def measure(snap: Snapshot) -> Snapshot:
            seen.append(snap)
            return replace(snap, image_jpeg=JPEG, image_width=320, image_height=200)

        outcome = desktop_check.run(backend, PolicyConfig(), measure=measure)  # type: ignore[arg-type]
        assert outcome.passed
        assert outcome.detail == desktop_check.PASS_CAPTURED.format(
            count=2, app="com.apple.TextEdit", width=320, height=200
        )
        assert [req.want_image for req in backend.requests] == [False]
        assert len(seen) == 1 and seen[0].app == TEXTEDIT

    def test_the_floors_run_before_the_capture(self) -> None:
        secret = ElementRec(index=1, role="AXSecureTextField", secure=True, value="hunter2")
        backend = StubBackend(snap=_snap(elements=(ELEMENTS[0], secret)))
        seen: list[Snapshot] = []

        def measure(snap: Snapshot) -> Snapshot:
            seen.append(snap)
            return capture_macos.measure_snapshot_image(snap)

        outcome = desktop_check.run(backend, PolicyConfig(), measure=measure)  # type: ignore[arg-type]
        assert not outcome.passed
        assert desktop_check.CAPTURE_REASONS[floors.WITHHELD_SECURE] in outcome.detail
        assert seen[0].has_secure and seen[0].elements[1].value == ""

    def test_a_capture_that_raises_is_a_failed_capture(self) -> None:
        def measure(snap: Snapshot) -> Snapshot:
            raise RuntimeError("boom")

        outcome = desktop_check.run(StubBackend(), PolicyConfig(), measure=measure)  # type: ignore[arg-type]
        assert not outcome.passed
        assert desktop_check.CAPTURE_REASONS[OMITTED_CAPTURE_FAILED] in outcome.detail

    def test_without_a_capture_route_nothing_is_measured(self) -> None:
        measured: list[Snapshot] = []

        def measure(snap: Snapshot) -> Snapshot:
            measured.append(snap)
            return snap

        outcome = desktop_check.run(
            StubBackend(), PolicyConfig(), capture=False, measure=measure  # type: ignore[arg-type]
        )
        assert outcome.passed and "no capture was taken" in outcome.detail
        assert measured == []


# ── Run check, through run_setup_action ──


@dataclass
class Mac:
    home: Path
    backend: StubBackend
    session: desktop_session.SessionInfo
    measured: list[Snapshot]

    def record(self) -> "check_record.CheckEntry | None":
        root = check_record.leaf_dir(self.home)
        return check_record.lookup(root, self.session.check_identity, "0.16.0")


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mac:
    """A Mac on the built-in driver, Computer Use on, with a stub backend and capture."""
    home = tmp_path / "home"
    home.mkdir()
    session = desktop_session.SessionInfo(
        kind=desktop_session.KIND_AQUA,
        detail="macOS desktop session",
        supported=True,
        check_identity=IDENTITY,
    )
    made = Mac(home=home, backend=StubBackend(), session=session, measured=[])

    def measure(snap: Snapshot) -> Snapshot:
        made.measured.append(snap)
        return replace(snap, image_jpeg=JPEG, image_width=320, image_height=200)

    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_MACOS)
    monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True})
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    monkeypatch.setattr(enable_state, "load_policy_config", lambda state=None: PolicyConfig())
    monkeypatch.setattr(desktop_session, "detect_macos", lambda: made.session)
    monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: made.backend)
    monkeypatch.setattr(capture_macos, "measure_snapshot_image", measure)
    monkeypatch.setattr(setup, "_product_version", lambda: "0.16.0")
    monkeypatch.setattr(setup, "_macos_check", None)
    return made


def _steps(doc: dict[str, Any]) -> dict[str, str]:
    return {step["id"]: step["status"] for step in doc["steps"]}


def _join_worker() -> None:
    """Wait until the last check a click started has recorded its outcome."""
    check = setup._macos_check
    assert check is not None
    assert check.finished.wait(JOIN_SECS)


def test_run_check_records_a_pass_for_this_install_and_makes_setup_ready(mac: Mac) -> None:
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED
    assert mac.measured == []
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["state"] == setup.READY
    assert _steps(doc) == {"verify": setup.STEP_DONE, "ready": setup.STEP_DONE}
    assert len(mac.measured) == 1
    found = mac.record()
    assert found is not None and found.passed and "measured a 320x200 capture" in found.detail
    # Another install (a terminal-started gateway, another app copy) checks again.
    mac.session = replace(mac.session, check_identity=(("host", "process"), *IDENTITY[1:]))
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED


def test_a_failed_check_fails_verify_naming_the_problem(mac: Mac) -> None:
    mac.backend.apps = ()
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["state"] == setup.ERROR
    assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
    assert doc["problem"]["message"] == desktop_check.ERR_NO_TARGET


def test_a_session_with_no_desktop_runs_no_check(mac: Mac) -> None:
    mac.session = replace(mac.session, supported=False, check_identity=())
    setup.run_setup_action("verify", mac.home)
    assert mac.backend.requests == [] and mac.measured == []
    assert setup._macos_check is None


def test_a_mac_session_naming_no_install_waits_on_run_check(mac: Mac) -> None:
    # A supported macOS session always names its install. Were it to name none, no
    # check runs or is found, and setup waits on Run check: the Linux rule for a
    # desktop no record can name, with its compositor sentence, is not a Mac's.
    mac.session = replace(mac.session, check_identity=())
    doc = setup.run_setup_action("verify", mac.home)
    assert mac.backend.requests == [] and mac.measured == []
    assert doc["state"] == setup.NOT_CONFIGURED
    assert doc["problem"] is None
    assert _steps(doc) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}


# ── a pass holds only for the app macOS holds responsible ──


@dataclass
class Held:
    """The responsibility record a fake libproc serves for this process.

    ``pid`` is None while libproc has no record to give, which ``responsible_pid``
    answers with its ``-1``.
    """

    pid: int | None = None
    image: str = ""

    def under(self, bundle: str) -> None:
        """An app holds this process's grants: its main executable is the holder."""
        name = Path(bundle).stem
        self.pid, self.image = HOLDER_PID, f"{bundle}/Contents/MacOS/{name}"

    def as_self(self) -> None:
        """macOS holds this process itself responsible (a service, an orphan)."""
        self.pid, self.image = os.getpid(), ""

    def unnamed(self) -> None:
        """macOS has no record to give."""
        self.pid, self.image = None, ""


@pytest.fixture
def held(mac: Mac, monkeypatch: pytest.MonkeyPatch) -> Held:
    """``mac``, with the session read for real: its identity names the holder *held* serves."""
    record = Held()
    me = os.getpid()
    monkeypatch.setattr(desktop_session, "detect_macos", _REAL_DETECT_MACOS)
    monkeypatch.setattr(session_macos, "refusal_cause", lambda console_uid=None: None)
    monkeypatch.setenv("KIROCREW_DESKTOP_GATEWAY", "")
    monkeypatch.setattr(desktop_session.platform_mod, "mac_ver", lambda: ("26.7.3", "", ""))
    monkeypatch.setattr(permissions.platform_compat, "IS_MACOS", True, raising=False)
    monkeypatch.setattr(
        macos_ffi,
        "responsible_pid",
        lambda pid: record.pid if pid == me and record.pid is not None else -1,
    )
    monkeypatch.setattr(
        macos_ffi,
        "executable_path",
        lambda pid: record.image if record.pid is not None and pid == record.pid else "",
    )
    return record


def _passed_under(mac: Mac, held: Held, bundle: str) -> None:
    held.under(bundle)
    assert setup.run_setup_action("verify", mac.home)["state"] == setup.READY


def test_a_pass_under_one_terminal_is_no_pass_under_another(mac: Mac, held: Held) -> None:
    _passed_under(mac, held, TERMINAL_BUNDLE)
    # The same install, started from iTerm: iTerm holds no grant this check proved.
    held.under(ITERM_BUNDLE)
    doc = setup.get_setup_status(mac.home)
    assert doc["state"] == setup.NOT_CONFIGURED
    assert _steps(doc) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}


def test_a_pass_holds_under_the_holder_that_earned_it(mac: Mac, held: Held) -> None:
    _passed_under(mac, held, TERMINAL_BUNDLE)
    assert setup.get_setup_status(mac.home)["state"] == setup.READY
    (entry,) = check_record.read_entries(check_record.leaf_dir(mac.home))
    assert dict(entry.identity)["holder"] == permissions.HOLDER_APP
    assert dict(entry.identity)["holder_path"] == TERMINAL_BUNDLE


def test_a_service_macos_holds_responsible_for_itself_checks_again(mac: Mac, held: Held) -> None:
    _passed_under(mac, held, TERMINAL_BUNDLE)
    held.as_self()
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED


def test_a_holder_macos_does_not_name_never_counts_a_named_holders_pass(
    mac: Mac, held: Held
) -> None:
    _passed_under(mac, held, TERMINAL_BUNDLE)
    held.unnamed()
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED
    # A pass recorded while macOS named no holder counts only while it still names none.
    assert setup.run_setup_action("verify", mac.home)["state"] == setup.READY
    holders = {
        (dict(e.identity)["holder"], dict(e.identity)["holder_path"])
        for e in check_record.read_entries(check_record.leaf_dir(mac.home))
    }
    assert (permissions.KIND_UNKNOWN, "") in holders
    held.under(ITERM_BUNDLE)
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED


def test_a_pass_recorded_before_the_holder_was_keyed_never_counts(mac: Mac, held: Held) -> None:
    held.under(TERMINAL_BUNDLE)
    now = dict(desktop_session.macos_check_identity())
    earlier = tuple((name, now[name]) for name in ("host", "python", "macos"))
    root = check_record.leaf_dir(mac.home)
    check_record.record(root, earlier, "0.16.0", passed=True, detail="an earlier pass", at=1.0)
    assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED


def test_a_check_that_does_not_answer_is_recorded_as_timed_out_and_a_late_answer_wins(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def waits_for_macos(snap: Snapshot) -> Snapshot:
        # The capture waits while macOS shows its question.
        assert release.wait(JOIN_SECS)
        return replace(snap, image_jpeg=JPEG, image_width=320, image_height=200)

    monkeypatch.setattr(capture_macos, "measure_snapshot_image", waits_for_macos)
    # The bound passes while the capture still waits.
    monkeypatch.setattr(setup, "_wait_for_check", lambda finished, secs: False)
    try:
        doc = setup.run_setup_action("verify", mac.home)
        # The card leaves Validating and says why, as a check still waiting on macOS,
        # never as a failed one: the grants may be on, and only macOS's question is left.
        assert doc["state"] == setup.ERROR
        assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_WAITING
        assert doc["problem"]["message"] == setup.ERR_MACOS_CHECK_TIMED_OUT.format(
            secs=setup.MACOS_CHECK_TIMEOUT_SECS
        )
        assert _steps(doc) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}
        # A status read finds the same in the record, with no worker to ask.
        found = mac.record()
        assert found is not None and found.waiting and not found.passed
        assert setup.get_setup_status(mac.home)["problem"]["code"] == setup.PROBLEM_VERIFY_WAITING
        # A second click while the first capture still waits starts no second check.
        first = setup._macos_check
        again = setup.run_setup_action("verify", mac.home)
        assert setup._macos_check is first
        assert again["problem"]["code"] == setup.PROBLEM_VERIFY_WAITING
        assert again["problem"]["message"] == setup.ERR_MACOS_CHECK_STILL_WAITING
    finally:
        release.set()
    _join_worker()
    # The answer that came late is what the record keeps.
    found = mac.record()
    assert found is not None and found.passed and not found.waiting
    assert setup.get_setup_status(mac.home)["state"] == setup.READY


@pytest.mark.parametrize("asked_again", [False, True])
def test_a_reset_while_the_check_still_waits_is_not_undone_by_its_late_answer(
    mac: Mac, monkeypatch: pytest.MonkeyPatch, asked_again: bool
) -> None:
    release = threading.Event()

    def waits_for_macos(snap: Snapshot) -> Snapshot:
        assert release.wait(JOIN_SECS)
        return replace(snap, image_jpeg=JPEG, image_width=320, image_height=200)

    monkeypatch.setattr(capture_macos, "measure_snapshot_image", waits_for_macos)
    monkeypatch.setattr(setup, "_wait_for_check", lambda finished, secs: False)
    try:
        setup.run_setup_action("verify", mac.home)
        assert mac.record() is not None
        setup.run_setup_action("reset", mac.home)
        assert mac.record() is None
        if asked_again:
            # Run check after the reset asks for this answer again.
            setup.run_setup_action("verify", mac.home)
    finally:
        release.set()
    _join_worker()
    found = mac.record()
    if asked_again:
        assert found is not None and found.passed
    else:
        assert found is None
        assert setup.get_setup_status(mac.home)["state"] == setup.NOT_CONFIGURED


def test_a_check_that_ends_in_time_is_never_read_as_waiting(mac: Mac) -> None:
    mac.backend.apps = ()
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
    found = mac.record()
    assert found is not None and not found.waiting


def test_the_record_keeps_a_waiting_outcome_and_reads_an_entry_without_one_as_ended(
    tmp_path: Path,
) -> None:
    check_record.record(
        tmp_path, IDENTITY, "0.16.0", passed=False, detail="waits", at=1.0, waiting=True
    )
    found = check_record.lookup(tmp_path, IDENTITY, "0.16.0")
    assert found is not None and found.waiting and not found.passed
    # Every other outcome is written as before, with no waiting key.
    check_record.record(tmp_path, IDENTITY, "0.16.0", passed=True, detail="ok", at=2.0)
    stored = json.loads(check_record.record_path(tmp_path).read_text(encoding="utf-8"))
    assert "waiting" not in stored["entries"][-1]
    found = check_record.lookup(tmp_path, IDENTITY, "0.16.0")
    assert found is not None and not found.waiting
    # A waiting value that is not a boolean was not written here: the entry reads as none.
    stored["entries"][-1]["waiting"] = "yes"
    check_record.record_path(tmp_path).write_text(json.dumps(stored), encoding="utf-8")
    assert check_record.lookup(tmp_path, IDENTITY, "0.16.0") is None


def test_a_click_after_the_late_answer_never_reads_it_as_still_waiting(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    recorded = threading.Event()
    linger = threading.Event()
    measured: list[Snapshot] = []

    def waits_for_macos(snap: Snapshot) -> Snapshot:
        measured.append(snap)
        assert release.wait(JOIN_SECS)
        return replace(snap, image_jpeg=JPEG, image_width=320, image_height=200)

    workers: list[threading.Thread] = []

    class Lingering(threading.Thread):
        """A worker whose thread outlives its record: the gap the next click can land in."""

        def run(self) -> None:
            workers.append(self)
            super().run()
            recorded.set()
            linger.wait(JOIN_SECS)

    bounds: list[float] = []

    def first_bound_passes(finished: threading.Event, secs: float) -> bool:
        # The first click's bound passes while the capture waits; a later one waits.
        bounds.append(secs)
        return False if len(bounds) == 1 else finished.wait(JOIN_SECS)

    monkeypatch.setattr(capture_macos, "measure_snapshot_image", waits_for_macos)
    monkeypatch.setattr(setup, "_wait_for_check", first_bound_passes)
    monkeypatch.setattr(
        setup,
        "threading",
        SimpleNamespace(Thread=Lingering, Lock=threading.Lock, Event=threading.Event),
    )
    try:
        setup.run_setup_action("verify", mac.home)
        release.set()
        assert recorded.wait(JOIN_SECS)
        found = mac.record()
        assert found is not None and found.passed
        # The first worker recorded its pass and is done, though its thread lives on.
        doc = setup.run_setup_action("verify", mac.home)
        assert doc["problem"] is None
        assert doc["state"] == setup.READY
        assert len(measured) == 2
    finally:
        release.set()
        linger.set()
        for worker in workers:
            worker.join(JOIN_SECS)
    assert not any(worker.is_alive() for worker in workers)


def test_the_action_waits_for_the_check_no_longer_than_its_bound() -> None:
    class Finished:
        bound: "float | None" = None

        def wait(self, secs: "float | None" = None) -> bool:
            self.bound = secs
            return False

    finished = Finished()
    assert setup._wait_for_check(finished, setup.MACOS_CHECK_TIMEOUT_SECS) is False  # type: ignore[arg-type]
    assert finished.bound == setup.MACOS_CHECK_TIMEOUT_SECS
    # The bound sits under the handler's own verify deadline.
    from kiro_crew.dashboard.handlers import computer_use_setup as handler

    assert setup.MACOS_CHECK_TIMEOUT_SECS < handler.ACTION_TIMEOUT_SECS["verify"]


def test_an_answer_that_lands_as_the_wait_ends_is_never_overwritten(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wait_ends_as_it_lands(finished: threading.Event, secs: float) -> bool:
        # The bound passes just as the worker records: the wait says no answer,
        # and the answer is already there.
        assert finished.wait(JOIN_SECS)
        return False

    monkeypatch.setattr(setup, "_wait_for_check", wait_ends_as_it_lands)
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["state"] == setup.READY
    found = mac.record()
    assert found is not None and found.passed
    _join_worker()


def test_a_check_one_test_left_waiting_never_answers_the_next_tests_run_check(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An earlier test's click left a check that still waits on macOS.
    left = setup._MacosCheck(
        finished=threading.Event(), settle=threading.Lock(), dropped=threading.Event()
    )
    monkeypatch.setattr(setup, "_macos_check", left)
    guard = _fresh_computer_use_process_state()
    next(guard)
    # The next test's Run check runs a check of its own and passes.
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["problem"] is None
    assert doc["state"] == setup.READY
    _join_worker()
    # A check this test leaves waiting is gone once it ends, too.
    monkeypatch.setattr(setup, "_macos_check", left)
    for _ in guard:
        pass
    assert setup._macos_check is None


def test_a_check_that_cannot_be_recorded_is_an_action_failure(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(check_record, "atomic_write", full)
    doc = setup.run_setup_action("verify", mac.home)
    assert doc["problem"]["code"] == setup.PROBLEM_ACTION_FAILED
    _join_worker()
