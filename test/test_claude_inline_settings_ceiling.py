"""A project file too large to carry inline refuses the exclusion instead of failing the spawn.

The exclusion carries every ``permissions.deny`` and ``permissions.ask`` rule of the
project's settings files in ``options.settings``, which the SDK passes to the CLI as
one argument. Past ``_CLAUDE_INLINE_SETTINGS_ARGV_CEILING`` that argument fails the
spawn with ``E2BIG`` on every try, so on an adapter that delivers settings that way
the exclusion is refused, and the withheld reason names the file and its rule count.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _settings

from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_session

_RULES = 3600


@pytest.fixture(autouse=True)
def _cold_model_cache(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})


def _large_project_file(tmp_path: Path) -> None:
    path = _settings(tmp_path)
    path.parent.mkdir(parents=True)
    rules = [f"Read(//workspace/project/dir-{i:05d}/**)" for i in range(_RULES)]
    path.write_text(json.dumps({"permissions": {"ask": rules}}), encoding="utf-8")


def _seeded(tmp_path: Path, adapter: str):
    client = _client(tmp_path)
    client._claude_adapter_disk_version = adapter
    client._write_claude_local_settings()
    return client


@pytest.mark.parametrize("adapter", ["0.84.0", "0.113.0"])
def test_a_file_past_the_ceiling_withholds_the_tools_and_names_it(
    tmp_path: Path, adapter: str, caplog: pytest.LogCaptureFixture
) -> None:
    _large_project_file(tmp_path)
    with caplog.at_level(logging.WARNING):
        client = _seeded(tmp_path, adapter)

    assert client._claude_local_settings_excluded is False
    why = client.settings_withheld_reason()
    assert why == (
        f"the folder's .claude/settings.local.json has {_RULES} deny and ask rules, too "
        "many for Crew to carry on the claude command line when it leaves that file out"
    )
    assert "move that file out of the folder" in client.settings_withheld_reason(with_fix=True)
    assert any("too many to carry inline" in r.getMessage() for r in caplog.records)


def test_an_adapter_that_takes_settings_on_stdin_keeps_the_exclusion(tmp_path: Path) -> None:
    _large_project_file(tmp_path)
    client = _seeded(tmp_path, "0.114.0")

    assert client._claude_local_settings_excluded is True
    ask = client._claude_inline_settings["permissions"]["ask"]
    assert len([rule for rule in ask if rule.startswith("Read(//workspace/")]) == _RULES


def test_a_legacy_adapter_keeps_the_exclusion_up_to_the_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _large_project_file(tmp_path)
    size = client_claude_session._settings_argv_bytes(
        _seeded(tmp_path, "0.114.0")._claude_inline_settings
    )
    for ceiling, excluded in ((size, True), (size - 1, False)):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_INLINE_SETTINGS_ARGV_CEILING", ceiling)
        client = _seeded(tmp_path, "0.113.0")
        assert client._claude_local_settings_excluded is excluded
        if excluded:
            ask = client._claude_inline_settings["permissions"]["ask"]
            assert len([rule for rule in ask if rule.startswith("Read(//workspace/")]) == _RULES


def test_a_side_chat_past_the_ceiling_only_with_its_denies_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _large_project_file(tmp_path)

    def side(adapter: str):
        client = _client(tmp_path, side_read_only=True)
        client._claude_side_read_denies = ("Read(//fake-home/.ssh)",)
        client._claude_adapter_disk_version = adapter
        client._write_claude_local_settings()
        return client

    size = client_claude_session._settings_argv_bytes(side("0.114.0")._claude_inline_settings)
    monkeypatch.setattr(client_claude_session, "_CLAUDE_INLINE_SETTINGS_ARGV_CEILING", size)
    assert side("0.113.0")._claude_local_settings_excluded is False


def test_a_side_chat_counts_the_deny_rules_its_envelope_adds(tmp_path: Path) -> None:
    client = _client(tmp_path, side_read_only=True)
    client._claude_side_read_denies = ("Read(//fake-home/.ssh)",)
    settings = {"permissions": {"deny": ["Bash(rm:*)"]}}

    side = client_claude_session._with_side_denies(client, settings, True)

    assert side["permissions"]["deny"] == ["Bash(rm:*)", "Read(//fake-home/.ssh)"]
    assert settings == {"permissions": {"deny": ["Bash(rm:*)"]}}
    assert client_claude_session._with_side_denies(client, settings, False) is settings
    assert client_claude_session._settings_argv_bytes(side) > (
        client_claude_session._settings_argv_bytes(settings)
    )
