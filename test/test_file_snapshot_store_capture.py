"""A turn's cut file-change sides are stored whole, and the Files tab reads them back.

The turn record keeps at most ``_MAX_SNAPSHOT`` characters of a side. Past that
the before is stored whole when the write's snapshot is taken and the after at the
turn-end flush (``chat_turn/file_change_blobs.py``), both off the event loop, and
the record's entry names the pair as ``before_blob`` / ``after_blob``. These tests
pin that a 1 MB and a 30 MB change are stored whole with the record's own
redaction, that a strReplace past the in-memory bound still gets its whole before,
that the on-loop flush composition reads nothing whole, that a failed write and an
older turn carry no ids, and what ``session-file-diff`` and ``snapshot_sides``
answer for a stored and an expired pair.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401
from redaction_structured_cases import github_classic
from test_session_files import (  # noqa: F401
    _Slot,
    _State,
    _write_transcript,
    local_session,
    mock_sel,
)

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_files
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.file_diff import blob_store
from kiro_crew.dashboard.slot_persistence.transcript_merge import (
    compact_older_file_change_copies,
)
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog

_MB = 1024 * 1024
_TOKEN = github_classic(seed=71)  # a token the credential plan redacts


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "file-snapshots"
    monkeypatch.setattr(blob_store, "store_dir", lambda: root)
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 256 * _MB)
    yield root
    assert blob_store.wait_idle(60)


def _text(size: int, seed: str) -> str:
    line = f"{seed}: one line of a large source file\n"
    return (line * (size // len(line) + 1))[:size]


def _blob_text(blob_id: str) -> str:
    path = blob_store.open_blob(blob_id, wait=60)
    assert path is not None, "the stored side is missing"
    return path.read_bytes().decode("utf-8")


def _create_event(path: Path, before: str) -> SimpleNamespace:
    return SimpleNamespace(
        raw_tool_params={"command": "create", "path": str(path)},
        diff_old_text=before,
        diff_path=str(path),
        mcp_server_name="",
    )


def _turn(*snapshots: dict) -> _ChatSlot:
    slot = _ChatSlot("test-blob-capture")
    slot.append("assistant", "done.", "msg msg-a", broadcast=False)
    slot._file_changes = []
    for snapshot in snapshots:
        cr._record_turn_snapshot(slot, snapshot)
    return slot


def _flush(slot: _ChatSlot) -> dict:
    """The worker-thread half of the flush, run here with no event loop."""
    file_meta, _demoted, _dropped = cr._read_and_prepare_file_changes(
        list(slot._file_changes), False
    )
    (entry,) = file_meta["file_changes"]
    return entry


def test_a_one_megabyte_change_is_stored_whole_with_the_records_redaction(
    store: Path, short_tmp_dir: Path
) -> None:
    target = short_tmp_dir / "big.py"
    before = _text(_MB, "before") + f"key = {_TOKEN}\n"
    after = before.replace("before:", "after:", 1) + "tail\n"
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, before))
    assert snapshot["truncated"] and snapshot["before_blob"]
    target.write_text(after, encoding="utf-8")
    entry = _flush(_turn(snapshot))
    # The record keeps what it kept before: here the windows around the change.
    assert len(entry["before"]) <= cr._MAX_SNAPSHOT + len(cr._SNAPSHOT_TRUNCATION_MARKER)
    assert _TOKEN not in entry["before"] and _TOKEN not in entry["after"]
    stored_before, stored_after = _blob_text(entry["before_blob"]), _blob_text(entry["after_blob"])
    assert stored_before == cr.redact(before)
    assert stored_after == cr.redact(after)
    assert _TOKEN not in stored_before and _TOKEN not in stored_after


def test_a_thirty_megabyte_change_reads_back_byte_equal(store: Path, short_tmp_dir: Path) -> None:
    target = short_tmp_dir / "huge.log"
    body = _text(30 * _MB, "row")
    before = body + f"key = {_TOKEN}\n"
    after = "head\n" + before
    target.write_text(before, encoding="utf-8")
    # A non-kiro write shape: the before is read from disk, past the in-memory bound.
    event = SimpleNamespace(
        raw_tool_params={"file_path": str(target), "content": "x"},
        diff_old_text=None,
        diff_path="",
        mcp_server_name="",
        tool_kind="edit",
    )
    (snapshot,) = cr._snapshot_tool_writes(event)
    assert "full_content" not in snapshot and snapshot["before_blob"]
    target.write_text(after, encoding="utf-8")
    entry = _flush(_turn(snapshot))
    stored_before = _blob_text(entry["before_blob"])
    stored_after = _blob_text(entry["after_blob"])
    # Whole and redacted: every line of the body is there, the token is not.
    assert stored_before.startswith(body) and stored_after.startswith("head\n" + body)
    assert _TOKEN not in stored_before and _TOKEN not in stored_after
    assert stored_before == stored_after[len("head\n") :]
    assert entry["after"].startswith("head\n")


def test_a_strreplace_past_the_in_memory_bound_stores_the_proven_before(
    store: Path, short_tmp_dir: Path
) -> None:
    target = short_tmp_dir / "data.txt"
    before = _text(3 * _MB, "data") + "OLD-MARK\n"
    target.write_text(before, encoding="utf-8")
    event = SimpleNamespace(
        raw_tool_params={
            "command": "strReplace",
            "path": str(target),
            "oldStr": "OLD-MARK",
            "newStr": "NEW-MARK",
        },
        diff_old_text="OLD-MARK",
        diff_path=str(target),
        mcp_server_name="",
    )
    (snapshot,) = cr._snapshot_tool_writes(event)
    # The record keeps the fragment it always kept; the whole before is stored.
    assert snapshot["fragment_before"] and snapshot["content"] == "OLD-MARK"
    assert snapshot["before_blob"]
    target.write_text(before.replace("OLD-MARK", "NEW-MARK"), encoding="utf-8")
    entry = _flush(_turn(snapshot))
    assert entry["before_fragment"] is True
    assert _blob_text(entry["before_blob"]) == before
    assert _blob_text(entry["after_blob"]).endswith("NEW-MARK\n")


def test_a_change_within_the_cut_stores_nothing(store: Path, short_tmp_dir: Path) -> None:
    target = short_tmp_dir / "small.py"
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, "a\n"))
    target.write_text("b\n", encoding="utf-8")
    entry = _flush(_turn(snapshot))
    assert "before_blob" not in entry and "after_blob" not in entry
    assert not store.exists() or list(store.iterdir()) == []


def test_a_small_before_pairs_with_a_cut_after(store: Path, short_tmp_dir: Path) -> None:
    target = short_tmp_dir / "grows.py"
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, "small\n"))
    after = _text(_MB, "grown")
    target.write_text(after, encoding="utf-8")
    entry = _flush(_turn(snapshot))
    assert _blob_text(entry["before_blob"]) == "small\n"
    assert _blob_text(entry["after_blob"]) == cr.redact(after)


def test_a_failed_write_carries_no_ids(store: Path, short_tmp_dir: Path) -> None:
    target = short_tmp_dir / "failed.py"
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, _text(_MB, "x")))
    target.write_text(_text(_MB, "y"), encoding="utf-8")
    slot = _turn(snapshot)
    slot._file_changes[0]["unverified_write"] = True
    entry = _flush(slot)
    assert entry.get("omitted_reason") == "unverified_write"
    assert "before_blob" not in entry and "after_blob" not in entry


def test_the_on_loop_flush_reads_nothing_whole(
    store: Path, short_tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = short_tmp_dir / "onloop.py"
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, _text(_MB, "x")))
    target.write_text(_text(_MB, "y"), encoding="utf-8")
    slot = _turn(snapshot)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the on-loop composition stored a side")

    # Every capture names its side first, so a refusal there catches any store call.
    monkeypatch.setattr(blob_store, "captured_text_id", refuse)
    cr._flush_file_changes(slot)
    (entry,) = slot.messages[-1]["meta"]["file_changes"]
    # A before stored at snapshot time is not a pair without its after.
    assert "before_blob" not in entry and "after_blob" not in entry


@pytest.mark.asyncio
async def test_the_awaited_flush_stores_off_the_loop(
    store: Path, short_tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = short_tmp_dir / "offloop.py"
    before, after = _text(_MB, "x"), _text(_MB, "y")
    (snapshot,) = await asyncio.to_thread(cr._snapshot_tool_writes, _create_event(target, before))
    target.write_text(after, encoding="utf-8")
    slot = _turn(snapshot)
    loop_thread = threading.get_ident()
    threads: list[int] = []
    real = blob_store.captured_text_id

    def tracked(text, **kwargs):
        threads.append(threading.get_ident())
        return real(text, **kwargs)

    monkeypatch.setattr(blob_store, "captured_text_id", tracked)
    await cr._flush_file_changes_off_loop(slot)
    (entry,) = slot.messages[-1]["meta"]["file_changes"]
    assert threads and loop_thread not in threads
    ids = (entry["before_blob"], entry["after_blob"])
    texts = await asyncio.to_thread(lambda: [_blob_text(i) for i in ids])
    assert texts == [cr.redact(before), cr.redact(after)]


def test_an_older_turn_loses_its_ids_with_its_copies() -> None:
    entry = {
        "path": "/p",
        "before": "",
        "after": "",
        "content_omitted": True,
        "before_blob": "a" * 64,
        "after_blob": "b" * 64,
    }
    row = {"role": "assistant", "content": "", "meta": {"file_changes": [entry]}}
    lines = [json.dumps(row) + "\n"]
    compacted, originals = compact_older_file_change_copies(lines, keep_rows=0)
    assert originals == lines
    (kept,) = json.loads(compacted[0])["meta"]["file_changes"]
    assert "before_blob" not in kept and "after_blob" not in kept
    assert kept["omitted_reason"] == "older_turn"


def _recorded(tmp_path: Path, target: str, entry: dict) -> tuple[_State, _Slot]:
    log = ConversationLog(tmp_path / "history")
    slot = _Slot("s")
    row = {
        "role": "assistant",
        "content": "",
        "ts": "2026-01-01T00:00:01",
        "meta": {"file_changes": [{"path": target, **entry}]},
    }
    _write_transcript(log, slot_history_key(slot), [row])
    return _State(log, s=slot), slot


async def _diff(state: _State, path: str) -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_get(
        "/api/project/session-file-diff", session_files.api_project_session_file_diff
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(
            "/api/project/session-file-diff", params={"slot": "s", "path": path}
        )
        return resp.status, await resp.json()


def _cut_entry() -> tuple[dict, str, str]:
    before, after = _text(_MB, "b"), _text(_MB, "a")
    before_id = blob_store.put_text(before)
    after_id = blob_store.put_text(after)
    assert before_id and after_id
    entry = {
        "before": before[:100],
        "after": after[:100],
        "truncated": True,
        "before_fragment": False,
        "before_blob": before_id,
        "after_blob": after_id,
    }
    return entry, before, after


@pytest.mark.asyncio
async def test_a_cut_pair_with_stored_sides_is_a_snapshot_not_an_inline_pair(
    store: Path, short_tmp_dir: Path, tmp_path: Path, mock_sel  # noqa: F811
) -> None:
    """A client reading only the inline pair sees none; ``snapshot`` names the paged diff."""
    target = str(short_tmp_dir / "big.py")
    entry, before, after = await asyncio.to_thread(_cut_entry)
    state, _slot = _recorded(tmp_path, target, entry)
    status, body = await _diff(state, target)
    assert status == 200
    assert body == {
        "path": target,
        "available": False,
        "before": "",
        "after": "",
        "snapshot": True,
        "before_blob": entry["before_blob"],
        "after_blob": entry["after_blob"],
    }
    sides = await asyncio.to_thread(session_files.snapshot_sides, "s", target, state=state)
    assert sides[2] == "ok"
    assert sides[0].read_bytes() == before.encode() and sides[1].read_bytes() == after.encode()


def _localized_edit_entry(target: Path) -> tuple[dict, str, str]:
    """A real capture of a one-line edit near line 9001 of a 430,000-character file."""
    lines = [f"line {i:06d} of a large file\n" for i in range(1, 15_000)]
    before = "".join(lines)[:430_000]
    assert len(before) > cr._MAX_SNAPSHOT
    after = before.replace("line 009001 of", "line 009001 EDITED of", 1)
    (snapshot,) = cr._snapshot_tool_writes(_create_event(target, before))
    target.write_text(after, encoding="utf-8")
    entry = _flush(_turn(snapshot))
    return entry, before, after


@pytest.mark.asyncio
async def test_stored_whole_sides_win_over_a_large_edits_inline_excerpt(
    store: Path, short_tmp_dir: Path, tmp_path: Path, mock_sel  # noqa: F811
) -> None:
    """The excerpt windows read as a whole pair; the stored sides are the file."""
    target = short_tmp_dir / "large.txt"
    entry, before, after = await asyncio.to_thread(_localized_edit_entry, target)
    # The precondition the defect needs: the inline pair passes as whole.
    assert session_files.change_pair(entry) is not None
    assert session_files.change_blobs(entry) is not None
    state, _slot = _recorded(tmp_path, str(target), entry)
    status, body = await _diff(state, str(target))
    assert status == 200
    # The excerpt windows ride beside the ids for a client that cannot page.
    excerpt = session_files.change_pair(entry)
    assert body == {
        "path": str(target),
        "available": True,
        "before": excerpt[0],
        "after": excerpt[1],
        "snapshot": True,
        "before_blob": entry["before_blob"],
        "after_blob": entry["after_blob"],
    }
    assert "line 009001 EDITED of" in body["after"]
    old, new, reason = await asyncio.to_thread(
        session_files.snapshot_sides, "s", str(target), state=state
    )
    assert reason == "ok"
    assert old.read_text(encoding="utf-8") == before
    new_lines = new.read_text(encoding="utf-8").splitlines()
    assert new_lines[9000] == "line 009001 EDITED of a large file"


@pytest.mark.asyncio
async def test_an_expired_stored_side_beside_an_excerpt_serves_the_excerpt(
    store: Path, short_tmp_dir: Path, tmp_path: Path, mock_sel  # noqa: F811
) -> None:
    """The inline route keeps the record's excerpt; the paged snapshot base says expired."""
    target = short_tmp_dir / "large.txt"
    entry, _before, _after = await asyncio.to_thread(_localized_edit_entry, target)
    assert await asyncio.to_thread(blob_store.wait_idle, 60)
    (store / entry["before_blob"]).unlink()
    state, _slot = _recorded(tmp_path, str(target), entry)
    status, body = await _diff(state, str(target))
    assert status == 200
    excerpt = session_files.change_pair(entry)
    assert body == {
        "path": str(target),
        "available": True,
        "before": excerpt[0],
        "after": excerpt[1],
    }
    sides = await asyncio.to_thread(session_files.snapshot_sides, "s", str(target), state=state)
    assert sides == (None, None, "snapshot_expired")


@pytest.mark.asyncio
async def test_an_expired_stored_side_says_so(
    store: Path, short_tmp_dir: Path, tmp_path: Path, mock_sel  # noqa: F811
) -> None:
    target = str(short_tmp_dir / "big.py")
    entry, _before, _after = await asyncio.to_thread(_cut_entry)
    (store / entry["after_blob"]).unlink()
    state, _slot = _recorded(tmp_path, target, entry)
    status, body = await _diff(state, target)
    assert status == 200
    assert body["available"] is False and body["reason"] == "snapshot_expired"
    assert "snapshot" not in body
    sides = await asyncio.to_thread(session_files.snapshot_sides, "s", target, state=state)
    assert sides == (None, None, "snapshot_expired")


@pytest.mark.asyncio
async def test_snapshot_sides_answers_a_whole_inline_pair_as_text(
    store: Path, short_tmp_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A zero store budget refuses every write, so an inline pair that went
    # through the store would read as missing; the pair needs no store at all.
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)
    target = str(short_tmp_dir / "small.py")
    state, slot = _recorded(
        tmp_path, target, {"before": "a\n", "after": "b\n", "before_fragment": False}
    )
    assert await asyncio.to_thread(session_files.snapshot_sides, "s", target, state=state) == (
        "a\n",
        "b\n",
        "ok",
    )
    assert not store.exists() or not any(store.iterdir())
    slot._file_changes = [{"path": target}]
    assert await asyncio.to_thread(session_files.snapshot_sides, "s", target, state=state) == (
        None,
        None,
        "still_changing",
    )
    assert await asyncio.to_thread(
        session_files.snapshot_sides, "s", str(short_tmp_dir / "other.py"), state=state
    ) == (None, None, "not_edited")
