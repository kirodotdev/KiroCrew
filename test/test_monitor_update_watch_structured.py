"""``monitor_update`` with ``watch`` on a structured watch is refused, not answered "updated".

A structured watch (``monitor_watch``) has no prompt-loop subject to retarget, so the
applier refuses the other prompt-loop-only fields (``message``, ``max_cycles``,
``active``, ``banner``, ``judge``). ``watch`` is the same kind of field: the applier
never reads it on this path, so a patch carrying it must be refused whole rather than
reported as applied.

Drives the real directive applier and the real ``AutoNudgeService``.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.monitoring.models import MonitorBudgets

_PR = "https://github.com/example/project/pull/12"


async def _armed(tmp_path):
    service = AutoNudgeService(base_dir=tmp_path)
    loop = await service.add_monitor(
        slot_key="chat-1",
        kind="github_pull_request",
        target=_PR,
        objective="review_ready",
        cadence_secs=600,
        budgets=MonitorBudgets(max_runtime_secs=4 * 3600),
        now=time.time(),
    )
    return service, loop


async def _apply(service, fields):
    state = SimpleNamespace(
        _slots={"chat-1": SimpleNamespace(workspace="default", is_closing=False)},
        sessions=None,
        channel_transports={},
    )
    slot = SimpleNamespace(key="chat-1", _app="")
    with (
        patch("kiro_crew.autonudge.get_instance", return_value=service),
        patch("kiro_crew.autonudge_authz.sel", return_value=MagicMock()),
    ):
        return await apply_session_directive(
            state, slot, "dashboard:chat-1", "monitor_update", {"patch": fields}
        )


def _shape(loop):
    m = loop.monitor
    return (m.kind, m.target, m.config_generation, m.cadence_secs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [{"watch": "work-ledger"}, {"watch": "work-ledger", "idle_secs": 300}],
    ids=["watch", "watch-and-interval"],
)
async def test_watch_patch_on_a_structured_watch_is_refused(tmp_path, fields):
    service, loop = await _armed(tmp_path)
    try:
        before = _shape(loop)
        reply = await _apply(service, fields)
        assert reply.startswith("monitor_update cannot apply legacy fields"), reply
        assert reply.endswith("watch"), reply
        assert _shape(loop) == before
        assert loop.active is True
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_interval_alone_still_applies(tmp_path):
    service, loop = await _armed(tmp_path)
    try:
        reply = await _apply(service, {"idle_secs": 300})
        assert reply.endswith("updated on this session."), reply
        assert loop.monitor.cadence_secs == 300
    finally:
        service.stop()
