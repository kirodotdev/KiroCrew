"""A reply thread on a Bot's message opens after the chat's transcript size-rotated.

A size rotation moves the transcript's oldest rows into ``sessions/archive/`` and
the live file keeps only the newest ``_SESSION_KEEP_LINES``. Slot detail still
pages those rows in, so their threads must open and take replies. The size
limits are lowered so a small chat rotates through the same code a 10 MB one
runs; no network, gateway or clock.
"""

from __future__ import annotations

import hashlib

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import history
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_threads import api_chat_thread_detail
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.members import DM_SLOT_MODE

_SLOT = "member-radar"


def M(tag: str) -> str:
    return "m-" + hashlib.sha256(tag.encode()).hexdigest()[:16]


@pytest.fixture(autouse=True)
def _threads_on():
    from kiro_crew.config import live

    cfg = KiroCrewConfig()
    cfg.dashboard.crewmate_threads = True
    live.reset_for_tests()
    live.watch().prime(cfg)
    chat_threads._in_flight.clear()
    yield
    chat_threads._in_flight.clear()


def _client(state) -> TestClient:
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/chat/threads/{mid}", api_chat_thread_detail)
    return TestClient(TestServer(app))


def _rotated_chat(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 4096)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 16)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(_SLOT, agent="Radar", mode=DM_SLOT_MODE)
    log = state.conversation_log
    key = slot_history_key(slot)
    for i in range(41):
        log.append(key, "user", f"question {i} " + "x" * 60, mid=M(f"q{i}"))
        log.append(key, "assistant", f"answer {i} " + "y" * 60, mid=M(f"a{i}"))
    live_mids = {(r.get("meta") or {}).get("mid") for r in log.read_messages_chained(key)}
    archived = {(r.get("meta") or {}).get("mid") for r in log.read_rotated_messages_chained(key)}
    assert M("a0") in archived and M("a0") not in live_mids
    return state, slot


@pytest.mark.asyncio
async def test_a_thread_on_an_archived_message_opens(tmp_path, monkeypatch):
    state, _ = _rotated_chat(tmp_path, monkeypatch)
    async with _client(state) as client:
        resp = await client.get(f"/api/chat/threads/{M('a0')}", params={"slot": _SLOT})
        assert resp.status == 200
        assert (await resp.json())["parent"]["content"].startswith("answer 0 ")
        resp = await client.get(f"/api/chat/threads/{M('missing')}", params={"slot": _SLOT})
        assert resp.status == 404
        assert (await resp.json())["code"] == "parent_not_found"


def test_the_store_takes_a_reply_on_an_archived_message(tmp_path, monkeypatch):
    state, slot = _rotated_chat(tmp_path, monkeypatch)
    log = state.conversation_log
    key = slot_history_key(slot)
    identity = log.thread_transcript_identity(key)
    reply = chat_threads._new_reply("user", "still there?")
    kwargs = {"max_replies": 5, "max_total": 50, "expected_created_at": identity}
    assert log.append_thread_reply(key, M("a0"), reply, **kwargs) == "ok"
    assert log.append_thread_reply(key, M("missing"), reply, **kwargs) == "unflushed"
    assert [r["content"] for r in log.read_threads(key)[M("a0")]] == ["still there?"]


def test_the_store_reads_the_archive_outside_the_lock_and_only_on_a_live_miss(
    tmp_path, monkeypatch
):
    import contextlib

    state, slot = _rotated_chat(tmp_path, monkeypatch)
    log = state.conversation_log
    key = slot_history_key(slot)
    held = {"lock": False}
    archive_reads: list[bool] = []
    real_locked = log._locked
    real_rotated = log.read_rotated_messages_chained

    @contextlib.contextmanager
    def locked(k):
        with real_locked(k):
            held["lock"] = True
            try:
                yield
            finally:
                held["lock"] = False

    def rotated(k):
        archive_reads.append(held["lock"])
        return real_rotated(k)

    monkeypatch.setattr(log, "_locked", locked)
    monkeypatch.setattr(log, "read_rotated_messages_chained", rotated)
    kwargs = {
        "max_replies": 5,
        "max_total": 50,
        "expected_created_at": log.thread_transcript_identity(key),
    }
    live_reply = chat_threads._new_reply("user", "on a live row")
    assert log.append_thread_reply(key, M("a40"), live_reply, **kwargs) == "ok"
    assert archive_reads == []
    archived_reply = chat_threads._new_reply("user", "on an archived row")
    assert log.append_thread_reply(key, M("a0"), archived_reply, **kwargs) == "ok"
    assert archive_reads == [False]


@pytest.mark.asyncio
async def test_an_unreadable_archive_answers_unavailable_not_gone(tmp_path, monkeypatch):
    state, _ = _rotated_chat(tmp_path, monkeypatch)

    def unreadable(_key):
        raise OSError("segment vanished mid-read")

    monkeypatch.setattr(state.conversation_log, "read_rotated_messages_chained", unreadable)
    async with _client(state) as client:
        resp = await client.get(f"/api/chat/threads/{M('a0')}", params={"slot": _SLOT})
        assert resp.status == 503
        assert (await resp.json())["code"] == "threads_unavailable"


def test_a_legacy_transcript_takes_a_reply_on_an_archived_message(tmp_path, monkeypatch):
    state, slot = _rotated_chat(tmp_path, monkeypatch)
    log = state.conversation_log
    key = slot_history_key(slot)
    reply = chat_threads._new_reply("user", "no identity captured")
    kwargs = {"max_replies": 5, "max_total": 50, "expected_created_at": None}
    assert log.append_thread_reply(key, M("a0"), reply, **kwargs) == "ok"
    assert log.append_thread_reply(key, M("missing"), reply, **kwargs) == "replaced"


@pytest.mark.asyncio
async def test_a_thread_on_the_first_live_message_keeps_its_archived_context(tmp_path, monkeypatch):
    """A parent at the start of the live rows takes its context from the archive."""
    state, slot = _rotated_chat(tmp_path, monkeypatch)
    log = state.conversation_log
    key = slot_history_key(slot)
    first = log.read_messages_chained(key)[0]
    archived = [
        r for r in log.read_rotated_messages_chained(key) if r.get("role") in ("user", "assistant")
    ]
    found = await chat_threads._lookup_parent(state, slot, first["meta"]["mid"])
    assert found is not None
    parent, context = found
    assert parent["content"] == first["content"]
    assert [r["content"] for r in context] == [
        r["content"] for r in archived[-chat_threads._CONTEXT_BEFORE_PARENT :]
    ]


@pytest.mark.asyncio
async def test_opening_a_thread_on_a_live_message_reads_no_archive(tmp_path, monkeypatch):
    """The panel shows only the parent, so the first live message's thread opens without it."""
    state, slot = _rotated_chat(tmp_path, monkeypatch)
    log = state.conversation_log
    first = log.read_messages_chained(slot_history_key(slot))[0]
    reads: list[str] = []
    for name in ("read_messages_chained_full", "read_rotated_messages_chained"):
        monkeypatch.setattr(log, name, lambda key, _name=name: reads.append(_name) or [])
    async with _client(state) as client:
        resp = await client.get(f"/api/chat/threads/{first['meta']['mid']}", params={"slot": _SLOT})
        assert resp.status == 200
        assert (await resp.json())["parent"]["content"] == first["content"]
    assert reads == []
