"""A Connection call's audit row never holds the event loop while the SEL is cold.

A cold log retries its init (file I/O) inside ``sel()``, so the row is written on a
worker thread then; a warm log keeps the direct enqueue on the caller's thread.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from kiro_crew.apps import connection_calls as calls

pytestmark = pytest.mark.asyncio


def _recording_sel(monkeypatch: pytest.MonkeyPatch, warm: bool) -> tuple[list, threading.Event]:
    rows: list[tuple[int, str]] = []
    written = threading.Event()

    def log_api_access(**kw: str) -> None:
        rows.append((threading.get_ident(), kw["outcome"]))
        written.set()

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=log_api_access))
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    return rows, written


async def test_a_cold_log_writes_the_row_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows, written = _recording_sel(monkeypatch, warm=False)
    calls.audit_connection_call("demo", "atlassian", "getJiraIssue", "backend", "denied", "x")
    assert written.wait(10)  # the executor thread runs while this one waits
    assert rows == [(rows[0][0], "denied")]
    assert rows[0][0] != threading.get_ident()


async def test_a_warm_log_writes_the_row_on_the_callers_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows, _ = _recording_sel(monkeypatch, warm=True)
    calls.audit_connection_call("demo", "atlassian", "getJiraIssue", "backend", "success")
    assert rows == [(threading.get_ident(), "success")]


async def test_a_sign_in_audit_row_is_written_off_the_loop_while_the_log_is_cold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.connections import crew_oauth

    rows, written = _recording_sel(monkeypatch, warm=False)
    crew_oauth._audit("connections_crew_oauth_refresh", "error", "atlassian", "refused")
    assert written.wait(10)  # the executor thread runs while this one waits
    assert rows == [(rows[0][0], "error")]
    assert rows[0][0] != threading.get_ident()
