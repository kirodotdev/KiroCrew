"""Mutation pins for the MCP gateway daemon's admission lines that no test fully held.

Eight lines in ``kiro_crew.mcp_gateway.admission`` and ``kiro_crew.mcp_gateway.host_budget``
were measured against every test that executes them and every test that scans the daemon's
source. One of them carries an invariant that no other test holds: ``Admission.close``'s
``self.budget.release_all()``, the drain's drop of every host charge. Its deletion leaves
green every test that executes it, because the charges those tests take are all followed by
a reap watcher, and cancelling a reap watcher releases its charge on its own. A fallback
exec's charge has no reap watcher: the connection that caused the exec holds it until the
stub hangs up. ``run_gatewayd`` closes admission FIRST on shutdown and then keeps serving the
open connections through the drain, so without the line the closed daemon goes on counting
that exec on the host budget and reporting it on the ``stats`` frame until that connection
ends (the stub hangs up, or the drain cancels it).

Per pinned line, what no existing test held on the base:

- ``Admission.close``'s ``self.budget.release_all()``: the deletion (the line is a single
  call, so its deletion is also its loosening).

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to red
under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- the drained budget reads zero on the ``stats`` frame, and
   the connection's own release afterwards changes nothing.

The class below carries two of them, because the line's deletion IS its loosening. Lines
whose mutations an existing test already reds are left to that test, and a line that is
redundant with a guard beside it, reached by no product caller, or inert is left out. The
counts are in the PR description.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_mcp_gateway_spawn_gate import (  # noqa: F401 -- fixtures are requested by name
    _admission,
    _await_state,
    _fake_pool,
    _FakeWriter,
    _handle,
    _isolate_module_globals,
    _register_frame,
    _ScriptedReader,
    _within_ceiling,
    peer_ok,
)

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.host_budget import HostCharge


def _empty(snapshot: dict[str, Any]) -> bool:
    return snapshot["procs"] == 0 and snapshot["charges"] == 0 and snapshot["by_kind"] == {}


class TestADrainDropsAChargeNoReaperHolds:
    """``Admission.close``'s ``self.budget.release_all()``.

    A ``compat`` rejection with ``fallback`` charges the stub's per-session exec to the
    host budget and holds that charge until the connection ends; no reap watcher
    follows it. Reached by ``run_gatewayd``'s shutdown, which awaits ``admission.close()``
    before it drains the connections still open.

    - deleted (also the loosening): the drained daemon keeps the exec's charge, so the
      ``stats`` frame served during the drain still reports a process, and the charge stays
      counted until that connection ends;
    - healthy: the charge is released by the drain, the ``stats`` frame reads an empty
      budget, and the connection's own release on hangup changes nothing, not even a
      charge reserved after the drain began.
    """

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("peer_ok")
    async def test_a_drain_drops_the_fallback_charge_an_open_connection_holds(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            gw, "_acquire_backend", AsyncMock(side_effect=gw._TargetUnknown("no target mapping"))
        )
        admission = _admission(max_procs=4)
        reserved: list[HostCharge] = []
        reserve = admission.budget.reserve

        def _spy(**kw: Any) -> HostCharge:
            reserved.append(reserve(**kw))
            return reserved[-1]

        monkeypatch.setattr(admission.budget, "reserve", _spy)
        hangup = asyncio.Event()
        reader = _ScriptedReader(
            _register_frame(), {"type": "ensure_backend", "wait_budget_secs": 600}, hangup
        )
        writer = _FakeWriter()
        task = asyncio.create_task(_handle(reader, writer, _fake_pool(), admission))
        await _await_state(lambda: len(writer.writes) >= 2, "the compat rejection written")
        assert writer.frames()[1]["fallback"] is True
        (charge,) = reserved
        assert charge.kind == "fallback" and admission.budget.procs_in_use == 1

        await admission.close()

        assert charge.released, "the drain releases the exec's charge"
        assert _empty(admission.budget.snapshot()), admission.budget.snapshot()
        stats = _FakeWriter()
        await _handle(_ScriptedReader({"type": "stats"}), stats, _fake_pool(), admission)
        (frame,) = stats.frames()
        assert frame["admission"]["spawn_gate"]["closed"] is True
        assert _empty(frame["admission"]["host_budget"]), frame["admission"]["host_budget"]
        assert not task.done(), "the connection is still open during the drain"

        later = admission.budget.reserve(label="after-close", kind="fallback")
        hangup.set()
        await _within_ceiling(task, "the handler ending on the hangup")
        assert not later.released and admission.budget.procs_in_use == 1
        assert admission.budget.snapshot()["by_kind"] == {"fallback": 1}
