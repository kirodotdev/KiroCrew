"""A delete keeps an unreadable uninstalled record's bytes before it writes a new one.

The record reads as empty when it cannot be parsed (UTF-16, two byte-order marks,
cut JSON); the old file is renamed beside it first, so its names can be recovered.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import skills_uninstalled as su
from kiro_crew.skills import SkillsLoader

_NAMES = '["alpha","beta"]'
_UNREADABLE = {
    "utf16-le-bom": b"\xff\xfe" + _NAMES.encode("utf-16-le"),
    "utf16-be-bom": b"\xfe\xff" + _NAMES.encode("utf-16-be"),
    "double-bom": b"\xef\xbb\xbf\xef\xbb\xbf" + _NAMES.encode(),
    "cut-json": b'["alpha","be',
    "not-a-list": b'{"alpha": true}',
    "not-utf8": b'["alph\xe9"]',
}
_GAMMA_ONLY = '[\n  "gamma"\n]\n'  # read as text: the writer's newline is the platform's


def _record(base: Path) -> Path:
    return base / su.UNINSTALLED_RECORD


def _others(base: Path) -> list[Path]:
    return sorted(p for p in base.iterdir() if p != _record(base))


@pytest.mark.parametrize("raw", _UNREADABLE.values(), ids=_UNREADABLE.keys())
def test_a_delete_keeps_an_unreadable_record_beside_the_new_one(
    tmp_path: Path, raw: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    _record(tmp_path).write_bytes(raw)
    assert su.read_uninstalled(tmp_path) == frozenset()
    with caplog.at_level("WARNING", logger=su.__name__):
        su.mark_uninstalled(tmp_path, "gamma")

    assert _record(tmp_path).read_text(encoding="utf-8") == _GAMMA_ONLY
    (kept,) = _others(tmp_path)
    assert kept.name.startswith(su.UNINSTALLED_RECORD + ".corrupt-")
    assert kept.read_bytes() == raw
    assert [r.getMessage() for r in caplog.records if str(kept) in r.getMessage()] != []
    assert SkillsLoader(skills_path=tmp_path, install_builtins=False).list_skills() == []
    assert su.read_uninstalled(tmp_path) == frozenset({"gamma"})


@pytest.mark.parametrize("raw", [_NAMES.encode(), b"\xef\xbb\xbf" + _NAMES.encode(), b"", None])
def test_a_readable_empty_or_missing_record_is_written_with_nothing_kept(
    tmp_path: Path, raw: bytes | None
) -> None:
    if raw is not None:
        _record(tmp_path).write_bytes(raw)
    su.mark_uninstalled(tmp_path, "gamma")
    assert su.read_uninstalled(tmp_path) == ({"alpha", "beta", "gamma"} if raw else {"gamma"})
    assert _others(tmp_path) == []


def test_each_unreadable_record_gets_its_own_name_and_a_bak_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / (su.UNINSTALLED_RECORD + ".bak")).write_bytes(b"own copy")
    for raw in (_UNREADABLE["utf16-le-bom"], _UNREADABLE["double-bom"]):
        _record(tmp_path).write_bytes(raw)
        su.mark_uninstalled(tmp_path, "gamma")
    kept = sorted(p.read_bytes() for p in _others(tmp_path))
    assert kept == sorted([b"own copy", _UNREADABLE["utf16-le-bom"], _UNREADABLE["double-bom"]])


@pytest.mark.parametrize("raw", _UNREADABLE.values(), ids=_UNREADABLE.keys())
def test_a_restore_never_rewrites_an_unreadable_record(tmp_path: Path, raw: bytes) -> None:
    _record(tmp_path).write_bytes(raw)
    assert su.unmark_uninstalled(tmp_path, "alpha") is False
    assert _record(tmp_path).read_bytes() == raw
    assert _others(tmp_path) == []


def test_a_record_that_cannot_be_kept_is_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(src: object, dst: object) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr(su, "replace_with_retry", _refuse)
    _record(tmp_path).write_bytes(_UNREADABLE["utf16-le-bom"])
    with pytest.raises(PermissionError):
        su.mark_uninstalled(tmp_path, "gamma")
    assert _record(tmp_path).read_bytes() == _UNREADABLE["utf16-le-bom"]
    assert _others(tmp_path) == []


def test_a_record_another_process_moved_first_does_not_fail_the_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _moved(src: Path, dst: Path) -> None:
        src.unlink()
        raise FileNotFoundError(str(src))

    monkeypatch.setattr(su, "replace_with_retry", _moved)
    _record(tmp_path).write_bytes(_UNREADABLE["cut-json"])
    su.mark_uninstalled(tmp_path, "gamma")
    assert _record(tmp_path).read_text(encoding="utf-8") == _GAMMA_ONLY
    assert _others(tmp_path) == []


@requires_symlinks
def test_a_linked_record_is_replaced_as_before_and_its_target_is_untouched(tmp_path: Path) -> None:
    base, outside = tmp_path / "skills", tmp_path / "outside.json"
    base.mkdir()
    outside.write_bytes(_UNREADABLE["utf16-le-bom"])
    before = outside.stat()
    _record(base).symlink_to(outside)
    su.mark_uninstalled(base, "gamma")

    assert not _record(base).is_symlink()
    assert _record(base).read_text(encoding="utf-8") == _GAMMA_ONLY
    assert _others(base) == []
    assert outside.read_bytes() == _UNREADABLE["utf16-le-bom"]
    after = outside.stat()
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)


def test_a_directory_at_the_record_name_fails_the_write_as_before(tmp_path: Path) -> None:
    (_record(tmp_path) / "inner").mkdir(parents=True)
    with pytest.raises(OSError):
        su.mark_uninstalled(tmp_path, "gamma")
    assert (_record(tmp_path) / "inner").is_dir()
    assert _others(tmp_path) == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX modes")
def test_a_record_with_no_read_permission_is_kept_with_its_mode(tmp_path: Path) -> None:
    _record(tmp_path).write_bytes(_NAMES.encode())
    _record(tmp_path).chmod(0)
    su.mark_uninstalled(tmp_path, "gamma")
    (kept,) = _others(tmp_path)
    assert kept.stat().st_mode & 0o777 == 0
    kept.chmod(0o600)
    assert kept.read_bytes() == _NAMES.encode()
