"""Main's own tests for ``test_kas_projection_reuse.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import kas_env_launch
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import CUSTOM_AGENT_JOB_TOOLS
from kiro_crew.config import paths as paths_mod


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


#: A custom agent's job tools as the handshake lists them.
_CUSTOM_JOB_IDS = sorted(CUSTOM_AGENT_JOB_TOOLS)

SESSION = "dashboard_chat-projection-reuse-1"


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


def _stdio(i: int) -> dict:
    return {
        "command": sys.executable,
        "args": [f"server_{i}.py"],
        "env": {"TOKEN_VALUE": f"v-{i}-zq7Xk"},
    }


def _cp64_spec() -> dict:
    """64 declared stdio servers with an env value the wire withholds, tool globs the
    auto-approval and hook coverage match against every server, and one muted server."""
    servers = {f"s{i}": _stdio(i) for i in range(64)}
    servers["s63"]["disabled"] = True
    return {
        "name": "kirocrew",
        "prompt": "p",
        "tools": ["*"],
        "allowedTools": ["@s0/*", "@s1/read_?", "@s2/**", "@s3/tool_*"],
        "hooks": {"preToolUse": [{"matcher": "@s4/*", "command": "true"}]},
        "mcpServers": servers,
    }


def _shared_writes(monkeypatch) -> list[str]:
    written: list[str] = []
    real = kas_env_launch.atomic_write

    def counting(path, *args, **kwargs):
        written.append(os.path.basename(str(path)))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(kas_env_launch, "atomic_write", counting)
    return written


def _snapshots(home) -> dict[str, tuple[bytes, int]]:
    root = home / "kas-mcp-launch"
    return {
        p.name: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
        for p in root.rglob("*")
        if p.is_file()
    }


class TestOneStartReadsEachFileOnce:
    """A session start whose agent names several sub-agent targets reads each agent
    spec, skill file and installed app once (``build_reuse``), and every target's
    entry is the one a start without that reuse projects."""

    TARGETS = ("t1", "t2", "t3", "t4")

    @pytest.fixture
    def kiro(self, tmp_path, monkeypatch, home):
        root = tmp_path / "kiro"
        agents = root / "agents"
        agents.mkdir(parents=True)
        monkeypatch.setenv("KIRO_HOME", str(root))
        monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
        monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents)
        monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
        for skill in ("alpha", "beta"):
            folder = root / "skills" / skill
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: the {skill} skill\n---\nbody\n",
                encoding="utf-8",
            )
        app = home / "apps" / "some-app"
        app.mkdir(parents=True)
        (app / "installed.json").write_text("{}", encoding="utf-8")
        parent = {
            "name": "lead",
            "prompt": "p",
            "tools": ["fs_read", "use_subagent"],
            "toolsSettings": {"subagent": {"availableAgents": list(self.TARGETS)}},
        }
        specs = [parent, *({"name": t, "prompt": t, "tools": ["fs_read"]} for t in self.TARGETS)]
        for spec in specs:
            (agents / f"{spec['name']}.json").write_text(json.dumps(spec), encoding="utf-8")
        return root

    async def _start(self) -> str:
        extras = await harness_for(ACP_BACKEND_KAS).session_extras("lead", work_dir=None)
        assert [a["id"] for a in extras.custom_agents] == ["lead", *self.TARGETS]
        return json.dumps(extras.custom_agents, sort_keys=True)

    @pytest.mark.asyncio
    async def test_each_file_is_read_once_and_the_entries_do_not_move(self, kiro, monkeypatch):
        from kiro_crew import build_reuse, hooks
        from kiro_crew.apps import manager_lookup

        spec_reads: list[str] = []
        skill_reads: list[str] = []
        app_reads: list[str] = []
        real_spec = agent_mod._read_spec_capped
        real_skill = hooks.safe_read_prefix
        real_app = manager_lookup._declared_agents

        def spec_spy(path):
            spec_reads.append(path.name)
            return real_spec(path)

        def skill_spy(path, *args, **kwargs):
            skill_reads.append(path)
            return real_skill(path, *args, **kwargs)

        def app_spy(entry):
            app_reads.append(entry.name)
            return real_app(entry)

        monkeypatch.setattr(agent_mod, "_read_spec_capped", spec_spy)
        monkeypatch.setattr(hooks, "safe_read_prefix", skill_spy)
        monkeypatch.setattr(manager_lookup, "_declared_agents", app_spy)

        real_reuse = build_reuse.reuse
        monkeypatch.setattr(build_reuse, "reuse", lambda key, compute, **_: compute())
        before = await self._start()
        assert len(app_reads) > 1 and len(skill_reads) > 2, "without reuse each target reads"
        assert len(spec_reads) > len(set(spec_reads)), "without reuse each target scans"
        targets = [f"{t}.json" for t in self.TARGETS]
        assert all(spec_reads.count(t) > 2 for t in targets), spec_reads
        spec_reads.clear()
        skill_reads.clear()
        app_reads.clear()

        monkeypatch.setattr(build_reuse, "reuse", real_reuse)
        after = await self._start()

        assert after == before
        assert app_reads == ["some-app"]
        assert sorted(skill_reads) == sorted(set(skill_reads)) and len(skill_reads) == 2
        # The name scan reads each spec once for the whole start; each target's own
        # projection then loads its own spec, once, as before.
        assert [spec_reads.count(t) for t in targets] == [2] * len(targets), spec_reads


class TestOneSpawnReadsEachInstalledAppOnce:
    """A KAS process spawned for a custom agent asks which installed app owns the
    agent when it reads the spec, and again for the servers Crew added to it; the
    MCP switch-off then judges the spec the handshake read. One spawn reads each
    installed app once, and what it sends does not move."""

    APPS = ("app-a", "app-b")

    @pytest.fixture
    def spawn(self, tmp_path, monkeypatch, home):
        from kiro_crew.acp import kas_secret_storage
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp import runtime_spawn_launch
        from kiro_crew.acp.runtime import AcpRuntime
        from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
        from kiro_crew.apps import manager_lookup

        agents = tmp_path / "kiro" / "agents"
        agents.mkdir(parents=True)
        monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
        monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
        monkeypatch.setattr(runtime_mod, "ensure_agent_materialized", lambda agent: None)
        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        monkeypatch.setattr(
            agent_mod, "managed_mcp_spec_entry", lambda name, **_: {"command": name}
        )
        monkeypatch.setattr(
            runtime_spawn_launch, "_known_server_tool_names", lambda server: ["memory_recall"]
        )
        for app in self.APPS:
            (home / "apps" / app).mkdir(parents=True)
            (home / "apps" / app / "installed.json").write_text("{}", encoding="utf-8")
        spec = {"name": "mine", "prompt": "p", "tools": ["fs_read", "@own/one"]}
        (agents / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
        app_reads: list[str] = []
        real_app = manager_lookup._declared_agents

        def app_spy(entry):
            app_reads.append(entry.name)
            return real_app(entry)

        monkeypatch.setattr(manager_lookup, "_declared_agents", app_spy)
        work = tmp_path / "work"
        work.mkdir()
        sent: list[tuple[str, dict]] = []

        async def send_notification(method: str, params: dict) -> None:
            sent.append((method, params))

        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS, work_dir=str(work))
        rt._agent = "mine"
        rt._tool_search = ToolSearchSettings(True, 5, 50_000)
        rt.send_notification = send_notification  # type: ignore[method-assign]

        async def start() -> dict:
            """The two spec judgements of one spawn, in ``_spawn_admitted``'s order."""
            caps = await runtime_spawn_launch._handshake_client_capabilities(rt)
            await runtime_spawn_launch._switch_off_mcp_for_toolless_spawn(rt)
            assert sent == [] and rt._mcp_switched_off is False
            return caps["_meta"]["kiro"]["settings"]["toolSearch"]

        return start, app_reads

    @pytest.mark.asyncio
    async def test_each_app_is_read_once_and_the_handshake_does_not_move(self, spawn, monkeypatch):
        from kiro_crew import build_reuse

        start, app_reads = spawn
        real_reuse = build_reuse.reuse
        monkeypatch.setattr(build_reuse, "reuse", lambda key, compute, **_: compute())
        before = await start()
        assert before["enabled"] is False
        # Crew's added servers stay behind the loader; the author's own grant is direct.
        assert before["neverDefer"] == [*_CUSTOM_JOB_IDS, "own::one"]
        assert app_reads == [*self.APPS, *self.APPS], "without reuse each ask reads"
        app_reads.clear()

        monkeypatch.setattr(build_reuse, "reuse", real_reuse)
        after = await start()

        assert after == before
        assert app_reads == list(self.APPS)
