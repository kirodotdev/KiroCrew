"""The desktop check's record: a bounded map per platform identity and version.

``check_record`` keeps one entry per desktop and Kiro Crew version in one JSON file,
written atomically and read bounded. These cases pin the key, the cap, what reads as
no record, and that a failed write leaves the previous record in place.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.computer_use import check_record

DESKTOP = (("route", "x"), ("vendor", "The X.Org Foundation"), ("display", ":0"), ("uid", "1000"))
OTHER_DESKTOP = (
    ("route", "x"),
    ("vendor", "The X.Org Foundation"),
    ("display", ":1"),
    ("uid", "1000"),
)
VERSION = "0.16.0"


def _record(directory: Path, identity: Any = DESKTOP, version: str = VERSION, **kw: Any) -> Any:
    args: dict[str, Any] = dict(passed=True, detail="read 12 controls", at=100.0)
    args.update(kw)
    return check_record.record(directory, identity, version, **args)


def _write(directory: Path, data: object) -> None:
    check_record.record_path(directory).write_text(json.dumps(data), encoding="utf-8")


def test_a_recorded_check_is_found_for_its_desktop_and_version(tmp_path: Path) -> None:
    stored = _record(tmp_path, detail="  read 12\ncontrols  ", at=42.5)
    found = check_record.lookup(tmp_path, DESKTOP, VERSION)
    assert found == stored
    assert found is not None and found.passed and found.at == 42.5
    assert found.detail == "read 12 controls"
    assert check_record.record_path(tmp_path).name == check_record.RECORD_FILE


def test_the_identity_is_compared_as_a_whole_in_any_order(tmp_path: Path) -> None:
    _record(tmp_path)
    assert check_record.lookup(tmp_path, tuple(reversed(DESKTOP)), VERSION) is not None
    assert check_record.lookup(tmp_path, OTHER_DESKTOP, VERSION) is None
    assert check_record.lookup(tmp_path, DESKTOP[:3], VERSION) is None
    assert check_record.lookup(tmp_path, (), VERSION) is None


def test_a_version_bump_asks_for_the_check_again(tmp_path: Path) -> None:
    _record(tmp_path)
    assert check_record.lookup(tmp_path, DESKTOP, "0.16.1") is None
    _record(tmp_path, version="0.16.1", passed=False, detail="no window")
    # Both versions are kept; each reads its own outcome.
    old = check_record.lookup(tmp_path, DESKTOP, VERSION)
    new = check_record.lookup(tmp_path, DESKTOP, "0.16.1")
    assert old is not None and old.passed
    assert new is not None and not new.passed and new.detail == "no window"
    assert check_record.lookup(tmp_path, DESKTOP, "") is None


def test_a_new_check_replaces_the_one_for_the_same_desktop_and_version(tmp_path: Path) -> None:
    _record(tmp_path, passed=False, detail="no window", at=1.0)
    _record(tmp_path, passed=True, detail="read 3 controls", at=2.0)
    entries = check_record.read_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0].passed and entries[0].at == 2.0


def test_a_pass_is_remembered_whatever_a_later_check_found(tmp_path: Path) -> None:
    _record(tmp_path, passed=False)
    assert check_record.ever_passed(tmp_path, DESKTOP) is False
    _record(tmp_path)
    for _again in range(2):
        _record(tmp_path, passed=False, detail="no window")
        found = check_record.lookup(tmp_path, DESKTOP, VERSION)
        assert found is not None and not found.passed
        assert check_record.ever_passed(tmp_path, DESKTOP) is True
    assert check_record.ever_passed(tmp_path, OTHER_DESKTOP) is False
    check_record.forget(tmp_path)
    assert check_record.ever_passed(tmp_path, DESKTOP) is False


def test_the_map_keeps_the_newest_entries_up_to_its_cap(tmp_path: Path) -> None:
    extra = 3
    desktops = [
        (("display", f":{n}"), ("uid", "1000")) for n in range(check_record.MAX_ENTRIES + extra)
    ]
    for at, desktop in enumerate(desktops):
        _record(tmp_path, desktop, at=float(at))
    entries = check_record.read_entries(tmp_path)
    assert len(entries) == check_record.MAX_ENTRIES
    # The file itself holds no more, so it never grows past the cap.
    stored = json.loads(check_record.record_path(tmp_path).read_text(encoding="utf-8"))
    assert len(stored["entries"]) == check_record.MAX_ENTRIES
    assert [dict(e.identity)["display"] for e in entries] == [
        f":{n}" for n in range(extra, check_record.MAX_ENTRIES + extra)
    ]
    for desktop in desktops[:extra]:
        assert check_record.lookup(tmp_path, desktop, VERSION) is None
    # Checking an old desktop again makes it the newest, and drops the next oldest.
    _record(tmp_path, desktops[extra])
    assert dict(check_record.read_entries(tmp_path)[-1].identity)["display"] == f":{extra}"
    assert len(check_record.read_entries(tmp_path)) == check_record.MAX_ENTRIES


def test_every_field_is_clipped_to_its_cap(tmp_path: Path) -> None:
    long = "v" * (check_record.MAX_FIELD_CHARS + 50)
    stored = _record(tmp_path, (("vendor", long),), long, detail="d" * 1000)
    assert dict(stored.identity)["vendor"] == long[: check_record.MAX_FIELD_CHARS]
    assert stored.version == long[: check_record.MAX_FIELD_CHARS]
    assert len(stored.detail) == check_record.MAX_DETAIL_CHARS
    # A cut detail says so, and still reads back.
    assert stored.detail.endswith(check_record.CUT_MARK)
    assert check_record.read_entries(tmp_path)[-1].detail == stored.detail
    # The clipped key still finds what the unclipped one stored.
    assert check_record.lookup(tmp_path, (("vendor", long),), long) == stored


def test_a_detail_that_fits_is_kept_whole(tmp_path: Path) -> None:
    detail = "d" * check_record.MAX_DETAIL_CHARS
    assert _record(tmp_path, (("vendor", "v"),), "1", detail=detail).detail == detail


def test_a_full_map_of_the_largest_entries_reads_back_whole(tmp_path: Path) -> None:
    # A character outside the Basic Multilingual Plane escapes to a twelve-byte
    # surrogate pair, the most any character takes, so this is the largest file
    # record() writes.
    wide = "\U0001f600"
    assert len(json.dumps(wide)) == len('""') + 12
    names = [f"{n}{wide * (check_record.MAX_FIELD_CHARS - 1)}" for n in range(8)]
    for n in range(check_record.MAX_ENTRIES):
        identity = tuple(
            (name, f"{n}{wide * (check_record.MAX_FIELD_CHARS - 1)}") for name in names
        )
        _record(
            tmp_path,
            identity,
            wide * check_record.MAX_FIELD_CHARS,
            detail=wide * check_record.MAX_DETAIL_CHARS,
        )
    size = check_record.record_path(tmp_path).stat().st_size
    assert size <= check_record.MAX_RECORD_BYTES
    # The cap is sized by this case: half of it would refuse the file.
    assert size > check_record.MAX_RECORD_BYTES // 2
    assert len(check_record.read_entries(tmp_path)) == check_record.MAX_ENTRIES


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"\xff\xfe\x00",
        b"[]",
        b'{"entries": {}}',
        b'{"other": []}',
        b"",
        b"[" * 200_000,
    ],
    ids=["broken", "not-utf8", "list", "entries-not-a-list", "no-entries", "empty", "deep"],
)
def test_a_corrupt_record_reads_as_no_record(tmp_path: Path, content: bytes) -> None:
    check_record.record_path(tmp_path).write_bytes(content)
    assert check_record.read_entries(tmp_path) == ()
    assert check_record.lookup(tmp_path, DESKTOP, VERSION) is None
    # The next check writes a fresh map over it.
    _record(tmp_path)
    assert check_record.lookup(tmp_path, DESKTOP, VERSION) is not None


def test_an_oversized_record_reads_as_no_record(tmp_path: Path) -> None:
    entry = {"identity": dict(DESKTOP), "version": VERSION, "passed": True, "at": 1.0, "detail": ""}
    text = json.dumps({"entries": [entry]})
    padding = check_record.MAX_RECORD_BYTES + 1 - len(text)
    check_record.record_path(tmp_path).write_text(text + " " * padding, encoding="utf-8")
    assert check_record.record_path(tmp_path).stat().st_size == check_record.MAX_RECORD_BYTES + 1
    assert check_record.lookup(tmp_path, DESKTOP, VERSION) is None
    # One byte fewer is read.
    check_record.record_path(tmp_path).write_text(text + " " * (padding - 1), encoding="utf-8")
    assert check_record.lookup(tmp_path, DESKTOP, VERSION) is not None


def test_a_missing_record_and_directory_read_as_no_record(tmp_path: Path) -> None:
    assert check_record.lookup(tmp_path / "absent", DESKTOP, VERSION) is None
    assert check_record.read_entries(tmp_path) == ()


@pytest.mark.parametrize(
    "change",
    [
        {"passed": "yes"},
        {"at": True},
        {"at": float("inf")},
        {"at": "1"},
        {"version": ""},
        {"version": 16},
        {"detail": None},
        {"detail": "d" * (check_record.MAX_DETAIL_CHARS + 1)},
        {"identity": {}},
        {"identity": ["route", "x"]},
        {"identity": {"route": 1}},
        {"identity": {f"k{n}": "v" for n in range(check_record.MAX_IDENTITY_FIELDS + 1)}},
        {"identity": {"route": "v" * (check_record.MAX_FIELD_CHARS + 1)}},
    ],
)
def test_a_malformed_entry_is_skipped(tmp_path: Path, change: dict[str, Any]) -> None:
    good = {
        "identity": dict(DESKTOP),
        "version": VERSION,
        "passed": True,
        "at": 1.0,
        "detail": "ok",
    }
    bad = {**good, "identity": dict(OTHER_DESKTOP), **change}
    # ``json.dumps`` writes ``inf`` as ``Infinity``, which ``json.loads`` reads back.
    _write(tmp_path, {"entries": [bad, good, "not an entry"]})
    entries = check_record.read_entries(tmp_path)
    assert [dict(e.identity) for e in entries] == [dict(DESKTOP)]


def test_a_hand_written_map_past_the_cap_reads_its_newest_entries(tmp_path: Path) -> None:
    entries = [
        {
            "identity": {"display": f":{n}"},
            "version": VERSION,
            "passed": True,
            "at": float(n),
            "detail": "",
        }
        for n in range(check_record.MAX_ENTRIES + 2)
    ]
    _write(tmp_path, {"entries": entries})
    read = check_record.read_entries(tmp_path)
    assert [dict(e.identity)["display"] for e in read] == [
        f":{n}" for n in range(2, check_record.MAX_ENTRIES + 2)
    ]
    assert check_record.lookup(tmp_path, (("display", ":0"),), VERSION) is None


def test_a_failed_write_leaves_the_previous_record_and_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(tmp_path, passed=True, detail="first")
    before = check_record.record_path(tmp_path).read_bytes()
    real = check_record.atomic_write
    seen: list[bytes] = []

    def crash_after_staging(path: Path, content: str, **kw: Any) -> None:
        def staged(_fd: int) -> None:
            # The new content sits in a temp file: the record itself is unchanged.
            seen.append(path.read_bytes())
            raise OSError(28, "No space left on device")

        real(path, content, on_staged=staged, **kw)

    monkeypatch.setattr(check_record, "atomic_write", crash_after_staging)
    with pytest.raises(OSError):
        _record(tmp_path, passed=False, detail="second")
    assert seen == [before]
    assert check_record.record_path(tmp_path).read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [check_record.RECORD_FILE]
    found = check_record.lookup(tmp_path, DESKTOP, VERSION)
    assert found is not None and found.detail == "first"


def test_recording_needs_an_identity_and_a_version(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _record(tmp_path, ())
    with pytest.raises(ValueError):
        _record(tmp_path, version="")
    assert not check_record.record_path(tmp_path).exists()


def test_the_record_creates_its_directory_and_writes_only_its_file(tmp_path: Path) -> None:
    leaf = tmp_path / "computer-use"
    _record(leaf)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == [
        "computer-use",
        f"computer-use/{check_record.RECORD_FILE}",
    ]
    stored = json.loads(check_record.record_path(leaf).read_text(encoding="utf-8"))
    assert stored == {
        "entries": [
            {
                "identity": dict(DESKTOP),
                "version": VERSION,
                "passed": True,
                "at": 100.0,
                "detail": "read 12 controls",
            }
        ]
    }
