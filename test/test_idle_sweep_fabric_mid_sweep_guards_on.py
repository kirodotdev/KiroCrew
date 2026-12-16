"""The two mid-sweep re-checks of ``idle_sweep_fabric.expire_idle``, each by itself.

Both guards sit after the sub-agent probe's await, before any side effect. What a
later guard still catches is only the reset: ``reset`` declines on a replaced
session (``expect_session``) and on an injection (``skip_if_injecting``), so the
session survives either way. What only these two guards stop is the act BEFORE the
reset: ``on_session_expire`` consolidates the transcript, and a ``reset`` call is
made at all. So each test asserts the session is left running, ``reset`` is never
asked and ``on_session_expire`` never fires, with the interleaving staged for real:

- a closed tab's session whose key is taken by a NEW session while the probe awaits;
- a completion injection that begins while the probe awaits.

Each runs on the idle axis and on the orphan axis, with the fabric on (the
sweep copy these guards live in).
"""

from __future__ import annotations

import asyncio
import logging
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager

KEY = "cron:nightly"


@pytest.fixture(autouse=True)
def _fabric(runtime_fabric_on) -> None:
    return None


def _provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.context_usage_pct = lambda: 0.0
        m.has_active_turn = lambda: False
        return m

    return factory


async def _swept_session(axis: str) -> tuple[SessionManager, object]:
    """A released session under KEY that the sweep elects on *axis*."""
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 9999
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    await mgr.get_or_create(KEY)
    mgr.release(KEY)
    if axis == "idle":
        mgr._sessions[KEY].last_used = time.monotonic() - 10_000
    else:
        mgr.set_active_dashboard_slots({KEY})
        mgr.set_active_dashboard_slots(set())  # its tab closed
    mgr.on_session_expire = MagicMock()
    mgr.reset = AsyncMock(wraps=mgr.reset)  # type: ignore[method-assign]
    return mgr, mgr._sessions[KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("axis", ["idle", "orphan"])
async def test_a_session_replaced_during_the_probe_is_left_alone(axis, caplog) -> None:
    mgr, judged = await _swept_session(axis)

    newcomer: list[object] = []

    async def replace_the_session(key):
        await asyncio.sleep(0)
        mgr._sessions.pop(key)
        await mgr.get_or_create(key)  # a new incarnation takes the key ...
        mgr.release(key)  # ... and is between turns, so no other guard sees it
        newcomer.append(mgr._sessions[key])
        return False

    mgr._has_attached_subagents = replace_the_session  # type: ignore[method-assign]
    with caplog.at_level(logging.INFO):
        await mgr._expire_idle(1 if axis == "idle" else 9999)

    assert newcomer[0] is not judged
    assert (
        mgr._sessions[KEY] is newcomer[0]
    ), "the newcomer lost its session to its predecessor's verdict"
    mgr.reset.assert_not_awaited()
    mgr.on_session_expire.assert_not_called()
    assert any("changed hands mid-sweep - left running" in m for m in caplog.messages)
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("axis", ["idle", "orphan"])
async def test_an_injection_beginning_during_the_probe_is_left_alone(axis, caplog) -> None:
    mgr, _ = await _swept_session(axis)
    injecting = {KEY: 0}
    mgr.set_injection_probe(lambda k: injecting.get(k, 0) > 0)

    async def probe_then_inject(key):
        await asyncio.sleep(0)
        injecting[key] = 1  # the gateway commits a turn to it mid-await
        return False

    mgr._has_attached_subagents = probe_then_inject  # type: ignore[method-assign]
    with caplog.at_level(logging.INFO):
        await mgr._expire_idle(1 if axis == "idle" else 9999)

    assert KEY in mgr._sessions
    mgr.reset.assert_not_awaited()
    mgr.on_session_expire.assert_not_called()
    assert any("began an injection mid-sweep - left running" in m for m in caplog.messages)
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("axis", ["idle", "orphan"])
async def test_without_either_interleaving_the_same_session_is_expired(axis) -> None:
    """The control: the two tests above are red for their guard, not for the setup."""
    mgr, _ = await _swept_session(axis)

    await mgr._expire_idle(1 if axis == "idle" else 9999)

    mgr.reset.assert_awaited_once()
    mgr.on_session_expire.assert_called_once_with(KEY)
    assert KEY not in mgr._sessions
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_orphan_whose_reset_declines_gets_its_slot_claim_back() -> None:
    """The claim is released before the reset; a reset that declines (a turn took the
    permit) leaves the SAME session registered, so its claim goes back: otherwise it
    leaves the closed-tab axis for good and holds its runtime until the idle clock."""
    mgr, _ = await _swept_session("orphan")
    mgr.reset = AsyncMock(return_value=False)  # type: ignore[method-assign]

    await mgr._expire_idle(9999)

    assert KEY in mgr._sessions
    assert KEY in mgr._cleanup_boundary().state.slot_owned_keys
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_orphan_whose_key_changed_hands_during_the_reset_is_not_handed_its_claim() -> None:
    mgr, _ = await _swept_session("orphan")

    async def declines_after_the_key_is_taken(key, **kwargs):
        mgr._sessions.pop(key)
        await mgr.get_or_create(key)
        mgr.release(key)
        return False

    mgr.reset = AsyncMock(side_effect=declines_after_the_key_is_taken)  # type: ignore[method-assign]

    await mgr._expire_idle(9999)

    assert KEY in mgr._sessions
    assert (
        KEY not in mgr._cleanup_boundary().state.slot_owned_keys
    ), "the newcomer inherited a claim"
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("axis", ["idle", "orphan"])
async def test_a_pending_injection_is_named_before_the_subagent_probe_runs(axis, caplog) -> None:
    """The first check answers for an injection already in flight, with its own line;
    the sub-agent wrapper would also keep the session, but under another reason."""
    mgr, _ = await _swept_session(axis)
    mgr.set_injection_probe(lambda k: True)
    with caplog.at_level(logging.INFO):
        await mgr._expire_idle(1 if axis == "idle" else 9999)

    assert KEY in mgr._sessions
    mgr.reset.assert_not_awaited()
    assert any("has a completion injection in flight - left running" in m for m in caplog.messages)
    assert not any("still has sub-agent work" in m for m in caplog.messages)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_idle_session_replaced_during_the_probe_keeps_the_slot_claim() -> None:
    """Only the orphan path discards the claim of a key that changed hands: an idle
    candidate's key still has its slot, so the claim describes that slot."""
    mgr, _ = await _swept_session("idle")
    claims = mgr._cleanup_boundary().state.slot_owned_keys
    claims.add(KEY)

    async def replace_the_session(key):
        await asyncio.sleep(0)
        mgr._sessions.pop(key)
        await mgr.get_or_create(key)
        mgr.release(key)
        return False

    mgr._has_attached_subagents = replace_the_session  # type: ignore[method-assign]

    await mgr._expire_idle(1)

    mgr.reset.assert_not_awaited()
    assert KEY in claims, "an idle sweep discarded a slot claim it never released"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_idle_session_whose_reset_declines_gets_no_slot_claim() -> None:
    """The put-back is for the orphan path, which released the claim. An idle reset
    that declines must not CREATE one: that would put a cron fire on the orphan axis."""
    mgr, _ = await _swept_session("idle")
    mgr.reset = AsyncMock(return_value=False)  # type: ignore[method-assign]
    claims = mgr._cleanup_boundary().state.slot_owned_keys
    assert KEY not in claims

    await mgr._expire_idle(1)

    mgr.reset.assert_awaited_once()
    assert KEY in mgr._sessions
    assert KEY not in claims, "a declined idle reset created a slot claim"
    await mgr.close_all()
