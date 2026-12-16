"""A claude chat's launch asks Claude Code for the prompt-cache TTL Crew is set to.

Claude Code requests a one-hour cache for its main conversation only on a
subscription within plan usage, and takes ``CLAUDE_CODE_PROMPT_CACHE_TTL`` above its
``promptCacheTtl`` setting
(https://code.claude.com/docs/en/prompt-caching#choose-the-ttl-yourself). So
``_apply_claude_env_defaults`` sets the variable to ``session.claude_prompt_cache_ttl``
on a launch that serves a chat (section 1), keeps every choice the operator already
made (section 2), loads the setting strictly (section 3), and records the lifetime
the launch's environment named for idle compaction (section 4).

Every settings path is under ``tmp_path``, as in ``test_claude_thinking_display``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _stop_stderr_drain

from kiro_crew.acp import claude_settings_sources
from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import claude as claude_harness
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, CLAUDE_PROMPT_CACHE_TTL_ENV
from kiro_crew.config.loader_builders import _build_session_config
from kiro_crew.session_idle_compaction import provider_prompt_cache_lifetime
from kiro_crew.testing.ids import UNALLOCATABLE_PID

TTL = CLAUDE_PROMPT_CACHE_TTL_ENV


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Empty user, project and managed directories, the default tier, no real ``claude``."""
    found = {name: tmp_path / name for name in ("user", "work", "managed")}
    for path in found.values():
        path.mkdir()
    monkeypatch.setattr(
        claude_settings_sources.platform_compat,
        "claude_code_managed_settings_dir",
        lambda: found["managed"],
    )
    monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: "/opt/claude")
    monkeypatch.setattr(claude_harness, "_chat_prompt_cache_ttl", lambda: "1h")
    # The spawn starts from ``os.environ``: a tier the caller's shell exports must
    # not decide what these launches get.
    for name in claude_harness._PROMPT_CACHE_TTL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    return found


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _launch(
    dirs: dict[str, Path], env: dict[str, str] | None = None, *, chat: bool = True
) -> tuple[claude_harness.ClaudeLaunch, dict[str, str]]:
    launch = claude_harness.ClaudeLaunch()
    launch._work_dir = dirs["work"]
    launch._serves_chat = chat
    spawn_env = {"CLAUDE_CONFIG_DIR": str(dirs["user"]), **(env or {})}
    launch.apply_spawn_env(spawn_env)
    return launch, spawn_env


# ── 1. Which launches get it ───────────────────────────────────────────────────


def test_a_chat_launch_asks_for_the_configured_tier(dirs: dict[str, Path]) -> None:
    launch, env = _launch(dirs)
    assert env[TTL] == "1h"
    assert launch.prompt_cache_lifetime_secs == 3600.0


def test_a_launch_that_serves_no_chat_is_left_to_claude_code(dirs: dict[str, Path]) -> None:
    launch, env = _launch(dirs, chat=False)
    assert TTL not in env
    assert launch.prompt_cache_lifetime_secs is None


@pytest.mark.parametrize(
    ("key", "chat"),
    [
        ("dashboard:slot-1", True),
        ("dashboard:member-ada", True),
        (None, False),  # a background worker, e.g. the knowledge pool's
        ("", False),  # a warm-pool child or a one-shot app call
        ("cron:job-1:run-2", False),
        ("subagent:abc", False),
        ("slack:T1:C1", False),
    ],
)
def test_which_session_keys_serve_a_chat(key: str | None, chat: bool) -> None:
    assert claude_harness._serves_a_chat(key) is chat


def test_auto_sets_nothing(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_harness, "_chat_prompt_cache_ttl", lambda: None)
    assert TTL not in _launch(dirs)[1]


# ── 2. The operator's choice wins ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("env", "lifetime"),
    [
        ({TTL: "5m"}, 300.0),
        ({TTL: ""}, None),
        ({"FORCE_PROMPT_CACHING_5M": "1"}, 300.0),
        ({"ENABLE_PROMPT_CACHING_1H": "1"}, None),
    ],
)
def test_a_variable_already_in_the_environment_is_kept(
    dirs: dict[str, Path], env: dict[str, str], lifetime: float | None
) -> None:
    launch, spawned = _launch(dirs, env)
    assert spawned.get(TTL) == env.get(TTL)
    assert launch.prompt_cache_lifetime_secs == lifetime


@pytest.mark.parametrize(
    "settings",
    [{"promptCacheTtl": "5m"}, {"env": {"FORCE_PROMPT_CACHING_5M": "1"}}, {"env": {TTL: "1h"}}],
)
@pytest.mark.parametrize("where", ["user", "project", "managed"])
def test_a_settings_file_that_chooses_the_ttl_gets_no_default(
    dirs: dict[str, Path], settings: dict[str, Any], where: str
) -> None:
    path = {
        "user": dirs["user"] / "settings.json",
        "project": dirs["work"] / ".claude" / "settings.local.json",
        "managed": dirs["managed"] / "managed-settings.json",
    }[where]
    _write(path, settings)
    launch, env = _launch(dirs)
    assert TTL not in env
    assert launch.prompt_cache_lifetime_secs is None


def test_an_unrelated_settings_file_keeps_the_default(dirs: dict[str, Path]) -> None:
    _write(dirs["user"] / "settings.json", {"model": "x", "env": {"A": "1"}})
    assert _launch(dirs)[1][TTL] == "1h"


# ── 3. The setting ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("stored", "loaded"),
    [(None, "1h"), ("5m", "5m"), (" 1H ", "1h"), ("auto", "auto"), ("2h", "1h"), (5, "1h")],
)
def test_the_setting_loads_only_a_known_tier(stored: object, loaded: str) -> None:
    data = {} if stored is None else {"claude_prompt_cache_ttl": stored}
    assert _build_session_config(data).claude_prompt_cache_ttl == loaded


# ── 4. Idle compaction reads what the launch named ─────────────────────────────


def _client(**fields: Any) -> SimpleNamespace:
    return SimpleNamespace(
        backend=ACP_BACKEND_CLAUDE, _agent_env_snapshot=None, _extra_env={}, **fields
    )


def test_the_per_chat_launch_record_is_read_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TTL, "5m")
    adapter = SimpleNamespace(prompt_cache_lifetime_secs=3600.0)
    client = _client(_process_adapter=adapter)
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) == 3600.0
    adapter.prompt_cache_lifetime_secs = None
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) is None


def test_the_shared_runtime_record_is_read() -> None:
    runtime = SimpleNamespace(_harness=SimpleNamespace(prompt_cache_lifetime_secs=3600.0))
    client = _client(_process_adapter=None, _runtime=runtime)
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) == 3600.0


def test_with_no_record_the_environment_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TTL, "1h")
    client = _client(_process_adapter=SimpleNamespace())
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) == 3600.0


# ── 5. Through the real spawn ──────────────────────────────────────────────────


async def _call_factory(factory: Any) -> Any:
    return await factory()


async def _spawned(dirs: dict[str, Path], session_key: str) -> tuple[AcpClient, dict[str, str]]:
    """The environment ``AcpClient._spawn`` hands a claude session keyed *session_key*."""
    client = AcpClient(
        work_dir=dirs["work"],
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key=session_key,
        extra_env={"CLAUDE_CONFIG_DIR": str(dirs["user"])},
    )
    argv = ["/usr/bin/node", "/x/acp.js"]
    with (
        patch("kiro_crew.acp.client._resolve_claude_acp_bin", return_value=(argv, "")),
        patch("kiro_crew.acp.client.wrap_argv", return_value=(argv, None)),
        patch.object(acp_client, "create_subprocess_limited", new_callable=AsyncMock) as mock_exec,
        patch.object(acp_client, "finish_suspended_spawn", return_value=True),
        patch.object(
            acp_client.platform_compat,
            "create_windows_cleanup_owned_process",
            side_effect=_call_factory,
        ),
        patch("kiro_crew.session._track_pid"),
        patch("kiro_crew.session._track_session_pid"),
    ):
        mock_proc = MagicMock()
        mock_proc.pid = UNALLOCATABLE_PID
        mock_proc.returncode = None
        mock_exec.return_value = mock_proc
        await client._spawn()
        env = dict(mock_exec.call_args.kwargs["env"])
    await _stop_stderr_drain(client)
    return client, env


@pytest.mark.asyncio
async def test_a_dashboard_chat_spawn_carries_the_tier_and_idle_compaction_sees_it(
    dirs: dict[str, Path],
) -> None:
    client, env = await _spawned(dirs, "dashboard:slot-1")
    assert env[TTL] == "1h"
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) == 3600.0


@pytest.mark.asyncio
async def test_a_cron_spawn_is_left_to_claude_code(dirs: dict[str, Path]) -> None:
    client, env = await _spawned(dirs, "cron:job-1:run-2")
    assert TTL not in env
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) is None


@pytest.mark.asyncio
async def test_a_keyless_spawn_is_left_to_claude_code(dirs: dict[str, Path]) -> None:
    """A warm-pool child, a one-shot app call and a background worker launch keyless."""
    client, env = await _spawned(dirs, "")
    assert TTL not in env
    assert provider_prompt_cache_lifetime(SimpleNamespace(client=client)) is None
