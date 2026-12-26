"""KAS's key store (``<kiro home>/keys``) is fenced from every agent.

``keys/gateway.json`` holds the gateway key a user enters for KAS. The read gate
(``is_sensitive_path``), the write gate, and the OS mask an enforced harness's child
runs under (``sandbox_credential_targets``) all cover the folder at ``~/.kiro/keys``
and, when ``KIRO_HOME`` moves the Kiro home, under the override as well. The
override adds only that folder to the read gate: the kiro-cli write-tier leaves it
also re-anchors stay readable.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import kiro_crew.config.paths as config_paths
from kiro_crew import security
from kiro_crew.agent_sdk.tool_gate import adapter_hidden_credential_dirs
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway home (``USERPROFILE`` too, for Windows) with no Kiro home override."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    return tmp_path


def _masked(path: Path) -> bool:
    return str(path) in set(security.sandbox_credential_targets())


def test_the_entry_is_the_key_store_under_the_default_kiro_home(home: Path) -> None:
    # Drift guard: the literal stands in for ``kiro_home() / "keys"``.
    rel = (config_paths.kiro_home() / "keys").relative_to(home).as_posix()
    assert security.paths._KAS_KEYS_DIR == rel
    assert rel in security.sensitive_home_dirs()


def test_the_default_key_store_is_fenced_for_read_write_and_the_os_mask(home: Path) -> None:
    keys = home / ".kiro" / "keys"
    for target in (keys, keys / "gateway.json"):
        assert is_sensitive_path(str(target)) is True, target
        assert is_sensitive_write_path(str(target)) is True, target
    assert is_sensitive_path("~/.kiro/keys/gateway.json") is True
    assert _masked(keys)


def test_a_kiro_home_override_moves_the_fence_with_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    monkeypatch.setenv("KIRO_HOME", str(moved))
    for target in (moved / "keys", moved / "keys" / "gateway.json"):
        assert is_sensitive_path(str(target)) is True, target
        assert is_sensitive_write_path(str(target)) is True, target
    assert _masked(moved / "keys")
    # The default stays covered: the folder may still hold a key from before the move.
    assert is_sensitive_path(str(home / ".kiro" / "keys" / "gateway.json")) is True
    assert _masked(home / ".kiro" / "keys")


def test_a_kiro_home_that_fails_the_validity_rule_keeps_the_default_fenced(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unsafe = os.path.abspath(os.sep)
    monkeypatch.setenv("KIRO_HOME", unsafe)
    # The Kiro home resolver ignores such a value and falls back to the default ...
    assert config_paths.kiro_home() == home / ".kiro"
    # ... and the default entry keeps the fence there.
    assert is_sensitive_path(str(home / ".kiro" / "keys" / "gateway.json")) is True
    assert _masked(home / ".kiro" / "keys")


def test_the_override_adds_no_write_tier_leaf_to_the_read_gate(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    monkeypatch.setenv("KIRO_HOME", str(moved))
    for tail in ("agents/builder.json", "settings/mcp.json", "mates/agents/ada.json"):
        target = moved / tail
        assert is_sensitive_write_path(str(target)) is True, target
        assert is_sensitive_path(str(target)) is False, target
        assert not _masked(target)


def test_neighbours_of_the_key_store_stay_readable(home: Path) -> None:
    kiro = home / ".kiro"
    for target in (
        kiro / "keystore",
        kiro / "keys-backup" / "x.json",
        kiro / "settings" / "cli.json",
    ):
        assert is_sensitive_path(str(target)) is False, target


def test_the_existing_credential_masks_are_unchanged(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    claude = tmp_path / "claude-config"
    claude.mkdir()
    monkeypatch.setenv("KIRO_HOME", str(moved))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    targets = set(security.sandbox_credential_targets())
    for target in (
        home / ".aws",
        home / ".ssh",
        home / ".kiro" / "crew-auth-staging",
        home / ".claude" / ".credentials.json",
        claude / ".credentials.json",
    ):
        assert str(target) in targets, target
        assert is_sensitive_path(str(target)) is True, target
    # The override contributes the key store and nothing else to the mask.
    assert {t for t in targets if t.startswith(str(moved) + os.sep)} == {str(moved / "keys")}


def test_an_enforced_harness_child_cannot_reach_the_key_store(home: Path) -> None:
    keys = str(home / ".kiro" / "keys")
    assert keys in adapter_hidden_credential_dirs("codex")
    # KAS itself runs unmasked, so it still reads its own key.
    assert adapter_hidden_credential_dirs("kas") == ()


# ── readers of the fenced list ───────────────────────────────────────────────


def test_a_cron_command_or_script_naming_the_key_store_is_refused(home: Path) -> None:
    from kiro_crew import mcp_cron

    assert mcp_cron._vet_shell_command("cat ~/.kiro/keys/gateway.json", governance_checked=True)
    assert mcp_cron._vet_shell_command("cat ~/.kiro/keystore", governance_checked=True) is None
    assert mcp_cron._vet_script_contents('open("~/.kiro/keys/gateway.json")\n')


def test_a_skill_script_naming_the_key_store_is_flagged() -> None:
    from kiro_crew.skills_script_validator import validate_skill_script

    _ok, findings = validate_skill_script("a.py", 'open("/home/u/.kiro/keys/gateway.json")\n')
    assert "credential access: sensitive path" in findings


def test_the_key_store_cannot_be_a_connected_computer_root(home: Path) -> None:
    from kiro_crew.connected_computers.root_policy import RootRefused, resolve_root

    keys = home / ".kiro" / "keys"
    keys.mkdir(parents=True)
    with pytest.raises(RootRefused):
        resolve_root(str(keys), home=home)


def test_an_eval_user_home_holding_a_kas_key_is_refused() -> None:
    from kiro_crew.eval.tasks import credential_paths

    assert ".kiro/keys" in credential_paths()
