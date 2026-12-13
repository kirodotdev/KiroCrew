"""A claude session's settings reach the Claude CLI in its ``--settings`` flag.

claude-agent-acp picks how its SDK hands a session's settings to the CLI and spreads
the client's options after its pick, so a ``settingsDelivery`` the client sends wins
(``dist/v1/acp-agent.js`` and ``dist/v2/agent.js``). From 0.114.0 the adapter's own
pick is the SDK's initialize request, which starts the CLI with
``--initialize-fields=settings``; Claude Code refuses to start with that beside a
``--settings`` flag, and a launcher that ``CLAUDE_CODE_EXECUTABLE`` names may add one.

``_delivery_on_0114`` is the adapter's pick as its source states it for that release. It
is a model of the adapter, not the adapter.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp import client_claude_session
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk import project_mcp_holds as holds
from kiro_crew.project_mcp_approvals import FolderCheck, ProjectServer
from kiro_crew.project_mcp_files import CLAUDE_PROJECT_MCP_FILE

_SCHEDULER_ASKS = ["CronCreate", "CronDelete", "ScheduleWakeup"]
#: The shell, file-write and web-fetch asks every session that did not request
#: Claude's ``auto`` mode carries after them (``_CLAUDE_GATE_ASK_RULES``).
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]
_CREW_ASKS = [*_SCHEDULER_ASKS, *_GATE_ASKS]


def _delivery_on_0114(options: dict) -> str:
    """claude-agent-acp 0.114.0: ``{...cliDelivery(options.extraArgs), ...options}``.

    ``cliDelivery`` (``dist/claude-cli.js``) answers ``argv`` only when the client's
    ``extraArgs`` hold ``settings`` or name ``sdk-url``, else ``initialize``.
    """
    extra = options.get("extraArgs") or {}
    remote = any(name == "sdk-url" or name.startswith("sdk-url=") for name in extra)
    picked = "argv" if "settings" in extra or remote else "initialize"
    return options.get("settingsDelivery", picked)


def _cli_refuses_to_start(delivery: str, launcher_adds_settings: bool) -> bool:
    """Claude Code 2.1.333: "--initialize-fields=settings cannot be used with
    --settings." """
    return delivery == "initialize" and launcher_adds_settings


def _plain(tmp_path) -> AcpClient:
    return AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)


def _zero_tools(tmp_path) -> AcpClient:
    client = _plain(tmp_path)
    client._spec_zero_tools = True
    return client


def _side_chat(tmp_path) -> AcpClient:
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
    )
    client._claude_side_read_denies = ("Read(//etc/shadow)",)
    return client


def _incognito(tmp_path) -> AcpClient:
    client = _plain(tmp_path)
    client.memory_mode = "incognito"
    return client


_SHAPES = [_plain, _zero_tools, _side_chat, _incognito]


def _options(client: AcpClient) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]


@pytest.mark.parametrize("build", _SHAPES)
def test_every_envelope_starts_behind_a_launcher_that_adds_settings_on_0114(tmp_path, build):
    options = _options(build(tmp_path))
    assert not _cli_refuses_to_start(_delivery_on_0114(options), launcher_adds_settings=True)
    assert options["settingsDelivery"] == claude_mod.CLAUDE_SETTINGS_DELIVERY == "argv"


def test_the_adapter_default_on_0114_is_what_the_cli_refuses():
    """What an envelope without the key meets, so the test above cannot pass by a
    model that never refuses."""
    carried = {"settings": {"permissions": {"ask": _CREW_ASKS}}}
    assert _cli_refuses_to_start(_delivery_on_0114(carried), launcher_adds_settings=True)
    assert not _cli_refuses_to_start(_delivery_on_0114(carried), launcher_adds_settings=False)


@pytest.mark.parametrize("build", _SHAPES)
def test_no_envelope_adds_a_second_settings_carrier(tmp_path, build):
    """claude-agent-acp 0.107.x: its SDK (0.3.323 to 0.3.325) reads no
    ``settingsDelivery`` and puts ``options.settings`` in the flag, where an
    ``extraArgs`` ``settings`` would be a second copy of that argument."""
    assert "extraArgs" not in _options(build(tmp_path))


def test_a_plain_session_sends_the_key_beside_its_unchanged_settings(tmp_path):
    assert _options(_plain(tmp_path)) == {
        "settingsDelivery": "argv",
        "settings": {"permissions": {"ask": _CREW_ASKS}, "idleCompaction": False},
    }


def test_settings_past_the_argv_budget_keep_the_adapters_own_delivery(tmp_path, monkeypatch):
    """One argument that long can fail the spawn, and from 0.114.0 the adapter's own
    choice, stdin, has no such limit."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 20)
    options = _options(_plain(tmp_path))
    assert options["settings"] == {
        "permissions": {"ask": _CREW_ASKS},
        "idleCompaction": False,
    }
    assert "settingsDelivery" not in options
    assert _delivery_on_0114(options) == "initialize"


def test_naming_the_delivery_takes_a_stale_key_out_when_the_settings_grew(monkeypatch):
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 20)
    options = {"settingsDelivery": "argv", "settings": {"permissions": {"ask": ["x" * 40]}}}
    claude_mod.name_settings_delivery(options)
    assert "settingsDelivery" not in options


@pytest.mark.asyncio
async def test_a_probe_whose_hold_sends_settings_names_their_delivery(tmp_path, monkeypatch):
    """A model probe or a parking load builds no session envelope: the hold's
    ``disabledMcpjsonServers`` are the only settings it sends."""
    pending = ProjectServer(
        folder=str(tmp_path), file=CLAUDE_PROJECT_MCP_FILE, name="held", entry={}, fingerprint="f"
    )
    monkeypatch.setattr(holds, "project_hold", lambda *_a, **_kw: FolderCheck(pending=(pending,)))
    monkeypatch.setattr(holds, "unsendable_project_server", lambda *_a, **_kw: "")
    params = {"cwd": str(tmp_path), "mcpServers": []}
    result = await holds.hold_session_params(ACP_BACKEND_CLAUDE, "worker", params)
    options = result["_meta"]["claudeCode"]["options"]
    assert options == {
        "settings": {"disabledMcpjsonServers": ["held"]},
        "settingsDelivery": "argv",
    }
    assert not _cli_refuses_to_start(_delivery_on_0114(options), launcher_adds_settings=True)
    assert "_meta" not in params
