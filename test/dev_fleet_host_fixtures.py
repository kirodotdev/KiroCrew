"""Fixtures the Dev Fleet tests request by name: the gateway's context, the backend's
pointer reads and the audit rows the copy writes.

The suite conftest binds the copy to the gateway's context and the backend's lease
client around every test (``conftest_resets_dev_fleet``). A test that reads that
context, plays the backend's pointer reads or reads the rows the copy audits imports
the ``*_fixture`` symbol it needs from here. Each fixture is declared with an explicit
``name=``, so the import does not collide with the test parameter of the same name
(flake8 F811). Plain module, never collected.
"""

from __future__ import annotations

import pytest


@pytest.fixture(name="gateway_ctx")
def gateway_ctx_fixture() -> object:
    """The App Kit context the suite conftest bound for Dev Fleet's gateway side."""
    from kiro_crew.apps.builtins.dev_fleet import _host

    assert _host._ctx is not None, "the suite conftest binds the copy's context"
    return _host._ctx


@pytest.fixture(name="backend_pointer")
def backend_pointer_fixture(_floor_monkeypatch: pytest.MonkeyPatch):
    """The pointer provider ``server.main`` installs, answering as Kiro Crew's route.

    In the running backend each read goes to ``GET /api/gateway/live-target``
    (``pointer_broker.GatewayPointerBroker``); here it answers ``state``, which reports
    nothing live or staged until a test sets it, and records each read's ``fresh``.
    Installed, this process reads pointer state as the backend does, so it is opt-in:
    a test that plays the gateway, which reads no pointer, leaves it out.
    """
    from kiro_crew.apps.builtins.dev_fleet import live

    class _RouteAnswer:
        def __init__(self) -> None:
            self.state = live.PointerState(live=None, staged=None, staged_cancel_available=False)
            self.reads: list[bool] = []

        async def __call__(self, fresh: bool) -> live.PointerState:
            self.reads.append(fresh)
            return self.state

    answer = _RouteAnswer()
    _floor_monkeypatch.setattr(live, "_POINTER_PROVIDER", answer)
    return answer


@pytest.fixture(name="audit_rows")
def audit_rows_fixture(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every row the app's audit writer (``ctx.audit`` or ``audit_log``) records."""
    from kiro_crew.apps import audit_sdk

    rows: list[dict] = []

    class _Log:
        def log_api_access(self, **kw: object) -> None:
            rows.append(kw)

    monkeypatch.setattr(audit_sdk, "sel", lambda: _Log())
    return rows
