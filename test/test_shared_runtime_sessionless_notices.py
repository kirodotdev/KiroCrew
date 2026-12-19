"""A session-less KAS notice no session reads is not fanned out to co-tenants.

KAS 0.66.117 sends ``_kiro/sessions/changed`` with no ``sessionId``, naming every
session on the process with its title and folder (138 of them in one short run
on a test host). Fanned out on a shared process, each co-tenant's
queue would hold the others' titles until its next turn, though no session
reads the notice. A lone session still receives it as before, and a global
notice a session does read is still fanned out. That is with the runtime fabric on;
with it off the notice is fanned out to every session, as on main.
"""

from __future__ import annotations

import pytest
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

A, B = "sess-a", "sess-b"
_CHANGED = {
    "jsonrpc": "2.0",
    "method": "_kiro/sessions/changed",
    "params": {"deleted": [], "upserted": [{"sessionId": A, "title": "A-PRIVATE-TITLE"}]},
}
_GLOBAL_READ = {"jsonrpc": "2.0", "method": "_kiro.dev/compaction/status", "params": {}}


def _marker(session_id: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk"}},
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_shared_process_fans_out_no_unread_session_list():
    rt, reader, _proc = _make_runtime()
    queues = _register(rt, A, B)
    task = await _start_reader(rt)
    try:
        _feed(reader, _CHANGED)
        _feed(reader, _GLOBAL_READ)
        _feed(reader, _marker(B))
        got = [await _next(queues[B], what="B's frames") for _ in range(2)]
        first_a = await _next(queues[A], what="A's first frame")
    finally:
        await _stop_reader(task)
    assert [m.method for m in got] == ["_kiro.dev/compaction/status", "session/update"]
    assert first_a.method == "_kiro.dev/compaction/status"
    assert queues[A].empty() and queues[B].empty()


@pytest.mark.asyncio
async def test_a_lone_session_still_receives_it():
    rt, reader, _proc = _make_runtime()
    queues = _register(rt, A)
    task = await _start_reader(rt)
    try:
        _feed(reader, _CHANGED)
        got = await _next(queues[A], what="the lone session's notice")
    finally:
        await _stop_reader(task)
    assert got.method == "_kiro/sessions/changed"


@pytest.mark.asyncio
async def test_with_the_fabric_off_every_session_receives_it_as_on_main(monkeypatch):
    """Off, main's answer (a run of 1626585a402): each of the two sessions gets the
    notice, marked as having no owner, then the global one."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    rt, reader, _proc = _make_runtime()
    queues = _register(rt, A, B)
    task = await _start_reader(rt)
    try:
        _feed(reader, _CHANGED)
        _feed(reader, _GLOBAL_READ)
        got = {
            key: [await _next(queues[key], what=f"{key}'s frames") for _ in range(2)]
            for key in (A, B)
        }
    finally:
        await _stop_reader(task)
    for key in (A, B):
        assert [m.method for m in got[key]] == [
            "_kiro/sessions/changed",
            "_kiro.dev/compaction/status",
        ]
        assert got[key][0].fanout_no_owner is True
        assert queues[key].empty()
