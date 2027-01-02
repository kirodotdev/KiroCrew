"""With the runtime fabric switch off, the chat-turn seams answer as main (MAIN_BASE).

Each test drives one seam off and asserts main's answer; every expected value was
taken by running the same test against a ``git archive`` of MAIN_BASE. A seam whose
on branch imports a fabric-only module gets a tripwire in that module's place, so a
seam that took the fabric branch off is named even when the product swallows the
error.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import importlib
import importlib.util
import logging
import sys
import types
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from test_crew_log_previous_latch import _store as crew_store  # noqa: F401 -- fixture

#: Main's answer to a Stop on a slot with no turn (run on MAIN_BASE).
_MAIN_STOP_IDLE = {"ok": True, "info": "not running", "already_stopping": False}


class _Tripwire(types.ModuleType):
    """A fabric-only module stand-in: a public attribute read is recorded and raises."""

    def __init__(self, name: str, trips: list[str], real: types.ModuleType | None) -> None:
        super().__init__(name)
        self._trips, self._real = trips, real

    def __getattr__(self, attr: str):
        if attr.startswith("_"):  # the suite's own resets read private names
            return getattr(self._real, attr)
        self._trips.append(f"{self.__name__}.{attr}")
        raise AssertionError(f"switch off reached {self.__name__}.{attr}")


@pytest.fixture
def tripwire(monkeypatch):
    """Put a tripwire in place of each named fabric-only module; returns the trips."""
    trips: list[str] = []

    def lay(*names: str) -> list[str]:
        for name in names:
            pkg_name, _, leaf = name.rpartition(".")
            try:
                real = importlib.import_module(name)  # main's archive has none
            except ImportError:
                real = None
            wire = _Tripwire(name, trips, real)
            monkeypatch.setitem(sys.modules, name, wire)
            monkeypatch.setattr(importlib.import_module(pkg_name), leaf, wire, raising=False)
        return trips

    return lay


# ── identity and the creator stamps (``shared_crew``) ──────────────────────────


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a unix socket")
async def test_off_a_unix_socket_caller_is_unknown(monkeypatch, short_sock_dir):
    """Main's rule: a request over the unix socket names no person, token or not."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from aiohttp import ClientSession, UnixConnector, web

    from kiro_crew.shared_crew import identity

    seen = []

    @web.middleware
    async def subject(request, handler):
        request["user"] = "owner"  # the token middleware's subject
        return await handler(request)

    async def handler(request):
        actor = await identity._derive_actor(request, trust=None, serve_peer=None, internal=False)
        seen.append((actor.principal.kind.value, actor.principal.is_unknown))
        return web.Response(text="ok")

    app = web.Application(middlewares=[subject])
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    # ``short_sock_dir``: an AF_UNIX path is capped near 104 bytes, which tmp_path can pass.
    path = str(short_sock_dir / "s.sock")
    try:
        await web.UnixSite(runner, path).start()
        async with ClientSession(connector=UnixConnector(path=path)) as client:
            async with client.get("http://localhost/") as resp:
                assert resp.status == 200
    finally:
        await runner.cleanup()
    assert seen == [("unknown", True)]


def _actor(login: str = "alice@example.test"):
    from kiro_crew.shared_crew.contracts import (
        ActorContext,
        DisplaySnapshot,
        Principal,
        PrincipalKind,
        Provenance,
        Transport,
        principal_id_for,
    )

    person = Principal(
        id=principal_id_for("tailscale", "tailnet", login),
        kind=PrincipalKind.HUMAN,
        provider="tailscale",
        issuer="tailnet",
        subject=login,
        provenance=Provenance.TAILSCALE_SERVE,
        display=DisplaySnapshot(name=login.split("@")[0], login=login),
    )
    return ActorContext(principal=person, request_id="r", transport=Transport.HTTP)


def test_off_stamp_creator_writes_only_the_attribution(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.shared_crew import attribution

    slot = SimpleNamespace(key="chat-a")
    kept = attribution.stamp_creator(slot, _actor(), now=1.0)
    assert sorted(vars(slot)) == ["_attribution", "key"]
    assert kept.availability.value == "recorded"


# ── create rate (``dashboard/create_rate_limit.py``) ───────────────────────────


@pytest.mark.asyncio
async def test_off_the_create_window_ignores_the_owners_setting(tripwire, monkeypatch):
    """Main's window: a caller at the session_create budget is refused."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import create_rate_limit as crl

    trips = tripwire("kiro_crew.dashboard.create_rate_limit_fabric")
    crl.reset_for_tests()
    budget = crl._BUDGETS["session_create"]
    for i in range(budget):
        assert crl.allow_create("session_create", "k", now=100.0 + i * 0.001)
    assert crl.has_create_budget("session_create", "k", now=101.0) is False
    assert crl.allow_create("session_create", "k", now=101.0) is False
    if hasattr(crl, "wait_for_create"):
        assert await crl.wait_for_create("session_create", "k") is False
    crl.reset_for_tests()
    assert trips == []


# ── Stop (``chat_api/turn_stop.py``) ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_off_a_stop_with_no_turn_answers_main_and_drops_nothing(
    tmp_path, tripwire, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_handlers

    trips = tripwire("kiro_crew.dashboard.worker_recovery")
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("stop-idle")
    slot._queue.append({"content": "a queued message", "id": "q1"})
    with _quiet_sel(chat_handlers):
        answer = await chat_handlers.stop_slot_turn(state, slot)
    assert answer == _MAIN_STOP_IDLE
    assert [e["id"] for e in slot._queue] == ["q1"]
    assert trips == []


class _quiet_sel:
    def __init__(self, module) -> None:
        self._module, self._old = module, None

    def __enter__(self):
        self._old = self._module.sel
        self._module.sel = lambda: MagicMock()

    def __exit__(self, *exc):
        self._module.sel = self._old


# ── queue drain, close, summary (fabric-only branches) ─────────────────────────


@pytest.mark.asyncio
async def test_off_a_queued_message_drains_with_no_held_retry_check(
    tmp_path, tripwire, monkeypatch
):
    """Main starts the queued turn; nothing asks whether a worker retry is held."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    trips = tripwire("kiro_crew.dashboard.worker_recovery")
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("drain-one")
    slot._queue.append({"id": "q1", "content": "the next message"})
    started: list[str] = []

    async def run_chat(_state, _slot, msg, *args, **kwargs):
        started.append(msg)

    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda _s: False)
    assert await chat_runner._start_next_queued_turn(state, slot) is True
    if slot.task is not None:
        await slot.task
    assert started == ["the next message"] and slot._queue == []
    assert trips == []


@pytest.mark.asyncio
async def test_off_a_close_runs_no_transient_resume(tmp_path, tripwire, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    trips = tripwire("kiro_crew.dashboard.transient_resume")
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("close-me")
    with _quiet_sel(chat_handlers):
        await chat_handlers._close_slot(state, slot, "close-me")
    assert state.get_slot("close-me") is None
    assert trips == []


@pytest.mark.asyncio
async def test_off_a_summary_reads_no_worker_state(tmp_path, tripwire, monkeypatch):
    """Main summarises a slot its gates pass, opened by a person or not."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_summary

    trips = tripwire("kiro_crew.dashboard.quiet_workers")
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("summary-me")
    monkeypatch.setattr(chat_summary, "_should_summarize", lambda *_a, **_k: "")
    monkeypatch.setattr(chat_summary, "_generate_locked", AsyncMock(return_value=True))
    cfg = SimpleNamespace()
    assert await chat_summary.generate_session_summary(state, slot, cfg=cfg) is True
    assert trips == []


# ── ask wait, queued send, embed priority ──────────────────────────────────────


@pytest.mark.asyncio
async def test_off_a_queued_send_writes_no_info_line(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("queued-off")
    slot.task = MagicMock(done=MagicMock(return_value=False))
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", MagicMock())
    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.chat_handlers"):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat", json={"slot": "queued-off", "message": "hi"})
            receipt = await resp.json()
    slot.task = None
    assert receipt.get("queued") is True
    assert not [r for r in caplog.records if "queued a send" in r.getMessage()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["_prefetch_session_memory_off_loop", "_embed_startup_query_off_loop"]
)
async def test_off_the_early_embed_runs_at_mains_interactive_priority(name, tripwire, monkeypatch):
    """Off, the embed's priority is main's ``PRIORITY_INTERACTIVE``; nothing reads the lane."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.embeddings import PRIORITY_INTERACTIVE, embedding_work

    trips = tripwire("kiro_crew.cpu_lane")
    seen = []

    async def admitted(executor, key, width, ctx, func, **kwargs):
        # The context the real run_in_embed_pool hands its thread: the seam's own set.
        seen.append(ctx.run(lambda: embedding_work.get().priority))

    # Below the seam's own import of run_in_embed_pool, so no runner name is rebound.
    monkeypatch.setattr("kiro_crew.executors._run_admitted", admitted)
    await getattr(chat_runner, name)(object(), "hello", workspace=None, memory_store=None)
    assert seen == [PRIORITY_INTERACTIVE]
    assert trips == []


#: The fabric's turn_timing points (new names; main has none), each with call arguments.
_TIMING_POINTS = [
    ("own_first_ready", (None, 0.0)),
    ("lap_start", ("prep",)),
    ("lap", ("prep", "x")),
    ("tool_event", (SimpleNamespace(kind="tool_call"),)),
    ("note_attended", (True,)),
    ("segment", ("x",)),
    ("prep_window_open", ()),
    ("prep_window_close", (object(),)),
    ("fabric_start_step", ("session_new.rpc", 0.0)),
    ("note_runtime", (object(),)),
    ("begin", ("chat-a", "dashboard")),
    ("gate_acquired", ("cold-start", 5.0)),
]


@pytest.mark.parametrize("name, args", _TIMING_POINTS, ids=[p[0] for p in _TIMING_POINTS])
def test_off_a_turn_timing_point_returns_at_once_and_adds_nothing(
    name, args, tripwire, monkeypatch
):
    """Timing on, switch off: each point leaves main's record as main's calls make it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import turn_timing

    monkeypatch.setattr(turn_timing, "ENABLED", True)
    trips = tripwire("kiro_crew.turn_timing_fabric", "kiro_crew.turn_timing_probe")
    previous = turn_timing._current.get()
    turn_timing._current.set(None)
    try:  # the record never outlives this test, red or green
        turn_timing.begin("chat-a", "dashboard", 0.0)
        before = dict(turn_timing._current.get())
        assert getattr(turn_timing, name)(*args) is None
        if name not in _MAINS_OWN:  # main's own begin and gate_acquired write main's fields
            assert turn_timing._current.get() == before
        assert trips == []
    finally:
        turn_timing._current.set(previous)


_MAINS_OWN = ("begin", "gate_acquired")


# ── resume from History and the throttle retry ────────────────────────────────


@pytest.mark.asyncio
async def test_off_a_history_resume_drops_no_grant(tmp_path, monkeypatch, tripwire):
    """Main's resume: one hop of three reads, no work-grant check (main has no grants)."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from chat_test_helpers import close_before_resume

    from kiro_crew.dashboard.chat_handlers import close_slot, resume_slot_from_history
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.autonudge._INSTANCE", None)
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    state.sessions.get_provider.return_value = None
    state.sessions.remove = AsyncMock()
    slot = state.get_or_create_slot("archived")
    key = slot_history_key(slot)
    slot.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    slot._dirty = True
    await close_slot(state, slot, slot.key)
    await asyncio.to_thread(close_before_resume, state.conversation_log, key)
    trips = tripwire(
        "kiro_crew.dashboard.chat_resume_fabric", "kiro_crew.dashboard.handlers.work_grant_mcp"
    )

    outcome = await resume_slot_from_history(state, name=slot.key, history_key=key)

    assert outcome.refusal is None and outcome.slot is not None
    assert [m["content"] for m in outcome.slot.messages] == ["m0", "m1"]
    assert trips == []


def test_off_a_throttle_retry_sleeps_in_the_turn_and_reports_to_no_budget(monkeypatch, tripwire):
    """Main's arm: one shared delay keyed on the slot, and no agent budget hears it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_runner

    trips = tripwire("kiro_crew.dashboard.chat_recovery_fabric")
    calls: list[tuple] = []
    slept: list[float] = []

    def delay(exc, local, **kwargs):
        calls.append(tuple(sorted(kwargs)))
        return 0.25

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(chat_runner, "_shared_dependency_delay", delay)
    monkeypatch.setattr(chat_runner, "_recovery_delay", sleep)
    monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda slot: True)
    slot = SimpleNamespace(
        key="chat-1-1",
        _transient_5xx_retries=0,
        _transient_ladder_started=0.0,
        _turn_retries={},
        purge_chunks=lambda: None,
    )
    turn = SimpleNamespace(
        _is_synthetic=False,
        _message_without_merge_cards="go",
        _msg="go",
        _prompt_depth=0,
        client=None,
        slot=slot,
        session_key="dashboard:chat-1-1",
        state=None,
    )
    asyncio.run(chat_runner._on_acp_transient_retry(turn, RuntimeError("429")))
    # MAIN_BASE: one delay with main's keyword only; this suppressed requeue sleeps none.
    assert calls == [("slot_key",)] and slept == []
    assert trips == []


def test_off_a_dispatched_workers_throttle_retry_sleeps_in_the_turn(monkeypatch, tripwire):
    """A bound worker's retry: main sleeps ``_recovery_delay`` in the turn; nothing holds it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import session_ledger, work_ledger
    from kiro_crew.dashboard import chat_runner

    key = "dashboard:chat-2-2"
    # A slot the fabric's hold would take: the work-item binding file of a dispatched worker.
    bound = work_ledger.binding_path(session_ledger.ledger_key(key))
    bound.parent.mkdir(parents=True, exist_ok=True)
    bound.write_text("{}", encoding="utf-8")
    trips = tripwire(
        "kiro_crew.dashboard.chat_recovery_fabric", "kiro_crew.dashboard.worker_recovery"
    )
    slept: list[float] = []
    rows: list[str] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(chat_runner, "_shared_dependency_delay", lambda exc, local, **kw: 0.25)
    monkeypatch.setattr(chat_runner, "_recovery_delay", sleep)
    # Not stopped before the wait; a Stop after it, so the turn ends without a re-send.
    monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda slot: bool(slept))
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: False)
    slot = SimpleNamespace(
        key="chat-2-2",
        messages=[],
        append=lambda role, text, *a, meta=None: rows.append((meta or {}).get("kind", role)),
        _transient_5xx_retries=0,
        _transient_ladder_started=0.0,
        _turn_retries={},
        purge_chunks=lambda: None,
    )
    turn = SimpleNamespace(
        _is_synthetic=False,
        _message_without_merge_cards="go",
        _msg="go",
        _prompt_depth=0,
        client=None,
        slot=slot,
        session_key=key,
        state=None,
    )
    asyncio.run(chat_runner._on_acp_transient_retry(turn, RuntimeError("429")))
    # MAIN_BASE: the retrying row, one in-turn sleep of the shared delay, the give-up row.
    assert slept == [0.25]
    assert rows == ["transient_retry", "error"]
    assert trips == []


# ── first claim of a fresh slot, and the ask wait ─────────────────────────────


@pytest.mark.asyncio
async def test_off_a_marked_fresh_slot_still_lists_the_store(crew_store, monkeypatch):  # noqa: F811
    """Main lists the crew log store on a slot's first claim, whatever marks it carries."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from test_crew_log_previous_latch import SLOT, _Sessions

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.state import _ChatSlot

    calls: list[str] = []
    real = chat_runner.crew_log_emit.slot_previous_store

    def listing(slot: str):
        calls.append(slot)
        return real(slot)

    monkeypatch.setattr(chat_runner.crew_log_emit, "slot_previous_store", listing)
    slot = _ChatSlot(SLOT)
    # The mint mark and its answered latch, read only with the switch on (main's slot
    # class has no such attributes, so on MAIN_BASE the slot simply carries none).
    for attr, value in (
        ("_crew_log_fresh", True),
        ("_crew_log_fresh_answered", True),
        ("_crew_log_previous_undecided", False),
    ):
        with contextlib.suppress(AttributeError):
            setattr(slot, attr, value)
    await chat_runner._slot_predecessor_store(_Sessions(""), slot, SLOT)
    assert calls == [SLOT]


def test_off_pool_call_hands_back_the_function_it_was_given(monkeypatch, tripwire):
    """A new name (main has none): off, timing on, it returns its argument untouched."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import turn_timing

    monkeypatch.setattr(turn_timing, "ENABLED", True)
    trips = tripwire("kiro_crew.turn_timing_fabric", "kiro_crew.turn_timing_probe")

    def work() -> str:
        return "done"

    assert turn_timing.pool_call(work) is work
    assert trips == []


# ── the seams no harness reaches here: their off code is main's ───────────────


class _FoldOff(ast.NodeTransformer):
    """``runtime_fabric_on()`` read as False, and the boolean shapes around it."""

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id == "runtime_fabric_on":
            return ast.Constant(False)
        return node

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.And) and any(
            isinstance(v, ast.Constant) and v.value is False for v in node.values
        ):
            return ast.Constant(False)
        return node

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Constant):
            return ast.Constant(not node.operand.value)
        return node

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.test, ast.Constant):
            return node.body if node.test.value else node.orelse
        return node


def _canon(node: ast.AST) -> str:
    """``rf_switch_guards._canon`` of *node*: its tree spelled the same on every Python,
    which ``ast.unparse`` text is not (before 3.12.9 it quotes some f-strings otherwise)."""
    if "rf_switch_guards" not in sys.modules:
        path = Path(__file__).resolve().parents[1] / "scripts" / "rf_switch_guards.py"
        spec = importlib.util.spec_from_file_location("rf_switch_guards", path)
        assert spec is not None and spec.loader is not None
        sys.modules["rf_switch_guards"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules["rf_switch_guards"])
    return sys.modules["rf_switch_guards"]._canon(node)


def _off_projection(source: str, name: str, drop: Callable[[ast.stmt], bool]) -> str:
    """The function *name* with the switch off, as :func:`_canon` spells it: the read
    folded to False, dead branches, docstrings and the switch import dropped, then the
    statements *drop* names."""

    def prune(body: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for stmt in body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == "kiro_crew.edition_locks":
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue
            if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Constant):
                out += prune(stmt.body if stmt.test.value else stmt.orelse)
                continue
            if drop(stmt):
                continue
            for field in ("body", "orelse", "finalbody"):
                if isinstance(getattr(stmt, field, None), list):
                    setattr(stmt, field, prune(getattr(stmt, field)))
            for handler in getattr(stmt, "handlers", ()):
                handler.body = prune(handler.body)
            out.append(stmt)
        return out

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            node = _FoldOff().visit(node)
            node.body = prune(node.body)
            return _canon(node)
    raise AssertionError(f"{name} not found")


def _keep(_stmt: ast.stmt) -> bool:
    return False


def _timing_point(stmt: ast.stmt) -> bool:
    """``turn_timing.lap``/``lap_start`` and the fabric's ``pre_claim_*`` marks through
    ``turn_timing.fabric_mark``: each a no-op off (``test_turn_timing.py``)."""
    call = stmt.value if isinstance(stmt, ast.Expr) else None
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
        return False
    owner = call.func.value
    if not (isinstance(owner, ast.Name) and owner.id == "turn_timing"):
        return False
    return call.func.attr in ("lap", "lap_start", "fabric_mark")


def _other_lanes_boot_lines(stmt: ast.stmt) -> bool:
    """Two lines of other lanes in ``start_dashboard``, each main's value off: the listen
    backlog seam (``agent_ipc.fabric_backlog()`` is ``{}`` off) and the tab-index warm (returns
    at its first line off)."""
    text = ast.unparse(stmt)
    if text == "_kick_tab_index_warm(state)":
        return True
    if "agent_ipc.fabric_backlog()" in text:
        for call in ast.walk(stmt):
            if isinstance(call, ast.Call):
                call.keywords = [k for k in call.keywords if "fabric_backlog" not in ast.unparse(k)]
    return False


#: sha256 of main's function at MAIN_BASE through ``_off_projection`` with the
#: same drop. Where the tree holds another main (CI's merge into main, a merge of main past
#: MAIN_BASE), main's function there is projected instead.
_MAIN_OFF_DIGESTS = {
    ("dashboard/chat_turn/turn_admission.py", "_turn_admit"): (
        "fb11e9705c3254ae284fb733cc8f564f0ca24d06027b945a13b68c0d2c3611d5",
        _timing_point,
    ),
    ("dashboard/chat_turn/turn_failures.py", "_on_acp_error_card"): (
        "22975767fa970286c040a01ffbc5e9f82390260d06f8d322392de3e68ca03333",
        _keep,
    ),
    ("dashboard/chat_turn/turn_failures.py", "_on_error"): (
        "5d8bd18b4a76f2b2a1fb56675db5e772196e2a4c10769bc8732306d221e4dd97",
        _keep,
    ),
    ("dashboard/server.py", "start_dashboard"): (
        "82bd052692854bb1768bd4428e1dca386ca22eea8142a9a6181a8f673797b15d",
        _other_lanes_boot_lines,
    ),
}


@pytest.mark.parametrize(
    "path, name", sorted(_MAIN_OFF_DIGESTS), ids=[n for _, n in sorted(_MAIN_OFF_DIGESTS)]
)
def test_off_the_code_of_a_seam_without_a_harness_is_mains(path, name):
    """Queueing (``_turn_admit``) and the two failure arms carry main's lines off."""
    from runtime_fabric_main_parent import main_file, main_parent, static_pin

    import kiro_crew

    digest, drop = _MAIN_OFF_DIGESTS[(path, name)]
    source = (Path(kiro_crew.__file__).parent / path).read_text(encoding="utf-8")
    got = hashlib.sha256(_off_projection(source, name, drop).encode()).hexdigest()
    rev = main_parent()
    if rev is not None:
        mains = main_file(rev, f"src/kiro_crew/{path}").decode("utf-8")
        digest = hashlib.sha256(_off_projection(mains, name, drop).encode()).hexdigest()
    else:
        digest = static_pin(got, digest, f"{path}:{name} off digest")
    assert got == digest, (
        f"{path}:{name} with the switch off is no longer main {rev or 'c0e3a653c34b'}'s "
        "function. "
        "If this branch changed it, put main's lines back on the off path. If main "
        "changed it, recompute main's digest: run _off_projection on main's file with "
        "the same drop and paste the sha256 into _MAIN_OFF_DIGESTS."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "record, asked", [("subagent:run-1", False), ("dashboard:chat-1", True), (None, True)]
)
async def test_a_history_resume_leaves_a_kept_sub_agents_grant(monkeypatch, record, asked) -> None:
    """Its parent granted the server with ``spawn_continue``; no work item is behind it."""
    from kiro_crew.dashboard import chat_resume_fabric
    from kiro_crew.dashboard.handlers import work_grant_mcp

    dropped: list[Any] = []
    monkeypatch.setattr(
        work_grant_mcp, "drop_closed_grant", lambda _name, key: dropped.append(key) or True
    )
    await chat_resume_fabric.restore_hop({}, "chat-1", record)
    assert dropped == ([record] if asked else [])
