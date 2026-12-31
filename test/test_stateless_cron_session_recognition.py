"""A cron key with a second colon is recognised by the transcript of its full key.

A stateless job runs each fire as ``cron:<job>:<run>`` and a sequence step runs
as ``cron:<job>:<agent>`` (persistent) or ``cron:<job>:<run>`` (stateless). The
recognition gate strips the namespace, which leaves ``<job>:<run>``, a name the
persisted-transcript probe refuses for its colon. The run's transcript is the
full key's stem, ``cron_<job>_<run>.jsonl``, and the gate probes that one name
for a ``cron:`` key, so memory_recall, learn_add, learn_remove and learn_update
recognise the run. Each key here is minted by the product's own functions.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from ephemeral_sessions_helpers import _make_app, _make_state

from kiro_crew.cron import CronJob, build_cron_session_context
from kiro_crew.cron_service.identity import cron_sequence_step_keys
from kiro_crew.history import is_incognito_transcript, transcript_stem

#: The gate operations of memory_recall, learn_add, learn_remove, learn_update.
_TOOL_OPERATIONS = ("memory.recall", "learn_add", "lessons.delete", "lessons.update")


def _stateless_run_key() -> str:
    key, _prompt = build_cron_session_context(
        CronJob(id="ab12cd34", name="poll", message="m", persistent_session=False)
    )
    return key


def _persistent_step_key() -> str:
    job = CronJob(id="ab12cd34", name="seq", message="m", persistent_session=True)
    return cron_sequence_step_keys(job, ["reviewer", "writer"])[0]


def _stateless_step_key() -> str:
    job = CronJob(id="ab12cd34", name="seq", message="m", persistent_session=False)
    return cron_sequence_step_keys(job, ["reviewer", "writer"])[1]


_ROWS = {
    "stateless run": _stateless_run_key,
    "persistent sequence step": _persistent_step_key,
    "stateless sequence step": _stateless_step_key,
}


def _write_transcript(tmp_path, key: str, mode: str = "persistent"):
    """The transcript the run writes under *key*, named as the product names it."""
    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    meta = {"_type": "metadata", "created_at": "2026-01-01T00:00:00", "cron_run": "ephemeral"}
    if mode != "persistent":
        meta["memory_mode"] = mode
    path = sess_dir / f"{transcript_stem(key)}.jsonl"
    path.write_text(json.dumps(meta) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.cron._get_memory",
        MagicMock(return_value=MagicMock(vector_store=None)),
    )
    return tmp_path


def test_the_keys_hold_a_second_colon():
    """The premise: every row's key keeps a colon after the namespace strip."""
    for mint in _ROWS.values():
        key = mint()
        assert key.startswith("cron:ab12cd34:"), key
        assert ":" in key.split(":", 1)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("row", sorted(_ROWS))
async def test_learn_add_saves_from_the_run(home, row):
    key = _ROWS[row]()
    _write_transcript(home, key)
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/lessons",
            json={"rule": "remember this", "category": "knowledge"},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("row", sorted(_ROWS))
async def test_every_memory_tool_operation_recognises_the_run(home, row):
    from kiro_crew.dashboard.handlers.cron_caller_session import _recognize_session

    key = _ROWS[row]()
    _write_transcript(home, key)
    state = _make_state(home)
    for operation in _TOOL_OPERATIONS:
        refusal = await _recognize_session(
            state,
            key,
            operation,
            blocks_persisted_mode=is_incognito_transcript,
            memory_route=True,
        )
        assert refusal is None, (operation, refusal and refusal.body)


@pytest.mark.asyncio
async def test_a_run_key_with_no_transcript_is_still_unknown(home):
    (home / "sessions").mkdir(parents=True, exist_ok=True)
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/lessons",
            json={"rule": "x", "category": "knowledge"},
            headers={"X-Session-Key": _stateless_run_key()},
        )
        assert resp.status == 400
        assert (await resp.json())["code"] == "unknown_session"


@pytest.mark.asyncio
async def test_another_runs_transcript_does_not_answer(home):
    """Only the full key's own file counts: a sibling run's or job's does not."""
    _write_transcript(home, "cron:ab12cd34:0000aaaa1111")
    _write_transcript(home, "cron:ab12cd34")
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        for key in ("cron:ab12cd34:ffff2222eeee", "cron:99999999:0000aaaa1111"):
            resp = await client.post(
                "/api/lessons",
                json={"rule": "x", "category": "knowledge"},
                headers={"X-Session-Key": key},
            )
            assert resp.status == 400, key
            assert (await resp.json())["code"] == "unknown_session"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_private_run_transcript_still_blocks_the_write(home, mode):
    key = _stateless_run_key()
    _write_transcript(home, key, mode)
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/lessons",
            json={"rule": "x", "category": "knowledge"},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_an_unreadable_run_header_fails_closed(home):
    """A run transcript whose first line is not a metadata record gives no mode: refused."""
    key = _stateless_run_key()
    sess_dir = home / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (sess_dir / f"{transcript_stem(key)}.jsonl").write_text("not json\n", encoding="utf-8")
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/lessons",
            json={"rule": "x", "category": "knowledge"},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_path_characters_in_the_run_segment_never_leave_sessions(home):
    """The full-key stem folds separators; a file at the naive target never answers."""
    sess_dir = home / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (home / "escape.jsonl").write_text("{}\n", encoding="utf-8")
    (sess_dir / "a").mkdir()
    (sess_dir / "a" / "b.jsonl").write_text("{}\n", encoding="utf-8")
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        for key in ("cron:x:../escape", "cron:x:a/b", "cron:x:a\\b"):
            resp = await client.post(
                "/api/lessons",
                json={"rule": "x", "category": "knowledge"},
                headers={"X-Session-Key": key},
            )
            assert resp.status == 400, key


def test_a_name_past_the_filesystem_limit_is_no_session(home, monkeypatch):
    """A file system error on the existence check answers "no session", never a 500."""
    from pathlib import Path

    from kiro_crew.dashboard.handlers._shared import _probe_full_key_transcript

    def too_long(self):
        raise OSError(36, "File name too long")

    monkeypatch.setattr(Path, "exists", too_long)
    assert _probe_full_key_transcript("cron:ab12cd34:" + "a" * 300) == (False, None)


@pytest.mark.asyncio
async def test_only_cron_keys_get_the_full_key_probe(home):
    """A hook or channel key with the same shape stays refused (not in scope)."""
    keys = ("hook:store:hk1", "channel:ch1:kirocrew")
    for key in keys:
        _write_transcript(home, key)
    state = _make_state(home)
    async with TestClient(TestServer(_make_app(state))) as client:
        for key in keys:
            resp = await client.post(
                "/api/lessons",
                json={"rule": "x", "category": "knowledge"},
                headers={"X-Session-Key": key},
            )
            assert resp.status == 400, key
