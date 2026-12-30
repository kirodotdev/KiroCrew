"""The import key on ``POST /api/chat/slots/import``: one session per key, across retries.

Pins a repeat that answers the recorded session and creates nothing (whatever its
bundle), two concurrent imports of one key making one session, the record written
before the transcript and taken back when the import fails, a deleted session
letting the key import again, a closed one still answering, and a request with no
key answering as it always did. Over the real handler and a real ``ConversationLog``.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from session_transfer_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_import_tmp,
    _valid,
)

from kiro_crew.dashboard import owed_tabs, session_import_keys
from kiro_crew.dashboard import session_transfer as st
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.session_transfer import api_chat_slot_import
from kiro_crew.testing.wait import async_wait_until, await_until

_ROUTE = "/api/chat/slots/import"


@pytest.fixture
def state(tmp_path):
    state = _make_state(tmp_path)
    session_import_keys.store_for(state).directory = tmp_path / "import-keys"
    return state


def _client(state) -> TestClient:
    app = web.Application(client_max_size=60 * 1024 * 1024)
    app["state"] = state
    app.router.add_post(_ROUTE, api_chat_slot_import)
    return TestClient(TestServer(app))


async def _post(client, body, headers=None):
    resp = await client.post(
        _ROUTE,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    return resp.status, await resp.json()


def _records(state) -> list:
    directory = session_import_keys.store_for(state).directory
    return sorted(directory.glob("*.json")) if directory.exists() else []


@pytest.mark.asyncio
async def test_a_repeat_with_a_recorded_key_answers_that_session_and_creates_nothing(state):
    async with _client(state) as client:
        status, first = await _post(client, _valid(import_key="web:conv-1"))
        assert status == 200, first
        assert first["existing"] is False
        slots_after_first = set(state._slots)

        # A different bundle under the same key: still the first session.
        status, again = await _post(
            client,
            _valid(
                import_key="web:conv-1",
                title="other",
                messages=[
                    {"role": "user", "content": "a"},
                    {"role": "assistant", "content": "b"},
                ],
            ),
        )

    assert status == 200, again
    assert again["existing"] is True
    assert again["key"] == first["key"]
    assert again["resume_mode"] == first["resume_mode"]
    assert again["messages"] == first["messages"]
    assert set(state._slots) == slots_after_first


@pytest.mark.asyncio
async def test_an_idempotency_key_header_is_not_an_import_key(state):
    """That header is ``crew_api_idempotency``'s contract; this route reads the bundle."""
    async with _client(state) as client:
        _, first = await _post(client, _valid(), {"Idempotency-Key": "k-1"})
        _, again = await _post(client, _valid(), {"Idempotency-Key": "k-1"})
    assert first["key"] != again["key"]
    assert "existing" not in first and "existing" not in again
    assert _records(state) == []


@pytest.mark.asyncio
async def test_two_concurrent_imports_of_one_key_make_one_session(state, monkeypatch):
    """The second import waits on the first and reads its record. The save is held
    open until both requests have arrived, so without the per-key lock both would
    pass the lookup before either recorded anything."""
    real_save = st.save_slot_off_loop
    arrived = 0
    both_in = asyncio.Event()

    async def slow_save(*args, **kwargs):
        await both_in.wait()
        return await real_save(*args, **kwargs)

    real_read = st._read_bundle_body

    async def counting_read(*args, **kwargs):
        nonlocal arrived
        result = await real_read(*args, **kwargs)
        arrived += 1
        if arrived == 2:
            both_in.set()
        return result

    monkeypatch.setattr(st, "save_slot_off_loop", slow_save)
    monkeypatch.setattr(st, "_read_bundle_body", counting_read)
    before = set(state._slots)
    async with _client(state) as client:
        (s1, a), (s2, b) = await asyncio.gather(
            _post(client, _valid(import_key="same")),
            _post(client, _valid(import_key="same")),
        )

    assert (s1, s2) == (200, 200), (a, b)
    assert a["key"] == b["key"]
    assert sorted([a["existing"], b["existing"]]) == [False, True]
    assert len(set(state._slots) - before) == 1


@pytest.mark.asyncio
async def test_no_key_imports_as_before(state):
    async with _client(state) as client:
        _, first = await _post(client, _valid())
        _, second = await _post(client, _valid())
    assert first["key"] != second["key"]
    assert "existing" not in first and "existing" not in second
    assert _records(state) == []


@pytest.mark.asyncio
async def test_a_key_whose_session_was_deleted_imports_again(state):
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="del-1"))
        slot = state._slots.pop(first["key"])
        assert state.conversation_log.delete_session(slot_history_key(slot))

        status, again = await _post(client, _valid(import_key="del-1"))
        _, third = await _post(client, _valid(import_key="del-1"))

    assert status == 200, again
    assert again["existing"] is False
    assert again["key"] != first["key"]
    # The new session is now the key's: the next repeat answers it.
    assert third["existing"] is True and third["key"] == again["key"]


@pytest.mark.asyncio
async def test_a_closed_session_still_answers_its_key(state):
    """Closing pops the live slot and keeps the transcript: still the caller's session."""
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="closed-1"))
        state._slots.pop(first["key"])
        _, again = await _post(client, _valid(import_key="closed-1"))
    assert again["existing"] is True and again["key"] == first["key"]


@pytest.mark.asyncio
async def test_a_session_still_coming_back_answers_with_the_name_it_has_now(state):
    """Right after a restart: the record holds the name it was imported under."""
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="back-1"))
        key, slot = first["key"], state._slots.pop(first["key"])
        slot.title, slot.folder_id = "Renamed", "f-1"
        state.begin_slot_list_rebuild()
        state.restoring_open_slot_keys = frozenset({key})
        state.owed_slot_keys_known.set()
        task = asyncio.create_task(_post(client, _valid(import_key="back-1")))
        await async_wait_until(lambda: owed_tabs.asked_for(state, key))
        assert not task.done()
        state._slots[key] = slot
        owed_tabs.settle(state, key)
        _, again = await await_until(task, what="the repeated import")
    assert (again["key"], again["title"], again["folder_id"]) == (key, "Renamed", "f-1")


@pytest.mark.asyncio
async def test_the_record_is_written_before_the_transcript(state, monkeypatch):
    """A crash between the two must leave a record with no session (read as gone),
    never a session with no record (imported again on retry)."""
    real_save = st.save_slot_off_loop
    seen: list[int] = []

    async def watching_save(*args, **kwargs):
        if not seen:
            seen.append(len(_records(state)))
        return await real_save(*args, **kwargs)

    monkeypatch.setattr(st, "save_slot_off_loop", watching_save)
    async with _client(state) as client:
        status, body = await _post(client, _valid(import_key="order-1"))
    assert status == 200, body
    assert seen == [1]


@pytest.mark.asyncio
async def test_a_record_whose_session_never_landed_imports_again(state, monkeypatch):
    """The crash case: the record is on disk, the transcript is not."""

    crashing = True
    real_save = st.save_slot_off_loop
    real_forget = session_import_keys.ImportKeyStore.forget

    async def save(*args, **kwargs):
        if crashing:
            raise OSError("disk gone")
        return await real_save(*args, **kwargs)

    def forget(self, *args, **kwargs):
        # The process "stopped" before it could take the record back.
        if not crashing:
            real_forget(self, *args, **kwargs)

    monkeypatch.setattr(st, "save_slot_off_loop", save)
    monkeypatch.setattr(session_import_keys.ImportKeyStore, "forget", forget)
    async with _client(state) as client:
        status, _ = await _post(client, _valid(import_key="crash-1"))
        assert status == 503
        assert len(_records(state)) == 1
        crashing = False
        status, again = await _post(client, _valid(import_key="crash-1"))
    assert status == 200, again
    assert again["existing"] is False


@pytest.mark.asyncio
async def test_a_failed_import_leaves_a_record_that_reads_as_gone(state, monkeypatch):
    """No failure path but cancellation removes the record (a removal could race a
    retry's fresh one); the record names a transcript that is not there."""
    failing = True
    real_save = st.save_slot_off_loop

    async def save(*args, **kwargs):
        if failing:
            raise OSError("disk full")
        return await real_save(*args, **kwargs)

    monkeypatch.setattr(st, "save_slot_off_loop", save)
    async with _client(state) as client:
        status, body = await _post(client, _valid(import_key="fail-1"))
        assert status == 503, body
        assert len(_records(state)) == 1
        failing = False
        status, again = await _post(client, _valid(import_key="fail-1"))
    assert status == 200, again
    assert again["existing"] is False


@pytest.mark.asyncio
async def test_a_later_session_at_the_same_name_is_not_the_recorded_one(state):
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="reuse-1"))
    store = session_import_keys.store_for(state)
    (path,) = _records(state)
    record = json.loads(path.read_text())
    assert session_import_keys.find_existing(state, record) == session_import_keys.PRESENT
    record["created_at"] = "2001-01-01T00:00:00+00:00"
    assert session_import_keys.find_existing(state, record) == session_import_keys.GONE
    assert store.load(path.stem) is not None


@pytest.mark.asyncio
async def test_an_unreadable_transcript_refuses_rather_than_importing_again(state, monkeypatch):
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="unv-1"))
        monkeypatch.setattr(state.conversation_log, "get_metadata_status", lambda key: ({}, False))
        before = set(state._slots)
        status, body = await _post(client, _valid(import_key="unv-1"))
    assert status == 503
    assert body["code"] == "transfer_import_key_unverifiable"
    assert set(state._slots) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body_key", "code"),
    [
        ("x" * 129, "transfer_bad_import_key"),
        ("has space", "transfer_bad_import_key"),
        (7, "transfer_bad_import_key"),
        ("", "transfer_bad_import_key"),
        (None, "transfer_bad_import_key"),
    ],
)
async def test_a_bad_key_is_refused_and_creates_nothing(state, body_key, code):
    before = set(state._slots)
    async with _client(state) as client:
        status, body = await _post(
            client,
            _valid(import_key=body_key),
        )
    assert status == 400
    assert body["code"] == code
    assert set(state._slots) == before


def test_the_longest_key_and_every_allowed_character_are_accepted():
    key = "aZ09:_-" + "k" * (session_import_keys.MAX_KEY_CHARS - 7)
    assert session_import_keys.parse_import_key({"import_key": key}) == key
    assert session_import_keys.parse_import_key({}) == ""


@pytest.mark.asyncio
async def test_keys_are_scoped_to_the_caller_app():
    store = session_import_keys.ImportKeyStore()
    async with store.hold("", "k") as mine, store.hold("app-a", "k") as theirs:
        assert mine != theirs
    assert store._locks == {}


@pytest.mark.asyncio
async def test_a_transcript_holding_only_the_import_prefix_is_not_a_landed_session(state):
    """The gateway stopped after the frozen prefix and before the full save: the
    file carries the matching ``created_at`` but none of the full save's metadata."""
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="partial-1"))
    (path,) = _records(state)
    record = json.loads(path.read_text())
    transcript = state.conversation_log._path(record["history_key"])
    transcript.write_text(
        json.dumps({"_type": "metadata", "created_at": record["created_at"]}) + "\n"
    )
    assert session_import_keys.find_existing(state, record) == session_import_keys.GONE


@pytest.mark.asyncio
async def test_a_body_key_retry_at_the_slot_cap_answers_its_session(state, monkeypatch):
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="cap-1"))
        monkeypatch.setattr(st, "MAX_LIVE_SLOTS", state.live_slot_count())
        status, again = await _post(client, _valid(import_key="cap-1"))
        no_key_status, refused = await _post(client, _valid())
    assert status == 200, again
    assert again["existing"] is True and again["key"] == first["key"]
    assert no_key_status == 409 and refused["code"] == "transfer_slot_cap"


@pytest.mark.asyncio
async def test_a_key_stays_locked_until_its_record_write_finishes():
    """A cancelled import releases its hold while the worker may still rename its
    record; the next import of the key must not run until that write is done."""
    store = session_import_keys.ImportKeyStore()
    write = asyncio.get_running_loop().create_future()
    async with store.hold("", "k") as digest:
        store.track_write(digest, write)
    lock, _users = store._locks[digest]
    assert lock.locked()
    write.set_result(None)
    await async_wait_until(lambda: not store._locks)
    assert not lock.locked()


@pytest.mark.asyncio
async def test_an_unreadable_record_refuses_and_keeps_the_record(state):
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="corrupt-1"))
        (path,) = _records(state)
        path.write_text("{not json")
        before = set(state._slots)
        status, body = await _post(client, _valid(import_key="corrupt-1"))
    assert status == 503
    assert body["code"] == "transfer_import_key_unverifiable"
    assert set(state._slots) == before
    assert path.read_text() == "{not json"


#: Where the tests' clocks start: a moment in 2023. Files are stamped from the clock here,
#: and a volume that stores no date before 1980 cannot hold a stamp from a clock in 1970.
_START = 1_700_000_000.0


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_a_key_past_its_ttl_imports_as_new(state):
    clock = _Clock(_START + 1_000_000.0)
    store = session_import_keys.store_for(state)
    store.clock = clock
    # No sweep: this pins the lookup's own expiry, which a sweep would mask.
    store._swept_at = float("inf")
    async with _client(state) as client:
        _, first = await _post(client, _valid(import_key="ttl-1"))
        clock.now += session_import_keys.TTL_SECS - 1
        _, within = await _post(client, _valid(import_key="ttl-1"))
        clock.now += 1
        _, after = await _post(client, _valid(import_key="ttl-1"))
    assert within["existing"] is True and within["key"] == first["key"]
    assert after["existing"] is False and after["key"] != first["key"]


@pytest.mark.asyncio
async def test_the_sweep_removes_expired_records_and_keeps_fresh_ones(tmp_path):
    clock = _Clock(_START + 5_000_000.0)
    store = session_import_keys.ImportKeyStore(directory=tmp_path, clock=clock)
    record = {
        "session_key": "chat-1",
        "history_key": "dashboard:chat-1",
        "created_at": "2026-12-23T00:00:00+00:00",
        "resume_mode": "prefix",
        "title": "t",
        "messages": 1,
    }
    store.save("a" * 64, record)
    clock.now += session_import_keys.TTL_SECS
    store.save("b" * 64, record)
    # Unreadable, and older than the TTL by its modification time.
    junk = tmp_path / ("c" * 64 + ".json")
    junk.write_text("{not json")
    old = clock.now - session_import_keys.TTL_SECS - 1
    os.utime(junk, (old, old))
    await store.sweep()
    assert sorted(p.stem[0] for p in tmp_path.glob("*.json")) == ["b"]
    assert store._locks == {}


@pytest.mark.asyncio
async def test_the_sweep_leaves_a_record_replaced_after_it_looked(tmp_path, monkeypatch):
    """The sweep saw key A expired; an import of A then wrote a fresh record. The
    removal re-reads under A's lock and keeps the fresh one."""
    clock = _Clock(_START + 5_000_000.0)
    store = session_import_keys.ImportKeyStore(directory=tmp_path, clock=clock)
    record = {
        "session_key": "chat-1",
        "history_key": "dashboard:chat-1",
        "created_at": "2026-12-23T00:00:00+00:00",
        "resume_mode": "prefix",
        "title": "t",
        "messages": 1,
    }
    digest = "a" * 64
    store.save(digest, record)
    clock.now += session_import_keys.TTL_SECS
    real = store._expired_digests

    def looked_then_replaced() -> list[str]:
        found = real()
        store.save(digest, dict(record, session_key="chat-2"))
        return found

    monkeypatch.setattr(store, "_expired_digests", looked_then_replaced)
    await store.sweep()
    assert store.load(digest)["session_key"] == "chat-2"


@pytest.mark.asyncio
async def test_a_sweep_runs_after_a_keyed_import_releases_its_key(state):
    store = session_import_keys.store_for(state)
    clock = _Clock(_START + 9_000_000.0)
    store.clock = clock
    store.directory.mkdir(parents=True)
    stale = store.directory / ("d" * 64 + ".json")
    stale.write_text("{not json")
    old = clock.now - session_import_keys.TTL_SECS - 1
    os.utime(stale, (old, old))
    async with _client(state) as client:
        await _post(client, _valid(import_key="sweep-1"))
        await async_wait_until(lambda: not stale.exists())
    assert len(_records(state)) == 1


def test_an_expired_lookup_leaves_the_file_for_the_sweep(tmp_path):
    """A lookup may be cancelled with its worker still running; it must not unlink."""
    clock = _Clock(_START + 5_000_000.0)
    store = session_import_keys.ImportKeyStore(directory=tmp_path, clock=clock)
    store.save(
        "e" * 64,
        {
            "session_key": "chat-1",
            "history_key": "dashboard:chat-1",
            "created_at": "2026-12-23T00:00:00+00:00",
            "resume_mode": "prefix",
            "title": "t",
            "messages": 1,
        },
    )
    clock.now += session_import_keys.TTL_SECS
    assert store.load("e" * 64) is None
    assert (tmp_path / ("e" * 64 + ".json")).exists()


@pytest.mark.asyncio
async def test_a_refusal_that_leaves_the_transcript_keeps_the_record(state, monkeypatch):
    """The delete witness fired, but a transcript remains (an unreadable read can do
    that): the record stays, and the next lookup decides from the transcript."""
    monkeypatch.setattr(st, "session_was_deleted", lambda *a: True)
    monkeypatch.setattr(st, "session_transcript_remains", lambda *a: True)
    async with _client(state) as client:
        status, body = await _post(client, _valid(import_key="remains-1"))
    assert status == 409, body
    assert len(_records(state)) == 1


@pytest.mark.asyncio
async def test_a_cancelled_import_s_rollback_runs_before_the_key_is_released(tmp_path):
    store = session_import_keys.ImportKeyStore(directory=tmp_path)
    write = asyncio.get_running_loop().create_future()
    forgotten: list[str] = []
    store.forget = lambda digest, key: forgotten.append(key)  # type: ignore[method-assign]
    async with store.hold("", "k") as digest:
        store.track_write(
            digest,
            asyncio.ensure_future(st._forget_after_write(write, store, digest, "chat-9")),
        )
    lock, _users = store._locks[digest]
    assert lock.locked()
    write.set_result(None)
    await async_wait_until(lambda: not store._locks)
    assert forgotten == ["chat-9"]
