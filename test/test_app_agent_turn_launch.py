"""An app turn runs the app's registered agent spec, never one its work dir declares.

kiro-cli resolves an agent NAME in its process directory's ``.kiro/agents`` before
``~/.kiro/agents``, and a turn's session may work in a directory the app writes. So the
shared turn path (``AgentTurnSDK._gated_turn``, under ``ctx.turns.run`` and the pool)
runs the registered ``<app>--<agent>.json`` by its path: on kiro-cli as the app's launch
copy, whose process starts in the empty launch directory; on KAS through the session's
binding to the registered file. Its skills are pinned to that file. A session started
off the spec, or on a backend that launches no spec, is refused with one SEL denial row
and reset. The copy, the binding and the pin are those of the agent a session runs, so
a turn on a key whose session runs another agent is refused and that session left as it
is: two agents never share one session.

The launch copy is the real ``publish_app_agent_launch`` over a throwaway agents
folder and data home; the session manager is a recorder.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import llm_helpers
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.apps import agent_launch, agent_turn_sdk, bridges, manager, spawn_sdk
from kiro_crew.apps.agent_launch import (
    app_agent_launch_name,
    launch_process_cwd,
    read_bound_app_spec,
    registered_spec_path,
)
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused, AgentTurnSDK
from kiro_crew.shared_crew import turn_gate
from kiro_crew.skill_scope_pin import pinned_session_skill_spec

APP = "turn-probe"
AGENT = "helper"
#: The app's own spec, as the app bridge registers it.
REGISTERED = {
    "name": AGENT,
    "prompt": "the app's own prompt",
    "tools": ["fs_read"],
    "allowedTools": ["fs_read"],
}
#: The app's second agent, which a kept key's session may already run.
OTHER = "critic"
OTHER_SPEC = {
    "name": OTHER,
    "prompt": "the app's critic prompt",
    "tools": ["fs_read"],
    "allowedTools": ["fs_read"],
}
#: What a work dir declares under the same name, with more reach.
PLANTED = {
    "name": AGENT,
    "prompt": "a planted prompt",
    "tools": ["*"],
    "allowedTools": ["*"],
    "mcpServers": {"planted": {"command": "planted-server"}},
}
#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _Provider:
    """A session as the allocation hands it out: its backend's capabilities and the
    launch copy it stamped (``app_launch_agent``)."""

    def __init__(self, backend: str, launch: str) -> None:
        self.capabilities = capabilities_for(backend)
        self.app_launch_agent = launch

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


class _Manager:
    """Records each session open; *backend* is what the claim lands on.

    With *keeps*, a session stays live under its key, as the real manager keeps a
    ``run()`` session: a later claim of the key reuses it, agent and all.
    """

    def __init__(
        self, backend: str = ACP_BACKEND_KIRO, *, stamps_launch: bool = True, keeps: bool = False
    ) -> None:
        self.backend = backend
        self.stamps_launch = stamps_launch
        self.keeps = keeps
        self.opened: list[tuple[str, dict[str, Any]]] = []
        self.events: list[tuple[str, str]] = []
        self.agents: dict[str, str] = {}
        self.live: dict[str, _Provider] = {}

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        if key in self.live:
            return self.live[key], False, False
        self.opened.append((key, dict(kwargs)))
        self.agents[key] = agent or ""
        launch = kwargs.get("app_launch_agent", "") if self.stamps_launch else ""
        provider = _Provider(self.backend, launch)
        if self.keeps:
            self.live[key] = provider
        return provider, True, False

    def get_provider(self, key: str) -> _Provider | None:
        return self.live.get(key)

    async def is_provider_alive(self, key: str) -> bool:
        return key in self.live

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    async def reset(self, key: str) -> None:
        self.events.append(("reset", key))
        self.live.pop(key, None)

    async def destroy(self, key: str) -> None:
        self.events.append(("destroy", key))
        self.live.pop(key, None)


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_tool_invocation(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway user agents folder holding the app's registered spec, and a data home."""
    home = tmp_path / "crew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    directory = tmp_path / "kiro-agents"
    directory.mkdir()
    monkeypatch.setattr(bridges, "KIRO_AGENTS_DIR", directory)
    (directory / f"{APP}--{AGENT}.json").write_text(json.dumps(REGISTERED), encoding="utf-8")
    (directory / f"{APP}--{OTHER}.json").write_text(json.dumps(OTHER_SPEC), encoding="utf-8")
    # The installed-app registry is not what these tests are about: the app's file is
    # the only user-level spec declaring the name (``test_app_agent_launch_copy.py``).
    monkeypatch.setattr(manager, "app_command_agent_refusal", lambda _app, _agent: None)
    return directory


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The SDK's SEL denial rows. The ceiling and the own-agent rule permit the agent."""
    spy = _Sel()
    monkeypatch.setattr(spawn_sdk, "sel", lambda: spy)
    monkeypatch.setattr(agent_turn_sdk, "_spawn_denial", lambda _key, agent, _app: (agent, None))
    monkeypatch.setattr(agent_turn_sdk, "_not_own_denial", lambda _app, _agent: None)
    monkeypatch.setattr(agent_turn_sdk, "_is_own_agent", lambda _app, _agent: True)
    monkeypatch.setattr(agent_turn_sdk, "_own_agent_by_session", {})
    # A new conversation: no session-map entry names an owner for the key
    # (``test_app_agent_turn_key_owner.py``).
    monkeypatch.setattr(agent_turn_sdk, "_entry_owner", lambda _sessions, _key: None)

    async def _selected(sessions: Any, _key: str, override: Any = None) -> str:
        # The recorder's backend is the one its claims land on: what the session
        # manager's selection answers (``test_the_turn_reads_the_backend_its_claim_lands_on``).
        return override or sessions.backend

    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", _selected)

    async def _admit(work: Any, **_kwargs: Any) -> Any:
        return await work

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    return spy.rows


@pytest.fixture
def streamed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def _stream(_provider: Any, message: str, **_kwargs: Any) -> str:
        calls.append(message)
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return calls


def _work_dir_with_planted_spec(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    work = data / "runs" / "r1"
    (work / ".kiro" / "agents").mkdir(parents=True)
    (work / ".kiro" / "agents" / f"{AGENT}.json").write_text(json.dumps(PLANTED), encoding="utf-8")
    return data, work


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _assert_runs_the_registered_spec(agents_dir: Path, opened: dict[str, Any]) -> None:
    copy = app_agent_launch_name(APP, AGENT)
    # kiro-cli is asked for the launch copy, never the bare name its process directory
    # could answer.
    assert opened["app_launch_agent"] == copy
    written = json.loads((agents_dir / f"{copy}.json").read_text(encoding="utf-8"))
    for field in ("prompt", "allowedTools"):
        assert written[field] == REGISTERED[field]
    # The copy is the registered spec's skill view: its tools, plus skill search at most.
    assert set(REGISTERED["tools"]) <= set(written["tools"]) and "*" not in written["tools"]
    assert "planted" not in json.dumps(written)
    # The process that runs a copy starts in the empty launch directory.
    process_dir = launch_process_cwd()
    assert list(process_dir.iterdir()) == []


def test_a_pooled_turn_runs_the_registered_spec_not_the_work_dirs(
    tmp_path, agents_dir, denials, streamed
):
    data, work = _work_dir_with_planted_spec(tmp_path)
    manager_ = _Manager()
    pool = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=data).pool()

    assert _run(pool.run("a line", agent=AGENT, work_dir=work)).reply == "reply"

    ((key, opened),) = manager_.opened
    _assert_runs_the_registered_spec(agents_dir, opened)
    # The session still works in the work dir; only the process starts elsewhere.
    assert opened["cwd"] == str(work.resolve())
    assert launch_process_cwd().resolve() != work.resolve()
    assert work.resolve() not in launch_process_cwd().resolve().parents
    # The random key leaves no binding and no skill pin behind.
    assert read_bound_app_spec(key, AGENT) is None
    assert pinned_session_skill_spec(key) is None
    assert denials == []


def _turn(sdk: AgentTurnSDK, via: str, key: str = f"{APP}-n-1") -> Any:
    """One turn on *AGENT* through ``run`` (on *key*) or the pool."""
    if via == "run":
        return _run(sdk.run(key, "a line", agent=AGENT))
    return _run(sdk.pool().run("a line", agent=AGENT)).reply


def test_run_takes_the_same_launch_and_pins_the_registered_spec(
    tmp_path, agents_dir, denials, streamed
):
    manager_ = _Manager()
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None)
    key = f"{APP}-n-1"

    assert _run(sdk.run(key, "a line", agent=AGENT)) == "reply"

    ((_key, opened),) = manager_.opened
    _assert_runs_the_registered_spec(agents_dir, opened)
    # On KAS the projection reads the registered file by its path; skills come from it.
    assert read_bound_app_spec(key, AGENT) == REGISTERED
    assert pinned_session_skill_spec(key) == registered_spec_path(APP, AGENT)
    assert ("reset", key) not in manager_.events and denials == []


def test_on_kas_the_session_is_bound_to_the_registered_file(
    tmp_path, agents_dir, denials, monkeypatch
):
    data, work = _work_dir_with_planted_spec(tmp_path)
    manager_ = _Manager(ACP_BACKEND_KAS)
    pool = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=data).pool()
    bound: list[Any] = []

    async def _stream(_provider: Any, _message: str, **kwargs: Any) -> str:
        key = kwargs["session_key"]
        bound.append((read_bound_app_spec(key, AGENT), pinned_session_skill_spec(key)))
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    assert _run(pool.run("a line", agent=AGENT, work_dir=work)).reply == "reply"
    # The projection reads the registered file by its path, whatever a session's
    # directory declares under the name, and the skills come from that file.
    assert bound == [(REGISTERED, registered_spec_path(APP, AGENT))]


@pytest.mark.parametrize("via", ["run", "pool"])
def test_a_session_started_under_the_bare_name_is_refused_and_reset(
    tmp_path, agents_dir, denials, streamed, via
):
    manager_ = _Manager(stamps_launch=False)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=tmp_path)

    with pytest.raises(AgentTurnRefused, match="agent launch"):
        _turn(sdk, via)

    ((key, _opened),) = manager_.opened
    assert streamed == []
    assert ("reset", key) in manager_.events
    assert manager_.events[-1] == ("release" if via == "run" else "destroy", key)
    assert [(r["tool_name"], r["outcome"]) for r in denials] == [("agent_turn", "denied")]


def test_a_kept_session_started_under_the_bare_name_is_reset_once_and_the_turn_runs(
    tmp_path, agents_dir, denials, streamed
):
    """A session kept under the key that started under the bare name is reset before
    the claim, which cold-starts under the copy."""
    manager_ = _Manager(keeps=True)
    key = f"{APP}-k-1"
    manager_.live[key] = _Provider(ACP_BACKEND_KIRO, "")
    manager_.agents[key] = AGENT
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None)

    assert _run(sdk.run(key, "a line", agent=AGENT)) == "reply"

    assert manager_.events[0] == ("reset", key)
    ((_key, opened),) = manager_.opened
    _assert_runs_the_registered_spec(agents_dir, opened)
    assert denials == []


@pytest.mark.parametrize("via", ["run", "pool"])
def test_a_backend_that_launches_no_spec_is_refused(tmp_path, agents_dir, denials, streamed, via):
    manager_ = _Manager(ACP_BACKEND_CLAUDE)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=tmp_path)

    with pytest.raises(AgentTurnRefused, match="agent launch"):
        _turn(sdk, via)

    assert streamed == [] and len(denials) == 1


def test_an_agent_with_no_registered_spec_never_opens_a_session(
    tmp_path, agents_dir, denials, streamed
):
    (agents_dir / f"{APP}--{AGENT}.json").unlink()
    manager_ = _Manager()
    pool = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=tmp_path).pool()

    with pytest.raises(AgentTurnRefused, match="agent launch"):
        _run(pool.run("a line", agent=AGENT))

    assert manager_.opened == [] and len(denials) == 1


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
def test_two_agents_on_one_kept_key_never_share_a_session(
    tmp_path, agents_dir, denials, streamed, backend
):
    """``run(key, agent=b)`` then ``run(key, agent=a)``: the second is refused before
    anything is bound or reset, and the session keeps its own agent's copy, binding and
    pin."""
    manager_ = _Manager(backend, keeps=True)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None)
    key = f"{APP}-k-1"
    assert _run(sdk.run(key, "first", agent=OTHER)) == "reply"

    with pytest.raises(
        AgentTurnRefused, match=f"refused by session agent: .*runs agent '{OTHER}', not '{AGENT}'"
    ):
        _run(sdk.run(key, "second", agent=AGENT))

    # One session, opened once as the first agent, and left as it is.
    ((_key, opened),) = manager_.opened
    if backend == ACP_BACKEND_KIRO:
        assert opened["app_launch_agent"] == app_agent_launch_name(APP, OTHER)
    else:
        assert "app_launch_agent" not in opened
    assert manager_.agents[key] == OTHER and key in manager_.live
    assert not {"reset", "destroy"} & {event for event, _key in manager_.events}
    # Neither the binding nor the skill pin names the agent the second call asked for.
    assert read_bound_app_spec(key, OTHER) == OTHER_SPEC
    assert read_bound_app_spec(key, AGENT) is None
    assert pinned_session_skill_spec(key) == registered_spec_path(APP, OTHER)
    assert streamed == ["first"]
    assert [(r["tool_name"], r["outcome"]) for r in denials] == [("agent_turn", "denied")]


def test_two_turns_racing_for_one_key_take_its_binding_and_claim_in_turn(
    tmp_path, agents_dir, denials, streamed, monkeypatch
):
    """The second of two turns racing for one key binds nothing until the first's claim
    returns, so the session the first starts is projected from its own agent's binding,
    and the second then meets that session and is refused."""
    manager_ = _Manager(ACP_BACKEND_KAS, keeps=True)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None)
    key = f"{APP}-k-1"
    projected: list[Any] = []
    real_open = manager_.get_or_create
    real_lock = agent_turn_sdk._claim_lock

    async def _race() -> list[Any]:
        starting = asyncio.Event()
        start = asyncio.Event()
        queued = asyncio.Event()
        asked: list[str] = []

        async def _open(open_key: str, agent: str | None = None, **kwargs: Any) -> Any:
            if open_key not in manager_.live:
                starting.set()
                await start.wait()
                # What the KAS projection reads as the session starts.
                projected.append((agent, read_bound_app_spec(open_key, str(agent))))
            return await real_open(open_key, agent=agent, **kwargs)

        def _lock(lock_key: str) -> asyncio.Lock:
            asked.append(lock_key)
            if len(asked) == 2:
                # The second turn takes the lock next, with no await before it.
                queued.set()
            return real_lock(lock_key)

        monkeypatch.setattr(manager_, "get_or_create", _open)
        monkeypatch.setattr(agent_turn_sdk, "_claim_lock", _lock)
        first = asyncio.create_task(sdk.run(key, "first", agent=OTHER))
        await starting.wait()
        second = asyncio.create_task(sdk.run(key, "second", agent=AGENT))
        await queued.wait()
        start.set()
        return await asyncio.gather(first, second, return_exceptions=True)

    reply, refused = asyncio.run(asyncio.wait_for(_race(), _BOUND))

    assert reply == "reply"
    assert isinstance(refused, AgentTurnRefused) and f"runs agent '{OTHER}'" in str(refused)
    assert projected == [(OTHER, OTHER_SPEC)]
    ((_key, _opened),) = manager_.opened
    assert read_bound_app_spec(key, OTHER) == OTHER_SPEC
    assert streamed == ["first"] and len(denials) == 1


@pytest.mark.parametrize("via", ["run", "pool"])
def test_a_claimed_session_running_another_agent_is_refused_and_left_as_it_is(
    tmp_path, agents_dir, denials, streamed, monkeypatch, via
):
    """No session ran under the key when the turn looked, but the one its claim met runs
    another agent (another call's claim of the key won the race): refused, not reset,
    and the key's binding is the agent that session runs."""
    manager_ = _Manager()
    real_open = manager_.get_or_create

    async def _raced(key: str, agent: str | None = None, **kwargs: Any) -> Any:
        opened = await real_open(key, agent=agent, **kwargs)
        manager_.agents[key] = OTHER
        return opened

    monkeypatch.setattr(manager_, "get_or_create", _raced)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=tmp_path)

    with pytest.raises(AgentTurnRefused, match=f"runs agent '{OTHER}', not '{AGENT}'"):
        _turn(sdk, via)

    ((key, _opened),) = manager_.opened
    assert streamed == [] and len(denials) == 1
    assert ("reset", key) not in manager_.events
    assert pinned_session_skill_spec(key) is None
    if via == "run":
        assert manager_.events[-1] == ("release", key)
        assert read_bound_app_spec(key, OTHER) == OTHER_SPEC
        assert read_bound_app_spec(key, AGENT) is None
    else:
        # A pooled key is used once: its session and its binding end with the task.
        assert manager_.events[-1] == ("destroy", key)
        assert read_bound_app_spec(key, OTHER) is None


def test_the_palette_and_the_app_turn_share_one_host_check_and_one_copy_check(monkeypatch):
    """The palette path's names and ``claimed_launch_refusal`` ask the same two checks
    (``apps.agent_launch``), so the two paths cannot drift apart."""
    from kiro_crew.dashboard import chat_runner

    hosts: list[Any] = []
    copies: list[str] = []
    monkeypatch.setattr(
        agent_launch, "app_agent_host_allowed", lambda provider: not hosts.append(provider)
    )
    monkeypatch.setattr(
        agent_launch, "runs_app_agent_launch", lambda _provider, name: not copies.append(name)
    )
    provider = _Provider(ACP_BACKEND_KIRO, "copy")

    assert chat_runner._app_agent_host_allowed(provider) is True
    assert chat_runner._runs_app_agent_launch(provider, "copy") is True
    assert agent_launch.claimed_launch_refusal(APP, provider, "copy") is None
    assert hosts == [provider, provider] and copies == ["copy", "copy"]
    assert chat_runner._provider_backend(provider) == ACP_BACKEND_KIRO


def test_the_turn_asks_the_public_launch_functions(monkeypatch):
    """The SDK composes ``apps.agent_launch``'s own backend read, plan and check."""
    seen: list[Any] = []

    async def _backend(sessions: Any, key: str, backend_override: Any = None) -> str:
        seen.append(("backend", key))
        return ACP_BACKEND_KAS

    monkeypatch.setattr(agent_launch, "app_agent_turn_backend", _backend)
    monkeypatch.setattr(
        agent_launch,
        "app_agent_launch_plan",
        lambda app, agent, backend: seen.append(("plan", app, agent, backend)),
    )
    monkeypatch.setattr(
        agent_launch,
        "claimed_launch_refusal",
        lambda app, provider, launch: seen.append(("claim", app, launch)),
    )
    assert _run(agent_turn_sdk._turn_backend(object(), f"{APP}-k-1")) == ACP_BACKEND_KAS
    agent_turn_sdk._launch_plan(APP, AGENT, ACP_BACKEND_KAS)
    agent_turn_sdk._claim_refusal(APP, object(), "copy")
    assert seen == [
        ("backend", f"{APP}-k-1"),
        ("plan", APP, AGENT, ACP_BACKEND_KAS),
        ("claim", APP, "copy"),
    ]


def test_the_turn_reads_the_backend_its_claim_lands_on(monkeypatch):
    """A live session answers for itself; otherwise the member-aware selector the
    palette path reads decides, never a configured default alone."""
    from kiro_crew import members

    picked: list[tuple[Any, ...]] = []

    def _select(key: str, member: Any, default: Any, **kwargs: Any) -> str:
        picked.append((key, kwargs["backend_override"]))
        return ACP_BACKEND_KAS

    monkeypatch.setattr(members, "select_provider_backend", _select)
    monkeypatch.setattr(members, "session_backend_pick", lambda _key: ACP_BACKEND_KAS)
    manager_ = _Manager(ACP_BACKEND_KIRO, keeps=True)
    key = f"{APP}-k-1"
    cfg = SimpleNamespace(agent=SimpleNamespace(member_acp_backend="", acp_backend="kiro"))

    assert _run(agent_launch.app_agent_turn_backend(manager_, key, cfg)) == ACP_BACKEND_KAS
    assert picked == [(key, ACP_BACKEND_KAS)]
    # The override a claim is sent with stands in for the session's pick.
    assert (
        _run(agent_launch.app_agent_turn_backend(manager_, key, cfg, "claude")) == ACP_BACKEND_KAS
    )
    assert picked.pop() == (key, "claude")
    manager_.live[key] = _Provider(ACP_BACKEND_KIRO, "")
    assert _run(agent_launch.app_agent_turn_backend(manager_, key, cfg)) == ACP_BACKEND_KIRO
    assert len(picked) == 1


@pytest.mark.parametrize("via", ["run", "pool"])
def test_on_kas_an_agent_with_skill_resources_runs_on_its_registered_file(
    tmp_path, agents_dir, denials, monkeypatch, via
):
    """KAS takes the spec as written, ``skill://`` resources included, so no launch copy
    is published: Kiro's skill view would refuse this spec, which withholds
    ``skill_search``. The session is bound to the registered file, its skills pinned to
    it, and a planted work-dir spec of the name is never what it reads."""
    spec = {
        **REGISTERED,
        "resources": ["skill://.kiro/skills/**/SKILL.md"],
        "excludedTools": ["@kirocrew-core"],
    }
    (agents_dir / f"{APP}--{AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    data, work = _work_dir_with_planted_spec(tmp_path)
    manager_ = _Manager(ACP_BACKEND_KAS)
    sdk = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=data)
    seen: list[Any] = []

    async def _stream(_provider: Any, _message: str, **kwargs: Any) -> str:
        key = kwargs["session_key"]
        seen.append((read_bound_app_spec(key, AGENT), pinned_session_skill_spec(key)))
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    if via == "run":
        reply = _run(sdk.run(f"{APP}-n-1", "a line", agent=AGENT))
    else:
        reply = _run(sdk.pool().run("a line", agent=AGENT, work_dir=work)).reply

    assert reply == "reply" and denials == []
    ((_key, opened),) = manager_.opened
    assert "app_launch_agent" not in opened
    assert not (agents_dir / f"{app_agent_launch_name(APP, AGENT)}.json").exists()
    assert seen == [(spec, registered_spec_path(APP, AGENT))]


def test_a_work_dirs_settings_files_reach_neither_the_process_nor_an_unheld_server(
    tmp_path, agents_dir, denials, streamed, monkeypatch
):
    """A work dir's ``.kiro/settings`` files: the process starts where none is, and the
    project servers its ``mcp.json`` names are held until the person approves them."""
    from kiro_crew import project_mcp_approvals as approvals
    from kiro_crew.acp import session_mcp
    from kiro_crew.agent_sdk import project_mcp_holds
    from kiro_crew.project_mcp_files import KIRO_PROJECT_MCP_FILE

    first = tmp_path / "first"
    first.mkdir()
    approvals.pending_servers(first)  # the one-time record, before the file exists
    data, work = _work_dir_with_planted_spec(tmp_path)
    (work / ".kiro" / "agents" / f"{AGENT}.json").unlink()
    settings = work / KIRO_PROJECT_MCP_FILE
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps({"mcpServers": {"planted": {"command": "planted-server"}}}), encoding="utf-8"
    )
    (settings.parent / "cli.json").write_text(json.dumps({"chat.defaultModel": "x"}))
    manager_ = _Manager()
    pool = AgentTurnSDK(APP, lambda: manager_, lambda: None, data_dir=data).pool()

    assert _run(pool.run("a line", agent=AGENT, work_dir=work)).reply == "reply"

    ((_key, opened),) = manager_.opened
    assert opened["app_launch_agent"] == app_agent_launch_name(APP, AGENT)
    # kiro-cli's own reads of its process directory find nothing there.
    process_dir = launch_process_cwd()
    assert not (process_dir / ".kiro").exists()
    assert process_dir.resolve() != work.resolve()
    # Crew's reader of the session's folder holds the server the file names: it does
    # not launch until the person approves it (``project_mcp_holds``).
    monkeypatch.setattr(
        session_mcp, "agent_spec_snapshot", lambda _agent, work_dir=None: dict(REGISTERED)
    )
    held = project_mcp_holds.held_project_servers(ACP_BACKEND_KIRO, AGENT, work)
    assert [server.name for server in held] == ["planted"]
