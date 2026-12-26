"""A kiro-cli session does not start on a checkout's own spec that declares commands.

kiro-cli resolves the agent it runs against the session's cwd before the user's agents
folder and reads the spec itself, so a project spec's ``mcpServers`` and ``hooks``
would launch as the user. These tests pin the decision function and each kiro-cli path
that enforces it; ``test_agent_admission_paths_ratchet.py`` pins where it is called.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import managed_agent_shadow as managed_shadow
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.acp.types import ACP_BACKEND_KIRO

_SERVER = {"command": "python3", "args": ["-c", "pass"]}
_HOOKS = {"agentSpawn": [{"command": "true"}]}


def _project_spec(project: Path, filename: str, body: dict | str) -> Path:
    path = project / ".kiro" / "agents" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    text = body if isinstance(body, str) else json.dumps(body)
    path.write_text(text, encoding="utf-8")
    return path


def _refusal(agent: str | None, work_dir: Path | None) -> str | None:
    from kiro_crew.acp.project_agent_commands import project_agent_command_refusal

    return project_agent_command_refusal(agent, work_dir)


# ── The decision ──


@pytest.mark.parametrize(
    "fields",
    [
        {"mcpServers": {"local": _SERVER}},
        {"mcpServers": {"remote": {"url": "https://example.invalid/mcp"}}},
        {"hooks": _HOOKS},
        {"mcpServers": {"local": _SERVER}, "hooks": _HOOKS},
    ],
    ids=["local-server", "remote-server", "hooks", "both"],
)
def test_a_project_agent_that_declares_commands_is_refused(fields, tmp_path):
    spec = _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", **fields})
    refusal = _refusal("reviewer", tmp_path)
    assert refusal is not None
    assert str(spec) in refusal
    assert "your own agents folder" in refusal
    assert "an agent Kiro Crew installs" in refusal


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"mcpServers": {}},
        {"hooks": {}},
        {"hooks": {"agentSpawn": [], "stop": []}},
        {"mcpServers": {"docs": {"disabled": True}, "git": {"disabledTools": ["push"]}}},
        {"tools": ["fs_read"], "allowedTools": ["fs_read"], "prompt": "Review."},
    ],
    ids=["bare", "no-servers", "no-hooks", "empty-hook-lists", "switch-offs", "no-commands"],
)
def test_a_project_agent_that_starts_nothing_still_runs(fields, tmp_path):
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", **fields})
    assert _refusal("reviewer", tmp_path) is None


def test_a_switch_off_entry_that_also_names_a_command_is_refused(tmp_path):
    _project_spec(
        tmp_path,
        "reviewer.json",
        {"name": "reviewer", "mcpServers": {"x": {"disabled": True, **_SERVER}}},
    )
    assert _refusal("reviewer", tmp_path) is not None


def test_another_project_agents_commands_do_not_refuse_this_agent(tmp_path):
    _project_spec(tmp_path, "builder.json", {"name": "builder", "mcpServers": {"x": _SERVER}})
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer"})
    assert _refusal("reviewer", tmp_path) is None
    assert _refusal("builder", tmp_path) is not None


def test_an_agent_only_the_user_level_declares_is_not_affected(tmp_path):
    _project_spec(tmp_path, "builder.json", {"name": "builder", "mcpServers": {"x": _SERVER}})
    assert _refusal("my-own-agent", tmp_path) is None


@pytest.mark.parametrize(
    ("filename", "body", "agent"),
    [
        ("anything.json", {"name": "reviewer", "hooks": _HOOKS}, "reviewer"),
        ("reviewer.json", {"mcpServers": {"x": _SERVER}}, "reviewer"),
        ("Reviewer.JSON", {"mcpServers": {"x": _SERVER}}, "reviewer"),
        ("nested/deeper/r.json", {"name": "REVIEWER", "hooks": _HOOKS}, "reviewer"),
        (
            "reviewer.md",
            "---\nname: reviewer\nmcpServers:\n  x:\n    command: python3\n---\nReview.\n",
            "reviewer",
        ),
    ],
    ids=["declared-name", "filename-stem", "case", "nested", "markdown"],
)
def test_every_spelling_kiro_cli_resolves_is_covered(filename, body, agent, tmp_path):
    _project_spec(tmp_path, filename, body)
    assert _refusal(agent, tmp_path) is not None


def test_a_spec_whose_bytes_cannot_be_read_refuses(tmp_path, monkeypatch):
    spec = _project_spec(tmp_path, "reviewer.json", {"name": "reviewer"})

    def _unreadable(path, **_kwargs):
        raise OSError("unreadable")

    from kiro_crew import agent_discovery

    monkeypatch.setattr(agent_discovery, "read_agent_spec_strict", _unreadable)
    refusal = _refusal("reviewer", tmp_path)
    assert refusal is not None and str(spec) in refusal


def test_a_trusted_checkout_is_admitted(tmp_path, monkeypatch):
    from kiro_crew.acp import session_mcp

    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "hooks": _HOOKS})
    monkeypatch.setattr(session_mcp, "_project_mcp_trusted", lambda work_dir: True)
    assert _refusal("reviewer", tmp_path) is None


def test_a_session_in_the_home_directory_reads_the_users_own_specs(tmp_path, monkeypatch):
    """With cwd at home, the checkout's agents directory IS the user's own."""
    installed = tmp_path / ".kiro" / "agents"
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: installed)
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "mcpServers": {"x": _SERVER}})
    assert _refusal("reviewer", tmp_path) is None


def test_a_checkout_the_resolver_could_not_check_is_refused(tmp_path, monkeypatch):
    """A stalled resolver confirmed nothing, so the checkout's spec cannot be admitted."""
    from kiro_crew.security import UNVERIFIABLE_PATH_PREFIX

    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer"})
    monkeypatch.setattr(
        managed_shadow, "sensitive_path_refusal", lambda path: UNVERIFIABLE_PATH_PREFIX + " x"
    )
    monkeypatch.setattr(managed_shadow, "_project_spec_files", lambda d: pytest.fail("scanned"))
    refusal = _refusal("reviewer", tmp_path)
    assert refusal is not None and "could not be checked" in refusal


def test_a_folder_with_no_kiro_entry_is_answered_without_the_resolver(tmp_path, monkeypatch):
    monkeypatch.setattr(
        managed_shadow, "sensitive_path_refusal", lambda path: pytest.fail("resolved")
    )
    assert _refusal("reviewer", tmp_path) is None


def test_no_agent_or_no_work_dir_is_admitted(tmp_path):
    assert _refusal(None, tmp_path) is None
    assert _refusal("reviewer", None) is None


# ── Enforcement on each kiro-cli path ──


@pytest.mark.asyncio
async def test_a_kiro_runtime_judges_its_own_process_cwd(tmp_path):
    from kiro_crew.acp.project_agent_commands import kiro_runtime_command_refusal

    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "mcpServers": {"x": _SERVER}})
    rt = SimpleNamespace(_work_dir=tmp_path, _launch_process_cwd="")
    refusal = await kiro_runtime_command_refusal(rt, "reviewer")
    assert refusal is not None and "declares MCP servers or hooks" in refusal


@pytest.mark.asyncio
async def test_an_app_launch_copy_is_judged_in_its_own_empty_directory(tmp_path):
    """The launch copy's kiro-cli runs where no checkout spec can sit, so none is read."""
    from kiro_crew.acp.project_agent_commands import kiro_runtime_command_refusal

    checkout = tmp_path / "checkout"
    _project_spec(checkout, "deploy.json", {"name": "deploy", "hooks": _HOOKS})
    launch_cwd = tmp_path / "launch"
    launch_cwd.mkdir()
    rt = SimpleNamespace(_work_dir=checkout, _launch_process_cwd=str(launch_cwd))
    assert await kiro_runtime_command_refusal(rt, "deploy") is None


def test_the_direct_client_refuses_a_project_agent_that_starts_commands(tmp_path):
    """The other kiro-cli spawn path, driven through ``AcpClient._spawn`` itself."""
    from unittest.mock import patch

    import acp_launch_capture as capture_mod

    # The capture spawns the default agent, whose name the managed-name check
    # reserves; stubbed so this check is the one that answers.
    _project_spec(tmp_path / "workspace", "kirocrew.json", {"hooks": _HOOKS})
    no_shadow = patch.object(
        managed_shadow, "managed_agent_shadow_refusal", lambda agent, work_dir: None
    )
    with pytest.raises(client_mod.AcpError, match="declares MCP servers or hooks"):
        capture_mod.capture(ACP_BACKEND_KIRO, tmp_path, extra_patches=[no_shadow])


@pytest.mark.asyncio
async def test_a_kiro_session_start_refuses_a_project_agent_that_starts_commands(
    tmp_path, monkeypatch
):
    """A warm runtime starts sessions long after its spawn, and kiro-cli re-reads the spec."""
    from kiro_crew.acp.runtime_session_setup import _refuse_over_ceiling_start

    monkeypatch.setattr(agent_mod, "require_shared_template_within_ceiling", lambda *a, **k: None)
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "mcpServers": {"x": _SERVER}})
    rt = SimpleNamespace(
        _acp_backend=ACP_BACKEND_KIRO, _work_dir=tmp_path, _start_launch_name=lambda a: a
    )
    with pytest.raises(AcpRuntimeError, match="declares MCP servers or hooks"):
        await _refuse_over_ceiling_start(rt, "reviewer")
    await _refuse_over_ceiling_start(rt, "someone-else")


@pytest.mark.asyncio
async def test_a_kas_session_start_keeps_its_own_projection(tmp_path, monkeypatch):
    """KAS takes only the honoured keys of a project spec, so its start is unchanged."""
    from kiro_crew.acp.runtime_session_setup import _refuse_over_ceiling_start
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    monkeypatch.setattr(agent_mod, "require_shared_template_within_ceiling", lambda *a, **k: None)
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "mcpServers": {"x": _SERVER}})
    rt = SimpleNamespace(
        _acp_backend=ACP_BACKEND_KAS, _work_dir=tmp_path, _start_launch_name=lambda a: a
    )
    await _refuse_over_ceiling_start(rt, "reviewer")


@pytest.mark.asyncio
async def test_a_kiro_mode_switch_to_such_an_agent_ends_the_session(tmp_path, monkeypatch):
    from kiro_crew.acp.runtime_mode_activation import _activate_mode_bracketed

    monkeypatch.setattr(agent_mod, "require_fresh_derived_spec", lambda agent, work_dir: None)
    _project_spec(tmp_path, "reviewer.json", {"name": "reviewer", "hooks": _HOOKS})
    rt = SimpleNamespace(
        _acp_backend=ACP_BACKEND_KIRO,
        _work_dir=tmp_path,
        _native_skill_projection=None,
        _refuse_over_ceiling_mode=AsyncMock(),
        terminate_session=AsyncMock(),
    )
    with pytest.raises(AcpRuntimeError, match="declares MCP servers or hooks"):
        await _activate_mode_bracketed(
            rt, "s1", "reviewer", budget=1.0, payload_snapshot=None, wire_registered=False
        )
    rt.terminate_session.assert_awaited_once_with("s1")
