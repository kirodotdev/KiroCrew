"""The file of MCP sessions gatewayd keeps for the daemon after it (``http_front_carry``).

When a session gets into it and what it says, what a full disk, a row cut short or a file
that cannot be read costs, and how long it gets.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import stat
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from mcp_http_front_helpers import needs_listener_handoff, start_front
from test_mcp_http_ended_sessions import SUBSCRIBE
from test_mcp_http_front_rejoin import ENGINE, OLD, THIRD, TOKEN, daemon, opened_before
from test_mcp_http_rejoin_carry import gateway
from windows_sim import atomic_write_retries_as_on_windows, replace_sharing_violation

from kiro_crew.mcp_gateway import (
    gatewayd_fabric,
    http_front,
    http_front_carry,
    http_front_stop,
    http_per_chat,
    per_chat_record,
)
from kiro_crew.testing.module_table import load_private_copy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

__all__ = ["daemon", "gateway"]

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), needs_listener_handoff]
WINDOWS = sys.platform == "win32"


async def _answers(gateway: Any, *sids: str) -> list[int]:
    return [await gateway.call(sid) for sid in sids]


async def _due(rows: int) -> None:
    """Wait until *rows* rows wait for the write under way to end."""
    due = http_front_carry._FILE
    await async_wait_until(lambda: len(due.due) == rows, describe=lambda: f"{len(due.due)} due")


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="ascii").splitlines()


# -- what is in it ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("plain_secs", [240.0, 0.0], ids=["json", "held"])
async def test_a_client_is_answered_once_its_session_is_on_file(gateway, monkeypatch, plain_secs):
    monkeypatch.setattr(http_front, "_CONNECT_AS_JSON_SECS", plain_secs)
    other = await gateway.open()
    async with gateway.busy_disk(gateway.open()) as opening:
        assert await gateway.call(other) == 200  # the disk holds nobody else
        assert not opening.done()
    sid = await finished(opening, "the handshake's answer")
    assert len(_lines(gateway.path)) == 2
    await gateway.crash()
    assert await gateway.call(sid) == 200


@pytest.mark.asyncio
async def test_sessions_opened_at_once_share_a_write(gateway, monkeypatch):
    append, writes = http_front_carry._append, []

    def noted(path: Path, rows: list[str]) -> int:
        writes.append(len(rows))
        return append(path, rows)

    monkeypatch.setattr(http_front_carry, "_append", noted)
    async with gateway.busy_disk(gateway.open()) as first:
        others = [asyncio.ensure_future(gateway.open()) for _ in range(5)]
        await _due(5)
    sids = await finished(asyncio.gather(first, *others), "the handshakes' answers")
    assert writes == [1, 5]
    await gateway.crash()
    assert await _answers(gateway, *sids) == [200] * 6


@pytest.mark.asyncio
@pytest.mark.parametrize("waited", ["an answer", "a DELETE"])
async def test_a_request_cut_while_it_waits_takes_no_other_row_with_it(gateway, waited):
    sids = [await gateway.open() for _ in range(2)]
    (grant,) = http_front._GRANTS.values()
    async with gateway.busy_disk(gateway.open()) as opening:
        if waited == "an answer":
            its_row = http_front_carry._FILE.add(*http_front_carry._names(grant, sids[0]))
            session = SimpleNamespace(noted=its_row)
            cut = asyncio.ensure_future(http_front_carry.on_file(session))
        else:
            cut = asyncio.ensure_future(http_front_carry.end_rebuilds(grant, sids[0]))
        other = asyncio.ensure_future(http_front_carry.end_rebuilds(grant, sids[1]))
        await _due(2)
        cut.cancel()
    assert await finished(other, "the other one's row")
    await finished(opening, "the handshake's answer")
    assert len(_lines(gateway.path)) == 5


@pytest.mark.asyncio
async def test_the_file_is_the_owners_and_names_no_bearer_and_no_session(gateway):
    sids = [await gateway.open() for _ in range(2)]
    assert await gateway.delete(sids[1]) == 200
    rows = [http_front_carry._ROW.fullmatch(line) for line in _lines(gateway.path)]
    assert len(rows) == 3 and all(rows)
    assert json.loads(rows[0][4]) == ENGINE and rows[2][4] is None
    text = gateway.path.read_text(encoding="ascii")
    assert not any(secret in text for secret in (TOKEN, *sids))
    if not WINDOWS:  # there the crew home's DACL keeps others out, not a mode
        assert stat.S_IMODE(gateway.path.stat().st_mode) == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [None, ["a", "list"], {"x": "y" * per_chat_record.MAX_HANDSHAKE_KEY_BYTES}],
    ids=["none", "not an object", "too long"],
)
async def test_an_initialize_the_file_does_not_take_is_answered_and_not_resumed(gateway, params):
    sid = await gateway.open(params=params)
    assert not gateway.path.exists()
    assert await gateway.call(sid) == 200
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_a_grant_keeps_no_more_rows_than_sessions(gateway, monkeypatch):
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    first = await gateway.open("kirocrew-cron")  # its server's only one, so it stays open
    for _ in range(9):
        await gateway.open()
    (grant,) = http_front._GRANTS.values()
    assert len(grant.sessions) == http_front._session_cap(grant) == 4 and first in grant.sessions
    (rows,) = http_front_carry._FILE.rows.values()
    assert set(rows) == {http_front_carry._names(grant, sid)[1] for sid in grant.sessions}


@pytest.mark.asyncio
@pytest.mark.parametrize("restarts", [(), (9,), (1, 5, 9)], ids=["none", "one", "three"])
async def test_a_restart_costs_a_chat_no_session_it_would_have_kept_without_one(
    gateway, monkeypatch, restarts
):
    """One server is opened over and over and makes room with its own oldest, on each daemon.

    *restarts*: after how many opens.
    """
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    rare = await gateway.open("kirocrew-cron")
    opened: list[str] = []
    while len(opened) < 9:
        if 1 + len(opened) in restarts:
            await gateway.crash()
        opened.append(await gateway.open())
    (grant,) = http_front._GRANTS.values()
    assert http_front._session_cap(grant) == 4
    assert await gateway.call(rare, "kirocrew-cron") == 200
    assert await _answers(gateway, *opened) == [404] * 6 + [200] * 3


@pytest.mark.asyncio
async def test_a_session_that_is_open_keeps_its_row_past_the_bound(gateway, monkeypatch):
    """Those of the daemon before count too, and are not open here until they are used."""
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    rare = await gateway.open("kirocrew-cron")
    await gateway.crash()
    live = [await gateway.open() for _ in range(4)]
    (grant,) = http_front._GRANTS.values()
    assert list(grant.sessions) == live and http_front._session_cap(grant) == 4
    await http_front_carry.tidy()  # leaves the file with this daemon's rows alone
    await gateway.crash()
    assert await gateway.call(rare, "kirocrew-cron") == 200
    assert await _answers(gateway, *live[1:]) == [200] * 3
    assert await gateway.call(live[0]) == 200


@pytest.mark.asyncio
async def test_a_session_that_is_being_rebuilt_keeps_its_row_past_the_bound(gateway, monkeypatch):
    """It is none of its grant's open ones before its rebuild ends."""
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    sid = await gateway.open()
    await gateway.crash()
    call, go_on = await gateway.rebuild(sid, monkeypatch)
    for _ in range(4):
        await gateway.open()
    go_on.set()
    assert await finished(call, "the call that rebuilt it") == 200
    await http_front_carry.tidy()  # leaves the file with this daemon's rows alone
    await gateway.crash()
    assert await gateway.call(sid) == 200


@pytest.mark.asyncio
async def test_a_chat_that_closed_is_not_taken_up_again(gateway, monkeypatch):
    """Its bearer is granted to no later daemon, and its rows go with the next rewrite."""
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    sid = await gateway.open()
    http_front.apply_revoke({"stub_session_token": f"stub-{TOKEN[:4]}"}, os.getpid(), os.getpid())
    await http_front.stop()
    await http_front_carry.open_sessions(gateway.path)
    gateway.port = await start_front(gateway.daemon.serve)
    assert await gateway.call(sid) == 401
    await http_front_carry.tidy()
    assert _lines(gateway.path) == [] and http_front_carry._FILE.rows == {}


# -- state in a chat's own copy of a server --------------------------------------------


@pytest_asyncio.fixture
async def own(gateway, monkeypatch):
    """*gateway*, whose chat runs a copy of its own of the server ``browser``."""
    monkeypatch.setattr(
        http_front, "_kept_per_chat", lambda register: register["server_name"] == "browser"
    )
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    monkeypatch.setattr(per_chat_record, "recorded_handshake", lambda *_a: {"capabilities": {}})
    monkeypatch.setattr(per_chat_record, "note_handshake", lambda *_a, **_kw: None)
    await http_front.stop()
    gateway.own = ("browser",)
    await gateway.start()
    return gateway


async def _acts(own: Any, sid: str) -> Any:
    """What the chat is answered when it acts on its copy, which gives it state there."""
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "click"}}
    return await own.send(sid, call, "browser")


@pytest.mark.asyncio
async def test_a_chat_is_told_once_that_its_state_went_with_the_daemon(own):
    sid = await own.open("browser")
    assert "result" in await _acts(own, sid)
    await own.crash()
    assert http_per_chat.STATE_GONE in (await _acts(own, sid))["error"]["message"]
    await own.crash()
    assert "result" in await _acts(own, sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["of the call that made state", "that the state is gone"])
async def test_an_answer_that_changes_what_a_chat_is_owed_waits_for_its_row(own, answer):
    """The next daemon would hide a loss, or tell of it twice, if this one ended between."""
    sid, other = await own.open("browser"), await own.open()
    if answer == "that the state is gone":
        await _acts(own, sid)
        await own.crash()
    async with own.busy_disk(_acts(own, sid)) as acting:
        assert await own.call(other) == 200  # the disk holds nobody else
        assert not acting.done()
    said = await finished(acting, "the answer")
    assert ("result" in said) == (answer == "of the call that made state")


@pytest.mark.asyncio
async def test_a_chat_goes_on_with_its_copy_once_its_session_is_over_on_file(own):
    sid = await own.open("browser")
    assert "result" in await own.send(sid, SUBSCRIBE, "browser")
    assert "result" in await _acts(own, sid)
    await own.crash()
    assert await own.call(sid, "browser") == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("rewritten", [True, False])
async def test_state_made_while_a_sessions_end_is_written_does_not_bring_it_back(
    own, monkeypatch, rewritten
):
    """Nor does it cost another session its row in the write they share.

    *rewritten*: whether the file is written anew between that end and that write.
    """
    if rewritten:
        monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    sid = await own.open("browser")
    async with own.busy_disk(own.delete(sid, "browser")) as deleting:
        sweep = asyncio.ensure_future(http_front_carry.tidy())
        acting = asyncio.ensure_future(_acts(own, sid))
        opening = asyncio.ensure_future(own.open())
        await _due(2)
    assert await finished(deleting, "the DELETE's answer") == 200
    await finished(sweep, "the rewrite")
    assert "result" in await finished(acting, "the call's answer")
    other = await finished(opening, "the handshake's answer")
    await own.crash()
    assert [await own.call(sid, "browser"), await own.call(other)] == [404, 200]


# -- what goes wrong with it -----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_row_cut_short_is_no_session_and_spoils_no_other(gateway):
    whole, torn = await gateway.open(), await gateway.open()
    gateway.path.write_bytes(gateway.path.read_bytes()[:-40])  # a kill in the middle of it
    await gateway.crash()
    assert await _answers(gateway, whole, torn) == [200, 404]
    later = await gateway.open()  # its row gets a line of its own
    await gateway.crash()
    assert await _answers(gateway, whole, torn, later) == [200, 404, 200]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "damaged",
    [lambda row: row.replace(b'"', b"?"), lambda row: row.rstrip() + b"?\n"],
    ids=["its params", "its end"],
)
async def test_a_row_the_disk_damaged_is_no_session(gateway, damaged):
    sid = await gateway.open()
    gateway.path.write_bytes(damaged(gateway.path.read_bytes()))
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("room_again", [True, False])
async def test_on_a_full_disk_clients_are_served_and_the_log_says_it_once(
    gateway, caplog, room_again
):
    def warned() -> int:
        return sum("could not be written" in r.getMessage() for r in caplog.records)

    on_file = await gateway.open()
    gateway.disk_full = True
    with caplog.at_level(logging.WARNING):
        unwritten = [await gateway.open() for _ in range(3)]
        await http_front_carry.tidy()  # the front's sweep, and the disk is full still
        assert await _answers(gateway, on_file, *unwritten) == [200] * 4
        assert warned() == 1
        gateway.disk_full = False
        if room_again:
            await http_front_carry.tidy()
            gateway.disk_full = True
            await gateway.open()
            assert warned() == 2  # full once more, which the log says too
            gateway.disk_full = False
        await gateway.crash()
        resumed = 200 if room_again else 404
        assert await _answers(gateway, on_file, *unwritten) == [200] + [resumed] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        "directory",
        pytest.param(
            "link",
            marks=pytest.mark.skipif(
                WINDOWS, reason="Windows has no O_NOFOLLOW: the link is followed"
            ),
        ),
        "too long",
        pytest.param(
            "read-only",
            marks=pytest.mark.skipif(
                WINDOWS or os.geteuid() == 0,
                reason="Windows removes no such file, and root writes it",
            ),
        ),
    ],
)
async def test_with_a_file_that_cannot_be_used_no_session_is_resumed(
    gateway, tmp_path, monkeypatch, bad
):
    sids = [await gateway.open() for _ in range(3)]
    elsewhere = tmp_path / "elsewhere"
    if bad == "directory":
        gateway.path.unlink()
        gateway.path.mkdir()
    elif bad == "link":
        held = gateway.path.read_bytes()
        elsewhere.write_bytes(held)
        gateway.path.unlink()
        gateway.path.symlink_to(elsewhere)
    elif bad == "too long":
        monkeypatch.setattr(http_front_carry, "_READ_MAX", gateway.path.stat().st_size - 1)
    else:
        gateway.path.chmod(0o400)
    await gateway.crash()
    assert await _answers(gateway, *sids) == [404] * 3
    fresh = await gateway.open()  # its engine opens the server again
    assert await gateway.call(fresh) == 200
    await gateway.crash()
    assert await gateway.call(sids[0]) == 404
    assert await gateway.call(fresh) == (404 if bad == "directory" else 200)
    if bad == "link":
        assert elsewhere.read_bytes() == held  # never written through


@pytest.mark.asyncio
async def test_a_host_without_the_posix_open_flags_keeps_the_file_too(tmp_path, monkeypatch):
    """Windows has none of them; naming one there would keep the front from starting."""
    grant, session, server, told = "a" * 32, "b" * 32, "c" * 32, "d" * 32
    with monkeypatch.context() as patched:
        for flag in ("O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK"):
            patched.delattr(os, flag, raising=False)
        carry = load_private_copy(http_front_carry.__name__, "carry_elsewhere", patched)
        file = carry._File(tmp_path / "sessions")
        file.rows = {grant: {session: carry._Row(server, "{}", told, True)}}
        assert await finished(file.add(grant, session), "the write")
        assert carry._read(file.path) == (file.rows, file.path.stat().st_size)


@pytest.mark.asyncio
async def test_the_daemon_reads_the_file_before_its_front_serves(tmp_path, monkeypatch):
    order: list[Any] = []

    async def _opened(path: Path) -> None:
        order.append(path)

    async def _started(*_a: Any) -> int:
        order.append("front")
        return 1

    monkeypatch.setattr(http_front_carry, "open_sessions", _opened)
    monkeypatch.setattr(http_front, "start", _started)
    monkeypatch.setattr(gatewayd_fabric.http_listener, "adopt_handed", lambda _fd: object())
    await gatewayd_fabric.start_front(
        None,  # type: ignore[arg-type]
        3,
        tmp_path / "g.sock",
        None,
        logging.getLogger(__name__),
    )
    assert order == [tmp_path / "g.sock.mcp-sessions", "front"]


# -- how long it gets ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rewrite_leaves_the_sessions_of_live_chats_and_nothing_else(
    gateway, tmp_path, monkeypatch
):
    live = await gateway.open()
    await gateway.delete(await gateway.open())
    # Of a chat that is not granted.
    await finished(http_front_carry.on_file(opened_before(THIRD, OLD)), "its row")
    grown = _lines(gateway.path)
    await http_front_carry.tidy()
    assert _lines(gateway.path) == grown, "a small file is left alone"
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    monkeypatch.setitem(http_front._STATE, "regrant_done", False)
    await http_front_carry.tidy()
    assert _lines(gateway.path) == grown, "a grant of the daemon before may still come back"
    monkeypatch.setitem(http_front._STATE, "regrant_done", True)
    await http_front_carry.tidy()
    assert _lines(gateway.path) == grown[:1]
    assert [p.name for p in tmp_path.iterdir()] == [gateway.path.name]
    await gateway.crash()
    assert await gateway.call(live) == 200


@pytest.mark.asyncio
async def test_the_file_is_at_most_twice_as_long_as_its_live_rows(gateway, monkeypatch):
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    write, rewrites = http_front_carry._write, []

    def noted(path: Path, rows: Any) -> int:
        rewrites.append(path)
        return write(path, rows)

    monkeypatch.setattr(http_front_carry, "_write", noted)
    live = [await gateway.open() for _ in range(4)]
    await http_front_carry.tidy()
    needed = gateway.path.stat().st_size
    for _ in range(30):
        await gateway.delete(await gateway.open())
        await http_front_carry.tidy()
        assert needed <= gateway.path.stat().st_size <= 2 * needed
        assert http_front_carry._FILE.size == gateway.path.stat().st_size
    assert 1 < len(rewrites) < 20, "not written anew at each sweep"
    await gateway.crash()
    assert await _answers(gateway, *live) == [200] * 4


@pytest.mark.asyncio
async def test_a_rewrite_outlasts_a_scanner_that_has_the_file_open(gateway, monkeypatch):
    """On Windows the rename over the file fails for as long."""
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    await gateway.open()
    await gateway.delete(await gateway.open())
    scanner = replace_sharing_violation(match=gateway.path.name, times=2)
    with atomic_write_retries_as_on_windows(), scanner as renames:
        await http_front_carry.tidy()
    assert renames["n"] == 3 and len(_lines(gateway.path)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["in place", "failed", "killed", "cut"])
async def test_who_comes_during_a_rewrite_is_answered_once_it_ended(gateway, monkeypatch, ends):
    """*ends*: "cut" by the daemon's stop, which does not end the thread that writes."""
    monkeypatch.setattr(http_front_carry, "_SMALL", 0)
    first, over = await gateway.open(), await gateway.open()
    write, writing, go_on = http_front_carry._write, asyncio.Event(), threading.Event()
    loop, threads = asyncio.get_running_loop(), ThreadPoolExecutor()
    loop.set_default_executor(threads)

    def held(path: Path, rows: Any) -> int:
        size = write(path, rows)
        loop.call_soon_threadsafe(writing.set)
        assert go_on.wait(FALLBACK_TIMEOUT_SECS), "the rewrite was never let go"
        if ends == "failed":
            raise OSError(errno.ENOSPC, "No space left on device", str(path))
        return size

    monkeypatch.setattr(http_front_carry, "_write", held)
    rewrite = asyncio.ensure_future(http_front_carry.tidy())
    try:
        await finished(writing.wait(), "the rewrite")
        opening = asyncio.ensure_future(gateway.open())
        deleting = asyncio.ensure_future(gateway.delete(over))
        await _due(2)
        assert await gateway.call(first) == 200
        assert not opening.done() and not deleting.done()
        meanwhile = gateway.path.read_bytes()
        if ends == "cut":
            rewrite.cancel()
            await finished(asyncio.wait({opening, deleting}), "their answers")
    finally:
        go_on.set()
    await finished(asyncio.wait({rewrite}), "the rewrite's end")
    added = await finished(opening, "the handshake's answer")
    assert await finished(deleting, "the DELETE's answer") == 200
    threads.shutdown()
    loop.set_default_executor(ThreadPoolExecutor())
    if ends == "killed":
        gateway.path.write_bytes(meanwhile)  # with neither of them answered
    if ends != "cut":
        assert [p.name for p in gateway.path.parent.iterdir()] == [gateway.path.name]
    await gateway.crash()
    expected = [200, 200, 404] if ends == "killed" else [200, 404, 200]
    assert await _answers(gateway, first, over, added) == expected


@pytest.mark.asyncio
async def test_the_fronts_sweep_looks_after_the_file(monkeypatch):
    looked = asyncio.Event()

    async def tidy() -> None:
        looked.set()

    monkeypatch.setattr(http_front_carry, "tidy", tidy)
    monkeypatch.setattr(http_front, "_SWEEP_SECS", 0.0)  # flake-ok: no wait bound
    sweep = asyncio.ensure_future(http_front_stop._sweep_loop())
    try:
        await finished(looked.wait(), "the sweep")
    finally:
        sweep.cancel()
