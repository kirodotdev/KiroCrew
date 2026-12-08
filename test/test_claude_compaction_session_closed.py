"""A claude session closed or replaced while its automatic ``/compact`` runs is not a
failed compaction.

The claude arm of ``CompactionCoordinator._compact_session`` keeps the session and
calls ``provider.compact()``. Closing the session meanwhile (a tab close, a Bot's
``session_close``) pops it and shuts its provider down, and a reset with a respawn or
an agent switch puts another session under the key; either way ``compact()`` ends
with an error that belongs to a session the key does not hold now. The in-place arm
already ends quietly when the session is gone (``test_compaction_session_closed.py``);
the claude arm must too: no "Auto-compact failed" callback, no failed compaction
counted, no ERROR traceback, no failure cooldown and no reinjection mark left on the
key for its next session. A ``compact()`` that really fails or times out on the live
claude session still reports, counts and cools down. A user Stop still settles
``cancelled`` (``test_compaction_stop_declined_claude_and_restart.py``).

``compact()`` ends when the test opens its gate, so no clock is waited on; a timeout
is driven as the ``TimeoutError`` the compaction's wait raises.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.metrics.events import CONTEXT_COMPACTIONS
from kiro_crew.session import SessionManager
from kiro_crew.session_map import COMPACTED_FLAG
from kiro_crew.testing.wait import async_wait_until, await_until

KEY = "dashboard:claude-chat-1"
CLAUDE_CAPABILITIES = capabilities_for(ACP_BACKEND_CLAUDE)
LOGGER = "kiro_crew.session"


class _Providers:
    """Claude-shaped providers whose ``compact()`` raises *error* once its gate opens."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.gates: list[asyncio.Event] = []
        self.entered: list[asyncio.Event] = []
        self.shutdowns: list[int] = []

    def __call__(self, session_key=None, agent=None, channel_id=None, **kwargs):
        index = len(self.gates)
        gate = asyncio.Event()
        entered = asyncio.Event()
        self.gates.append(gate)
        self.entered.append(entered)
        alive = [True]

        async def compact(*_a, **_k) -> None:
            entered.set()
            await gate.wait()
            raise self.error

        async def shutdown() -> None:
            self.shutdowns.append(index)
            alive[0] = False

        m = AsyncMock()
        m.capabilities = CLAUDE_CAPABILITIES
        m.cwd = ""
        m.disown_work_dir = MagicMock()
        m.memory_mode = "persistent"
        m.is_process_alive = lambda: alive[0]
        m.context_usage_pct = lambda: 0.0
        m.context_window_tokens = lambda: 0
        m.has_active_turn = lambda: False
        m.runtime_abort_target = lambda: None
        m.compact = AsyncMock(side_effect=compact)
        m.shutdown = AsyncMock(side_effect=shutdown)
        return m


async def _compacting(monkeypatch, error: BaseException):
    """A claude session under KEY with its compaction started and inside ``compact()``."""
    counted: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.session_compaction.emit_counter",
        lambda name, labels: counted.append(labels) if name == CONTEXT_COMPACTIONS else None,
    )
    providers = _Providers(error)
    mgr = SessionManager(KiroCrewConfig(), provider_factory=providers)
    await mgr.get_or_create(KEY)
    key = mgr._fold_key(KEY)
    mgr.release(key)
    notices: list[tuple[bool, str]] = []

    async def _cb(key, pct, *, success, outcome="compacted", method="native"):
        notices.append((success, outcome))

    mgr.set_compact_callback(_cb)
    compacted = mgr._sessions[key]
    mgr._compaction._set_compacting(key, True)
    task = asyncio.ensure_future(mgr._compact_session(key, 85.0))
    await async_wait_until(providers.entered[0].is_set, describe=lambda: "claude /compact runs")
    return mgr, key, providers, task, compacted, counted, notices


async def _replace(mgr: SessionManager, key: str) -> None:
    """A reset with a respawn: the session leaves the key and a new one takes it."""
    await mgr.remove(KEY)
    await mgr.get_or_create(KEY)
    mgr.release(key)


def _errors(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno >= logging.ERROR
    ]


@pytest.mark.parametrize(
    ("error", "replaced"),
    [
        pytest.param(RuntimeError("Runtime died while compacting"), False, id="closed"),
        pytest.param(RuntimeError("Runtime died while compacting"), True, id="replaced"),
        pytest.param(asyncio.TimeoutError(), False, id="timeout-closed"),
        pytest.param(asyncio.TimeoutError(), True, id="timeout-replaced"),
    ],
)
@pytest.mark.asyncio
async def test_a_claude_session_that_left_during_compact_ends_quietly(
    monkeypatch, caplog, error, replaced
):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    mgr, key, providers, task, compacted, counted, notices = await _compacting(monkeypatch, error)
    if replaced:
        await _replace(mgr, key)
        assert mgr._sessions[key] is not compacted
    else:
        await mgr.remove(KEY)
    providers.gates[0].set()

    outcome = await await_until(task, what="compact_session ended")
    assert outcome == "absent"
    assert notices == [], f"a close is not a failed compaction; callbacks: {notices}"
    assert counted == [], f"a close is not a compaction, failed or otherwise; counted: {counted}"
    assert _errors(caplog) == []
    assert (
        key not in mgr._compaction.state.cooldown_until
    ), "no failure cooldown may be left on the key for its next session"
    assert compacted.needs_context_reinjection is not True
    assert mgr._session_map.get_flag(key, COMPACTED_FLAG) is not True
    assert providers.shutdowns == [0], "the session that left is shut down once, by its teardown"
    await mgr.close_all()


class _GatedBudget:
    """``asyncio`` as ``session_compaction`` sees it, with ``wait_for``'s budget running
    out when the test opens :attr:`expired` instead of on a clock."""

    def __init__(self) -> None:
        self.expired = asyncio.Event()

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    async def wait_for(self, aw, timeout=None):
        inner = asyncio.ensure_future(aw)
        expired = asyncio.ensure_future(self.expired.wait())
        await asyncio.wait({inner, expired}, return_when=asyncio.FIRST_COMPLETED)
        expired.cancel()
        if inner.done():
            return inner.result()
        inner.cancel()
        await asyncio.gather(inner, return_exceptions=True)
        raise asyncio.TimeoutError


@pytest.mark.parametrize("replaced", [False, True], ids=["closed", "replaced"])
@pytest.mark.asyncio
async def test_a_claude_session_that_left_while_compaction_waited_for_its_turn_ends_quietly(
    monkeypatch, caplog, replaced
):
    """A session that leaves while the compaction waits behind a live turn hands the
    waiting compaction its permit, so ``/compact`` starts on the session the key no
    longer holds; the shared budget running out there is not a failed compaction."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    budget = _GatedBudget()
    monkeypatch.setattr("kiro_crew.session_compaction.asyncio", budget)
    counted: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.session_compaction.emit_counter",
        lambda name, labels: counted.append(labels) if name == CONTEXT_COMPACTIONS else None,
    )
    providers = _Providers(RuntimeError("unused"))
    mgr = SessionManager(KiroCrewConfig(), provider_factory=providers)
    await mgr.get_or_create(KEY)  # the live turn: its permit stays held
    key = mgr._fold_key(KEY)
    notices: list[tuple[bool, str]] = []

    async def _cb(key, pct, *, success, outcome="compacted", method="native"):
        notices.append((success, outcome))

    mgr.set_compact_callback(_cb)
    compacted = mgr._sessions[key]
    mgr._compaction._set_compacting(key, True)
    task = asyncio.ensure_future(mgr._compact_session(key, 85.0))
    await async_wait_until(
        lambda: bool(getattr(compacted.semaphore, "_waiters", None)),
        describe=lambda: "the compaction waits for the live turn's permit",
    )
    if replaced:
        await _replace(mgr, key)
        assert mgr._sessions[key] is not compacted
    else:
        await mgr.remove(KEY)
    budget.expired.set()

    outcome = await await_until(task, what="compact_session ended")
    assert outcome == "absent"
    assert providers.entered[0].is_set(), "the close hands the waiting compaction the permit"
    assert notices == [], f"a close is not a failed compaction; callbacks: {notices}"
    assert counted == []
    assert _errors(caplog) == []
    assert key not in mgr._compaction.state.cooldown_until
    assert compacted.needs_context_reinjection is not True
    await mgr.close_all()


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(RuntimeError("compact failed"), id="raises"),
        pytest.param(asyncio.TimeoutError(), id="timeout"),
    ],
)
@pytest.mark.asyncio
async def test_a_real_claude_compact_failure_still_reports(monkeypatch, caplog, error):
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    mgr, key, providers, task, compacted, counted, notices = await _compacting(monkeypatch, error)
    providers.gates[0].set()

    outcome = await await_until(task, what="compact_session ended")
    assert outcome == "failed"
    assert notices == [(False, "compacted")]
    assert counted == [{"success": False, "trigger": "threshold"}]
    assert len(_errors(caplog)) == 1
    assert key in mgr._compaction.state.cooldown_until
    assert mgr._sessions[key] is compacted, "a failed claude compaction keeps the session"
    timed_out = isinstance(error, asyncio.TimeoutError)
    assert compacted.needs_context_reinjection is timed_out
    assert (mgr._session_map.get_flag(key, COMPACTED_FLAG) is True) is timed_out
    await mgr.close_all()
