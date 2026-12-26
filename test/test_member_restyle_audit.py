"""Where the ``restyle_as_owner`` route writes its audit rows.

A warm audit log only enqueues. A cold one retries its start, with file reads, on the
first write, so the route hands that write to a thread, off the event loop.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    ADA,
    _quiet_sel,
    _restyle,
    _seed,
    _state,
    _thread,
    personal,
)

from kiro_crew.dashboard.handlers import member_restyle as restyle_routes

pytestmark = pytest.mark.usefixtures("ample_host_free_memory", "personal")


@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
def test_a_cold_audit_log_is_written_off_the_event_loop(monkeypatch, warm):
    on_loop: list[bool] = []

    class _Log:
        def log_api_access(self, **_kw: Any) -> None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                on_loop.append(False)
            else:
                on_loop.append(True)

    monkeypatch.setattr(restyle_routes, "sel", lambda: _Log())
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    _seed(ADA)
    state = _state()
    _thread(state)
    # No record is saved, so the route refuses and audits the refusal.
    status, body = _restyle(state)
    assert (status, body["code"]) == (409, "writing_style_off")
    assert on_loop == [warm]
