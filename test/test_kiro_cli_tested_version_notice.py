"""A kiro-cli outside the tested range gets one row; a KAS spawn, on Crew's own engine, none.

The chat still runs. The range is ``KIRO_CLI_TESTED_RANGE``, which
``test_real_adapter_fixture_pins.py`` holds to the kiro-cli and KAS captures.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from named_cases_helpers import named_cases

from kiro_crew.acp import client as client_mod
from kiro_crew.acp import kas_bundle as kas_bundle_install
from kiro_crew.acp.client_turn_control import (
    KIRO_CLI_TESTED_RANGE,
    backend_tested_range_label,
    untested_version_issue,
)
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk import kiro_cli_release
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp import AcpProvider

LABEL = "2.27.0 to 3.x"


def test_the_range_is_the_one_the_label_names():
    assert KIRO_CLI_TESTED_RANGE == ((2, 27, 0), (4, 0, 0))


_TESTED = named_cases(
    "test_the_docker_pin_and_every_3x_release_are_silent",
    "version",
    ["2.27.0", "2.27.1", "2.32.0", "3.1.0", "3.3.0", "3.99.9"],
)
_UNREADABLE = named_cases(
    "test_an_unreadable_version_is_silent", "version", ["", "unknown", "3.3", "v3.3.0", None]
)


@pytest.mark.parametrize("version", [*_TESTED, *_UNREADABLE])
def test_a_tested_or_unreadable_version_is_silent(version):
    assert untested_version_issue(ACP_BACKEND_KIRO, version) == ""


@pytest.mark.parametrize("version", ["2.26.9", "2.21.4", "1.0.0"])
def test_an_older_kiro_cli_is_told_to_update(version):
    issue = untested_version_issue(ACP_BACKEND_KIRO, version)
    assert f"kiro-cli {version} is outside the tested range {LABEL}" in issue
    assert "'kiro-cli update'" in issue


def test_the_range_label_is_the_one_the_notice_words():
    assert backend_tested_range_label(ACP_BACKEND_KIRO) == LABEL
    assert backend_tested_range_label("no-such-backend") == ""
    assert kiro_cli_release.kiro_cli_tested_range_label() == LABEL


def test_doctor_reads_the_chats_own_notice():
    notice = kiro_cli_release.kiro_cli_untested_version_notice("4.0.0")
    assert notice == untested_version_issue(ACP_BACKEND_KIRO, "4.0.0") != ""
    assert kiro_cli_release.kiro_cli_untested_version_notice("3.6.0") == ""


@pytest.mark.parametrize("version", ["4.0.0", "5.2.1"])
def test_a_newer_major_is_told_crew_has_not_caught_up(version):
    issue = untested_version_issue(ACP_BACKEND_KIRO, version)
    assert f"kiro-cli {version} is outside the tested range {LABEL}" in issue
    assert "kiro-cli update" not in issue
    assert "A Kiro Crew update moves the tested range." in issue


def _row(monkeypatch, client):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    provider = SimpleNamespace(_client=client, agent_version=getattr(client, "agent_version", ""))
    notice = AcpProvider.tested_version_notice.fget(provider)
    chat_runner._notice_steer_upgrade(
        object(), object(), SimpleNamespace(tested_version_notice=notice)
    )
    return rows


def test_a_new_kiro_cli_session_outside_the_range_gets_one_notice_row(monkeypatch):
    rows = _row(monkeypatch, SimpleNamespace(backend=ACP_BACKEND_KIRO, agent_version="2.21.4"))
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert "kiro-cli 2.21.4" in rows[0][3] and LABEL in rows[0][3]


def test_a_client_that_names_no_backend_is_not_read_as_kiro_cli(monkeypatch):
    assert _row(monkeypatch, SimpleNamespace(agent_version="2.21.4")) == []


def test_a_kas_session_shows_its_relays_kiro_cli_notice(monkeypatch):
    notice = untested_version_issue(ACP_BACKEND_KIRO, "2.21.4")
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle = SimpleNamespace(kas_untested_version_notice=notice)
    assert session.kas_untested_version_notice == notice
    client = SimpleNamespace(
        backend=ACP_BACKEND_KAS,
        agent_version="0.66.43",
        kas_untested_version_notice=session.kas_untested_version_notice,
    )
    rows = _row(monkeypatch, client)
    assert len(rows) == 1 and "kiro-cli 2.21.4" in rows[0][3]


def _engine(monkeypatch, tmp_path):
    """Crew's own engine installed: the only thing a KAS spawn runs."""
    bundle = SimpleNamespace(
        version="0.66.104", node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_bundle_install, "installed_bundle", lambda: bundle)

    async def _no_kiro_cli(**_kw):
        raise AssertionError("a KAS spawn resolved kiro-cli")

    monkeypatch.setattr(client_mod, "_resolve_kiro_bin_for_spawn", _no_kiro_cli)


def _ctx(tmp_path):
    return SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)


@pytest.mark.asyncio
async def test_a_kas_spawn_records_no_kiro_cli_notice_and_no_relay_engine(monkeypatch, tmp_path):
    """Crew's own engine is the pinned one, so kiro-cli's release says nothing about it."""
    harness = kas_harness.KasHarness()
    # A notice an earlier spawn of this harness recorded is cleared.
    harness.untested_version_notice = "kiro-cli 2.21.4 is outside the tested range"
    _engine(monkeypatch, tmp_path)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.untested_version_notice == ""
    assert not hasattr(harness, "relay_engine_version")
    handle = SimpleNamespace()
    harness.record_session_projection(handle, None, "a")
    assert handle.kas_untested_version_notice == ""
    assert not hasattr(handle, "kas_relay_engine_version")
