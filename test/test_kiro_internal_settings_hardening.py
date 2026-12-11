"""kiro-cli's internal-sandbox switch is owner-only and read as its launcher reads it.

On macOS ``$HOME/.kiro/settings/amazon-internal.json`` decides whether a kiro-cli spawn
runs under Kiro Crew's Seatbelt profile or under kiro-cli's own sandbox
(``sandbox_delegation.kiro_internal_sandbox_enabled``). The reader on kiro-cli's side is
its ``aim sandbox`` launcher (``AmazonSettings.getSandboxStatus``), which resolves the
file under ``$HOME`` whatever ``KIRO_HOME`` says and reads the key with
``optBoolean("sandbox", false)``. Three things keep the decision the owner's and the
same on both sides:

1. The ``$HOME`` copy is write-protected: the file-edit tools are refused on it on every
   platform, and on macOS, the only platform that reads it, the Seatbelt launcher seals
   it read-only and guards its parents against rename. Reads stay open: the gateway
   reads the switch.
2. The ``$HOME`` copy is the one read and the only one protected, whatever ``KIRO_HOME``
   says: a ``KIRO_HOME`` copy decides nothing, so it stays the operator's to write.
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
def test_only_the_home_copy_is_a_seal_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    targets = sandbox_seals._resolved_kiro_internal_settings_targets()
    assert str(tmp_path / "home" / ".kiro" / Path(*_LEAF)) in targets
    assert not any(t.startswith(str(tmp_path / "kiro")) for t in targets), targets


@_POSIX_ONLY
def test_a_symlinked_switch_seals_its_target(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The read follows the link, so the target holds the value both sides read
    # and is sealed with the literal name.
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text('{"sandbox": true}', encoding="utf-8")
    (home / ".kiro" / "settings").mkdir()
    link = home / ".kiro" / Path(*_LEAF)
    link.symlink_to(elsewhere)
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(link))
    assert sandbox_delegation.kiro_internal_sandbox_enabled() is True
    targets = sandbox_seals._resolved_kiro_internal_settings_targets()
    assert str(link) in targets
    assert os.path.realpath(elsewhere) in targets


@_POSIX_ONLY
def test_an_absent_switch_under_a_symlinked_settings_folder_seals_its_canonical_name(
    home: Path, tmp_path: Path
) -> None:
    # Seatbelt matches the resolved spelling, so the absent name under a linked
    # ``~/.kiro/settings`` is sealed at both spellings and cannot be created.
    real_settings = tmp_path / "dotfiles" / "kiro-settings"
    real_settings.mkdir(parents=True)
    (home / ".kiro" / "settings").symlink_to(real_settings)
    literal = str(home / ".kiro" / Path(*_LEAF))
    canonical = str(Path(os.path.realpath(real_settings)) / _LEAF[1])
    assert not os.path.lexists(literal)
    targets = sandbox_seals._resolved_kiro_internal_settings_targets()
    assert targets == [literal, canonical]
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(request, sandbox._live_plan_host(request))
    )
    assert f'(deny file-write* (literal "{canonical}"))' in profile


@_POSIX_ONLY
@pytest.mark.parametrize("pointed_at", ["dir", "root"])
def test_a_switch_linked_to_a_directory_does_not_seal_the_directory(
    home: Path, tmp_path: Path, pointed_at: str
) -> None:
    # The switch is a file; sealing a tree a link at its name reaches would let
    # whoever planted the link pick what turns read-only.
    target = tmp_path / "a-tree" if pointed_at == "dir" else Path(os.sep)
    target.mkdir(exist_ok=True)
    (home / ".kiro" / "settings").mkdir()
    link = home / ".kiro" / Path(*_LEAF)
    link.symlink_to(target)
    assert sandbox_seals._resolved_kiro_internal_settings_targets() == [str(link)]
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert os.path.realpath(target) not in plan.readonly


@_POSIX_ONLY
def test_the_live_plan_seals_the_switch_and_pins_its_parents(home: Path) -> None:
    backend = BACKEND_SEATBELT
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
@pytest.mark.parametrize("linked_to", [None, "root", "file"])
def test_a_linux_plan_has_no_seal_target_for_the_switch(
    home: Path, tmp_path: Path, linked_to: str | None
) -> None:
    # Nothing on Linux reads the switch, and its name is writable from the sandbox, so a
    # link planted there (to ``/`` included) must not become a read-only bind.
    (home / ".kiro" / "settings").mkdir()
    link = home / ".kiro" / Path(*_LEAF)
    if linked_to == "root":
        link.symlink_to(os.sep)
    elif linked_to == "file":
        elsewhere = tmp_path / "elsewhere.json"
        elsewhere.write_text('{"sandbox": true}', encoding="utf-8")
        link.symlink_to(elsewhere)
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert str(link) not in host.kiro_agents_targets
    assert str(link) not in plan.readonly
    assert os.sep not in plan.readonly
    if linked_to == "file":
        assert str(elsewhere) not in plan.readonly
    # The file-edit refusal still holds on every platform.
    assert is_sensitive_write_path(str(link)) is True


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


def test_the_file_tools_refuse_only_the_home_copy_under_a_moved_kiro_home(
    home: Path, moved_kiro_home: Path
) -> None:
    assert is_sensitive_write_path(str(home / ".kiro" / Path(*_LEAF))) is True
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json") is True
    assert is_sensitive_write_path(str(moved_kiro_home.joinpath(*_LEAF))) is False


@_POSIX_ONLY
def test_the_live_plan_seals_only_the_home_copy_under_a_moved_kiro_home(
    home: Path, moved_kiro_home: Path
) -> None:
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    switch = str(home / ".kiro" / Path(*_LEAF))
    assert switch in host.kiro_agents_targets
    assert switch in plan.readonly
    assert any(
        guard == os.path.dirname(switch) or guard.endswith(os.path.dirname(switch))
        for guard in host.readonly_ancestor_guards
    ), host.readonly_ancestor_guards
    moved = str(moved_kiro_home.joinpath(*_LEAF))
    assert moved not in host.kiro_agents_targets
    assert moved not in plan.readonly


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
