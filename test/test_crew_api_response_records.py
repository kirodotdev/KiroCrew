"""The record file of a ``POST /v1/responses`` turn: what is kept, for how long, and how
a file that cannot be believed is treated. The clock is the test's own.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard import crew_api_response_records as records
from kiro_crew.dashboard.crew_api_response_records import ResponseStore

START = 1_800_000_000.0
ID = "resp_" + "1" * 32
OTHER = "resp_" + "2" * 32
OUT = "msg_" + "a" * 32
IN = "msg_" + "b" * 32


class _Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


def _response(response_id: str = ID, **changed: Any) -> dict[str, Any]:
    part = {"type": "output_text", "text": "Done.", "annotations": []}
    response = {
        "id": response_id,
        "object": "response",
        "created_at": int(START),
        "status": "completed",
        "model": "writer",
        "output": [
            {
                "type": "message",
                "id": OUT,
                "role": "assistant",
                "status": "completed",
                "content": [part],
            }
        ],
        "error": None,
        "incomplete_details": None,
        "metadata": {},
        "usage": None,
        "crew": {"ignored_parameters": []},
    }
    return {**response, **changed}


def _input(**changed: Any) -> dict[str, Any]:
    item = {
        "type": "message",
        "id": IN,
        "role": "user",
        "status": "completed",
        "content": [{"type": "input_text", "text": "hello"}],
    }
    return {**item, **changed}


def _stream(**changed: Any) -> dict[str, Any]:
    """What is kept of the stream that carried ``Done.`` in two deltas."""
    return {"deltas": ["Do", "ne."], "item_id": OUT, "error": False, **changed}


def _failed(**changed: Any) -> dict[str, Any]:
    """The ``Response`` kept for a stream that closed on an ``error`` event."""
    error = {"code": "server_error", "message": "the turn could not be run"}
    return _response(**{"status": "failed", "output": [], "error": error, **changed})


def _record(response_id: str = ID, **changed: Any) -> dict[str, Any]:
    record = {
        "id": response_id,
        "created_at": int(START),
        "response": _response(response_id),
        "input": [_input()],
        "stream": _stream(),
        "created_by_grant": None,
        "namespace": records.NAMESPACE,
    }
    return {**record, **changed}


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def store(tmp_path: Path, clock: _Clock) -> ResponseStore:
    return ResponseStore(directory=tmp_path / "kept", clock=clock)


def _path(store: ResponseStore, response_id: str = ID) -> Path:
    assert store.directory is not None
    return store.directory / f"{response_id}.json"


def test_a_record_reads_back_as_it_was_written(store: ResponseStore) -> None:
    store.save(_record())
    assert store.load(ID) == _record()
    assert store.load(OTHER) is None


def test_save_syncs_the_published_record_directory_and_its_parent_before_sweeping(
    store: ResponseStore, monkeypatch
) -> None:
    events: list[tuple[str, Path]] = []
    write = records.atomic_write

    def publish(path: Path, serialized: str, **kwargs: Any) -> None:
        # No newline translation: the file holds the bytes the size check counted.
        assert kwargs == {"fsync": True, "restrict_to_owner": True, "newline": "\n"}
        write(path, serialized, **kwargs)
        events.append(("published", path))

    def sync(directory: Path) -> None:
        # The name is published and its retention time set before syncing.
        assert store.load(ID) == _record()
        assert _path(store).stat().st_mtime == START
        events.append(("synced", directory))

    def sweep() -> int:
        events.append(("swept", _path(store).parent))
        return 0

    monkeypatch.setattr(records, "atomic_write", publish)
    monkeypatch.setattr(records, "fsync_dir", sync)
    monkeypatch.setattr(store, "sweep", sweep)
    path = _path(store)
    # Also sync the parent when the directory already exists: a prior save may
    # have failed after making it but before syncing that parent.
    for _ in range(2):
        events.clear()
        store.save(_record())
        assert events == [
            ("published", path),
            ("synced", path.parent),
            ("synced", path.parent.parent),
            ("swept", path.parent),
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [False, True], ids=["record directory", "its parent"])
async def test_a_directory_sync_failure_keeps_a_readable_record_and_does_not_escape_the_turn(
    store: ResponseStore, monkeypatch, caplog, parent: bool
) -> None:
    from kiro_crew.atomic_write import on_event_loop
    from kiro_crew.dashboard.crew_api_conversations import OWNER
    from kiro_crew.dashboard.crew_api_responses import _record as keep

    path = _path(store)
    failed_directory = path.parent.parent if parent else path.parent
    synced: list[Path] = []

    def fail(directory: Path) -> None:
        synced.append(directory)
        if directory == failed_directory:
            raise OSError("directory sync failed")

    monkeypatch.setattr(records, "fsync_dir", fail)
    with pytest.raises(records.RecordNotDurable, match="directory sync failed"):
        store.save(_record())
    assert store.load(ID) == _record()
    assert store._swept_at is None

    def fail_off_loop(directory: Path) -> None:
        assert not on_event_loop()
        fail(directory)

    monkeypatch.setattr(records, "fsync_dir", fail_off_loop)
    response = _response()
    with caplog.at_level("WARNING", logger="kiro_crew.dashboard.crew_api_responses"):
        await keep(store, response, [_input()], _stream(), OWNER)
    expected = [path.parent, path.parent.parent] if parent else [path.parent]
    assert synced == expected * 2
    assert response == _response()
    assert store.load(ID) == _record()
    assert store._swept_at is None
    # The log says what is true: the record is there, and only its durability is unknown.
    assert [r.getMessage() for r in caplog.records] == [
        f"Crew API response {ID} was recorded, and it is not confirmed that the record "
        "survives a power loss: OSError"
    ]


@pytest.mark.asyncio
async def test_a_record_that_could_not_be_written_is_logged_as_not_recorded(
    store: ResponseStore, monkeypatch, caplog
) -> None:
    from kiro_crew.dashboard.crew_api_conversations import OWNER
    from kiro_crew.dashboard.crew_api_responses import _record as keep

    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "the directory is read-only")

    monkeypatch.setattr(records, "atomic_write", refused)
    with caplog.at_level("WARNING", logger="kiro_crew.dashboard.crew_api_responses"):
        await keep(store, _response(), [_input()], _stream(), OWNER)
    assert store.load(ID) is None
    assert [r.getMessage() for r in caplog.records] == [
        f"Crew API response {ID} was not recorded: PermissionError"
    ]


def test_a_record_says_whose_turn_it_is_and_holds_no_session_key(store: ResponseStore) -> None:
    """``created_by_grant`` and ``namespace`` have no reader yet and are written all the
    same: a record without them could not be given an owner later."""
    store.save({**_record(), "slot": "resp-" + "1" * 32})
    written = json.loads(_path(store).read_text(encoding="utf-8"))
    assert set(written) == set(records.FIELDS)
    assert "slot" not in written
    assert (written["created_by_grant"], written["namespace"]) == (None, "default")


def test_a_file_an_earlier_build_wrote_with_a_session_key_still_reads(
    store: ResponseStore,
) -> None:
    store.save(_record())
    path = _path(store)
    earlier = {**json.loads(path.read_text(encoding="utf-8")), "slot": "resp-" + "1" * 32}
    path.write_text(json.dumps(earlier), encoding="utf-8")
    assert store.load(ID) == _record()
    assert path.exists()


@pytest.mark.parametrize("value", [None, 7, ["resp-1"]], ids=["null", "a number", "a list"])
def test_a_former_field_of_another_type_is_not_believed(store: ResponseStore, value: Any) -> None:
    store.save(_record())
    path = _path(store)
    changed = {**json.loads(path.read_text(encoding="utf-8")), "slot": value}
    path.write_text(json.dumps(changed), encoding="utf-8")
    assert store.load(ID) is None
    assert not path.exists()


@pytest.mark.parametrize(
    "record",
    [
        _record(stream=None),
        _record(response=_failed(), stream=_stream(error=True)),
        _record(response=_failed(), stream=_stream(error=True, deltas=[])),
        _record(response=_response(output=[]), stream=_stream(deltas=[])),
        _record(response=_response(status="cancelled")),
        _record(
            response=_response(
                status="incomplete", incomplete_details={"reason": "turn_time_limit"}
            )
        ),
        _record(response=_response(metadata={"k": "v"}, crew={"ignored_parameters": ["user"]})),
        _record(
            input=[
                _input(role=role, id="msg_" + digit * 32)
                for role, digit in (("developer", "1"), ("system", "2"), ("assistant", "3"))
            ]
        ),
        _record(input=[]),
    ],
    ids=[
        "answered as JSON",
        "a stream closed on an error event",
        "a stream closed on an error event before any text",
        "a stream with no reply text",
        "cancelled",
        "cut at the time limit",
        "metadata and ignored fields",
        "every input role",
        "no input item",
    ],
)
def test_every_shape_the_writer_gives_reads_back(store: ResponseStore, record: Any) -> None:
    store.save(record)
    assert store.load(ID) == record


def test_a_field_the_record_does_not_name_never_reaches_the_file(store: ResponseStore) -> None:
    store.save({**_record(), "authorization": "Bearer x"})
    assert set(json.loads(_path(store).read_text(encoding="utf-8"))) == set(records.FIELDS)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_the_file_and_its_directory_are_the_owners_alone(store: ResponseStore) -> None:
    store.save(_record())
    assert stat.S_IMODE(_path(store).stat().st_mode) == 0o600
    assert stat.S_IMODE(_path(store).parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "response_id", ["", "resp_1", "../" + ID, ID + "/x", "resp_" + "A" * 32, ID + ".json"]
)
def test_an_id_of_another_shape_never_reaches_the_disk(tmp_path: Path, response_id: str) -> None:
    store = ResponseStore(directory=tmp_path / "never-made", clock=_Clock())
    assert store.load(response_id) is None
    with pytest.raises(ValueError):
        store.save(_record(response_id))
    assert not (tmp_path / "never-made").exists()


def test_a_record_is_gone_once_its_retention_is_over(store: ResponseStore, clock: _Clock) -> None:
    store.save(_record())
    clock.now = START + records.RETENTION_SECS - 1
    assert store.load(ID) is not None
    clock.now = START + records.RETENTION_SECS
    assert store.load(ID) is None
    assert not _path(store).exists()


def test_a_sweep_removes_only_the_records_whose_time_is_up(
    store: ResponseStore, clock: _Clock
) -> None:
    store.save(_record())
    store.save(_record(OTHER))
    bystander = _path(store).with_name("notes.txt")
    bystander.write_text("not a record", encoding="utf-8")
    old = START - records.RETENTION_SECS
    os.utime(_path(store), (old, old))
    os.utime(bystander, (old, old))
    os.utime(_path(store, OTHER), (START, START))
    # The first save swept; the next sweep waits its hour.
    assert store.sweep() == 0
    assert _path(store).exists()
    clock.now = START + records.SWEEP_EVERY_SECS
    assert store.sweep() == 1
    assert not _path(store).exists()
    assert _path(store, OTHER).exists() and bystander.exists()


def test_writing_a_record_sweeps_the_old_ones(store: ResponseStore, clock: _Clock) -> None:
    store.save(_record())
    old = START - records.RETENTION_SECS
    os.utime(_path(store), (old, old))
    clock.now = START + records.SWEEP_EVERY_SECS
    store.save(_record(OTHER))
    assert not _path(store).exists()
    assert _path(store, OTHER).exists()


@pytest.mark.parametrize(
    "damaged",
    [
        "{",
        "[]",
        json.dumps({"id": ID}),
        json.dumps(_record(OTHER)),
        json.dumps(_record(created_at="soon")),
        json.dumps(_record(response={"id": OTHER})),
        # A shape the writer never gives: each would put a text where no read looks.
        json.dumps(_record(input=[{}])),
        json.dumps(_record(input=[_input(content="a text outside a part")])),
        json.dumps(_record(input=[_input(content=[{"type": "refusal", "text": "x"}])])),
        json.dumps(_record(input=[_input(note="x")])),
        json.dumps(_record(input=[_input(role="tool")])),
        # What is kept of a stream, when it is not what the writer gives.
        json.dumps(_record(stream="x")),
        json.dumps(_record(stream={})),
        json.dumps(_record(stream=_stream(note="x"))),
        json.dumps(_record(stream=_stream(deltas="Done."))),
        json.dumps(_record(stream=_stream(deltas=["Done.", 3]))),
        json.dumps(_record(stream=_stream(deltas=["Done.", ""]))),
        json.dumps(_record(stream=_stream(error="no"))),
        json.dumps(_record(stream=_stream(item_id="a text"))),
        # A stream that does not agree with the Response it ended on.
        json.dumps(_record(stream=_stream(deltas=["Do"]))),
        json.dumps(_record(stream=_stream(deltas=["Done.", "and more"]))),
        json.dumps(_record(stream=_stream(item_id=IN))),
        json.dumps(_record(stream=_stream(error=True))),
        json.dumps(_record(response=_failed(status="completed"), stream=_stream(error=True))),
        json.dumps(_record(response=_failed(error=None), stream=_stream(error=True))),
        json.dumps(_record(response={k: v for k, v in _response().items() if k != "output"})),
        json.dumps(_record(response=_response(output=[{"type": "function_call"}]))),
        json.dumps(_record(response=_response(error={"code": "x", "message": 3}))),
        json.dumps(_record(response=_response(note="x"))),
        json.dumps(_record(response=_response(usage={"total": "x"}))),
        # A fixed field holding anything but its fixed value.
        json.dumps(_record(response=_response(error={"code": "a text", "message": "m"}))),
        json.dumps(_record(response=_response(incomplete_details={"reason": "a text"}))),
        json.dumps(_record(response=_response(status="in_progress"))),
        json.dumps(_record(input=[_input(id="msg_a text")])),
        # Two input items under one id: a page could not be told from the next.
        json.dumps(_record(input=[_input(), _input()])),
        # An output item with an empty text, or with no text part, which no kept turn has.
        json.dumps(_record(stream=None)).replace('"text": "Done."', '"text": ""'),
        json.dumps(
            _record(response=_response(output=[{**_response()["output"][0], "content": []}]))
        ),
        pytest.param("[" * 100_000, id="nested deeper than the parser goes"),
    ],
)
def test_a_file_that_cannot_be_believed_reads_absent_and_is_kept_aside(
    store: ResponseStore, damaged: str
) -> None:
    store.save(_record())
    _path(store).write_text(damaged, encoding="utf-8")
    assert store.load(ID) is None
    assert not _path(store).exists()
    (aside,) = [p for p in _path(store).parent.iterdir() if ".damaged-" in p.name]
    assert aside.read_text(encoding="utf-8") == damaged
    # A second damaged file at the same second keeps the first one too.
    _path(store).write_text(damaged, encoding="utf-8")
    assert store.load(ID) is None
    assert len([p for p in _path(store).parent.iterdir() if ".damaged-" in p.name]) == 2


def _replied(text: str, *, streamed: bool) -> dict[str, Any]:
    """The record of a turn that replied *text*, answered as a stream or as JSON."""
    reply = _response()
    reply["output"][0]["content"][0]["text"] = text
    half = len(text) // 2
    stream = _stream(deltas=[text[:half], text[half:]]) if streamed else None
    return _record(response=reply, stream=stream)


HOW_ANSWERED = pytest.mark.parametrize(
    "streamed", [False, True], ids=["answered as JSON", "answered as a stream"]
)


@HOW_ANSWERED
def test_a_reply_of_exactly_the_cap_is_kept(store: ResponseStore, streamed: bool) -> None:
    record = _replied("x" * records.MAX_REPLY_BYTES, streamed=streamed)
    store.save(record)
    assert store.load(ID) == record


@HOW_ANSWERED
def test_a_reply_one_byte_over_the_cap_is_not_kept(store: ResponseStore, streamed: bool) -> None:
    with pytest.raises(ValueError):
        store.save(_replied("x" * (records.MAX_REPLY_BYTES + 1), streamed=streamed))
    assert not _path(store).exists()


@HOW_ANSWERED
def test_the_cap_counts_the_replys_own_bytes_not_the_files(
    store: ResponseStore, streamed: bool
) -> None:
    # Three bytes each as text; the file spells each in six. The text is what counts.
    fits = "\u4e2d" * (records.MAX_REPLY_BYTES // 3)
    record = _replied(fits, streamed=streamed)
    store.save(record)
    assert _path(store).stat().st_size > records.MAX_REPLY_BYTES
    assert store.load(ID) == record
    with pytest.raises(ValueError):
        store.save(_replied(fits + "\u4e2d", streamed=streamed))


def test_the_text_of_a_stream_closed_on_an_error_event_counts_too(store: ResponseStore) -> None:
    carried = ["x" * records.MAX_REPLY_BYTES]
    record = _record(response=_failed(), stream=_stream(error=True, deltas=carried))
    store.save(record)
    assert store.load(ID) == record
    with pytest.raises(ValueError):
        store.save(_record(response=_failed(), stream=_stream(error=True, deltas=[*carried, "x"])))


def _sent(text: str, ignored: list[str]) -> dict[str, Any]:
    """The record of a turn whose one input item is *text* and which ignored *ignored*."""
    part = {"type": "input_text", "text": text}
    return _record(
        input=[_input(content=[part])],
        response=_response(crew={"ignored_parameters": ignored}),
    )


@pytest.mark.parametrize(
    ("texts", "ignored", "size"),
    [
        (["hello"], [], 5),
        (["hello", "you"], ["user"], 12),
        ([], ["user", "top_p"], 9),
        (["\u4e2d"], [], 3),
        (["\ud800"], [], 3),
    ],
    ids=["the input", "inputs and an ignored name", "ignored names", "UTF-8", "half a pair"],
)
def test_a_request_is_measured_as_it_was_sent(texts: Any, ignored: Any, size: int) -> None:
    assert records.request_bytes(texts, ignored) == size


def test_an_input_that_redaction_made_longer_than_the_request_cap_is_kept(
    store: ResponseStore,
) -> None:
    # The request line is the route's, on the text as sent; save does not count again.
    record = _sent("x" * (records.MAX_REQUEST_BYTES + 1), ["user"])
    store.save(record)
    assert store.load(ID) == record


def test_the_largest_record_the_caps_allow_reads_back(store: ResponseStore) -> None:
    # CJK text: six bytes in the file for each three of the text, twice its counted size.
    reply = _response()
    reply["output"][0]["content"][0]["text"] = "\u4e2d" * (records.MAX_REPLY_BYTES // 3)
    whole = reply["output"][0]["content"][0]["text"]
    record = _record(
        response=reply,
        stream=_stream(deltas=[whole]),
        input=[
            _input(
                content=[
                    {"type": "input_text", "text": "\u4e2d" * (records.MAX_REQUEST_BYTES // 3)}
                ]
            )
        ],
    )
    store.save(record)
    assert records.MAX_REPLY_BYTES * 4 < _path(store).stat().st_size < records.MAX_FILE_BYTES
    assert store.load(ID) == record


def test_no_file_is_written_that_could_not_be_read_back(store: ResponseStore, monkeypatch) -> None:
    monkeypatch.setattr(records, "MAX_FILE_BYTES", len(json.dumps(_record())))
    with pytest.raises(ValueError):
        store.save(_record())
    assert not _path(store).exists()
    monkeypatch.setattr(records, "MAX_FILE_BYTES", len(json.dumps(_record())) + 1)
    store.save(_record())
    assert store.load(ID) == _record()


def test_a_file_that_cannot_be_read_stays_where_it_is(store: ResponseStore, monkeypatch) -> None:
    store.save(_record())
    kept = _path(store).read_bytes()

    def _held(*_args: Any, **_kwargs: Any) -> bytes:
        raise PermissionError("another process holds the file")

    with monkeypatch.context() as patched:
        patched.setattr(records, "read_bytes_with_retry", _held)
        with pytest.raises(PermissionError):
            store.load(ID)
    assert [p.name for p in _path(store).parent.iterdir()] == [_path(store).name]
    assert _path(store).read_bytes() == kept
    assert store.load(ID) == _record()


def test_a_copy_moved_aside_goes_when_its_retention_is_over(
    store: ResponseStore, clock: _Clock
) -> None:
    store.save(_record())
    _path(store).write_text("{", encoding="utf-8")
    old = START - records.RETENTION_SECS
    os.utime(_path(store), (old, old))
    assert store.load(ID) is None
    (aside,) = list(_path(store).parent.iterdir())
    clock.now = START + records.SWEEP_EVERY_SECS
    assert store.sweep() == 1
    assert not aside.exists()


def test_a_file_larger_than_any_record_is_not_believed(store: ResponseStore) -> None:
    store.save(_record())
    _path(store).write_text(" " * records.MAX_FILE_BYTES + json.dumps(_record()), encoding="utf-8")
    assert store.load(ID) is None
    assert not _path(store).exists()


def test_a_damaged_record_moves_through_the_approval_records_set_aside(
    store: ResponseStore, clock: _Clock, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_approval_records

    synced: list[Path] = []
    monkeypatch.setattr(crew_api_approval_records, "fsync_dir", synced.append)
    store.save(_record())
    _path(store).write_text("{", encoding="utf-8")
    old = START - records.RETENTION_SECS
    os.utime(_path(store), (old, old))
    assert store.load(ID) is None
    # The shared helper's name and its directory sync: the move survives a crash.
    (aside,) = list(_path(store).parent.iterdir())
    assert aside.name == f"{ID}.json.damaged-20270115T080000Z"
    assert synced == [_path(store).parent]
    # And the sweep still finds the copy by that name.
    clock.now = START + records.SWEEP_EVERY_SECS
    assert store.sweep() == 1
    assert not aside.exists()


def test_a_damaged_record_that_cannot_be_moved_is_logged_as_staying(
    store: ResponseStore, monkeypatch, caplog
) -> None:
    from kiro_crew.dashboard import crew_api_approval_records

    def held(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "another process holds the file")

    store.save(_record())
    _path(store).write_text("{", encoding="utf-8")
    monkeypatch.setattr(crew_api_approval_records, "rename_with_retry", held)
    with caplog.at_level("WARNING", logger=records.logger.name):
        assert store.load(ID) is None
    assert [p.name for p in _path(store).parent.iterdir()] == [f"{ID}.json"]
    assert [r.getMessage() for r in caplog.records] == [
        f"Crew API response record {ID}.json is unreadable and stays"
    ]


def test_a_damaged_record_that_is_gone_before_the_move_is_logged_as_gone(
    store: ResponseStore, caplog
) -> None:
    """Two reads of one damaged record: the second finds nothing to move."""
    with caplog.at_level("WARNING", logger=records.logger.name):
        store.set_aside(ID)
    assert not _path(store).parent.exists() or not list(_path(store).parent.iterdir())
    assert [r.getMessage() for r in caplog.records] == [
        f"Crew API response record {ID}.json is unreadable and already gone"
    ]


def test_a_record_whose_time_could_not_be_set_is_written_and_not_durable(
    store: ResponseStore, monkeypatch
) -> None:
    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(1, "setting the time is not permitted")

    with monkeypatch.context() as patched:
        patched.setattr(records.os, "utime", refused)
        with pytest.raises(records.RecordNotDurable):
            store.save(_record())
    assert store.load(ID) == _record()


def test_a_damaged_record_moved_and_not_synced_is_logged_as_moved(
    store: ResponseStore, monkeypatch, caplog
) -> None:
    from kiro_crew.dashboard import crew_api_approval_records

    def fail(_directory: Path) -> None:
        raise OSError("directory sync failed")

    store.save(_record())
    _path(store).write_text("{", encoding="utf-8")
    monkeypatch.setattr(crew_api_approval_records, "fsync_dir", fail)
    with caplog.at_level("WARNING", logger=records.logger.name):
        assert store.load(ID) is None
    # The log says what is true: the file is gone from its name, under the copy's name.
    assert [p.name for p in _path(store).parent.iterdir()] == [
        f"{ID}.json.damaged-20270115T080000Z"
    ]
    assert [r.getMessage() for r in caplog.records] == [
        f"Crew API response record {ID}.json is unreadable and was moved aside; "
        "it is not confirmed that the move survives a power loss"
    ]


def _marker(store: ResponseStore, response_id: str = ID) -> Path:
    return _path(store, response_id).with_name(f"{response_id}.schedule")


def test_a_schedule_runs_record_still_reads_after_a_rollback_and_back(
    store: ResponseStore,
) -> None:
    store.save({**_record(), records.SCHEDULE_FIELD: True})
    raw = json.loads(_path(store).read_text(encoding="utf-8"))
    # An earlier build believes a file only when it holds the record's fields and
    # nothing else; the schedule's mark is a file beside it that no build reads as one.
    assert set(raw) == set(records.FIELDS)
    assert records._checked(raw, ID) == _record()
    assert _marker(store).is_file()
    # Read again after the rollback, by this build: the same record, still marked.
    assert ResponseStore(directory=store.directory, clock=store.clock).load(ID) == {
        **_record(),
        records.SCHEDULE_FIELD: True,
    }
    assert _path(store).exists()


TOKENS = {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12}


def _with_usage(usage: Any, response_id: str = ID) -> dict[str, Any]:
    return _record(response_id, response={**_response(response_id), "usage": usage})


def _usage_file(store: ResponseStore, response_id: str = ID) -> Path:
    return _path(store, response_id).with_name(f"{response_id}.usage")


@pytest.mark.parametrize("usage", [TOKENS, {"credits": 1.5}, {**TOKENS, "credits": 2}])
def test_a_record_with_usage_still_reads_after_a_rollback_and_back(
    store: ResponseStore, usage: dict[str, Any]
) -> None:
    store.save(_with_usage(usage))
    raw = json.loads(_path(store).read_text(encoding="utf-8"))
    # An earlier build believes a record only when its usage is null; the figures are in
    # a file beside it that no earlier build reads or sweeps.
    assert raw == _record()
    # Read again after the rollback, by this build: the figures are back.
    again = ResponseStore(directory=store.directory, clock=store.clock)
    assert again.load(ID) == _with_usage(usage)


#: Usages with nothing good in them: no item passes ``llm_helpers.good_usage``.
BAD_USAGE = [
    {},
    [],
    {"input_tokens": 1},
    {**TOKENS, "input_tokens": True},
    {**TOKENS, "input_tokens": -1},
    {**TOKENS, "input_tokens": 1.5},
    {"input_tokens": 1, "output_tokens": 2, "total_tokens": 4242},
    {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    {"credits": None},
    {"credits": True},
    {"credits": -1},
    {"credits": 0},
    {"credits": 0.0},
    {"credits": float("nan")},
    {"credits": float("inf")},
    {"credits": 10**400},
]


def _one_warning(caplog: pytest.LogCaptureFixture) -> str:
    (record,) = [r for r in caplog.records if r.name == records.logger.name]
    assert record.levelname == "WARNING"
    return record.getMessage()


@pytest.mark.parametrize("usage", BAD_USAGE)
def test_a_usage_this_writer_never_makes_is_neither_kept_nor_served(
    store: ResponseStore, usage: Any, caplog
) -> None:
    # The record itself is sound either way, so it is kept and served without the figures.
    store.save(_with_usage(usage))
    assert not _usage_file(store).exists()
    assert store.load(ID) == _record()
    store.save(_with_usage(TOKENS))
    _usage_file(store).write_text(json.dumps(usage), encoding="utf-8")
    caplog.clear()
    assert store.load(ID) == _record()
    assert _path(store).exists()
    said = _one_warning(caplog)
    assert ID in said and "4242" not in said


@pytest.mark.parametrize(
    ("usage", "good"),
    [
        pytest.param({**TOKENS, "credits": -1}, TOKENS, id="bad credits"),
        pytest.param({**TOKENS, "credits": 0}, TOKENS, id="zero credits"),
        pytest.param(
            {**TOKENS, "total_tokens": 4242, "credits": 2}, {"credits": 2}, id="total not the sum"
        ),
        pytest.param(
            {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "credits": 1.5},
            {"credits": 1.5},
            id="all-zero counts",
        ),
        pytest.param({**TOKENS, "note": "4242"}, TOKENS, id="another key"),
    ],
)
def test_a_bad_item_beside_a_good_one_costs_only_itself(
    store: ResponseStore, caplog, usage: dict[str, Any], good: dict[str, Any]
) -> None:
    # Kept: only the good item is written.
    store.save(_with_usage(usage))
    assert json.loads(_usage_file(store).read_text(encoding="utf-8")) == good
    assert store.load(ID) == _with_usage(good)
    assert not [r for r in caplog.records if r.name == records.logger.name]
    # Read: a file that holds the bad item serves the good one and the reply.
    _usage_file(store).write_text(json.dumps(usage), encoding="utf-8")
    assert store.load(ID) == _with_usage(good)
    said = _one_warning(caplog)
    assert ID in said and "4242" not in said


def test_a_usage_file_nobody_may_read_leaves_the_reply_readable(
    store: ResponseStore, monkeypatch, caplog
) -> None:
    store.save(_with_usage(TOKENS))
    read = records.read_bytes_with_retry

    def refuse_the_usage(path: Path, **kwargs: Any) -> bytes:
        if path == _usage_file(store):
            raise PermissionError(13, "Permission denied")
        return read(path, **kwargs)

    monkeypatch.setattr(records, "read_bytes_with_retry", refuse_the_usage)
    assert store.load(ID) == _record()
    assert _one_warning(caplog) == (
        f"The usage of Crew API response {ID} cannot be read (PermissionError); it reads as null"
    )


@pytest.mark.parametrize("content", [b"{not json 4242", b"\xff\xfe4242", b"[" * 4000, b""])
def test_a_damaged_usage_file_leaves_the_reply_readable(
    store: ResponseStore, caplog, content: bytes
) -> None:
    store.save(_with_usage(TOKENS))
    _usage_file(store).write_bytes(content)
    assert store.load(ID) == _record()
    said = _one_warning(caplog)
    # Names the response, never what the file held.
    assert ID in said and "4242" not in said


def test_a_usage_that_cannot_be_written_does_not_cost_the_record(
    store: ResponseStore, monkeypatch, caplog
) -> None:
    write = records.atomic_write

    def refuse_the_usage(path: Path, text: str, **kwargs: Any) -> None:
        if path.name.endswith(".usage"):
            raise PermissionError(13, "Permission denied")
        write(path, text, **kwargs)

    monkeypatch.setattr(records, "atomic_write", refuse_the_usage)
    store.save(_with_usage(TOKENS))
    assert store.load(ID) == _record()
    assert ID in _one_warning(caplog)


def test_a_record_whose_usage_file_is_gone_still_reads(store: ResponseStore) -> None:
    store.save(_with_usage(TOKENS))
    _usage_file(store).unlink()
    assert store.load(ID) == _record()


def test_the_usage_is_written_before_the_record_and_as_private(
    store: ResponseStore, monkeypatch
) -> None:
    written: list[tuple[str, dict[str, Any]]] = []
    write = records.atomic_write

    def note(path: Path, text: str, **kwargs: Any) -> None:
        written.append((path.name, kwargs))
        write(path, text, **kwargs)

    monkeypatch.setattr(records, "atomic_write", note)
    store.save(_with_usage(TOKENS))
    private = {"fsync": True, "restrict_to_owner": True, "newline": "\n"}
    assert written == [(f"{ID}.usage", private), (f"{ID}.json", private)]
    assert _usage_file(store).stat().st_mode == _path(store).stat().st_mode


def test_a_usage_file_whose_record_was_not_written_is_no_record(
    store: ResponseStore, monkeypatch
) -> None:
    write = records.atomic_write

    def fail_on_the_record(path: Path, text: str, **kwargs: Any) -> None:
        if path.name.endswith(".json"):
            raise OSError("disk full")
        write(path, text, **kwargs)

    monkeypatch.setattr(records, "atomic_write", fail_on_the_record)
    with pytest.raises(OSError):
        store.save(_with_usage(TOKENS))
    assert _usage_file(store).exists()
    assert store.load(ID) is None
    # The sweep counts records only, and this is not one.
    store._swept_at = None
    assert store.sweep() == 0


def test_the_sweep_removes_a_usage_file_with_its_expired_record(
    store: ResponseStore, clock: _Clock
) -> None:
    store.save(_with_usage(TOKENS))
    clock.now = START + records.RETENTION_SECS
    store._swept_at = None
    assert store.sweep() == 1
    assert list(_path(store).parent.iterdir()) == []


def test_a_usage_file_goes_with_its_record(store: ResponseStore, clock: _Clock) -> None:
    store.save(_with_usage(TOKENS))
    store.save(_record())
    assert not _usage_file(store).exists()
    store.save(_with_usage(TOKENS))
    store.discard(ID)
    assert not _usage_file(store).exists()
    store.save(_with_usage(TOKENS))
    store.save(_with_usage(TOKENS, OTHER))
    later = START + records.RETENTION_SECS + 10
    # A conversation's turn: its record outlives the time the usage was written with.
    os.utime(_path(store), (later, later))
    _path(store, OTHER).unlink()
    clock.now = START + records.RETENTION_SECS
    store._swept_at = None
    store.sweep()
    assert _usage_file(store).exists()
    assert not _usage_file(store, OTHER).exists()
    assert store.load(ID) is None
    assert not _usage_file(store).exists()


def test_a_record_saved_again_without_the_mark_loses_it(store: ResponseStore) -> None:
    store.save({**_record(), records.SCHEDULE_FIELD: True})
    store.save(_record())
    assert not _marker(store).exists()
    assert store.load(ID) == _record()


def test_a_discarded_or_expired_record_takes_its_mark_with_it(
    store: ResponseStore, clock: _Clock
) -> None:
    store.save({**_record(), records.SCHEDULE_FIELD: True})
    store.discard(ID)
    assert not _marker(store).exists()
    store.save({**_record(OTHER), records.SCHEDULE_FIELD: True})
    clock.now = START + records.RETENTION_SECS
    assert store.load(OTHER) is None
    assert not _marker(store, OTHER).exists()


def test_the_sweep_keeps_a_mark_while_its_record_is_kept(
    store: ResponseStore, clock: _Clock
) -> None:
    store.save({**_record(), records.SCHEDULE_FIELD: True})
    store.save({**_record(OTHER), records.SCHEDULE_FIELD: True})
    later = START + records.RETENTION_SECS + 10
    # A conversation's turn: its record outlives the time the mark was written with.
    os.utime(_path(store), (later, later))
    _path(store, OTHER).unlink()
    clock.now = START + records.RETENTION_SECS
    store._swept_at = None
    store.sweep()
    assert _marker(store).exists()
    assert not _marker(store, OTHER).exists()
