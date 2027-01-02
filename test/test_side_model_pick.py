"""The model and effort a Side Chat turn and a thread reply start their own session on.

Both follow the chat they belong to: its pick, else its Bot's setting, and nothing when it
has neither or runs on another harness. Each case drives the real turn against a recorded
``get_or_create``, on a real config, so the Bot and the harness resolve as they do for the
chat's own turn. The read-only confinement of the same turns is pinned in
``test_side_turn_confinement.py`` and ``test_chat_threads.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, stub_readonly_spec_publisher

from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import side
from kiro_crew.dashboard.side_readonly_spec import PublishedSpec
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.members import DM_SLOT_MODE, is_member_session_key

_BOT = "radar"
_BOT_CHAT = f"member-{_BOT}"
_PICK = {"model": "model-a", "reasoning_effort_override": "high"}
#: Every argument that would carry a model, an effort or a Bot into the session.
_CARRIERS = ("model", "reasoning_effort_override", "crew_agent")


@pytest.fixture
def config(monkeypatch) -> KiroCrewConfig:
    """The configured defaults: model B at Low, on KAS, with no Bot."""
    cfg = KiroCrewConfig()
    cfg.agents = {}
    cfg.agent.acp_backend = cfg.agent.member_acp_backend = ACP_BACKEND_KAS
    cfg.agent.model = "model-b"
    cfg.agent.reasoning_effort = "low"
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    return cfg


@pytest.fixture
def state(tmp_path, monkeypatch):
    """A dashboard whose side and thread turns answer without a harness."""
    stub_readonly_spec_publisher(monkeypatch)
    monkeypatch.setattr(
        chat_threads,
        "publish_readonly_spec",
        lambda base, project=None: PublishedSpec(name=f"{base}--readonly", digest="d" * 64),
    )
    for module in (side, chat_threads):
        monkeypatch.setattr(module, "stream_and_collect", AsyncMock(return_value="An answer."))
        monkeypatch.setattr(module, "warm_project_agent_names", AsyncMock())
        monkeypatch.setattr(module, "claude_adapter_honours_session_options", lambda: True)
    return _make_state(tmp_path)


class _Sessions:
    """Records each start, and holds the side session until it is destroyed."""

    def __init__(self, state, provider: Any = None) -> None:
        self.provider = provider
        self.starts: list[dict[str, Any]] = []
        self.destroyed: list[str] = []
        self.live: dict[str, Any] = {}
        state.sessions.get_provider = self.live.get
        state.sessions.get_or_create = self._get_or_create
        state.sessions.destroy = self._destroy
        state.sessions.release = MagicMock()

    async def _get_or_create(self, key: str, **kwargs: Any):
        is_new = key not in self.live
        self.live.setdefault(key, self.provider or MagicMock(name=key))
        self.starts.append(kwargs)
        return self.live[key], is_new, False

    async def _destroy(self, key: str) -> None:
        self.destroyed.append(key)
        self.live.pop(key, None)


async def _side_turn(state, slot, run: str = "run-1") -> None:
    if slot._side is None:
        slot._side = SideState(open=True, created_at="2026-01-01T00:00:00Z")
    slot._side.append_user("A question?")
    slot._side.last_run_id = run
    slot._side.is_complete = False
    await side._run_side_turn(state, slot, run, "A question?", is_first_turn=True)


async def _thread_turn(state, slot, run: str = "run-1") -> None:
    parent = {"role": "assistant", "content": "An earlier answer."}
    await chat_threads._run_thread_turn(
        state, slot, "m-1", run, "A question?", parent, [], f"{slot.key}:m-1", None
    )


both_turns = pytest.mark.parametrize("turn", [_side_turn, _thread_turn], ids=["side", "thread"])


async def _start(state, slot, turn) -> dict[str, Any]:
    """What *turn* passed to ``get_or_create`` to carry a model, an effort or a Bot."""
    sessions = _Sessions(state)
    await turn(state, slot)
    (kwargs,) = sessions.starts
    return {name: kwargs[name] for name in _CARRIERS if name in kwargs}


def _pick(slot, model: str = "model-a", effort: str = "high") -> None:
    slot.model, slot.reasoning_effort = model, effort


def _bot(config, **fields: Any) -> None:
    """Add the Bot whose own chat is ``_BOT_CHAT``."""
    config.agents[_BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew", **fields)


@both_turns
@pytest.mark.asyncio
async def test_a_turn_starts_on_the_model_and_effort_picked_in_its_chat(state, config, turn):
    slot = state.get_or_create_slot("chat-1")
    _pick(slot)
    assert await _start(state, slot, turn) == _PICK


@both_turns
@pytest.mark.asyncio
async def test_a_chat_on_default_passes_neither_value(state, config, turn):
    slot = state.get_or_create_slot("chat-1")
    assert await _start(state, slot, turn) == {}


@pytest.mark.parametrize(
    ("model", "served", "moved"),
    [
        pytest.param("auto", ["auto", "model-x"], True, id="auto"),
        pytest.param("auto", ["model-x"], False, id="auto-not-served"),
        pytest.param("model-a", ["auto", "model-x"], False, id="another-pick"),
        pytest.param("", ["auto", "model-x"], False, id="default"),
    ],
)
@both_turns
@pytest.mark.asyncio
async def test_an_auto_pick_moves_the_kas_session_off_the_model_it_inherited(
    state, config, turn, monkeypatch, model, served, moved
):
    """A KAS start reads ``auto`` as nothing picked and takes kiro-cli's default model, so
    the session is moved to Auto before the question is asked, as the chat's own is."""
    order: list[str] = []
    provider = MagicMock(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        client=SimpleNamespace(served_model="model-x", kas_auto_judged_ids=served),
        set_model=AsyncMock(side_effect=order.append),
    )

    async def _ask(*_args: Any, **_kwargs: Any) -> str:
        order.append("asked")
        return "An answer."

    for module in (side, chat_threads):
        monkeypatch.setattr(module, "stream_and_collect", _ask)
    slot = state.get_or_create_slot("chat-1")
    _pick(slot, model, "")
    _Sessions(state, provider)
    await turn(state, slot)
    assert order == (["auto", "asked"] if moved else ["asked"])


@pytest.mark.asyncio
async def test_a_stop_during_the_move_to_auto_leaves_no_session_to_reuse(state, config):
    """The stopped session was never asked anything and runs on neither pick, so the next
    question must not find it vouched for by the binding of the session before it."""
    slot = state.get_or_create_slot("chat-1")
    _pick(slot)
    sessions = _Sessions(state)
    await _side_turn(state, slot)

    _pick(slot, "auto")
    sessions.provider = MagicMock(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        client=SimpleNamespace(served_model="model-x", kas_auto_judged_ids=["auto", "model-x"]),
        set_model=AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await _side_turn(state, slot, "run-2")

    _pick(slot)
    sessions.destroyed.clear()
    sessions.provider = None
    await _side_turn(state, slot, "run-3")
    assert sessions.destroyed == [f"side:chat-1:{slot._side.gen}"]
    assert sessions.starts[-1]["model"] == "model-a"


@pytest.mark.asyncio
async def test_a_chat_on_default_keeps_the_side_binding_it_had(state, config):
    slot = state.get_or_create_slot("chat-1")
    await _start(state, slot, _side_turn)
    assert slot._side.binding == ("kirocrew--readonly", "", "d" * 64)


@both_turns
@pytest.mark.asyncio
async def test_a_bots_own_chat_starts_on_the_bots_model_and_effort(state, config, turn):
    """As values and never as ``crew_agent``: for a Bot whose capabilities are managed,
    that would load the Bot's own agent spec in place of the read-only one asked for."""
    _bot(config, model="model-a", reasoning_effort="high")
    slot = state.get_or_create_slot(_BOT_CHAT, agent=_BOT, mode=DM_SLOT_MODE)
    assert await _start(state, slot, turn) == _PICK


@both_turns
@pytest.mark.asyncio
async def test_a_pick_in_a_bots_chat_outranks_the_bot(state, config, turn):
    _bot(config, model="model-c", reasoning_effort="max")
    slot = state.get_or_create_slot(_BOT_CHAT, agent=_BOT, mode=DM_SLOT_MODE)
    _pick(slot, effort="")
    # The effort was not picked, so the Bot's stands, as in the chat itself.
    assert await _start(state, slot, turn) == {**_PICK, "reasoning_effort_override": "max"}


@both_turns
@pytest.mark.asyncio
async def test_a_bot_that_sets_neither_passes_neither(state, config, turn):
    _bot(config)
    slot = state.get_or_create_slot(_BOT_CHAT, agent=_BOT, mode=DM_SLOT_MODE)
    assert await _start(state, slot, turn) == {}


@both_turns
@pytest.mark.asyncio
async def test_a_template_chat_takes_nothing_from_a_bot_of_the_same_name(state, config, turn):
    config.agents["kirocrew"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", model="model-c", reasoning_effort="max"
    )
    slot = state.get_or_create_slot("chat-1", agent="kirocrew")
    slot.agent_kind = "template"
    assert await _start(state, slot, turn) == {}


@pytest.mark.parametrize(
    ("model", "effort", "expected"),
    [
        pytest.param("model-c", "high", {**_PICK, "model": "model-c"}, id="model"),
        pytest.param("model-a", "max", {**_PICK, "reasoning_effort_override": "max"}, id="effort"),
        pytest.param("", "", {}, id="back-to-default"),
    ],
)
@pytest.mark.asyncio
async def test_a_change_in_the_chat_restarts_the_open_side_session_on_it(
    state, config, model, effort, expected
):
    slot = state.get_or_create_slot("chat-1")
    _pick(slot)
    sessions = _Sessions(state)
    await _side_turn(state, slot)
    await _side_turn(state, slot, "run-2")
    assert sessions.destroyed == [], "an unchanged chat keeps its side session"

    _pick(slot, model, effort)
    await _side_turn(state, slot, "run-3")
    assert sessions.destroyed == [f"side:chat-1:{slot._side.gen}"]
    last = sessions.starts[-1]
    assert {name: last[name] for name in _CARRIERS if name in last} == expected


@both_turns
@pytest.mark.asyncio
async def test_a_chat_created_on_another_harness_passes_nothing(state, config, turn):
    slot = state.get_or_create_slot("chat-1")
    slot.backend = ACP_BACKEND_CLAUDE
    _pick(slot)
    assert await _start(state, slot, turn) == {}


@both_turns
@pytest.mark.asyncio
async def test_a_chat_created_on_the_configured_harness_passes_its_pick(state, config, turn):
    slot = state.get_or_create_slot("chat-1")
    slot.backend = ACP_BACKEND_KAS
    _pick(slot)
    assert await _start(state, slot, turn) == _PICK


@pytest.mark.parametrize("pinned", [True, False], ids=["bot-pin", "member-route"])
@both_turns
@pytest.mark.asyncio
async def test_a_bot_on_another_harness_passes_nothing(state, config, turn, pinned):
    """A Bot's chat runs on the Bot's own harness, else on the one Settings gives Bots;
    its side session runs on the configured one."""
    config.agent.acp_backend = ACP_BACKEND_CLAUDE
    config.agent.member_acp_backend = ACP_BACKEND_CLAUDE if pinned else ACP_BACKEND_KAS
    _bot(
        config,
        model="model-a",
        reasoning_effort="high",
        acp_backend=ACP_BACKEND_KAS if pinned else "",
    )
    slot = state.get_or_create_slot(_BOT_CHAT, agent=_BOT, mode=DM_SLOT_MODE)
    assert is_member_session_key(effective_session_key(slot))
    assert await _start(state, slot, turn) == {}


@pytest.mark.parametrize(
    ("live", "expected"),
    [(ACP_BACKEND_CODEX, ("", "")), (ACP_BACKEND_KAS, ("model-a", "high"))],
)
@pytest.mark.asyncio
async def test_a_live_chat_is_judged_by_the_harness_its_session_runs_on(
    state, config, live, expected
):
    """The configured harness can change under a running chat, whose session and pick
    then still belong to the old one."""
    slot = state.get_or_create_slot("chat-1")
    _pick(slot)
    provider = SimpleNamespace(capabilities=capabilities_for(live))
    state.sessions.get_provider = {effective_session_key(slot): provider}.get
    assert await side.chat_model_pick(state, slot, config) == expected


@pytest.mark.parametrize(
    ("live", "member_route", "pin", "bot_effort"),
    [
        pytest.param(ACP_BACKEND_CLAUDE, ACP_BACKEND_STRANDS, "", "high", id="next-at-launch"),
        pytest.param(ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, "gone", "high", id="next-cannot-start"),
        pytest.param(ACP_BACKEND_STRANDS, ACP_BACKEND_KAS, "", "", id="live-at-launch"),
    ],
)
@pytest.mark.asyncio
async def test_a_bots_next_harness_does_not_decide_what_its_live_chat_passes(
    state, config, live, member_route, pin, bot_effort
):
    """The Bot's harness can change under its running chat. The new one, startable or not,
    decides only the chat's next start. Strands is set through the member route: a pin to
    it runs the Bot on KAS."""
    config.agent.acp_backend, config.agent.member_acp_backend = live, member_route
    _bot(config, model="model-c", reasoning_effort="high", acp_backend=pin)
    slot = state.get_or_create_slot(_BOT_CHAT, agent=_BOT, mode=DM_SLOT_MODE)
    slot.model = "model-a"
    assert await side.chat_model_pick(state, slot, config) == ("", ""), "no session is live yet"

    provider = SimpleNamespace(capabilities=capabilities_for(live))
    state.sessions.get_provider = {effective_session_key(slot): provider}.get
    assert await side.chat_model_pick(state, slot, config) == ("model-a", bot_effort)
    slot.reasoning_effort = "low"
    assert await side.chat_model_pick(state, slot, config) == ("model-a", "low")


@pytest.mark.asyncio
async def test_a_bots_effort_is_not_handed_to_a_harness_that_takes_it_at_launch(state, config):
    """The chat itself runs without it there: only a level picked in the chat reaches the
    launch arguments, so the Bot's model travels alone and a picked level still does."""
    config.agent.acp_backend = config.agent.member_acp_backend = ACP_BACKEND_STRANDS
    _bot(config, model="model-a", reasoning_effort="high")
    slot = state.get_or_create_slot("chat-1", agent=_BOT)
    assert await side.chat_model_pick(state, slot, config) == ("model-a", "")
    slot.reasoning_effort = "low"
    assert await side.chat_model_pick(state, slot, config) == ("model-a", "low")


@pytest.mark.asyncio
async def test_a_chat_whose_harness_cannot_be_told_starts_on_the_defaults(
    state, config, monkeypatch, caplog
):
    slot = state.get_or_create_slot("chat-1")
    _pick(slot)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_model_pick.resolve_session_agent_bindings",
        MagicMock(side_effect=ValueError("unreadable record")),
    )
    assert await side.chat_model_pick(state, slot, config) == ("", "")
    assert "starts on the defaults" in caplog.text
    assert await side.chat_model_pick(state, slot, None) == ("", "")
