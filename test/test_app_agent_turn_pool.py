"""``ctx.turns.pool()``: an app's bounded, one-session-per-task agent turns (seam level 38).

A pooled task takes the level-2 turn's whole path (the spawn ceiling, the hook gate,
admission), and adds only what these tests pin: a work dir inside the app's own data
directory and nowhere else, a model and effort checked before a session opens, a
redacted tool feed, one per-app bound under the host's ceiling, a session ended with
the task, and a transcript kept only as the gateway's own record (level 40).

Every manager here is a recorder; no real session, provider or gate runs.
"""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew import llm_helpers
from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_RESULT, AcpEvent
from kiro_crew.apps import agent_turn_pool, agent_turn_sdk, app_turn_transcripts, spawn_sdk
from kiro_crew.apps.agent_turn_pool import (
    DEFAULT_MAX_CONCURRENT,
    MAX_CONCURRENT_CEILING,
    MAX_EVENT_TITLE_CHARS,
    TurnEvent,
    work_dir_refusal,
)
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused, AgentTurnSDK
from kiro_crew.platform import governance_profiles
from kiro_crew.shared_crew import turn_gate
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "pool-probe"
#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _SessionClient:
    """The ACP session provider an ``AcpProvider`` holds as ``client``: it owns the switch."""

    def __init__(self) -> None:
        self.kept: list[bool] = []

    def set_keep_transcript(self, value: bool) -> None:
        self.kept.append(value)


class _Provider:
    """Shaped like ``AcpProvider``: no ``set_keep_transcript`` of its own."""

    def __init__(self, cwd: str = "", memory_mode: str = "persistent") -> None:
        self.cwd = cwd
        self.memory_mode = memory_mode
        self.client = _SessionClient()
        self.session_id = ""

    @property
    def kept(self) -> list[bool]:
        return self.client.kept

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


class _Manager:
    """Records the SDK's calls; each ``get_or_create`` maps the key to ``sid-<n>``."""

    def __init__(self, provider: _Provider | None = None) -> None:
        self.provider = provider or _Provider()
        self.events: list[tuple[Any, ...]] = []
        self.opened: list[dict[str, Any]] = []
        self.agents: dict[str, str] = {}
        self.sids: dict[str, str] = {}

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.events.append(("get_or_create", key))
        self.opened.append({"key": key, "agent": agent, **kwargs})
        self.agents[key] = agent or ""
        self.sids[key] = f"sid-{len(self.sids) + 1}"
        # The live id the provider reports for the session it runs.
        self.provider.session_id = self.sids[key]
        return self.provider, True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def mapped_sid(self, key: str) -> str:
        return self.sids.get(key, "")

    def conversation_provider(self, key: str) -> str:
        return "acp"

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    async def reset(self, key: str) -> None:
        self.events.append(("reset", key))

    async def destroy(self, key: str) -> None:
        self.events.append(("destroy", key))
        self.sids.pop(key, None)


@pytest.fixture(autouse=True)
def _host_default(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Today's default agent is ``host-default``; every app bound starts empty (conftest)."""
    _floor_monkeypatch.setattr(agent_turn_sdk, "_default_agent", lambda: "host-default")


@pytest.fixture(autouse=True)
def _every_agent_is_the_apps_own(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every agent here passes the own-agent refusal.

    ``test_app_agent_turn_own_agents.py`` pins that refusal, a pooled turn's included,
    against a real agents folder; these tests are about the pool.
    """
    _floor_monkeypatch.setattr(agent_turn_sdk, "_not_own_denial", lambda _app, _agent: None)
    # The launch of the registered spec (the launch copy, the claimed-session check)
    # has its own file, ``test_app_agent_turn_launch.py``.
    _floor_monkeypatch.setattr(
        agent_turn_sdk, "_launch_plan", lambda _app, _agent, _backend: (None, "")
    )
    _floor_monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=None))
    _floor_monkeypatch.setattr(
        agent_turn_sdk, "_claim_refusal", lambda _app, _provider, _copy: None
    )
    # A pooled key is new: no session-map entry names an owner for it
    # (``test_app_agent_turn_key_owner.py`` pins the pool's refusal of another app's).
    _floor_monkeypatch.setattr(agent_turn_sdk, "_entry_owner", lambda _sessions, _key: None)


def test_every_test_starts_with_no_app_bound():
    # ``conftest_resets_agent_turn_pool._fresh_agent_turn_pool_bounds`` clears it around each test.
    assert agent_turn_pool._BOUNDS == {}


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []

    def _record(app: str, agent: str, reason: str, tool_name: str = "spawn_run") -> None:
        rows.append((app, agent, reason, tool_name))

    monkeypatch.setattr(spawn_sdk, "_audit_spawn_denied", _record)
    return rows


@pytest.fixture
def streamed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        calls.append({"message": message, **kwargs})
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return calls


@pytest.fixture
def admitted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _admit(work: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return await work

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    return calls


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def _record(app: str, **fields: Any) -> str:
        rows.append({"app": app, **fields})
        return "a" * 32

    monkeypatch.setattr(app_turn_transcripts, "record", _record)
    return rows


def _sdk(manager: Any, data_dir: Path | None) -> AgentTurnSDK:
    return AgentTurnSDK(APP, lambda: manager, lambda: None, data_dir=data_dir)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


# ── one session per task, through the level-2 gate ─────────────────────────────


def test_a_task_runs_on_a_session_of_its_own_and_ends_it(tmp_path, streamed, admitted):
    work = tmp_path / "data" / "runs"
    work.mkdir(parents=True)
    manager = _Manager()
    pool = _sdk(manager, tmp_path / "data").pool()

    answer = _run(
        pool.run("review", agent="a1", work_dir=work, model="auto", effort="high", label="review")
    )

    assert answer.reply == "reply" and answer.resume == ""
    (opened,) = manager.opened
    key = opened["key"]
    assert key.startswith(f"{APP}-review-") and len(key) == len(f"{APP}-review-") + 32
    assert opened == {
        "key": key,
        "agent": "a1",
        "crew_agent": "",
        "owning_app": APP,
        "model": "auto",
        "cwd": str(work.resolve()),
        "reasoning_effort_override": "high",
    }
    call = streamed[0]
    assert call["approval_policy"] is llm_helpers.ToolApprovalPolicy.HOOK_BASED
    assert (call["app"], call["agent"], call["session_key"]) == (APP, "a1", key)
    assert admitted[0]["automation"] is True and admitted[0]["session_key"] == key
    assert manager.events == [("get_or_create", key), ("release", key), ("destroy", key)]


def test_an_unset_model_effort_and_work_dir_open_the_session_default(tmp_path, streamed, admitted):
    manager = _Manager()
    _run(_sdk(manager, tmp_path).pool().run("x", agent="a1"))
    assert set(manager.opened[0]) == {"key", "agent", "crew_agent", "owning_app"}


def test_a_failed_task_still_ends_its_session(tmp_path, monkeypatch, admitted, recorded):
    async def _boom(provider: Any, message: str, **kwargs: Any) -> str:
        raise RuntimeError("turn failed")

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _boom)
    manager = _Manager()
    with pytest.raises(RuntimeError, match="turn failed"):
        _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    key = manager.opened[0]["key"]
    assert manager.events[-1] == ("destroy", key)
    assert recorded == [] and manager.provider.kept == []


def test_the_spawn_ceiling_refuses_before_a_session_opens(
    tmp_path, monkeypatch, streamed, admitted
):
    monkeypatch.setattr(
        governance_profiles,
        "governance_permits",
        lambda scope, item="", **kw: SimpleNamespace(permitted=False, reason="off"),
    )
    manager = _Manager()
    with pytest.raises(AgentTurnRefused, match="spawn policy"):
        _run(_sdk(manager, tmp_path).pool().run("x", agent="a1"))
    assert manager.opened == []
    assert [e[0] for e in manager.events] == ["destroy"]


# ── the work dir, the model and the effort ────────────────────────────────────


def test_a_work_dir_outside_the_data_dir_is_refused_with_a_row(tmp_path, denials, streamed):
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    manager = _Manager()
    for target in (outside, data / ".." / "elsewhere", Path("..") / "elsewhere"):
        with pytest.raises(AgentTurnRefused, match="outside the app's data directory"):
            _run(_sdk(manager, data).pool().run("x", agent="a1", work_dir=target))
    assert manager.events == []
    assert [row[2] for row in denials] == ["the work dir is outside the app's data directory"] * 3
    assert {row[3] for row in denials} == {"agent_turn"}


def test_a_missing_work_dir_or_no_data_dir_is_refused(tmp_path, denials, streamed):
    manager = _Manager()
    with pytest.raises(AgentTurnRefused, match="could not be checked"):
        _run(_sdk(manager, tmp_path).pool().run("x", work_dir=tmp_path / "absent"))
    with pytest.raises(AgentTurnRefused, match="no data directory"):
        _run(_sdk(manager, None).pool().run("x", work_dir=tmp_path))
    assert manager.events == [] and len(denials) == 2


def test_a_work_dir_reached_through_a_link_is_refused(tmp_path, denials, streamed):
    # ``make_dir_link`` is a junction on Windows, the reparse point an unprivileged
    # process can make, and a symlink elsewhere.
    data = tmp_path / "data"
    (data / "real").mkdir(parents=True)
    make_dir_link(data / "hop", data / "real")
    manager = _Manager()
    with pytest.raises(AgentTurnRefused, match="link or junction"):
        _run(_sdk(manager, data).pool().run("x", work_dir=data / "hop"))
    linked_home = tmp_path / "linked-data"
    make_dir_link(linked_home, data / "real")
    assert work_dir_refusal(linked_home, linked_home)[1] == (
        "the work dir is reached through a link or junction"
    )
    assert manager.events == []


def test_a_relative_work_dir_is_taken_under_the_data_dir(tmp_path):
    (tmp_path / "runs" / "one").mkdir(parents=True)
    assert work_dir_refusal(tmp_path, "runs/one") == (
        str((tmp_path / "runs" / "one").resolve()),
        "",
    )
    assert work_dir_refusal(tmp_path, tmp_path) == (str(tmp_path.resolve()), "")


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"model": "--dangerous"}, "the model is not a model id"),
        ({"model": "a b"}, "the model is not a model id"),
        ({"model": "/etc/passwd"}, "the model is not a model id"),
        ({"effort": "maximum"}, "the effort is not a reasoning-effort level"),
        ({"label": "Bad Label"}, "the task label is not 1-32 of a-z 0-9 _ -"),
    ],
)
def test_a_malformed_value_is_refused_before_a_session_opens(tmp_path, denials, kwargs, reason):
    manager = _Manager()
    with pytest.raises(ValueError, match=reason):
        _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", **kwargs))
    assert manager.events == []
    assert denials == [(APP, "a1", reason, "agent_turn")]


# ── one bound per app, under the host's ceiling ───────────────────────────────


def test_the_bound_is_shared_lowered_and_never_past_the_ceiling(tmp_path):
    sdk = _sdk(_Manager(), tmp_path)
    assert sdk.pool()._bound.width == DEFAULT_MAX_CONCURRENT
    assert sdk.pool(max_concurrent=2)._bound.width == 2
    # Another pool of the same app, and one from a rebuilt SDK, share that bound.
    assert sdk.pool()._bound.width == 2
    assert _sdk(_Manager(), tmp_path).pool()._bound.width == 2
    assert sdk.pool(max_concurrent=10_000)._bound.width == MAX_CONCURRENT_CEILING
    for bad in ("3", 2.5, True, None):
        with pytest.raises(TypeError):
            sdk.pool(max_concurrent=bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        sdk.pool(max_concurrent=-1)


def test_no_more_tasks_run_at_once_than_the_bound(tmp_path, monkeypatch, admitted):
    width = 2
    running = 0
    peak = 0
    full = asyncio.Event()
    release = asyncio.Event()

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        if running == width:
            full.set()
        await release.wait()
        running -= 1
        return message

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)

    async def _main() -> list[str]:
        pool = _sdk(_Manager(), tmp_path).pool(max_concurrent=width)
        tasks = [asyncio.create_task(pool.run(f"t{i}", agent="a1")) for i in range(5)]
        await full.wait()
        # Each task asks for its place before any other await, so the three past the
        # bound are already waiting by the time two have reached the stream.
        assert pool._bound.active == width
        assert len(pool._bound._waiters) == 3
        release.set()
        return [t.reply for t in await asyncio.gather(*tasks)]

    assert _run(_main()) == [f"t{i}" for i in range(5)]
    assert peak == width


def test_no_claim_lock_outlives_the_turns_that_took_it(tmp_path, admitted, streamed):
    """A pooled key is random per task, so its claim lock must not stay behind: an entry
    goes once no turn holds or waits on it (``agent_turn_sdk._CLAIM_LOCKS``)."""
    manager = _Manager()
    sdk = _sdk(manager, tmp_path)
    pool = sdk.pool(max_concurrent=3)

    async def _batch() -> list[Any]:
        tasks = [pool.run(f"t{i}", agent="a1") for i in range(6)]
        return [*await asyncio.gather(*tasks), await sdk.run(f"{APP}-k-1", "kept", agent="a1")]

    answers = _run(_batch())

    assert [answer.reply for answer in answers[:-1]] == ["reply"] * 6 and answers[-1] == "reply"
    assert len(manager.opened) == 7
    gc.collect()
    assert len(agent_turn_sdk._CLAIM_LOCKS) == 0


def test_a_turn_cancelled_while_it_waits_for_its_keys_claim_gives_up_nothing(
    tmp_path, admitted, streamed, monkeypatch
):
    """The wait for a key's claim lock ends when the caller cancels, like the claim's own
    wait for a busy session: the turn ahead still runs, and no entry stays behind."""
    manager = _Manager()
    sdk = _sdk(manager, tmp_path)
    key = f"{APP}-k-1"
    real_open = manager.get_or_create
    real_lock = agent_turn_sdk._claim_lock

    async def _scene() -> str:
        starting = asyncio.Event()
        start = asyncio.Event()
        queued = asyncio.Event()
        asked: list[str] = []

        async def _open(open_key: str, agent: str | None = None, **kwargs: Any) -> Any:
            starting.set()
            await start.wait()
            return await real_open(open_key, agent=agent, **kwargs)

        def _lock(lock_key: str) -> asyncio.Lock:
            asked.append(lock_key)
            if len(asked) == 2:
                # The second turn waits on the lock next, with no await before it.
                queued.set()
            return real_lock(lock_key)

        monkeypatch.setattr(manager, "get_or_create", _open)
        monkeypatch.setattr(agent_turn_sdk, "_claim_lock", _lock)
        first = asyncio.create_task(sdk.run(key, "first", agent="a1"))
        await starting.wait()
        second = asyncio.create_task(sdk.run(key, "second", agent="a1"))
        await queued.wait()
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        start.set()
        return await first

    assert _run(_scene()) == "reply"
    assert [opened["key"] for opened in manager.opened] == [key]
    assert [call["message"] for call in streamed] == ["first"]
    gc.collect()
    assert len(agent_turn_sdk._CLAIM_LOCKS) == 0


def test_a_waiting_task_that_is_cancelled_gives_up_nothing(tmp_path, monkeypatch, admitted):
    started = asyncio.Event()
    gate = asyncio.Event()

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        started.set()
        await gate.wait()
        return message

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)

    async def _main() -> tuple[int, str, str]:
        pool = _sdk(_Manager(), tmp_path).pool(max_concurrent=1)
        first = asyncio.create_task(pool.run("first", agent="a1"))
        waiting = asyncio.create_task(pool.run("second", agent="a1"))
        await started.wait()
        assert len(pool._bound._waiters) == 1
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        gate.set()
        done = await first
        after = await pool.run("third", agent="a1")
        return pool._bound.active, done.reply, after.reply

    assert _run(_main()) == (0, "first", "third")


# ── the tool feed ─────────────────────────────────────────────────────────────


def test_the_event_callback_sees_each_tool_once_redacted_and_cut(tmp_path, monkeypatch, admitted):
    secret = github_classic()

    async def _stream(provider: Any, message: str, *, on_event: Any = None, **_kw: Any) -> str:
        for event in (
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title=f"gh api -H 'token {secret}'"),
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="the same call, updated"),
            AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, title="done"),
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c2", title="x" * 500),
        ):
            await on_event(event)
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    seen: list[TurnEvent] = []
    _run(_sdk(_Manager(), tmp_path).pool().run("x", agent="a1", on_event=seen.append))

    assert [(e.kind, e.step) for e in seen] == [("tool", 1), ("tool", 2)]
    assert secret not in seen[0].title and seen[0].title.startswith("gh api -H")
    assert len(seen[1].title) == MAX_EVENT_TITLE_CHARS


def test_a_title_is_redacted_in_full_before_it_is_cut():
    """A credential the 200-character cut would split is still masked whole."""
    secret = github_classic()
    title = "x" * (MAX_EVENT_TITLE_CHARS - 10) + secret
    shown = agent_turn_pool._title_for_app(title)
    assert len(shown) <= MAX_EVENT_TITLE_CHARS
    # Cut first, the title would end in the token's first ten characters.
    assert secret[:10] not in shown
    assert agent_turn_pool._title_for_app(None) == ""


def test_the_context_hands_the_turns_its_own_data_dir(tmp_path):
    """``ctx.turns`` checks a pooled work dir against the app's own data directory."""
    from kiro_crew.apps.context import build_app_context

    data = tmp_path / "data"
    data.mkdir()
    ctx = build_app_context(APP, data, permissions={"agentTurns": True}, turn_host={})
    assert ctx.turns is not None and ctx.turns._data_dir == data


def test_a_pooled_tasks_reply_and_tool_title_reach_the_app_masked(tmp_path, monkeypatch, admitted):
    """A pooled task's reply takes the turn's own reply pass and its tool titles the same
    ``apps.app_redaction.redacted_for_app``, so a credential the model repeats or a tool
    names never reaches the app's code as written."""
    secret = github_classic()

    async def _stream(provider: Any, message: str, *, on_event: Any = None, **_kw: Any) -> str:
        await on_event(
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title=f"curl -H 'token {secret}'")
        )
        return f"the token is {secret}"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    seen: list[TurnEvent] = []
    done = _run(_sdk(_Manager(), tmp_path).pool().run("x", agent="a1", on_event=seen.append))

    assert secret not in done.reply and done.reply.startswith("the token is ")
    assert [(secret in event.title, event.title.startswith("curl -H")) for event in seen] == [
        (False, True)
    ]


def test_a_failing_callback_never_fails_the_task(tmp_path, monkeypatch, admitted):
    async def _stream(provider: Any, message: str, *, on_event: Any = None, **_kw: Any) -> str:
        await on_event(AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="t"))
        return "reply"

    def _bad(_event: TurnEvent) -> None:
        raise RuntimeError("callback bug")

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    assert (
        _run(_sdk(_Manager(), tmp_path).pool().run("x", agent="a1", on_event=_bad)).reply == "reply"
    )


# ── a kept transcript is the gateway's record (level 40) ──────────────────────


def test_a_kept_task_records_the_managers_own_session(tmp_path, streamed, admitted, recorded):
    provider = _Provider(cwd=str(tmp_path))
    manager = _Manager(provider)
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))

    assert answer.resume == "a" * 32
    assert provider.kept == [True]
    assert recorded == [
        {"app": APP, "sid": "sid-1", "provider": "acp", "cwd": str(tmp_path), "agent": "a1"}
    ]
    # Kept before the session ends, so the record never names a deleted transcript.
    assert manager.events[-1][0] == "destroy"


def test_a_kept_tasks_reply_reaches_the_app_masked(tmp_path, monkeypatch, admitted, recorded):
    """Keeping the transcript hands back the same reply: the turn's own masked one."""
    secret = github_classic()

    async def _stream(provider: Any, message: str, **_kw: Any) -> str:
        return f"the token is {secret}"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    provider = _Provider(cwd=str(tmp_path))
    pool = _sdk(_Manager(provider), tmp_path).pool()
    answer = _run(pool.run("x", agent="a1", keep_transcript=True))

    assert answer.resume == "a" * 32 and provider.kept == [True]
    assert secret not in answer.reply and answer.reply.startswith("the token is ")


def test_a_provider_with_no_switch_still_records_the_session(
    tmp_path, streamed, admitted, recorded
):
    provider = _Provider()
    provider.client = object()  # type: ignore[assignment]
    answer = _run(
        _sdk(_Manager(provider), tmp_path).pool().run("x", agent="a1", keep_transcript=True)
    )
    assert answer.resume == "a" * 32 and len(recorded) == 1


def test_a_session_outside_the_persistent_mode_records_nothing(
    tmp_path, streamed, admitted, recorded
):
    manager = _Manager(_Provider(memory_mode="temporary"))
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    assert answer.resume == "" and recorded == [] and manager.provider.kept == []


def test_a_discarded_id_the_map_still_answers_is_never_recorded(
    tmp_path, monkeypatch, streamed, admitted, recorded
):
    manager = _Manager()
    real_open = manager.get_or_create

    async def _open(key: str, agent: str | None = None, **kwargs: Any) -> Any:
        opened = await real_open(key, agent=agent, **kwargs)
        manager.provider.session_id = ""  # the session holds no live conversation
        return opened

    monkeypatch.setattr(manager, "get_or_create", _open)
    # ``mapped_sid`` keeps answering the emptied conversation from ``discarded_sid``.
    monkeypatch.setattr(manager, "mapped_sid", lambda key: "sid-discarded")
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    assert answer.resume == "" and recorded == []


def test_a_kas_session_records_its_session(tmp_path, streamed, admitted, recorded):
    """KAS keeps an ended persistent session's record, so a later resume can load it."""
    provider = _Provider(cwd=str(tmp_path))
    manager = _Manager(provider)
    manager.conversation_provider = lambda key: "kas"  # type: ignore[method-assign]
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    assert answer.resume == "a" * 32 and provider.kept == [True]
    assert recorded == [
        {"app": APP, "sid": "sid-1", "provider": "kas", "cwd": str(tmp_path), "agent": "a1"}
    ]


def test_a_session_on_another_harness_records_nothing(tmp_path, streamed, admitted, recorded):
    manager = _Manager()
    manager.conversation_provider = lambda key: "claude"  # type: ignore[method-assign]
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    assert answer.resume == "" and recorded == [] and manager.provider.kept == []


def test_a_task_not_asked_to_stay_resumable_records_nothing(tmp_path, streamed, admitted, recorded):
    manager = _Manager()
    assert _run(_sdk(manager, tmp_path).pool().run("x", agent="a1")).resume == ""
    assert recorded == [] and manager.provider.kept == []


def test_a_record_write_that_fails_loses_the_resume_not_the_task(
    tmp_path, monkeypatch, streamed, admitted
):
    def _disk_full(app: str, **fields: Any) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(app_turn_transcripts, "record", _disk_full)
    manager = _Manager()
    answer = _run(_sdk(manager, tmp_path).pool().run("x", agent="a1", keep_transcript=True))
    assert answer.reply == "reply" and answer.resume == ""
    assert manager.events[-1][0] == "destroy"
