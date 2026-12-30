"""The owner's fork of a chat they set to Trust opens on Trust, and nothing wider.

``POST /api/chat/slots/{slot}/fork`` gives the child Trust through ``chat_fork_mode``
only when the source holds a Trust the owner set and the owner's own browser forks it.
The child is seeded before it is published and its kept-chats record is written inside
the fork; a record the disk refused fails the fork with no Trust left behind. Every
other fork opens on Normal: Reads, Approve for me, an inherited or card-scoped Trust,
the New chat default, a relayed pane's, a teammate's, an app's and an agent's.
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


async def _post_fork(
    state: Any, *, marks: dict | None = None, headers: dict | None = None
) -> tuple[int, dict]:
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
        return resp.status, await resp.json()


async def _fork(state: Any, **kwargs: Any) -> Any:
    status, body = await _post_fork(state, **kwargs)
    assert status == 200, body
    return state._slots[body["key"]]


def _normal(slot: Any) -> bool:
    return slot._trust is False and slot._trust_reads is False


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The kept-chats record writes the fork makes; set ``kept.append(False)`` to fail."""
    from kiro_crew.dashboard import chat_trust_restart

    writes: list[bool] = []

    def _record(state: Any) -> bool:
        writes.append(True)
        return not (len(writes) > 1 and writes[0] is False)

    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", _record)
    return writes


@pytest.mark.asyncio
async def test_a_fork_of_an_owner_set_trust_chat_opens_on_trust(state, sel, kept) -> None:
    _hold(state._slots["parent"], trust=True, owner_set=True)

    child = await _fork(state)

    assert child._trust is True
    assert child._trust_owner_set is True
    assert child._posture_inherited is False
    assert kept == [True]
    assert sel.mode_changes() == [("chat_fork_mode", "mode_change:trust")]


@pytest.mark.asyncio
async def test_a_failed_save_fails_the_fork_and_leaves_no_trust(
    state, sel, kept, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_trust_restart

    _hold(state._slots["parent"], trust=True, owner_set=True)
    before = set(state._slots)
    children: list[str] = []

    def _refused(state: Any) -> bool:
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        for key in set(state._slots) - before:
            history_key = slot_history_key(state._slots[key])
            assert state.conversation_log.has_log(history_key)  # saved before this write
            children.append(history_key)
        return False

    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", _refused)

    status, body = await _post_fork(state)

    assert status == 503
    assert body["code"] == "mode_not_saved"
    assert set(state._slots) == before
    # The child's transcript was saved before the refused write; it goes too, so
    # a retry leaves no copy for Older Sessions.
    assert len(children) == 1
    assert not state.conversation_log.has_log(children[0])
    assert sel.mode_changes() == [
        ("chat_fork_mode", "mode_change:trust"),
        ("chat_fork_mode", "mode_change:normal"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("default", ["trust", "trust_reads"])
async def test_a_fork_of_a_normal_chat_never_takes_a_wider_default(
    state, cfg, sel, default
) -> None:
    """A fork never holds more than its source, whatever the New chat default says."""
    cfg.dashboard.default_approval_mode = default

    child = await _fork(state)

    assert _normal(child)
    assert sel.mode_changes() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "posture",
    [
        pytest.param({"reads": True, "own_pick": True}, id="reads-the-owner-picked"),
        pytest.param({"reads": True}, id="reads-an-app-or-channel-set"),
        pytest.param({"trust": True, "inherited": True}, id="inherited-from-its-agent"),
        pytest.param({"trust": True, "owner_set": True, "inherited": True}, id="inherited-owner"),
        pytest.param({"trust": True, "owner_set": True, "card": True}, id="card-scoped"),
        pytest.param({"trust": True}, id="trust-nobody-pressed"),
    ],
)
async def test_a_source_without_the_owners_trust_forks_to_normal(state, cfg, sel, posture) -> None:
    cfg.dashboard.default_approval_mode = "trust"
    _hold(state._slots["parent"], **posture)

    child = await _fork(state)

    assert _normal(child)
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_source_on_approve_for_me_forks_to_normal(state, sel) -> None:
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    approve_for_me_keys(state).add(effective_session_key(state._slots["parent"]))

    child = await _fork(state)

    assert effective_session_key(child) not in approve_for_me_keys(state)
    assert _normal(child)


@pytest.mark.asyncio
async def test_a_pane_relayed_fork_stays_normal(state, sel) -> None:
    """A relayed pane gives no standing grant, so the fork it sends carries none."""
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    _hold(state._slots["parent"], trust=True, owner_set=True)

    child = await _fork(state, headers={PANE_RELAY_MARKER: "1"})

    assert _normal(child)
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_source_lowered_while_the_fork_runs_gives_the_child_nothing(
    state, sel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_fork, chat_fork_mode

    parent = state._slots["parent"]
    _hold(parent, trust=True, owner_set=True)
    real = chat_fork_mode.fork_start_mode

    async def _then_lower(*args: Any, **kwargs: Any) -> str:
        answer = await real(*args, **kwargs)
        _hold(parent)
        return answer

    monkeypatch.setattr(chat_fork, "fork_start_mode", _then_lower)

    child = await _fork(state)

    assert _normal(child)
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_a_child_the_owner_already_picked_a_mode_on_is_left_alone(
    state, sel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_fork, chat_fork_mode

    _hold(state._slots["parent"], trust=True, owner_set=True)
    real = chat_fork_mode.fork_mode_stamp

    def _picked_first(*args: Any) -> Any:
        stamp = real(*args)

        def _stamp(child: Any) -> None:
            # The owner picked Normal on the child while the fork was still binding.
            child._mode_own_pick = True
            stamp(child)

        return _stamp

    monkeypatch.setattr(chat_fork, "fork_mode_stamp", _picked_first)

    child = await _fork(state)

    assert _normal(child)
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

    assert _normal(child)
    assert sel.mode_changes() == []


@pytest.mark.asyncio
async def test_an_admitted_teammates_fork_carries_no_trust(state, cfg, monkeypatch) -> None:
    """Only the machine owner's own fork carries Trust, never a Shared Crew teammate's."""
    from kiro_crew.dashboard import chat_default_mode, chat_fork_mode

    parent = state._slots["parent"]
    _hold(parent, trust=True, owner_set=True)
    monkeypatch.setattr(chat_default_mode, "_owner_browser_request", lambda request: False)
    monkeypatch.setattr(chat_default_mode, "_teammate_seeder", lambda request, slot: "mate")

    assert await chat_fork_mode.fork_start_mode(object(), parent, cfg, None) == ""
