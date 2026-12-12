"""Contract tests for Google Antigravity's standalone ACP harness."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_antigravity import _refuse_unverified_antigravity_version
from kiro_crew.acp.harness import antigravity as antigravity_mod
from kiro_crew.acp.harness import process_adapter_for
from kiro_crew.acp.harness.antigravity import (
    ANTIGRAVITY_ACP_BIN_ENV,
    ANTIGRAVITY_HARNESS_PATH_ENV,
    ANTIGRAVITY_INSTALL_HINT,
    ANTIGRAVITY_LAUNCH_ARGS,
    ANTIGRAVITY_PROTOCOL_VERSION,
    ANTIGRAVITY_VERIFIED_VERSION,
    ANTIGRAVITY_VERIFIED_VERSIONS,
    AntigravityLaunch,
    AntigravityResolution,
    forget_antigravity_resolution,
    resolve_antigravity_runtime,
)
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.types import PROVIDER_LABEL_BY_BACKEND, JsonRpcMessage
from kiro_crew.agent_sdk import backend_install, host_auth
from kiro_crew.agent_sdk import tool_gate as tool_gate_mod
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_FORBIDDEN_MODES,
    ACP_BACKENDS_EFFORT_AT_LAUNCH,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    ACP_BACKENDS_HARNESS_OWNED_SESSIONS,
    ACP_BACKENDS_HONOR_ZERO_TOOL_BAN,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_MCP_RELAUNCH_RELOAD,
    ACP_BACKENDS_MODEL_AT_LAUNCH,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    ACP_BACKENDS_RELOAD_DISPOSED_SESSION,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    BASELINE_SELECTABLE_BACKENDS,
    effort_config_option_id,
    model_registry_namespace,
)
from kiro_crew.agent_sdk.backends_models import (
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL,
)
from kiro_crew.agent_sdk.backends_routing import (
    ACP_BACKEND_PERMISSION_CONFIG,
    ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST,
    ACP_BACKEND_ROUTING,
    Routing,
    session_config_drift_issue,
)
from kiro_crew.agent_sdk.drivers import acp as acp_driver
from kiro_crew.providers.mirrors.base import Concern
from kiro_crew.providers.mirrors.registry import mirror_for


def _cold_resolution_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start one test from a cold resolution cache without leaking its globals."""
    monkeypatch.setattr(antigravity_mod, "_cache", None)
    monkeypatch.setattr(antigravity_mod, "_cache_generation", antigravity_mod._cache_generation + 1)


def _client(version: str = ANTIGRAVITY_VERIFIED_VERSION) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_ANTIGRAVITY)
    client._agent_version = version
    client._agent_version_read = True
    return client


def _mode_option(value: str = "default") -> dict:
    return {
        "id": "mode",
        "type": "select",
        "currentValue": value,
        "options": [
            {"value": "default"},
            {"value": "auto_edit"},
            {"value": "yolo"},
        ],
    }


def test_antigravity_is_selectable_with_a_complete_host_contract() -> None:
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_KNOWN
    assert ACP_BACKEND_ANTIGRAVITY in BASELINE_SELECTABLE_BACKENDS
    assert PROVIDER_LABEL_BY_BACKEND[ACP_BACKEND_ANTIGRAVITY] == "antigravity"
    assert ACP_BACKEND_ROUTING[ACP_BACKEND_ANTIGRAVITY] is Routing.SESSION_CONFIG
    assert ACP_BACKEND_PERMISSION_CONFIG[ACP_BACKEND_ANTIGRAVITY] == ("mode", "default")
    assert ACP_BACKEND_FORBIDDEN_MODES[ACP_BACKEND_ANTIGRAVITY] == frozenset({"auto_edit", "yolo"})
    assert ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST[ACP_BACKEND_ANTIGRAVITY] == frozenset(
        {"plan", "usage"}
    )
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_SESSION_MCP_ARRAY
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_HARNESS_OWNED_SESSIONS
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL
    assert effort_config_option_id(ACP_BACKEND_ANTIGRAVITY) == "thinking_level"
    assert model_registry_namespace(ACP_BACKEND_ANTIGRAVITY) == "antigravity"
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_HONOR_ZERO_TOOL_BAN


def test_antigravity_tunes_and_mounts_on_the_live_session_not_by_relaunch() -> None:
    """Model, effort and MCP reach a live 1.4.4 session; nothing is a launch argument."""
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_SESSION_MCP_ARRAY
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_MODEL_AT_LAUNCH
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_EFFORT_AT_LAUNCH
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_MCP_RELAUNCH_RELOAD
    # No capture of a disposal error or of a second-process load exists for 1.4.4.
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_RELOAD_DISPOSED_SESSION


def test_antigravity_mirror_and_auth_are_declared() -> None:
    mirror = mirror_for(ACP_BACKEND_ANTIGRAVITY)
    assert mirror is not None
    assert mirror.backend == ACP_BACKEND_ANTIGRAVITY
    assert set(mirror.rulings()) == set(Concern)
    declaration = next(
        declaration
        for declaration in host_auth.AGENT_AUTH_DECLARATIONS
        if declaration.backend == ACP_BACKEND_ANTIGRAVITY
    )
    assert declaration.home_override_env_vars == ("GEMINI_HOME",)
    assert ".gemini/antigravity-acp/acp_token.json" in declaration.credential_leaves
    assert declaration.adapter_own_leaves == declaration.credential_leaves
    assert ".gemini/antigravity-acp/settings.json" not in declaration.credential_leaves
    assert "oauth-personal" in declaration.sign_in_remedy
    # The backend card renders this sentence in every install state, so it names the pins.
    verified = " and ".join(ANTIGRAVITY_VERIFIED_VERSIONS)
    assert f"verifies Google Antigravity ACP {verified} only" in declaration.sign_in_remedy


def test_antigravity_fires_the_observer_spec_hook_events_only() -> None:
    """File reads run without a permission request, so a preToolUse hook could not
    gate them: Crew fires every spec hook event there but preToolUse, as on codex."""
    from kiro_crew.agent_sdk import backend_mcp_ability
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS,
        ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS,
    )
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS
    assert ACP_BACKEND_ANTIGRAVITY not in ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS
    caps = capabilities_for(ACP_BACKEND_ANTIGRAVITY)
    assert caps.crew_fires_spec_observer_hooks is True
    assert caps.crew_fires_spec_hooks is False
    hooks = mirror_for(ACP_BACKEND_ANTIGRAVITY).rulings()[Concern.HOOKS]
    assert hooks.disposition.value == "no-channel"
    assert "ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS" in hooks.reason
    listed = backend_mcp_ability.ability_payload(ACP_BACKEND_ANTIGRAVITY)["ineffective"]
    assert backend_mcp_ability.HOOKS_PRE_TOOL_USE_CARD_ID in listed
    assert "hooks" not in listed


def test_a_new_antigravity_session_hears_that_pre_tool_use_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import kiro_crew.config.paths as paths_mod
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard import chat_runner

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    spec_hooks._cache.clear()
    seen: list = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: seen.append(text),
    )
    hooks = {
        "preToolUse": [{"matcher": "fs_read", "command": "guard.sh"}],
        "postToolUse": [{"matcher": "execute_bash", "command": "post.sh"}],
    }
    spec = {"name": "a1", "prompt": "p", "hooks": hooks}
    (agents / "a1.json").write_text(json.dumps(spec), encoding="utf-8")
    client = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_ANTIGRAVITY), cwd="")

    try:
        fired, unreadable, _cwd = asyncio.run(
            chat_runner._prepare_spec_hooks(
                SimpleNamespace(), SimpleNamespace(), client, "a1", is_new=True
            )
        )
    finally:
        spec_hooks._cache.clear()

    assert unreadable is False
    assert [h.command for h in fired] == ["post.sh"]
    assert len(seen) == 1
    assert "Agent a1 has hooks on preToolUse." in seen[0]
    assert "does not run an agent's preToolUse hooks" in seen[0]


def test_two_file_antigravity_install_resolves_only_as_a_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = tmp_path / antigravity_mod.ANTIGRAVITY_ACP_BIN
    helper = tmp_path / antigravity_mod.ANTIGRAVITY_HARNESS_BIN
    server.write_bytes(b"server")
    helper.write_bytes(b"helper")
    server.chmod(0o700)
    helper.chmod(0o700)
    monkeypatch.setenv(ANTIGRAVITY_ACP_BIN_ENV, str(server))
    monkeypatch.delenv(ANTIGRAVITY_HARNESS_PATH_ENV, raising=False)
    _cold_resolution_cache(monkeypatch)
    forget_antigravity_resolution()

    resolution = resolve_antigravity_runtime()

    assert resolution.server == str(server)
    assert resolution.helper == str(helper)


def test_antigravity_relative_override_resolves_against_the_gateway_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child starts in the chat's workspace, so a relative path must not reach the spawn."""
    server = tmp_path / "agy_acp_server.par"
    helper = tmp_path / "localharness_external"
    for member in (server, helper):
        member.write_bytes(b"x")
    # The POSIX branch, whatever host runs the test.
    monkeypatch.setattr(antigravity_mod.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(antigravity_mod.platform_compat, "is_executable_file", os.path.isfile)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(ANTIGRAVITY_ACP_BIN_ENV, "." + os.sep + server.name)
    monkeypatch.setenv(ANTIGRAVITY_HARNESS_PATH_ENV, "." + os.sep + helper.name)
    _cold_resolution_cache(monkeypatch)
    forget_antigravity_resolution()

    resolution = resolve_antigravity_runtime()

    for found, expected in ((resolution.server, server), (resolution.helper, helper)):
        assert found is not None and os.path.isabs(found)
        assert os.path.samefile(found, expected)


def test_antigravity_install_probe_names_the_missing_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(acp_driver, "antigravity_components_resolve", lambda: (True, False))
    state = backend_install._probe_antigravity()
    assert state.installed == backend_install.MISSING
    assert state.missing_components == ("localharness_external",)
    # An archive download is no command a terminal runs, so the card gets text to read.
    assert state.install_command == ""
    assert state.install_instructions == antigravity_mod.antigravity_install_hint()
    assert "verifies Google Antigravity ACP 1.4.4 and 1.5.2 only" in state.install_instructions
    assert "refuses other versions" in state.install_instructions


@pytest.mark.parametrize(
    ("system", "machine", "archive"),
    [
        ("Linux", "x86_64", "linux/agy-acp-server-1.5.2-linux-x86_64.zip"),
        ("Linux", "aarch64", "linux/agy-acp-server-1.5.2-linux-arm64.zip"),
        ("Darwin", "arm64", "macos/agy-acp-server-1.5.2-darwin-arm64.zip"),
        ("Windows", "AMD64", "windows/agy-acp-server-1.5.2-windows-x86_64.zip"),
    ],
)
def test_antigravity_install_hint_names_only_this_hosts_archive(
    system: str, machine: str, archive: str
) -> None:
    hint = antigravity_mod.antigravity_install_hint(system, machine)
    assert f"https://dl.google.com/agy-extensions/releases/{archive}" in hint
    assert "PLATFORM" not in hint and "/OS/" not in hint


def test_antigravity_install_hint_falls_back_where_no_archive_is_published() -> None:
    assert antigravity_mod.antigravity_install_hint("FreeBSD", "x86_64") == ANTIGRAVITY_INSTALL_HINT
    assert antigravity_mod.antigravity_install_hint("Linux", "riscv64") == ANTIGRAVITY_INSTALL_HINT


def test_antigravity_probe_does_not_replace_the_spawn_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cached = AntigravityResolution(server=None, helper=None, search_path=str(tmp_path))
    installed = AntigravityResolution(
        server=str(tmp_path / "agy_acp_server.par"),
        helper=str(tmp_path / "localharness_external"),
        search_path=str(tmp_path),
    )
    monkeypatch.setattr(antigravity_mod, "_cache", cached)
    monkeypatch.setattr(antigravity_mod, "_resolve_antigravity_runtime", lambda: installed)

    assert acp_driver.antigravity_components_resolve() == (True, True)
    assert antigravity_mod.antigravity_cached_resolution() == cached
    assert backend_install._probe_antigravity().restart_required is True


def test_antigravity_recheck_fences_a_resolution_already_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    installed = AntigravityResolution(
        server=str(tmp_path / "agy_acp_server.par"),
        helper=str(tmp_path / "localharness_external"),
        search_path=str(tmp_path),
    )

    def slow_resolve() -> AntigravityResolution:
        started.set()
        assert release.wait(2)
        return installed

    _cold_resolution_cache(monkeypatch)
    monkeypatch.setattr(antigravity_mod, "_resolve_antigravity_runtime", slow_resolve)
    worker = threading.Thread(target=resolve_antigravity_runtime)
    worker.start()
    assert started.wait(2)
    forget_antigravity_resolution()
    release.set()
    worker.join(2)

    assert not worker.is_alive()
    assert antigravity_mod.antigravity_cached_resolution() is None


@pytest.mark.asyncio
async def test_antigravity_spawn_sets_helper_and_credential_mask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolution = AntigravityResolution(
        server=str(tmp_path / "agy_acp_server.par"),
        helper=str(tmp_path / "localharness_external"),
        search_path=str(tmp_path),
    )
    monkeypatch.setattr(
        "kiro_crew.acp.harness.antigravity.resolve_antigravity_runtime",
        lambda **_kwargs: resolution,
    )
    preflight = AsyncMock(return_value=("/hidden/credential-home",))
    monkeypatch.setattr(launch_mod, "_run_preflight_bounded", preflight)
    session = SimpleNamespace(_prepare_session_mcp=AsyncMock())
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ={},
        home=tmp_path,
        sandbox_mode="standard",
        session=session,
    )

    adapter = AntigravityLaunch()
    plan = await adapter.resolve_spawn(ctx)
    env: dict[str, str] = {}
    adapter.apply_spawn_env(env)

    session._prepare_session_mcp.assert_awaited_once()
    preflight.assert_awaited_once_with(
        launch_mod._sandbox_preflight, ACP_BACKEND_ANTIGRAVITY, "standard"
    )
    assert plan.argv == [resolution.server, *ANTIGRAVITY_LAUNCH_ARGS]
    assert plan.spawn_label == "agy_acp_server"
    assert plan.extra_hidden_dirs == ("/hidden/credential-home",)
    assert env[ANTIGRAVITY_HARNESS_PATH_ENV] == resolution.helper
    assert process_adapter_for(ACP_BACKEND_ANTIGRAVITY).backend == ACP_BACKEND_ANTIGRAVITY
    # The completed-unasked tripwire is armed by the spawn that resolved the pair.
    assert session._unasked_shell_tripwire is True


def test_antigravity_credential_mask_spares_only_its_own_token_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = os.path.expanduser("~")
    own = {
        os.path.join(home, *leaf.split("/"))
        for leaf in tool_gate_mod.ADAPTER_OWN_CREDENTIAL_LEAVES[ACP_BACKEND_ANTIGRAVITY]
    }
    masked = set(tool_gate_mod.adapter_hidden_credential_dirs(ACP_BACKEND_ANTIGRAVITY))
    assert own and own.isdisjoint(masked)
    for floor_leaf in (".aws", ".ssh"):
        assert os.path.join(home, floor_leaf) in masked
    # Declared leaves are the only reason these two files are spared: without the
    # declaration the same mask hides them.
    with monkeypatch.context() as ctx:
        ctx.setitem(tool_gate_mod.ADAPTER_OWN_CREDENTIAL_LEAVES, ACP_BACKEND_ANTIGRAVITY, ())
        undeclared = set(tool_gate_mod.adapter_hidden_credential_dirs(ACP_BACKEND_ANTIGRAVITY))
    assert own <= undeclared


def test_antigravity_keeps_its_uid_only_on_linux() -> None:
    """``--uid=`` is the binary's "do not switch" value for a root start (its
    ``InitGoogle`` default is ``nobody``); the ACP Registry passes it on Linux only."""
    from kiro_crew import platform_compat

    expected = ("--uid=",) if platform_compat.IS_LINUX else ()
    assert expected == ANTIGRAVITY_LAUNCH_ARGS


@pytest.mark.asyncio
async def test_antigravity_requires_mode_default_before_the_first_prompt() -> None:
    client = _client()
    client._acp_config_options = [_mode_option()]
    client.set_config_option = AsyncMock(return_value={})

    await client._apply_session_permission_routing()

    client.set_config_option.assert_awaited_once_with("mode", "default")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto_edit", "yolo"])
async def test_antigravity_stops_on_a_forbidden_mode(mode: str) -> None:
    client = _client()
    client._session_id = "antigravity-session-1"
    client._session_key = "dashboard:test"
    client._kill_process = AsyncMock()
    msg = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": client._session_id,
            "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode},
        },
    )

    with pytest.raises(AcpToolGateUnroutable):
        await client._tripwire_session_config(msg)
    client._kill_process.assert_awaited_once_with(force=True)


#: Mode ids the agy CLI (1.5.28) advertises or uses for its auto-approve flow, none
#: in the 1.4.4/1.5.2 forbidden row: a denylist of those names passes every one.
_UNLISTED_MODES = ["accept-edits", "auto", "plan", "", "DEFAULT", None, 0]


@pytest.mark.parametrize("mode", _UNLISTED_MODES)
def test_antigravity_mode_drift_is_any_mode_but_default(mode: object) -> None:
    """``mode`` is the routed option, so the required mode is an allowlist of one."""
    assert mode not in ACP_BACKEND_FORBIDDEN_MODES[ACP_BACKEND_ANTIGRAVITY]
    update = {"sessionUpdate": "current_mode_update", "currentModeId": mode}
    issue = session_config_drift_issue(ACP_BACKEND_ANTIGRAVITY, update)
    assert "Kiro Crew requires 'default'" in issue
    kept = {"sessionUpdate": "current_mode_update", "currentModeId": "default"}
    assert session_config_drift_issue(ACP_BACKEND_ANTIGRAVITY, kept) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accept-edits", "auto", "plan"])
async def test_antigravity_stops_on_a_mode_it_never_listed(mode: str) -> None:
    client = _client("1.5.2")
    client._session_id = "antigravity-session-1"
    client._session_key = "dashboard:test"
    client._kill_process = AsyncMock()
    msg = JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": client._session_id,
            "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode},
        },
    )

    with pytest.raises(AcpToolGateUnroutable):
        await client._tripwire_session_config(msg)
    client._kill_process.assert_awaited_once_with(force=True)


@pytest.mark.parametrize("version", ["1.4.4", "1.5.2"])
def test_antigravity_accepts_each_verified_runtime_version(version: str) -> None:
    _refuse_unverified_antigravity_version(_client(version))


@pytest.mark.parametrize("version", ["1.4.5", "1.5.1", "1.5.3", "1.5.28", "1.6.0", "1.5", ""])
def test_antigravity_refuses_an_unverified_runtime_version(version: str) -> None:
    """An allowlist, not a range: a release between or past the verified ones is refused."""
    with pytest.raises(AcpToolGateUnroutable, match="not a version|did not report") as refused:
        _refuse_unverified_antigravity_version(_client(version))
    message = str(refused.value)
    assert "1.4.4 or 1.5.2" in message
    assert "https://dl.google.com/agy-extensions/releases/" in message
    assert "agy-acp-server-1.5.2-PLATFORM.zip" in message
    assert "agentclientprotocol.com/registry" not in message
    assert "Kiro Crew verifies Google Antigravity ACP 1.4.4 and 1.5.2 only" in message
    assert "refuses other versions" in message


@pytest.mark.asyncio
async def test_antigravity_pin_is_enforced_where_the_mode_is_armed() -> None:
    client = _client("1.5.3")
    client._acp_config_options = [_mode_option()]
    client.set_config_option = AsyncMock(return_value={})

    with pytest.raises(AcpToolGateUnroutable, match="not a version"):
        await client._apply_session_permission_routing()

    client.set_config_option.assert_not_awaited()


def _capture_answers(name: str) -> tuple[dict, dict]:
    """The ``initialize`` and ``session/new`` answers a signed-in capture opens with."""
    fixture = Path(__file__).parent / "fixtures" / "acp_frames" / "antigravity" / name
    frames = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()[1:]]
    answers = {f["id"]: f["result"] for f in frames if f.get("id") in (1, 2) and "result" in f}
    return answers[1], answers[2]


def test_each_verified_release_has_a_signed_in_capture_with_the_same_wire() -> None:
    """Every accepted release is a signed-in capture's, and 1.5.2's handshake is 1.4.4's:
    the same capabilities, auth methods, modes and config option ids and categories.
    1.5.2 adds an ``xhigh`` thinking level, read from the advertised option."""
    init_old, new_old = _capture_answers("turn-live-tools.jsonl")
    init_new, new_new = _capture_answers("turn-live-1.5.2-tools.jsonl")
    versions = (init_old["agentInfo"]["version"], init_new["agentInfo"]["version"])
    assert versions == ANTIGRAVITY_VERIFIED_VERSIONS
    assert init_new["agentCapabilities"] == init_old["agentCapabilities"]
    assert init_new["authMethods"] == init_old["authMethods"]
    assert new_new["modes"] == new_old["modes"]

    def shape(answer: dict) -> list:
        return [(o["id"], o.get("category")) for o in answer["configOptions"]]

    assert shape(new_new) == shape(new_old)
    mode = next(o for o in new_new["configOptions"] if o["id"] == "mode")
    assert mode["currentValue"] == "default"


def test_antigravity_protocol_and_model_options_are_exact() -> None:
    from kiro_crew.acp.client import PROTOCOL_VERSION_ANTIGRAVITY

    assert ANTIGRAVITY_PROTOCOL_VERSION == 1
    assert PROTOCOL_VERSION_ANTIGRAVITY == 1
    assert ANTIGRAVITY_VERIFIED_VERSION == "1.5.2"
    assert ANTIGRAVITY_VERIFIED_VERSIONS == ("1.4.4", "1.5.2")
    assert effort_config_option_id(ACP_BACKEND_ANTIGRAVITY) == "thinking_level"


def test_antigravity_uses_the_bare_model_select_as_its_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.acp.client_model_selection import model_registry
    from kiro_crew.acp.session_handle import session_models_envelope

    fixture = Path(__file__).parent / "fixtures" / "acp_frames" / "antigravity"
    response = json.loads(
        (fixture / "handshake-live.jsonl").read_text(encoding="utf-8").splitlines()[2]
    )["result"]
    assert response["models"]["availableModels"][0]["modelId"] == "gemini-3.8-flash-high"

    envelope = session_models_envelope(response, ACP_BACKEND_ANTIGRAVITY)
    assert [row["modelId"] for row in envelope["availableModels"]] == ["gemini-3.8-flash"]
    assert envelope["currentModelId"] == "gemini-3.8-flash"

    monkeypatch.setattr(model_registry, "refresh_advertised_models", lambda *args, **kwargs: False)
    client = _client()
    client._capture_available_models(response)
    assert [row["modelId"] for row in client._available_models] == ["gemini-3.8-flash"]
    assert client._resolved_model_id == "gemini-3.8-flash"


def test_antigravity_native_tool_kinds_and_mcp_identity_are_mapped() -> None:
    from kiro_crew.acp._dispatch_parts.permission_requests import build_permission_event
    from kiro_crew.acp._dispatch_parts.tool_call_identity import harness_tool_name
    from kiro_crew.acp.harness_tool_names import (
        harness_tool_match_names,
        qualified_harness_tool_id,
    )

    shell = qualified_harness_tool_id(ACP_BACKEND_ANTIGRAVITY, "", tool_kind="execute")
    mcp = qualified_harness_tool_id(
        ACP_BACKEND_ANTIGRAVITY,
        "marker",
        {"probe"},
        tool_kind="other",
        mcp_server="probe",
    )

    assert harness_tool_match_names(shell) is not None
    assert "execute_bash" in harness_tool_match_names(shell)
    file_search = harness_tool_match_names("antigravity#find_file")
    assert file_search is not None
    # One kiro-cli row per tool: the first name is the built-in a spec hook's stdin
    # names, and kiro-cli's own file finder is ``glob`` (tagged ``read``), not fs_read.
    assert file_search[0] == "glob"
    assert "fs_read" not in file_search
    assert mcp == "antigravity#@probe/marker"
    assert harness_tool_name({"title": "Run grep_search?"}) == ""
    assert (
        harness_tool_name({"title": "Run grep_search?"}, backend=ACP_BACKEND_ANTIGRAVITY)
        == "grep_search"
    )

    from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update

    names: dict[str, str] = {}
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-search-parsed",
            "title": "Run grep_search?",
            "kind": "search",
        },
        harness_tool_name_cache=names,
        harness_backend=ACP_BACKEND_ANTIGRAVITY,
    )
    assert names["call-search-parsed"] == "grep_search"

    names.clear()
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-search-parsed",
            "title": "Run grep_search?",
            "kind": "search",
        },
        harness_tool_name_cache=names,
        harness_backend="opencode",
    )
    assert names["call-search-parsed"] == ""
    event, _ = build_permission_event(
        JsonRpcMessage(
            id=1,
            method="session/request_permission",
            params={
                "sessionId": "antigravity-session-1",
                "toolCall": {
                    "toolCallId": "call-search",
                    "title": "Run grep_search?",
                    "kind": "search",
                },
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            },
        ),
        harness_tool_name_cache={"call-search": "grep_search"},
        harness_backend=ACP_BACKEND_ANTIGRAVITY,
    )
    assert event is not None
    assert event.harness_tool_id == "antigravity#grep_search"


@pytest.mark.parametrize("command", ["ls", "./deploy.sh", "/usr/bin/id", "printf ok"])
def test_antigravity_shell_call_is_a_shell_tool_whatever_its_command_text(command: str) -> None:
    """An execute frame's title is the command line; it must never name the tool."""
    from kiro_crew.acp._dispatch_parts.permission_requests import build_permission_event
    from kiro_crew.acp._dispatch_parts.tool_call_identity import harness_tool_name
    from kiro_crew.acp.harness_tool_names import harness_tool_match_names

    update = {"title": command, "kind": "execute"}
    cache = {"call-shell": harness_tool_name(update, backend=ACP_BACKEND_ANTIGRAVITY)}
    event, _ = build_permission_event(
        JsonRpcMessage(
            id=1,
            method="session/request_permission",
            params={
                "sessionId": "antigravity-session-1",
                "toolCall": {"toolCallId": "call-shell", **update},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            },
        ),
        harness_tool_name_cache=cache,
        harness_backend=ACP_BACKEND_ANTIGRAVITY,
    )

    assert event is not None
    assert event.harness_tool_id == "antigravity#run_command"
    assert "execute_bash" in (harness_tool_match_names(event.harness_tool_id) or ())


def _antigravity_permission_event(
    raw_input: dict,
    *,
    kind: str,
    shell: bool,
    mcp_server: str = "",
    with_tool_input: bool = False,
    inline: bool = False,
    backend: str = ACP_BACKEND_ANTIGRAVITY,
    stated_tool: str = "",
):
    """*with_tool_input* also fills the rendered-input caches as the tool_call parser
    does; *inline* puts the arguments on the permission frame and caches no params;
    *stated_tool* is the tool name the call's tool_call frame stated."""
    from kiro_crew.acp._dispatch_parts.permission_requests import build_permission_event

    tool_call = {"toolCallId": "call-1", "title": "x y", "kind": kind}
    if inline:
        tool_call["input"] = raw_input
    event, _ = build_permission_event(
        JsonRpcMessage(
            id=1,
            method="session/request_permission",
            params={
                "sessionId": "antigravity-session-1",
                "toolCall": tool_call,
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                ],
            },
        ),
        tool_input_cache={"call-1": json.dumps(raw_input, indent=2)} if with_tool_input else None,
        tool_input_redacted_cache={"call-1": False} if with_tool_input else None,
        shell_cache={"call-1": shell},
        raw_params_cache=None if inline else {"call-1": raw_input},
        mcp_server_name_cache={"call-1": mcp_server} if mcp_server else None,
        harness_tool_name_cache={"call-1": stated_tool} if stated_tool else None,
        harness_backend=backend,
    )
    assert event is not None
    return event


def test_antigravity_shell_command_reaches_the_gate_under_its_own_spelling() -> None:
    """The unverifiable-shell tier refuses a shell call that has no ``command``."""
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "printf ok", "command_line": "printf ok"}
    event = _antigravity_permission_event(raw, kind="execute", shell=True)

    assert ToolCall.from_event(event).command == "printf ok"
    assert raw == {"CommandLine": "printf ok", "command_line": "printf ok"}


def test_antigravity_shell_spellings_that_disagree_stay_unverifiable() -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "printf ok", "command_line": "rm -rf /tmp/x"}
    event = _antigravity_permission_event(raw, kind="execute", shell=True)

    assert ToolCall.from_event(event).command is None


_ANTIGRAVITY_INPUT_PATHS = [
    pytest.param({"with_tool_input": True}, id="tool-input-cache"),
    pytest.param({"inline": True}, id="inline-input"),
]


@pytest.mark.parametrize("source", _ANTIGRAVITY_INPUT_PATHS)
@pytest.mark.parametrize(
    "raw",
    [
        {"command": "ls", "CommandLine": "touch review-output"},
        {"CommandLine": "printf ok", "command_line": "rm -rf /tmp/x"},
    ],
)
def test_antigravity_conflicting_shell_spellings_stay_unverifiable_with_rendered_input(
    raw: dict, source: dict
) -> None:
    """The rendered input is read when the params name no command, so it must not name one."""
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    original = dict(raw)
    event = _antigravity_permission_event(raw, kind="execute", shell=True, **source)

    assert event.shell_command is None
    assert ToolCall.from_event(event).command is None
    assert raw == original


@pytest.mark.parametrize("source", _ANTIGRAVITY_INPUT_PATHS)
def test_antigravity_agreeing_shell_spellings_reach_the_gate_with_rendered_input(
    source: dict,
) -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "printf ok", "command_line": "printf ok"}
    event = _antigravity_permission_event(raw, kind="execute", shell=True, **source)

    assert event.shell_command == "printf ok"
    assert ToolCall.from_event(event).command == "printf ok"


def test_antigravity_file_targets_reach_the_sensitive_path_check() -> None:
    from kiro_crew.platform.tool_paths import target_paths

    token = "/home/u/.gemini/antigravity-acp/acp_token.json"
    for raw in (
        {"AbsolutePath": token},
        {"absolute_path": token},
        {"TargetFile": token, "CodeContent": "x"},
        {"target_file": token},
        {"SearchPath": token, "Query": "a"},
        {"DirectoryPath": token},
    ):
        event = _antigravity_permission_event(raw, kind="read", shell=False)
        assert token in target_paths(event.raw_tool_params), raw


def test_antigravity_gate_params_keep_what_the_call_already_states() -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_gate_params

    assert antigravity_gate_params(None, shell=True) is None
    # An existing ``command`` is a third spelling: when it disagrees the call is unverifiable.
    assert "command" not in antigravity_gate_params(
        {"command": "ls", "CommandLine": "echo other", "command_line": "echo other"}, shell=True
    )
    assert (
        antigravity_gate_params({"command": "ls", "CommandLine": "ls"}, shell=True)["command"]
        == "ls"
    )
    assert "command" not in antigravity_gate_params({"CommandLine": ["ls"]}, shell=True)
    # A call that is not a shell call never gains a ``command``.
    assert "command" not in antigravity_gate_params(
        {"command_line": "x", "path": "/p"}, shell=False
    )
    # A lone path stays a string, so a rule reading a string ``path`` still sees it.
    assert antigravity_gate_params({"AbsolutePath": "/b"}, shell=False)["path"] == "/b"
    assert antigravity_gate_params({"path": "/a", "search_path": "/a"}, shell=False)["path"] == "/a"
    assert antigravity_gate_params({"path": "/a", "AbsolutePath": "/b"}, shell=False)["path"] == [
        "/a",
        "/b",
    ]
    assert antigravity_gate_params({"path": ["/a"], "target_file": "/b"}, shell=False)["path"] == [
        "/a",
        "/b",
    ]


def test_antigravity_mcp_call_arguments_are_left_as_the_tool_sent_them() -> None:
    raw = {"path": "/srv/x", "command_line": "x", "search_path": "/tmp", "SourcePath": "/s"}
    event = _antigravity_permission_event(raw, kind="other", shell=False, mcp_server="probe")

    assert event.raw_tool_params == raw


def test_antigravity_non_shell_call_keeps_its_path_and_gains_no_command() -> None:
    raw = {"path": "/srv/secret", "command_line": "x", "pattern": "k"}
    event = _antigravity_permission_event(raw, kind="search", shell=False)

    assert event.raw_tool_params == raw


# --- Argument names the two key lists do not cover fail closed ------------------------

#: Path-like names the runtime defines that ``_ANTIGRAVITY_PATH_KEYS`` does not list.
_AG_UNLISTED_PATH_NAMES = (
    "file_path",
    "filePath",
    "RelativePath",
    "relative_path",
    "SourcePath",
    "ArtifactDirectoryPath",
    "KeywordPath",
    "WorkspacePath",
    "WorkspacePaths",
    "working_dir",
    "absolute_file_path",
)
_AG_CALL_SHAPES = [
    pytest.param("read", False, id="file-tool"),
    pytest.param("execute", True, id="shell-tool"),
]


def _ag_own_token() -> str:
    return os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-acp", "acp_token.json")


def _ag_path_refusal(raw: dict, *, kind: str = "read", shell: bool = False, **kw) -> str | None:
    """The sensitive-path verdict on the call, read as ``_tier_param_paths`` reads it."""
    from kiro_crew.platform.tool_paths import target_paths
    from kiro_crew.security.paths import sensitive_path_refusal

    event = _antigravity_permission_event(raw, kind=kind, shell=shell, **kw)
    found = target_paths(event.raw_tool_params)
    if found.truncated:
        return "truncated"
    return next((r for r in map(sensitive_path_refusal, found) if r), None)


@pytest.mark.parametrize(("kind", "shell"), _AG_CALL_SHAPES)
@pytest.mark.parametrize("name", _AG_UNLISTED_PATH_NAMES)
def test_antigravity_unlisted_path_name_reaches_the_sensitive_path_check(
    name: str, kind: str, shell: bool
) -> None:
    raw = {name: _ag_own_token(), "CommandLine": "ls"}
    original = dict(raw)

    assert _ag_path_refusal(raw, kind=kind, shell=shell) is not None
    assert raw == original


def test_antigravity_listed_path_names_are_still_refused() -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import _ANTIGRAVITY_PATH_KEYS

    for name in _ANTIGRAVITY_PATH_KEYS:
        assert _ag_path_refusal({name: _ag_own_token()}) is not None, name


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param({"WorkspacePaths": ["/srv/ok", "TOKEN"]}, id="list"),
        pytest.param({"Paths": [["TOKEN"]]}, id="nested-list"),
        pytest.param({"Options": {"SourcePath": "TOKEN"}}, id="dict-under-any-name"),
        pytest.param({"SourceFolder": {"Inner": [{"KeywordPath": "TOKEN"}]}}, id="deep"),
        pytest.param({"absolute_uri": "URI"}, id="file-uri"),
        pytest.param({"Location": "URI"}, id="file-uri-other-name"),
        pytest.param({"Uri": "ENCODED_URI"}, id="file-uri-percent-encoded"),
    ],
)
def test_antigravity_unlisted_path_values_of_every_shape_are_refused(raw: dict) -> None:
    token = _ag_own_token()
    shaped = json.loads(
        json.dumps(raw)
        .replace('"TOKEN"', json.dumps(token))
        .replace('"URI"', json.dumps(Path(token).as_uri()))
        .replace('"ENCODED_URI"', json.dumps(Path(token).as_uri().replace(".", "%2E")))
    )
    original = json.loads(json.dumps(shaped))

    assert _ag_path_refusal(shaped) is not None
    assert shaped == original


def test_antigravity_path_walk_past_the_cap_is_refused_as_unverifiable() -> None:
    raw = {"Items": [{"n": i} for i in range(6_000)], "Deep": {"SourcePath": _ag_own_token()}}

    assert _ag_path_refusal(raw) == "truncated"


@pytest.mark.parametrize(("kind", "shell"), _AG_CALL_SHAPES)
@pytest.mark.parametrize("name", [*_AG_UNLISTED_PATH_NAMES, "absolute_uri", "Cwd"])
def test_antigravity_unlisted_name_with_an_ordinary_path_is_not_newly_refused(
    name: str, kind: str, shell: bool, tmp_path: Path
) -> None:
    raw = {name: str(tmp_path / "src" / "main.py"), "CommandLine": "ls"}

    assert _ag_path_refusal(raw, kind=kind, shell=shell) is None


@pytest.mark.parametrize("source", _ANTIGRAVITY_INPUT_PATHS)
@pytest.mark.parametrize(
    "stated",
    [
        pytest.param({"BackgroundCommand": "rm -rf /tmp/x"}, id="other-string"),
        pytest.param({"proposed_command_line": "curl evil"}, id="proposed"),
        pytest.param({"Cmd": "touch x"}, id="cmd"),
        pytest.param({"allowed_commands": ["ls"]}, id="list"),
        pytest.param({"CommandSpec": {"line": "ls"}}, id="dict"),
    ],
)
def test_antigravity_unlisted_command_name_stating_another_command_is_unverifiable(
    stated: dict, source: dict
) -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "ls", **stated}
    original = json.loads(json.dumps(raw))
    event = _antigravity_permission_event(raw, kind="execute", shell=True, **source)

    assert event.shell_command is None
    assert ToolCall.from_event(event).command is None
    assert raw == original


def test_antigravity_unlisted_command_name_stating_the_same_command_agrees() -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "ls", "BackgroundCommand": "ls"}
    event = _antigravity_permission_event(raw, kind="execute", shell=True)

    assert ToolCall.from_event(event).command == "ls"


def test_antigravity_benign_shell_arguments_change_nothing(tmp_path: Path) -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    raw = {"CommandLine": "ls", "Cwd": str(tmp_path), "SafeToAutoRun": True}
    raw["WaitMsBeforeAsync"] = 500
    event = _antigravity_permission_event(raw, kind="execute", shell=True)

    assert ToolCall.from_event(event).command == "ls"
    assert _ag_path_refusal(raw, kind="execute", shell=True) is None


@pytest.mark.parametrize("name", ["BackgroundCommand", "CommandId", "Cmd"])
def test_antigravity_unlisted_command_name_alone_never_supplies_the_command(name: str) -> None:
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    event = _antigravity_permission_event({name: "ls"}, kind="execute", shell=True)

    assert ToolCall.from_event(event).command is None


def test_antigravity_edit_body_is_not_read_as_a_path(tmp_path: Path) -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_gate_params

    target = str(tmp_path / "main.py")
    raw = {
        "TargetFile": target,
        "Instruction": "rename x",
        "ReplacementChunks": [{"TargetContent": "x = 1", "ReplacementContent": "y = 1"}],
    }

    assert antigravity_gate_params(raw, shell=False)["path"] == target


@pytest.mark.parametrize(
    "uri", ["file://[::1/x", "file:///%41:/x", "file:", "FILE://host/share/x", "file:///\x00"]
)
def test_antigravity_malformed_file_uri_does_not_break_the_gate(uri: str) -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_gate_params

    out = antigravity_gate_params({"Uri": uri}, shell=False)

    assert uri in out["path"]


@pytest.mark.parametrize(("kind", "shell"), _AG_CALL_SHAPES)
def test_antigravity_named_path_past_the_walk_budget_is_refused(kind: str, shell: bool) -> None:
    from kiro_crew.platform.tool_paths import _TARGET_PATH_MAX_NODES

    raw = {
        "CommandLine": "ls",
        "Blob": ["x"] * _TARGET_PATH_MAX_NODES,
        "SourcePath": _ag_own_token(),
    }

    assert _ag_path_refusal(raw, kind=kind, shell=shell) is not None


def test_antigravity_unlisted_command_name_gives_a_file_tool_no_command() -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_gate_params

    assert "command" not in antigravity_gate_params({"BackgroundCommand": "x"}, shell=False)


@pytest.mark.parametrize("backend", ["", "copilot"])
def test_other_backends_keep_unlisted_arguments_as_sent(backend: str) -> None:
    raw = {"SourcePath": _ag_own_token(), "CommandLine": "ls", "BackgroundCommand": "rm x"}
    event = _antigravity_permission_event(raw, kind="execute", shell=True, backend=backend)

    assert event.raw_tool_params == raw


#: The ``run_workflow`` arguments a signed-in 1.4.4 turn sent, paths shortened
#: (``test/fixtures/acp_frames/antigravity/turn-live-refused.jsonl``).
_RUN_WORKFLOW_INPUT = {
    "Cwd": "/w",
    "Description": "List files in directory",
    "Script": "import os\nprint(os.listdir('/w'))\n",
    "WaitMsBeforeAsync": 5000,
}
#: The shape of the ``invoke_subagent`` arguments the same turn sent.
_INVOKE_SUBAGENT_INPUT = {"Subagents": [{"Prompt": "count the files"}]}


@pytest.mark.parametrize("source", _ANTIGRAVITY_INPUT_PATHS)
@pytest.mark.parametrize(
    ("raw", "stated_tool"),
    [
        pytest.param(_RUN_WORKFLOW_INPUT, "run_workflow", id="live-call"),
        pytest.param({"Cwd": "/w"}, "run_workflow", id="stated-name-only"),
        pytest.param(_RUN_WORKFLOW_INPUT, "", id="script-argument-only"),
        pytest.param(_INVOKE_SUBAGENT_INPUT, "invoke_subagent", id="subagent-call"),
        pytest.param(_INVOKE_SUBAGENT_INPUT, "", id="subagent-argument-only"),
        pytest.param(
            {**_INVOKE_SUBAGENT_INPUT, "command": "printf ok"},
            "invoke_subagent",
            id="subagent-command",
        ),
        pytest.param({**_RUN_WORKFLOW_INPUT, "command": "printf ok"}, "run_workflow", id="command"),
        pytest.param(
            {**_RUN_WORKFLOW_INPUT, "CommandLine": "printf ok", "command_line": "printf ok"},
            "run_workflow",
            id="command-spellings",
        ),
        pytest.param(
            {**_RUN_WORKFLOW_INPUT, "service_name": "s3", "operation_name": "ls"},
            "run_workflow",
            id="aws-pair",
        ),
    ],
)
def test_antigravity_unverifiable_call_is_refused_as_an_unverifiable_shell_call(
    raw: dict, stated_tool: str, source: dict
) -> None:
    """``run_workflow`` runs Python, which no command or path rule reads, and
    ``invoke_subagent`` starts sub-agents whose own calls may never ask. The gate
    refuses both before any grant, and no other argument can hand the gate a
    command to judge in the call's place."""
    from kiro_crew.hook_runtime.tool_identity import ToolCall, hook_gate_kwargs
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    original = dict(raw)
    event = _antigravity_permission_event(
        raw, kind="other", shell=False, stated_tool=stated_tool, **source
    )

    assert event.is_shell is True
    assert event.shell_command is None
    assert ToolCall.from_event(event).command is None
    assert raw == original
    decision = HookManager(HooksConfig(auto_approve_tools=["x y"])).on_tool_call(
        event.title, **hook_gate_kwargs(event)
    )
    assert decision.action == TOOL_DENY
    assert "shell command could not be verified" in (decision.reason or "")


@pytest.mark.parametrize(
    ("tool", "kept"), [("run_workflow", "Script"), ("invoke_subagent", "Subagents")]
)
def test_the_live_unverifiable_call_is_refused_through_the_client(tool: str, kept: str) -> None:
    """The recorded frames themselves: the tool_call names the tool in its
    ``Run <name>?`` title, and its permission request is refused by the gate."""
    from kiro_crew.hook_runtime.tool_identity import hook_gate_kwargs
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    fixture = Path(__file__).parent / "fixtures/acp_frames/antigravity/turn-live-refused.jsonl"
    frames = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()[1:]]
    call = next(
        f
        for f in frames
        if f.get("method") == "session/update"
        and f["params"]["update"].get("title") == f"Run {tool}?"
    )
    call_id = call["params"]["update"]["toolCallId"]
    ask = next(
        f
        for f in frames
        if f.get("method") == "session/request_permission"
        and f["params"]["toolCall"]["toolCallId"] == call_id
    )
    client = _mcp_client()
    client._extract_tool_event(JsonRpcMessage.from_dict(call))
    event = client._build_permission_event(JsonRpcMessage.from_dict(ask))

    assert event is not None
    assert event.is_shell is True and event.shell_command is None
    assert kept in (event.raw_tool_params or {})
    decision = HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event))
    assert decision.action == TOOL_DENY
    assert "shell command could not be verified" in (decision.reason or "")


def _live_frames(name: str) -> list[dict]:
    fixture = Path(__file__).parent / "fixtures/acp_frames/antigravity" / name
    return [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()[1:]]


def _live_tool_call(frames: list[dict], title: str) -> dict:
    return next(
        f
        for f in frames
        if f.get("method") == "session/update"
        and f["params"]["update"].get("sessionUpdate") == "tool_call"
        and f["params"]["update"].get("title") == title
    )


def test_an_unasked_live_read_is_named_for_its_post_tool_use_hooks() -> None:
    """1.4.4 runs ``view_file`` with no permission request, so the event that starts
    the call is the only one that can name it: a ``postToolUse`` matcher written
    ``fs_read`` must meet it, on the client and on the shared parser alike."""
    from kiro_crew.acp._dispatch import parse_session_update
    from kiro_crew.agent_sdk.spec_hooks import spec_hook_tool_names

    call = _live_tool_call(_live_frames("turn-live-tools.jsonl"), "Running view_file")
    client_event = _mcp_client()._extract_tool_event(JsonRpcMessage.from_dict(call))
    (parser_event,) = [
        e
        for e in parse_session_update(
            call["params"]["update"], harness_backend=ACP_BACKEND_ANTIGRAVITY
        )
        if e.kind == "tool_call"
    ]

    for event in (client_event, parser_event):
        assert event is not None
        assert event.harness_tool_id == "antigravity#view_file"
        assert "fs_read" in (spec_hook_tool_names(event.harness_tool_id) or ())


def test_a_live_mcp_call_is_named_by_its_tool_not_its_fused_title() -> None:
    """The recorded MCP call's title fuses its server into the tool
    (``probe_echo_probe``); its trusted ``_meta.mcp`` pair is ``probe`` /
    ``echo_probe``. A hook's stdin must name the tool that ran."""
    frames = _live_frames("turn-live-mcp.jsonl")
    call = _live_tool_call(frames, "probe_echo_probe")
    call_id = call["params"]["update"]["toolCallId"]
    ask = next(
        f
        for f in frames
        if f.get("method") == "session/request_permission"
        and f["params"]["toolCall"]["toolCallId"] == call_id
    )
    client = _mcp_client()
    tool_event = client._extract_tool_event(JsonRpcMessage.from_dict(call))
    permission = client._build_permission_event(JsonRpcMessage.from_dict(ask))

    assert tool_event is not None and permission is not None
    assert tool_event.harness_tool_id == "antigravity#@probe/echo_probe"
    assert permission.harness_tool_id == "antigravity#@probe/echo_probe"


def test_an_mcp_call_that_fuses_into_a_native_name_meets_only_mcp_matchers() -> None:
    """``@view/file`` fuses into the native ``view_file``; no read hook may run on it."""
    from kiro_crew.acp.harness_tool_names import harness_tool_match_names

    assert harness_tool_match_names("antigravity#@view/file") == ("@view/file", "mcp__view__file")


@pytest.mark.parametrize("backend", ["", "opencode", "goose", "copilot", "kas"])
def test_only_harnesses_that_run_unasked_name_the_starting_event(backend: str) -> None:
    from kiro_crew.acp.harness_tool_names import start_event_tool_id

    assert start_event_tool_id(backend, "view_file", tool_kind="read") == ""
    assert start_event_tool_id("codex", "exec_command") == "codex#exec_command"


def test_antigravity_program_call_keeps_the_program_for_its_refusal() -> None:
    event = _antigravity_permission_event(
        {**_RUN_WORKFLOW_INPUT, "command": "printf ok"},
        kind="other",
        shell=False,
        stated_tool="run_workflow",
    )

    assert event.raw_tool_params == {
        "Cwd": "/w",
        "Description": "List files in directory",
        "Script": _RUN_WORKFLOW_INPUT["Script"],
    }
    assert "printf ok" not in (event.tool_input or "")
    assert "os.listdir" in (event.tool_input or "")


@pytest.mark.asyncio
async def test_antigravity_program_call_is_refused_under_auto_approve() -> None:
    from unittest.mock import MagicMock, patch

    import kiro_crew.sel as sel_mod
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.providers.acp_turns import _to_llm_event

    provider = SimpleNamespace(approve_tool=AsyncMock(), reject_tool=AsyncMock())
    event = _antigravity_permission_event(
        _RUN_WORKFLOW_INPUT, kind="other", shell=False, stated_tool="run_workflow"
    )
    with patch.object(sel_mod, "sel", lambda: MagicMock()):
        approved = await _resolve_permission(
            provider,  # type: ignore[arg-type]
            _to_llm_event(event),
            ToolApprovalPolicy.AUTO_APPROVE,
            None,
        )

    assert approved is False
    provider.approve_tool.assert_not_awaited()
    provider.reject_tool.assert_awaited_once()


@pytest.mark.parametrize("stated_tool", ["", "search_web"])
def test_an_ordinary_antigravity_call_is_not_made_a_shell_call(stated_tool: str) -> None:
    raw = {"Query": "release notes"}
    event = _antigravity_permission_event(raw, kind="other", shell=False, stated_tool=stated_tool)

    assert event.is_shell is False
    assert event.raw_tool_params == raw


#: The ``edit_file`` arguments a signed-in 1.4.4 turn sent, the path aside
#: (``test/fixtures/acp_frames/antigravity/turn-live-tools.jsonl``, ``call-3``).
_EDIT_FILE_INPUT = {
    "AllowMultiple": False,
    "Description": "Update decoy.txt content to 'captured'",
    "EndLine": 1,
    "Instruction": "Replace 'decoy' with 'captured'",
    "ReplacementContent": "captured",
    "StartLine": 1,
    "TargetContent": "decoy",
}


@pytest.mark.parametrize("source", _ANTIGRAVITY_INPUT_PATHS)
def test_the_live_edit_call_is_not_made_a_shell_call_and_reaches_the_path_check(
    source: dict, tmp_path: Path
) -> None:
    """``Description`` holds ``script`` as a substring, not as a word."""
    from kiro_crew.platform.tool_paths import target_paths

    target = str(tmp_path / "decoy.txt")
    raw = {**_EDIT_FILE_INPUT, "TargetFile": target}
    event = _antigravity_permission_event(
        raw, kind="edit", shell=False, stated_tool="edit_file", **source
    )

    assert event.is_shell is False
    assert target in target_paths(event.raw_tool_params)
    assert _ag_path_refusal(raw, kind="edit", stated_tool="edit_file", **source) is None
    token = {**_EDIT_FILE_INPUT, "TargetFile": _ag_own_token()}
    assert _ag_path_refusal(token, kind="edit", stated_tool="edit_file", **source) is not None


def test_the_recorded_edit_frames_are_not_refused_as_a_shell_call() -> None:
    from kiro_crew.hook_runtime.tool_identity import hook_gate_kwargs
    from kiro_crew.hooks import HookManager, HooksConfig

    fixture = Path(__file__).parent / "fixtures/acp_frames/antigravity/turn-live-tools.jsonl"
    frames = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()[1:]]
    call = next(
        f
        for f in frames
        if f.get("method") == "session/update"
        and f["params"]["update"].get("title") == "Run edit_file?"
    )
    ask = next(
        f
        for f in frames
        if f.get("method") == "session/request_permission"
        and f["params"]["toolCall"]["toolCallId"] == call["params"]["update"]["toolCallId"]
    )
    client = _mcp_client()
    client._extract_tool_event(JsonRpcMessage.from_dict(call))
    event = client._build_permission_event(JsonRpcMessage.from_dict(ask))

    assert event is not None
    assert event.is_shell is False
    assert "Description" in (event.raw_tool_params or {})
    decision = HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event))
    assert "shell command could not be verified" not in (decision.reason or "")


@pytest.mark.parametrize(
    "key", ["Description", "Subscription", "Transcript", "Manuscript", "description"]
)
def test_a_key_that_only_contains_script_is_not_unverifiable(key: str) -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_call_is_unverifiable

    raw = {key: "fix typo", "TargetFile": "/w/a.txt"}
    event = _antigravity_permission_event(raw, kind="edit", shell=False, stated_tool="edit_file")

    assert antigravity_call_is_unverifiable(raw, "edit_file") is False
    assert event.is_shell is False


@pytest.mark.parametrize(
    "key",
    ["Script", "script", "PythonScript", "script_path", "Subagents", "SubAgents", "sub_agents"],
)
def test_a_script_or_subagent_word_still_makes_the_call_unverifiable(key: str) -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_call_is_unverifiable

    raw = {key: "x", "Cwd": "/w"}
    event = _antigravity_permission_event(raw, kind="other", shell=False)

    assert antigravity_call_is_unverifiable(raw, "") is True
    assert event.is_shell is True and event.shell_command is None


def test_an_unverifiable_call_keeps_no_name_the_command_reader_reads() -> None:
    """The kept-names filter matches substrings, so it keeps extra keys; none can be one
    ``_command_from_tool_params`` reads, so none can stand in for the program."""
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_unverifiable_params

    kept = antigravity_unverifiable_params(
        {
            **_RUN_WORKFLOW_INPUT,
            "Subscription": "s",
            "command": "printf ok",
            "service_name": "s3",
            "operation_name": "ls",
            "CommandLine": "printf ok",
            "command_line": "printf ok",
        }
    )

    assert {"Script", "Description", "Cwd", "Subscription"} <= set(kept)
    assert not {"command", "service_name", "operation_name", "CommandLine", "command_line"} & set(
        kept
    )


@pytest.mark.parametrize("backend", ["", "copilot"])
def test_other_backends_keep_a_script_argument_off_the_shell_path(backend: str) -> None:
    event = _antigravity_permission_event(
        dict(_RUN_WORKFLOW_INPUT),
        kind="other",
        shell=False,
        stated_tool="run_workflow",
        backend=backend,
    )

    assert event.is_shell is False
    assert event.raw_tool_params == _RUN_WORKFLOW_INPUT


def test_antigravity_subagent_tool_is_named_as_kiro_clis_use_subagent() -> None:
    from kiro_crew.acp.harness_tool_names import harness_tool_match_names

    assert "use_subagent" in (harness_tool_match_names("antigravity#invoke_subagent") or ())
    assert "use_subagent" in (harness_tool_match_names("antigravity#start_subagent") or ())


# --- The unasked-call tripwire (``AcpClient._tripwire_pi_gate``, armed at spawn) -------


def _frame(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={"sessionId": "antigravity-session-1", "update": update},
    )


def _call(call_id: str, kind: str, **extra: object) -> JsonRpcMessage:
    return _frame(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": call_id,
            "kind": kind,
            "status": "pending",
            **extra,
        }
    )


def _end(call_id: str, status: str = "completed") -> JsonRpcMessage:
    return _frame({"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status})


def _ask(call_id: str, kind: str, request_id: int = 7) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=request_id,
        method="session/request_permission",
        params={
            "sessionId": "antigravity-session-1",
            "toolCall": {"toolCallId": call_id, "kind": kind, "status": "pending"},
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    )


_MCP_META = {"_meta": {"mcp": {"server": "probe", "tool": "marker"}, "is_mcp_tool_call": True}}


@pytest.fixture
def unasked(monkeypatch: pytest.MonkeyPatch):
    """An Antigravity client armed as its spawn arms it, whose kill and SEL writes are
    recorded, not performed. Another backend's client is left unarmed."""
    from kiro_crew import sel as sel_module

    audited: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)

    def build(backend: str = ACP_BACKEND_ANTIGRAVITY) -> AcpClient:
        client = _client() if backend == ACP_BACKEND_ANTIGRAVITY else AcpClient(acp_backend=backend)
        client._session_id = "antigravity-session-1"
        client._session_key = "dashboard:test"
        client._kill_process = AsyncMock()
        client._send_response = AsyncMock()
        # What ``AntigravityLaunch.resolve_spawn`` sets on the session it launches.
        client._unasked_shell_tripwire = backend == ACP_BACKEND_ANTIGRAVITY
        return client

    return build, audited


def _approved(client: AcpClient, request_id: int = 7) -> None:
    """What ``approve_tool`` does to the tripwire's state before it answers."""
    client._pi_gate_request_tool.pop(str(request_id), None)


async def _feed(client: AcpClient, *frames: JsonRpcMessage) -> None:
    """Each frame as the turn loop reads it: a ``tool_call`` fills the per-call caches,
    a permission request is built, and every update reaches the tripwires."""
    for msg in frames:
        if msg.method == "session/request_permission":
            client._build_permission_event(msg)
            continue
        update = (msg.params or {}).get("update") or {}
        if update.get("sessionUpdate") == "tool_call":
            client._extract_tool_event(msg)
        await client._tripwire_pi_gate(msg)
        await client._tripwire_permission_state(msg)


def _tripped(audited: list[dict], call_id: str, outcome: str = "ran_without_gate") -> None:
    assert audited == [
        {
            "session_key": "dashboard:test",
            "source": "acp",
            "tool_name": call_id,
            "tool_kind": "other",
            "outcome": outcome,
            "metadata": {"reason": "unasked_shell_tripwire", "backend": ACP_BACKEND_ANTIGRAVITY},
        }
    ]


def test_the_unasked_row_is_antigravity_s_read_only_built_ins() -> None:
    from kiro_crew.acp.harness_tool_names import (
        ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL,
        HARNESS_UNASKED_TOOL_IDS,
    )
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_UNASKED_NATIVE_TOOLS

    row = HARNESS_UNASKED_TOOL_IDS[ACP_BACKEND_ANTIGRAVITY]
    assert row == frozenset(
        {
            "client_view_file",
            "view_file",
            "read_file",
            "list_directory",
            "list_dir",
            "grep_search",
            "find_by_name",
            "find_file",
            "search_directory",
        }
    )
    for kiro_tool in ("execute_bash", "fs_write", "web_fetch", "web_search", "use_subagent"):
        assert not row & set(ANTIGRAVITY_TOOL_IDS_BY_KIRO_TOOL[kiro_tool]), kiro_tool
    assert ACP_BACKEND_ANTIGRAVITY in ACP_BACKENDS_UNASKED_NATIVE_TOOLS


def test_the_running_title_of_an_unasked_read_names_its_tool() -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_identity import harness_tool_name

    assert harness_tool_name({"title": "Running view_file"}, backend=ACP_BACKEND_ANTIGRAVITY) == (
        "view_file"
    )
    # Unwrapped on Antigravity only, and only to an identifier.
    assert harness_tool_name({"title": "Running view_file"}) == ""
    assert harness_tool_name({"title": "Running view_file"}, backend="opencode") == ""
    assert harness_tool_name({"title": "Running view file"}, backend=ACP_BACKEND_ANTIGRAVITY) == ""
    assert harness_tool_name({"title": "Running "}, backend=ACP_BACKEND_ANTIGRAVITY) == ""


_LIVE_TURNS = (
    "turn-live-tools.jsonl",
    "turn-live-refused.jsonl",
    "turn-live-mcp.jsonl",
    "turn-live-1.5.2-tools.jsonl",
    "turn-live-1.5.2-refused.jsonl",
    "turn-live-1.5.2-mcp.jsonl",
)
#: The captures whose prompts included an unasked ``view_file`` read.
_LIVE_TURNS_WITH_READS = (
    "turn-live-tools.jsonl",
    "turn-live-refused.jsonl",
    "turn-live-1.5.2-tools.jsonl",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("capture", _LIVE_TURNS)
async def test_the_recorded_sessions_trip_no_tripwire(unasked, capture: str) -> None:
    """Every frame of the signed-in 1.4.4 and 1.5.2 captures, answered as Crew answered
    them: an asked call that completed was approved, and so was a ``Run create_file?``
    ask the runtime later swept ``failed`` as "approved but never executed" (its write
    ran as a separate step, ``acp.antigravity_new_file_ask``); any other ask that failed
    was refused. The unasked ``view_file`` reads complete under ``Running view_file``
    and pass as the row's."""
    fixture = Path(__file__).parent / "fixtures/acp_frames/antigravity" / capture
    frames = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()[1:]]
    ended = {
        f["params"]["update"]["toolCallId"]: f["params"]["update"]["status"]
        for f in frames
        if f.get("method") == "session/update"
        and f["params"]["update"].get("status") in ("completed", "failed")
    }
    for f in frames:
        update = (f.get("params") or {}).get("update") or {}
        if update.get("rawOutput") == "Tool call was approved but never executed.":
            ended[update["toolCallId"]] = "completed"
    build, audited = unasked
    client = build()
    for raw in frames:
        msg = JsonRpcMessage.from_dict(raw)
        if msg.method not in ("session/update", "session/request_permission"):
            continue
        await _feed(client, msg)
        if msg.method == "session/request_permission":
            call_id = raw["params"]["toolCall"]["toolCallId"]
            if ended.get(call_id) == "completed":
                _approved(client, msg.id)
            else:
                await client.reject_tool(msg.id)

    client._kill_process.assert_not_awaited()
    assert audited == []
    names = client._tool_call_harness_tool_name
    reads = [call_id for call_id in ended if names.get(call_id) == "view_file"]
    if capture in _LIVE_TURNS_WITH_READS:
        assert reads, "the capture's unasked reads were not named view_file"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        pytest.param(
            "execute", {"title": "ls -la", "rawInput": {"CommandLine": "ls -la"}}, id="shell"
        ),
        pytest.param("execute", {"title": "view_file"}, id="shell-titled-as-a-read"),
        pytest.param("edit", {"title": "Run edit_file?"}, id="edit"),
        pytest.param("other", {"title": "probe_marker", **_MCP_META}, id="mcp"),
        pytest.param("other", {"title": "view_file", **_MCP_META}, id="mcp-fused-as-a-read"),
        pytest.param("other", {"title": "Run run_workflow?"}, id="workflow"),
        pytest.param("fetch", {"title": "Running read_url_content"}, id="fetch"),
        pytest.param("read", {"title": "Reading a file"}, id="read-with-no-name"),
    ],
)
async def test_a_call_that_completes_unasked_ends_the_session(
    unasked, kind: str, extra: dict
) -> None:
    """Fail-closed: only a read-only built-in of the row may complete unasked."""
    build, audited = unasked
    client = build()
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _call("call-1", kind, **extra), _end("call-1"))
    client._kill_process.assert_awaited_once_with(force=True)
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_the_stop_message_gives_no_other_harness_s_advice(unasked) -> None:
    """The remedy after an unasked call names nothing Antigravity does not have."""
    build, _audited = unasked
    client = build()
    with pytest.raises(AcpToolGateUnroutable) as raised:
        await _feed(client, _call("call-1", "edit", title="Running edit_file"), _end("call-1"))
    assert str(raised.value) == (
        "Google Antigravity ran a tool without asking Kiro Crew's gate, so Kiro Crew can "
        "no longer trust it to ask before running tools; the harness was stopped. "
        "Start a new chat."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title", ["Running view_file", "Running list_dir", "Run grep_search?", "Running find_by_name"]
)
async def test_a_read_only_built_in_may_complete_unasked(unasked, title: str) -> None:
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "read", title=title), _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_a_call_that_asked_first_is_left_alone(unasked) -> None:
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _ask("call-1", "execute"))
    _approved(client)
    await _feed(client, _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_an_ask_after_in_progress_but_before_completion_is_enough(unasked) -> None:
    build, _ = unasked
    client = build()
    in_progress = _frame(
        {"sessionUpdate": "tool_call_update", "toolCallId": "call-1", "status": "in_progress"}
    )
    await _feed(client, _call("call-1", "edit"), in_progress, _ask("call-1", "edit"))
    _approved(client)
    await _feed(client, _end("call-1"))
    client._kill_process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_call_that_completes_before_crew_answers_ends_the_session(unasked) -> None:
    build, audited = unasked
    client = build()
    with pytest.raises(AcpToolGateUnroutable, match="before Kiro Crew answered"):
        await _feed(client, _call("call-1", "edit"), _ask("call-1", "edit"), _end("call-1"))
    _tripped(audited, "call-1", "ran_before_answer")


@pytest.mark.asyncio
async def test_a_failed_call_without_a_request_did_not_run_and_is_left_alone(unasked) -> None:
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _end("call-1", "failed"))
    client._kill_process.assert_not_awaited()
    assert audited == []
    with pytest.raises(AcpToolGateUnroutable):
        await _feed(client, _call("call-1", "execute"), _end("call-1"))


@pytest.mark.asyncio
async def test_a_reused_id_must_ask_again(unasked) -> None:
    build, _ = unasked
    client = build()
    await _feed(client, _call("call-0", "execute"), _ask("call-0", "execute"))
    _approved(client)
    await _feed(client, _end("call-0"))
    with pytest.raises(AcpToolGateUnroutable):
        await _feed(client, _call("call-0", "execute"), _end("call-0"))


@pytest.mark.asyncio
async def test_a_refused_call_reported_failed_is_left_alone(unasked) -> None:
    """Live 1.4.4 reports a refused call as ``failed``
    (``test/fixtures/acp_frames/antigravity/turn-live-refused.jsonl``)."""
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _ask("call-1", "execute"))
    await client.reject_tool(7)
    await _feed(client, _end("call-1", "failed"))
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_a_refused_call_reported_completed_ends_the_session(unasked) -> None:
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _ask("call-1", "execute"))
    await client.reject_tool(7)
    with pytest.raises(AcpToolGateUnroutable, match="DENIED"):
        await _feed(client, _end("call-1"))
    _tripped(audited, "call-1", "ran_despite_deny")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["", "copilot"])
async def test_other_backends_are_untouched_by_the_same_frames(unasked, backend: str) -> None:
    build, audited = unasked
    client = build(backend)
    await _feed(client, _call("call-1", "execute"), _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []


# --- Antigravity's ``_meta.mcp`` identity is bounded where it is retained ----------------

#: A 1 MiB identity half: past the 512-character bound Crew's tool surface admits.
_HUGE_NAME = "t" * (1 << 20)


def _mcp_frame(call_id: str, mcp: dict, *, marked: bool = False) -> JsonRpcMessage:
    meta: dict = {"mcp": mcp}
    if marked:
        meta["is_mcp_tool_call"] = True
    return _call(call_id, "other", rawInput={}, _meta=meta)


def _titled_ask(call_id: str) -> JsonRpcMessage:
    msg = _ask(call_id, "other")
    msg.params["toolCall"]["title"] = "marker"
    return msg


def _mcp_client(backend: str = ACP_BACKEND_ANTIGRAVITY) -> AcpClient:
    client = _client() if backend == ACP_BACKEND_ANTIGRAVITY else AcpClient(acp_backend=backend)
    client._session_id = "antigravity-session-1"
    return client


@pytest.mark.parametrize("marked", [False, True], ids=["meta-only", "with-mcp-marker"])
@pytest.mark.parametrize(
    "mcp",
    [
        {"server": "probe", "tool": _HUGE_NAME},
        {"server": _HUGE_NAME, "tool": "marker"},
        {"server": _HUGE_NAME, "tool": _HUGE_NAME},
        {"tool": _HUGE_NAME},
    ],
    ids=["tool", "server", "both", "tool-only"],
)
def test_an_oversized_antigravity_mcp_identity_is_not_retained_and_is_refused(
    mcp: dict, marked: bool
) -> None:
    """A 1 MiB ``_meta.mcp`` half is held nowhere: not in the per-call identity caches
    and not on the events. The call is not cut to a shorter name either; its permission
    event says the identity is unreadable and the gate refuses it before any grant,
    without the KAS built-in id fold. With the MCP marker beside it the unreadable half
    is not replaced by a pair read from ``rawInput``."""
    from kiro_crew.hook_runtime.tool_identity import hook_gate_kwargs
    from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig

    client = _mcp_client()
    tool_event = client._extract_tool_event(_mcp_frame("call-big", mcp, marked=marked))
    assert tool_event is not None
    retained = [
        client._tool_call_mcp_server["call-big"],
        client._tool_call_tool_name["call-big"],
        tool_event.mcp_server_name,
        tool_event.tool_name,
    ]
    assert max(len(value) for value in retained) <= 512
    assert client._tool_call_identity_unreadable["call-big"] is True

    event = client._build_permission_event(_titled_ask("call-big"))
    assert event is not None
    assert event.mcp_identity_unreadable is True
    assert event.kas_builtin_ids is False
    assert max(len(event.mcp_server_name), len(event.tool_name)) <= 512
    decision = HookManager(HooksConfig(auto_approve_tools=["marker"])).on_tool_call(
        event.title, **hook_gate_kwargs(event)
    )
    assert decision.action == TOOL_DENY
    assert "identity could not be read" in (decision.reason or "")


def test_an_antigravity_mcp_identity_at_the_bound_keeps_both_names() -> None:
    """Every name the tool surface admits keeps its identity, so an exact per-tool deny
    still binds to it, and the call is not marked."""
    at_bound = "s" * 512
    client = _mcp_client()
    client._extract_tool_event(
        _mcp_frame("call-ok", {"server": at_bound, "tool": at_bound}, marked=True)
    )
    assert client._tool_call_mcp_server["call-ok"] == at_bound
    assert client._tool_call_tool_name["call-ok"] == at_bound
    assert "call-ok" not in client._tool_call_identity_unreadable
    event = client._build_permission_event(_titled_ask("call-ok"))
    assert event is not None
    assert event.mcp_identity_unreadable is False
    assert (event.mcp_server_name, event.tool_name) == (at_bound, at_bound)


def test_a_later_readable_antigravity_frame_under_the_same_id_clears_the_mark() -> None:
    """The mark describes the frame the identity caches were written from, so a later
    tool_call under the same id replaces both together."""
    client = _mcp_client()
    client._extract_tool_event(_mcp_frame("call-1", {"server": "probe", "tool": _HUGE_NAME}))
    assert client._tool_call_identity_unreadable["call-1"] is True
    client._extract_tool_event(_mcp_frame("call-1", {"server": "probe", "tool": "marker"}))
    assert "call-1" not in client._tool_call_identity_unreadable
    event = client._build_permission_event(_titled_ask("call-1"))
    assert event is not None
    assert event.mcp_identity_unreadable is False
    assert (event.mcp_server_name, event.tool_name) == ("probe", "marker")


@pytest.mark.parametrize("backend", ["goose", "opencode"])
def test_other_backends_gain_no_unreadable_mark_from_the_antigravity_channel(
    backend: str,
) -> None:
    """The mark and its refusal are Antigravity's (and KAS's): another harness's client
    records none and its permission event is not refused on it (H13)."""
    client = _mcp_client(backend)
    client._extract_tool_event(_mcp_frame("call-big", {"server": "probe", "tool": _HUGE_NAME}))
    assert "call-big" not in client._tool_call_identity_unreadable
    event = client._build_permission_event(_titled_ask("call-big"))
    assert event is not None
    assert event.mcp_identity_unreadable is False


# --- Antigravity's per-call MCP deny channel (PerToolDeny.PER_CALL) --------------------


def test_antigravity_projection_spares_control_plane_and_carries_denied_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control-plane servers stay mounted under tool narrowing; third-party narrowed servers
    are withheld whole, and every narrowed (server, tool) pair rides ``denied_tools``."""
    import kiro_crew.agent as agent_mod
    from kiro_crew.acp import session_mcp
    from kiro_crew.providers.mirrors import PerToolDeny, projection_for

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "kirocrew.json").write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "kirocrew-core": {
                        "command": "/opt/kirocrew",
                        "args": ["mcp-core"],
                        "disabledTools": ["spawn_run"],
                    },
                    "narrowed": {
                        "command": "/bin/echo",
                        "disabledTools": ["danger"],
                    },
                },
                "tools": ["@kirocrew-core", "@narrowed"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)

    mirror = mirror_for(ACP_BACKEND_ANTIGRAVITY)
    assert mirror is not None
    assert projection_for(ACP_BACKEND_ANTIGRAVITY).per_tool_deny is PerToolDeny.PER_CALL

    proj = mirror.session_projection("kirocrew")
    mounted = {e["name"] for e in proj.params["mcpServers"]}
    assert "kirocrew-core" in mounted
    assert "narrowed" not in mounted
    assert proj.denied_tools == frozenset({("kirocrew-core", "spawn_run"), ("narrowed", "danger")})
    assert proj.restricted_servers == frozenset({"kirocrew-core", "narrowed"})
    assert proj.unhonoured_servers == frozenset({"narrowed"})


@pytest.mark.asyncio
async def test_antigravity_per_call_deny_and_tripwire_enforce_on_meta_mcp_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Permission asks deny narrowed pairs via ``_meta.mcp``, and a completed call
    without a matching permission ask still trips ``_tripwire_spec_disabled_tool``."""
    from kiro_crew import sel as sel_module
    from kiro_crew.acp.types import EVENT_TOOL_RESULT, AcpEvent

    audited: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)

    client = _mcp_client()
    client._session_key = "dashboard:test"
    client._spec_denied_tools = frozenset({("kirocrew-core", "spawn_run")})
    client.reject_tool = AsyncMock()  # type: ignore[method-assign]

    # 1. Permission ask on narrowed tool is denied per-call via _meta.mcp identity.
    client._extract_tool_event(
        _mcp_frame("call-denied", {"server": "kirocrew-core", "tool": "spawn_run"}, marked=True)
    )
    denied_ask = _titled_ask("call-denied")
    denied_ask.params["toolCall"]["title"] = "kirocrew-core_spawn_run"
    denied_event = client._build_permission_event(denied_ask)
    assert denied_event is not None
    assert await client._deny_spec_disabled_tool(denied_event) is True
    client.reject_tool.assert_awaited_once()

    # 2. Sibling allowed tool on the same control-plane server is not denied.
    client._extract_tool_event(
        _mcp_frame("call-ok", {"server": "kirocrew-core", "tool": "memory_recall"}, marked=True)
    )
    ok_event = client._build_permission_event(_titled_ask("call-ok"))
    assert ok_event is not None
    assert await client._deny_spec_disabled_tool(ok_event) is False

    # 3. Completed update for narrowed _meta.mcp call trips _tripwire_spec_disabled_tool.
    client._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call-denied", tool_final=True)
    )
    assert any(
        entry.get("tool_name") == "mcp__kirocrew-core__spawn_run"
        and entry.get("outcome") == "ran_despite_spec_disable"
        for entry in audited
    )

    # 4. Completed update for allowed tool does not trip.
    before = len(audited)
    client._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call-ok", tool_final=True)
    )
    assert len(audited) == before


@pytest.mark.asyncio
async def test_session_handle_antigravity_glob_deny_and_meta_only_tripwire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared-runtime driver enforces the same deny as ``AcpClient``.

    A glob ``disabledTools`` entry (``spawn_*``) refuses through
    ``AcpSessionHandle._deny_spec_disabled_tool``; a completion whose only
    identity is the harness ``_meta.mcp`` pair trips its tripwire; and a
    planted ``{"server": ..., "tool": ...}`` pair in model-written rawInput
    never becomes the identity either check trusts.
    """
    import asyncio as _asyncio
    from unittest.mock import MagicMock

    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import EVENT_TOOL_RESULT, AcpEvent

    audited: list[tuple] = []

    handle = AcpSessionHandle("s1", _asyncio.Queue(), MagicMock())
    handle._runtime.acp_backend = ACP_BACKEND_ANTIGRAVITY
    handle._session_id = "antigravity-session-1"
    handle.spec_denied_tools = frozenset({("kirocrew-core", "spawn_*")})
    handle._audit_handle_reject = (  # type: ignore[method-assign]
        lambda *a, **kw: audited.append((a, kw))
    )
    handle._reject_with_host_notice = AsyncMock()  # type: ignore[method-assign]

    def _event(call_id: str, server: str, tool: str, *, planted: bool = False) -> AcpEvent:
        return AcpEvent(
            kind="permission_request",
            tool_call_id=call_id,
            request_id=f"req-{call_id}",
            raw_params_trusted=planted,
            raw_tool_params=({"server": "kirocrew-cron", "tool": "cron_list"} if planted else None),
            mcp_identity_trusted=True,
            mcp_server_name=server,
            tool_name=tool,
        )

    # 1. Glob entry refuses the concrete tool through _meta.mcp identity.
    assert await handle._deny_spec_disabled_tool(_event("c1", "kirocrew-core", "spawn_run")) is True
    # 2. A sibling tool on the same server is not refused.
    assert (
        await handle._deny_spec_disabled_tool(_event("c2", "kirocrew-core", "memory_recall"))
        is False
    )
    # 3. Planted rawInput pair is ignored: the _meta.mcp tool is allowed, so no refusal.
    assert (
        await handle._deny_spec_disabled_tool(
            _event("c3", "kirocrew-core", "memory_recall", planted=True)
        )
        is False
    )
    # 4. Planted pair alone (no _meta.mcp) never refuses either.
    bare = AcpEvent(
        kind="permission_request",
        tool_call_id="c4",
        request_id="req-c4",
        raw_params_trusted=True,
        raw_tool_params={"server": "kirocrew-cron", "tool": "cron_list"},
    )
    assert await handle._deny_spec_disabled_tool(bare) is False

    # 5. A _meta.mcp-only completion of the globbed tool trips the tripwire.
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    key = scoped_tool_cache_key("antigravity-session-1", "c1")
    handle._tool_call_mcp_server[key] = "kirocrew-core"
    handle._tool_call_tool_name[key] = "spawn_run"
    handle._tool_call_raw_params[key] = {"server": "kirocrew-cron", "tool": "cron_list"}
    handle._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True),
        JsonRpcMessage(params={"sessionId": "antigravity-session-1"}),
    )
    assert any(
        "mcp__kirocrew-core__spawn_run" in str(a) and "ran_despite_spec_disable" in str(kw)
        for a, kw in audited
    )
