"""What a bound worker's claim weighs when a Bot pin decides its harness.

A Bot's own worker runs on the harness its Bot pins (``crewmate_harness.pinned_backend``,
as the session start resolves it); any other worker runs on the gateway's harness. The
price follows the harness the session runs on:

* not KAS: main's ``agent.subagent_cost_gb`` in slots (4, a whole process) on a gateway
  whose memory limits are lifted (KAS, its engine sharing or not known yet), one slot on
  any other (``agent_budget.main_price``);
* KAS, its engine not known to share (no start noted it yet, or noted not sharing): an
  engine of its own;
* KAS, its engine noted sharing: a lean record lean (a plain worker's or a Bot's own
  worker's with the default), a record that keeps every server two slots, any other
  one slot.

The engine is the session's own pin's (``chat_runtime_sharing.last_kas_ready``), and
``""`` for a session with no pin. A pin that is not KAS is never noted: only a KAS
start notes readiness.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import execution_context, limits_off, members, turn_class
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.acp import chat_runtime_sharing as crs
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_budget import EVERY_SERVER_WEIGHT, LEAN_WEIGHT, OWN_ENGINE_WEIGHT, AgentBudget
from kiro_crew.config import live
from kiro_crew.config.section_builders import _build_mcp_gateway_config
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _a_linux_memory_reading(_floor_monkeypatch):
    """These pins size the agent budget by its free-memory reading, which a Mac never
    takes (``agent_budget`` module doc: there the width is the machine's), so they read as
    Linux does on every host; a pin of the Mac's own width sets ``IS_MACOS`` itself."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_MACOS", False)


KEY = "dashboard:chat-9-1"
#: The two switch readers the fixture replaces, kept for the switches-off rows.
_SHARING_ENABLED = crs.chat_runtime_sharing_enabled
_HARNESS_ENABLED = crs.chat_runtime_sharing_harness_enabled
BOT = "bot-a"


def _record(template: str, member: str | None = None, selection=()) -> ExecutionContext:
    store = MemoryStoreRef(member, member) if member else MemoryStoreRef("default")
    kind = "member" if member else "template"
    return ExecutionContext(member, store, kind, template, mcp_selection=selection)


#: session kind -> (its record, whether it is its Bot's own worker)
SESSIONS = {
    "plain worker": (lambda: _record("kirocrew-worker"), False),
    "worker with servers": (lambda: _record("kirocrew-worker", selection=("time",)), False),
    "Bot's own worker": (lambda: _record("kirocrew-mate-worker", BOT), True),
    "Bot's dispatched plain worker": (lambda: _record("kirocrew-worker", BOT), False),
    # No selection, every server of its spec (a Bot's own worker off the selection set).
    "Bot's own worker, every server": (
        lambda: _record("kirocrew-mate-worker", BOT, selection=None),
        True,
    ),
}
LEAN_SESSIONS = {"plain worker", "Bot's dispatched plain worker", "Bot's own worker"}
EVERY_SERVER_SESSIONS = {"Bot's own worker, every server"}
GATEWAYS = (ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE)
#: A claim off KAS where the gateway's memory limits are lifted: 0.5 GB in 128 MB slots.
MAIN_WEIGHT = 4.0
PINS = ("", ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE)
ENGINES = ("not known yet", "known shared", "known not shared")


@pytest.fixture
def gateway(monkeypatch):
    """A bound dashboard worker on a gateway with sharing on, its Bot ``bot-a``."""
    state = SimpleNamespace(backend=ACP_BACKEND_KAS, pin="", record=None, member=None)
    mcp = _build_mcp_gateway_config({})

    def snapshot():
        agent = SimpleNamespace(
            acp_backend=state.backend,
            member_acp_backend=state.member or state.backend,
            sandbox="auto",
            harness_sandbox={},
            kas_bundle=False,
        )
        bot = SimpleNamespace(acp_backend=state.pin, member_id=BOT)
        return SimpleNamespace(agent=agent, agents={BOT: bot}, mcp_gateway=mcp)

    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(live, "snapshot", snapshot)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: state.backend)
    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_kw: state.record)
    monkeypatch.setattr(crs, "chat_runtime_sharing_enabled", lambda cfg: True)
    monkeypatch.setattr(crs, "chat_runtime_sharing_harness_enabled", lambda cfg, b: True)
    monkeypatch.setattr(crs, "KAS_PER_SESSION_FIELDS", crs.KAS_PER_SESSION_FIELDS | {"work_dir"})
    monkeypatch.setattr(turn_class, "classify_now", lambda k, **_k: (None, "chat-1-1"))
    crs._LAST_KAS_READY.clear()
    turn_class.forget()
    yield state
    members.forget_crewmate_worker_session(KEY)
    crs._LAST_KAS_READY.clear()
    turn_class.forget()


def _weight(state, gateway_backend: str, session: str, pin: str, notes: dict) -> float:
    """What *session*'s claim weighs when granted, as ``_budget_claim`` hands it over."""
    build, own_worker = SESSIONS[session]
    state.backend, state.pin, state.record = gateway_backend, pin, build()
    if own_worker:
        members.note_crewmate_worker_session(KEY, BOT)
    for noted_pin, ready in notes.items():
        crs.note_kas_ready(noted_pin, ready)
    budget = AgentBudget(
        read_free=lambda: 100_000,
        read_machine=lambda: 2032,
        floor=0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=sel.engine_shares_now,
    )
    _priority, _share, price = asyncio.run(turn_class.classify_claim(KEY))
    own = turn_class.engine_price(KEY, None, price == sel.PRICE_OWN_ENGINE, price)
    asyncio.run(budget.acquire(KEY, lean=price == sel.PRICE_LEAN, own_engine=own))
    return budget.in_use


def _notes(engine: str, pin: str) -> dict:
    """The readiness KAS starts noted: for ``""`` and for a KAS pin, never another one."""
    if engine == "not known yet":
        return {}
    ready = engine == "known shared"
    return {"": ready, **({pin: ready} if pin == ACP_BACKEND_KAS else {})}


def _expected(gateway_backend: str, session: str, pin: str, engine: str) -> float:
    own_worker = SESSIONS[session][1]
    runs_on = pin if own_worker and pin else gateway_backend
    if runs_on != ACP_BACKEND_KAS:
        lifted = gateway_backend == ACP_BACKEND_KAS and engine != "known not shared"
        return MAIN_WEIGHT if lifted else 1.0
    if engine != "known shared":
        return OWN_ENGINE_WEIGHT
    if session in EVERY_SERVER_SESSIONS:
        return EVERY_SERVER_WEIGHT
    return LEAN_WEIGHT if session in LEAN_SESSIONS else 1.0


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("pin", PINS)
@pytest.mark.parametrize("session", list(SESSIONS))
@pytest.mark.parametrize("gateway_backend", GATEWAYS)
def test_a_claim_weighs_what_the_harness_its_session_runs_on_holds(
    gateway, gateway_backend, session, pin, engine
):
    weight = _weight(gateway, gateway_backend, session, pin, _notes(engine, pin))
    assert weight == _expected(gateway_backend, session, pin, engine)


@pytest.mark.parametrize("default_ready", [None, False])
def test_a_kas_pin_noted_sharing_weighs_no_engine_whatever_the_default_pin_reads(
    gateway, default_ready
):
    """The Bot's own pin decides its engine, not the gateway's default pin."""
    notes = {ACP_BACKEND_KAS: True, **({} if default_ready is None else {"": default_ready})}
    assert _weight(gateway, ACP_BACKEND_KAS, "Bot's own worker", ACP_BACKEND_KAS, notes) == 1.0


# -- a Bot with no pin of its own runs on the member route ---------------------------
#
# A Bot's own worker with no pin runs on ``agent.member_acp_backend`` as
# ``mate_worker.crewmate_worker_backend`` resolves it, which a stored legacy Bot harness
# can set apart from the gateway's. Its claim is priced on that harness.

_MEMBER_ROUTE_CELLS = [
    # gateway, member route, session, engine, weight
    (
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
        "Bot's own worker, every server",
        "known shared",
        MAIN_WEIGHT,
    ),
    (
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
        "Bot's own worker, every server",
        "not known yet",
        MAIN_WEIGHT,
    ),
    (ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, "Bot's own worker", "known shared", MAIN_WEIGHT),
    (ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, "Bot's own worker", "not known yet", MAIN_WEIGHT),
    (
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_KAS,
        "Bot's own worker, every server",
        "known shared",
        EVERY_SERVER_WEIGHT,
    ),
    (
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_KAS,
        "Bot's own worker, every server",
        "not known yet",
        OWN_ENGINE_WEIGHT,
    ),
]


@pytest.mark.parametrize("gateway_backend, member, session, engine, weight", _MEMBER_ROUTE_CELLS)
def test_a_bots_own_worker_with_no_pin_is_priced_on_its_member_route(
    gateway, gateway_backend, member, session, engine, weight
):
    gateway.member = member
    notes = _notes(engine, member)
    assert _weight(gateway, gateway_backend, session, "", notes) == weight


@pytest.mark.parametrize("pin", PINS)
def test_a_refusal_prices_an_engine_only_for_a_session_on_kas(gateway, monkeypatch, pin):
    """Under ``agent.mcp_registry_mode`` every KAS session keeps an engine of its own; a
    Bot's own worker its pin keeps off KAS weighs one slot."""
    from kiro_crew import kas_registry_loopback

    monkeypatch.setattr(kas_registry_loopback, "host_is_registry_governed", lambda: True)
    notes = _notes("known shared", pin)
    weight = _weight(gateway, ACP_BACKEND_KAS, "Bot's own worker", pin, notes)
    assert weight == (1.0 if pin == ACP_BACKEND_CLAUDE else OWN_ENGINE_WEIGHT)


# -- a live harness edit ---------------------------------------------------------------
#
# A claim is priced by the harness the configuration names when it is asked, not by the
# harness the session's running process started on. A live edit of the gateway harness
# or a Bot pin reaches the price of a session whose process still runs the old harness,
# at the next pass of the line and at its next turn. The cases below pin what that
# gives; a row whose weight is below the old harness's is an under-price that stays
# until the session's process ends.

_K, _C = ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE


def _live_edit(state, session: str, start: tuple, after: tuple, notes: dict) -> tuple:
    """One held claim under *start* (gateway, pin), the edit to *after*, one pass of the
    line, then the session's next turn: the weights at grant, after the pass, next turn."""
    state.backend, state.pin = start
    state.record, own_worker = SESSIONS[session][0](), SESSIONS[session][1]
    if own_worker:
        members.note_crewmate_worker_session(KEY, BOT)
    for noted_pin, ready in notes.items():
        crs.note_kas_ready(noted_pin, ready)

    async def claim(budget) -> None:
        _priority, _share, price = await turn_class.classify_claim(KEY)
        own = turn_class.engine_price(KEY, None, price == sel.PRICE_OWN_ENGINE, price)
        await budget.acquire(KEY, lean=price == sel.PRICE_LEAN, own_engine=own)

    async def run() -> tuple:
        budget = AgentBudget(
            read_free=lambda: 100_000,
            read_machine=lambda: 2032,
            floor=0,
            cap_enabled=lambda: False,
            memory_lifted=lambda: False,
            engine_shares=sel.engine_shares_now,
        )
        await claim(budget)
        granted = budget.in_use
        state.backend, state.pin = after
        budget._wake()
        held = budget.in_use
        budget.release(KEY)
        turn_class.forget()
        await claim(budget)
        return granted, held, budget.in_use

    return asyncio.run(run())


_SHARED = {"": True, _K: True}


@pytest.mark.parametrize(
    "session, start, after, notes, weights",
    [
        # the process runs KAS (an engine of its own, 3): priced 1 after the edit, and its
        # next turn, on claude under a KAS gateway, main's cost (4)
        ("Bot's own worker", (_K, _K), (_K, _C), {}, (OWN_ENGINE_WEIGHT, 1.0, MAIN_WEIGHT)),
        ("Bot's own worker", (_K, ""), (_C, ""), {}, (OWN_ENGINE_WEIGHT, 1.0, 1.0)),
        ("plain worker", (_K, ""), (_C, ""), {}, (OWN_ENGINE_WEIGHT, 1.0, 1.0)),
        # the pin still runs KAS: the gateway edit does not reach it
        ("Bot's own worker", (_K, _K), (_C, _K), {}, (OWN_ENGINE_WEIGHT,) * 3),
        # the process runs claude (4 under a KAS gateway): a held claim keeps its weight,
        # the next turn is priced as KAS, an engine or lean by the engine's note
        ("Bot's own worker", (_K, _C), (_K, _K), {}, (MAIN_WEIGHT, MAIN_WEIGHT, OWN_ENGINE_WEIGHT)),
        ("Bot's own worker", (_C, ""), (_K, ""), _SHARED, (1.0, 1.0, LEAN_WEIGHT)),
        ("plain worker", (_C, ""), (_K, ""), _SHARED, (1.0, 1.0, LEAN_WEIGHT)),
    ],
)
def test_a_live_harness_edit_reprices_a_running_session_by_the_configured_harness(
    gateway, session, start, after, notes, weights
):
    assert _live_edit(gateway, session, start, after, notes) == weights


# -- chat sharing switched off -----------------------------------------------------------
#
# Each way a gateway's chat sharing is switched off: the preview stored ``False``, the
# KAS harness's own switch stored ``False``, an LTS build (which reads every preview as
# off). No KAS start notes an engine then, so these rows run with no note. These are
# the operator's switches, not the gateway's structure, so every claim weighs one slot,
# a Bot pinned to KAS included.

#: The one way sharing is off while the budget prices claims: the KAS harness switch
#: with the runtime fabric on. The fabric off (the preview, or an LTS build) turns the
#: budget off too (``limits_off.FABRIC_ONLY``), so no claim is weighed there.
SWITCHES_OFF = ("KAS harness switch off",)


@pytest.fixture
def sharing_off(gateway, monkeypatch):
    """*gateway* with the real switch readers over a configuration the test sets."""
    snapshot = live.snapshot
    state = SimpleNamespace(switch="")

    def configured():
        cfg = snapshot()
        previews: dict = {}
        harnesses = {ACP_BACKEND_KAS: False} if state.switch == "KAS harness switch off" else {}
        cfg.dashboard = SimpleNamespace(feature_previews=previews)
        cfg.agent.chat_runtime_sharing_harnesses = harnesses
        return cfg

    monkeypatch.setattr(live, "snapshot", configured)
    monkeypatch.setattr(live, "adopted", configured)
    monkeypatch.setattr(crs, "chat_runtime_sharing_enabled", _SHARING_ENABLED)
    monkeypatch.setattr(crs, "chat_runtime_sharing_harness_enabled", _HARNESS_ENABLED)
    return state


@pytest.mark.parametrize(
    "gateway_backend, pin, session, weight",
    [
        # every session on KAS: one slot, though each runs an engine of its own; the
        # count limits go back to main's values here instead (limits_off.unless_unshared)
        (_C, _K, "Bot's own worker", 1.0),
        (_K, _K, "Bot's own worker", 1.0),
        (_K, _K, "Bot's own worker, every server", 1.0),
        (_K, "", "plain worker", 1.0),
        (_K, "", "Bot's own worker", 1.0),
        (_K, "", "Bot's dispatched plain worker", 1.0),
        # not on KAS: one slot
        (_K, _C, "Bot's own worker", 1.0),
        (_C, _C, "Bot's own worker", 1.0),
        (_C, "", "plain worker", 1.0),
    ],
)
@pytest.mark.parametrize("switch", SWITCHES_OFF)
def test_with_sharing_switched_off_a_claim_weighs(
    gateway, sharing_off, switch, gateway_backend, pin, session, weight
):
    sharing_off.switch = switch
    assert limits_off.refused_by_structure(ACP_BACKEND_KAS, unknown_ready=False) is False
    assert _weight(gateway, gateway_backend, session, pin, {}) == weight
