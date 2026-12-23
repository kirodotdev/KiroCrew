"""A sub-agent whose agent file refuses every shell command says so, to it and its parent.

The line comes from the real ``KasHarness.session_extras`` over an agent file with a
shell ``deny`` on ``*``. The run is a real ``SubagentManager`` turn on a fake session
that carries that notice, as the session a real start creates does.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_withheld_notice import withheld_credentials_notice
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.dashboard.messaging_api import run_views
from kiro_crew.mcp_tools.spawn_parts import listing
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.slack.gateway import _compose_subagent_completion
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import turn_session

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "ample_host_resources")

_AGENT = "refuser"
_LINE = f"Agent {_AGENT} refuses every shell command"
#: Other parts of the same notice, which a sub-agent's run leaves out: a tool it lacks,
#: and a server that will not run.
_OTHER = f"Agent {_AGENT} lists use_aws"
_SERVER = "plain-url-server"
_RUN_CEILING = 60.0


@pytest.fixture(autouse=True)
def _close_managers(close_subagent_managers):
    """Every manager built here is closed at teardown."""


@pytest.fixture
def agents_dir(monkeypatch, tmp_path) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user


async def _started(agents_dir: Path, *match: str) -> SimpleNamespace:
    """The session handle a real KAS start leaves for a file that denies shell for *match*,
    with the notices that start makes."""
    spec = {
        "name": _AGENT,
        "prompt": "p",
        "tools": ["read", "shell", "aws"],
        "mcpServers": {_SERVER: {"type": "http", "url": "http://mcp.example/v1"}},
        "permissions": {
            "rules": [
                {"capability": "shell", "effect": "deny", "match": list(match)},
                {"capability": "fs_read", "effect": "deny", "match": ["**/private/**"]},
                {"capability": "fs_write", "effect": "deny", "match": ["**"]},
            ]
        },
    }
    (agents_dir / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    extras = await KasHarness().session_extras(_AGENT, work_dir=None)
    return SimpleNamespace(
        kas_withheld_credentials_notice=extras.withheld_credentials_notice,
        shell_refused_notice=getattr(extras, "shell_refused_notice", ""),
    )


def _read(started: SimpleNamespace, name: str, *, shared: bool) -> str:
    """*name* as the turn reads it: a shared run is handed the ``AcpSessionProvider`` over
    the handle, a dedicated run the ``AcpProvider`` over that one."""
    read = getattr(AcpSessionProvider if shared else AcpProvider, name, None)
    if read is None:
        return ""
    return read.fget(SimpleNamespace(_handle=started, _client=started))


def _session(started: SimpleNamespace, *, shared: bool = False) -> AsyncMock:
    def stream(*_a: object, **_k: object):
        async def events():
            yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="done", runtime_global=False)
            yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn", runtime_global=False)

        return events()

    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.context_window_tokens = lambda: 100000
    provider.context_used_tokens = lambda: 0
    provider.stream = MagicMock(side_effect=stream)
    provider.shell_refused_notice = _read(started, "shell_refused_notice", shared=shared)
    return provider


async def _run(started: SimpleNamespace, *, shared: bool = False) -> tuple[SubagentInfo, str]:
    """One spawned run on a session that *started*: its record and its first prompt."""
    provider = _session(started, shared=shared)
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.reset = AsyncMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.auto_approve_subagent_spawn = True
    ctx.hooks.auto_approve_subagent_tools = False
    mgr = SubagentManager(sessions=sessions, ctx_builder=ctx)
    mgr._should_use_session_sharing = MagicMock(return_value=shared)
    mgr._create_shared_session = AsyncMock(return_value=provider)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("list the disks", parent_session_key="dashboard:chat-1")
        assert info is not None
        await asyncio.wait_for(mgr._tasks[info.id], _RUN_CEILING)
    assert mgr._create_shared_session.called is shared
    return info, ctx.build_message.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
async def test_the_run_and_its_result_say_the_agent_refuses_the_shell(agents_dir, shared):
    started = await _started(agents_dir, "*")
    assert started.kas_withheld_credentials_notice.count(_LINE) == 1
    assert (
        _OTHER in started.kas_withheld_credentials_notice
        and _SERVER in started.kas_withheld_credentials_notice
    )

    info, prompt = await _run(started, shared=shared)

    assert prompt.startswith(f"[Session notice] ℹ {_LINE}")
    assert prompt.count(_LINE) == 1
    body = _compose_subagent_completion(info, _flush_only=False).body
    assert body.startswith(f"ℹ {_LINE}")
    assert body.count(_LINE) == 1
    for other in (_OTHER, _SERVER):
        assert other not in prompt and other not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
async def test_a_run_with_a_withheld_key_and_no_shell_rule_says_nothing(agents_dir, shared):
    started = await _started(agents_dir, "rm *")
    key_line = withheld_credentials_notice({"keyed": (("API_KEY",), ("env",), True)})
    assert "keyed may be missing some of its settings" in key_line
    assert (
        _OTHER in started.kas_withheld_credentials_notice
        and _SERVER in started.kas_withheld_credentials_notice
    )
    started.kas_withheld_credentials_notice += f"\n\n{key_line}"

    info, prompt = await _run(started, shared=shared)

    assert "[Session notice]" not in prompt
    assert info.guard_note == ""


@pytest.mark.asyncio
async def test_the_child_and_its_readers_get_the_file_path_unchanged(agents_dir, monkeypatch):
    spaced = agents_dir.parent / "Client  A"
    spaced.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: spaced)
    path = str(spaced / f"{_AGENT}.json")

    info, prompt = await _run(await _started(spaced, "*"))

    assert path in prompt
    assert path in info.guard_note
    request = MagicMock()
    request.match_info = {"agent_id": info.id}
    request.query = {}
    request.headers = {}
    request.get.side_effect = {}.get
    request.app = {"state": SimpleNamespace(subagents=SimpleNamespace(get={info.id: info}.get))}
    payload = json.loads((await run_views.api_spawn_status(request)).body)
    monkeypatch.setattr(listing.mcp_core, "_get", lambda *_a, **_k: payload)
    assert path in listing.spawn_status("spawn_status", {"agent_id": info.id})


@pytest.mark.asyncio
async def test_a_resumed_session_is_not_told_again(agents_dir):
    info = SubagentInfo(id="a1", task="t", agent=_AGENT)
    client = _session(await _started(agents_dir, "*"))
    assert await turn_session.session_start_notice(client, info, "k", fresh=False) == ""
    assert info.guard_note == ""


@pytest.mark.asyncio
async def test_a_second_fresh_session_of_a_run_keeps_one_line_beside_the_guard_line(agents_dir):
    info = SubagentInfo(id="a1", task="t", agent=_AGENT, guard_note="guard line")
    client = _session(await _started(agents_dir, "*"))
    for _ in range(2):
        block = await turn_session.session_start_notice(client, info, "k", fresh=True)
        assert _LINE in block
    assert info.guard_note.startswith("guard line ℹ ")
    assert info.guard_note.count(_LINE) == 1
    assert "\n" not in info.guard_note
