"""A loop's own cycle that meets a spent usage limit charges the whole failure streak.

A spent usage limit (``AcpError.usage_limit``) fails every cycle the same way until it
resets. Charged as one ordinary failed cycle, a 300 s loop spent four more turns, about
twenty minutes, on the same refusal before the five-cycle stand-down; the service now
charges such a cycle to the threshold (``notify_cycle_failed(spent_limit=True)``) and the
loop stands down before its next cycle. A limit that names its reset is not charged at
all: the fire path holds the loop's wakes until it. The service side and the gate are pinned in
``test_autonudge_cycle_failures.py``; this file pins the runner's own call site: the
terminal ``AcpError`` arm passes the tag through. It drives ``_run_chat`` on the slot and
state builders in ``recovery_l1_chat_runner_helpers.py``.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest
from recovery_l1_chat_runner_helpers import _l1_state, _RecordingSlot

from kiro_crew.acp.client import AcpError
from kiro_crew.dashboard.chat import _run_chat


class _RecordingNudgeSvc:
    """Records each ``notify_cycle_failed`` call with its ``spent_limit`` flag.

    Patched in as ``kiro_crew.autonudge.get_instance``'s return value, which is what
    ``_note_cycle_failure`` resolves at call time.
    """

    def __init__(self) -> None:
        self.charges: list[tuple[str, str, int, bool]] = []
        self.waits: list[tuple[str, str, int]] = []

    async def notify_cycle_failed(
        self,
        slot_key: str,
        *,
        loop_id: str,
        expected_generation: int,
        spent_limit: bool = False,
        known_reset: bool = False,
    ) -> None:
        if known_reset:
            self.waits.append((slot_key, loop_id, expected_generation))
            return
        self.charges.append((slot_key, loop_id, expected_generation, spent_limit))

    def __getattr__(self, _name: str):
        # The AcpError arm touches other service accessors in passing; only
        # notify_cycle_failed matters here, so the rest answer inertly.
        return MagicMock()


async def _run_cycle(tmp_path, slot_key: str, exc: AcpError) -> _RecordingNudgeSvc:
    """Run one self-wake cycle of loop ``loop-1`` (generation 3) that dies on *exc*."""
    state, client = _l1_state(tmp_path)
    client.last_infra_error = None

    def _raise(_message, *_a, **_kw):
        raise exc

    client.stream = MagicMock(side_effect=_raise)
    svc = _RecordingNudgeSvc()
    slot = _RecordingSlot(slot_key)
    with (
        patch("kiro_crew.dashboard.chat.sel") as mock_sel,
        patch("kiro_crew.autonudge.get_instance", return_value=svc),
    ):
        mock_sel.return_value = MagicMock()
        await _run_chat(
            state,
            slot,
            "[auto-nudge cycle 7] check the PR",
            _directive_self_wake=True,
            _directive_loop_id="loop-1",
            _directive_loop_gen=3,
        )
        if slot.task:
            await slot.task
    return svc


@pytest.mark.asyncio
async def test_a_spent_usage_limit_in_the_acp_error_arm_charges_the_whole_streak(tmp_path):
    exc = AcpError("The monthly usage limit has been reached.", transient=False)
    exc.usage_limit = True

    svc = await _run_cycle(tmp_path, "chat-1-spent-limit", exc)

    assert svc.charges == [("chat-1-spent-limit", "loop-1", 3, True)]


@pytest.mark.asyncio
async def test_a_plain_terminal_acp_error_is_not_charged_as_a_spent_limit(tmp_path):
    """The contrast: the same arm, the same loop, an error with no ``usage_limit``
    tag charges one ordinary failed cycle."""
    exc = AcpError("the backend died after the turn dispatched", transient=False)

    svc = await _run_cycle(tmp_path, "chat-1-plain", exc)

    assert svc.charges == [("chat-1-plain", "loop-1", 3, False)]


@pytest.mark.asyncio
async def test_a_spent_usage_limit_that_names_its_reset_is_not_charged(tmp_path):
    """A limit whose reset is known is a wait, not a fault. The fire path holds
    the loop's wakes until the reset, so charging it would only stand the loop down
    before the reset it is waiting for."""
    exc = AcpError("You've hit your limit · resets in 2 hours", transient=False)
    exc.usage_limit = True
    exc.usage_limit_reset_at = time.time() + 2 * 3600

    svc = await _run_cycle(tmp_path, "chat-1-limit-reset", exc)

    assert svc.charges == []
    assert svc.waits == [("chat-1-limit-reset", "loop-1", 3)]


@pytest.mark.asyncio
async def test_a_reset_that_passed_while_the_turn_ended_is_still_a_wait(tmp_path):
    """The reset can pass between the limit and the report; the cycle still met a wait,
    so it is reported as one and never charged the stand-down streak."""
    exc = AcpError("You've hit your limit · resets at 5:50pm", transient=False)
    exc.usage_limit = True
    exc.usage_limit_reset_at = time.time() - 1

    svc = await _run_cycle(tmp_path, "chat-1-just-reset", exc)

    assert svc.charges == []
    assert svc.waits == [("chat-1-just-reset", "loop-1", 3)]
