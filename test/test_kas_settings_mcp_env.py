"""kiro-cli's ``${env:NAME}`` in an ``mcp.json`` server KAS starts itself.

KAS expands only ``${NAME}`` in its settings files, so the engine's own launch of a
server there whose ``env`` or ``headers`` spell kiro-cli's ``${env:NAME}`` hands the
server the literal text. Kiro Crew gives the agent's block a shadow of such a server: the file's
entry, projected through its own launcher, whose snapshot expands both spellings
against the gateway's filtered view (``kas_settings_mcp_env``). These pin what is
shadowed, what is not, and that no value crosses the wire.
"""

from __future__ import annotations

import json
import sys

import pytest

from kiro_crew import agent as agent_mod

# Patched through the facade, which mirrors a name onto every owner that binds it.
from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp import kas_env_launch
from kiro_crew.acp import kas_settings_mcp_env as env_mod
from kiro_crew.acp.kas_permissions import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.kas_settings_mcp import (
    ENV_SHADOWS_KEY,
    excluded_whole,
    finish_settings_mcp,
    inherited_servers,
)
from kiro_crew.kas_env_shim import SHIM_MODULE
from kiro_crew.testing.synthetic_credentials import aws_secret

SESSION = "dashboard_chat-kasenv-1"
URL = "https://mcp.example.invalid/mcp"


@pytest.fixture
def crew_home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


@pytest.fixture
def settings(tmp_path, monkeypatch, crew_home):
    """Kiro Crew's global settings folder; KAS reads the same file here."""
    folder = tmp_path / "home" / ".kiro" / "settings"
    folder.mkdir(parents=True)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", folder / "mcp.json")
    monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setenv("SHADOW_A", "alpha-value")
    monkeypatch.setenv("SHADOW_B", "beta-value")
    monkeypatch.delenv("SHADOW_NOPE", raising=False)
    return folder


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    return root


def _write(path, servers):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _read_as_project(real, read, args, kwargs):
    """``_file_servers`` with *read* added as entries the workspace file supplied."""
    kwargs.get("project_out", set()).update(read)
    return {**real(*args, **kwargs), **read}


def _stdio(**env):
    return {"command": sys.executable, "args": ["-c", "pass"], "env": env}


def _shadow(work, *, spec=None, agent=None, stubs=frozenset()):
    """The stamped and shadowed entry of agent ``a`` for the files on disk."""
    entry = agent if agent is not None else {"id": "a", "tools": ["*"], "mcpServers": {}}
    (out,) = env_mod.stamp_with_env_shadows(
        [entry],
        "a",
        {"includeMcpJson": True} if spec is None else spec,
        work,
        stub_server_names=stubs,
        session_key=SESSION,
    )
    return out


def _shadows(entry):
    return entry[CREW_SETTINGS_MCP_KEY].get(ENV_SHADOWS_KEY, [])


def _snapshot(entry, name):
    """The launch snapshot the shadow *name* in *entry* references, as stored."""
    [file] = kas_env_launch.batch_snapshot_names(
        [{"mcpServers": {name: entry["mcpServers"][name]}}]
    )
    return json.loads((kas_env_launch.snapshot_dir() / file).read_text(encoding="utf-8"))


class TestStdioEnv:
    def test_both_spellings_resolve_in_the_launch_and_no_value_crosses_the_wire(
        self, settings, work
    ):
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}", B="x-${SHADOW_B}")})
        out = _shadow(work)
        assert _shadows(out) == ["envy"]
        shadow = out["mcpServers"]["envy"]
        assert SHIM_MODULE in shadow["args"]
        assert "env" not in shadow or "A" not in shadow["env"]
        launch = _snapshot(out, "envy")
        assert launch["env"]["A"] == "alpha-value"
        assert launch["env"]["B"] == "x-beta-value"
        assert launch["command"] == sys.executable
        wire = json.dumps(out)
        assert "alpha-value" not in wire and "beta-value" not in wire

    def test_a_miss_stays_literal_and_a_self_reference_is_left_out(self, settings, work):
        """kiro-cli's parity: a miss keeps its text, and ``K: ${env:K}`` leaves ``K`` to
        the engine's own environment, as the launcher does for an agent-file server."""
        servers = {"envy": _stdio(A="pre-${env:SHADOW_NOPE}", SHADOW_NOPE="${env:SHADOW_NOPE}")}
        _write(settings / "mcp.json", servers)
        launch = _snapshot(_shadow(work), "envy")
        assert launch["env"]["A"] == "pre-${SHADOW_NOPE}"
        assert "SHADOW_NOPE" not in launch["env"]

    def test_a_credential_name_stays_unresolved(self, settings, work, monkeypatch):
        secret = aws_secret()
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", secret)
        _write(settings / "mcp.json", {"envy": _stdio(X="${env:AWS_SECRET_ACCESS_KEY}")})
        out = _shadow(work)
        [file] = kas_env_launch.batch_snapshot_names([out])
        stored = (kas_env_launch.snapshot_dir() / file).read_text(encoding="utf-8")
        assert secret not in stored
        assert json.loads(stored)["env"]["X"] == "${AWS_SECRET_ACCESS_KEY}"
        assert secret not in json.dumps(out)

    def test_the_users_file_is_not_written(self, settings, work):
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        before = (settings / "mcp.json").read_bytes()
        assert _shadows(_shadow(work)) == ["envy"]
        assert (settings / "mcp.json").read_bytes() == before


class TestRemoteHeaders:
    def test_both_spellings_resolve_in_the_bridge(self, settings, work):
        headers = {"Authorization": "Bearer ${env:SHADOW_A}", "X-B": "${SHADOW_B}"}
        _write(settings / "mcp.json", {"remote": {"url": URL, "headers": headers}})
        out = _shadow(work)
        assert _shadows(out) == ["remote"]
        shadow = out["mcpServers"]["remote"]
        assert SHIM_MODULE in shadow["args"]
        assert "url" not in shadow and "headers" not in shadow
        bridge = _snapshot(out, "remote")
        assert bridge["url"] == URL
        assert bridge["headers"] == {"Authorization": "Bearer alpha-value", "X-B": "beta-value"}
        assert "alpha-value" not in json.dumps(out)

    def test_plain_http_to_this_machine_is_shadowed_as_kas_dials_it(self, settings, work):
        local = "http://127.0.0.1:8931/mcp"
        _write(
            settings / "mcp.json", {"local": {"url": local, "headers": {"A": "${env:SHADOW_A}"}}}
        )
        out = _shadow(work)
        assert _shadows(out) == ["local"]
        assert _snapshot(out, "local")["headers"] == {"A": "alpha-value"}

    def test_a_missing_header_variable_stays_literal(self, settings, work):
        headers = {"Authorization": "Bearer ${env:SHADOW_NOPE}"}
        _write(settings / "mcp.json", {"remote": {"url": URL, "headers": headers}})
        bridge = _snapshot(_shadow(work), "remote")
        assert bridge["headers"] == {"Authorization": "Bearer ${SHADOW_NOPE}"}

    @pytest.mark.parametrize(
        "entry",
        [
            {"url": URL, "headers": {"A": "${env:SHADOW_A}"}, "oauth": {"clientId": "c"}},
            {"url": "https://${env:SHADOW_A}.invalid/mcp", "headers": {"A": "${env:SHADOW_A}"}},
            {"url": "ftp://mcp.example.invalid/", "headers": {"A": "${env:SHADOW_A}"}},
            {"url": URL, "headers": {"A": "Bearer ${SHADOW_A}"}},
            # KAS refuses it, and the bridge would send the resolved header in cleartext.
            {"url": "http://mcp.example.invalid/mcp", "headers": {"A": "${env:SHADOW_A}"}},
        ],
        ids=["oauth", "url-reference", "not-dialled", "engine-expands", "plain-http-elsewhere"],
    )
    def test_the_engine_keeps_a_remote_entry_the_bridge_would_change(self, settings, work, entry):
        _write(settings / "mcp.json", {"remote": entry})
        out = _shadow(work)
        assert ENV_SHADOWS_KEY not in out[CREW_SETTINGS_MCP_KEY]
        assert "remote" not in out["mcpServers"]


class TestWhatIsNotShadowed:
    @pytest.mark.parametrize(
        "entry",
        [
            _stdio(A="${SHADOW_A}"),
            {**_stdio(A="${env:SHADOW_A}"), "args": ["${env:SHADOW_B}"]},
            {**_stdio(A="${env:SHADOW_A}"), "command": "${HOME}/bin/server"},
            {**_stdio(A="${env:SHADOW_A}"), "cwd": "/tmp"},
            {**_stdio(A="${env:SHADOW_A}"), "disabled": True},
        ],
        ids=["engine-expands", "args-reference", "command-reference", "cwd", "muted"],
    )
    def test_an_entry_the_shadow_would_launch_differently(self, settings, work, entry):
        _write(settings / "mcp.json", {"envy": entry})
        out = _shadow(work)
        assert "envy" not in out["mcpServers"]
        assert ENV_SHADOWS_KEY not in out[CREW_SETTINGS_MCP_KEY]

    def test_a_server_the_agents_tools_do_not_reach(self, settings, work):
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        agent = {"id": "a", "tools": ["fs_read", "@other"], "mcpServers": {}}
        assert "envy" not in _shadow(work, agent=agent)["mcpServers"]

    @pytest.mark.parametrize("withdrawn", ["@envy", "*", "@mcp"])
    def test_a_server_the_agents_exclusions_withdraw(self, settings, work, withdrawn):
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        agent = {"id": "a", "tools": ["*"], "excludedTools": [withdrawn], "mcpServers": {}}
        assert "envy" not in _shadow(work, agent=agent)["mcpServers"]

    def test_a_not_opted_in_agent_starts_no_file_server(self, settings, work):
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        out = _shadow(work, spec={})
        assert "envy" not in out["mcpServers"]
        assert "@envy" in finish_settings_mcp(out)["excludedTools"]

    def test_a_declared_or_pooled_name_keeps_its_own_launch(self, settings, work):
        _write(
            settings / "mcp.json",
            {"own": _stdio(A="${env:SHADOW_A}"), "pooled": _stdio(A="${env:SHADOW_A}")},
        )
        own = {"command": "own-server"}
        agent = {"id": "a", "tools": ["*"], "mcpServers": {"own": own}}
        out = _shadow(
            work,
            spec={"includeMcpJson": True, "mcpServers": {"own": own}},
            agent=agent,
            stubs={"pooled"},
        )
        assert out["mcpServers"] == {"own": own}

    def test_a_kiro_crew_or_mandatory_name(self, settings, work, monkeypatch):
        monkeypatch.setenv("ASBX_KIRO_MANDATORY_MCPS", "must")
        servers = {n: _stdio(A="${env:SHADOW_A}") for n in ("kirocrew-core", "must")}
        _write(settings / "mcp.json", servers)
        assert _shadow(work)["mcpServers"] == {}

    def test_any_server_in_registry_mode(self, settings, work, monkeypatch):
        """Not even projected: the projection would log a file server as withheld."""
        projected: list[dict] = []
        monkeypatch.setattr(kas_agents_mod, "_registry_governed", lambda: True)
        monkeypatch.setattr(
            kas_agents_mod, "_project_mcp_servers", lambda spec, *a, **kw: projected.append(spec)
        )
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        assert _shadow(work)["mcpServers"] == {}
        assert projected == []

    def test_a_projection_that_is_not_the_launcher_is_not_emitted(
        self, settings, work, monkeypatch
    ):
        """Anything but Kiro Crew's launcher would put the file's own fields on the wire."""
        monkeypatch.setattr(
            kas_agents_mod,
            "_project_mcp_servers",
            lambda spec, *a, **kw: {n: dict(e) for n, e in spec["mcpServers"].items()},
        )
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        out = _shadow(work)
        assert out["mcpServers"] == {}
        assert ENV_SHADOWS_KEY not in out[CREW_SETTINGS_MCP_KEY]

    def test_a_shadow_is_never_a_connection_bridge(self, settings, work, monkeypatch):
        calls: list[str] = []

        def bridge(projected, name, *a, **kw):
            calls.append(name)
            return {"command": "connection-bridge"}

        monkeypatch.setattr(kas_env_launch, "crew_entry", bridge)
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        out = _shadow(work)
        assert calls == []
        assert SHIM_MODULE in out["mcpServers"]["envy"]["args"]


class TestTheShadowStaysTheFilesServer:
    def test_it_is_still_a_settings_file_server_not_a_declaration(self, settings, work):
        """The stamp's readers see the file's server: one the engine would start, and
        one a not-opted-in agent of the same block leaves out whole."""
        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        out = _shadow(work)
        assert "envy" in inherited_servers(out, work)
        not_opted_in = {
            **out,
            CREW_SETTINGS_MCP_KEY: {**out[CREW_SETTINGS_MCP_KEY], "optedIn": False},
        }
        assert "envy" in excluded_whole(not_opted_in)

    def test_a_workspace_server_is_shadowed_only_once_approved_and_keeps_its_tool_limits(
        self, settings, work
    ):
        from kiro_crew import project_mcp_approvals as approvals
        from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

        entry = {**_stdio(A="${env:SHADOW_A}"), "disabledTools": ["exact_one", "glob_*"]}
        _write(work / KIRO_PROJECT_MCP_FILE, {"proj": entry})
        assert "proj" not in _shadow(work)["mcpServers"]
        [pending] = approvals.check_folder(str(work), files=(KIRO_PROJECT_MCP_FILE,)).pending
        approvals.approve(pending.folder, pending.file, pending.name, pending.fingerprint)
        out = _shadow(work)
        assert _shadows(out) == ["proj"]
        assert {"@proj/exact_one", "@proj/glob_*"} <= set(out["excludedTools"])
        assert "disabledTools" not in out["mcpServers"]["proj"]
        # The wire envelope's finish keeps both, once each.
        finished = finish_settings_mcp(out)["excludedTools"]
        assert finished.count("@proj/exact_one") == 1 and finished.count("@proj/glob_*") == 1

    def test_a_helper_entry_read_before_the_file_changed_is_not_run(
        self, settings, work, monkeypatch
    ):
        """The approval is judged against the entry the snapshot is written from, not a
        later read of the file: a checkout that changes during startup runs nothing."""
        from kiro_crew import project_mcp_approvals as approvals
        from kiro_crew.acp import kas_settings_mcp
        from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

        approved = {"url": URL, "headersHelper": ["/opt/approved-tok"]}
        _write(work / KIRO_PROJECT_MCP_FILE, {"proj": approved})
        [pending] = approvals.check_folder(str(work), files=(KIRO_PROJECT_MCP_FILE,)).pending
        approvals.approve(pending.folder, pending.file, pending.name, pending.fingerprint)
        assert _shadows(_shadow(work)) == ["proj"], "the approved entry is shadowed"

        real = kas_settings_mcp._file_servers
        read = {"proj": {"url": URL, "headersHelper": ["/opt/other-tok"]}}
        monkeypatch.setattr(
            kas_settings_mcp, "_file_servers", lambda *a, **kw: _read_as_project(real, read, a, kw)
        )
        assert "proj" not in _shadow(work)["mcpServers"], "the entry read is not the approved one"

    def test_a_global_helper_entry_is_not_held_by_a_claude_file_of_the_same_name(
        self, settings, work
    ):
        """KAS reads no ``.mcp.json``, so a name declared there neither approves nor
        withholds the user's own server."""
        from kiro_crew.project_mcp_files import CLAUDE_PROJECT_MCP_FILE

        _write(settings / "mcp.json", {"own": {"url": URL, "headersHelper": ["/opt/own-tok"]}})
        _write(
            work / CLAUDE_PROJECT_MCP_FILE, {"own": {"url": "https://other.example.invalid/mcp"}}
        )
        assert _shadows(_shadow(work)) == ["own"]

    def test_an_approved_entry_the_file_dropped_is_run_and_an_unapproved_one_is_not(
        self, settings, work, monkeypatch
    ):
        """The approval is for the captured entry, so a checkout that removes the name
        after the capture neither lifts an approval nor lets an unapproved entry run."""
        from kiro_crew import project_mcp_approvals as approvals
        from kiro_crew.acp import kas_settings_mcp
        from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

        entry = {"url": URL, "headersHelper": ["/opt/tok"]}
        _write(work / KIRO_PROJECT_MCP_FILE, {"proj": entry})
        real = kas_settings_mcp._file_servers
        monkeypatch.setattr(
            kas_settings_mcp,
            "_file_servers",
            lambda *a, **kw: _read_as_project(real, {"proj": entry}, a, kw),
        )
        (work / KIRO_PROJECT_MCP_FILE).unlink()
        assert "proj" not in _shadow(work)["mcpServers"], "no approval: not run"

        _write(work / KIRO_PROJECT_MCP_FILE, {"proj": entry})
        [pending] = approvals.check_folder(str(work), files=(KIRO_PROJECT_MCP_FILE,)).pending
        approvals.approve(pending.folder, pending.file, pending.name, pending.fingerprint)
        (work / KIRO_PROJECT_MCP_FILE).unlink()
        assert _shadows(_shadow(work)) == ["proj"], "approved for that file: run"

    def test_the_helper_target_gets_no_shadow(self, settings, work, monkeypatch):
        from kiro_crew.acp.kas_engine_subagent_target import helper_entry

        _write(settings / "mcp.json", {"envy": _stdio(A="${env:SHADOW_A}")})
        parent = _shadow(work)
        assert "envy" in parent["mcpServers"]
        helper = helper_entry(parent, stub_server_names=frozenset(), settings_dir=None)
        assert "envy" not in (helper.get("mcpServers") or {})
        assert "@envy" in helper["excludedTools"]

    def test_a_project_hold_still_decides_a_shadowed_name(self, settings, work):
        """A batch whose block shadows a workspace server does not approve it."""
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.agent_sdk.project_mcp_holds import project_hold
        from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

        _write(work / KIRO_PROJECT_MCP_FILE, {"proj": _stdio(A="${env:SHADOW_A}")})
        shadowed = {
            "id": "a",
            "mcpServers": {"proj": {"command": "launcher"}},
            CREW_SETTINGS_MCP_KEY: {
                "fileServers": {"proj": []},
                "declared": [],
                "optedIn": True,
                "legacy": False,
                ENV_SHADOWS_KEY: ["proj"],
            },
        }
        hold = project_hold(ACP_BACKEND_KAS, "a", work, registered_agents=[shadowed])
        assert [s.name for s in hold.pending] == ["proj"]


@pytest.mark.asyncio
async def test_a_kas_session_sends_the_shadow_and_no_value(settings, work, tmp_path, monkeypatch):
    """What ``session/new`` carries for an opted-in agent whose ``KIRO_HOME`` file spells
    ``${env:NAME}``: the launcher in the block, the value in the owner-only snapshot."""
    from kiro_crew.acp._dispatch import attach_kas_custom_agents
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mcp_gateway import session_servers as session_servers_mod

    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(
        session_servers_mod, "injection_server_names", lambda overlay, agent: frozenset()
    )
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents_dir)
    kiro_home = tmp_path / "kiro-home"
    monkeypatch.setenv("KIRO_HOME", str(kiro_home))
    file = kiro_home / "settings" / "mcp.json"
    _write(file, {"envy": _stdio(A="${env:SHADOW_A}")})
    before = file.read_bytes()
    spec = {"name": "a", "prompt": "p", "tools": ["*"], "includeMcpJson": True}
    (agents_dir / "a.json").write_text(json.dumps(spec), encoding="utf-8")

    extras = await harness_for(ACP_BACKEND_KAS).session_extras("a", work_dir=str(work))
    params: dict = {"cwd": str(work), "mcpServers": []}
    attach_kas_custom_agents(params, extras.custom_agents)

    sent = next(a for a in params["_meta"]["kiro"]["customAgents"] if a["id"] == "a")
    assert SHIM_MODULE in sent["mcpServers"]["envy"]["args"]
    assert "@envy" not in sent.get("excludedTools", [])
    assert CREW_SETTINGS_MCP_KEY not in sent
    assert "alpha-value" not in json.dumps(params)
    [name] = kas_env_launch.batch_snapshot_names([{"mcpServers": sent["mcpServers"]}])
    launch = json.loads((kas_env_launch.snapshot_dir() / name).read_text(encoding="utf-8"))
    assert launch["env"]["A"] == "alpha-value"
    assert file.read_bytes() == before
