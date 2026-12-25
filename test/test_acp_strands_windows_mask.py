"""The Strands harness on native Windows, behind the harness mask.

Provider keys and MCP header, env and URL values reach the worker through files
another masked session of the same user can read, so on Windows a launch that
needs one is refused or leaves the server out. Each test states the other
platforms' behaviour beside it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.agent_sdk.backends import ACP_BACKEND_STRANDS

STRANDS = ACP_BACKEND_STRANDS


def test_windows_refuses_a_launch_that_needs_provider_keys(monkeypatch, tmp_path) -> None:
    """Windows: the Low scratch window is readable by other masked sessions.

    Linux and macOS keep writing the one-time file
    (``test_vault_keys_go_to_a_one_time_file_never_the_launch_env``).
    """
    from kiro_crew.acp.client import AcpToolGateUnroutable
    from kiro_crew.acp.harness import strands_keys

    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(strands_mod, "_strands_vault_env", lambda: {"OPENAI_API_KEY": "sk"})
    launch = strands_mod.StrandsLaunch()
    launch._session = SimpleNamespace(_scratch_dir=tmp_path, _shared_scratch=None)
    env: dict[str, str] = {}

    async def to_thread(fn, *args):
        return fn(*args)

    with pytest.raises(AcpToolGateUnroutable, match="issues/56055"):
        asyncio.run(launch.prepare_spawn_env(env, to_thread=to_thread))
    assert strands_keys.KEYS_FILE_ENV not in env
    assert "sk" not in env.values()
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_windows_runs_a_keyless_local_provider(monkeypatch, tmp_path) -> None:
    """A keyless loopback entry launches with a placeholder key, a base URL and a
    wire flag: none is a credential, so Windows writes them as Linux and macOS do."""
    from kiro_crew.acp.harness import strands_keys
    from kiro_crew.config.strands_providers import NO_KEY_PLACEHOLDER

    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    settings = {"OPENAI_API_KEY": NO_KEY_PLACEHOLDER, "OPENAI_BASE_URL": "http://127.0.0.1:8000/v1"}
    monkeypatch.setattr(strands_mod, "_strands_entry_env", lambda *_a: dict(settings))
    launch = strands_mod.StrandsLaunch()
    launch._session = SimpleNamespace(_scratch_dir=tmp_path, _shared_scratch=None)
    launch._entry_names = dict(settings)
    launch._preset_flags = strands_mod.strands_entry_flags(
        {"wire": "openai-chat", "preset": "", "headers": {}}
    )
    env: dict[str, str] = {}

    async def to_thread(fn, *args):
        return fn(*args)

    asyncio.run(launch.prepare_spawn_env(env, to_thread=to_thread))
    written = json.loads(Path(env[strands_keys.KEYS_FILE_ENV]).read_text(encoding="utf-8"))
    assert {k: written[k] for k in settings} == settings


@pytest.mark.parametrize(
    ("settings", "refused"),
    [
        ({"OPENAI_API_KEY": "secret://vault/STRANDS_P_X_KEY"}, True),
        ({"KIROCREW_STRANDS_HEADER_1": "secret://vault/STRANDS_P_X_HEADER"}, True),
        ({"SOME_FUTURE_NAME": ""}, True),
        ({"OPENAI_API_KEY": "no-key", "OPENAI_BASE_URL": "http://127.0.0.1:1/v1"}, False),
        ({"AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "us-east-1"}, False),
        ({"OPENAI_BASE_URL": "https://proxy.example/v1?token=t"}, True),
        ({"OPENAI_BASE_URL": "https://user:pw@proxy.example/v1"}, True),
        ({"OPENAI_BASE_URL": "https://proxy.example/v1#t"}, True),
        ({"OPENAI_BASE_URL": "https://proxy.example/v1/t0ken"}, True),
        ({"OPENAI_BASE_URL": "http://127.0.0.1:8000/v1"}, False),
        ({"OLLAMA_HOST": "127.0.0.1:11434"}, False),
        ({"OLLAMA_HOST": "localhost:11434"}, False),
        ({"OLLAMA_HOST": "gpu.example:11434"}, True),
        ({}, False),
    ],
)
def test_only_a_credential_is_refused_on_windows(monkeypatch, settings, refused) -> None:
    """An unknown name fails closed; Linux and macOS never refuse here."""
    from kiro_crew.acp.client import AcpToolGateUnroutable

    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", False)
    strands_mod._refuse_windows_provider_keys(dict(settings))
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    if refused:
        with pytest.raises(AcpToolGateUnroutable, match="issues/56055"):
            strands_mod._refuse_windows_provider_keys(dict(settings))
    else:
        strands_mod._refuse_windows_provider_keys(dict(settings))


def test_the_windows_key_refusal_comes_before_the_masked_read_back() -> None:
    """The read-back's mask labels the project writable, so a launch refused for its
    keys must be refused before it starts."""
    import inspect

    source = inspect.getsource(strands_mod.StrandsLaunch.resolve_spawn)
    assert source.index("_refuse_windows_provider_keys(") < source.index("self._prove_gate(")


def _mcp_element(name: str, **pairs: list) -> dict:
    return {"name": name, "command": "srv", "args": [], **pairs}


def test_windows_leaves_out_every_mcp_server_whose_headers_or_env_carry_a_value(
    monkeypatch,
) -> None:
    """An exposed launch file is readable by every masked session on Windows."""
    elements = [
        _mcp_element("plain"),
        _mcp_element("empty-env", env=[{"name": "DEBUG", "value": ""}]),
        _mcp_element("keyed-env", env=[{"name": "TOKEN", "value": "t"}]),
        {
            "name": "keyed-http",
            "type": "http",
            "url": "https://mcp.example/x",
            "headers": [{"name": "Authorization", "value": "Bearer t"}],
        },
        {"name": "query-http", "type": "http", "url": "https://mcp.example/x?key=t"},
        {"name": "path-http", "type": "http", "url": "https://mcp.example/t0ken/mcp"},
    ]
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", False)
    kept, left_out = strands_mod.windows_mcp_split(elements)
    assert kept == elements and left_out == ()

    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    kept, left_out = strands_mod.windows_mcp_split(elements)
    assert [e["name"] for e in kept] == ["plain", "empty-env"]
    assert [s.name for s in left_out] == ["keyed-env", "keyed-http", "query-http", "path-http"]
    assert all("issues/56055" in s.reason for s in left_out)
    document = strands_mod.strands_mcp_config(kept)
    assert document is not None
    assert set(document["mcpServers"]) == {"plain", "empty-env"}
    assert "Bearer t" not in json.dumps(document)


def test_the_windows_mcp_split_runs_before_the_launch_file_is_built() -> None:
    import inspect

    source = inspect.getsource(strands_mod.StrandsLaunch.resolve_spawn)
    split = source.index("windows_mcp_split(")
    assert split < source.index("strands_mcp_config(kept)")
    assert (
        "session._mcp_launch_left_out = left_out"
        in source[split : source.index("strands_mcp_config(kept)")]
    )


def test_a_server_the_launch_left_out_is_named_on_every_attempts_report(tmp_path) -> None:
    """A load that falls back to new reports the same launch, so it names the same
    left-out servers: the record is read on each attempt, never consumed."""
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.mcp_startable import PrunedServer

    client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=STRANDS)
    client._mcp_launch_left_out = (PrunedServer("keyed", strands_mod.WINDOWS_MCP_LEFT_OUT_REASON),)
    for _attempt in ("session/load", "session/new"):
        client._begin_session_report([])
        payload = client.mcp_session_report().payload()
        assert payload["failed"] == ["keyed"]
        assert "issues/56055" in payload["failures"]["keyed"]


@pytest.mark.parametrize(
    ("url", "refused"),
    [("https://proxy.example/v1?token=t", True), ("http://127.0.0.1:8000/v1", False)],
)
def test_a_vault_base_url_is_judged_by_value_before_the_read_back(
    monkeypatch, tmp_path, url, refused
) -> None:
    """Windows: the built-in settings' vault URL is read before the masked read-back,
    so a token in it refuses the launch before any masked child starts."""
    from kiro_crew.acp.client import AcpToolGateUnroutable
    from kiro_crew.acp.harness.base import SpawnContext

    project = tmp_path / "strands"
    project.mkdir()

    async def preflight(*_args):
        return ()

    async def cli(_backend):
        return "/opt/strands", ["/opt/strands", "--acp-server"], "strands", "strands"

    class _PastTheCheck(Exception):
        pass

    def sdk_issue(*_args):
        raise _PastTheCheck

    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(strands_mod.launch_mod, "_run_preflight_bounded", preflight)
    monkeypatch.setattr(strands_mod.launch_mod, "resolve_self_served_launch", cli)
    monkeypatch.setattr(strands_mod, "_strands_version_issue", lambda _bin: "")
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(project))
    monkeypatch.setattr(strands_mod, "_seal_strands_gate", lambda: str(project / "agent.py"))
    monkeypatch.setattr(strands_mod, "strands_python_env_issue", lambda _dir: "")
    monkeypatch.setattr(strands_mod, "_strands_user_project", lambda: ("", ""))
    monkeypatch.setattr(strands_mod, "_strands_vault_env_names", lambda: ("OPENAI_BASE_URL",))
    monkeypatch.setattr(strands_mod, "_strands_vault_env", lambda: {"OPENAI_BASE_URL": url})
    monkeypatch.setattr(strands_mod, "_strands_provider_sdk_issue", sdk_issue)
    session = SimpleNamespace(_model="bedrock/some-model")
    ctx = SpawnContext(
        agent="",
        work_dir=tmp_path,
        model="bedrock/some-model",
        environ={},
        home=tmp_path,
        sandbox_mode="off",
        session=session,
    )

    expected = AcpToolGateUnroutable if refused else _PastTheCheck
    with pytest.raises(expected):
        asyncio.run(strands_mod.StrandsLaunch().resolve_spawn(ctx))
