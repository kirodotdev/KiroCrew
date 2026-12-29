"""Tests for kiro_crew.sqlite_uri: the read-only and read-write SQLite URIs built from a path.

The helper is imported inside each test, so a run without the helper reports each
test failing instead of the whole module erroring at collection.
"""

from __future__ import annotations

import sys
from pathlib import PureWindowsPath

import pytest

from kiro_crew._sqlite_compat import sqlite3


def test_unc_uri_gets_the_empty_authority_spelling():
    from kiro_crew.sqlite_uri import _with_empty_authority

    # Path.as_uri() gives file://fileserver/share/..., which SQLite rejects with
    # "invalid uri authority". The share must sit behind an empty authority.
    uri = PureWindowsPath(r"\\fileserver\share\crew\k.db").as_uri()
    assert uri == "file://fileserver/share/crew/k.db"
    assert _with_empty_authority(uri) == "file:////fileserver/share/crew/k.db"


def test_drive_letter_and_posix_uris_are_unchanged():
    from kiro_crew.sqlite_uri import _with_empty_authority

    drive = PureWindowsPath(r"C:\Users\a#b\k.db").as_uri()
    assert _with_empty_authority(drive) == "file:///C:/Users/a%23b/k.db"
    assert _with_empty_authority("file:///tmp/k.db") == "file:///tmp/k.db"


@pytest.mark.skipif(sys.platform == "win32", reason="probes the POSIX collapse of a leading //")
def test_empty_authority_spelling_opens_the_file(tmp_path):
    # The rewritten spelling must be one SQLite accepts: the doubled slash after
    # the empty authority is a path whose leading "//" the OS collapses on POSIX.
    db = tmp_path / "k.db"
    sqlite3.connect(str(db)).close()
    uri = "file:////" + db.absolute().as_uri()[len("file:///") :] + "?mode=ro"
    sqlite3.connect(uri, uri=True).close()


def test_uri_characters_in_the_path_open_that_exact_file_read_only(tmp_path):
    from kiro_crew.sqlite_uri import read_only_uri

    for name in ("has#hash", "has%41pct"):
        db = tmp_path / name / "k.db"
        db.parent.mkdir()
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE t (x)")
        con.commit()
        con.close()
        ro = sqlite3.connect(read_only_uri(db), uri=True)
        try:
            assert ro.execute("SELECT COUNT(*) FROM t").fetchone() == (0,)
            try:
                ro.execute("CREATE TABLE u (x)")
            except sqlite3.OperationalError:
                pass
            else:
                raise AssertionError("the connection accepted a write")
        finally:
            ro.close()


def test_read_write_uri_quotes_and_rewrites_like_the_read_only_one():
    from kiro_crew.sqlite_uri import read_only_uri, read_write_uri

    class WindowsPath:
        """A Windows path as the helpers see it on Windows: ``absolute()`` is itself."""

        def __init__(self, raw: str) -> None:
            self._p = PureWindowsPath(raw)

        def absolute(self) -> PureWindowsPath:
            return self._p

    unc, drive = WindowsPath(r"\\fileserver\share\crew\k.db"), WindowsPath(
        r"C:\Users\a b\c#d?e%41\k.db"
    )
    assert read_write_uri(unc) == "file:////fileserver/share/crew/k.db?mode=rw"  # type: ignore[arg-type]
    assert read_write_uri(drive) == "file:///C:/Users/a%20b/c%23d%3Fe%2541/k.db?mode=rw"  # type: ignore[arg-type]
    for path in (unc, drive):
        ro, rw = read_only_uri(path), read_write_uri(path)  # type: ignore[arg-type]
        assert rw[: -len("?mode=rw")] == ro[: -len("?mode=ro")]


def test_read_write_uri_opens_that_exact_file_and_never_creates_one(tmp_path):
    from kiro_crew.sqlite_uri import read_write_uri

    # Windows refuses "?" in a file name; the drive-path test above covers its quoting there.
    names = ("has space", "has#hash", "has%41pct") + (
        () if sys.platform == "win32" else ("has?query",)
    )
    for name in names:
        db = tmp_path / name / "k.db"
        db.parent.mkdir()
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE t (x)")
        con.commit()
        con.close()
        rw = sqlite3.connect(read_write_uri(db), uri=True)
        try:
            rw.execute("INSERT INTO t VALUES (1)")
            rw.commit()
        finally:
            rw.close()
        check = sqlite3.connect(str(db))
        try:
            assert check.execute("SELECT COUNT(*) FROM t").fetchone() == (1,), name
        finally:
            check.close()
    missing = tmp_path / "none" / "k.db"
    missing.parent.mkdir()
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(read_write_uri(missing), uri=True).close()
    assert not missing.exists()
