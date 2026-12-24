"""``FileReader.read`` reads the file the sensitive-path floor checked.

The name is screened, then opened once; the opened file must be the file the
resolved name names, and that resolved name must pass the floor too. A link
flipped between a benign file and a protected one, before or after the open,
is refused instead of indexed.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.knowledge import readers
from kiro_crew.knowledge.readers import FileReader


def _can_unlink_an_open_file() -> bool:
    """PROBE: can this host remove a name while a plain ``open()`` holds it?

    Windows refuses, because the CRT open grants no delete sharing.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "held")
        with open(path, "wb") as fh:
            try:
                os.unlink(path)
            except OSError:
                return False
            fh.write(b"held")
        return True


requires_unlink_while_open = pytest.mark.skipif(
    not _can_unlink_an_open_file(),
    reason="this host refuses to unlink or replace a file that is held open",
)

_MARKER = "FIXTURE-CREDENTIAL-MARKER"
_BENIGN = "an ordinary note"


def _pin_home(monkeypatch, home: Path) -> None:
    """Point the floor's home at *home*: ``Path.home()`` reads ``USERPROFILE`` on Windows."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
def layout(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """(link, benign file, protected file) under a fixture HOME."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    secret = home / ".ssh" / "id_fixture"
    secret.write_text(_MARKER, encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    benign = docs / "plain.md"
    benign.write_text(_BENIGN, encoding="utf-8")
    link = docs / "note.md"
    link.symlink_to(benign)
    _pin_home(monkeypatch, home)
    return link, benign, secret


def _repoint(link: Path, target: Path) -> None:
    """Point *link* at *target* in one rename, as a racing writer would."""
    staged = link.with_name(link.name + ".next")
    staged.symlink_to(target)
    os.replace(staged, link)  # rename-ok: the test plays the racing writer


@requires_symlinks
def test_a_static_link_to_a_protected_file_is_refused(layout):
    link, _benign, secret = layout
    _repoint(link, secret)

    with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
        FileReader().read(str(link))


@requires_symlinks
def test_a_link_flipped_to_a_protected_file_after_the_name_check_is_refused(layout, monkeypatch):
    link, _benign, secret = layout
    real_check = readers.is_sensitive_path
    flipped: list[str] = []

    def check_then_flip(path, *args, **kwargs):
        verdict = real_check(path, *args, **kwargs)
        if path == str(link) and not flipped:
            _repoint(link, secret)
            flipped.append(path)
        return verdict

    monkeypatch.setattr(readers, "is_sensitive_path", check_then_flip)

    with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
        FileReader().read(str(link))
    assert flipped


@requires_symlinks
def test_a_link_flipped_back_after_the_open_is_refused(layout, monkeypatch):
    """The open got the protected file; the name now points at the benign one."""
    link, benign, secret = layout
    real_check = readers.is_sensitive_path
    real_open = readers.open_shared
    events: list[str] = []

    def check_then_flip(path, *args, **kwargs):
        verdict = real_check(path, *args, **kwargs)
        if path == str(link) and not events:
            _repoint(link, secret)
            events.append("to-secret")
        return verdict

    def open_then_flip_back(path):
        fh = real_open(path)
        if events == ["to-secret"]:
            _repoint(link, benign)
            events.append("to-benign")
        return fh

    monkeypatch.setattr(readers, "is_sensitive_path", check_then_flip)
    monkeypatch.setattr(readers, "open_shared", open_then_flip_back)

    with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
        FileReader().read(str(link))
    assert events == ["to-secret", "to-benign"]


@requires_symlinks
@pytest.mark.parametrize("suffix", [".md", ".html", ".msg", ".adoc"])
def test_each_reader_reads_the_screened_file_not_a_later_link(tmp_path, monkeypatch, suffix):
    """A link flipped after the screen is not reopened by any reader."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    secret = home / ".ssh" / "id_fixture"
    secret.write_text(_MARKER, encoding="utf-8")
    _pin_home(monkeypatch, home)
    docs = tmp_path / "docs"
    docs.mkdir()
    benign = docs / f"plain{suffix}"
    benign.write_text(_BENIGN, encoding="utf-8")
    link = docs / f"note{suffix}"
    link.symlink_to(benign)
    real_screen = FileReader._screen_opened

    def screen_then_flip(path, fh, expected_real):
        size = real_screen(path, fh, expected_real)
        _repoint(link, secret)
        return size

    monkeypatch.setattr(FileReader, "_screen_opened", staticmethod(screen_then_flip))

    text, _meta = FileReader().read(str(link))
    assert _MARKER not in text
    assert _BENIGN in text


@requires_symlinks
def test_asciidoc_includes_use_the_screened_directory(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    doc = source / "guide.adoc"
    doc.write_text("include::part.txt[]", encoding="utf-8")
    alias = tmp_path / "guide.adoc"
    alias.symlink_to(doc)
    parts = [directory / "part.txt" for directory in (source, tmp_path)]
    for part in parts:
        part.write_text(part.parent.name, encoding="utf-8")
    members = frozenset(os.path.normcase(str(part.resolve())) for part in parts)
    screen = FileReader._screen_opened
    resolve = os.path.realpath

    def resolve_include(path, *args, **kwargs):
        assert path != str(alias), "document name resolved again after screening"
        return resolve(path, *args, **kwargs)

    def screen_once(*args):
        result = screen(*args)
        monkeypatch.setattr(os.path, "realpath", resolve_include)
        return result

    monkeypatch.setattr(FileReader, "_screen_opened", staticmethod(screen_once))
    text, _ = FileReader().read(str(alias), include_paths=members)
    assert text == "source"


@requires_symlinks
def test_an_ordinary_file_and_an_in_folder_link_still_read(layout):
    link, benign, _secret = layout

    text, meta = FileReader().read(str(benign))
    assert text == _BENIGN
    assert meta["format"] == "md"
    assert meta["file_size"] == len(_BENIGN)

    text, meta = FileReader().read(str(link))
    assert text == _BENIGN
    assert meta["title"] == "note"


@requires_unlink_while_open
def test_screen_refuses_a_file_unlinked_during_path_lookup(tmp_path, monkeypatch):
    _pin_home(monkeypatch, tmp_path)
    protected = tmp_path / ".netrc"
    protected.write_text(_MARKER, encoding="utf-8")
    assert readers.is_sensitive_path(str(protected))

    with protected.open("rb") as fh:

        def deleted_path(fd):
            assert fd == fh.fileno()
            protected.unlink()
            return f"{protected} (deleted)"

        monkeypatch.setattr(readers, "fd_real_path", deleted_path)
        with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
            FileReader._screen_opened(str(protected), fh)


@requires_unlink_while_open
def test_screen_refuses_replaced_protected_name_with_surviving_link(tmp_path, monkeypatch):
    _pin_home(monkeypatch, tmp_path)
    protected = tmp_path / ".netrc"
    protected.write_text(_MARKER, encoding="utf-8")
    replacement = tmp_path / "replacement"
    replacement.write_text(_BENIGN, encoding="utf-8")

    with protected.open("rb") as fh:
        os.link(protected, tmp_path / "backup")
        os.replace(replacement, protected)  # rename-ok: the test plays the atomic save
        assert os.fstat(fh.fileno()).st_nlink > 0
        deleted = f"{protected.resolve()} (deleted)"
        if sys.platform != "linux":
            monkeypatch.setattr(readers, "fd_real_path", lambda fd: deleted)
        assert readers.fd_real_path(fh.fileno()) == deleted
        with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
            FileReader._screen_opened(str(protected), fh)


def test_reader_requires_the_approved_path(tmp_path):
    note = tmp_path / "note.md"
    note.write_text(_BENIGN, encoding="utf-8")
    with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
        FileReader().read(str(note), expected_real=str(tmp_path / "other.md"))
    text, _ = FileReader().read(str(note), expected_real=str(note.resolve()))
    assert text == _BENIGN


def test_a_missing_file_still_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        FileReader().read(str(tmp_path / "gone.md"))


def test_a_directory_is_a_read_error(tmp_path):
    folder = tmp_path / "folder.md"
    folder.mkdir()

    _text, meta = FileReader().read(str(folder))

    assert meta["format"] == "error"


@requires_symlinks
def test_html_reads_through_the_opened_file(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<p>first</p><p>second</p>", encoding="utf-8")
    link = tmp_path / "linked.html"
    link.symlink_to(page)

    text, meta = FileReader().read(str(link))

    assert meta["format"] == "html"
    assert "first" in text and "second" in text


def _count_opens(monkeypatch) -> list[str]:
    """Every ``open_shared`` call during the test, by path."""
    real_open = readers.open_shared
    opened: list[str] = []

    def counting_open(path):
        opened.append(str(path))
        return real_open(path)

    monkeypatch.setattr(readers, "open_shared", counting_open)
    return opened


def test_docx_reads_through_the_opened_file(tmp_path, monkeypatch):
    docx = pytest.importorskip("docx")
    path = tmp_path / "plan.docx"
    document = docx.Document()
    document.add_paragraph("docx body text")
    document.save(str(path))
    opened = _count_opens(monkeypatch)

    text, meta = FileReader().read(str(path))

    assert meta["format"] == "docx", meta.get("error")
    assert "docx body text" in text
    assert opened == [str(path)]


def test_xlsx_reads_through_the_opened_file(tmp_path, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "book.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["alpha", "beta"])
    book.save(str(path))
    opened = _count_opens(monkeypatch)

    text, meta = FileReader().read(str(path))

    assert meta["format"] == "xlsx", meta.get("error")
    assert "alpha | beta" in text
    assert opened == [str(path)]
