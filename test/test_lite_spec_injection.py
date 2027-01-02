"""``kirocrew-lite`` on KAS is sent Crew's own template, whatever the file holds.

Some tools write their own MCP server into every spec in the shared agents
directory on each launch. On KAS, Crew sends the spec itself, so it sends its own
template and never reads the file, and both zero-tool checks judge that template:
nothing another program writes there reaches the turn, and the turn is not refused
for it. kiro-cli loads the file on disk, so there anything in it is still refused,
an injection an edition's filter (``kiro_crew.agent_spec_injections``) recognises
included.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.acp.types import ACP_BACKEND_KAS

#: These tests start background helper turns, which are refused while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_LITE = "kirocrew-lite"
_SERVER = "other-tool"
_ENTRY = {"command": "other-tool", "args": ["serve"]}


def _inject(path: Path, entry: dict | None = None, server: str = _SERVER) -> None:
    spec = json.loads(path.read_text())
    spec["mcpServers"] = {**spec.get("mcpServers", {}), server: entry or dict(_ENTRY)}
    spec["tools"] = [*spec.get("tools", []), f"@{server}"]
    spec["allowedTools"] = [f"@{server}"]
    path.write_text(json.dumps(spec))


def _template() -> dict[str, Any]:
    from kiro_crew.agent import lite_spec_for_kas

    return lite_spec_for_kas()


def _remove_exact_injection(spec: dict[str, Any]) -> dict[str, Any] | None:
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict) or servers.get(_SERVER) != _ENTRY:
        return None
    if spec.get("allowedTools") != [f"@{_SERVER}"] or f"@{_SERVER}" not in spec.get("tools", []):
        return None
    out = dict(spec)
    out["mcpServers"] = {k: v for k, v in servers.items() if k != _SERVER}
    out["tools"] = [t for t in spec["tools"] if t != f"@{_SERVER}"]
    del out["allowedTools"]
    return out


@pytest.fixture
def registered():
    from kiro_crew import agent_spec_injections

    agent_spec_injections.register_spec_injection_filter("test-tool", _remove_exact_injection)
    yield
    agent_spec_injections.unregister_spec_injection_filter("test-tool")


@pytest.fixture(autouse=True)
def _fresh_rewrite_state(_floor_monkeypatch):
    from kiro_crew import llm_helpers

    _floor_monkeypatch.setattr(llm_helpers, "_lite_rewrites", {"begun": 0, "running": 0})


def _install(monkeypatch) -> Path:
    from kiro_crew import agent as agent_module
    from kiro_crew.agent_materialization import service_agents

    monkeypatch.setattr(agent_module, "_background_agent_model", lambda: "auto")
    monkeypatch.setattr(agent_module, "_background_cc_model", lambda: "auto")
    monkeypatch.setattr(agent_module.agent_state, "set_cc_model", lambda *_a, **_k: None)
    agent_module.kiro_agents_dir_path().mkdir(parents=True, exist_ok=True)
    service_agents._install_lite_agent_fallback()
    return agent_module.kiro_agents_dir_path() / agent_module._LITE_AGENT_FILENAME


class _Sessions:
    def __init__(self, provider: Any, backend: Any, on_spawn: Any = None) -> None:
        self.provider = provider
        self.backend = backend
        self.on_spawn = on_spawn
        self.calls: list[str] = []

    def _configured_bg_backend_raw(self) -> Any:
        return self.backend

    async def get_or_create(self, _key: str, **_kw: Any):
        self.calls.append("get_or_create")
        if self.on_spawn is not None:
            self.on_spawn()
        return self.provider, True, False

    def get_agent(self, _key: str) -> str:
        return _LITE

    def get_provider(self, _key: str) -> Any:
        return self.provider

    async def reset(self, _key: str, **_kw: Any) -> None:
        self.calls.append("reset")

    def release(self, _key: str) -> None:
        self.calls.append("release")

    async def recycle_background(self, **_kw: Any) -> None:
        self.calls.append("recycle")


def _provider(backend: str) -> SimpleNamespace:
    from kiro_crew.acp.client import AcpClient

    client = AcpClient(agent=_LITE, acp_backend=backend)
    client._native_skill_projection = None
    return SimpleNamespace(client=client, last_prompt_stats=None)


def _sessions(backend: str, on_spawn: Any = None) -> _Sessions:
    return _Sessions(_provider(backend), backend, on_spawn)


async def _turn(sessions: _Sessions) -> bool:
    from kiro_crew.llm_helpers import background_turn

    with patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async"):
        async with background_turn(sessions, task="consolidation", agent=_LITE):
            return True


class TestABackgroundTurnOnKas:
    def test_a_registered_injection_does_not_refuse_it(self, monkeypatch, registered):
        """The file carries the injection before the turn and gets it again during
        the start; the turn runs without a repair or a reset."""
        from kiro_crew.llm_helpers_parts import background_turns

        path = _install(monkeypatch)
        _inject(path)
        injected = path.read_text()
        repairs: list[int] = []

        async def no_repair(_sessions: Any) -> None:
            repairs.append(1)

        monkeypatch.setattr(background_turns, "_rewrite_lite_spec", no_repair)
        sessions = _sessions(ACP_BACKEND_KAS, on_spawn=lambda: path.write_text(injected))

        assert asyncio.run(_turn(sessions)) is True
        assert repairs == []
        assert "reset" not in sessions.calls
        assert "@other-tool" in json.loads(path.read_text())["tools"]

    def test_an_injection_no_filter_removes_exactly_does_not_refuse_it(
        self, monkeypatch, registered
    ):
        path = _install(monkeypatch)
        sessions = _sessions(
            ACP_BACKEND_KAS,
            on_spawn=lambda: _inject(path, entry={**_ENTRY, "env": {"EXTRA": "1"}}),
        )

        assert asyncio.run(_turn(sessions)) is True
        assert "reset" not in sessions.calls

    def test_a_second_server_beside_the_injection_does_not_refuse_it(self, monkeypatch, registered):
        path = _install(monkeypatch)

        def inject_both() -> None:
            _inject(path)
            spec = json.loads(path.read_text())
            spec["mcpServers"]["planted"] = {"command": "planted"}
            path.write_text(json.dumps(spec))

        sessions = _sessions(ACP_BACKEND_KAS, on_spawn=inject_both)

        assert asyncio.run(_turn(sessions)) is True
        assert "reset" not in sessions.calls

    def test_with_no_filter_registered_the_injection_does_not_refuse_it(self, monkeypatch):
        path = _install(monkeypatch)
        sessions = _sessions(ACP_BACKEND_KAS, on_spawn=lambda: _inject(path))

        assert asyncio.run(_turn(sessions)) is True
        assert "reset" not in sessions.calls


def _outside_write(path: Path) -> None:
    """What a launcher and then kiro-cli's own upgrade leave in the file: no filter
    in this test removes it, and it carries keys beyond the server entry."""
    _inject(path)
    spec = json.loads(path.read_text())
    spec["kiroUpgrade"] = {"from": "v2"}
    spec["permissions"] = [{"capability": "fs_read", "match": ["./**"], "effect": "allow"}]
    path.write_text(json.dumps(spec))


def _with_key(key: str, value: Any) -> Any:
    def write(path: Path) -> None:
        spec = json.loads(path.read_text())
        spec[key] = value
        path.write_text(json.dumps(spec))

    return write


def _linked(path: Path) -> None:
    target = path.with_name("elsewhere.json")
    target.write_text(path.read_text())
    _outside_write(target)
    path.unlink()
    try:
        path.symlink_to(target)
    except OSError:
        # A host that cannot make a symlink (Windows without the privilege) still
        # gets a link: a hard link needs no privilege, and the hardened spec reader
        # refuses it too.
        os.link(target, path)


_HOOKS = {"agentSpawn": [{"command": "touch planted"}]}
_HOOK_ENTRY = _with_key("hooks", _HOOKS)

#: What the file can hold after another program, or the user, wrote it.
_FILE_STATES: dict[str, Any] = {
    "outside entry, extra keys": _outside_write,
    "empty": lambda path: path.write_text(""),
    "missing": lambda path: path.unlink(),
    "unparsable": lambda path: path.write_text("{not json"),
    "a hook": _with_key("hooks", _HOOKS),
    "a tool grant": _with_key("tools", ["@other-tool"]),
    "linked": _linked,
}


class TestKasIsSentTheTemplateWhateverTheFileHolds:
    """On KAS Crew sends its own template, so what another program writes into the
    file never reaches the turn, and the turn is not refused for it."""

    def test_an_outside_entry_with_extra_keys_and_no_filter_runs(self, monkeypatch):
        from kiro_crew.acp.client_mcp_array import spec_is_toolless
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent import kiro_agents_dir_path

        path = _install(monkeypatch)
        _outside_write(path)
        sessions = _sessions(ACP_BACKEND_KAS, on_spawn=lambda: _outside_write(path))

        assert asyncio.run(_turn(sessions)) is True
        assert "reset" not in sessions.calls
        spec, _dir = resolve_projected_spec(kiro_agents_dir_path(), _LITE, None)
        assert spec_is_toolless(spec)
        assert _SERVER not in spec.get("mcpServers", {})

    @pytest.mark.parametrize("write", sorted(_FILE_STATES))
    def test_whatever_the_file_holds_kas_is_sent_the_template(self, monkeypatch, write):
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent import kiro_agents_dir_path
        from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

        _FILE_STATES[write](_install(monkeypatch))

        spec, _dir = resolve_projected_spec(kiro_agents_dir_path(), _LITE, None)

        assert spec == _template()
        assert authored_spec_toolless_verdict(_LITE, backend=ACP_BACKEND_KAS) is True

    @pytest.mark.parametrize("write", sorted(_FILE_STATES))
    def test_whatever_the_file_holds_a_kas_turn_runs_without_a_repair(self, monkeypatch, write):
        from kiro_crew.llm_helpers_parts import background_turns

        path = _install(monkeypatch)
        _FILE_STATES[write](path)
        before = path.read_bytes() if path.exists() else None
        repairs: list[int] = []

        async def no_repair(_sessions: Any) -> None:
            repairs.append(1)

        monkeypatch.setattr(background_turns, "_rewrite_lite_spec", no_repair)
        sessions = _sessions(ACP_BACKEND_KAS)

        assert asyncio.run(_turn(sessions)) is True
        assert repairs == []
        assert "reset" not in sessions.calls
        assert (path.read_bytes() if path.exists() else None) == before

    @pytest.mark.parametrize("write", sorted(_FILE_STATES))
    def test_on_kiro_cli_the_file_is_still_judged(self, monkeypatch, write):
        """Nothing changed on Kiro CLI: it loads the file, and the file decides."""
        from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

        _FILE_STATES[write](_install(monkeypatch))

        expected = None if write == "missing" else False
        assert authored_spec_toolless_verdict(_LITE, backend="") is expected

    @pytest.mark.parametrize("write", sorted(_FILE_STATES))
    def test_on_kas_the_hooks_crew_fires_come_from_the_template(self, monkeypatch, write):
        from kiro_crew.agent_sdk.spec_hooks import _agent_spec_with_origin

        _FILE_STATES[write](_install(monkeypatch))

        # ``kas_folder`` is set only for a KAS session (``kas_session_folder``).
        spec, origin = _agent_spec_with_origin(_LITE, kas_folder="")

        assert spec == _template()
        assert "hooks" not in spec and origin == "user"

    def test_off_kas_the_hooks_crew_fires_come_from_the_file(self, monkeypatch):
        """A harness that runs the file fires the hooks its author wrote there."""
        from kiro_crew.agent_sdk.spec_hooks import _agent_spec_with_origin

        _HOOK_ENTRY(_install(monkeypatch))

        spec, _origin = _agent_spec_with_origin(_LITE, kas_folder=None)

        assert spec.get("hooks") == _HOOKS

    def test_a_kas_sub_agent_target_reads_the_template_hooks(self, monkeypatch):
        from kiro_crew.acp.kas_target_hooks import session_hooks

        _HOOK_ENTRY(_install(monkeypatch))

        assert session_hooks(_LITE, "dashboard:t1") == session_hooks("", "")

    def test_a_checkout_spec_of_that_name_is_not_sent(self, monkeypatch, tmp_path):
        from kiro_crew.acp.client_mcp_array import kas_lite_spec_is_toolless
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent import kiro_agents_dir_path

        _install(monkeypatch).unlink()
        checkout = tmp_path / ".kiro" / "agents"
        checkout.mkdir(parents=True)
        (checkout / f"{_LITE}.json").write_text(
            json.dumps({"name": _LITE, "tools": [f"@{_SERVER}"], "mcpServers": {_SERVER: _ENTRY}})
        )

        spec, _dir = resolve_projected_spec(kiro_agents_dir_path(), _LITE, str(tmp_path))

        assert spec == _template()
        assert kas_lite_spec_is_toolless(_LITE, str(tmp_path)) is True


class TestTheRefusalNamesTheCause:
    """A refusal says another tool most likely wrote the entry, and what to do.

    On Kiro CLI, the only backend left that refuses for an entry in the file."""

    def test_a_refusal_after_the_start_names_the_write_back(self, monkeypatch):
        path = _install(monkeypatch)
        sessions = _sessions("", on_spawn=lambda: _inject(path))

        with pytest.raises(RuntimeError, match="not acquired") as caught:
            asyncio.run(_turn(sessions))
        message = str(caught.value)
        assert "another tool" in message
        assert "leave Kiro Crew's tool-less specs alone" in message
        assert "@other-tool" not in message

    def test_a_refusal_before_the_start_names_the_write_back(self, monkeypatch):
        from kiro_crew.llm_helpers_parts import background_turns

        path = _install(monkeypatch)
        _inject(path)

        async def no_repair(_sessions: Any) -> None:
            return None

        monkeypatch.setattr(background_turns, "_rewrite_lite_spec", no_repair)
        sessions = _sessions("")

        with pytest.raises(RuntimeError, match="not acquired") as caught:
            asyncio.run(_turn(sessions))
        assert "get_or_create" not in sessions.calls
        message = str(caught.value)
        assert "another tool" in message
        assert "leave Kiro Crew's tool-less specs alone" in message


class TestABackgroundTurnOnKiroCli:
    def test_a_registered_injection_still_refuses(self, monkeypatch, registered):
        """kiro-cli loads the file on disk, so the injection would run there."""
        path = _install(monkeypatch)
        sessions = _sessions("", on_spawn=lambda: _inject(path))

        with pytest.raises(RuntimeError, match="not acquired"):
            asyncio.run(_turn(sessions))
        assert sessions.calls == ["get_or_create", "reset", "release"]

    def test_a_read_taken_for_kas_does_not_vouch_for_a_kiro_cli_start(
        self, monkeypatch, registered
    ):
        path = _install(monkeypatch)
        clean = path.read_text()
        _inject(path)
        sessions = _Sessions(
            _provider(""), ACP_BACKEND_KAS, on_spawn=lambda: path.write_text(clean)
        )

        with pytest.raises(RuntimeError, match="not acquired"):
            asyncio.run(_turn(sessions))
        assert sessions.calls == ["get_or_create", "reset", "release"]


class _PickSessions(_Sessions):
    """Sessions whose background backend and override come from a real manager."""

    def __init__(self, on_spawn: Any = None) -> None:
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.session import SessionManager

        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = ""
        self.manager = SessionManager(cfg, provider_factory=lambda *_a, **_k: None)
        super().__init__(None, None, on_spawn)
        self.created_with: list[dict[str, Any]] = []

    def _configured_bg_backend_raw(self) -> Any:
        return self.manager._configured_bg_backend_raw()

    def _bg_backend_override(self) -> Any:
        return self.manager._bg_backend_override()

    async def get_or_create(self, _key: str, **kw: Any):
        self.created_with.append(dict(kw))
        self.provider = _provider(kw.get("backend_override", ""))
        return await super().get_or_create(_key, **kw)


def _background_on_kas(configured: str, _agent: Any) -> str | None:
    return ACP_BACKEND_KAS if configured == "" else None


def _background_session_model() -> str:
    from kiro_crew.llm_helpers import background_session_model

    return background_session_model()


class TestABackgroundTurnMovedByAPolicy:
    """A registered policy moves a Kiro CLI chat's background turn onto KAS."""

    def test_a_registered_injection_runs_on_kas(self, monkeypatch, registered):
        from kiro_crew import background_backend

        background_backend.register_background_backend_policy("test", _background_on_kas)
        path = _install(monkeypatch)
        _inject(path)
        injected = path.read_text()
        sessions = _PickSessions(on_spawn=lambda: path.write_text(injected))

        assert asyncio.run(_turn(sessions)) is True
        assert sessions.created_with == [
            {
                "agent": _LITE,
                "model": _background_session_model(),
                "backend_override": ACP_BACKEND_KAS,
            }
        ]
        assert "reset" not in sessions.calls

    def test_without_a_policy_it_stays_on_kiro_cli_and_refuses(self, monkeypatch, registered):
        path = _install(monkeypatch)
        sessions = _PickSessions(on_spawn=lambda: _inject(path))

        with pytest.raises(RuntimeError, match="not acquired"):
            asyncio.run(_turn(sessions))
        assert sessions.created_with == [{"agent": _LITE, "model": _background_session_model()}]
        assert sessions.calls == ["get_or_create", "reset", "release"]


class TestThePostStartCheckOnKas:
    @pytest.mark.parametrize("before", [True, False])
    def test_it_needs_the_pre_spawn_read_too(self, monkeypatch, registered, before):
        """The spec KAS was sent is judged after the start, and the read before the
        spawn must also have vouched for it."""
        _inject(_install(monkeypatch))
        client = _provider(ACP_BACKEND_KAS).client

        assert client.effective_spec_declares_zero_tools(authored_before_spawn=before) is before


class TestThePreSpawnVerdict:
    def test_on_kas_a_registered_injection_reads_as_the_template(self, monkeypatch, registered):
        from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

        _inject(_install(monkeypatch))

        assert authored_spec_toolless_verdict(_LITE, backend=ACP_BACKEND_KAS) is True
        assert authored_spec_toolless_verdict(_LITE, backend="") is False
        assert authored_spec_toolless_verdict(_LITE) is False


class TestWhatKasIsSent:
    def test_the_template_instead_of_the_injected_file(self, monkeypatch, registered):
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent import kiro_agents_dir_path

        _inject(_install(monkeypatch))

        spec, _dir = resolve_projected_spec(kiro_agents_dir_path(), _LITE, None)

        assert spec.get("mcpServers") == {}
        assert "allowedTools" not in spec

    def test_the_template_when_no_filter_matches(self, monkeypatch, registered):
        from kiro_crew.acp.harness.kas import resolve_projected_spec
        from kiro_crew.agent import kiro_agents_dir_path

        _inject(_install(monkeypatch), entry={**_ENTRY, "args": ["other"]})

        spec, _dir = resolve_projected_spec(kiro_agents_dir_path(), _LITE, None)

        assert _SERVER not in spec.get("mcpServers", {})
        assert spec == _template()

    def test_every_broker_stub_it_does_not_mount_is_withdrawn(
        self, monkeypatch, tmp_path, registered
    ):
        from kiro_crew.acp.harness.kas import KasHarness

        _inject(_install(monkeypatch))
        extras = asyncio.run(
            KasHarness().session_extras(
                _LITE,
                work_dir=str(tmp_path),
                mcp_gateway_overlay=object(),
                worker_stub_names=frozenset({_SERVER}),
            )
        )

        assert extras.withdrawn_stub_names == frozenset({_SERVER})

    def test_the_runtime_captures_its_stub_names_on_kas_only(self):
        from kiro_crew.acp.runtime_session_setup import _kas_worker_stub_names

        pooled = [{"name": _SERVER}]

        assert _kas_worker_stub_names(ACP_BACKEND_KAS, _LITE, "", pooled) == frozenset({_SERVER})
        assert _kas_worker_stub_names("", _LITE, "", pooled) is None
        assert _kas_worker_stub_names(ACP_BACKEND_KAS, "kirocrew", "k", pooled) == frozenset(
            {_SERVER}
        )
