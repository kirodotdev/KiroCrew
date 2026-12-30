"""Where the ``restyle_as_owner`` route writes its audit rows.

A warm audit log only enqueues. A cold one retries its start, with file reads, on the
first write, so the route hands that write to a thread, off the event loop. The route
starts the log before its final admission, so its answer awaits nothing after it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from guide_route_helpers import agent, run_guide_app
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    ADA,
    ANSWER,
    DRAFT,
    ROUTE,
    THREAD,
    _quiet_sel,
    _restyle,
    _save,
    _seed,
    _state,
    _thread,
    personal,
    rewrites,
)

from kiro_crew.dashboard.handlers import member_restyle as restyle_routes

pytestmark = pytest.mark.usefixtures("ample_host_free_memory", "personal")


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
def test_a_cold_audit_log_is_written_off_the_event_loop(monkeypatch, warm):
    on_loop: list[bool] = []

    class _Log:
        def log_api_access(self, **_kw: Any) -> None:
            on_loop.append(_on_loop())

    monkeypatch.setattr(restyle_routes, "sel", lambda: _Log())
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    _seed(ADA)
    state = _state()
    _thread(state)
    # No record is saved, so the route refuses and audits the refusal.
    status, body = _restyle(state)
    assert (status, body["code"]) == (409, "writing_style_off")
    assert on_loop == [warm]


@pytest.mark.parametrize("starts", [True, False], ids=["the log starts", "the log cannot start"])
def test_the_answer_awaits_nothing_after_the_final_admission(
    monkeypatch, rewrites, starts  # noqa: F811
):
    # Each admission queues a mark on the event loop. The route returns before the
    # final one's mark runs only when it awaited nothing after that admission.
    calls: list[tuple[str, bool, int]] = []
    marks: list[int] = []
    answered: list[bool] = []
    admissions = 0
    warm = False

    class _Log:
        def log_api_access(self, **kw: Any) -> None:
            calls.append((f"row {kw['outcome']}", _on_loop(), admissions))

    def log() -> _Log:
        nonlocal warm
        calls.append(("log", _on_loop(), admissions))
        if not starts and len(calls) == 1:
            raise OSError("the audit key cannot be read")
        warm = warm or starts
        return _Log()

    real_admission = restyle_routes._admission_state_async

    async def admission(*args: Any) -> Any:
        nonlocal admissions
        result = await real_admission(*args)
        admissions += 1
        asyncio.get_running_loop().call_soon(marks.append, admissions)
        return result

    async def route(request: Any) -> Any:
        response = await restyle_routes.api_member_self_restyle(request)
        answered.append(admissions in marks)
        return response

    async def go(client: Any) -> tuple[int, Any]:
        response = await client.post(
            ROUTE[1], json={"text": DRAFT, "kind": "email"}, headers=agent(f"dashboard:{THREAD}")
        )
        return response.status, await response.json()

    monkeypatch.setattr(restyle_routes, "sel", log)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    monkeypatch.setattr(restyle_routes, "_admission_state_async", admission)
    _seed(ADA)
    _save()
    state = _state()
    _thread(state)
    answer = run_guide_app(go, state, extra_routes=[(ROUTE[0], ROUTE[1], route)])
    assert answer == (200, {"ok": True, "text": ANSWER})
    assert answered == [False]
    # The start runs off the loop before the final admission. A started log takes the
    # row on the loop, as an enqueue; one that could not start takes it in a thread.
    final = admissions
    assert calls == [("log", False, final - 1), ("log", starts, final), ("row ok", starts, final)]
