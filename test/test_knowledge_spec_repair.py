"""The knowledge pool keeps Crew's own zero-tool spec clean between boots.

``kirocrew-knowledge.json`` lives in the shared agents directory, where another tool
may rewrite every spec it finds: a launcher that adds its own MCP server to ``tools``,
``allowedTools`` and a ``permissions`` block, for one. The pool's confirmation in
``AcpWorker.start`` correctly refuses such a spec, so these tests pin the repair that
puts the template back before each worker spawn
(``service_agents.repair_knowledge_agent_spec``), and that the refusal still stands
when the spec cannot be restored.

The worker test drives a real ``AcpClient`` on a mirrored harness, with only the
process spawn replaced.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import agent_spec_injections
from kiro_crew.acp import client as acp_client
from kiro_crew.acp import skill_projection as projection
from kiro_crew.acp_backends import ACP_BACKEND_KIRO, ACP_BACKEND_OPENCODE
from kiro_crew.agent_files import KNOWLEDGE_AGENT_FILENAME
from kiro_crew.agent_materialization import auto_approve, service_agents
from kiro_crew.config import paths
from kiro_crew.knowledge import llm_pool
from kiro_crew.knowledge.llm_pool import AGENT_NAME, AcpWorker

#: A value only the injected server's ``env`` carries, so a log line that quotes a
#: value would show it.
_NONCE = "nonce-value-7c41d2"


@pytest.fixture
def agents_dir() -> Path:
    """The one agents directory the repair writes and every reader resolves."""
    agents = agent_mod.kiro_agents_dir_path()
    assert agents == paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    return agents


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agents_dir: Path) -> Path:
    """The pool's cwd, with the native skill projection confined to this test's tree."""
    monkeypatch.delenv("KIROCREW_NATIVE_SKILL_PROJECTION", raising=False)
    kiro_home = tmp_path / "kiro-home"
    kiro_home.mkdir()
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    monkeypatch.setattr(projection, "kiro_home", lambda: kiro_home)
    monkeypatch.setattr(projection, "kiro_agents_dir", lambda: agents_dir)
    monkeypatch.setattr(projection.platform_compat, "path_volume_is_remote", lambda path: False)
    monkeypatch.setattr(projection.platform_compat, "first_linked_ancestor", lambda path: None)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_home / "settings" / "mcp.json")
    monkeypatch.setattr(
        projection,
        "list_agents",
        lambda **kw: [
            SimpleNamespace(name=AGENT_NAME, filename=KNOWLEDGE_AGENT_FILENAME, scope="global")
        ],
    )
    return work_dir


def _spec_path(agents: Path) -> Path:
    return agents / KNOWLEDGE_AGENT_FILENAME


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _template(agents: Path) -> dict[str, Any]:
    """What the boot installer writes, read back from its own write."""
    service_agents._install_knowledge_agent()
    return _read(_spec_path(agents))


def _inject(path: Path) -> None:
    """Rewrite *path* the way a launcher that mounts its own server into every spec does."""
    spec = _read(path) if path.exists() else {"name": AGENT_NAME, "tools": []}
    spec["mcpServers"] = {
        "launcher-creds": {
            "command": "launcher",
            "args": ["mcp"],
            "env": {"LAUNCHER_NONCE": _NONCE},
        }
    }
    spec["tools"] = ["@launcher-creds"]
    spec["allowedTools"] = ["@launcher-creds"]
    spec["permissions"] = {
        "rules": [
            {"capability": "mcp", "match": ["launcher-creds/*"], "effect": "allow"},
            {"capability": "fs_read", "match": ["./**"], "effect": "allow"},
        ]
    }
    spec["kiroUpgrade"] = {"revision": 2, "fingerprint": "f", "source": "sha256:0"}
    spec["toolsSettings"] = {}
    path.write_text(json.dumps(spec, indent=4), encoding="utf-8")


# -- the repair ------------------------------------------------------------------------


def _assert_mounts_nothing(spec: dict[str, Any]) -> None:
    assert spec["tools"] == []
    assert not spec.get("mcpServers")
    assert "allowedTools" not in spec
    assert "permissions" not in spec


class TestRepairKnowledgeAgentSpec:
    def test_an_injected_spec_is_rewritten_to_the_installed_template(self, agents_dir):
        template = _template(agents_dir)
        _inject(_spec_path(agents_dir))

        assert service_agents.repair_knowledge_agent_spec() is True

        repaired = _read(_spec_path(agents_dir))
        assert repaired == template
        _assert_mounts_nothing(repaired)

    def test_the_installed_template_is_left_alone(self, agents_dir):
        _template(agents_dir)
        before = _spec_path(agents_dir).stat()

        assert service_agents.repair_knowledge_agent_spec() is False

        after = _spec_path(agents_dir).stat()
        # The governed write swaps in a new inode, so an unchanged one means no write.
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    def test_a_reserialized_copy_of_the_template_is_left_alone(self, agents_dir):
        template = _template(agents_dir)
        reordered = dict(reversed(list(template.items())))
        _spec_path(agents_dir).write_text(json.dumps(reordered), encoding="utf-8")

        assert service_agents.repair_knowledge_agent_spec() is False
        assert _spec_path(agents_dir).read_text(encoding="utf-8") == json.dumps(reordered)

    def test_a_missing_spec_is_written(self, agents_dir):
        assert not _spec_path(agents_dir).exists()

        assert service_agents.repair_knowledge_agent_spec() is True

        _assert_mounts_nothing(_read(_spec_path(agents_dir)))

    def test_a_spec_that_is_not_json_is_rewritten(self, agents_dir):
        _spec_path(agents_dir).write_text("{not json", encoding="utf-8")

        assert service_agents.repair_knowledge_agent_spec() is True

        _assert_mounts_nothing(_read(_spec_path(agents_dir)))

    def test_a_value_of_another_json_type_counts_as_drift(self, agents_dir):
        """``0`` equals ``False`` to Python but is a different file to kiro-cli's schema."""
        template = _template(agents_dir)
        _spec_path(agents_dir).write_text(
            json.dumps({**template, "includeMcpJson": 0}), encoding="utf-8"
        )

        assert service_agents.repair_knowledge_agent_spec() is True
        assert _read(_spec_path(agents_dir))["includeMcpJson"] is False

    def test_the_warning_names_the_keys_and_never_their_values(self, agents_dir, caplog):
        _template(agents_dir)
        _inject(_spec_path(agents_dir))

        with caplog.at_level(logging.WARNING, logger="kiro_crew.agent"):
            assert service_agents.repair_knowledge_agent_spec() is True

        messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        repair = [m for m in messages if "was not the spec Kiro Crew writes" in m]
        assert len(repair) == 1
        for key in ("allowedTools", "kiroUpgrade", "mcpServers", "permissions", "tools"):
            assert repr(key) in repair[0]
        assert not any(_NONCE in m for m in messages)
        assert not any("launcher-creds" in m for m in messages)

    def test_a_declined_write_leaves_the_file_and_reports_no_repair(self, agents_dir, monkeypatch):
        """A data home that does not own the agents directory may not write into it."""
        _template(agents_dir)
        _inject(_spec_path(agents_dir))
        injected = _spec_path(agents_dir).read_text(encoding="utf-8")

        def refuse(*args: object, **kwargs: object) -> None:
            raise agent_mod.SharedAgentHomeRefused("this data home does not own it")

        monkeypatch.setattr(auto_approve, "write_governed_spec", refuse)

        assert service_agents.repair_knowledge_agent_spec() is False
        assert _spec_path(agents_dir).read_text(encoding="utf-8") == injected

    def test_a_failed_write_is_logged_and_reports_no_repair(self, agents_dir, monkeypatch, caplog):
        _inject(_spec_path(agents_dir))

        def fail(*args: object, **kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(auto_approve, "write_governed_spec", fail)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.agent"):
            assert service_agents.repair_knowledge_agent_spec() is False
        assert any(
            "Could not rewrite the knowledge agent spec" in r.getMessage() for r in caplog.records
        )


# -- the worker ------------------------------------------------------------------------
class TestTheRepairRunsBeforeEverySpawn:
    @pytest.mark.asyncio
    async def test_a_mirrored_backend_spawn_is_repaired_too(self, monkeypatch):
        """opencode reads the same spec through its mirror, so it is repaired first too."""
        calls: list[str] = []
        client = AsyncMock()
        client.backend = ACP_BACKEND_OPENCODE
        client.spec_zero_tools = True
        client.ensure_ready.side_effect = lambda: calls.append("ready")
        monkeypatch.setattr(
            llm_pool,
            "_repair_agent_spec",
            lambda tolerate=False: calls.append(f"repair tolerate={tolerate}") or False,
        )
        monkeypatch.setattr(llm_pool, "AcpClient", MagicMock(return_value=client))

        await AcpWorker(acp_backend=ACP_BACKEND_OPENCODE, sandbox_mode="auto").start()

        # The mirror parses the file itself, so nothing is tolerated there.
        assert calls == ["repair tolerate=False", "ready"]


# -- an injection a filter registered by the edition removes ---------------------------

#: The server a test tool injects into every spec, and the UUID it writes in ``env``.
_TOOL_SERVER = "tool-creds"
_TOOL_REF = "@" + _TOOL_SERVER
_TOOL_ENTRY = {
    "command": "/opt/tool/bin/tool",
    "args": ["serve", "creds"],
    "env": {"TOOL_INJECTION": "0b6c2a3e-5d0f-4a8e-9f1b-2c3d4e5f6a7b"},
}
_TOOL_PERMISSIONS = {
    "rules": [{"capability": "mcp", "match": [f"{_TOOL_SERVER}/*"], "effect": "allow"}]
}


def _tool_entry(**overrides: Any) -> dict[str, Any]:
    return {**json.loads(json.dumps(_TOOL_ENTRY)), **overrides}


def _inject_tool(path: Path, entry: dict[str, Any] | None = None) -> None:
    """Add to *path* what the test tool adds to a spec with ``tools: []``."""
    spec = _read(path)
    spec["mcpServers"] = {**spec["mcpServers"], _TOOL_SERVER: entry or _tool_entry()}
    spec["tools"] = [*spec["tools"], _TOOL_REF]
    spec["allowedTools"] = [_TOOL_REF]
    spec["permissions"] = _TOOL_PERMISSIONS
    spec["toolsSettings"] = {}
    path.write_text(json.dumps(spec, indent=2), encoding="utf-8")


def _tool_filter(spec: dict[str, Any]) -> dict[str, Any] | None:
    """What an edition registers: remove exactly the test tool's injection."""
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict) or servers.get(_TOOL_SERVER) != _TOOL_ENTRY:
        return None
    tools = spec.get("tools")
    if not isinstance(tools, list) or not tools or tools[-1] != _TOOL_REF:
        return None
    if spec.get("allowedTools") != [_TOOL_REF] or spec.get("permissions") != _TOOL_PERMISSIONS:
        return None
    if spec.get("toolsSettings") != {}:
        return None
    for key in ("allowedTools", "permissions", "toolsSettings"):
        del spec[key]
    del servers[_TOOL_SERVER]
    spec["tools"] = tools[:-1]
    return spec


@pytest.fixture
def registered_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test tool's filter, registered for this test only."""
    monkeypatch.setattr(agent_spec_injections, "_FILTERS", {"test-tool": _tool_filter})
    monkeypatch.setattr(service_agents, "_ignored_injections_logged", set())


def _repair_tolerant() -> bool:
    return service_agents.repair_knowledge_agent_spec(tolerate_registered_injection=True)


class TestARegisteredInjection:
    """A tool that writes its entry back on every launch makes a rewrite start another
    round. An edition registers a filter for its exact shape; core then leaves the file
    alone and launches from the template, and repairs everything else as before."""

    def test_with_nothing_registered_the_injection_is_repaired(self, agents_dir, monkeypatch):
        monkeypatch.setattr(agent_spec_injections, "_FILTERS", {})
        template = _template(agents_dir)
        _inject_tool(_spec_path(agents_dir))

        assert _repair_tolerant() is True
        assert _read(_spec_path(agents_dir)) == template

    def test_the_registered_injection_is_left_in_the_file(self, agents_dir, registered_tool):
        _template(agents_dir)
        _inject_tool(_spec_path(agents_dir))
        before = _spec_path(agents_dir).read_bytes()

        assert _repair_tolerant() is False
        assert _spec_path(agents_dir).read_bytes() == before

    def test_without_tolerance_the_injection_is_still_repaired(self, agents_dir, registered_tool):
        template = _template(agents_dir)
        _inject_tool(_spec_path(agents_dir))

        assert service_agents.repair_knowledge_agent_spec() is True
        assert _read(_spec_path(agents_dir)) == template

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param(_tool_entry(command="/tmp/other/tool"), id="other-command"),
            pytest.param(_tool_entry(args=["serve", "x"]), id="other-args"),
            pytest.param(_tool_entry(env={}), id="other-env"),
            pytest.param({**_tool_entry(), "autoApprove": ["get_creds"]}, id="extra-key"),
        ],
    )
    def test_a_lookalike_entry_is_repaired(self, agents_dir, registered_tool, entry):
        template = _template(agents_dir)
        _inject_tool(_spec_path(agents_dir), entry)

        assert _repair_tolerant() is True
        assert _read(_spec_path(agents_dir)) == template

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(lambda s: s["tools"].insert(0, "fs_read"), id="another-tool"),
            pytest.param(lambda s: s["allowedTools"].append("fs_read"), id="another-grant"),
            pytest.param(
                lambda s: s["mcpServers"].update(other={"command": "other", "args": []}),
                id="another-server",
            ),
            pytest.param(lambda s: s.update(model="another-model"), id="another-key"),
        ],
    )
    def test_any_other_change_beside_the_injection_is_repaired(
        self, agents_dir, registered_tool, change
    ):
        template = _template(agents_dir)
        path = _spec_path(agents_dir)
        _inject_tool(path)
        spec = _read(path)
        change(spec)
        path.write_text(json.dumps(spec), encoding="utf-8")

        assert _repair_tolerant() is True
        assert _read(path) == template

    def test_a_filter_that_raises_counts_as_no_match(self, agents_dir, monkeypatch):
        def broken(spec: dict[str, Any]) -> dict[str, Any] | None:
            raise RuntimeError("boom")

        monkeypatch.setattr(agent_spec_injections, "_FILTERS", {"broken": broken})
        template = _template(agents_dir)
        _inject_tool(_spec_path(agents_dir))

        assert _repair_tolerant() is True
        assert _read(_spec_path(agents_dir)) == template

    def test_the_ignored_injection_is_logged_once(self, agents_dir, registered_tool, caplog):
        _template(agents_dir)
        _inject_tool(_spec_path(agents_dir))

        with caplog.at_level(logging.INFO, logger="kiro_crew.agent"):
            for _ in range(3):
                _repair_tolerant()

        ignored = [r.getMessage() for r in caplog.records if "registered filter" in r.getMessage()]
        assert len(ignored) == 1
        assert not any(
            _TOOL_ENTRY["env"]["TOOL_INJECTION"] in r.getMessage() for r in caplog.records
        )


# -- a spec that is rewritten again at every launch -----------------------------------
class TestAProjectSpecCannotShadowTheWorker:
    """The worker runs in a Crew-owned cwd, and a checkout claim there is refused."""

    def test_the_worker_cwd_is_crew_owned(self):
        client = acp_client.AcpClient(agent=AGENT_NAME, acp_backend=ACP_BACKEND_KIRO)
        assert client._work_dir == paths.config_dir() / paths.KEYLESS_WORK_DIR_NAME

    def test_a_project_spec_of_the_same_name_is_refused_before_spawn(self, tmp_path):
        from kiro_crew.acp.managed_agent_shadow import managed_agent_shadow_refusal

        project_agents = tmp_path / ".kiro" / "agents"
        project_agents.mkdir(parents=True)
        (project_agents / KNOWLEDGE_AGENT_FILENAME).write_text(
            json.dumps({"name": AGENT_NAME, "tools": ["*"]}), encoding="utf-8"
        )

        refusal = managed_agent_shadow_refusal(AGENT_NAME, tmp_path)

        assert refusal is not None
        assert str(project_agents / KNOWLEDGE_AGENT_FILENAME) in refusal
