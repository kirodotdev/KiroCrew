"""A machine-mode refusal for a missing token file names the setting, not the host's path.

The text reaches HTTP callers in a 503 body; the host's log names the path for
the operator. The refusal class is unchanged, so every caller still classifies it.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk import kas_machine
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.dashboard import kiro_readiness


@pytest.fixture
def missing(tmp_path) -> str:
    """A token path under the test's own folder that holds no file."""
    return str(tmp_path / "kc" / "machine.token")


def _machine(token_path: str) -> kas_machine.MachineAuth:
    agent = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS,
        kas_bundle=True,
        kas_auth="machine",
        kas_token_path=token_path,
        kas_endpoint="https://kas.example.com",
        kas_control_plane_endpoint="https://cp.example.com",
        kas_region="us-east-1",
        kas_machine_env_drop=[],
    )
    machine = kas_machine.machine_auth(agent)
    assert machine is not None
    return machine


def test_the_refusal_text_names_the_setting_and_not_the_path(caplog, missing: str) -> None:
    missing_path = missing
    with caplog.at_level(logging.WARNING, logger=kas_machine.logger.name):
        text = kas_machine.spawn_refusal(_machine(missing_path))
        kas_machine.spawn_refusal(_machine(missing_path))
    assert text.startswith(f"{kas_machine.MACHINE_TOKEN_MISSING}: ")
    assert missing_path not in text and "agent.kas_token_path" in text
    logged = [
        r.getMessage()
        for r in caplog.records
        # The log names the path with ``%r``, which doubles a Windows backslash.
        if r.name == kas_machine.logger.name and repr(missing_path) in r.getMessage()
    ]
    assert len(logged) == 1


def test_the_refusal_class_is_unchanged(missing: str) -> None:
    missing_path = missing
    with pytest.raises(kas_machine.MachineAuthRefused) as caught:
        kas_machine.check_spawnable(_machine(missing_path))
    assert caught.value.refusal == kas_machine.MACHINE_TOKEN_MISSING


def test_a_present_token_file_still_spawns(tmp_path) -> None:
    token = tmp_path / "machine.token"
    token.write_text("x", encoding="utf-8")
    assert kas_machine.spawn_refusal(_machine(str(token))) == ""


def test_readiness_still_reads_it_as_refused(missing: str) -> None:
    missing_path = missing
    # A live machine-mode process that may not be replaced is judged by its own settings.
    state, text = kiro_readiness._machine_turn_verdict_sync(
        None, None, None, None, False, _machine(missing_path)
    )
    assert state == kiro_readiness.KAS_TURN_REFUSED
    assert text.startswith(kas_machine.MACHINE_TOKEN_MISSING) and missing_path not in text


def test_only_the_last_missing_token_path_is_remembered(caplog, tmp_path) -> None:
    first, second = str(tmp_path / "a.token"), str(tmp_path / "b.token")
    with caplog.at_level(logging.WARNING, logger=kas_machine.logger.name):
        for path in (first, second, first):
            kas_machine.spawn_refusal(_machine(path))
    assert len(kas_machine._MISSING_TOKEN_LOGGED) == 1
    # A changed setting warns again; nothing grows with the paths it has named.
    warned = [r for r in caplog.records if r.name == kas_machine.logger.name]
    assert len(warned) == 3
