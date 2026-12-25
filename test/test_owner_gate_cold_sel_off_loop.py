"""The shared owner gate audits a denial off the event loop while the log is cold.

``require_owner_dashboard_request`` audits every non-owner refusal through SEL. A
log whose start failed retries it, with file reads, on the first write, so that
write runs in a thread; a warm log is a plain enqueue and stays on the loop. The
refusal itself is the same either way.
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard.handlers import _shared_access


class _Log:
    def __init__(self) -> None:
        self.threads: list[int] = []

    def log_api_access(self, **_kwargs) -> None:
        self.threads.append(threading.get_ident())


def _deny(monkeypatch: pytest.MonkeyPatch, *, warm: bool) -> tuple[int, list[int], int]:
    import kiro_crew.dashboard.handlers.source_providers as providers
    import kiro_crew.sel as sel_mod

    log = _Log()
    monkeypatch.setattr(providers, "is_owner_dashboard_request", lambda _request: False)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: warm)

    async def run() -> tuple[int, int]:
        request = make_mocked_request("GET", "/api/outbox")
        response = await _shared_access.require_owner_dashboard_request(request, "outbox.list")
        assert response is not None
        return threading.get_ident(), response.status

    loop_thread, status = asyncio.run(run())
    return loop_thread, log.threads, status


def test_a_cold_log_is_written_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread, threads, status = _deny(monkeypatch, warm=False)
    assert len(threads) == 1 and threads[0] != loop_thread
    assert status == 403


def test_a_warm_log_is_still_written_on_the_loop_with_the_same_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread, threads, status = _deny(monkeypatch, warm=True)
    assert threads == [loop_thread]
    assert status == 403
