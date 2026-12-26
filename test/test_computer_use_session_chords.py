"""On Windows, ``press_key`` refuses the chords that act on the user's whole desktop.

A Windows key press reaches the shell whichever window holds focus, so ``win+d``
pressed "in" a background app hides the user's windows instead of acting in that app.
``policy.check_session_chord`` refuses a closed set of such chords before any input,
on every Windows driver, naming the effect; ``service.press_key`` asks it first. Each
chord is matched as ``keymap.parse_spec`` returns it, so an alias spelling is the same
chord. Every other chord, and every chord on macOS and Linux, is unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable, _get_state
from named_cases_helpers import named_cases
from test_computer_use_focus_take_audit import _search_index

from kiro_crew.computer_use import keymap, policy
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    TOOL_PRESS_KEY,
    ComputerUseError,
    KeyParseError,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend

_ROOT = Path(__file__).resolve().parents[1]

#: The RFC's table, row by row, as written there.
_RFC_ROWS = {
    "hide or show every window on the user's desktop": (
        "win+d",
        "win+m",
        "win+shift+m",
        "win+comma",
        "win+home",
    ),
    "switch the user's front app": (
        "alt+tab",
        "alt+shift+tab",
        "alt+esc",
        "alt+shift+esc",
        "ctrl+alt+tab",
        "win+tab",
        "win+t",
        "win+b",
    )
    + tuple(f"win+{digit}" for digit in "0123456789")
    + tuple(f"win+ctrl+{digit}" for digit in "0123456789"),
    "switch, add or close a virtual desktop": (
        "win+ctrl+left",
        "win+ctrl+right",
        "win+ctrl+d",
        "win+ctrl+f4",
    ),
    "start a taskbar app": tuple(f"win+shift+{digit}" for digit in "0123456789")
    + tuple(f"win+ctrl+shift+{digit}" for digit in "0123456789"),
    "open a system surface over the user's app": (
        "ctrl+esc",
        "ctrl+shift+esc",
        "win+e",
        "win+r",
        "win+s",
        "win+q",
        "win+x",
        "win+i",
        "win+a",
        "win+n",
        "win+v",
        "win+g",
        "win+h",
        "win+k",
        "win+p",
        "win+u",
        "win+c",
        "win+shift+s",
        "win+space",
        "win+period",
        "win+ctrl+enter",
        "win+alt+d",
    )
    + tuple(f"win+alt+{digit}" for digit in "0123456789"),
    "lock the session": ("win+l",),
}
_EVERY_CHORD = [(spec, effect) for effect, specs in _RFC_ROWS.items() for spec in specs]


def _refusal(spec: str, platform: str = PLATFORM_WINDOWS) -> "str | None":
    return policy.check_session_chord(spec, platform, FAKE_FILES_APP)


class TestTheClosedSet:
    @pytest.mark.parametrize(("spec", "effect"), _EVERY_CHORD)
    def test_every_row_refuses_on_windows_and_names_its_effect(self, spec, effect) -> None:
        refusal = _refusal(spec)
        assert refusal is not None
        assert f"would {effect}," in refusal
        assert spec in refusal and (FAKE_FILES_APP.bundle_id or FAKE_FILES_APP.name) in refusal
        assert "nothing was sent" in refusal

    def test_the_table_is_exactly_the_rfc_rows(self) -> None:
        assert {effect: specs for effect, specs in policy.SESSION_CHORDS} == _RFC_ROWS

    @pytest.mark.parametrize(
        ("alias", "row"),
        [
            ("option+tab", "alt+tab"),
            ("opt+shift+tab", "alt+shift+tab"),
            ("cmd+esc", "ctrl+esc"),
            ("control+shift+escape", "ctrl+shift+esc"),
            ("ctrl+win+arrowleft", "win+ctrl+left"),
            ("win+M", "win+shift+m"),
            ("win+,", "win+comma"),
            ("WIN+d", "win+d"),
            ("win+.", "win+period"),
            ("shift+alt+escape", "alt+shift+esc"),
        ],
    )
    def test_an_alias_spelling_is_its_rows_chord(self, alias, row) -> None:
        assert keymap.parse_spec(alias) == keymap.parse_spec(row)
        assert _refusal(alias) is not None

    @pytest.mark.parametrize(
        ("spelling", "row"),
        [("win+L", "win+l"), ("win+D", "win+d"), ("Win+E", "win+e"), ("win+ctrl+D", "win+ctrl+d")],
    )
    def test_an_uppercase_letter_is_also_read_as_its_rows_chord(self, spelling, row) -> None:
        # The grammar reads the capital as shift (win+L is win+shift+l), but the caller
        # named the row's chord, so a refusing table folds the case.
        assert keymap.parse_spec(spelling) != keymap.parse_spec(row)
        assert _refusal(spelling) == _refusal(row).replace(row, spelling)

    _OTHER_CHORDS = named_cases(
        "test_every_other_chord_keeps_its_route",
        "spec",
        [
            "win+up",
            "win+shift+left",
            "win+shift+d",
            "win+ctrl+shift+d",
            "ctrl+c",
            "ctrl+tab",
            "alt+f4",
            "tab",
            "escape",
            "d",
        ],
    )

    @pytest.mark.parametrize("platform", [PLATFORM_MACOS, PLATFORM_LINUX, "fake"])
    @pytest.mark.parametrize("spec", ["win+d", "alt+tab", "ctrl+esc", "cmd+a"])
    def test_other_platforms_are_unchanged(self, platform, spec) -> None:
        assert _refusal(spec, platform) is None

    def test_the_win_key_alone_is_refused_by_the_grammar(self) -> None:
        with pytest.raises(KeyParseError):
            keymap.parse_spec("win")
        assert _refusal("win") is None

    @pytest.mark.parametrize(
        "spec",
        [
            *_OTHER_CHORDS,
            *named_cases(
                "test_a_spec_the_grammar_refuses_is_left_to_that_refusal",
                "spec",
                ["", "cmd+", "hyper+d", "win+nosuchkey"],
            ),
        ],
    )
    def test_a_chord_outside_the_set_or_a_spec_the_grammar_refuses_is_not_refused_here(
        self, spec
    ) -> None:
        assert _refusal(spec) is None

    def test_a_bad_row_refuses_every_windows_key_press(self, monkeypatch) -> None:
        # Closed: one row the grammar cannot read must not let every chord through.
        monkeypatch.setattr(policy, "SESSION_CHORDS", (("break", ("win+nosuchkey",)),))
        policy._session_chord_effects.cache_clear()
        try:
            with pytest.raises(KeyParseError):
                _refusal("ctrl+s")
            assert _refusal("ctrl+s", PLATFORM_MACOS) is None
        finally:
            policy._session_chord_effects.cache_clear()


class TestWinQOpensSearchLikeWinS:
    """``win+q`` opens Windows Search, the surface the refused ``win+s`` opens."""

    def test_win_q_is_refused_on_windows_as_a_system_surface(self) -> None:
        refusal = _refusal("win+q")
        assert refusal is not None
        assert "would open a system surface over the user's app," in refusal
        assert _refusal("win+Q") is not None

    @pytest.mark.parametrize("platform", [PLATFORM_MACOS, PLATFORM_LINUX, "fake"])
    def test_win_q_off_windows_is_unchanged(self, platform) -> None:
        assert _refusal("win+q", platform) is None

    @pytest.mark.parametrize(
        "spec",
        ["win+left", "win+up", "win+right", "win+down", "ctrl+q", "ctrl+c", "ctrl+s", "q"],
    )
    def test_snaps_and_an_apps_own_shortcuts_still_pass(self, spec) -> None:
        assert _refusal(spec) is None


class _WindowsFake(FakeComputerUseBackend):
    @property
    def platform_id(self) -> str:
        return PLATFORM_WINDOWS


class TestNothingIsSent:
    def test_the_service_refuses_before_the_driver_is_called(self) -> None:
        backend = _WindowsFake()
        svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
        with pytest.raises(ComputerUseError) as raised:
            svc.press_key(FAKE_FILES_APP, None, "win+d")
        assert "hide or show every window" in str(raised.value)
        assert [name for name, _ in backend.calls if name == "press_key"] == []

    def test_another_chord_reaches_the_driver(self) -> None:
        backend = _WindowsFake()
        svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
        svc.press_key(FAKE_FILES_APP, None, "ctrl+s")
        assert [name for name, _ in backend.calls if name == "press_key"] == ["press_key"]

    def test_the_dispatcher_returns_the_refusal(
        self,
        keystone: Path,
        fake_backend: FakeComputerUseBackend,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _enable(keystone)
        _get_state()
        monkeypatch.setattr(
            type(fake_backend), "platform_id", property(lambda self: PLATFORM_WINDOWS)
        )
        result = _dispatch(
            TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=_search_index(), key="win+d"
        )
        assert result.startswith(ERROR_PREFIX), result
        assert "hide or show every window on the user's desktop" in result
        assert [name for name, _ in fake_backend.calls if name == "press_key"] == []


def test_every_reader_is_told() -> None:
    spec = " ".join(
        (_ROOT / "docs/system-specs/modules/computer-use.md").read_text(encoding="utf-8").split()
    )
    row = spec.split("| A Windows chord that acts on the whole desktop |", 1)[1]
    row = row.split("| Launch query that is not a name |", 1)[0]
    for _effect, specs in policy.SESSION_CHORDS:
        for chord in specs:
            if chord[-1].isdigit():
                continue
            assert f"`{chord}`" in row, chord
    assert "`win+<digit>`" in row
    guide = " ".join(
        (_ROOT / "src/kiro_crew/docs/computer-use.md").read_text(encoding="utf-8").split()
    )
    assert "Windows shortcuts that act on your whole desktop" in guide
    refusals = (
        _ROOT / "src/kiro_crew/builtin_skills/computer-use/references/refusals.md"
    ).read_text(encoding="utf-8")
    assert "on Windows this chord would" in refusals
    assert "``win+d`` still parses" in (keymap.__doc__ or "") + _keymap_source()


def _keymap_source() -> str:
    return Path(keymap.__file__).read_text(encoding="utf-8")
