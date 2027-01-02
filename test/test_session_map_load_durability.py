"""A failed startup read of the session map must never erase the map on disk.

``SessionMap._load`` reads the file from the constructor (an async write re-reads
it once if that failed), and every later
mutation rewrites the WHOLE file from memory. If an ``OSError`` on that read
(EIO, EACCES, or a Windows sharing violation from AV, an indexer or a sync
client) left
the map empty in memory, the next ordinary write would replace the file with
that empty map and drop every session_key -> sid binding.

The read goes through ``read_bytes_with_retry``, so a transient Windows sharing
violation is retried; only one that outlasts the retry window refuses writes.

A file that reads but is not usable JSON starts the map empty too; its bytes are
moved to ``session_map.json.corrupt-<utc>`` by the first write, and one leading
UTF-8 byte-order mark reads normally.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import threading

import pytest

from kiro_crew import atomic_write, platform_compat, session_map_store
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.session_map import SessionMap
from kiro_crew.testing.wait import async_wait_until, default_timeout

_SEED = {
    "dashboard:alice": {"sid": "sid-ALICE", "slack_thread_ts": None, "slack_channel_id": None},
    "dashboard:bob": {"sid": "sid-BOB", "slack_thread_ts": None, "slack_channel_id": None},
}


@pytest.fixture()
def map_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    (tmp_path / "session_map.json").write_text(json.dumps(_SEED), encoding="utf-8")
    return tmp_path


@pytest.fixture()
def unreadable_once(monkeypatch):
    """Fail the next map read only; set ``["on"]`` again to fail the read after it too."""
    armed = {"on": True}

    def flaky(self, *args, **kwargs):
        if self.name == "session_map.json" and armed.pop("on", False):
            raise OSError("EIO: handle held by a scanner")
        return real(self, *args, **kwargs)

    real = pathlib.Path.read_bytes
    monkeypatch.setattr(pathlib.Path, "read_bytes", flaky)
    return armed


def _raw(map_dir: pathlib.Path) -> bytes:
    """The file's bytes, read without the patched ``Path`` methods."""
    with open(map_dir / "session_map.json", "rb") as handle:
        return handle.read()


def _assert_bindings_intact(map_dir: pathlib.Path) -> None:
    reloaded = SessionMap()
    assert reloaded._path == map_dir / "session_map.json"
    assert reloaded._data["dashboard:alice"]["sid"] == "sid-ALICE"
    assert reloaded._data["dashboard:bob"]["sid"] == "sid-BOB"


def test_a_write_after_a_failed_read_raises_and_leaves_the_file(map_dir, unreadable_once) -> None:
    before = _raw(map_dir)
    sm = SessionMap()
    assert sm._path == map_dir / "session_map.json"

    with pytest.raises(OSError, match="not readable at load"):
        sm.set_agent_override("dashboard:carol", "reviewer")

    assert _raw(map_dir) == before
    _assert_bindings_intact(map_dir)


def test_a_file_the_probe_cannot_see_is_not_taken_for_an_absent_one(
    map_dir, unreadable_once, monkeypatch
) -> None:
    """``Path.exists`` answers False for any ``OSError`` on Python 3.14, so a data folder
    that cannot be entered looks empty; only the read's own error says the file is absent."""
    before = _raw(map_dir)
    real = pathlib.Path.exists
    with monkeypatch.context() as patched:
        patched.setattr(
            pathlib.Path,
            "exists",
            lambda self, **kw: self.name != "session_map.json" and real(self, **kw),
        )
        sm = SessionMap()

    assert sm.writes_refused()
    with pytest.raises(OSError, match="not readable at load"):
        sm.set_agent_override("dashboard:carol", "reviewer")
    assert _raw(map_dir) == before
    _assert_bindings_intact(map_dir)


def test_an_absent_file_starts_an_empty_map_that_writes(map_dir) -> None:
    (map_dir / "session_map.json").unlink()
    sm = SessionMap()
    assert sm._data == {}
    assert not sm.writes_refused()

    sm.set_agent_override("dashboard:carol", "reviewer")
    sm.flush()
    assert SessionMap().get_agent_override("dashboard:carol") == "reviewer"


@pytest.mark.asyncio
async def test_aflush_after_a_failed_read_fails_and_reowes_the_state(
    map_dir, unreadable_once
) -> None:
    """A persist-before-publish caller sees the failure, not a silent success."""
    before = _raw(map_dir)
    sm = SessionMap()
    sm.set_agent_override("dashboard:carol", "reviewer")
    task = sm._flush_task
    assert task is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    unreadable_once["on"] = True  # the one re-read fails too
    with pytest.raises(OSError, match="not readable at load"):
        await sm.aflush()

    assert sm._dirty
    assert _raw(map_dir) == before
    unreadable_once["on"] = True
    with pytest.raises(OSError, match="not readable at load"):
        await sm.aflush()
    assert unreadable_once.pop("on", False), "a second re-read ran"
    _assert_bindings_intact(map_dir)


@pytest.mark.asyncio
@pytest.mark.parametrize("land", ["deferred flush", "aflush"])
async def test_a_file_readable_again_is_adopted_by_the_first_async_write(
    map_dir, unreadable_once, land
) -> None:
    """A key written since the failed load joins the file's bindings; writes resume."""
    sm = SessionMap()
    sm.set_agent_override("dashboard:carol", "reviewer")
    task = sm._flush_task
    assert task is not None
    if land == "aflush":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await sm.aflush()
    else:
        await task

    assert not sm._dirty
    _assert_bindings_intact(map_dir)
    assert SessionMap().get_agent_override("dashboard:carol") == "reviewer"


@pytest.mark.asyncio
async def test_an_aflush_during_the_reread_waits_for_it(
    map_dir, unreadable_once, monkeypatch
) -> None:
    """A snapshot claimed before the adopt lacks the file's bindings; none is claimed."""
    reading, release = threading.Event(), threading.Event()
    real = session_map_store._read_map_file

    def held(path: pathlib.Path) -> dict:
        reading.set()
        release.wait(timeout=30)
        return real(path)

    monkeypatch.setattr(session_map_store, "_read_map_file", held)
    sm = SessionMap()
    sm.set_agent_override("dashboard:carol", "reviewer")
    task = sm._flush_task
    assert task is not None
    try:
        await async_wait_until(reading.is_set, describe=lambda: "the deferred flush never re-read")
        durable = asyncio.ensure_future(sm.aflush())
    finally:
        release.set()
    await durable
    await task

    _assert_bindings_intact(map_dir)
    assert SessionMap().get_agent_override("dashboard:carol") == "reviewer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "write",
    [
        lambda sm: sm.set_agent_override("dashboard:alice", "reviewer"),
        lambda sm: sm.set_slack_link("dashboard:carol", "ts-1", "C1"),
        lambda sm: sm.set_mirror_link(
            "dashboard:carol", ChannelLink(channel_type="telegram", channel_id="99")
        ),
    ],
    ids=["a-file-key", "a-slack-thread", "a-mirror"],
)
async def test_a_binding_written_since_the_failed_load_that_may_collide_keeps_the_file(
    map_dir, unreadable_once, write
) -> None:
    """A blank ``dashboard:alice`` would replace the file's sid, and a Slack thread or mirror
    has one owner the file may already name, so nothing is adopted."""
    before = _raw(map_dir)
    sm = SessionMap()
    write(sm)
    task = sm._flush_task
    assert task is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with pytest.raises(OSError, match="not readable at load"):
        await sm.aflush()

    assert _raw(map_dir) == before
    _assert_bindings_intact(map_dir)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "seed",
    [
        {"unified:agent:gen1": {"sid": "sid-OLD"}},
        {"unified:agent": {"sid": "sid-OLD", "generation_floor": 5}},
    ],
    ids=["a-generation-key", "a-generation-floor"],
)
async def test_a_file_with_dm_generations_is_not_adopted(map_dir, unreadable_once, seed) -> None:
    """A ``/new`` counter seeded from the empty map is behind the file's generations, so
    adopting them would make a later ``/new`` resume an old conversation."""
    (map_dir / "session_map.json").write_text(json.dumps({**_SEED, **seed}), encoding="utf-8")
    before = _raw(map_dir)
    sm = SessionMap()
    sm.set_agent_override("dashboard:carol", "reviewer")
    task = sm._flush_task
    assert task is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with pytest.raises(OSError, match="not readable at load"):
        await sm.aflush()

    assert _raw(map_dir) == before


def _corrupt_copies(map_dir: pathlib.Path) -> list[pathlib.Path]:
    return sorted(map_dir.glob("session_map.json.corrupt-*"))


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"[]", b"\xff\xfe not utf-8", b'{"dashboard:alice": {"agent": "x"}}'],
    ids=["not-json", "a-list", "not-utf8", "no-usable-row"],
)
def test_an_unparseable_file_is_kept_aside_before_the_first_write(map_dir, content) -> None:
    """Writes proceed from an empty map, and the old bytes survive in a ``.corrupt-`` copy."""
    (map_dir / "session_map.json").write_bytes(content)
    sm = SessionMap()
    assert sm._data == {}
    assert _corrupt_copies(map_dir) == []

    sm.set_agent_override("dashboard:carol", "reviewer")
    sm.flush()

    copies = _corrupt_copies(map_dir)
    assert len(copies) == 1
    with open(copies[0], "rb") as handle:
        assert handle.read() == content
    on_disk = json.loads((map_dir / "session_map.json").read_text(encoding="utf-8"))
    assert list(on_disk) == ["dashboard:carol"]

    sm.set_agent_override("dashboard:dave", "reviewer")
    sm.flush()
    assert len(_corrupt_copies(map_dir)) == 1


@pytest.mark.parametrize("content", [None, b"{}"], ids=["absent", "empty-object"])
def test_a_map_with_no_rows_to_lose_is_a_known_empty_map(map_dir, content) -> None:
    if content is None:
        (map_dir / "session_map.json").unlink(missing_ok=True)
    else:
        (map_dir / "session_map.json").write_bytes(content)
    assert not SessionMap().bindings_unknown()


def test_a_read_only_instance_never_moves_an_unparseable_file(map_dir) -> None:
    (map_dir / "session_map.json").write_bytes(b"{not json")
    SessionMap()
    assert _raw(map_dir) == b"{not json"
    assert _corrupt_copies(map_dir) == []


def test_a_bom_file_keeps_every_binding_on_the_next_write(map_dir) -> None:
    (map_dir / "session_map.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(_SEED).encode())
    sm = SessionMap()
    sm.set_agent_override("dashboard:carol", "reviewer")
    sm.flush()

    _assert_bindings_intact(map_dir)
    assert _corrupt_copies(map_dir) == []


def test_a_failed_move_aside_refuses_the_write_until_one_succeeds(map_dir, monkeypatch) -> None:
    (map_dir / "session_map.json").write_bytes(b"{not json")
    sm = SessionMap()
    real = session_map_store.replace_with_retry

    def refuse(src, dst, **kwargs):
        raise PermissionError("EACCES: rename refused")

    monkeypatch.setattr(session_map_store, "replace_with_retry", refuse)
    with pytest.raises(PermissionError):
        sm.set_agent_override("dashboard:carol", "reviewer")
    assert _raw(map_dir) == b"{not json"
    assert _corrupt_copies(map_dir) == []

    monkeypatch.setattr(session_map_store, "replace_with_retry", real)
    sm.flush()
    copies = _corrupt_copies(map_dir)
    assert len(copies) == 1
    with open(copies[0], "rb") as handle:
        assert handle.read() == b"{not json"
    on_disk = json.loads((map_dir / "session_map.json").read_text(encoding="utf-8"))
    assert list(on_disk) == ["dashboard:carol"]


async def _api_status_body(monkeypatch, map_dir: pathlib.Path, session_map: SessionMap) -> dict:
    """``GET /api/status`` from a real ``DashboardState`` whose session manager holds *session_map*."""
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from test_handlers_system_meminfo_unavailable import _status_state

    from kiro_crew.dashboard.handlers_system import api_status

    state = _status_state(monkeypatch, map_dir)
    state.sessions._session_map = session_map
    app = web.Application()
    app["state"] = state
    resp = await api_status(make_mocked_request("GET", "/api/status", app=app))
    return json.loads(resp.body.decode())


@pytest.mark.asyncio
async def test_api_status_names_the_refuse_writes_state_and_its_remedy(
    map_dir, unreadable_once, monkeypatch
) -> None:
    """The scattered write failures after a failed read have one place that explains them."""
    refusing = await _api_status_body(monkeypatch, map_dir, SessionMap())
    assert refusing["session_map_writes_refused"] is True
    assert "restart the gateway once the file is readable" in refusing["session_map_remedy"]

    healthy = await _api_status_body(monkeypatch, map_dir, SessionMap())
    assert healthy["session_map_writes_refused"] is False
    assert healthy["session_map_remedy"] == ""


def _sharing_violation(monkeypatch, times: int) -> dict[str, int]:
    """Fail the next *times* map reads with a Windows sharing violation."""
    calls = {"n": 0}
    real = pathlib.Path.read_bytes

    def contended(self, *args, **kwargs):
        if self.name == "session_map.json":
            calls["n"] += 1
            if calls["n"] <= times:
                raise PermissionError(32, "WinError 32: in use by another process")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(pathlib.Path, "read_bytes", contended)
    return calls


def test_a_transient_windows_sharing_violation_at_load_is_retried(map_dir, monkeypatch) -> None:
    """One lost read to a concurrent handle loads the map, so writes are not refused."""
    calls = _sharing_violation(monkeypatch, times=2)
    sm = SessionMap()

    assert calls["n"] == 3
    assert not sm._load_failed
    assert sm._data["dashboard:alice"]["sid"] == "sid-ALICE"
    sm.set_agent_override("dashboard:carol", "reviewer")
    sm.flush()
    _assert_bindings_intact(map_dir)


def test_a_persistent_windows_sharing_violation_still_refuses_writes(map_dir, monkeypatch) -> None:
    """A violation that outlasts the retry window keeps the file and refuses the write."""
    before = _raw(map_dir)
    _sharing_violation(monkeypatch, times=10_000)
    sm = SessionMap()

    assert sm._load_failed
    with pytest.raises(OSError, match="not readable at load"):
        sm.set_agent_override("dashboard:carol", "reviewer")
    assert _raw(map_dir) == before


def test_the_re_read_after_a_failed_load_rides_out_a_sharing_violation(
    map_dir, monkeypatch
) -> None:
    """The one re-read reads through the same retry as the startup read."""
    calls = _sharing_violation(monkeypatch, times=2)

    entries = session_map_store._read_map_file(map_dir / "session_map.json")

    assert calls["n"] == 3
    assert entries["dashboard:alice"]["sid"] == "sid-ALICE"


def test_the_re_read_does_not_adopt_a_file_with_no_usable_row(map_dir) -> None:
    """Adopting it would let the next write replace the file without keeping it aside."""
    path = map_dir / "session_map.json"
    path.write_bytes(b'{"dashboard:alice": {"agent": "x"}}')
    with pytest.raises(ValueError, match="none is usable"):
        session_map_store._read_map_file(path)


@pytest.mark.asyncio
async def test_a_map_built_off_the_loop_rides_out_a_sharing_violation(map_dir, monkeypatch) -> None:
    """On the loop the read gets one attempt; in a worker thread it is retried."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    calls = _sharing_violation(monkeypatch, times=1)
    assert SessionMap()._load_failed, "on the loop the read is not retried"

    calls["n"] = 0
    built = await asyncio.to_thread(SessionMap)
    assert calls["n"] == 2
    assert not built._load_failed

    manager = SessionManager(
        KiroCrewConfig(), provider_factory=lambda *a, **k: object(), session_map=built
    )
    assert manager._session_map is built


def test_the_gateway_reads_its_map_off_the_loop_while_the_specs_are_rebuilt(tmp_path) -> None:
    """The spec rebuild ends only once the map's read has begun, so a start that reads the
    map after the rebuild waits that out; the map read is the one the manager is given."""
    from unittest.mock import patch

    from slack_gateway_helpers import _make_orchestrator
    from test_gateway_extra_skill_paths_off_loop import _services_stubbed

    from kiro_crew.slack import gateway

    reading = threading.Event()
    read_on_loop: list[bool] = []
    overlapped: list[bool] = []
    built = object()

    def _read() -> object:
        read_on_loop.append(atomic_write.on_event_loop())
        reading.set()
        return built

    def _rebuild(**_kwargs: object) -> pathlib.Path:
        overlapped.append(reading.wait(default_timeout()))
        return tmp_path / "agent.json"

    orch = _make_orchestrator()
    with (
        _services_stubbed(tmp_path),
        patch.object(gateway, "SessionMap", _read),
        patch("kiro_crew.agent.rebuild_agent_config", _rebuild),
    ):
        try:
            asyncio.run(orch._init_services())
        finally:
            orch._stop_memory_startup()
        assert gateway.SessionManager.call_args.kwargs["session_map"] is built
    assert overlapped == [True]
    assert read_on_loop == [False]
