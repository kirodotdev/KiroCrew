"""A project file too large to carry inline refuses the exclusion instead of failing the spawn.

Past ``_CLAUDE_SETTINGS_ARG_LIMIT`` the ``--settings`` argument fails every spawn with
``E2BIG``, on an adapter that delivers settings that way.
"""

from __future__ import annotations

import asyncio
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
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

_RULES = 3600


@pytest.fixture(autouse=True)
def _cold_model_cache(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _limit(_floor_monkeypatch, 131_071)


def _limit(monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", size)


def _project_file(tmp_path: Path, name: str, rules: list[str], **settings: object) -> None:
    path = _settings(tmp_path).with_name(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"permissions": {"ask": rules}, **settings}
    path.write_text(json.dumps(data), encoding="utf-8")


def _large_project_file(tmp_path: Path) -> None:
    rules = [f"Read(//workspace/project/dir-{i:05d}/**)" for i in range(_RULES)]
    _project_file(tmp_path, "settings.local.json", rules)


def _seeded(tmp_path: Path, adapter: str, *, side: bool = False):
    client = _client(tmp_path, side_read_only=side)
    client._claude_side_read_denies = ("Read(//fake-home/.ssh)",)
    client._claude_adapter_disk_version = adapter
    client._write_claude_local_settings()
    return client


def _sent_size(client) -> int:
    settings = client._claude_session_meta()["claudeCode"]["options"]["settings"]
    return len(json.dumps(settings, separators=(",", ":")))


@pytest.mark.parametrize("adapter", ["0.84.0", "0.113.0"])
def test_a_file_past_the_limit_withholds_the_tools_and_names_it(
    tmp_path: Path, adapter: str, caplog: pytest.LogCaptureFixture
) -> None:
    _large_project_file(tmp_path)
    with caplog.at_level(logging.WARNING):
        client = _seeded(tmp_path, adapter)

    assert client._claude_local_settings_excluded is False
    assert client.settings_withheld_reason() == (
        f"the {_RULES} deny and ask rules in the folder's .claude/settings.local.json are "
        "too many for Crew to carry on the claude command line"
    )
    assert "move them out of the folder" in client.settings_withheld_reason(with_fix=True)
    assert any("too many to carry inline" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("side", [False, True])
def test_the_exclusion_is_kept_while_the_finished_settings_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: bool
) -> None:
    """Measured as sent, a Side Chat's own rules included; over stdin any size is."""
    _large_project_file(tmp_path)
    over_stdin = _seeded(tmp_path, "0.114.0", side=side)
    assert over_stdin._claude_local_settings_excluded is True
    assert (size := _sent_size(over_stdin)) > 131_071
    for limit, excluded in ((size, True), (size - 1, False)):
        _limit(monkeypatch, limit)
        client = _seeded(tmp_path, "0.113.0", side=side)
        assert client._claude_local_settings_excluded is excluded
        assert _sent_size(client) <= limit


def test_a_hold_past_the_ask_budget_but_within_the_limit_still_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder's hold then carries ``settings.json`` alone, which fits one spawn."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 1_000)
    _large_project_file(tmp_path)
    held = [f"Read(//workspace/held-{i}/**)" for i in range(100)]
    _project_file(tmp_path, "settings.json", held, env={"X": "1"})
    client = _seeded(tmp_path, "0.113.0")
    asyncio.run(client._prepare_claude_held_asks())

    assert client._claude_local_settings_excluded is False
    assert _sent_size(client) <= 131_071


@pytest.mark.parametrize("granting", [False, True])
@pytest.mark.parametrize("long_rules", [1, 2])
def test_the_files_whose_rules_must_go_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, long_rules: int, granting: bool
) -> None:
    """Neither the rule count nor the file size picks the file: only the rules carried
    inline do, and both files are named when neither alone makes the settings fit."""
    _limit(monkeypatch, 4_000)
    big, small = ({"env": {"X": "y" * size}} if granting else {} for size in (9_000, 1))
    other = [f"Read(//{'s' * 5_000})"] if long_rules == 2 else [f"Read(//{i})" for i in range(40)]
    _project_file(tmp_path, "settings.json", other, **big)
    _project_file(tmp_path, "settings.local.json", [f"Read(//{'l' * 5_000})"], **small)
    client = _seeded(tmp_path, "0.113.0")
    asyncio.run(client._prepare_claude_held_asks())
    if granting:
        with pytest.raises(AcpToolGateUnroutable) as refused:
            client._claude_session_meta()
        named = str(refused.value)
    else:
        named = client.settings_withheld_reason()

    assert "settings.local.json" in named
    assert ("settings.json" in named) is (long_rules == 2)


@pytest.mark.parametrize("grant", ["allow", "hooks"])
def test_a_large_file_no_delivery_fits_stops_the_start_and_names_it(
    tmp_path: Path, grant: str
) -> None:
    """A file that grants has its rules inline whether the exclusion or the folder's hold
    leaves it out, so the start stops before ``session/new`` instead of failing the spawn."""
    _large_project_file(tmp_path)
    path = _settings(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if grant == "allow":
        data["permissions"]["allow"] = ["Bash(rm:*)"]
    else:
        hook = {"type": "command", "command": "echo x"}
        data["hooks"] = {"SessionStart": [{"hooks": [hook]}]}
    path.write_text(json.dumps(data), encoding="utf-8")

    client = _seeded(tmp_path, "0.113.0")
    asyncio.run(client._prepare_claude_held_asks())
    assert client._claude_local_settings_excluded is (grant == "allow")
    path.unlink()  # the envelope, built on the event loop, reads no settings file
    with pytest.raises(AcpToolGateUnroutable) as refused:
        client._claude_session_meta()
    assert str(path) in str(refused.value)
    assert "claude-agent-acp 0.113.0" in str(refused.value)
    assert client_claude_session.CLAUDE_ACP_TESTED_INSTALL in str(refused.value)

    # A wrapper whose handshake reports an adapter with stdin delivery starts, rules kept.
    client._agent_version_read, client._agent_version = True, "0.115.0"
    settings = client._claude_session_meta()["claudeCode"]["options"]["settings"]
    assert set(data["permissions"]["ask"]) <= set(settings["permissions"]["ask"])


def test_settings_only_crews_own_asks_make_too_long_do_not_blame_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _large_project_file(tmp_path)
    client = _client(tmp_path)
    client._claude_adapter_disk_version = "0.113.0"
    client._claude_local_settings_excluded = True
    client._claude_credential_asks = ("Read(//fake-home/.ssh)",)
    _limit(monkeypatch, 30)

    settings = {"permissions": {"ask": list(client._claude_credential_asks)}}
    client_claude_session._refuse_project_rules_past_arg_limit(client, settings)


@pytest.mark.parametrize("side", [False, True])
def test_a_resaved_seeds_asks_are_kept_only_while_they_fit_with_the_side_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: bool
) -> None:
    """Asks kept within the argument limit do not refuse the exclusion, and a Side Chat's
    deny rules count toward that limit."""
    _large_project_file(tmp_path)
    path = _settings(tmp_path)
    own = tuple(json.loads(path.read_text(encoding="utf-8"))["permissions"]["ask"])
    monkeypatch.setattr(
        client_claude_session, "_holds_crew_seed_claude_code_resaved", lambda _path: True
    )
    client = _client(tmp_path, side_read_only=side)
    client._claude_credential_asks = own
    client._claude_side_read_denies = ("Read(//fake-home/.ssh)",)
    client._claude_adapter_disk_version = "0.113.0"
    payload = json.dumps({"permissions": {"ask": list(own)}, "idleCompaction": False})
    _limit(monkeypatch, len(json.dumps(json.loads(payload), separators=(",", ":"))))

    assert client._exclude_foreign_local_settings(path, payload) is True
    assert client._claude_inline_project_asks == (frozenset() if side else frozenset(own))
