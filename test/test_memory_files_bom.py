"""A memory file saved "UTF-8 with BOM" reads as the same text as one saved without it."""

from __future__ import annotations

import codecs
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import memory as memory_module
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_files import LocalMemoryFiles
from kiro_crew.platform.interfaces import MemoryRoots

_TODAY = "2026-03-05"
_PREFS = "# Prefs\r\n\r\n- I like tea ☕\r\n".encode()
_PROJECTS = b"# Projs\r\n\r\n- Apollo\r\n"
_DAY = f"# {_TODAY}\r\n\r\n#### 09:00\r\nshipped the reader\r\n".encode()


@pytest.fixture(autouse=True)
def _fixed_day(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 3, 5, 12, 0, tzinfo=timezone.utc)
    _floor_monkeypatch.setattr(memory_module, "memory_now", lambda: now)


def _store(root: Path, mark: bytes, version: int = 1) -> MemoryStore:
    memory = root / "ws" / "memory"
    (memory / "history").mkdir(parents=True)
    (memory / "preferences.md").write_bytes(mark + _PREFS)
    (memory / "projects.md").write_bytes(mark + _PROJECTS)
    (memory / "history" / f"{_TODAY}.md").write_bytes(mark + _DAY)
    return MemoryStore(workspace=root / "ws", index_db=root / "index.db", memory_version=version)


@pytest.mark.parametrize("reader", ["read_entry", "read_text", "read_text_for_rewrite"])
def test_each_reader_drops_the_leading_marks_and_stays_strict(tmp_path: Path, reader: str) -> None:
    memory = tmp_path / "ws" / "memory"
    (memory / "history").mkdir(parents=True)
    files = LocalMemoryFiles(
        MemoryRoots(workspace=tmp_path / "ws", memory_dir=memory, history_dir=memory / "history")
    )
    path = memory / "projects.md"

    def read() -> str:
        if reader == "read_entry":
            return files.read_entry(path, require_readable=True).content
        return getattr(files, reader)(path)

    for marks in (1, 2):
        path.write_bytes(codecs.BOM_UTF8 * marks + b"- Apollo\n")
        assert read() == "- Apollo\n"
    # Past the start, U+FEFF is the file's own text, so it is kept.
    path.write_bytes(codecs.BOM_UTF8 + b"- Apollo " + codecs.BOM_UTF8 + b"\n")
    assert read() == "- Apollo \ufeff\n"
    # A file cut inside the mark is damaged, not empty.
    for damaged in (codecs.BOM_UTF8 + b"- Apollo \xff\n", b"\xef", b"\xef\xbb"):
        path.write_bytes(damaged)
        with pytest.raises((UnicodeDecodeError, OSError)):
            read()


def test_the_prompt_text_matches_a_file_saved_without_the_mark(tmp_path: Path) -> None:
    def prompt(name: str, mark: bytes) -> list[str]:
        store = _store(tmp_path / name, mark)
        texts = [store.activity_index(), store.get_context(), store.get_activity_context()]
        return [text.replace(str(tmp_path / name), "<root>") for text in texts]

    shown = prompt("marked", codecs.BOM_UTF8)
    assert shown == prompt("plain", b"")
    assert "- Projects: # Projs\n" in shown[0]
    assert "I like tea" in shown[1] and "shipped the reader" in shown[1]
    # Reading changes no byte on disk.
    memory = tmp_path / "marked" / "ws" / "memory"
    assert (memory / "preferences.md").read_bytes() == codecs.BOM_UTF8 + _PREFS
    assert (memory / "projects.md").read_bytes() == codecs.BOM_UTF8 + _PROJECTS


def test_member_documents_drop_the_mark(tmp_path: Path) -> None:
    store = _store(tmp_path, codecs.BOM_UTF8, version=2)
    assert store.read_preferences() == _PREFS.decode("utf-8")
    assert store.read_projects() == _PROJECTS.decode("utf-8")


def test_a_rewrite_keeps_every_line_of_a_marked_file(tmp_path: Path) -> None:
    store = _store(tmp_path, codecs.BOM_UTF8)
    store.add_preference("short answers")
    store.append_history("wrote the test")

    memory = tmp_path / "ws" / "memory"
    prefs = (memory / "preferences.md").read_text(encoding="utf-8")
    assert prefs == "# Prefs\n\n- I like tea ☕\n- short answers\n"
    day = (memory / "history" / f"{_TODAY}.md").read_text(encoding="utf-8")
    assert day.startswith(f"# {_TODAY}\n\n#### 09:00\nshipped the reader\n")
    assert day.endswith("wrote the test\n")


@pytest.mark.parametrize("damaged", [b"\xef", b"\xef\xbb"])
def test_a_file_cut_inside_the_mark_is_never_overwritten(tmp_path: Path, damaged: bytes) -> None:
    store = _store(tmp_path, b"")
    memory = tmp_path / "ws" / "memory"
    day = memory / "history" / f"{_TODAY}.md"
    (memory / "preferences.md").write_bytes(damaged)
    day.write_bytes(damaged)

    with pytest.raises(UnicodeDecodeError):
        store.add_preference("short answers")
    with pytest.raises(UnicodeDecodeError):
        store.append_history("wrote the test")

    assert (memory / "preferences.md").read_bytes() == damaged
    assert day.read_bytes() == damaged
