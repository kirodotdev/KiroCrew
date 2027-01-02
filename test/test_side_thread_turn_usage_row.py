"""A Side Chat turn and a reply-thread turn each write the usage row the Spend tab sums.

Both run through the real ``stream_and_collect`` on a session whose per-turn stats
bill credits the way kiro-cli's do (a fresh stats object per prompt). The row is keyed
by the turn's own session, so its metric surface is ``side`` or ``thread``, and names
the turn's resolved agent, never the derived read-only spec its session runs under.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from side_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _SIDE_QUESTION,
    _capture_broadcasts,
    _published_readonly_spec_fixture,
)
from test_chat_threads import _member_slot, _prime_threads_flag
from test_side_turn_confinement import _configure_backend

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers.side import _run_side_turn
from kiro_crew.dashboard.side_readonly_spec import PublishedSpec
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import await_until


class _BilledSession:
    """A kiro session that answers and bills the next credits in *bills*, one per turn."""

    def __init__(self, bills: list[float]) -> None:
        self.capabilities = capabilities_for(ACP_BACKEND_KIRO)
        self.session_id = "acp-1"
        self._bills = bills
        self.last_prompt_stats: object = None

    async def stream(self, message, **_kw):
        # A new stats object per prompt, as the ACP runner installs one.
        self.last_prompt_stats = SimpleNamespace(credits=self._bills.pop(0))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="an answer")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.fixture
def rows(tmp_path, monkeypatch):
    """The usage rows written so far, read back from a throwaway row store."""
    store = tmp_path / "usage-tokens"
    store.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", store)
    for name in ("_COST_CACHE", "_COST_CACHE_KEY"):
        monkeypatch.setattr(usage_mod, name, None)

    def _read() -> list[dict]:
        shards = sorted(store.glob("*.jsonl"))
        return [json.loads(line) for f in shards for line in f.read_text().splitlines()]

    return _read


async def _side_turns(tmp_path, monkeypatch, bills: list[float]) -> tuple[str, list[str]]:
    """One Side Chat turn per entry of *bills*, on one reused session.

    Returns its key and the agent each turn asked its session for.
    """
    _configure_backend(monkeypatch, ACP_BACKEND_KIRO)
    state = _make_state(tmp_path, context_builder=SimpleNamespace(hooks=HookManager(HooksConfig())))
    _capture_broadcasts(state)
    parent = state.get_or_create_slot("parent")
    parent._side = SideState(open=True, created_at="2026-01-01T00:00:00Z")
    session = _BilledSession(bills)
    agents: list[str] = []

    async def _get_or_create(key, **kwargs):
        agents.append(kwargs["agent"])
        return session, False, False

    state.sessions.get_or_create = _get_or_create
    for n in range(len(bills)):
        run_id = f"run-{n}"
        parent._side.append_user(_SIDE_QUESTION)
        parent._side.last_run_id = run_id
        parent._side.is_complete = False
        await _run_side_turn(state, parent, run_id, _SIDE_QUESTION, is_first_turn=n == 0)
    return f"side:parent:{parent._side.gen}", agents


async def _thread_turn(tmp_path, monkeypatch) -> tuple[str, str]:
    """One kiro-cli reply-thread turn billing 1,000 credits.

    Returns its session key and the agent the turn asked its session for.
    """
    _prime_threads_flag(True)
    state = _make_state(tmp_path, context_builder=SimpleNamespace(hooks=HookManager(HooksConfig())))
    _capture_broadcasts(state)
    slot, mid = _member_slot(state)
    monkeypatch.setattr(
        chat_threads.KiroCrewConfig,
        "load",
        classmethod(
            lambda cls: SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KIRO))
        ),
    )

    async def _no_warm(*_a, **_kw):
        return None

    monkeypatch.setattr(chat_threads, "warm_project_agent_names", _no_warm)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.publish_readonly_spec",
        lambda base, project=None: PublishedSpec(name=f"{base}--readonly", digest="d" * 64),
    )
    monkeypatch.setattr(
        chat_threads,
        "resolve_agent_bindings",
        lambda *a, **k: SimpleNamespace(kiro_agent="kirocrew", requested_resolved=True),
    )

    agents: list[str] = []

    async def _get_or_create(key, **kwargs):
        agents.append(kwargs["agent"])
        return _BilledSession([1000.0]), True, False

    state.sessions.get_or_create = _get_or_create
    key = chat_threads.thread_session_key(slot.key, mid)
    identity = state.conversation_log.thread_transcript_identity(slot_history_key(slot))
    await chat_threads._thread_turn_body(
        state, slot, mid, "run-1", "where?", slot.messages[1], [], key, identity
    )
    (agent,) = agents
    return key, agent


@pytest.mark.asyncio
async def test_a_reply_thread_turn_writes_its_usage_row(rows, tmp_path, monkeypatch):
    key, session_agent = await _thread_turn(tmp_path, monkeypatch)
    (row,) = rows()
    assert (row["slot"], row["surface"], row["credits"]) == (key, "thread", 1000.0)
    # The resolved agent, not the derived read-only spec the session ran under.
    assert (session_agent, row["agent"]) == ("kirocrew--readonly", "kirocrew")
    assert usage_mod.cost_breakdown(1)["credits"] == 1000.0


@pytest.mark.asyncio
async def test_each_side_chat_turn_writes_its_own_usage_row(rows, tmp_path, monkeypatch):
    # The session is reused, so the second row must hold the second turn's credits only.
    key, session_agents = await _side_turns(tmp_path, monkeypatch, [1000.0, 250.0])
    written = rows()
    assert [(r["slot"], r["surface"], r["credits"]) for r in written] == [
        (key, "side", 1000.0),
        (key, "side", 250.0),
    ]
    # Each row names the resolved agent, not the derived read-only spec.
    assert all(a.endswith("--readonly") for a in session_agents)
    assert [r["agent"] for r in written] == [a.removesuffix("--readonly") for a in session_agents]
    assert usage_mod.cost_breakdown(1)["credits"] == 1250.0


@pytest.mark.asyncio
async def test_a_stop_during_the_usage_write_still_writes_the_row(rows, tmp_path, monkeypatch):
    # The append is still queued for an executor worker when Stop cancels the turn.
    entered, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    outcome: list[str] = []
    real_write = usage_mod.persist_token_record_async

    async def _queued_write(*args, **kwargs):
        try:
            entered.set()
            await release.wait()
            await real_write(*args, **kwargs)
            outcome.append("written")
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise
        finally:
            done.set()

    monkeypatch.setattr(usage_mod, "persist_token_record_async", _queued_write)
    turn = asyncio.create_task(_side_turns(tmp_path, monkeypatch, [1000.0]))
    await await_until(entered, what="the usage write")
    turn.cancel()  # what api_side_stop does to the side task
    with pytest.raises(asyncio.CancelledError):
        await await_until(turn, what="the stopped turn")
    release.set()
    await await_until(done, what="the shielded write")
    assert outcome == ["written"]
    (row,) = rows()
    assert (row["slot"].split(":")[0], row["surface"], row["credits"]) == ("side", "side", 1000.0)
