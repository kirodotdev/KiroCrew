"""What no session on the sharing backend (KAS), and no limit the operator lifted, may meet.

A non-KAS session on a sharing KAS gateway keeps main's limits (``limits_off.arriving``,
``agent_budget.main_price``). A KAS session there keeps the answer it had before, an
explicit ``KIROCREW_NO_LIMITS`` holds on every backend, and a Claude or Codex gateway
gains nothing and refuses nothing new. Each site that judges an arrival or a price is
pinned here with a claude and a codex cell beside the KAS one.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from test_mate_worker_dispatch import crewmate  # noqa: F401

from kiro_crew import limits_off
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "close_subagent_managers")

NON_KAS = (ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX)


@pytest.fixture
def kas_gateway(monkeypatch):
    """A gateway on KAS whose chats share, with nothing stored and no guard switch."""
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: backend == ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: False)


@pytest.fixture
def non_kas_gateway(monkeypatch, request):
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: request.param)
    return request.param


# -- R1: an explicit operator lift holds on every backend -------------------------------


@pytest.mark.parametrize("raw", ["all", limits_off.SUBAGENT_QUEUE])
@pytest.mark.parametrize("backend", (ACP_BACKEND_KAS, *NON_KAS))
def test_an_explicit_sub_agent_lift_holds_main_cap_off_every_backend(
    kas_gateway, monkeypatch, raw, backend
):
    from kiro_crew.subagent_manager.admission import start_backend

    monkeypatch.setenv(limits_off.ENV, raw)
    assert start_backend.main_cap(backend) is None


@pytest.mark.parametrize("non_kas_gateway", NON_KAS, indirect=True)
@pytest.mark.parametrize("backend", NON_KAS)
def test_an_explicit_lift_holds_on_a_claude_or_codex_gateway(non_kas_gateway, monkeypatch, backend):
    from kiro_crew import agent_budget
    from kiro_crew.subagent_manager.admission import start_backend

    monkeypatch.setenv(limits_off.ENV, "all")
    assert start_backend.main_cap(backend) is None
    # A lifted host-memory guard on a gateway whose chats do not share prices nothing new.
    assert agent_budget.main_price(backend) is False


@pytest.mark.parametrize("backend", (ACP_BACKEND_KAS, *NON_KAS))
def test_the_gate_starts_any_root_spawn_under_an_explicit_lift(kas_gateway, monkeypatch, backend):
    """40 running under a cap of 64, ``KIROCREW_NO_LIMITS=subagent_queue``: the base
    started a claude, a codex and a KAS root spawn alike."""
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew.subagent import SubagentManager

    monkeypatch.setenv(limits_off.ENV, limits_off.SUBAGENT_QUEUE)
    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._user_max_concurrent = mgr._max_concurrent = 64
    mgr._running_count = 40
    with patch.object(SubagentManager, "_run", new=AsyncMock(return_value=None)):
        info, _events, _sel = harness._spawn_capturing_queued(
            mgr, memory=(True, 64.0), backend=backend
        )
    assert info is not None and not info.queued, info


# -- R2: a KAS claim's price, whatever the config watcher holds -------------------------


def test_a_kas_claim_keeps_its_price_with_no_config_snapshot(kas_gateway, monkeypatch):
    from kiro_crew import agent_budget, turn_class
    from kiro_crew.config import live

    monkeypatch.setattr(live, "snapshot", lambda: None)
    price = turn_class.engine_price("chat-9-9", None, False)
    assert (
        getattr(price, "floor", 1.0) == 1.0 and getattr(price, "func", None) is turn_class.own_scope
    )
    assert agent_budget.main_price(None) is False
    for backend in NON_KAS:  # a named override is known without the snapshot
        assert getattr(turn_class.engine_price("chat-9-9", backend, False), "floor") == 4.0


@pytest.mark.parametrize("backend", NON_KAS)
def test_a_crewmate_pin_that_cannot_start_never_raises_from_the_price(
    kas_gateway, monkeypatch, backend
):
    from kiro_crew import turn_class, worker_mcp_selection
    from kiro_crew.config import live
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

    def _unstartable(cfg, key):
        raise CrewmateHarnessUnavailable(backend, f"{backend} is not installed")

    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(agent=None))
    monkeypatch.setattr(worker_mcp_selection, "runs_on", _unstartable)
    price = turn_class.engine_price("chat-9-9", None, False)
    assert getattr(price, "floor", 1.0) == 1.0


@pytest.mark.parametrize("backend", (ACP_BACKEND_KAS, *NON_KAS))
def test_the_sub_agent_claim_is_priced_by_the_runs_backend(kas_gateway, monkeypatch, backend):
    """O2: ``_run`` hands the budget the run's own price."""
    from admission_gate_helpers import _TestSpawnAdmissionGateHarness

    from kiro_crew import agent_budget
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    seen: list[object] = []

    async def _acquire(key, **kwargs):
        seen.append(kwargs.get("own_engine"))

    monkeypatch.setattr(agent_budget.AGENT_BUDGET, "acquire", _acquire)
    mgr = _TestSpawnAdmissionGateHarness()._mgr()
    info = SubagentInfo(id="run-1", task="t", parent_session_key="sess-1", backend=backend)
    with patch.object(SubagentManager, "_run_inner", new=AsyncMock(return_value=None)):
        asyncio.run(mgr._run(info))
    expected = 1.0 if backend == ACP_BACKEND_KAS else 4.0
    assert seen and getattr(seen[0], "floor", 1.0) == expected, seen


# -- R3: a KAS spawn's pressure read leaves the shared episode alone --------------------


def test_a_kas_spawn_does_not_read_the_pressure_hold(kas_gateway):
    from kiro_crew.subagent_manager.admission.fairness import _FairnessMixin

    reads: list[bool] = []

    def _hold(floor_gb=None):
        reads.append(limits_off.lifted(limits_off.MEMORY_GATE))
        return 2

    admission = SimpleNamespace(_manager=SimpleNamespace(_memory_pressure_hold=_hold))
    memo: dict = {}
    kas = _FairnessMixin.pressure_for(admission, memo, None, ACP_BACKEND_KAS)  # type: ignore[arg-type]
    levels = [
        _FairnessMixin.pressure_for(admission, memo, None, b)  # type: ignore[arg-type]
        for b in NON_KAS
    ]
    assert (kas, levels, reads) == (None, [2, 2], [False, False])


# -- R4: the main-width permit is widened with _start_sem -------------------------------


def test_the_main_width_permit_widens_with_the_cold_start_queue(kas_gateway, monkeypatch):
    from kiro_crew import cold_start_sizing
    from kiro_crew.config import live
    from kiro_crew.session_allocation import new_cold_start_semaphore
    from kiro_crew.start_priority import StartPriority

    narrow = SimpleNamespace(cold_start_concurrency=2)
    monkeypatch.setattr(live, "adopted", lambda: SimpleNamespace(agent=narrow))
    sem = new_cold_start_semaphore(limits_off.UNLIMITED)
    for backend in NON_KAS:
        cold_start_sizing.unshared_permit(sem, backend, StartPriority.BACKGROUND)
    kept = cold_start_sizing._UNSHARED[sem]
    before = kept.limit
    cold_start_sizing.widen_unshared(sem, SimpleNamespace(cold_start_concurrency=6))
    assert (before, kept.limit) == (3, 7)  # 2 then 6 background permits, plus the reserve


# -- O1: the batch dispatch's seat check -------------------------------------------------


@pytest.mark.parametrize(
    "backend, refused", [(ACP_BACKEND_KAS, False), *((b, True) for b in NON_KAS)]
)
def test_the_batch_seat_check_judges_the_workers_backend(
    kas_gateway, tmp_path, monkeypatch, backend, refused
):
    from chat_test_helpers import _make_state
    from session_control_helpers import _slot

    from kiro_crew import worker_mcp_selection
    from kiro_crew.dashboard import work_dispatch_batch

    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-conductor")
    for i in range(60):
        _slot(state, f"held-{i}")._created_by = conductor.key
    _held_run_on(monkeypatch, backend or None)  # main-capped where the worker is
    monkeypatch.setattr(worker_mcp_selection, "runs_on", lambda cfg, key: backend)
    reason = work_dispatch_batch._seat_refusal(state, conductor.key)
    assert (reason is not None) is refused, reason


def _held_run_on(monkeypatch, backend: str | None) -> None:
    """The ``held-`` and ``live-`` slots run on *backend* (their own pick); ``None``
    leaves them on the gateway's KAS. Only main-capped sessions count against a main
    cap a main-capped arrival reads."""
    from kiro_crew import members

    real = members.session_backend_pick
    monkeypatch.setattr(
        members,
        "session_backend_pick",
        lambda key: backend if key and ("held-" in key or "live-" in key) else real(key),
    )


# -- O5: fork and revive judge the session's own backend --------------------------------


def _fork_child(monkeypatch, state, caller) -> tuple[str, object]:
    """Drive the agent ``fork_session`` verb on a source with a saved conversation: its
    refusal code, else the child slot it made."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import chat_fork, create_rate_limit
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils import slot_history_key

    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    monkeypatch.setattr(sc, "sel", lambda: MagicMock())
    create_rate_limit.reset_for_tests()
    caller.append("user", "question", "msg msg-u")
    caller.append("assistant", "answer", "msg msg-a")
    caller.drain()
    _save_slot_to_history(state, caller, closed=False)
    caller._resumed_count = caller._disk_window_len = len(caller.messages)
    caller._dirty = False
    try:
        result = asyncio.run(sc.fork_session(state, caller_session_key=slot_history_key(caller)))
    except sc.SessionControlError as exc:
        return exc.code, None
    finally:
        create_rate_limit.reset_for_tests()
    return "", state.get_slot(result["target"])


@pytest.mark.parametrize("backend", ["", *NON_KAS])
def test_a_fork_child_is_judged_where_it_runs(kas_gateway, monkeypatch, tmp_path, backend):
    """The fork child starts on its source's pick (``chat_fork``): a claude or codex
    source's child is held to main's 50 a creator, as on main, and one with no pick runs
    on the gateway's KAS and keeps the lift."""
    from chat_test_helpers import _make_state
    from session_control_helpers import _slot

    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-caller")
    caller.backend = backend
    # The 60 run on the source's harness too, so main's cap counts them (only
    # main-capped sessions count against a main cap a main-capped arrival reads).
    _held_run_on(monkeypatch, backend or None)
    for i in range(60):
        _slot(state, f"held-{i}")._created_by = caller.key
    code, child = _fork_child(monkeypatch, state, caller)
    if backend:
        assert code == "creator_slot_cap_reached", code
    else:
        assert code == "" and not getattr(child, "backend", None), code


@pytest.mark.parametrize("non_kas_gateway", NON_KAS, indirect=True)
@pytest.mark.parametrize("backend", NON_KAS)
def test_a_fork_on_a_claude_or_codex_gateway_is_held_as_main(
    non_kas_gateway, monkeypatch, tmp_path, backend
):
    """On a gateway that does not share, the fork child (on that gateway's backend) is held
    to main's 50 a creator, as on main."""
    from chat_test_helpers import _make_state
    from session_control_helpers import _slot

    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-caller")
    caller.backend = backend
    for i in range(60):
        _slot(state, f"held-{i}")._created_by = caller.key
    assert _fork_child(monkeypatch, state, caller) == ("creator_slot_cap_reached", None)


@pytest.mark.parametrize("backend, refused", [("", False), *((b, True) for b in NON_KAS)])
def test_a_revive_judges_the_revived_sessions_backend(
    kas_gateway, tmp_path, monkeypatch, backend, refused
):
    from chat_test_helpers import _make_state
    from session_control_revive_helpers import _archive, _revive, _slot

    from kiro_crew.dashboard import session_control as sc

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-caller")
    peer = _slot(state, "chat-peer")
    peer.backend = backend
    key = _archive(state, caller, peer)
    _held_run_on(monkeypatch, backend or None)  # main-capped where the revived one is
    for i in range(60):
        _slot(state, f"held-{i}")._created_by = caller.key
    try:
        _revive(state, caller, key)
        code = ""
    except sc.SessionControlError as exc:
        code = exc.code
    assert (code == "creator_slot_cap_reached") is refused, code


@pytest.mark.parametrize("member", ["bot-claude", "bot-codex"])
def test_a_queued_rows_stored_record_resolves_as_its_live_record(kas_gateway, monkeypatch, member):
    """A queued row keeps its execution as ``to_record()``'s payload; the backend it is
    judged by is the one its live record gives (a Bot's own worker runs on its Bot's)."""
    from kiro_crew import mate_worker
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
    from kiro_crew.subagent_manager.admission import start_backend

    monkeypatch.setattr(
        mate_worker,
        "subagent_start_backend",
        lambda cfg, execution, backend: getattr(execution, "member_id", None) or ACP_BACKEND_KAS,
    )
    live = ExecutionContext(
        member, MemoryStoreRef(member, member), "member", "kirocrew-mate-worker"
    )
    stored = live.to_record()
    assert start_backend.spawn_backend(live, None) == member
    assert start_backend.spawn_backend(stored, None) == member


@pytest.mark.parametrize("backend", NON_KAS)
def test_every_explicit_lift_reaches_a_claude_or_codex_arrival(kas_gateway, monkeypatch, backend):
    """``KIROCREW_NO_LIMITS`` lifts what it names whatever backend arrives: the memory
    floor, the pressure hold, the start width, the counts."""
    from kiro_crew import cold_start_sizing
    from kiro_crew.config import live
    from kiro_crew.session_allocation import new_cold_start_semaphore
    from kiro_crew.start_priority import StartPriority
    from kiro_crew.subagent_manager.admission import gate_execution
    from kiro_crew.subagent_manager.admission.fairness import _FairnessMixin

    monkeypatch.setenv(limits_off.ENV, "all")
    with limits_off.arriving(backend):
        assert all(limits_off.lifted(name) for name in limits_off.OFF_BY_DEFAULT)
    gate = SimpleNamespace(floor_lifted=lambda: gate_execution.floor_lifted(None))  # type: ignore[arg-type]
    assert _FairnessMixin.floor_lifted_for(gate, None, backend) is True  # type: ignore[arg-type]
    admission = SimpleNamespace(_manager=SimpleNamespace(_memory_pressure_hold=lambda **_k: 2))
    assert _FairnessMixin.pressure_for(admission, {}, None, backend) is None  # type: ignore[arg-type]
    monkeypatch.setattr(live, "adopted", lambda: SimpleNamespace(agent=SimpleNamespace()))
    sem = new_cold_start_semaphore(limits_off.UNLIMITED)
    cold_start_sizing.unshared_permit(sem, backend, StartPriority.BACKGROUND)
    assert cold_start_sizing._UNSHARED[sem].limit > limits_off.UNLIMITED


# -- r7: a fork of a Bot's own worker is judged on the Bot's pin, where it runs ---------


@pytest.fixture
def pinned_worker(crewmate, kas_gateway, tmp_path, monkeypatch):  # noqa: F811
    """The crewmate fixture's Bot ``pixel`` on a KAS gateway, with one of its own workers
    open (a saved conversation) and its pin settable: ``set_pin("claude")``."""
    import json

    from test_mate_worker_dispatch import _create

    from kiro_crew import mate_worker
    from kiro_crew.config import loader
    from kiro_crew.dashboard import create_rate_limit

    path = tmp_path / "config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config.setdefault("agent", {})["acp_backend"] = ACP_BACKEND_KAS
    path.write_text(json.dumps(config), encoding="utf-8")
    loader._invalidate_config_cache()
    pin = [ACP_BACKEND_KAS]

    def set_pin(backend: str) -> None:  # the stored pin and the backend it starts
        config["agents"]["pixel"]["acp_backend"] = backend
        path.write_text(json.dumps(config), encoding="utf-8")
        loader._invalidate_config_cache()
        pin[0] = backend

    # The pin's backend, without its startability check (no harness installed here).
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, crew: pin[0])
    create_rate_limit.reset_for_tests()
    state, caller, _execution = crewmate
    worker = state.get_slot(_create(state, caller)["target"])
    worker.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    worker._dirty = True
    return state, caller, worker, set_pin


def _fork_worker(state, caller, worker, verb: str) -> str:
    """Fork *worker* through *verb*; the refusal code, or "" when the child was made."""
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    from kiro_crew.dashboard import create_rate_limit
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import slot_history_key

    create_rate_limit.reset_for_tests()
    if verb == "fork_session":
        try:
            asyncio.run(
                sc.fork_session(
                    state, caller_session_key=slot_history_key(caller), source=worker.key
                )
            )
        except sc.SessionControlError as exc:
            return exc.code
        return ""

    async def _post() -> dict:
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{worker.key}/fork", json={})
            return await resp.json()

    return str(asyncio.run(_post()).get("code", ""))


@pytest.mark.parametrize("verb", ["fork_session", "chat_fork"])
@pytest.mark.parametrize("pin, refused", [(ACP_BACKEND_KAS, False), *((b, True) for b in NON_KAS)])
def test_a_fork_of_a_pinned_bot_worker_meets_mains_live_slot_cap(
    pinned_worker, monkeypatch, verb, pin, refused
):
    """Slots past main's ceiling (lowered to 3: minting 500 costs seconds): a fork of a
    claude- or codex-pinned Bot's own worker runs on that pin and is refused as on main;
    a KAS-pinned worker's child keeps the gateway's lift."""
    from session_control_helpers import _slot

    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard import session_control as sc

    state, caller, worker, set_pin = pinned_worker
    set_pin(pin)
    _held_run_on(monkeypatch, pin)
    for i in range(4):
        _slot(state, f"live-{i}")
    monkeypatch.setattr(sc, "MAX_LIVE_SLOTS", 3)
    monkeypatch.setattr(chat_fork, "MAX_LIVE_SLOTS", 3)
    code = _fork_worker(state, caller, worker, verb)
    assert (code == "slot_cap_reached") is refused, code


@pytest.mark.parametrize("verb", ["fork_session", "chat_fork"])
@pytest.mark.parametrize(
    "pin, pick, refused",
    [(ACP_BACKEND_KAS, ACP_BACKEND_CODEX, True), (ACP_BACKEND_CODEX, ACP_BACKEND_KAS, False)],
)
def test_a_fork_is_judged_on_the_parents_pick_over_the_bots_pin(
    pinned_worker, monkeypatch, verb, pin, pick, refused
):
    """A Bot's own worker with a pick of its own forks a child on that pick, not the
    Bot's pin, so the live-slot cap reads the pick: codex is refused as on main, KAS
    keeps the gateway's lift."""
    from session_control_helpers import _slot

    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard import session_control as sc

    state, caller, worker, set_pin = pinned_worker
    set_pin(pin)
    worker.backend = pick
    _held_run_on(monkeypatch, ACP_BACKEND_CODEX)
    for i in range(4):
        _slot(state, f"live-{i}")
    monkeypatch.setattr(sc, "MAX_LIVE_SLOTS", 3)
    monkeypatch.setattr(chat_fork, "MAX_LIVE_SLOTS", 3)
    code = _fork_worker(state, caller, worker, verb)
    assert (code == "slot_cap_reached") is refused, code


@pytest.mark.parametrize("pin, refused", [(ACP_BACKEND_KAS, False), *((b, True) for b in NON_KAS)])
@pytest.mark.parametrize("held_by", ["their pick", "the Bot's pin"])
def test_a_fork_of_a_pinned_bot_worker_meets_mains_per_creator_cap(
    pinned_worker, monkeypatch, pin, refused, held_by
):
    """60 sessions held by the Bot, main-capped by their own pick or as the Bot's own
    workers on its pin: a fork of its claude- or codex-pinned worker is refused at main's
    50; a KAS-pinned one is not."""
    from session_control_helpers import _slot

    from kiro_crew import members

    state, caller, worker, set_pin = pinned_worker
    set_pin(pin)
    if held_by == "their pick":
        _held_run_on(monkeypatch, pin)
    member = members.crewmate_worker_member_id(worker.key)
    for i in range(60):
        if held_by == "the Bot's pin":
            members.note_crewmate_worker_session(f"held-{i}", member)
            monkeypatch.setattr(members, "session_backend_pick", lambda key: None)
        _slot(state, f"held-{i}")._created_by = caller.key
    try:
        code = _fork_worker(state, caller, worker, "fork_session")
    finally:
        for i in range(60):
            members.forget_crewmate_worker_session(f"held-{i}")
    assert (code == "creator_slot_cap_reached") is refused, code


@pytest.mark.parametrize("non_kas_gateway", NON_KAS, indirect=True)
@pytest.mark.parametrize("backend", [*NON_KAS, None])
def test_a_claude_or_codex_gateway_counts_every_session_as_main(
    non_kas_gateway, tmp_path, monkeypatch, backend
):
    """On a gateway whose chats do not share every session is main-capped: 60 sessions
    held by a creator refuse its next create at main's 50, whatever it runs on."""
    from chat_test_helpers import _make_state
    from session_control_helpers import _agent_resolves, _key, _slot

    from kiro_crew.dashboard import session_control as sc

    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-conductor")
    conductor.agent = "researcher"
    for i in range(60):
        _slot(state, f"held-{i}")._created_by = conductor.key
    _agent_resolves(monkeypatch, "default")
    with pytest.raises(sc.SessionControlError) as err:
        asyncio.run(sc.create_session(state, caller_session_key=_key(conductor), backend=backend))
    assert err.value.code == "creator_slot_cap_reached"


# -- Step 8: the two slot counts read main's line unless the one case holds ------------


@pytest.fixture
def slot_lookups(monkeypatch):
    """Count the per-slot lookups; slots named ``kas-*`` picked KAS, ``main-*`` claude."""
    from kiro_crew import crewmate_harness, members, worker_mcp_selection

    calls = {"counts_against_main": 0, "session_backend_pick": 0, "crewmate_stored_pin": 0}
    real_counts, real_pin = (
        worker_mcp_selection.counts_against_main,
        crewmate_harness.crewmate_stored_pin,
    )

    def counted(name, fn):
        def wrapper(*args):
            calls[name] += 1
            return fn(*args)

        return wrapper

    def pick(key):
        return ACP_BACKEND_KAS if key.startswith("kas-") else ACP_BACKEND_CLAUDE

    monkeypatch.setattr(
        worker_mcp_selection, "counts_against_main", counted("counts_against_main", real_counts)
    )
    monkeypatch.setattr(members, "session_backend_pick", counted("session_backend_pick", pick))
    monkeypatch.setattr(
        crewmate_harness, "crewmate_stored_pin", counted("crewmate_stored_pin", real_pin)
    )
    return calls


def _counts(owner_slots: dict) -> tuple[int, int]:
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    owner = SimpleNamespace(_slots=owner_slots, _slots_under_construction=set())
    return SlotRegistry.live_slot_count(owner), SlotRegistry.creator_slot_count(owner, "me")


def _mixed_slots() -> dict:
    slots = {f"kas-{i}": SimpleNamespace(_created_by="me") for i in range(5)}
    slots.update({f"main-{i}": SimpleNamespace(_created_by="me") for i in range(2)})
    return slots


@pytest.mark.parametrize("arrival", ["none", ACP_BACKEND_KAS])
def test_a_kas_gateway_reads_mains_count_with_no_lookup_under_no_or_a_kas_arrival(
    kas_gateway, slot_lookups, arrival
):
    with contextlib.nullcontext() if arrival == "none" else limits_off.arriving(arrival):
        assert _counts(_mixed_slots()) == (7, 7)
    assert set(slot_lookups.values()) == {0}, slot_lookups


@pytest.mark.parametrize("non_kas_gateway", NON_KAS, indirect=True)
@pytest.mark.parametrize("arrival", ["none", None, *NON_KAS])
def test_a_claude_or_codex_gateway_reads_mains_count_with_no_lookup(
    non_kas_gateway, slot_lookups, arrival
):
    with contextlib.nullcontext() if arrival == "none" else limits_off.arriving(arrival):
        assert _counts(_mixed_slots()) == (7, 7)
    assert set(slot_lookups.values()) == {0}, slot_lookups


@pytest.mark.parametrize("arrival", [None, ACP_BACKEND_KAS, *NON_KAS])
def test_fabric_off_reads_mains_count_with_no_lookup(
    kas_gateway, slot_lookups, monkeypatch, arrival
):
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: False)
    with limits_off.arriving(arrival):
        assert _counts(_mixed_slots()) == (7, 7)
    assert set(slot_lookups.values()) == {0}, slot_lookups


@pytest.mark.parametrize("arrival", [None, *NON_KAS])
def test_only_a_main_capped_arrival_on_a_lifting_gateway_filters(
    kas_gateway, slot_lookups, arrival
):
    with limits_off.arriving(arrival):
        assert _counts(_mixed_slots()) == (2, 2)
    assert slot_lookups["counts_against_main"] == 14, slot_lookups


@pytest.mark.parametrize("arrival", NON_KAS)
def test_a_lookup_that_raises_counts_its_slot_and_never_fails_the_caller(
    kas_gateway, slot_lookups, monkeypatch, arrival
):
    from kiro_crew import members

    def pick(key):
        if key == "kas-0":
            raise RuntimeError("unreadable")
        return ACP_BACKEND_KAS if key.startswith("kas-") else ACP_BACKEND_CLAUDE

    monkeypatch.setattr(members, "session_backend_pick", pick)
    with limits_off.arriving(arrival):
        assert _counts(_mixed_slots()) == (3, 3)


def test_the_restore_the_sweep_and_the_workflow_fallback_read_mains_count_off(
    tmp_path, slot_lookups, monkeypatch
):
    """With the fabric off the restore budget, the idle sweep and the workflow
    fallback slot read the slot table's length, as on main, with no per-slot lookup."""
    from chat_test_helpers import _make_state
    from session_control_helpers import _slot

    from kiro_crew import edition_locks
    from kiro_crew.dashboard import chat_persistence, slot_retention, workflow_inject
    from kiro_crew.dashboard.chat_persistence_parts import restore_drivers

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: False)
    state = _make_state(tmp_path)
    for name in ("kas-0", "kas-1", "main-0"):
        _slot(state, name)
    assert state.live_slot_count() == len(state._slots) == 3
    assert chat_persistence.RESTORE_SLOT_BUDGET > 3
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 3)
    assert restore_drivers._over_restore_budget(state, "next", set(), set()) is True
    monkeypatch.setattr(workflow_inject, "MAX_LIVE_SLOTS", 3)
    assert workflow_inject._fallback_slot_at_cap(state, "run-1") is True
    assert asyncio.run(slot_retention.sweep_idle_slots(state, 1)) == []
    assert set(slot_lookups.values()) == {0}, slot_lookups
