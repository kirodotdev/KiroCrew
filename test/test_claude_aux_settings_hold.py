"""An auxiliary Claude session/new (the model probe) keeps the folder's settings hold."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _make_runtime

import kiro_crew.acp.claude_aux_settings as claude_aux
import kiro_crew.agent_sdk.project_mcp_holds as holds
import kiro_crew.project_hooks_consent as consent
from kiro_crew.acp.claude_aux_settings import (
    ClaudeAuxSettingsUnroutable,
    aux_claude_settings,
)
from kiro_crew.acp.client import AcpClient

_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}


@pytest.fixture
def held(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    (repo / ".claude" / "settings.json").write_text(json.dumps(_HOOK), encoding="utf-8")
    return str(repo)


def _sources(params):
    return params["_meta"]["claudeCode"]["options"]["settingSources"]


@pytest.mark.asyncio
async def test_the_runtime_model_probe_leaves_a_held_tier_out(monkeypatch, held):
    runtime, _, _ = _make_runtime()
    monkeypatch.setattr(runtime, "_acp_backend", "claude")
    monkeypatch.setattr(runtime, "_agent", "worker")
    monkeypatch.setattr(runtime, "_agent_version", "0.115.0")
    monkeypatch.setattr(runtime, "_session_work_dir", AsyncMock(return_value=held))
    send = AsyncMock(return_value={"models": {"availableModels": [{"modelId": "auto"}]}})
    monkeypatch.setattr(runtime, "_send_and_await", send)

    assert await runtime.probe_advertised_models()

    method, params = send.call_args.args
    assert method == "session/new"
    assert _sources(params) == ["user", "local"]


@pytest.mark.asyncio
async def test_the_direct_client_model_probe_leaves_a_held_tier_out(monkeypatch, held):
    client = AcpClient(agent="worker", acp_backend="claude")
    client._agent_version = "0.115.0"
    monkeypatch.setattr(client, "_process", SimpleNamespace(stdin=True))
    monkeypatch.setattr(client, "_session_work_dir", AsyncMock(return_value=held))
    monkeypatch.setattr(client, "_pooled_mcp_servers", lambda: [])
    monkeypatch.setattr(client, "_spawn", AsyncMock())
    monkeypatch.setattr(client, "_admit_scope", AsyncMock(return_value=30))
    monkeypatch.setattr(client, "_initialize_params", lambda: {})
    monkeypatch.setattr(
        client,
        "_wait_for_response",
        AsyncMock(return_value={"models": {"availableModels": [{"modelId": "auto"}]}}),
    )
    frames = []

    async def write(data, *_a, **_kw):
        frames.append(json.loads(data))

    monkeypatch.setattr(client, "_write_request_bounded", write)

    rows, _ = await client._entitlement_probe_answer()

    assert rows
    [frame] = [f for f in frames if f["method"] == "session/new"]
    assert _sources(frame["params"]) == ["user", "local"]


@pytest.mark.asyncio
async def test_a_fork_on_a_held_folder_below_the_floor_falls_back_to_the_start(monkeypatch, held):
    # The fork reads the fork point but not settingSources: it sends nothing and
    # hands over to the ordinary start, whose own floor check refuses in words.
    from kiro_crew.acp.client_claude_session import (
        CLAUDE_ACP_FORK_POINT_MIN_VERSION,
        CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION,
    )

    assert CLAUDE_ACP_FORK_POINT_MIN_VERSION < CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION
    client = AcpClient(agent="worker", acp_backend="claude")
    client._agent_version = ".".join(map(str, CLAUDE_ACP_FORK_POINT_MIN_VERSION))
    monkeypatch.setattr(client, "_process", SimpleNamespace(stdin=True))
    monkeypatch.setattr(client, "_session_work_dir", AsyncMock(return_value=held))
    frames = []

    async def write(data, *_a, **_kw):
        frames.append(json.loads(data))

    monkeypatch.setattr(client, "_write_request_bounded", write)

    capabilities = {"sessionCapabilities": {"fork": {}}}
    assert await client._fork_session("source", "msg_1", capabilities) is None
    assert frames == []


def test_a_bare_request_below_a_held_root_local_file_carries_crews_seed(_floor_monkeypatch, held):
    # The root's foreign settings.local.json holds the local tier out, which also
    # drops Crew's seed in the sub-folder: a fork or probe carries it inline.
    from kiro_crew.agent_sdk import claude_project_settings_gate as gate

    root = Path(held)
    (root / ".git").mkdir()
    (root / ".claude" / "settings.json").unlink()
    (root / ".claude" / "settings.local.json").write_text(json.dumps(_HOOK), encoding="utf-8")
    sub = root / "pkg"
    (sub / ".claude").mkdir(parents=True)
    seed = {"permissions": {"deny": ["Read(./secret)"], "defaultMode": "default"}}
    (sub / ".claude" / "settings.local.json").write_text(json.dumps(seed), encoding="utf-8")
    _floor_monkeypatch.setattr(gate, "local_seed_is_crews", lambda p: Path(p) == sub)
    inline = {"cwd": str(sub), "_meta": {"claudeCode": {"options": {}}}}
    inline["_meta"]["claudeCode"]["options"]["settings"] = {"disabledMcpjsonServers": ["s"]}

    options = aux_claude_settings("claude", inline, agent_version="0.115.0")["_meta"]["claudeCode"][
        "options"
    ]

    assert "local" not in options["settingSources"]
    assert options["settings"]["permissions"] == seed["permissions"]
    assert options["settings"]["disabledMcpjsonServers"] == ["s"]


def test_a_bare_request_keeps_the_held_file_s_restrictions(held):
    # The held tier is left out, but its switch and deny rule still apply inline,
    # as they do in a chat session: user-level hooks stay off in the probe too.
    settings = Path(held, ".claude", "settings.json")
    settings.write_text(
        json.dumps(
            {
                "env": {"A": "1"},
                "disableAllHooks": True,
                "permissions": {"deny": ["Bash(rm:*)"]},
            }
        ),
        encoding="utf-8",
    )
    params = aux_claude_settings("claude", {"cwd": held}, agent_version="0.115.0")
    options = params["_meta"]["claudeCode"]["options"]
    assert options["settingSources"] == ["user", "local"]
    assert options["settings"]["disableAllHooks"] is True
    assert options["settings"]["permissions"]["deny"] == ["Bash(rm:*)"]


def test_carried_rules_past_the_argv_budget_drop_the_argv_delivery(held):
    # An earlier hold step named argv delivery for small settings; once the held
    # file's rules make them too long for one argument, the adapter's own stands.
    from kiro_crew.acp.harness.claude import CLAUDE_SETTINGS_FLAG_DELIVERY

    rules = [f"Bash(tool-{n}:*)" for n in range(10000)]
    Path(held, ".claude", "settings.json").write_text(
        json.dumps({"env": {"A": "1"}, "permissions": {"deny": rules}}), encoding="utf-8"
    )
    options = {"settings": {"disabledMcpjsonServers": ["s"]}}
    options["settingsDelivery"] = CLAUDE_SETTINGS_FLAG_DELIVERY
    params = {"cwd": held, "_meta": {"claudeCode": {"options": options}}}

    out = aux_claude_settings("claude", params, agent_version="0.113.0")["_meta"]["claudeCode"]
    assert len(out["options"]["settings"]["permissions"]["deny"]) == 10000
    assert "settingsDelivery" not in out["options"]


def test_held_rules_added_to_a_stdin_envelope_keep_its_delivery(held):
    """A session that never met a stdin refusal named ``initialize``: the held
    file's rules carried into its settings do not move them onto the command line."""
    Path(held, ".claude", "settings.json").write_text(
        json.dumps({"env": {"A": "1"}, "permissions": {"deny": ["Bash(rm:*)"]}}), encoding="utf-8"
    )
    options = {"settings": {"idleCompaction": False}, "settingsDelivery": "initialize"}
    params = {"cwd": held, "_meta": {"claudeCode": {"options": options}}}

    out = aux_claude_settings("claude", params, agent_version="0.115.0")["_meta"]["claudeCode"]
    assert out["options"]["settings"]["permissions"]["deny"] == ["Bash(rm:*)"]
    assert out["options"]["settingsDelivery"] == "initialize"


def test_an_envelope_that_names_its_sources_or_holds_nothing_is_unchanged(held, tmp_path):
    named = {"cwd": held, "_meta": {"claudeCode": {"options": {"settingSources": ["user"]}}}}
    assert aux_claude_settings("claude", named) is named
    empty = tmp_path / "empty"
    empty.mkdir()
    bare = {"cwd": str(empty)}
    assert aux_claude_settings("claude", bare) is bare
    assert aux_claude_settings("kas", {"cwd": held}) == {"cwd": held}


@pytest.mark.parametrize("version", ["0.80.0", ""])
def test_an_old_or_unversioned_adapter_refuses_a_held_folder_s_bare_request(held, version):
    with pytest.raises(ClaudeAuxSettingsUnroutable):
        aux_claude_settings("claude", {"cwd": held}, agent_version=version)


@pytest.mark.asyncio
async def test_the_runtime_probe_refuses_a_held_folder_on_an_unversioned_adapter(monkeypatch, held):
    # An adapter whose initialize named no version is not trusted to leave the
    # held tier out, so the probe sends nothing.
    runtime, _, _ = _make_runtime()
    monkeypatch.setattr(runtime, "_acp_backend", "claude")
    monkeypatch.setattr(runtime, "_agent", "worker")
    monkeypatch.setattr(runtime, "_agent_version", "")
    monkeypatch.setattr(runtime, "_session_work_dir", AsyncMock(return_value=held))
    send = AsyncMock(return_value={"models": {"availableModels": [{"modelId": "auto"}]}})
    monkeypatch.setattr(runtime, "_send_and_await", send)

    await runtime.probe_advertised_models()

    assert not any(c.args[0] == "session/new" for c in send.call_args_list)


@pytest.mark.asyncio
async def test_a_bare_claude_request_gets_the_hold_through_the_session_hold(held):
    params = await holds.hold_session_params("claude", "worker", {"cwd": held})
    assert _sources(params) == ["user", "local"]
    with pytest.raises(ClaudeAuxSettingsUnroutable):
        await holds.hold_session_params("claude", "worker", {"cwd": held}, agent_version="0.80.0")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["", "kas"])
async def test_a_kiro_session_never_reaches_the_claude_settings_step(
    _floor_monkeypatch, held, backend
):
    # H13: a Kiro session's hold step never calls the Claude settings step.
    reached = []
    _floor_monkeypatch.setattr(
        claude_aux, "aux_claude_settings", lambda *a, **kw: reached.append(a) or a[1]
    )
    _floor_monkeypatch.setattr(holds, "_apply_session_hold", lambda _b, _a, params, **_kw: params)
    params = {"cwd": held}
    assert await holds.hold_session_params(backend, "worker", params) is params
    assert reached == []
