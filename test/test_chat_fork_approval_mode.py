"""A person's fork opens on the approval mode they picked on the source chat.

``POST /api/chat/slots/{slot}/fork`` gives the child the owner's own pick on the source
(an owner-set Trust, an owner-picked Reads) through ``chat_fork_mode``, before the child
is published, and never anything wider: a source with no such pick forks to Normal
whatever the New chat default says. A posture the source only inherited from the agent
that created it, a card-scoped Trust, a Reads nobody picked, Approve for me, a relayed
pane's fork and a fork an app or an agent makes all open on Normal.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.sandboxed_internal_caller import OWN_SESSION_KEY


class _SelRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.calls.append(kw)

    def log_tool_invocation(self, **kw: Any) -> None:
        self.calls.append(kw)

    def mode_changes(self) -> list[tuple[str, str]]:
        return [
            (c["caller"], c["operation"])
            for c in self.calls
            if str(c.get("operation", "")).startswith("mode_change:")
        ]


@pytest.fixture
def sel(monkeypatch: pytest.MonkeyPatch) -> _SelRecorder:
    import kiro_crew.sel as sel_mod

    recorder = _SelRecorder()
    monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def cfg(monkeypatch: pytest.MonkeyPatch) -> KiroCrewConfig:
    from kiro_crew import approval_mode_policy

    cfg = KiroCrewConfig()
    cfg.dashboard.default_approval_mode = "normal"
    monkeypatch.setattr("kiro_crew.dashboard.chat_fork.KiroCrewConfig.load", lambda: cfg)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda mode: True)
    return cfg


@pytest.fixture
def state(tmp_path, monkeypatch, cfg) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent")
    slot.append("user", "hello", "msg msg-u")
    slot.append("assistant", "hi", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return state


def _hold(
    slot: Any,
    *,
    trust=False,
    owner_set=False,
    reads=False,
    inherited=False,
    card=False,
    own_pick=False,
):
    slot._mode_own_pick = own_pick
    slot._trust = trust
    slot._trust_owner_set = owner_set
    slot._trust_card_scoped = card
    slot._trust_reads = reads
    slot._posture_inherited = inherited


async def _fork(state: Any, *, marks: dict | None = None, headers: dict | None = None) -> Any:
    app = _make_app(state)
    if marks:

        @web.middleware
        async def _mark(request: web.Request, handler):
            for key, value in marks.items():
                request[key] = value
            return await handler(request)

        app.middlewares.insert(0, _mark)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={}, headers=headers or {})
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    return state._slots[body["key"]]


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The kept-chats record writes the fork route awaits before it answers."""
    from kiro_crew.dashboard import mode_scope

    writes: list[Any] = []

    async def _record(state: Any, yolo_saved: bool = True) -> None:
        writes.append(state)

    monkeypatch.setattr(mode_scope, "record_or_notify", _record)
    return writes


@pytest.mark.asyncio
async def test_a_fork_of_an_owner_set_trust_chat_opens_on_trust(state, sel, kept) -> None:
    _hold(state._slots["parent"], trust=True, owner_set=True)

    child = await _fork(state)

    # Kept over a restart before the fork is answered.
    assert kept == [state]
    assert child._trust is True
    assert child._trust_owner_set is True
    assert child._posture_inherited is False
    assert sel.mode_changes() == [("chat_default_mode", "mode_change:trust")]


@pytest.mark.asyncio
async def test_a_fork_of_a_reads_chat_opens_on_reads(state, cfg, sel) -> None:
    cfg.dashboard.default_approval_mode = "trust"
    _hold(state._slots["parent"], reads=True, own_pick=True)

    child = await _fork(state)

    # The source's own pick wins over the New chat default.
    assert child._trust_reads is True
    assert child._trust is False


@pytest.mark.asyncio
@pytest.mark.parametrize("default", ["trust", "trust_reads"])
async def test_a_fork_of_a_normal_chat_never_takes_a_wider_default(
    state, cfg, sel, default
) -> None:
    """A fork never holds more than its source, whatever the New chat default says."""
    cfg.dashboard.default_approval_mode = default

    child = await _fork(state)

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_fork_of_a_normal_chat_with_no_default_stays_normal(state, sel) -> None:
    child = await _fork(state)

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "posture",
    [
        pytest.param({"trust": True, "inherited": True}, id="inherited-from-its-agent"),
        pytest.param({"reads": True, "inherited": True}, id="inherited-reads"),
        pytest.param({"trust": True, "owner_set": True, "card": True}, id="card-scoped"),
        pytest.param({"trust": True}, id="trust-nobody-pressed"),
        pytest.param({"reads": True}, id="reads-an-app-or-channel-set"),
        pytest.param({"reads": True, "own_pick": True, "inherited": True}, id="inherited-pick"),
    ],
)
async def test_a_posture_that_is_not_the_persons_pick_is_not_carried(
    state, cfg, sel, posture
) -> None:
    cfg.dashboard.default_approval_mode = "trust"
    _hold(state._slots["parent"], **posture)

    child = await _fork(state)

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_source_on_approve_for_me_forks_to_normal(state, sel) -> None:
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    approve_for_me_keys(state).add(effective_session_key(state._slots["parent"]))

    child = await _fork(state)

    assert effective_session_key(child) not in approve_for_me_keys(state)
    assert child._trust is False and child._trust_reads is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "posture",
    [
        pytest.param({"trust": True, "owner_set": True}, id="trust"),
        pytest.param({"reads": True, "own_pick": True}, id="reads"),
    ],
)
async def test_a_pane_relayed_fork_stays_normal(state, sel, posture) -> None:
    """A relayed pane gives no standing grant, so the fork it sends carries none."""
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    _hold(state._slots["parent"], **posture)

    child = await _fork(state, headers={PANE_RELAY_MARKER: "1"})

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_source_lowered_while_the_fork_runs_gives_the_child_nothing(
    state, sel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_fork, chat_fork_mode

    parent = state._slots["parent"]
    _hold(parent, trust=True, owner_set=True)
    real = chat_fork_mode.fork_start_mode

    async def _then_lower(*args: Any, **kwargs: Any) -> tuple[str, str]:
        answer = await real(*args, **kwargs)
        _hold(parent)
        return answer

    monkeypatch.setattr(chat_fork, "fork_start_mode", _then_lower)

    child = await _fork(state)

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["internal-caller", "agent-on-its-own-session"])
async def test_an_agents_fork_of_a_trust_chat_stays_normal(state, cfg, sel, caller) -> None:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    cfg.dashboard.default_approval_mode = "trust"
    parent = state._slots["parent"]
    _hold(parent, trust=True, owner_set=True)
    # The sandboxed-caller checkpoint holds an agent's request to its own session; the
    # route's own exclusion is what keeps it Normal, whatever the identity reads as.
    marks = (
        {"internal_auth": True}
        if caller == "internal-caller"
        else {OWN_SESSION_KEY: effective_session_key(parent)}
    )

    child = await _fork(state, marks=marks)

    assert child._trust is False and child._trust_reads is False
    assert sel.mode_changes() == []
