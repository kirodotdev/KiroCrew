"""A session that is over, or that a restart would cripple, is never rebuilt.

Its client deleted it, or it asked for a resource subscription, which dies with the daemon.
Either is in the daemon's file of sessions (``http_front_carry``) before it takes effect:
before the DELETE is answered, and before the server is sent the subscribe.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp_http_front_helpers import needs_listener_handoff
from test_mcp_http_front_rejoin import OLD, daemon
from test_mcp_http_rejoin_carry import gateway

from kiro_crew.mcp_gateway import http_front, http_front_carry
from kiro_crew.testing.wait import finished

__all__ = ["daemon", "gateway"]

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), needs_listener_handoff]

SUBSCRIBE = {"jsonrpc": "2.0", "id": 2, "method": "resources/subscribe", "params": {"uri": "a://b"}}


# -- a subscription ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_session_with_a_subscription_is_not_resumed_after_a_crash(gateway):
    sid = await gateway.open()
    assert "result" in await gateway.send(sid, SUBSCRIBE)
    assert await gateway.call(sid) == 200  # this daemon serves it on
    await gateway.crash()
    before = len(gateway.daemon.conns)
    assert await gateway.call(sid) == 404
    assert len(gateway.daemon.conns) == before, "a session that is not resumed opens nothing"


@pytest.mark.asyncio
async def test_a_subscription_made_on_a_resumed_session_ends_it_with_its_connection(gateway):
    sid = await gateway.open()
    await gateway.crash()
    assert await gateway.call(sid) == 200
    assert "result" in await gateway.send(sid, SUBSCRIBE)
    (grant,) = http_front._GRANTS.values()
    grant.sessions[sid].close()  # its server is lost for good, and the subscription with it
    before = len(gateway.daemon.conns)
    assert await gateway.call(sid) == 404
    assert len(gateway.daemon.conns) == before


@pytest.mark.asyncio
async def test_the_mark_is_in_the_file_before_the_server_has_the_subscribe(gateway, monkeypatch):
    sid = await gateway.open()
    append = http_front_carry.append_line
    order: list[tuple[str, int]] = []

    def noted(path: Any, row: str, **how: Any) -> None:
        append(path, row, **how)
        order.append((row.split(" ")[2], gateway.sent("resources/subscribe")))

    monkeypatch.setattr(http_front_carry, "append_line", noted)
    await gateway.send(sid, SUBSCRIBE)
    assert order == [("over", 0)]
    assert gateway.sent("resources/subscribe") == 1


@pytest.mark.asyncio
async def test_a_subscribe_that_cannot_be_recorded_is_refused_and_not_sent(gateway):
    sid = await gateway.open()
    gateway.disk_full = True
    answer = await gateway.send(sid, SUBSCRIBE)
    assert answer["id"] == 2 and "not subscribed" in answer["error"]["message"]
    assert gateway.sent("resources/subscribe") == 0
    gateway.disk_full = False
    assert "result" in await gateway.send(sid, SUBSCRIBE)


@pytest.mark.asyncio
async def test_a_session_that_is_over_on_file_has_nothing_more_to_record(gateway):
    sid = await gateway.open()
    assert "result" in await gateway.send(sid, SUBSCRIBE)
    recorded = gateway.path.read_bytes()
    gateway.disk_full = True
    assert "result" in await gateway.send(sid, dict(SUBSCRIBE, id=3, params={"uri": "a://c"}))
    assert await gateway.delete(sid) == 200
    gateway.disk_full = False
    assert gateway.path.read_bytes() == recorded
    await gateway.crash()
    assert await gateway.call(sid) == 404


# -- a DELETE ------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["time", "kirocrew-cron"])
@pytest.mark.parametrize("resumed", [False, True])
async def test_a_deleted_session_is_over_on_this_daemon_and_the_next(gateway, server, resumed):
    """*resumed*: whether a call rebuilt it on this daemon before the DELETE."""
    sid = await gateway.open(server)
    await gateway.crash()
    if resumed:
        assert await gateway.call(sid, server) == 200
    assert await gateway.delete(sid, server) == 200
    assert await gateway.call(sid, server) == 404
    await gateway.crash()
    assert await gateway.call(sid, server) == 404


@pytest.mark.asyncio
async def test_a_session_deleted_on_its_first_daemon_is_over_after_a_crash(gateway):
    sid = await gateway.open()
    assert await gateway.delete(sid) == 200
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_a_deleted_session_that_had_made_room_is_over_too(gateway, monkeypatch):
    """The file has its row still: it is not written anew at each session that goes."""
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    sids = [await gateway.open() for _ in range(5)]
    assert [await gateway.call(sid) for sid in sids[:2]] == [404, 200]
    assert await gateway.delete(sids[0]) == 200
    await gateway.crash()
    assert await gateway.call(sids[0]) == 404


@pytest.mark.asyncio
async def test_a_delete_that_cannot_be_recorded_is_not_acknowledged(gateway):
    sid = await gateway.open()
    gateway.disk_full = True
    for _ in range(2):  # a retry that cannot be recorded either is no more done
        assert await gateway.delete(sid) == 500
    assert await gateway.call(sid) == 200  # nor ended
    gateway.disk_full = False
    assert await gateway.delete(sid) == 200
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_a_delete_is_answered_once_it_is_on_file(gateway):
    sid, other = await gateway.open(), await gateway.open()
    async with gateway.busy_disk(gateway.delete(sid)) as deleting:
        again = asyncio.ensure_future(gateway.delete(sid))
        assert await gateway.call(other) == 200  # the disk holds nobody else
        assert await gateway.call(sid) == 200
        assert not deleting.done() and not again.done()
    assert await finished(deleting, "the DELETE's answer") == 200
    assert await finished(again, "the answer to one sent twice") == 200
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_an_id_no_daemon_knows_is_deleted_like_any(gateway):
    assert await gateway.delete(OLD) == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["its open", "its handshake"])
async def test_a_delete_during_a_rebuild_ends_it(gateway, at):
    sid = await gateway.open()
    await gateway.crash()
    held = asyncio.Event()
    if at == "its open":
        gateway.daemon.gate = held  # the server's connection is not registered yet
    else:
        gateway.daemon.init_hold = held
    asked, opened = gateway.sent("initialize"), len(gateway.daemon.conns)
    call = asyncio.ensure_future(gateway.call(sid))

    def under_way() -> bool:
        if at == "its open":
            return len(gateway.daemon.conns) > opened
        return gateway.sent("initialize") > asked

    await finished(gateway.daemon.until(under_way), "the rebuild")
    assert await gateway.delete(sid) == 200
    held.set()
    assert await finished(call, "the call that rebuilt it") == 404
    assert gateway.sent("tools/call") == 0


@pytest.mark.asyncio
async def test_a_session_rebuilt_while_its_delete_is_written_is_ended_by_it(gateway, monkeypatch):
    sid = await gateway.open()
    await gateway.crash()
    call, go_on = await gateway.rebuild(sid, monkeypatch)
    async with gateway.busy_disk(gateway.delete(sid)) as deleting:
        go_on.set()
        assert await finished(call, "the call that rebuilt it") == 200  # not acknowledged yet
    assert await finished(deleting, "the DELETE's answer") == 200
    assert await gateway.call(sid) == 404
    assert not any(grant.sessions for grant in http_front._GRANTS.values())


# -- what still comes back -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("swept", [True, False])
@pytest.mark.parametrize("by", ["a DELETE", "a subscribe"])
async def test_an_end_that_was_refused_costs_no_session(gateway, by, swept):
    """That one goes on here, so the next daemon resumes it like the others.

    *swept*: whether the front's sweep wrote the file anew before this daemon ended.
    """
    sids = [await gateway.open() for _ in range(2)]
    gateway.disk_full = True
    if by == "a DELETE":
        assert await gateway.delete(sids[0]) == 500
    else:
        assert "error" in await gateway.send(sids[0], SUBSCRIBE)
    gateway.disk_full = False
    if swept:
        await http_front_carry.tidy()
    await gateway.crash()
    assert [await gateway.call(sid) for sid in sids] == [200, 200]


@pytest.mark.asyncio
async def test_a_session_not_rebuilt_between_two_crashes_is_still_resumed(gateway):
    sid = await gateway.open()
    await gateway.crash()
    await gateway.crash()
    assert await gateway.call(sid) == 200


@pytest.mark.asyncio
async def test_a_session_the_server_closed_is_resumed(gateway):
    sid = await gateway.open()
    await gateway.crash()
    assert await gateway.call(sid) == 200
    (grant,) = http_front._GRANTS.values()
    grant.sessions[sid].close()
    assert await gateway.call(sid) == 200
