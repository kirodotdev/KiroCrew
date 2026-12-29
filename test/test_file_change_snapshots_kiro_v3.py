"""File-change snapshots for kiro-cli's v3 write tools, whose arguments name no command.

The v3 engine sends ``fs_write`` / ``fs_append`` as ``{path, text}`` and
``str_replace`` as ``{path, oldStr, newStr, replace_all}``, and names the file in
its diff content block as a ``file://`` URI. The frames below copy the shapes a
live kiro-cli 2.35.1 ``--agent-engine v3`` session wrote for a create, a replace
and an append of one file (only the path and the session ids are changed). The
older ``command`` shapes are covered in ``test_file_change_snapshots.py``.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import Any
from urllib.request import url2pathname

import pytest
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401
from file_change_snapshots_helpers import _LANDS, _persisted_meta, _snapshot_turn
from turn_harness import APPROVED, Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.chat_runner import (
    _MAX_SNAPSHOT,
    _content_block_path,
    _snapshot_write_target,
)
from kiro_crew.tool_row_prefix import tool_row_kind

BEFORE = "one\ntwo\nthree\n"
REPLACED = "one\nTWO\nthree\n"
AFTER = "one\nTWO\nthree\nfour"


def _create_frames(path: Path) -> list[dict[str, Any]]:
    args = {"path": str(path), "text": BEFORE}
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-write",
            "title": "Write File",
            "kind": "edit",
            "status": "pending",
            "rawInput": args,
            "locations": [{"path": str(path)}],
        },
        {"sessionUpdate": "tool_call_update", "toolCallId": "call-write", "rawInput": args},
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-write",
            "title": "Write File",
            "status": "completed",
            "rawInput": args,
            "content": [{"type": "diff", "path": path.as_uri(), "oldText": "", "newText": BEFORE}],
        },
    ]


def _replace_frames(path: Path) -> list[dict[str, Any]]:
    args = {"path": str(path), "oldStr": "two", "newStr": "TWO", "replace_all": False}
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-replace",
            "title": "Replace in File",
            "kind": "edit",
            "status": "pending",
            "rawInput": {"path": str(path), "oldStr": "two", "newStr": "TWO"},
            "locations": [{"path": str(path)}],
        },
        # The placeholder block a replace sends before its real one: no path,
        # empty texts. Read as a before it would claim the file was created.
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-replace",
            "rawInput": args,
            "content": [{"type": "diff", "path": "", "oldText": "", "newText": ""}],
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-replace",
            "title": "Replace in File",
            "status": "completed",
            "rawInput": args,
            "content": [
                {"type": "diff", "path": path.as_uri(), "oldText": BEFORE, "newText": REPLACED}
            ],
        },
    ]


def _append_frames(path: Path) -> list[dict[str, Any]]:
    args = {"path": str(path), "text": "four"}
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-append",
            "title": "Append to File",
            "kind": "edit",
            "status": "pending",
            "rawInput": {"path": str(path)},
        },
        {"sessionUpdate": "tool_call_update", "toolCallId": "call-append", "rawInput": args},
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-append",
            "title": "Append to File",
            "status": "completed",
            "rawInput": args,
            "content": [
                {"type": "diff", "path": path.as_uri(), "oldText": REPLACED, "newText": AFTER}
            ],
        },
    ]


def _events(frames: list[dict[str, Any]]) -> list[AcpEvent]:
    events: list[AcpEvent] = []
    for frame in frames:
        parsed = parse_session_update(frame)
        assert parsed, frame
        events.extend(parsed)
    return events


def _snapshots(frames: list[dict[str, Any]]) -> list[dict | None]:
    return [
        _snapshot_write_target(
            e.raw_tool_params, diff_old_text=e.diff_old_text, diff_path=e.diff_path
        )
        for e in _events(frames)
        if e.kind in (EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE)
    ]


class TestCommandlessWriteSnapshot:
    @pytest.mark.parametrize(
        ("frames", "before"),
        [(_create_frames, ""), (_replace_frames, BEFORE), (_append_frames, REPLACED)],
        ids=["create", "replace", "append"],
    )
    def test_only_the_block_naming_the_file_gives_the_before(
        self, short_tmp_dir: Path, frames, before
    ):
        # The file already holds the finished write: a disk read on any frame
        # would record it as the before. Only the content block may, except a
        # replace's strReplace reconstruction, marked for its block to replace.
        f = short_tmp_dir / "a.txt"
        f.write_text(AFTER)
        *earlier, last = _snapshots(frames(f))
        assert all(snap is None or snap["args_before"] for snap in earlier)
        assert "args_before" not in last
        assert last is not None
        assert last["path"] == str(f)
        assert last["content"] == before
        assert last["full_content"] == before
        assert last["truncated"] is False

    def test_a_crlf_before_is_folded_like_the_disk_after(self, short_tmp_dir: Path):
        # The turn-end after is read from disk with newlines folded to LF, so
        # an unfolded CRLF before would mark every line changed.
        f = short_tmp_dir / "a.txt"
        snap = _snapshot_write_target(
            {"path": str(f), "oldStr": "two", "newStr": "TWO", "replace_all": False},
            diff_old_text="one\r\ntwo\r\nthree\r",
            diff_path=f.as_uri(),
        )
        assert snap is not None
        assert snap["content"] == "one\ntwo\nthree\n"
        assert snap["full_content"] == "one\ntwo\nthree\n"

    def test_a_crlf_create_block_is_folded_too(self, short_tmp_dir: Path):
        f = short_tmp_dir / "a.txt"
        snap = _snapshot_write_target(
            {"command": "create", "path": str(f)}, diff_old_text="one\r\ntwo\r\n", diff_path=str(f)
        )
        assert snap is not None
        assert snap["content"] == "one\ntwo\n"
        assert snap["full_content"] == "one\ntwo\n"

    def test_a_home_relative_path_matches_its_absolute_block(
        self, short_tmp_dir: Path, monkeypatch
    ):
        monkeypatch.setenv("HOME", str(short_tmp_dir))
        monkeypatch.setenv("USERPROFILE", str(short_tmp_dir))
        f = short_tmp_dir / "a.txt"
        snap = _snapshot_write_target(
            {"path": "~/a.txt", "text": "x"}, diff_old_text="old\n", diff_path=f.as_uri()
        )
        assert snap is not None and snap["content"] == "old\n"

    def test_a_block_naming_another_file_records_nothing(self, short_tmp_dir: Path):
        f = short_tmp_dir / "a.txt"
        other = short_tmp_dir / "b.txt"
        snap = _snapshot_write_target(
            {"path": str(f), "text": "x"}, diff_old_text="", diff_path=other.as_uri()
        )
        assert snap is None

    @pytest.mark.parametrize(
        "diff_path",
        ["file://other-host/tmp/a.txt", "https://example.invalid/a.txt", ""],
        ids=["remote-host", "other-scheme", "empty"],
    )
    def test_a_block_with_no_local_path_records_nothing(self, short_tmp_dir: Path, diff_path: str):
        f = short_tmp_dir / "a.txt"
        assert (
            _snapshot_write_target(
                {"path": str(f), "text": "x"}, diff_old_text="", diff_path=diff_path
            )
            is None
        )

    def test_a_plain_path_block_is_read_like_a_uri(self, short_tmp_dir: Path):
        f = short_tmp_dir / "a.txt"
        snap = _snapshot_write_target(
            {"path": str(f), "text": "x"}, diff_old_text="old\n", diff_path=str(f)
        )
        assert snap is not None and snap["content"] == "old\n"

    def test_an_encoded_drive_colon_reads_as_a_literal_one(self):
        # kiro-cli on Windows writes the drive colon as %3A; it must name the same
        # path a literal colon does, on every platform's url2pathname.
        assert _content_block_path("file:///d%3A/proj/a.txt") == url2pathname("/d:/proj/a.txt")
        assert _content_block_path("file:///d%3a/proj/a.txt") == url2pathname("/d:/proj/a.txt")

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows drive spelling")
    def test_a_windows_block_with_an_encoded_lowercase_drive_is_recorded(self, short_tmp_dir: Path):
        # The block shape a live kiro-cli v3 session on Windows sends:
        # file:///d%3A/... for a call whose path says D:\...
        f = short_tmp_dir / "a.txt"
        f.write_text("old\n")
        posix = f.as_posix()
        block = "file:///" + posix[0].lower() + "%3A" + posix[2:]
        snap = _snapshot_write_target(
            {"path": str(f), "oldStr": "old", "newStr": "new"},
            diff_old_text="old\n",
            diff_path=block,
        )
        assert snap is not None and snap["path"] == str(f)

    def test_a_space_in_the_path_survives_the_uri(self, short_tmp_dir: Path):
        f = short_tmp_dir / "my notes.txt"
        snap = _snapshot_write_target(
            {"path": str(f), "text": "x"}, diff_old_text="old\n", diff_path=f.as_uri()
        )
        assert snap is not None and snap["path"] == str(f)

    @pytest.mark.parametrize(
        "params",
        [
            {"file_path": "/tmp/a.txt", "content": "x"},
            {"path": "/tmp/a.txt", "text": "x", "mode": "overwrite"},
            {"path": "", "text": "x"},
            {"path": 3, "text": "x"},
        ],
        ids=["other-harness-keys", "unknown-key", "empty-path", "non-string-path"],
    )
    def test_other_shapes_still_record_nothing(self, params: dict):
        assert (
            _snapshot_write_target(params, diff_old_text="", diff_path="file:///tmp/a.txt") is None
        )

    def test_a_sensitive_path_records_nothing(self):
        path = str(Path.home() / ".aws" / "credentials")
        snap = _snapshot_write_target(
            {"path": path, "text": "x"}, diff_old_text="secret", diff_path=Path(path).as_uri()
        )
        assert snap is None


class TestCommandlessWriteTurn:
    @pytest.mark.asyncio
    async def test_a_v3_turn_attaches_the_changed_file_card(self, short_tmp_dir: Path):
        f = short_tmp_dir / "a.txt"
        f.write_text(AFTER)
        # Each completed frame parses into the call's result and its last
        # refinement, so the events below carry their own results.
        record = await _snapshot_turn(
            *_events(_create_frames(f)),
            *_events(_replace_frames(f)),
            *_events(_append_frames(f)),
            *_LANDS,
        )
        assert record.stop_reason == STOP_REASON_END_TURN
        changes = _persisted_meta(record, "done").get("file_changes")
        assert changes is not None, "a v3 turn that wrote a file must record it"
        [entry] = changes
        assert entry["path"] == str(f)
        # The first write's before is kept: the card shows the whole turn's change.
        assert entry["before"] == ""
        assert entry["after"] == AFTER

    @pytest.mark.skipif(sys.platform == "win32", reason="two leading slashes name a share there")
    @pytest.mark.parametrize("host", ["server", socket.gethostname()], ids=["other", "own-name"])
    def test_a_uri_with_two_leading_slashes_keeps_its_first_folder(self, host: str):
        # From Python 3.14 ``url2pathname`` refuses the first and drops the second's host.
        assert _content_block_path(f"file:////{host}/a%20b.md") == f"//{host}/a b.md"

    @pytest.mark.skipif(sys.platform == "win32", reason="two leading slashes name a share there")
    @pytest.mark.asyncio
    async def test_a_write_to_a_path_with_two_leading_slashes_keeps_its_card(
        self, short_tmp_dir: Path
    ):
        # Its URI is ``file:////...``, which ``url2pathname`` refuses from Python 3.14.
        f = Path("/" + str(short_tmp_dir / "a.txt"))
        f.write_text(BEFORE)
        record = await _snapshot_turn(*_events(_create_frames(f)), *_LANDS)
        assert [c["path"] for c in _persisted_meta(record, "done")["file_changes"]] == [str(f)]

    @pytest.mark.asyncio
    async def test_a_replace_block_outranks_its_reconstruction(self, short_tmp_dir: Path):
        # The disk holds a later append too, so reversing the replace gives a
        # before the file never held. The call's own block names the real one.
        f = short_tmp_dir / "a.txt"
        f.write_text(AFTER)
        record = await _snapshot_turn(*_events(_replace_frames(f)), *_LANDS)
        [entry] = _persisted_meta(record, "done")["file_changes"]
        assert entry["before"] == BEFORE


def _read_frames(path: Path) -> list[dict[str, Any]]:
    args = {"path": str(path)}
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-read",
            "title": "Read File",
            "kind": "read",
            "status": "pending",
            "rawInput": args,
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-read",
            "status": "completed",
            "rawInput": args,
        },
    ]


def _legacy_create_frames(path: Path) -> list[dict[str, Any]]:
    args = {"command": "create", "path": str(path), "file_text": BEFORE}
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-legacy",
            "title": "Write File",
            "kind": "edit",
            "status": "pending",
            "rawInput": args,
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call-legacy",
            "status": "completed",
            "rawInput": args,
        },
    ]


def _tool_row_stamps(record: Any) -> dict[str, Any]:
    """Each persisted tool row's ``file_change_recorded`` stamp, by tool_call_id."""
    stamps: dict[str, Any] = {}
    for row in record.rows("tool"):
        meta = row.get("meta") or {}
        if meta.get("tool_call_id"):
            stamps.setdefault(meta["tool_call_id"], meta.get("file_change_recorded"))
    return stamps


class TestRecordedWriteStamp:
    """A write the changed-files card records stamps its tool row, so the
    dashboard may fold that row's diff card (rfc-fold-recorded-edit-cards.md)."""

    @pytest.mark.asyncio
    async def test_a_recorded_v3_write_stamps_its_row_and_a_read_does_not(
        self, short_tmp_dir: Path
    ):
        f = short_tmp_dir / "a.txt"
        f.write_text(AFTER)
        record = await _snapshot_turn(
            *_events(_read_frames(f)),
            *_events(_create_frames(f)),
            *_events(_replace_frames(f)),
            *_events(_append_frames(f)),
            *_LANDS,
        )
        stamps = _tool_row_stamps(record)
        assert stamps.get("call-write") is True
        assert stamps.get("call-replace") is True
        assert stamps.get("call-append") is True
        assert "call-read" in stamps
        assert stamps["call-read"] is None
        # An append's first frame names no text, so the open tab learns its
        # stamp from a patch keyed on the call row.
        [append_row] = [
            row
            for row in record.rows("tool")
            if (row.get("meta") or {}).get("tool_call_id") == "call-append"
        ]
        patched = [
            frame.payload.get("ts")
            for frame in record.frames("chat_message_update")
            if (frame.payload.get("meta") or {}).get("file_change_recorded") is True
        ]
        assert append_row["ts"] in patched

    @pytest.mark.asyncio
    async def test_a_write_snapshotted_on_its_call_stamps_the_row_it_appends(
        self, short_tmp_dir: Path
    ):
        f = short_tmp_dir / "b.txt"
        f.write_text(BEFORE)
        record = await _snapshot_turn(*_events(_legacy_create_frames(f)), *_LANDS)
        assert _tool_row_stamps(record).get("call-legacy") is True

    @pytest.mark.asyncio
    async def test_a_refused_sensitive_write_leaves_its_row_unstamped(self):
        path = Path.home() / ".aws" / "credentials"
        frames = _create_frames(path)
        record = await _snapshot_turn(*_events(frames), *_LANDS)
        stamps = _tool_row_stamps(record)
        assert "call-write" in stamps
        assert stamps["call-write"] is None

    @pytest.mark.asyncio
    async def test_an_approval_between_call_and_update_stamps_the_call_row(
        self, short_tmp_dir: Path
    ):
        # The approval appends an Approved: row for the same call. Only the
        # Tool: row draws the diff card, so the stamp must land there, and the
        # open tab must be told about that row, not the newest one.
        f = short_tmp_dir / "a.txt"
        f.write_text(AFTER)
        first, *rest = _events(_append_frames(f))
        prompt = AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="req-1",
            tool_call_id="call-append",
            title="Append to File",
            tool_kind="edit",
        )
        record = await run_turn(
            TurnScript(events=[first, prompt, *rest, *_LANDS], answers={"req-1": APPROVED}),
            slot=SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")]),
        )
        rows = [
            row
            for row in record.rows("tool")
            if (row.get("meta") or {}).get("tool_call_id") == "call-append"
        ]
        calls = [row for row in rows if tool_row_kind(row.get("content", "")) == "call"]
        others = [row for row in rows if tool_row_kind(row.get("content", "")) != "call"]
        assert calls, rows
        assert others, "the approval must leave its own row for this test to mean anything"
        assert [row["meta"].get("file_change_recorded") for row in calls] == [True]
        assert all(row["meta"].get("file_change_recorded") is None for row in others)
        stamped_ts = {
            frame.payload.get("ts")
            for frame in record.frames("chat_message_update")
            if (frame.payload.get("meta") or {}).get("file_change_recorded") is True
        }
        assert stamped_ts == {calls[0]["ts"]}


@pytest.fixture
def large() -> tuple[str, str, str]:
    """A file past the size at which kiro-cli v3 stops sending a successful
    str_replace's diff block, but within the per-file snapshot cap, so both
    sides of its card are stored whole; then the file after each of two edits."""
    text = "".join(f"row {i:05d}\n" for i in range(13_000)) + "alpha\nbeta\n"
    assert len(text) < _MAX_SNAPSHOT
    one = text.replace("alpha", "ALPHA")
    return text, one, one.replace("beta", "BETA")


def _large_replace_frames(
    call_id: str,
    path: Path,
    old: str,
    new: str,
    *,
    fails_on: str | None = None,
    status: str = "",
) -> list[dict[str, Any]]:
    """A v3 str_replace of a large file: no diff block when it succeeds.

    *fails_on* is the file's text when the call fails, as the whole-file block
    (empty ``newText``) a failed call sends. *status* overrides the terminal one.
    """
    args = {"path": str(path), "oldStr": old, "newStr": new, "replace_all": False}
    last: dict[str, Any] = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "title": "Replace in File",
        "status": status or ("completed" if fails_on is None else "failed"),
        "rawInput": args,
    }
    if fails_on is not None:
        last["content"] = [
            {"type": "diff", "path": path.as_uri(), "oldText": fails_on, "newText": ""}
        ]
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": "Replace in File",
            "kind": "edit",
            "status": "pending",
            "rawInput": {"path": str(path), "oldStr": old, "newStr": new},
            "locations": [{"path": str(path)}],
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "rawInput": args,
            "content": [{"type": "diff", "path": "", "oldText": "", "newText": ""}],
        },
        last,
    ]


def _lands_before_last(frames: list[dict[str, Any]], write: Do) -> list[Any]:
    """The call's events with *write* run before its terminal frame, as the tool writes."""
    *calls, last = frames
    return [*_events(calls), write, *_events([last])]


class TestLargeFileReplace:
    @pytest.mark.asyncio
    async def test_a_failed_replace_that_left_the_file_alone_is_dropped(self, short_tmp_dir, large):
        LARGE, _, _ = large
        f = short_tmp_dir / "big.ts"
        f.write_text(LARGE)
        record = await _snapshot_turn(
            *_events(_large_replace_frames("call-miss", f, "gamma", "GAMMA", fails_on=LARGE)),
            *_LANDS,
        )
        assert "file_changes" not in _persisted_meta(record, "done")

    @pytest.mark.asyncio
    async def test_a_failed_replace_that_changed_the_file_shows_that_change(
        self, short_tmp_dir, large
    ):
        LARGE, LARGE_ONE, _ = large
        f = short_tmp_dir / "big.ts"
        f.write_text(LARGE)
        frames = _large_replace_frames("call-miss", f, "gamma", "GAMMA", fails_on=LARGE)
        record = await _snapshot_turn(
            *_lands_before_last(frames, Do(lambda ctx: f.write_text(LARGE_ONE))), *_LANDS
        )
        (entry,) = _persisted_meta(record, "done")["file_changes"]
        assert (entry["before"], entry["after"]) == (LARGE, LARGE_ONE)
        assert "omitted_reason" not in entry

    @pytest.mark.asyncio
    async def test_success_failure_success_shows_both_edits(self, short_tmp_dir, large):
        LARGE, LARGE_ONE, LARGE_TWO = large
        f = short_tmp_dir / "big.ts"
        f.write_text(LARGE)
        first = _large_replace_frames("call-1", f, "alpha", "ALPHA")
        missed = _large_replace_frames("call-2", f, "gamma", "GAMMA", fails_on=LARGE_ONE)
        second = _large_replace_frames("call-3", f, "beta", "BETA")
        record = await _snapshot_turn(
            *_lands_before_last(first, Do(lambda ctx: f.write_text(LARGE_ONE))),
            *_events(missed),
            *_lands_before_last(second, Do(lambda ctx: f.write_text(LARGE_TWO))),
            *_LANDS,
        )
        (entry,) = _persisted_meta(record, "done")["file_changes"]
        assert entry["path"] == str(f)
        assert (entry["before"], entry["after"]) == (LARGE, LARGE_TWO)
        assert "omitted_reason" not in entry

    @pytest.mark.asyncio
    async def test_a_failed_reissue_is_judged_by_its_own_block(self, short_tmp_dir):
        # An earlier turn applied this edit, so its frames reconstruct a before
        # by reversing it. The call's own whole-file block replaces that guess
        # and proves the failure left the file alone.
        f = short_tmp_dir / "cfg"
        disk = "head\nvalue = 2\ntail\n"
        f.write_text(disk)
        frames = _large_replace_frames("call-again", f, "value = 1", "value = 2", fails_on=disk)
        record = await _snapshot_turn(*_events(frames), *_LANDS)
        assert "file_changes" not in _persisted_meta(record, "done")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["failed", "refused"])
    async def test_a_blockless_failure_read_before_the_write_is_dropped(
        self, short_tmp_dir, large, status
    ):
        # No whole-file block, but the frames read the file before any write,
        # so that read proves the call left the file as it found it.
        text, _, _ = large
        f = short_tmp_dir / "big.ts"
        f.write_text(text)
        frames = _large_replace_frames("call-no", f, "alpha", "ALPHA", status=status)
        record = await _snapshot_turn(*_events(frames), *_LANDS)
        assert "file_changes" not in _persisted_meta(record, "done")
