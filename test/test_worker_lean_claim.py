"""Whether a claim is lean for the agent budget.

The claim carries what its record says (``worker_mcp_selection.record_price``:
a dispatched worker's record with an empty selection and no grant, read through the
function the KAS start mounts from, on KAS). Whether the engine shares chats now
(``engine_shares_now``: chat sharing on, and the start path's own readiness answer,
``chat_runtime_sharing.last_kas_ready``) is read by the budget each time it weighs
the claim. Nothing on the claim path probes the engine.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from kiro_crew import execution_context, turn_class
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.acp import chat_runtime_sharing as crs
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config import live
from kiro_crew.config.section_builders import _build_mcp_gateway_config
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _a_linux_memory_reading(_floor_monkeypatch):
    """These pins size the agent budget by its free-memory reading, which a Mac never
    takes (``agent_budget`` module doc: there the width is the machine's), so they read as
    Linux does on every host; a pin of the Mac's own width sets ``IS_MACOS`` itself."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_MACOS", False)


KEY = "dashboard:chat-7-1"
WORKER = "kirocrew-worker"


def _claim_price(key: str, backend: str | None = None) -> str:
    """The price the budget grants *key*'s claim at now, as ``_budget_claim`` asks it:
    the record's, or an engine when ``own_scope`` keeps the claim apart at grant."""
    from kiro_crew.agent_budget import _engine

    priority, _share, price = asyncio.run(turn_class.classify_claim(key, backend))
    own = turn_class.engine_price(key, backend, price == sel.PRICE_OWN_ENGINE, price)
    return sel.PRICE_OWN_ENGINE if priority is None and _engine(own) else price


def _record(selection=(), granted=(), template=WORKER) -> ExecutionContext:
    return ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        template,
        mcp_selection=selection,
        mcp_granted=granted,
    )


@pytest.fixture
def world(monkeypatch):
    """A record in memory, KAS with sharing on, and a start that found a sharing engine."""
    state = SimpleNamespace(record=_record(), backend=ACP_BACKEND_KAS, sharing=True, raises=False)

    def read(key, **_kw):
        if state.raises:
            raise RuntimeError("unreadable record")
        return state.record

    monkeypatch.setattr(execution_context, "read_session_execution", read)
    gateway = _build_mcp_gateway_config({})

    def snapshot():
        agent = SimpleNamespace(acp_backend=state.backend, sandbox="auto", harness_sandbox={})
        return SimpleNamespace(agent=agent, mcp_gateway=gateway)

    monkeypatch.setattr(live, "snapshot", snapshot)
    monkeypatch.setattr(crs, "chat_runtime_sharing_enabled", lambda cfg: state.sharing)
    monkeypatch.setattr(crs, "chat_runtime_sharing_harness_enabled", lambda cfg, b: state.sharing)
    # The set is host-derived (no ``work_dir`` on macOS): pinned to the one engine
    # every chat shares, so the answers below hold on any test host.
    monkeypatch.setattr(crs, "KAS_PER_SESSION_FIELDS", crs.KAS_PER_SESSION_FIELDS | {"work_dir"})
    crs.note_kas_ready("", True)
    return state


def test_a_dispatched_worker_with_crews_minimum_is_lean(world):
    assert sel.record_price(KEY) == sel.PRICE_LEAN
    assert sel.engine_shares_now() is True


@pytest.mark.parametrize(
    "change",
    [
        "no selection",
        "named",
        "granted",
        "unreadable",
        "other template",
        "claude",
        "incognito",
    ],
)
def test_anything_else_is_not_lean(world, change):
    if change == "no selection":
        world.record = _record(selection=None)  # every server
    elif change == "named":
        world.record = _record(selection=("time",))
    elif change == "granted":
        world.record = _record(granted=("puppeteer",))
    elif change == "unreadable":
        world.raises = True
    elif change == "other template":
        world.record = _record(template="kirocrew")
    elif change == "claude":
        world.backend = "claude"
    elif change == "incognito":
        world.record = _record().with_mode("incognito")
    assert sel.record_price(KEY) != sel.PRICE_LEAN


def test_sharing_off_means_the_engine_does_not_share(world):
    world.sharing = False
    assert sel.engine_shares_now() is False


def test_a_dropped_grant_reads_lean_again(world):
    """The record read at each claim is the weight's one source (no memo)."""
    world.record = _record(granted=("puppeteer",))
    assert sel.record_price(KEY) != sel.PRICE_LEAN
    world.record = _record()
    assert sel.record_price(KEY) == sel.PRICE_LEAN


def test_the_price_reads_the_selection_the_kas_start_mounts_from(world, monkeypatch):
    from kiro_crew.acp.harness import kas

    assert "worker_mcp_selection.session_scope" in inspect.getsource(kas)
    assert "selection_of(execution)" in inspect.getsource(sel.session_scope)
    assert "selection_of(execution)" in inspect.getsource(sel.record_price)
    monkeypatch.setattr(sel, "selection_of", lambda execution: ("time",))
    assert sel.record_price(KEY) != sel.PRICE_LEAN


def test_the_start_paths_readiness_decides(world):
    crs._LAST_KAS_READY.clear()
    assert sel.engine_shares_now() is False  # no KAS start yet in this process
    crs.note_kas_ready("", True)
    assert sel.engine_shares_now() is True
    crs.note_kas_ready("", False)  # a later start found an engine that queues chats
    assert sel.engine_shares_now() is False
    crs.note_kas_ready("bot-pin", True)  # a Bot's pin says nothing for the default
    assert sel.engine_shares_now() is False


@pytest.mark.asyncio
async def test_a_claim_queued_before_readiness_is_granted_lean_once_it_stands(world):
    """The record half rides the claim; readiness is read when it is weighed."""
    from kiro_crew.agent_budget import LEAN_WEIGHT, AgentBudget

    crs._LAST_KAS_READY.clear()  # a fresh gateway: no KAS start has recorded yet
    assert sel.record_price(KEY) == sel.PRICE_LEAN
    budget = AgentBudget(
        read_free=lambda: 100_000,
        read_machine=lambda: 4,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: True,
    )
    for n in range(4):  # the first wave, before readiness: whole slots
        await budget.acquire(f"w{n}", lean=True)
    assert budget.in_use == 4 and budget.lean_held == 0
    late = asyncio.ensure_future(budget.acquire(KEY, lean=True))
    await asyncio.sleep(0)
    assert not late.done()
    crs.note_kas_ready("", True)  # the first KAS start records a sharing engine
    budget.release("w0")  # a whole slot ends; the line is weighed again
    await finished(late, "the queued lean claim")
    # Granted at the lean weight, beside three whole slots that keep their weight.
    assert budget.lean_held == 1 and budget.in_use == 3 + LEAN_WEIGHT


def test_the_start_path_records_the_readiness_it_computes():
    from kiro_crew.providers import chat_share

    source = inspect.getsource(chat_share.resolve_chat_share)
    assert "note_kas_ready(pin, kas_ready)" in source


def test_a_claim_never_probes_the_engine(world, monkeypatch):
    def probe(*_a, **_k):
        raise AssertionError("the claim probed the engine")

    monkeypatch.setattr(crs, "kas_chat_sharing_ready", probe)
    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (None, "c1"))
    turn_class.forget()
    assert asyncio.run(turn_class.classify_claim(KEY)) == (None, "c1", sel.PRICE_LEAN)  # the hop
    turn_class._CACHE[KEY] = (turn_class.time.monotonic(), (None, "c1"))
    assert asyncio.run(turn_class.classify_claim(KEY)) == (None, "c1", sel.PRICE_LEAN)  # cached


def _count_hops(monkeypatch) -> list[object]:
    hops: list[object] = []
    real = turn_class.asyncio.to_thread

    async def counted(fn, *args, **kw):
        hops.append(fn)
        return await real(fn, *args, **kw)

    monkeypatch.setattr(turn_class.asyncio, "to_thread", counted)
    return hops


def test_a_cached_class_reads_the_durable_record_in_one_hop(monkeypatch):
    """A persistent worker has no in-memory carrier; the cached arm reads the
    record from its one source, in one hop, like the cold arm."""
    execution_context.bind_session_execution(KEY, _record())
    assert execution_context.read_live_session_execution(KEY) is None
    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (None, "c1"))
    crs.note_kas_ready("", True)  # a start found a sharing engine
    hops = _count_hops(monkeypatch)
    turn_class.forget()
    cold = asyncio.run(turn_class.classify_claim(KEY, ACP_BACKEND_KAS))
    turn_class._CACHE[KEY] = (turn_class.time.monotonic(), (None, "c1"))
    cached = asyncio.run(turn_class.classify_claim(KEY, ACP_BACKEND_KAS))
    assert cold == cached == (None, "c1", sel.PRICE_LEAN)
    assert len(hops) == 2  # one a claim


@pytest.mark.parametrize("case", ["conductor", "not kas"])
def test_what_rules_lean_out_takes_no_hop(monkeypatch, case):
    hops = _count_hops(monkeypatch)
    turn_class._CACHE[KEY] = (
        turn_class.time.monotonic(),
        (1, KEY) if case == "conductor" else (None, "c1"),
    )
    backend = ACP_BACKEND_KAS if case == "conductor" else "claude"
    answer = asyncio.run(turn_class.classify_claim(KEY, backend))
    assert answer[2] == "" and hops == []


def test_the_budget_claim_passes_lean_and_a_conductor_is_never_lean(monkeypatch):
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims
    from kiro_crew.start_priority import StartPriority

    seen = []

    async def acquire(key, **kw):
        seen.append(kw["lean"])

    monkeypatch.setattr(AGENT_BUDGET, "acquire", acquire)
    monkeypatch.setattr(AGENT_BUDGET, "release", lambda key: None)
    answers = iter([(None, "c1", sel.PRICE_LEAN), (1, KEY, sel.PRICE_LEAN)])

    async def classify_claim(key, backend_override=None):
        return next(answers)

    monkeypatch.setattr(turn_class, "classify_claim", classify_claim)

    async def run():
        for _ in range(2):
            async with claims._budget_claim(KEY, StartPriority.BACKGROUND, "kas"):
                pass

    asyncio.run(run())
    assert seen == [True, False]


def _ledger(monkeypatch, bound: dict[str, str]) -> None:
    """The ledger reads the class makes: no conductor; a binding for the keys named."""
    from kiro_crew import work_ledger

    monkeypatch.setattr(work_ledger, "read_conductor", lambda slot, **_k: None)
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda slot, **_k: (bound[slot], "it_00000001") if slot in bound else None,
    )


@pytest.mark.parametrize(
    "key, lean",
    [
        ("dashboard:chat-7-1", True),  # a dispatched worker, bound to an item
        ("wf-worker:run1:abc", False),  # a workflow step with its launcher's record
        ("taskrunner:task-1:step-2", False),  # a task step carrying the worker's record
        ("dashboard:chat-8-1", False),  # a worker-template session with no item
    ],
)
def test_lean_only_for_a_dashboard_chat_bound_to_an_item(monkeypatch, key, lean):
    """A dispatched worker bound to an item claims lean; a workflow step, a task step
    and a worker-template session with no item do not."""
    execution_context.bind_session_execution(key, _record())
    _ledger(monkeypatch, {"chat-7-1": "chat-1-1"})
    crs.note_kas_ready("", True)
    turn_class.forget()
    price = _claim_price(key, ACP_BACKEND_KAS)
    assert (price == sel.PRICE_LEAN) is lean


@pytest.mark.parametrize(
    "key",
    [
        "wf-worker:run1:abc",
        "wf-pool:run1:0",
        "wf-author:run1",
        "taskrunner:task-1",
        "subagent:0123abcd",
        "dashboard:chat-7-1:thread:9",
        "cron:job-1",
        "slack:C1:123.4",
        "something-else",
    ],
)
def test_any_other_key_form_is_never_lean_and_reads_no_record(monkeypatch, key):
    """A derived key never reaches its starter's binding or record."""

    def record(*_a, **_k):
        raise AssertionError("a record read for a key that cannot be lean")

    monkeypatch.setattr(sel, "record_price", record)
    _ledger(monkeypatch, {"chat-7-1": "chat-1-1"})
    crs.note_kas_ready("", True)  # a start found a sharing engine
    turn_class.forget()
    assert asyncio.run(turn_class.classify_claim(key, ACP_BACKEND_KAS))[2] == ""
    turn_class._CACHE[key] = (turn_class.time.monotonic(), (None, None))
    hops = _count_hops(monkeypatch)
    assert asyncio.run(turn_class.classify_claim(key, ACP_BACKEND_KAS))[2] == ""
    assert hops == []


def test_a_claim_before_the_bind_does_not_keep_the_worker_whole_slot(monkeypatch):
    """The dispatch's own order: create, a claim, bind, then a claim inside 30 s."""
    execution_context.bind_session_execution(KEY, _record())  # create
    bound: dict[str, str] = {}
    _ledger(monkeypatch, bound)
    crs.note_kas_ready("", True)
    turn_class.forget()
    hops = _count_hops(monkeypatch)
    first = asyncio.run(turn_class.classify_claim(KEY, ACP_BACKEND_KAS))  # eager start
    assert first == (None, None, "")
    bound["chat-7-1"] = "chat-1-1"  # bind
    second = asyncio.run(turn_class.classify_claim(KEY, ACP_BACKEND_KAS))  # the seed turn
    assert second == (None, "chat-1-1", sel.PRICE_LEAN)
    assert len(hops) == 2  # one a claim
    # The kept entry was refreshed: the fair share reads the binding too.
    assert turn_class._CACHE[KEY][1] == (None, "chat-1-1")


# -- the price and the lift follow where the session really runs --------------------
#
# The placement's own answer (``chat_runtime_sharing.chat_sharing_ineligible_reason``)
# decides: a session it keeps on an engine of its own weighs what such an engine costs,
# a gateway it refuses for a structural reason keeps the count lifts with the memory
# guards on, and the operator's switch off is main's limits.

MEMORY_GUARDS = ("host_memory", "memory_gate")


def _budget(**kw):
    from kiro_crew.agent_budget import AgentBudget

    args = dict(
        read_free=lambda: 100_000,
        read_machine=lambda: 2032,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=sel.engine_shares_now,
    )
    args.update(kw)
    return AgentBudget(**args)


def _held_weight(price: str) -> float:
    """What one claim of *price* weighs on a budget with a free reading behind it."""
    budget = _budget()
    lean, own = price == sel.PRICE_LEAN, price == sel.PRICE_OWN_ENGINE
    asyncio.run(budget.acquire(KEY, lean=lean, own_engine=own))
    return budget.in_use


@pytest.fixture
def kas_gateway(world, monkeypatch):
    from kiro_crew import limits_off

    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    return world


def _creator_refused(held: int) -> bool:
    from kiro_crew.dashboard.state_parts import slot_directory

    state = SimpleNamespace(creator_slot_count=lambda _key: held)
    return slot_directory.creator_slot_cap_refusal(state, "chat-1-1") is not None


def test_own_engine_claims_on_32_gb_stay_under_free_memory():
    """300 own-engine claims on a 32 GB machine whose free reading falls by an engine's
    real cost (about 340 MB) for each one granted: what is granted never exceeds free
    memory less the reserve, the rest wait, none is refused, all are served in turn."""
    from kiro_crew.agent_budget import RESERVE_MB, free_slots_for, machine_slots

    engine_mb, free_mb = 340, 28 * 1024
    granted: list[int] = []

    def read_free() -> int:
        return free_slots_for((free_mb - engine_mb * len(budget._held)) / 1024)

    budget = _budget(read_free=read_free, read_machine=lambda: machine_slots(32 * 1024))

    async def run():
        keys = [f"dashboard:chat-{n}-1" for n in range(300)]
        tasks = [asyncio.ensure_future(budget.acquire(k, own_engine=True)) for k in keys]
        await asyncio.sleep(0)
        done: set[str] = set()
        while len(done) < len(keys):
            granted.append(len(budget._held))
            assert engine_mb * len(budget._held) <= free_mb - RESERVE_MB
            assert len(budget._held) > 0  # always someone running: queued, not stuck
            key = next(k for k in keys if k in budget._held and k not in done)
            done.add(key)
            budget.release(key)
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)  # every claim was served; none raised

    asyncio.run(run())
    assert max(granted) < 300  # the rest waited


def test_registry_mode_refuses_nothing_keeps_the_guards_and_prices_engines(
    kas_gateway, monkeypatch, tmp_path
):
    """Under ``agent.mcp_registry_mode`` every KAS session keeps an engine of its own."""
    from kiro_crew import kas_registry_loopback, limits_off
    from kiro_crew import work_ledger as wl

    monkeypatch.setattr(kas_registry_loopback, "host_is_registry_governed", lambda: True)
    assert all(limits_off.lifted(n) for n in limits_off.COUNT_LIFTS)
    assert not any(limits_off.lifted(n) for n in MEMORY_GUARDS)
    assert not limits_off.lifted(limits_off.PARENT_PLACES)
    assert not _creator_refused(256)  # the 257th worker create
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    wl.ensure_conductor("chat-1-1", goal="g")
    for index in range(257):  # the 257th open item
        wl.apply_conductor_action(
            "chat-1-1", "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )
    assert sel.record_price(KEY) == sel.PRICE_OWN_ENGINE
    assert _held_weight(sel.record_price(KEY)) == 3.0


def test_an_engine_that_queues_chats_keeps_counts_lifted_and_guards_on(kas_gateway):
    from kiro_crew import limits_off

    crs._LAST_KAS_READY.clear()  # no start yet: every lift stands, as before
    assert limits_off.lifted(limits_off.HOST_MEMORY)
    crs.note_kas_ready("", False)
    assert all(limits_off.lifted(n) for n in limits_off.COUNT_LIFTS)
    assert not any(limits_off.lifted(n) for n in MEMORY_GUARDS)


@pytest.mark.parametrize("key", [KEY, "wf-pool:run1:0"])
def test_a_claim_on_an_engine_below_the_sharing_floor_pays_an_engine(kas_gateway, monkeypatch, key):
    """The counts stay lifted there, so the budget is the one bound: a bound worker
    and a workflow step each hold an engine of their own and weigh one."""
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT

    bound = (None, "chat-1-1") if key == KEY else (None, None)
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: bound)
    crs.note_kas_ready("", False)
    try:
        turn_class.forget()
        price = _claim_price(key)
        assert price == sel.PRICE_OWN_ENGINE
        assert _held_weight(price) == OWN_ENGINE_WEIGHT
    finally:
        crs.note_kas_ready("", True)
        turn_class.forget()


@pytest.mark.parametrize("key", [KEY, "wf-pool:run1:0"])
def test_a_claim_before_any_kas_start_pays_an_engine(kas_gateway, monkeypatch, key):
    """No start has read the engine yet (a fresh gateway): an engine below the floor
    must not be weighed one slot by a burst of claims at start, so unknown prices
    an engine until the first start records whether it shares."""
    bound = (None, "chat-1-1") if key == KEY else (None, None)
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: bound)
    crs._LAST_KAS_READY.clear()
    turn_class.forget()
    try:
        assert _claim_price(key) == sel.PRICE_OWN_ENGINE
        crs.note_kas_ready("", True)  # the first start found a sharing engine
        turn_class.forget()
        assert _claim_price(key) != sel.PRICE_OWN_ENGINE
    finally:
        crs.note_kas_ready("", True)
        turn_class.forget()


def test_a_bots_unbound_worker_on_a_pin_that_does_not_share_pays_an_engine(
    kas_gateway, monkeypatch
):
    """The default engine shares, the Bot's own pin does not: its start keeps an
    engine of its own (``providers.chat_share`` asks that pin), so its claim does too."""
    from kiro_crew import crewmate_harness
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT

    bot = "dashboard:chat-9-1"
    kas_gateway.record = ExecutionContext(
        "bot-a", MemoryStoreRef("bot-a", "bot-a"), "member", "kirocrew-mate-worker"
    )
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, None))
    monkeypatch.setattr(
        crewmate_harness, "route_pin", lambda cfg, k, o: "bot-pin" if k == bot else ""
    )
    crs.note_kas_ready("", True)
    crs.note_kas_ready("bot-pin", False)
    turn_class.forget()
    try:
        price = _claim_price(bot)
        assert price == sel.PRICE_OWN_ENGINE
        assert _held_weight(price) == OWN_ENGINE_WEIGHT
        turn_class.forget()
        assert _claim_price("dashboard:chat-9-2") == ""  # no pin
    finally:
        turn_class.forget()


def test_a_conductors_claim_below_the_sharing_floor_keeps_one_slot(kas_gateway, monkeypatch):
    from kiro_crew.agent_budget import PRIORITY_CONDUCTOR

    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (PRIORITY_CONDUCTOR, KEY))
    crs.note_kas_ready("", False)
    try:
        turn_class.forget()
        assert _claim_price(KEY) == ""
    finally:
        crs.note_kas_ready("", True)
        turn_class.forget()


def test_the_operators_switch_off_is_mains_limits(kas_gateway):
    """Sharing switched off: main's counts and guards, one slot a claim (a pin)."""
    from kiro_crew import limits_off

    kas_gateway.sharing = False
    names = (*limits_off.OFF_BY_DEFAULT, *limits_off.START_OFF_BY_DEFAULT)
    assert not any(limits_off.lifted(n) for n in names)
    assert _creator_refused(256)
    assert sel.record_price(KEY) == ""
    assert _held_weight("") == 1.0


def test_a_session_in_a_session_environment_weighs_an_engine(world, monkeypatch):
    from kiro_crew import session_environment
    from kiro_crew.coder import session_launch

    monkeypatch.setattr(session_environment, "session_environments_enabled", lambda: True)
    monkeypatch.setattr(session_launch.SessionEnvironmentChoices, "get", lambda self, key: "p1")
    assert sel.record_price(KEY) == sel.PRICE_OWN_ENGINE
    assert _held_weight(sel.record_price(KEY)) == 3.0


def _bot_record() -> ExecutionContext:
    return ExecutionContext(
        "bot-a", MemoryStoreRef("bot-a", "bot-a"), "member", WORKER, mcp_selection=()
    )


def test_a_session_the_placement_keeps_apart_weighs_an_engine(world):
    """Non-persistent memory."""
    world.record = _record().with_mode("incognito")
    assert sel.record_price(KEY) == sel.PRICE_OWN_ENGINE


def _mate_worker_record() -> ExecutionContext:
    return ExecutionContext(
        "bot-a", MemoryStoreRef("bot-a", "bot-a"), "member", "kirocrew-mate-worker"
    )


@pytest.mark.parametrize("pin", ["", "bot-pin"])
def test_a_bots_own_worker_on_an_engine_that_does_not_share_weighs_an_engine(
    world, monkeypatch, pin
):
    """The placement asks the readiness of the pin the worker routes by; the price asks
    the same, at grant, so an engine of its own is never priced as one slot. The record
    carries no readiness of its own; it reads the price of a record that keeps every
    server (no selection)."""
    from kiro_crew import crewmate_harness

    monkeypatch.setattr(crewmate_harness, "route_pin", lambda cfg, key, override: pin)
    world.record = _mate_worker_record()
    crs.note_kas_ready("", True)
    crs.note_kas_ready(pin, False)
    assert sel.record_price(KEY) == sel.PRICE_EVERY_SERVER
    assert _claim_price(KEY) == sel.PRICE_OWN_ENGINE
    crs.note_kas_ready(pin, True)
    assert _claim_price(KEY) == ""


def test_a_bots_worker_the_placement_shares_is_priced_lean(world):
    """The placement reads the Bot's scope (``member_scope_of``) and shares its
    engine, so the price check asks the same and does not charge an engine."""
    world.record = _bot_record()
    assert sel.record_price(KEY) == sel.PRICE_LEAN
    assert sel.record_price(KEY) == sel.PRICE_LEAN


def test_a_session_pinned_to_another_harness_weighs_one_slot(world):
    """Not KAS: no own-engine figure for it, so the whole slot it weighed before."""
    assert sel.record_price(KEY, "claude") == ""
    assert _held_weight("") == 1.0


@pytest.mark.parametrize(
    "reason, price",
    [
        ("origin_not_dashboard", sel.PRICE_OWN_ENGINE),
        ("mcp_registry_governed", sel.PRICE_OWN_ENGINE),
        ("sharing_disabled", ""),
        ("harness_switched_off", ""),
    ],
)
def test_the_price_is_the_placements_answer(world, monkeypatch, reason, price):
    from kiro_crew.agent_sdk import chat_runtime_sharing as facade

    assert sel.record_price(KEY) == sel.PRICE_LEAN
    monkeypatch.setattr(crs, "chat_sharing_ineligible_reason", lambda **_kw: reason)
    assert facade.chat_sharing_ineligible_reason is crs.chat_sharing_ineligible_reason
    assert sel.record_price(KEY) == price


def test_a_scope_of_one_under_isolation_weighs_an_engine(world, monkeypatch):
    """People isolated and no confirmed person: the placement's principal is the
    session's own key, so it shares with nobody. Stubbed as the placement's answer."""
    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (None, "c1"))
    turn_class.forget()
    assert _claim_price(KEY) == sel.PRICE_LEAN
    monkeypatch.setattr(crs, "share_principal_of", lambda key: key)
    turn_class.forget()
    assert _claim_price(KEY) == sel.PRICE_OWN_ENGINE


def test_the_budget_claim_passes_the_own_engine_price(monkeypatch):
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims
    from kiro_crew.start_priority import StartPriority

    seen = []

    async def acquire(key, **kw):
        seen.append((kw["lean"], kw["own_engine"]))

    async def classify_claim(key, backend_override=None):
        return None, "c1", sel.PRICE_OWN_ENGINE

    monkeypatch.setattr(AGENT_BUDGET, "acquire", acquire)
    monkeypatch.setattr(AGENT_BUDGET, "release", lambda key: None)
    monkeypatch.setattr(turn_class, "classify_claim", classify_claim)

    async def run():
        async with claims._budget_claim(KEY, StartPriority.BACKGROUND, "kas"):
            pass

    asyncio.run(run())
    assert seen == [(False, True)]


def test_a_person_never_pays_the_own_engine_price():
    from kiro_crew.agent_budget import PRIORITY_PERSON

    budget = _budget()
    asyncio.run(budget.acquire(KEY, priority=PRIORITY_PERSON, own_engine=True))
    assert budget.in_use == 1.0


def test_a_mac_engine_keyed_by_folder_takes_no_lean_price(world, monkeypatch):
    """On macOS the engine is keyed by work folder, so workers in N folders run N
    engines: no lean price even where a free reading stands behind the limit."""
    assert sel.engine_shares_now() is True
    mac_fields = crs.KAS_PER_SESSION_FIELDS - {"work_dir"}
    monkeypatch.setattr(crs, "KAS_PER_SESSION_FIELDS", mac_fields)
    assert sel.engine_shares_now() is False
    assert _held_weight(sel.record_price(KEY)) == 1.0


def test_the_default_gateway_keeps_the_lift_the_price_and_the_width(kas_gateway, monkeypatch):
    """One conductor's 1000 default workers on a single-user KAS gateway: unchanged."""
    from kiro_crew import limits_off, platform_compat
    from kiro_crew.agent_budget import LEAN_WEIGHT

    assert all(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)
    assert limits_off.lifted(limits_off.START_PLACES)
    assert limits_off.shares_processes() is True
    budget = _budget(memory_lifted=lambda: True)

    async def dispatch():
        for n in range(1000):
            key = f"dashboard:chat-{n}-1"
            price = sel.record_price(key)
            await budget.acquire(key, lean=price == sel.PRICE_LEAN)

    # The Linux branch (a free reading while lifted), on any test host.
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    asyncio.run(dispatch())
    assert budget.lean_held == 1000 and budget.in_use == 1000 * LEAN_WEIGHT
    assert budget.limit() == 2032  # the width: the machine, as before


# -- any claim the placement keeps apart, not only a dispatched worker -------


@pytest.fixture
def isolated(world, monkeypatch):
    """People kept apart and no confirmed person: every key is its own share principal."""
    monkeypatch.setattr(crs, "isolates_people", lambda: True)
    monkeypatch.setattr(crs, "_principal_reader", None)
    return world


def test_thirteen_isolated_workflows_stay_under_free_memory(isolated):
    """13 workflows of 16 steps start inside one 30 s window on an isolated 32 GB gateway;
    each step engine takes about 340 MB of the free reading. What is granted never passes
    free memory less the reserve, the rest wait, and every step is served."""
    from kiro_crew.agent_budget import PRIORITY_CHILD, RESERVE_MB, free_slots_for, machine_slots
    from kiro_crew.workflows.runner import workflow_run_key

    engine_mb, free_mb = 340, 28 * 1024
    steps = [f"wf-pool:run{r}:{w}" for r in range(13) for w in range(16)]

    def running() -> int:
        return sum(1 for key in steps if key in budget._held)

    def read_free() -> int:
        return free_slots_for((free_mb - engine_mb * running()) / 1024)

    budget = _budget(read_free=read_free, read_machine=lambda: machine_slots(32 * 1024))

    async def run():
        for r in range(13):
            await budget.acquire(workflow_run_key(f"run{r}"))  # each run's own slot
        for key in steps:
            budget.note_parent(key, workflow_run_key(key.split(":")[1]))
        claims = [
            asyncio.ensure_future(
                budget.acquire(key, priority=PRIORITY_CHILD, own_engine=turn_class.own_scope(key))
            )
            for key in steps
        ]
        await asyncio.sleep(0)
        peak, done = 0, set()
        while len(done) < len(steps):
            peak = max(peak, running())
            assert engine_mb * running() <= free_mb - RESERVE_MB
            key = next(k for k in steps if k in budget._held and k not in done)
            done.add(key)
            budget.release(key)
            await asyncio.sleep(0)
        await asyncio.gather(*claims)  # every step was served; none raised
        assert peak < len(steps)  # the rest waited

    asyncio.run(run())


def test_a_step_on_a_pooled_gateway_pays_what_it_paid(world):
    """People pooled (one person): a step shares and keeps one slot."""
    assert turn_class.own_scope("wf-pool:run1:0") is False
    turn_class.forget()
    assert _claim_price("wf-pool:run1:0") == ""


@pytest.mark.parametrize("key", ["wf-pool:run1:0", "cron:job-1", "dashboard:chat-9-1"])
def test_any_claim_the_placement_keeps_apart_pays_an_engine(isolated, monkeypatch, key):
    """A workflow step, a cron run, and an unbound chat turn with no confirmed person."""
    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (None, None))
    turn_class.forget()
    assert _claim_price(key) == sel.PRICE_OWN_ENGINE


def test_a_conductors_own_claim_keeps_one_slot(isolated, monkeypatch):
    from kiro_crew.agent_budget import PRIORITY_CONDUCTOR

    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (PRIORITY_CONDUCTOR, KEY))
    turn_class.forget()
    assert _claim_price(KEY) == ""


def test_a_scope_of_one_on_a_claude_gateway_pays_one_slot(isolated, monkeypatch):
    """B1: KAS by positive identity; another harness has no own-engine figure."""
    isolated.backend = "claude"
    monkeypatch.setattr(turn_class, "classify_now", lambda key, **_k: (None, "c1"))
    turn_class.forget()
    assert _claim_price(KEY) == ""
    assert turn_class.own_scope("wf-pool:run1:0") is False


def test_a_sub_agent_on_its_parents_process_is_not_priced_apart(isolated):
    """A sub-agent shares its parent's process by another rule: its origin is not one
    the chat placement pools."""
    assert turn_class.own_scope("subagent:0123abcd") is False


def test_a_pool_workers_turn_carries_the_own_engine_price(isolated, monkeypatch):
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.workflows.agent_pool import _WorkflowSessionWorker

    seen = []

    async def acquire(key, **kw):
        seen.append(kw.get("own_engine"))

    async def send(prompt, timeout):
        return "ok"

    monkeypatch.setattr(AGENT_BUDGET, "acquire", acquire)
    monkeypatch.setattr(AGENT_BUDGET, "give_back", lambda key: None)
    worker = _WorkflowSessionWorker(None, key="wf-pool:run1:0", agent=None, model=None, cwd=None)
    worker._provider = object()
    monkeypatch.setattr(worker, "_send", send)
    assert asyncio.run(worker.send_message("hi")) == "ok"
    from kiro_crew.agent_budget import _engine

    assert len(seen) == 1 and _engine(seen[0]) is True  # asked when it is granted


# -- pins for mutations the review found uncaught --------------------------------------


def test_registry_mode_with_the_guards_on_keeps_the_raised_counts(
    kas_gateway, monkeypatch, tmp_path
):
    """T4: a structural refusal is not "shares nothing": with the guards on, the 51st
    worker and the 33rd open item are still admitted."""
    from kiro_crew import kas_registry_loopback, limits_off
    from kiro_crew import work_ledger as wl
    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.state_parts.slot_directory import max_slots_per_creator

    monkeypatch.setattr(kas_registry_loopback, "host_is_registry_governed", lambda: True)
    monkeypatch.setenv(limits_off.MEMORY_GUARDS_ENV, "1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _invalidate_config_cache()
    assert max_slots_per_creator() == 256
    assert not _creator_refused(50)
    wl.ensure_conductor("chat-1-1", goal="g")
    for index in range(33):
        wl.apply_conductor_action(
            "chat-1-1", "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )
    _invalidate_config_cache()


def test_a_heavier_fairest_pick_is_not_granted_past_the_limit():
    """R11b: the fairest share's own-engine claim that does not fit waits; the head goes."""
    budget = _budget(read_free=lambda: 5, read_machine=lambda: 5)

    async def run():
        for n in range(5):
            await budget.acquire(f"a{n}", share="A")
        head = asyncio.ensure_future(budget.acquire("a-next", share="A"))
        heavy = asyncio.ensure_future(budget.acquire("b-own", share="B", own_engine=True))
        await asyncio.sleep(0)
        budget.release("a0")
        await asyncio.sleep(0)
        assert head.done() and not heavy.done()
        assert budget.in_use <= budget.limit()
        heavy.cancel()
        await asyncio.gather(heavy, return_exceptions=True)

    asyncio.run(run())


def test_an_own_engine_refusal_off_kas_pays_one_slot(world, monkeypatch):
    """Only a KAS engine has the own-engine figure."""
    monkeypatch.setattr(crs, "chat_sharing_ineligible_reason", lambda **_kw: "member_session")
    assert sel.record_price(KEY) == sel.PRICE_OWN_ENGINE
    assert sel.record_price(KEY, "claude") == ""


def test_the_placement_is_asked_before_the_template(world, monkeypatch):
    """A session on another template that the placement keeps apart pays an engine."""
    world.record = _record(template="kirocrew")
    assert sel.record_price(KEY) == ""
    monkeypatch.setattr(crs, "chat_sharing_ineligible_reason", lambda **_kw: "member_session")
    assert sel.record_price(KEY) == sel.PRICE_OWN_ENGINE


# -- a claim is priced when it is granted ----------------------------------------------


def claims_engine_price(key: str, price: str):
    """The own-engine price ``_budget_claim`` hands the budget for *price*."""
    return turn_class.engine_price(key, None, price == sel.PRICE_OWN_ENGINE)


async def _join(budget, key: str):
    """Claim *key* as ``_budget_claim`` does, as a task that waits in line if full."""
    _priority, _share, price = await turn_class.classify_claim(key)
    own = claims_engine_price(key, price)
    return asyncio.create_task(budget.acquire(key, lean=price == sel.PRICE_LEAN, own_engine=own))


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def _burst(ready_after: bool | None, workers: int = 1000, pin: str = "") -> dict:
    """*workers* bound workers claim before any KAS start on *pin* on a 32 GB budget; the
    first start then notes *ready_after* (None: a restart cleared it), the line takes a
    pass with no release, and then the first wave ends."""
    from kiro_crew.agent_budget import machine_slots

    out: dict = {}

    async def run() -> None:
        budget = _budget(read_machine=lambda: machine_slots(32 * 1024))
        keys = [f"dashboard:chat-{n}-1" for n in range(workers)]
        tasks = [await _join(budget, key) for key in keys]
        await _settle()
        first = list(budget._held)
        out["before"] = (len(first), budget._held[first[0]].weight)
        if ready_after is not None:
            crs.note_kas_ready(pin, ready_after)
        budget._recheck(asyncio.get_running_loop())
        await _settle()
        out["noted"] = sorted({budget._held[k].weight for k in first})
        late = await _join(budget, "dashboard:chat-5000-1")
        for key in first:
            budget.release(key)
        await _settle()
        granted = [key for key in keys if key in budget._held]
        out["after"] = (len(granted), sorted({budget._held[k].weight for k in granted}))
        out["late"] = "dashboard:chat-5000-1" in budget._held
        for task in [*tasks, late]:
            task.cancel()
        await asyncio.gather(*tasks, late, return_exceptions=True)

    asyncio.run(run())
    return out


@pytest.fixture
def first_start(kas_gateway, monkeypatch):
    """Bound workers on a sharing gateway before any KAS start has noted readiness."""
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, "chat-1-1"))
    crs._LAST_KAS_READY.clear()
    turn_class.forget()
    return kas_gateway


def test_a_claim_that_waited_through_the_note_is_granted_at_the_shared_price(first_start):
    """Cases (i)-(iii): an engine before the note; after the note True every claim that
    waited in line, and a fresh one, is granted as the engine shares (lean here)."""
    from kiro_crew.agent_budget import LEAN_WEIGHT, OWN_ENGINE_WEIGHT

    out = _burst(True)
    assert out["before"] == (80, OWN_ENGINE_WEIGHT)
    count, weights = out["after"]
    assert weights == [LEAN_WEIGHT]
    assert count >= 760  # as many at once as before the floor rule (base: 760)
    assert out["late"] is True


@pytest.mark.parametrize("ready_after", [False, None])
def test_a_claim_that_waited_on_an_engine_not_known_to_share_is_granted_an_engine(
    first_start, ready_after
):
    """Noted not sharing, or readiness cleared by a restart: never less than an engine."""
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT

    out = _burst(ready_after)
    assert out["after"][1] == [OWN_ENGINE_WEIGHT]
    assert out["after"][0] == 80


def test_a_price_that_raises_weighs_an_engine():
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT

    def broken() -> bool:
        raise RuntimeError("unreadable")

    budget = _budget()
    asyncio.run(budget.acquire(KEY, own_engine=broken))
    assert budget.in_use == OWN_ENGINE_WEIGHT
    asyncio.run(budget.acquire("dashboard:chat-8-1", own_engine=lambda: False))
    assert budget.in_use == OWN_ENGINE_WEIGHT + 1.0  # a price that says shared weighs a slot


@pytest.mark.parametrize("bot_ready, price", [(None, sel.PRICE_OWN_ENGINE), (True, "")])
def test_a_bot_pin_no_start_has_read_weighs_an_engine(kas_gateway, monkeypatch, bot_ready, price):
    """The rule for a pin: anything but a noted True is an engine."""
    from kiro_crew import crewmate_harness

    bot = "dashboard:chat-9-1"
    kas_gateway.record = ExecutionContext(
        "bot-a", MemoryStoreRef("bot-a", "bot-a"), "member", "kirocrew-mate-worker"
    )
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, None))
    monkeypatch.setattr(
        crewmate_harness, "route_pin", lambda cfg, k, o: "bot-pin" if k == bot else ""
    )
    crs.note_kas_ready("", True)
    if bot_ready is not None:
        crs.note_kas_ready("bot-pin", bot_ready)
    turn_class.forget()
    try:
        assert _claim_price(bot) == price
    finally:
        turn_class.forget()


#: Records a bound worker can carry: lean, naming a server, confined (its Kiro Crew
#: servers run in its own engine, so not lean), and a Bot's own worker.
_RECORDS = {
    "lean": (_record, ""),
    "named": (lambda: _record(selection=("time",)), ""),
    "confined": (lambda: _record(), ""),
    "bot worker": (_mate_worker_record, ""),
    "bot worker on its pin": (_mate_worker_record, "bot-pin"),
}


def _on_pin(first_start, monkeypatch, case: str) -> str:
    from kiro_crew import crewmate_harness

    build, pin = _RECORDS[case]
    first_start.record = build()
    if case == "confined":
        from kiro_crew.mcp_gateway import crew_placement

        monkeypatch.setattr(crew_placement, "crew_spec_side", lambda *_a, **_k: True)
    monkeypatch.setattr(crewmate_harness, "route_pin", lambda cfg, key, override: pin)
    if pin:
        crs.note_kas_ready("", True)  # the default pin shares; the Bot's pin is unread
    return pin


@pytest.mark.parametrize("case", list(_RECORDS))
def test_a_record_that_waited_through_its_pins_note_weighs_no_engine(
    first_start, monkeypatch, case
):
    """Readiness is asked at grant for every record: once the pin is noted sharing, no
    claim on it weighs an engine, waiting or held, and a fresh claim is granted."""
    from kiro_crew.agent_budget import LEAN_WEIGHT, OWN_ENGINE_WEIGHT

    workers = 1000 if case == "lean" else 200  # room is left for a fresh one-slot claim
    out = _burst(True, workers, pin=_on_pin(first_start, monkeypatch, case))
    assert out["before"] == (80, OWN_ENGINE_WEIGHT)
    assert out["noted"] == [1.0]
    assert out["after"][1] == [LEAN_WEIGHT if case == "lean" else 1.0]
    assert out["late"] is True


@pytest.mark.parametrize("ready_after", [False, None, "raises"])
@pytest.mark.parametrize("case", list(_RECORDS))
def test_a_record_on_a_pin_not_noted_sharing_weighs_an_engine(
    first_start, monkeypatch, case, ready_after
):
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT

    pin = _on_pin(first_start, monkeypatch, case)
    if ready_after == "raises":
        crs.note_kas_ready(pin, True)

        def broken(*_a, **_k):
            raise RuntimeError("unreadable")

        monkeypatch.setattr(turn_class, "own_scope", broken)
        ready_after = True
    out = _burst(ready_after, 200, pin=pin)
    assert out["noted"] == [OWN_ENGINE_WEIGHT]
    assert out["after"] == (80, [OWN_ENGINE_WEIGHT])


def test_the_budget_claim_prices_an_unbound_pooled_key_at_grant(kas_gateway, monkeypatch):
    """``_budget_claim`` itself: below the floor an unbound workflow step weighs an
    engine, and one slot once the note says the engine shares."""
    from kiro_crew.agent_budget import OWN_ENGINE_WEIGHT
    from kiro_crew.session_parts import claims
    from kiro_crew.start_priority import StartPriority

    budget = _budget()
    monkeypatch.setattr(claims, "AGENT_BUDGET", budget)
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, None))
    crs.note_kas_ready("", False)
    turn_class.forget()
    key = "wf-pool:run1:0"

    async def run() -> list[float]:
        weights = []
        async with claims._budget_claim(key, StartPriority.BACKGROUND):
            weights.append(budget._held[key].weight)
            crs.note_kas_ready("", True)
            budget._wake()
            weights.append(budget._held[key].weight)
        budget.release(key)
        return weights

    assert asyncio.run(run()) == [OWN_ENGINE_WEIGHT, 1.0]


def test_the_budget_claim_prices_a_bound_default_worker_below_the_floor_an_engine(
    kas_gateway, monkeypatch
):
    """``_budget_claim`` itself: a bound worker on the default template with an empty
    selection weighs an engine while the engine does not share, whatever its record says."""
    from kiro_crew.agent_budget import OWN_ENGINE_COST_MB, OWN_ENGINE_WEIGHT, SESSION_COST_MB
    from kiro_crew.session_parts import claims
    from kiro_crew.start_priority import StartPriority

    budget = _budget()
    monkeypatch.setattr(claims, "AGENT_BUDGET", budget)
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, "chat-1-1"))
    crs.note_kas_ready("", False)
    turn_class.forget()

    async def run() -> float:
        async with claims._budget_claim(KEY, StartPriority.BACKGROUND):
            weight = budget._held[KEY].weight
        budget.release(KEY)
        return weight

    try:
        weight = asyncio.run(run())
    finally:
        crs.note_kas_ready("", True)
        turn_class.forget()
    assert weight == OWN_ENGINE_WEIGHT
    assert weight * SESSION_COST_MB == OWN_ENGINE_COST_MB == 384


#: Every server of the 32 GB rows' home, all granted at once to one worker.
_ELEVEN = (
    "everything",
    "fetch",
    "filesystem",
    "git",
    "github",
    "memory",
    "playwright",
    "puppeteer",
    "sequential-thinking",
    "sqlite",
    "time",
)


def _priced(selection, granted=(), bot=False) -> ExecutionContext:
    if not bot:
        return _record(selection=selection, granted=granted)
    return ExecutionContext(
        "bot-a",
        MemoryStoreRef("bot-a", "bot-a"),
        "member",
        "kirocrew-mate-worker",
        mcp_selection=selection,
        mcp_granted=granted,
    )


@pytest.mark.parametrize("bot", [False, True], ids=["plain-worker", "bots-own-worker"])
@pytest.mark.parametrize(
    ("state", "weight"),
    [
        ("no list", "lean"),
        ("named one", 1.0),
        ("granted one", 1.0),
        ("granted all eleven", 1.0),
        ("every server", 2.0),
        ("pin unread", 3.0),
        ("sharing off", 1.0),
        # The session runs on claude while the limits read a sharing KAS gateway
        # (``kas_gateway``): main's ``agent.subagent_cost_gb``, 4 slots
        # (``agent_budget.main_price``).
        ("not kas", 4.0),
    ],
)
def test_a_bots_own_worker_weighs_what_a_plain_worker_weighs(
    kas_gateway, monkeypatch, bot, state, weight
):
    """``_budget_claim`` itself, for a bound worker in each state: a Bot's own worker
    weighs exactly what a plain worker in the same state weighs (the default it now
    takes is ``()``, the no-list row)."""
    from kiro_crew import crewmate_harness
    from kiro_crew.agent_budget import LEAN_WEIGHT
    from kiro_crew.session_parts import claims
    from kiro_crew.start_priority import StartPriority

    pin = "bot-pin" if bot else ""
    monkeypatch.setattr(crewmate_harness, "route_pin", lambda cfg, key, override: pin)
    selection, granted = {
        "named one": (("time",), ()),
        "granted one": ((), ("time",)),
        "granted all eleven": ((), _ELEVEN),
        "every server": (None, ()),
    }.get(state, ((), ()))
    kas_gateway.record = _priced(selection, granted, bot)
    kas_gateway.sharing = state != "sharing off"
    if state == "not kas":
        kas_gateway.backend = "claude"
    crs.note_kas_ready("", True)
    crs.note_kas_ready(pin, state != "pin unread")
    budget = _budget()
    monkeypatch.setattr(claims, "AGENT_BUDGET", budget)
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, "chat-1-1"))
    turn_class.forget()

    async def run() -> float:
        async with claims._budget_claim(KEY, StartPriority.BACKGROUND):
            held = budget._held[KEY].weight
        budget.release(KEY)
        return held

    try:
        held = asyncio.run(run())
    finally:
        crs.note_kas_ready(pin, True)
        crs.note_kas_ready("", True)
        turn_class.forget()
    assert held == (LEAN_WEIGHT if weight == "lean" else weight)


@pytest.mark.parametrize(
    ("price", "weight"),
    [
        (sel.PRICE_LEAN, "lean"),
        ("", 1.0),
        (sel.PRICE_EVERY_SERVER, 2.0),
        (sel.PRICE_OWN_ENGINE, 3.0),
    ],
    ids=["lean", "named-or-granted", "every-server", "own-engine"],
)
def test_debt_a_bots_engine_is_not_priced(kas_gateway, monkeypatch, price, weight):
    """``turn_class.engine_price`` prices no Bot's engine: 30 Bots each starting a first
    worker in one budget reading each weigh what a plain worker weighs. It guards
    ``engine_price`` only (the record's price is ``record_price``'s, pinned above). The
    debt is docs/system-specs/modules/session.md, "A Bot's engine is not priced (debt)":
    a change that prices a Bot's engine in ``engine_price`` turns this red, and that
    passage must change with it."""
    from kiro_crew import crewmate_harness, members
    from kiro_crew.agent_budget import LEAN_WEIGHT
    from kiro_crew.session_parts import claims

    monkeypatch.setattr(crewmate_harness, "route_pin", lambda cfg, key, override: "")
    monkeypatch.setattr(sel, "runs_on", lambda cfg, key: cfg.agent.acp_backend)
    crs.note_kas_ready("", True)
    turn_class.forget()
    budget = _budget()
    monkeypatch.setattr(claims, "AGENT_BUDGET", budget)
    plain = "dashboard:chat-999-1"
    firsts = [f"dashboard:chat-{900 + n}-1" for n in range(30)]
    for n, key in enumerate(firsts):
        members.note_crewmate_worker_session(key, f"bot-{n}")

    async def run() -> list[float]:
        out = []
        for key in (*firsts, plain):
            fixed = price == sel.PRICE_OWN_ENGINE
            own = turn_class.engine_price(key, None, fixed, price)
            await budget.acquire(key, lean=price == sel.PRICE_LEAN, own_engine=own)
            out.append(budget._held[key].weight)
        return out

    try:
        weights = asyncio.run(run())
    finally:
        for key in firsts:
            members.forget_crewmate_worker_session(key)
        turn_class.forget()
    expected = LEAN_WEIGHT if weight == "lean" else weight
    assert weights == [expected] * 31
