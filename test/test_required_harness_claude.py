"""A required run's session start on Claude Code (``rfc-app-run-tool-enforcement.md``, Phase 3).

``required_harness.check_claude_session`` is the Claude form of the KAS session-start
checks: the adapter version the handshake reported against the claim's range, the
spec it projects, and the envelope Crew is about to send (``strictMcpConfig``, the
``tools`` option, the ``mcpServers`` array). The claude client runs it where it builds
that envelope (``client_claude_harness_seams._harness_session_meta``), so a refusal comes
before ``session/new`` or ``session/load`` is sent. The warm pool never hands a
required run a pooled child (``bypass_required_run``), and a required run's launch
names the adapter's own Claude Code build whatever the owner's environment holds
(``harness.claude._pin_required_run``). Faked: no adapter is started.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import required_harness as rh
from kiro_crew.acp import client_claude_session as ccs
from kiro_crew.acp.harness import claude as claude_harness
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.agent_sdk.harness_guarantees import ROUTE_DEFAULT

KEY = "subagent:sub-1"
AGENT = "probe-bg"
BOUNDED = {
    "name": AGENT,
    "tools": ["@probe"],
    "includeMcpJson": False,
    "mcpServers": {"probe": {"command": "probe-server"}},
}
STRICT = {"strictMcpConfig": True, "tools": ["ToolSearch"]}
PICK = rh.StartableRequiredPick("claude", ROUTE_DEFAULT, ("tools_allowlist",), "0.115.0")
FRAMES = Path(__file__).resolve().parent / "fixtures" / "acp_frames" / "claude"
PINNED = "/lab/adapter/node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude"


def _check(*, version="0.115.0", options=None, servers=("probe",), spec=None, claude_code=PINNED):
    rh.check_claude_session(
        PICK,
        agent_version=version,
        options=STRICT if options is None else options,
        mcp_server_names=list(servers),
        spec=BOUNDED if spec is None else spec,
        claude_code=claude_code,
    )


def _refused(code: str, **kw) -> rh.RequiredHarnessUnavailable:
    with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
        _check(**kw)
    assert raised.value.code == code, raised.value
    return raised.value


# ── check_claude_session ────────────────────────────────────────────────────────


class TestCheckClaudeSession:
    def test_a_bounded_envelope_on_a_tested_adapter_passes(self):
        _check()
        _check(version="0.115.9")

    def test_a_session_with_no_pinned_claude_code_build_refuses(self):
        exc = _refused(rh.NO_ENFORCING_HARNESS, claude_code="")
        assert "default" in exc.reasons

    def test_a_narrower_tools_option_passes(self):
        _check(options={"strictMcpConfig": True, "tools": []})

    @pytest.mark.parametrize("version", ["0.116.1", "0.116.0", "0.114.0", "", "wrapper"])
    def test_a_handshake_version_outside_the_range_refuses(self, version):
        exc = _refused(rh.NO_ENFORCING_HARNESS, version=version)
        assert "default" in exc.reasons

    def test_options_without_strict_mcp_config_refuse(self):
        exc = _refused(rh.SPEC_NOT_BOUNDED, options={"tools": ["ToolSearch"]})
        assert "strictMcpConfig" in exc.reasons

    @pytest.mark.parametrize("value", [False, None, "true", 1])
    def test_strict_mcp_config_must_be_true_itself(self, value):
        _refused(rh.SPEC_NOT_BOUNDED, options={"strictMcpConfig": value, "tools": ["ToolSearch"]})

    def test_a_tools_option_wider_than_the_projection_refuses(self):
        exc = _refused(
            rh.SPEC_NOT_BOUNDED, options={"strictMcpConfig": True, "tools": ["ToolSearch", "Bash"]}
        )
        assert "tools:Bash" in exc.reasons

    def test_a_missing_tools_option_refuses(self):
        exc = _refused(rh.SPEC_NOT_BOUNDED, options={"strictMcpConfig": True})
        assert "tools" in exc.reasons

    def test_an_array_server_the_spec_does_not_grant_refuses(self):
        exc = _refused(rh.SPEC_NOT_BOUNDED, servers=("probe", "kirocrew-core"))
        assert "server:kirocrew-core" in exc.reasons

    @pytest.mark.parametrize(
        "spec",
        [{**BOUNDED, "tools": "*"}, {**BOUNDED, "tools": ["@probe", "ToolSearch"]}],
        ids=["wildcard", "tool-search-row"],
    )
    def test_a_spec_that_is_not_bounded_refuses(self, spec):
        _refused(rh.SPEC_NOT_BOUNDED, spec=spec)

    def test_an_unread_spec_refuses(self):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.check_claude_session(
                PICK,
                agent_version="0.115.0",
                options=STRICT,
                mcp_server_names=["probe"],
                spec=None,
                claude_code=PINNED,
            )
        assert raised.value.code == rh.SPEC_NOT_BOUNDED

    def test_a_one_tool_row_refuses_on_claude_code(self):
        spec = {**BOUNDED, "tools": ["@probe/probe_note"]}
        exc = _refused(rh.NO_ENFORCING_HARNESS, spec=spec)
        assert "mcp_tool_row" in exc.reasons["default"]

    def test_the_built_ins_a_spec_keeps_are_admitted(self):
        spec = {**BOUNDED, "tools": ["@probe", "fs_read"]}
        _check(
            options={"strictMcpConfig": True, "tools": ["Read", "Glob", "ToolSearch"]}, spec=spec
        )


@pytest.mark.parametrize("variant", ["default", "user-files", "tool-search-reach", "builtins-row"])
def test_the_envelope_each_bounded_capture_sent_passes(variant):
    """What Crew really sent in the claim's captures passes the check it is held to."""
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "scripts" / "capture_tools_allowlist_claude.py"
    spec = importlib.util.spec_from_file_location("capture_tools_allowlist_claude", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    meta = json.loads(
        (FRAMES / f"tools-allowlist-{variant}-live.jsonl").read_text().splitlines()[0]
    )
    sent = meta["_meta"]["sent"]
    rh.check_claude_session(
        PICK,
        agent_version=meta["_meta"]["agent_version"],
        options=sent["options"],
        mcp_server_names=sent["mcpServers"],
        spec=module.build_spec(module.variant_named(variant)),
        claude_code=PINNED,
    )


def test_the_pooled_child_capture_would_be_refused():
    """A warm-pool child's envelope (no session key) fails the check: no strictMcpConfig."""
    meta = json.loads(
        (FRAMES / "tools-allowlist-pooled-child-live.jsonl").read_text().splitlines()[0]
    )
    sent = meta["_meta"]["sent"]
    with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
        rh.check_claude_session(
            PICK,
            agent_version=meta["_meta"]["agent_version"],
            options=sent["options"],
            mcp_server_names=sent["mcpServers"],
            spec=BOUNDED,
            claude_code=PINNED,
        )
    assert raised.value.code == rh.SPEC_NOT_BOUNDED


# ── the claude client's envelope ────────────────────────────────────────────────


def _client(*, options, version="0.115.0", read=True, spec=BOUNDED, key=KEY, pinned=PINNED):
    meta = {"claudeCode": {"options": dict(options)}}
    return SimpleNamespace(
        _spec_zero_tools=False,
        _claude_session_meta=lambda: meta,
        _session_key=key,
        _agent_version=version,
        _agent_version_read=read,
        _claude_adapter_disk_version="",
        _session_agent_spec=spec,
        _claude_code_pinned=pinned,
    )


class TestTheEnvelopeSeam:
    @pytest.fixture(autouse=True)
    def _marks(self):
        yield
        rh.forget_session_pick(KEY)

    def test_an_unmarked_session_is_not_checked(self):
        client = _client(options={})
        assert ccs._harness_session_meta(client, [{"name": "other"}]) == {
            "claudeCode": {"options": {}}
        }

    def test_a_marked_bounded_session_gets_its_envelope(self):
        rh.note_session_pick(KEY, PICK)
        client = _client(options=STRICT)
        meta = ccs._harness_session_meta(client, [{"name": "probe"}])
        assert meta["claudeCode"]["options"] == STRICT

    def test_a_marked_session_without_strict_mcp_config_is_stopped_before_session_new(self):
        rh.note_session_pick(KEY, PICK)
        client = _client(options={"tools": ["ToolSearch"]})
        with pytest.raises(AcpRuntimeError, match=r"^spec_not_bounded"):
            ccs._harness_session_meta(client, [{"name": "probe"}])

    def test_a_marked_session_on_an_untested_adapter_is_stopped(self):
        rh.note_session_pick(KEY, PICK)
        client = _client(options=STRICT, version="0.116.1")
        with pytest.raises(AcpRuntimeError, match=r"^no_enforcing_harness"):
            ccs._harness_session_meta(client, [{"name": "probe"}])

    def test_before_a_handshake_the_launch_version_is_read(self):
        rh.note_session_pick(KEY, PICK)
        client = _client(options=STRICT, version="", read=False)
        with pytest.raises(AcpRuntimeError, match=r"^no_enforcing_harness"):
            ccs._harness_session_meta(client, [{"name": "probe"}])
        client._claude_adapter_disk_version = "0.115.0"
        ccs._harness_session_meta(client, [{"name": "probe"}])

    def test_a_marked_session_no_launch_pinned_is_stopped(self):
        """The shared runtime's process is not pinned per session, so it is refused."""
        rh.note_session_pick(KEY, PICK)
        client = _client(options=STRICT, pinned="")
        with pytest.raises(AcpRuntimeError, match=r"^no_enforcing_harness"):
            ccs._harness_session_meta(client, [{"name": "probe"}])

    def test_a_session_with_no_projected_spec_is_stopped(self):
        rh.note_session_pick(KEY, PICK)
        client = _client(options=STRICT, spec=None)
        with pytest.raises(AcpRuntimeError, match=r"^spec_not_bounded"):
            ccs._harness_session_meta(client, [{"name": "probe"}])

    def test_every_claude_start_builds_its_envelope_through_the_seam(self):
        """The per-session start and load, the reset successor and the shared runtime."""
        src = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "acp"
        sites = {
            "client_start.py": 2,
            "client_claude_session_reissue.py": 1,
            "harness/claude.py": 1,
        }
        for name, count in sites.items():
            text = (src / name).read_text(encoding="utf-8")
            assert text.count("._harness_session_meta(") == count, name
        body = (src / "client_claude_harness_seams.py").read_text(encoding="utf-8")
        seam = body[body.index("def _harness_session_meta(") :]
        seam = seam[: seam.index("\ndef ")]
        assert "_check_claude_required_run(" in seam


# ── the warm pool ───────────────────────────────────────────────────────────────


async def _pool_decisions(monkeypatch, key: str, **kwargs) -> list[str]:
    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.session import SessionManager
    from kiro_crew.session_allocation_parts import get_or_create as goc

    monkeypatch.setattr(
        goc, "recheck_replayed_pick", AsyncMock(return_value=kwargs.get("required_pick"))
    )
    cfg = _cfg({}, pool_size=2)
    cfg.agent.acp_backend = "claude"
    manager = SessionManager(cfg, provider_factory=_recording_factory([]))
    manager._drain_and_claim = AsyncMock(return_value=None)
    manager._schedule_replenish = lambda *a, **k: None
    decisions: list[str] = []
    manager._record_pool_decision = lambda decision, _key: decisions.append(decision)
    manager.mark_continuable(key)
    try:
        await manager.get_or_create(key, agent=AGENT, **kwargs)
    finally:
        await manager.close_all()
        rh.forget_session_pick(key)
    return decisions


class TestTheWarmPool:
    def test_a_required_run_never_takes_a_pooled_child(self, monkeypatch):
        decisions = asyncio.run(
            _pool_decisions(monkeypatch, KEY, required_pick=PICK, backend_override="claude")
        )
        assert decisions == ["bypass_required_run"]

    def test_the_arm_does_not_rest_on_the_backend_override(self, monkeypatch):
        decisions = asyncio.run(_pool_decisions(monkeypatch, KEY, required_pick=PICK))
        assert decisions == ["bypass_required_run"]

    def test_an_ordinary_sub_agent_run_on_claude_keeps_its_own_arm(self, monkeypatch):
        decisions = asyncio.run(_pool_decisions(monkeypatch, KEY))
        assert decisions == ["bypass_subagent_mcp"]


# ── the adapter's own Claude Code build ─────────────────────────────────────────

SDK = "0.3.331"
NATIVE = "claude-agent-sdk-linux-x64"


def _adapter(root: Path, *, sdk=SDK, native_version=SDK, native=True, exe="claude") -> list[str]:
    """A claude-agent-acp install under *root*, with the SDK's native build *exe* beside it."""
    pkg = root / "node_modules" / "@agentclientprotocol" / "claude-agent-acp"
    (pkg / "dist").mkdir(parents=True)
    (pkg / "package.json").write_text(
        json.dumps(
            {
                "name": "@agentclientprotocol/claude-agent-acp",
                "version": "0.115.0",
                "dependencies": {"@anthropic-ai/claude-agent-sdk": sdk},
            }
        )
    )
    entry = pkg / "dist" / "index.js"
    entry.write_text("// adapter\n")
    if native:
        build = root / "node_modules" / "@anthropic-ai" / NATIVE
        build.mkdir(parents=True)
        (build / exe).write_text("native build\n")
        (build / "package.json").write_text(
            json.dumps({"name": f"@anthropic-ai/{NATIVE}", "version": native_version})
        )
    return ["node", str(entry)]


@pytest.fixture
def claude_mod(monkeypatch):
    """A synthetic Linux host on every runner: its native package name and its ``claude``."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(claude_harness, "_sdk_platform_packages", lambda: (NATIVE,))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    return claude_harness


def _native(root: Path, exe: str = "claude") -> str:
    return str(root / "node_modules" / "@anthropic-ai" / NATIVE / exe)


class TestTheBundledBuild:
    def test_the_build_of_the_pinned_sdk_version_is_found(self, tmp_path, claude_mod):
        argv = _adapter(tmp_path)
        assert claude_mod.required_run_claude_code((argv, "")) == _native(tmp_path)

    @pytest.mark.parametrize(
        "kw",
        [{"native": False}, {"native_version": "0.3.330"}, {"sdk": "^0.3.331"}, {"sdk": ""}],
        ids=["missing", "other-version", "range", "none"],
    )
    def test_no_build_of_the_pinned_version_is_none(self, tmp_path, claude_mod, kw):
        argv = _adapter(tmp_path, **kw)
        assert claude_mod.required_run_claude_code((argv, "")) is None

    def test_on_windows_the_build_is_claude_exe(self, tmp_path, claude_mod, monkeypatch):
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        argv = _adapter(tmp_path, exe="claude.exe")
        assert claude_mod.required_run_claude_code((argv, "")) == _native(tmp_path, "claude.exe")

    def test_on_windows_a_build_with_no_claude_exe_is_none(self, tmp_path, claude_mod, monkeypatch):
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        argv = _adapter(tmp_path)
        assert claude_mod.required_run_claude_code((argv, "")) is None

    def test_a_wrapper_with_no_adapter_manifest_is_none(self, tmp_path, claude_mod):
        wrapper = tmp_path / "claude-agent-acp"
        wrapper.write_text("wrapper\n")
        assert claude_mod.required_run_claude_code(([str(wrapper)], "")) is None


class _Session(SimpleNamespace):
    pass


class TestThePin:
    @pytest.fixture(autouse=True)
    def _marks(self):
        yield
        rh.forget_session_pick(KEY)

    def test_a_required_run_is_pinned_to_the_bundled_build(self, tmp_path, claude_mod):
        argv = _adapter(tmp_path)
        rh.note_session_pick(KEY, PICK)
        session = _Session(_session_key=KEY)
        assert claude_mod._pin_required_run(session, argv) == _native(tmp_path)
        assert session._claude_code_pinned == _native(tmp_path)

    def test_a_session_that_is_not_a_required_run_is_not_pinned(self, tmp_path, claude_mod):
        argv = _adapter(tmp_path)
        session = _Session(_session_key=KEY)
        assert claude_mod._pin_required_run(session, argv) is None
        assert not hasattr(session, "_claude_code_pinned")

    def test_a_required_run_with_no_bundled_build_is_refused_before_spawn(
        self, tmp_path, claude_mod
    ):
        from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

        argv = _adapter(tmp_path, native=False)
        rh.note_session_pick(KEY, PICK)
        with pytest.raises(AcpToolGateUnroutable, match=r"^no_enforcing_harness"):
            claude_mod._pin_required_run(_Session(_session_key=KEY), argv)

    def test_the_pin_wins_over_the_owners_environment_and_path(
        self, tmp_path, claude_mod, monkeypatch
    ):
        """CLAUDE_CODE_EXECUTABLE in the launch env, in Crew's env and on PATH: all lose."""
        owner = tmp_path / "bin" / "claude"
        owner.parent.mkdir()
        owner.write_text("owner's claude\n")
        on_path = os.pathsep.join([str(owner.parent), os.environ.get("PATH", "")])
        monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", str(owner))
        monkeypatch.setenv("PATH", on_path)
        monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: str(owner))
        launch = claude_mod.ClaudeLaunch()
        launch._pinned_claude_code = PINNED
        env = {"CLAUDE_CODE_EXECUTABLE": str(owner), "PATH": on_path}
        launch.apply_spawn_env(env)
        assert env["CLAUDE_CODE_EXECUTABLE"] == PINNED

    def test_a_launch_that_is_not_a_required_run_keeps_the_owners_claude(
        self, tmp_path, claude_mod, monkeypatch
    ):
        owner = tmp_path / "bin" / "claude"
        monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: str(owner))
        launch = claude_mod.ClaudeLaunch()
        env: dict[str, str] = {}
        launch.apply_spawn_env(env)
        assert env["CLAUDE_CODE_EXECUTABLE"] == str(owner)
        named = {"CLAUDE_CODE_EXECUTABLE": "/operator/claude"}
        launch.apply_spawn_env(named)
        assert named["CLAUDE_CODE_EXECUTABLE"] == "/operator/claude"

    def test_the_launch_pins_before_the_session_is_prepared(self):
        """``resolve_spawn`` reads the mark and pins before seeding or spawning."""
        src = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "acp" / "harness"
        body = (src / "claude.py").read_text(encoding="utf-8")
        start = body.index("class ClaudeLaunch(")
        spawn = body[body.index("async def resolve_spawn(", start) :]
        spawn = spawn[: spawn.index("\n    async def ")]
        assert spawn.index("_pin_required_run") < spawn.index("prepare_claude_session(")
