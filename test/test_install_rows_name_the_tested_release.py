"""A missing harness is told to install the release Crew tests, not the latest one.

Once a chat runs a release outside its harness's tested range, the tested-range notice
names the command that installs the tested release (``untested_version_issue``). The
install row a missing harness gets, and the not-found message a chat start raises when
the adapter is absent, name that same command, so an operator who follows the row starts
the next chat inside the range and is never shown a second, different command. The Side
Chat footer, doctor's below-floor warning, the steer notices, the claude below-floor
refusal and its log lines, and voice input's hint for a missing Codex adapter read the
same constants, so they name it too.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.acp import client
from kiro_crew.acp.client_claude_session import CLAUDE_ACP_TESTED_RANGE
from kiro_crew.acp.client_spawn_env import (
    CODEX_CLI_ADAPTER_MISSING,
    CodexCliResolution,
    codex_acp_not_found_message,
)
from kiro_crew.acp.client_turn_control import (
    CODEX_ACP_TESTED_RANGE,
    GOOSE_TESTED_RANGE,
    PI_ACP_TESTED_RANGE,
    steer_version_issue,
    untested_version_issue,
)
from kiro_crew.acp.harness import claude as claude_harness
from kiro_crew.acp.harness.pi import PI_ACP_NPM_PKG, PI_NPM_PKG
from kiro_crew.acp.transport_errors import AcpError, AcpToolGateUnroutable
from kiro_crew.agent_sdk import backend_install as probe
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_PI,
)
from kiro_crew.agent_sdk.drivers import acp as acp_driver
from kiro_crew.dashboard.handlers import side as side_mod
from kiro_crew.doctor_checks.agents import _warn_old_claude_adapter
from kiro_crew.stt import codex as codex_stt

_LOCALES = Path(__file__).resolve().parents[1] / "website" / "src" / "i18n" / "locales"

#: Each harness with a tested range and an install row, with the range its notice reads.
_TESTED_RANGES = {
    ACP_BACKEND_CLAUDE: CLAUDE_ACP_TESTED_RANGE,
    ACP_BACKEND_CODEX: CODEX_ACP_TESTED_RANGE,
    ACP_BACKEND_GOOSE: GOOSE_TESTED_RANGE,
    ACP_BACKEND_PI: PI_ACP_TESTED_RANGE,
}

#: The driver seam each probe asks, answering "absent": the adapter half for the two
#: probes that name two components, the one binary for goose.
_ABSENT = {
    ACP_BACKEND_CLAUDE: ("claude_components_resolve", lambda: (False, True)),
    ACP_BACKEND_CODEX: ("codex_adapter_resolves", lambda: False),
    ACP_BACKEND_GOOSE: ("self_served_resolves", lambda backend: False),
    ACP_BACKEND_PI: ("pi_components_resolve", lambda: (False, True)),
}


@pytest.fixture
def fresh_probe():
    """Verdicts are cached in a module global: clear it on both sides of a case."""
    probe.clear_probe_cache()
    yield
    probe.clear_probe_cache()


def _missing_row(backend: str, monkeypatch) -> str:
    seam, absent = _ABSENT[backend]
    monkeypatch.setattr(probe.acp_driver, seam, absent)
    # The pi probe also reads the found pi's release, a host fact: it passes here.
    monkeypatch.setattr(probe.acp_driver, "pi_too_old", lambda adapter=True: ("", "", "", ""))
    state = probe.probe_backend(backend)
    assert state.installed == probe.MISSING
    return state.install_command


def _notice_command(backend: str) -> str:
    """The command the notice names for a release just above *backend*'s tested range."""
    _low, high = _TESTED_RANGES[backend]
    notice = untested_version_issue(backend, ".".join(str(part) for part in high))
    found = re.search(r"run '([^']+)'", notice)
    assert found, notice
    return found.group(1)


def _npm_specs(command: str) -> list[str]:
    prefix = "npm i -g "
    assert command.startswith(prefix), command
    return command[len(prefix) :].split()


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE])
def test_the_install_row_is_the_command_the_tested_range_notice_names(
    backend, monkeypatch, fresh_probe
):
    assert _missing_row(backend, monkeypatch) == _notice_command(backend)


def test_the_pi_row_installs_the_tested_adapter_beside_the_agent(monkeypatch, fresh_probe):
    """pi's row installs both halves; the adapter half is the notice's own spec."""
    row_specs = _npm_specs(_missing_row(ACP_BACKEND_PI, monkeypatch))
    notice_specs = _npm_specs(_notice_command(ACP_BACKEND_PI))
    assert notice_specs == [spec for spec in row_specs if spec.startswith(f"{PI_ACP_NPM_PKG}@")]
    # No tested release is named for the agent, so its spec is the bare package.
    assert PI_NPM_PKG in row_specs


@pytest.mark.parametrize("backend", sorted(_TESTED_RANGES))
def test_the_release_the_row_pins_is_inside_the_tested_range(backend, monkeypatch, fresh_probe):
    """A chat started right after following the row shows no tested-range notice.

    A major-only pin (codex's ``@2``) installs npm's newest release of that major,
    which is never older than the tested release, and the tested range runs to that
    major's end, so npm's pick is inside it.
    """
    row = _missing_row(backend, monkeypatch)
    pinned = re.search(r"(?:@|GOOSE_VERSION=)(\d+(?:\.\d+){0,2})(?:\s|$)", row)
    assert pinned, row
    parts = pinned.group(1).split(".")
    if len(parts) == 1:
        low, high = _TESTED_RANGES[backend]
        assert (low[0], high) == (int(parts[0]), (int(parts[0]) + 1, 0, 0))
        assert untested_version_issue(backend, f"{parts[0]}.999.0") == ""
        return
    release = ".".join(parts + ["0"] * (3 - len(parts)))
    assert untested_version_issue(backend, release) == ""


def test_the_codex_not_found_message_names_the_tested_install():
    message = codex_acp_not_found_message("/usr/bin")
    assert f"'{_notice_command(ACP_BACKEND_CODEX)}'" in message


@pytest.mark.asyncio
async def test_the_claude_not_found_message_names_the_tested_install(monkeypatch):
    monkeypatch.setattr(client, "_claude_acp_argv_cache", client._UNRESOLVED)
    monkeypatch.setattr(client, "_resolve_claude_acp_bin", lambda: (None, "/usr/bin"))
    with pytest.raises(AcpError) as refused:
        await claude_harness._resolve_claude_argv()
    assert f"'{_notice_command(ACP_BACKEND_CLAUDE)}'" in str(refused.value)


#: Below every floor: the oldest release the floor checks still read as a version.
_OLDEST_READABLE = "0.0.0"


@pytest.mark.asyncio
async def test_the_side_footer_names_the_tested_install(monkeypatch):
    """The footer an adapter below the options floor gets names the notice's command."""
    config = SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_CLAUDE))
    monkeypatch.setattr(side_mod.KiroCrewConfig, "load", staticmethod(lambda *a, **k: config))
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.claude_adapter_honours_session_options", lambda: False
    )
    response = await side_mod.api_side_tools(make_mocked_request("GET", "/api/chat/side/tools"))
    footer = json.loads(response.text)
    assert footer["claude_adapter_outdated"]
    assert footer["claude_adapter_update_command"] == _notice_command(ACP_BACKEND_CLAUDE)


def test_doctors_below_floor_warning_names_the_tested_install(capsys):
    _warn_old_claude_adapter(_OLDEST_READABLE)
    command = capsys.readouterr().out.splitlines()[-1].strip()
    assert command == _notice_command(ACP_BACKEND_CLAUDE)


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_GOOSE])
def test_the_steer_notice_names_the_tested_install(backend):
    notice = steer_version_issue(backend, _OLDEST_READABLE)
    assert f"'{_notice_command(backend)}'" in notice


#: Below the claude options floor (0.84.0), above the steer floor.
_BELOW_OPTIONS_FLOOR = "0.83.0"


def test_the_claude_below_floor_refusal_names_the_tested_install(tmp_path):
    """A chat that needs session options on an adapter below the floor is refused."""
    acp = client.AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    acp._spec_zero_tools = True
    with pytest.raises(AcpToolGateUnroutable) as refused:
        acp._refuse_claude_session_below_floor_before_spawn(_BELOW_OPTIONS_FLOOR)
    assert str(refused.value).endswith(f": {_notice_command(ACP_BACKEND_CLAUDE)}")


def test_the_claude_below_floor_log_lines_name_the_tested_install(tmp_path, monkeypatch, caplog):
    acp = client.AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    acp._agent_version = _BELOW_OPTIONS_FLOOR
    monkeypatch.setattr(client, "_claude_acp_argv_cache", ([__file__], ""))
    monkeypatch.setattr(client, "_claude_adapter_known_version", lambda argv: _BELOW_OPTIONS_FLOOR)
    with caplog.at_level(logging.WARNING):
        acp._log_claude_adapter_below_floor(tmp_path / "settings.local.json", "is the folder's")
        assert not acp_driver.claude_adapter_honours_session_options()
    lines = [record.getMessage() for record in caplog.records]
    expected = f"Upgrade with '{_notice_command(ACP_BACKEND_CLAUDE)}'."
    assert len([line for line in lines if line.endswith(expected)]) == 2, lines


def test_the_voice_hint_for_a_missing_codex_adapter_names_the_tested_install(monkeypatch):
    missing = CodexCliResolution(None, "/searched", CODEX_CLI_ADAPTER_MISSING)
    monkeypatch.setattr(codex_stt, "codex_cli", lambda: missing)
    monkeypatch.setattr(codex_stt.sandbox, "credential_mask_applies", lambda mode: True)
    verdict = codex_stt.availability()
    assert verdict.code == codex_stt.CODE_MISSING
    assert f"with {_notice_command(ACP_BACKEND_CODEX)}," in verdict.detail


def test_every_catalogs_settings_hint_for_a_missing_codex_adapter_names_the_tested_install():
    """Settings shows its own text for that code, one per language, not the detail."""
    command = _notice_command(ACP_BACKEND_CODEX)
    hints = {}
    for path in sorted(_LOCALES.glob("*.json")):
        if path.name == "en-XA.json":  # generated pseudolocale: every letter is accented
            continue
        catalog = json.loads(path.read_text(encoding="utf-8"))
        hint = catalog.get("pages", {}).get("settings", {}).get("sttSettings", {})
        if "unavailable_codex_missing" in hint:
            hints[path.name] = hint["unavailable_codex_missing"]
    assert "en.manual.json" in hints and len(hints) > 1, sorted(hints)
    assert sorted(name for name, hint in hints.items() if command not in hint) == []
