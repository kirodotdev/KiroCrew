"""KAS registry mode: a server Crew withholds that KAS starts from ``mcp.json`` itself.

With ``agent.mcp_registry_mode`` on, Crew withholds every server it did not
author from ``customAgents``. KAS still reads the global (``~/.kiro`` or
``KIRO_HOME``) and workspace ``.kiro/settings/mcp.json`` files on its own, so a
``"type": "registry"`` entry there runs whenever the profile's registry lists it.
The session notice must not tell the user such a server will not run; every other
withheld server keeps that line.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import kas_agents
from kiro_crew.acp.kas_agents import (
    NOT_RUN_REGISTRY,
    NOT_RUN_REGISTRY_IF_GOVERNED,
    WithheldOut,
)
from kiro_crew.acp.kas_settings_mcp import stamp_settings_mcp
from kiro_crew.acp.kas_withheld_notice import withheld_credentials_notice
from kiro_crew.testing.synthetic_credentials import github_classic

_NOT_RUN = "will not run"
_FROM_FILE = "KAS starts each one itself from the Kiro `mcp.json` that declares it"


def _withheld(*names: str) -> WithheldOut:
    return {n: ((), (NOT_RUN_REGISTRY,), True) for n in names}


def _write(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


@pytest.fixture
def crew_global(tmp_path, monkeypatch):
    """Kiro's global ``settings/mcp.json``, the file the reporter wrote."""
    path = tmp_path / "home" / ".kiro" / "settings" / "mcp.json"
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", path)
    monkeypatch.delenv("KIRO_HOME", raising=False)
    return path


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    return root


def _registry_file(path, **servers) -> None:
    _write(path, {"mcpServers": servers})


def _notice(withheld: WithheldOut, work_dir=None) -> str:
    """The notice the session start builds: the files read once by the stamp."""
    found: set[str] = set()
    stamp_settings_mcp([{"id": "a"}], "a", work_dir, notices=[], registry_out=found)
    return withheld_credentials_notice(withheld, from_file=found)


class TestGlobalFile:
    def test_a_registry_entry_there_is_not_told_it_will_not_run(self, crew_global):
        _registry_file(crew_global, jira={"type": "registry", "env": {"T": "v"}})
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN not in notice
        assert _FROM_FILE in notice and "• jira" in notice
        # Nothing is said about the mode or how to turn it off for that server alone.
        assert "agent.mcp_registry_mode false" not in notice

    def test_the_same_name_without_the_registry_type_keeps_todays_line(self, crew_global):
        _registry_file(crew_global, jira={"command": "j"})
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN in notice and "• jira" in notice
        assert _FROM_FILE not in notice

    def test_a_registry_entry_switched_off_there_keeps_todays_line(self, crew_global):
        _registry_file(crew_global, jira={"type": "registry", "disabled": True})
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN in notice and _FROM_FILE not in notice

    @pytest.mark.parametrize("body", [None, "{not json", '["a list"]', '{"mcpServers": []}'])
    def test_a_missing_or_unreadable_file_keeps_todays_notice(self, crew_global, body):
        if body is not None:
            _write(crew_global, body)
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN in notice and "• jira" in notice
        assert _FROM_FILE not in notice

    def test_a_directory_in_place_of_the_file_keeps_todays_notice(self, crew_global):
        crew_global.mkdir(parents=True)
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN in notice and _FROM_FILE not in notice

    def test_only_the_registry_entries_leave_the_not_run_list(self, crew_global):
        _registry_file(crew_global, jira={"type": "registry"}, gitlab={"command": "g"})
        notice = _notice(_withheld("jira", "gitlab", "other"))
        not_run, _, from_file = notice.partition(_FROM_FILE)
        assert "• gitlab" in not_run and "• other" in not_run and "• jira" not in not_run
        assert "• jira" in from_file and "• gitlab" not in from_file
        assert notice.count("MCP registry mode is on") == 1
        assert "agent.mcp_registry_mode false" in not_run

    def test_crews_own_servers_keep_their_conditional_part(self, crew_global):
        _registry_file(crew_global, **{"kirocrew-core": {"type": "registry"}})
        withheld: WithheldOut = {"kirocrew-core": ((), (NOT_RUN_REGISTRY_IF_GOVERNED,), True)}
        notice = _notice(withheld)
        assert "If your Kiro profile is registry-governed" in notice
        assert "• kirocrew-core" in notice and _FROM_FILE not in notice

    def test_a_file_entry_for_a_name_crew_does_not_withhold_adds_nothing(self, crew_global):
        _registry_file(crew_global, jira={"type": "registry"})
        assert _notice({}) == ""

    def test_a_credential_shaped_name_is_not_printed(self, crew_global):
        name = github_classic(seed=46163)
        _registry_file(crew_global, **{name: {"type": "registry"}})
        notice = _notice(_withheld(name))
        assert name.removeprefix("ghp_") not in notice and _FROM_FILE in notice


class TestKiroHomeFile:
    """KAS reads its global file under ``KIRO_HOME``, which may not be Crew's own."""

    @pytest.fixture
    def kiro_home(self, tmp_path, monkeypatch):
        home = tmp_path / "kiro-home"
        monkeypatch.setenv("KIRO_HOME", str(home))
        return home / "settings" / "mcp.json"

    def test_a_registry_entry_only_there_counts(self, crew_global, kiro_home):
        _registry_file(kiro_home, jira={"type": "registry"})
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN not in notice and _FROM_FILE in notice

    @pytest.mark.parametrize(
        "home_entry", [{"command": "j"}, {"type": "registry", "disabled": True}]
    )
    def test_its_entry_decides_a_name_both_global_files_declare(
        self, crew_global, kiro_home, home_entry
    ):
        _registry_file(crew_global, jira={"type": "registry"})
        _registry_file(kiro_home, jira=home_entry)
        notice = _notice(_withheld("jira"))
        assert _NOT_RUN in notice and _FROM_FILE not in notice


class TestWorkspaceFile:
    def test_a_registry_entry_in_the_workspace_file_counts(self, crew_global, work):
        _registry_file(work / ".kiro" / "settings" / "mcp.json", jira={"type": "registry"})
        notice = _notice(_withheld("jira"), work)
        assert _NOT_RUN not in notice and _FROM_FILE in notice

    def test_without_the_folder_the_workspace_file_is_not_read(self, crew_global, work):
        _registry_file(work / ".kiro" / "settings" / "mcp.json", jira={"type": "registry"})
        assert _NOT_RUN in _notice(_withheld("jira"))

    def test_the_workspace_entry_wins_a_shared_name(self, crew_global, work):
        """KAS takes the workspace entry over the global one, as kiro-cli does."""
        _registry_file(crew_global, jira={"type": "registry"})
        _registry_file(work / ".kiro" / "settings" / "mcp.json", jira={"command": "j"})
        notice = _notice(_withheld("jira"), work)
        assert _NOT_RUN in notice and _FROM_FILE not in notice

    def test_an_unreadable_workspace_file_still_reads_the_global_one(self, crew_global, work):
        _registry_file(crew_global, jira={"type": "registry"})
        _write(work / ".kiro" / "settings" / "mcp.json", "{not json")
        notice = _notice(_withheld("jira"), work)
        assert _NOT_RUN not in notice and _FROM_FILE in notice


def test_registry_mode_off_says_nothing(crew_global, monkeypatch, tmp_path):
    """With the mode off Crew records no registry withholding, so the file changes nothing."""
    from kas_agents_helpers import _spec

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(kas_agents, "_registry_governed", lambda: False)
    _registry_file(crew_global, jira={"type": "registry"})
    withheld: WithheldOut = {}
    kas_agents.to_client_custom_agent(
        "a",
        _spec(mcpServers={"jira": {"command": "j"}}),
        "p",
        stub_server_names=frozenset(),
        session_key="s-1",
        withheld_out=withheld,
    )
    assert withheld == {}
    assert withheld_credentials_notice(withheld) == ""


@pytest.mark.asyncio
async def test_the_session_start_reads_its_own_folders_file(crew_global, tmp_path, monkeypatch):
    """The KAS harness hands the notice the session's folder, so a registry entry in
    that folder's ``mcp.json`` is named apart, and a plain withheld server is not."""
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mcp_gateway import session_servers as session_servers_mod

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(
        session_servers_mod, "injection_server_names", lambda overlay, agent: frozenset()
    )
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(kas_agents, "_registry_governed", lambda: True)
    servers = {"jira": {"type": "registry", "command": "j"}, "gitlab": {"command": "g"}}
    spec = {"name": "a", "prompt": "p", "tools": ["*"], "mcpServers": servers}
    (agents / "a.json").write_text(json.dumps(spec), encoding="utf-8")
    folder = tmp_path / "work"
    _registry_file(folder / ".kiro" / "settings" / "mcp.json", jira={"type": "registry"})
    extras = await harness_for(ACP_BACKEND_KAS).session_extras("a", work_dir=str(folder))
    notice = extras.withheld_credentials_notice
    not_run, _, from_file = notice.partition(_FROM_FILE)
    assert "• gitlab" in not_run and "• jira" not in not_run
    assert "• jira" in from_file
