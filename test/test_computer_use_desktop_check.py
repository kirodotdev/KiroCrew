"""The built-in driver's desktop check: target choice, one tree, one measured capture.

``desktop_check.run`` goes through the backend seam only. The backend here is a
stub that answers ``list_apps`` and ``snapshot`` and fails the test on any other
call, so a check that clicked, typed, launched or moved anything would show.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from kiro_crew.computer_use import (
    capture_macos,
    check_record,
    desktop_check,
    floors,
    x11_capture,
)
from kiro_crew.computer_use.types import (
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_MINIMIZED,
    OMITTED_NO_CAPTURE_ROUTE,
    OMITTED_OBSCURED,
    AppRef,
    DriverResult,
    ElementRec,
    PolicyConfig,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.synthetic_credentials import github_classic

GEDIT = AppRef(name="gedit", pid=40, bundle_id="org.gnome.gedit", window_id=7, window_title="notes")
ELEMENTS = (
    ElementRec(index=0, role="frame"),
    ElementRec(index=1, role="push button", title="Save"),
)
JPEG = b"\xff\xd8 not really a jpeg"


@dataclass
class StubBackend:
    """Answers the reads the check makes; any other method fails the test."""

    apps: tuple[AppRef, ...] = (GEDIT,)
    listed_ok: bool = True
    listed_text: str = ""
    snapshot_result: "DriverResult | None" = None
    #: What ``snapshot`` answers for one window, by its window id; wins over the above.
    by_window: "dict[int, DriverResult]" = field(default_factory=dict)
    #: What ``verify_anchor`` answers for every app: ``None`` vouches for it.
    anchor_refusal: "str | None" = None
    calls: list[tuple[str, Any]] = field(default_factory=list)

    def verify_anchor(self, app: AppRef) -> "str | None":
        self.calls.append(("verify_anchor", app))
        return self.anchor_refusal

    def list_apps(self) -> DriverResult:
        self.calls.append(("list_apps", None))
        return DriverResult(ok=self.listed_ok, text=self.listed_text, apps=self.apps)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.calls.append(("snapshot", (app, req)))
        if app.window_id in self.by_window:
            return self.by_window[app.window_id]
        if self.snapshot_result is not None:
            return self.snapshot_result
        snap = Snapshot(
            app=app,
            elements=ELEMENTS,
            image_jpeg=JPEG,
            image_width=320,
            image_height=200,
        )
        return DriverResult(ok=True, snapshot=snap)

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"the desktop check called {name}, which it must never do")


def _snap(**kw: Any) -> DriverResult:
    args: dict[str, Any] = dict(app=GEDIT, elements=ELEMENTS)
    args.update(kw)
    return DriverResult(ok=True, snapshot=Snapshot(**args))


# ── target choice ──


def test_the_check_skips_kiro_crew_and_every_denied_app() -> None:
    own_app = AppRef(name="Kiro Crew", pid=10, window_id=1)
    own_tab = AppRef(name="firefox", pid=11, window_id=2, window_title="(3) Kiro Crew - Chat")
    renamed_tab = AppRef(name="chromium", pid=12, window_id=3, window_title="Jarvis")
    denied = AppRef(name="keepassxc", pid=13, window_id=4)
    no_window = AppRef(name="xterm", pid=14, window_id=0)
    cfg = PolicyConfig(extra_denied_apps=("keepassxc",), bot_name="Jarvis")
    apps = (own_app, own_tab, renamed_tab, denied, no_window, GEDIT)
    assert desktop_check.pick_target(apps, cfg) == GEDIT
    assert desktop_check.pick_target(apps[:-1], cfg) is None


def test_the_operators_allow_list_narrows_the_choice() -> None:
    calc = AppRef(name="gnome-calculator", pid=50, window_id=8)
    cfg = PolicyConfig(allowed_apps=("gnome-calculator",))
    assert desktop_check.pick_target((GEDIT, calc), cfg) == calc


def test_an_allowed_app_counts_only_when_the_driver_vouches_for_it() -> None:
    cfg = PolicyConfig(allowed_apps=("gedit",))
    refused = StubBackend(anchor_refusal="not the program the entry names")
    outcome = desktop_check.run(refused, cfg)  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(False, desktop_check.ERR_NO_TARGET)
    assert refused.calls == [("list_apps", None), ("verify_anchor", GEDIT)]
    vouched = StubBackend()
    assert desktop_check.run(vouched, cfg).passed  # type: ignore[arg-type]
    assert [name for name, _ in vouched.calls] == ["list_apps", "verify_anchor", "snapshot"]


def test_no_allow_list_asks_the_driver_nothing() -> None:
    backend = StubBackend(anchor_refusal="would refuse")
    assert desktop_check.run(backend, PolicyConfig()).passed  # type: ignore[arg-type]
    assert "verify_anchor" not in [name for name, _ in backend.calls]


def test_a_denied_app_is_never_read() -> None:
    backend = StubBackend(apps=(AppRef(name="kirocrew", pid=1, window_id=1), GEDIT))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome.passed
    read = [args[0] for name, args in backend.calls if name == "snapshot"]
    assert read == [GEDIT]


def test_no_permitted_window_fails_naming_it() -> None:
    backend = StubBackend(apps=(AppRef(name="Kiro Crew", pid=1, window_id=1),))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(False, desktop_check.ERR_NO_TARGET)
    assert [name for name, _ in backend.calls] == ["list_apps"]


# ── one tree, one measured capture ──


def test_a_tree_and_a_capture_pass_and_only_the_size_is_kept() -> None:
    backend = StubBackend()
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome.passed
    assert outcome.detail == "read 2 controls of 'org.gnome.gedit' and measured a 320x200 capture"
    assert [name for name, _ in backend.calls] == ["list_apps", "snapshot"]
    _app, req = backend.calls[1][1]
    assert req == desktop_check.CHECK_REQUEST
    assert req.want_image and req.image_max_px == MIN_SCREENSHOT_MAX_PX
    # The outcome holds a sentence and a flag: no image travels on.
    assert set(vars(outcome)) == {"passed", "detail"}


def test_no_capture_route_passes_on_the_tree_and_says_so() -> None:
    backend = StubBackend(snapshot_result=_snap(image_omitted=OMITTED_NO_CAPTURE_ROUTE))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome.passed
    assert "no capture route" in outcome.detail and "no capture was taken" in outcome.detail


@pytest.mark.parametrize(
    "elements",
    [
        ELEMENTS,
        (*ELEMENTS, ElementRec(index=2, role="password text", secure=True)),
    ],
    ids=["plain", "password-field"],
)
def test_a_session_with_no_capture_route_reads_the_tree_alone(
    elements: tuple[ElementRec, ...],
) -> None:
    # Wayland: no capture is asked for, so a window the capture floor would
    # withhold still passes on its tree.
    backend = StubBackend(snapshot_result=_snap(elements=elements))
    outcome = desktop_check.run(backend, PolicyConfig(), capture=False)  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        True, desktop_check.PASS_NO_CAPTURE_ROUTE.format(count=len(elements), app="org.gnome.gedit")
    )
    _app, req = backend.calls[1][1]
    assert req == desktop_check.TREE_REQUEST and not req.want_image


def test_the_apps_name_is_redacted_before_a_detail_repeats_it() -> None:
    token = github_classic()
    named = AppRef(name="gedit", pid=40, bundle_id=token, window_id=7)
    backend = StubBackend(apps=(named,))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome.passed
    assert token not in outcome.detail and "[REDACTED" in outcome.detail


@pytest.mark.parametrize(
    "code", [OMITTED_BLANK_FRAME, OMITTED_MINIMIZED, OMITTED_OBSCURED, OMITTED_CAPTURE_FAILED]
)
def test_a_capture_that_brought_no_image_fails_naming_why(code: str) -> None:
    backend = StubBackend(snapshot_result=_snap(image_omitted=code))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert not outcome.passed
    assert outcome.detail == desktop_check.ERR_NOT_CAPTURED.format(
        app="org.gnome.gedit", why=desktop_check.CAPTURE_REASONS[code]
    )


def test_a_blank_frame_fails_as_one_colour() -> None:
    backend = StubBackend(snapshot_result=_snap(image_omitted=OMITTED_BLANK_FRAME))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert "all one colour" in outcome.detail


def test_a_window_holding_a_password_field_is_never_counted_as_captured() -> None:
    # A driver that captured it anyway: the floor drops the image before it is measured.
    secure = (*ELEMENTS, ElementRec(index=2, role="password text", secure=True, value="hunter2"))
    backend = StubBackend(
        snapshot_result=_snap(elements=secure, image_jpeg=JPEG, image_width=320, image_height=200)
    )
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert not outcome.passed
    assert desktop_check.CAPTURE_REASONS[floors.WITHHELD_SECURE] in outcome.detail
    assert "hunter2" not in outcome.detail


def test_an_image_without_a_size_is_not_a_capture() -> None:
    backend = StubBackend(snapshot_result=_snap(image_jpeg=JPEG, image_width=0, image_height=200))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert not outcome.passed
    assert outcome.detail.endswith(desktop_check.REASON_UNSAID)


def test_an_empty_tree_fails() -> None:
    backend = StubBackend(snapshot_result=_snap(elements=()))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        False, desktop_check.ERR_EMPTY_TREE.format(app="org.gnome.gedit")
    )


def test_an_unreadable_tree_fails_with_the_drivers_reason_redacted_and_capped() -> None:
    token = github_classic()
    reason = f"the walk\nfailed  with {token} " + "x" * 400
    backend = StubBackend(snapshot_result=DriverResult(ok=False, text=reason))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert not outcome.passed
    prefix = desktop_check.ERR_NO_TREE.format(app="org.gnome.gedit", reason="")
    assert outcome.detail.startswith(prefix)
    said = outcome.detail[len(prefix) :]
    assert token not in outcome.detail and "\n" not in said
    assert said.startswith("the walk failed with [REDACTED")
    assert len(said) == desktop_check.MAX_REASON_CHARS
    # The cut reason says words are missing.
    assert said.endswith(check_record.CUT_MARK)


def test_a_failed_listing_fails_and_reads_nothing() -> None:
    backend = StubBackend(listed_ok=False, listed_text="")
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        False, desktop_check.ERR_NOT_LISTED.format(reason=desktop_check.REASON_UNSAID)
    )
    assert [name for name, _ in backend.calls] == ["list_apps"]


def test_a_snapshot_with_no_snapshot_is_an_unreadable_tree() -> None:
    backend = StubBackend(snapshot_result=DriverResult(ok=True, text="odd"))
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome.detail == desktop_check.ERR_NO_TREE.format(app="org.gnome.gedit", reason="odd")


# ── a window with no tree gives way to the next one ──

XEYES = AppRef(name="xeyes", pid=41, bundle_id="xeyes", window_id=3)
WINE = AppRef(name="winecfg.exe", pid=42, bundle_id="wine64", window_id=4)
NO_TREE = DriverResult(ok=False, text="xeyes publishes no accessibility tree for this window")


def _read(backend: StubBackend) -> list[AppRef]:
    return [args[0] for name, args in backend.calls if name == "snapshot"]


@pytest.mark.parametrize(
    "unreadable",
    [NO_TREE, DriverResult(ok=True, text="odd"), _snap(app=XEYES, elements=())],
    ids=["no-tree", "no-snapshot", "empty-tree"],
)
def test_a_window_whose_tree_does_not_read_gives_way_to_the_next(
    unreadable: DriverResult,
) -> None:
    # An app with no accessibility bridge (Tk, Java, Wine, xeyes) says nothing about
    # the desktop, so a readable window later in the listing decides the check.
    backend = StubBackend(apps=(XEYES, GEDIT), by_window={XEYES.window_id: unreadable})
    outcome = desktop_check.run(backend, PolicyConfig(), capture=False)  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        True, desktop_check.PASS_NO_CAPTURE_ROUTE.format(count=2, app="org.gnome.gedit")
    )
    assert _read(backend) == [XEYES, GEDIT]


def test_when_no_window_reads_the_first_failure_is_the_outcome() -> None:
    empty = _snap(app=WINE, elements=())
    backend = StubBackend(
        apps=(XEYES, WINE), by_window={XEYES.window_id: NO_TREE, WINE.window_id: empty}
    )
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        False, desktop_check.ERR_NO_TREE.format(app="xeyes", reason=_said(NO_TREE.text))
    )
    assert _read(backend) == [XEYES, WINE]


def _said(text: str) -> str:
    return " ".join(text.split())


def test_a_window_whose_tree_reads_decides_even_when_its_capture_fails() -> None:
    # The check measures the capture route on a window it could read; another window
    # passing would not show that route works.
    obscured = _snap(image_omitted=OMITTED_OBSCURED)
    calc = AppRef(name="gnome-calculator", pid=50, window_id=8)
    backend = StubBackend(apps=(GEDIT, calc), by_window={GEDIT.window_id: obscured})
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert outcome == desktop_check.CheckOutcome(
        False,
        desktop_check.ERR_NOT_CAPTURED.format(
            app="org.gnome.gedit", why=desktop_check.CAPTURE_REASONS[OMITTED_OBSCURED]
        ),
    )
    assert _read(backend) == [GEDIT]


def test_the_check_reads_at_most_its_cap_of_windows() -> None:
    many = tuple(
        AppRef(name=f"tk{n}", pid=60 + n, bundle_id="wish", window_id=20 + n)
        for n in range(desktop_check.MAX_CHECK_WINDOWS + 2)
    )
    cfg = PolicyConfig(allowed_apps=("wish",))
    backend = StubBackend(apps=(*many, GEDIT), snapshot_result=NO_TREE)
    outcome = desktop_check.run(backend, cfg)  # type: ignore[arg-type]
    assert not outcome.passed
    capped = list(many[: desktop_check.MAX_CHECK_WINDOWS])
    assert _read(backend) == capped
    # No window past the cap is asked about either.
    assert [args for name, args in backend.calls if name == "verify_anchor"] == capped
    # The windows past the cap were never read, so the outcome says they are there.
    more = desktop_check.NOTE_MORE_WINDOWS.format(count=desktop_check.MAX_CHECK_WINDOWS)
    assert outcome.detail.endswith(f". {more}.")


def test_a_check_that_read_every_listed_window_names_no_cap() -> None:
    few = tuple(
        AppRef(name=f"tk{n}", pid=60 + n, bundle_id="wish", window_id=20 + n)
        for n in range(desktop_check.MAX_CHECK_WINDOWS)
    )
    backend = StubBackend(apps=few, snapshot_result=NO_TREE)
    outcome = desktop_check.run(backend, PolicyConfig(allowed_apps=("wish",)))  # type: ignore[arg-type]
    assert not outcome.passed
    assert desktop_check.NOTE_MORE_WINDOWS.split(" {")[0] not in outcome.detail


def test_a_cut_listing_is_repeated_after_every_failure_and_fits_the_record() -> None:
    note = "Some windows may be missing: 2 app(s) could not be read in full."
    long = DriverResult(ok=False, text="the tree could not be read " + "x" * 400)
    backend = StubBackend(listed_text=note, snapshot_result=long)
    outcome = desktop_check.run(backend, PolicyConfig())  # type: ignore[arg-type]
    assert not outcome.passed
    assert outcome.detail.endswith(note)
    assert len(outcome.detail) <= check_record.MAX_DETAIL_CHARS
    assert check_record.CUT_MARK in outcome.detail


CUT_NOTE = (
    "Some windows may be missing: 3 app(s) could not be read in full. Close windows you "
    "do not need, then list again."
)
MORE_NOTE = desktop_check.NOTE_MORE_WINDOWS.format(count=desktop_check.MAX_CHECK_WINDOWS)


@pytest.mark.parametrize("notes", [[CUT_NOTE], [MORE_NOTE, CUT_NOTE]], ids=["one", "two"])
def test_a_noted_detail_of_any_length_keeps_every_note_whole_in_the_record(
    notes: list[str],
) -> None:
    tail = ". ".join(note.rstrip(".") for note in notes)
    edge = check_record.MAX_DETAIL_CHARS - len(tail)
    for size in range(edge - 8, edge + 8):
        noted = desktop_check._noted("d" * size, notes)
        assert len(noted) <= check_record.MAX_DETAIL_CHARS, size
        assert noted.endswith(f"{tail}."), size
        # The record keeps it as it is, so its cut never lands inside a note.
        stored = check_record.shortened(" ".join(noted.split()), check_record.MAX_DETAIL_CHARS)
        assert stored == noted, size


def test_a_noted_detail_that_ends_its_own_sentence_gets_one_full_stop() -> None:
    assert desktop_check._noted("the tree could not be read: it said so.", [CUT_NOTE]) == (
        f"the tree could not be read: it said so. {CUT_NOTE}"
    )


def test_a_cut_listing_with_a_readable_window_still_passes() -> None:
    backend = StubBackend(listed_text="Some windows may be missing.")
    assert desktop_check.run(backend, PolicyConfig(), capture=False).passed  # type: ignore[arg-type]


def test_every_capture_reason_is_one_short_sentence() -> None:
    for reason in desktop_check.CAPTURE_REASONS.values():
        assert reason and reason == reason.strip() and not reason.endswith(".")


def test_the_reasons_are_the_codes_the_linux_and_macos_captures_stamp_and_the_floors() -> None:
    """The check runs on the built-in Linux and macOS drivers, so it names each code
    their captures can stamp and each floor that withholds an image, and no code
    only the Windows capture stamps."""
    stamped = {
        value
        for module in (x11_capture, capture_macos, capture_macos.other_space_macos)
        for name, value in vars(module).items()
        if name.startswith("OMITTED_")
    }
    withheld = {value for name, value in vars(floors).items() if name.startswith("WITHHELD_")}
    assert stamped and withheld
    assert set(desktop_check.CAPTURE_REASONS) == stamped | withheld
