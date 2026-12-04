"""kiro-cli's internal-sandbox switch is owner-only and read as its launcher reads it.

On macOS ``$HOME/.kiro/settings/amazon-internal.json`` decides whether a kiro-cli spawn
runs under Kiro Crew's Seatbelt profile or under kiro-cli's own sandbox
(``sandbox_delegation.kiro_internal_sandbox_enabled``). The reader on kiro-cli's side is
its ``aim sandbox`` launcher (``AmazonSettings.getSandboxStatus``), which resolves the
file under ``$HOME`` whatever ``KIRO_HOME`` says and reads the key with
``optBoolean("sandbox", false)``. Three things keep the decision the owner's and the
same on both sides:

1. The file is write-protected: the file-edit tools are refused on it, both
   launchers seal it read-only in both spellings (``$HOME/.kiro`` and ``KIRO_HOME``), and
   its parents are guarded against rename. Reads stay open: the gateway reads the switch.
2. The ``$HOME`` copy is the one read, and it stays protected when ``KIRO_HOME`` moves.
3. JSON ``true`` and the string ``"true"`` in any case turn delegation on; every other
   value, a repeated key and an unreadable file keep Crew's sandbox.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kiro_crew import (
    sandbox,
    sandbox_delegation,
    sandbox_seals,
    sandbox_seatbelt,
    security,
)
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_LEAF = ("settings", "amazon-internal.json")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway home, so no test names a real user's file."""
    root = tmp_path / "home"
    (root / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    security._home_targets_cache.clear()
    yield root
    security._home_targets_cache.clear()


# ── 1. write protection ──


def test_the_file_tools_refuse_the_switch(home: Path) -> None:
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json") is True
    assert is_sensitive_write_path(str(home / ".kiro" / Path(*_LEAF))) is True


def test_the_switch_stays_readable(home: Path) -> None:
    # The gateway reads it through ``hooks.safe_read_file``, which refuses a
    # read-sensitive path; fencing reads would turn delegation off everywhere.
    assert is_sensitive_path("~/.kiro/settings/amazon-internal.json") is False


def test_settings_neighbours_stay_writable(home: Path) -> None:
    assert is_sensitive_write_path("~/.kiro/settings") is False
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json.bak") is False
    assert is_sensitive_write_path("~/.kiro/settings/cli.json") is False


@_POSIX_ONLY
def test_both_spellings_are_seal_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    targets = sandbox_seals._resolved_kiro_internal_settings_targets()
    assert str(tmp_path / "home" / ".kiro" / Path(*_LEAF)) in targets
    assert str(tmp_path / "kiro" / Path(*_LEAF)) in targets


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_live_plan_seals_the_switch_and_pins_its_parents(
    home: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    switch = str(home / ".kiro" / Path(*_LEAF))
    host = sandbox._live_plan_host(SandboxRequest(tier="standard", backend=backend))
    assert switch in host.kiro_agents_targets
    # The parent rename pin keeps the sealed file at the path its seal names.
    assert any(
        guard == os.path.dirname(switch) or guard.endswith(os.path.dirname(switch))
        for guard in host.readonly_ancestor_guards
    ), host.readonly_ancestor_guards
    plan = plan_confinement(SandboxRequest(tier="standard", backend=backend), host)
    assert switch in plan.readonly


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_the_switch_even_when_absent(home: Path) -> None:
    switch = str(home / ".kiro" / Path(*_LEAF))
    assert not os.path.lexists(switch)
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    profile = sandbox_seatbelt.render_seatbelt_profile(plan)
    assert f'(deny file-write* (literal "{switch}"))' in profile


@_POSIX_ONLY
def test_an_absent_switch_is_not_created(home: Path) -> None:
    # Creating the file would change what kiro-cli reads; only the MCP registry
    # beside it is materialised for the Linux bind.
    sandbox._materialize_kiro_mcp_registry()
    assert not os.path.lexists(home / ".kiro" / Path(*_LEAF))


# ── 2. the $HOME copy is the one protected and read, whatever KIRO_HOME says ──


@pytest.fixture
def moved_kiro_home(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    moved = tmp_path / "kiro-moved"
    (moved / "settings").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(moved))
    security._home_targets_cache.clear()
    return moved


def test_the_file_tools_refuse_both_copies_under_a_moved_kiro_home(
    home: Path, moved_kiro_home: Path
) -> None:
    assert is_sensitive_write_path(str(home / ".kiro" / Path(*_LEAF))) is True
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json") is True
    assert is_sensitive_write_path(str(moved_kiro_home.joinpath(*_LEAF))) is True


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_live_plan_seals_both_copies_under_a_moved_kiro_home(
    home: Path, moved_kiro_home: Path, backend: str
) -> None:
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    for switch in (str(home / ".kiro" / Path(*_LEAF)), str(moved_kiro_home.joinpath(*_LEAF))):
        assert switch in host.kiro_agents_targets
        assert switch in plan.readonly
        assert any(
            guard == os.path.dirname(switch) or guard.endswith(os.path.dirname(switch))
            for guard in host.readonly_ancestor_guards
        ), (switch, host.readonly_ancestor_guards)


@pytest.mark.parametrize(("home_value", "moved_value"), [("true", "false"), ("false", "true")])
def test_the_decision_reads_the_home_copy_not_kiro_home(
    home: Path, moved_kiro_home: Path, home_value: str, moved_value: str
) -> None:
    (home / ".kiro" / "settings").mkdir()
    (home / ".kiro" / Path(*_LEAF)).write_text(f'{{"sandbox": {home_value}}}', encoding="utf-8")
    moved_kiro_home.joinpath(*_LEAF).write_text(f'{{"sandbox": {moved_value}}}', encoding="utf-8")
    assert sandbox_delegation.kiro_internal_sandbox_enabled() is (home_value == "true")


# ── 3. the value is read as the launcher's optBoolean("sandbox", false) reads it ──


def _decide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None) -> bool:
    settings = tmp_path / "amazon-internal.json"
    if content is not None:
        settings.write_text(content, encoding="utf-8")
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(settings))
    return sandbox_delegation.kiro_internal_sandbox_enabled()


@pytest.mark.parametrize(
    "content",
    [
        '{"sandbox": true}',
        '{"sandbox": "true"}',
        '{"sandbox": "TRUE"}',
        '{"sandbox": "True"}',
        # Several whole values: the first decides, as invariant (4) records.
        '{"sandbox": true}\n{"sandbox": false}',
        # Control characters below the space are blank to the launcher too.
        '\x0b\x1f {"sandbox": true}',
    ],
)
def test_the_on_forms_turn_delegation_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    assert _decide(tmp_path, monkeypatch, content) is True


# The launcher's tokenizer skips every code point from 1 to 32 before the object,
# including U+0001-U+0008 and U+000E-U+001B, which ``str.lstrip`` keeps.
@pytest.mark.parametrize(
    "blank", [chr(c) for c in range(0x01, 0x1C)], ids=lambda c: f"U+{ord(c):04X}"
)
def test_each_control_character_before_the_object_is_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    assert _decide(tmp_path, monkeypatch, blank + '{"sandbox": true}') is True


@pytest.mark.parametrize(
    "content",
    [
        '{"sandbox": false}',
        '{"sandbox": "false"}',
        '{"sandbox": 1}',
        '{"sandbox": 0}',
        '{"sandbox": "yes"}',
        '{"sandbox": "1"}',
        '{"sandbox": " true"}',
        '{"sandbox": null}',
        '{"sandbox": [true]}',
        "{}",
        '{"other": true}',
        # A repeated key, in either order, is off: the launcher refuses the file.
        '{"sandbox": true, "sandbox": false}',
        '{"sandbox": false, "sandbox": true}',
        '{"sandbox": true, "sandbox": true}',
        '{"sandbox": true, "other": {"k": 1, "k": 2}}',
        "not json {{{",
        # The launcher refuses a Unicode space before the object.
        '\u00a0{"sandbox": true}',
        '\u3000{"sandbox": true}',
        '{"sandbox": true',
        "",
        "[]",
        '"true"',
        "true",
    ],
)
def test_every_other_form_keeps_crews_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    assert _decide(tmp_path, monkeypatch, content) is False


def test_an_absent_file_keeps_crews_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _decide(tmp_path, monkeypatch, None) is False


def test_a_repeated_key_in_a_later_value_does_not_change_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The launcher stops at the first object and never parses the rest.
    content = '{"sandbox": true}\n{"sandbox": false, "sandbox": false}'
    assert _decide(tmp_path, monkeypatch, content) is True
