"""A knowledge folder scan leaves out a file whose path is not valid UTF-8 and takes the rest.

A file name whose bytes are not UTF-8 (``k-caf\\xe9.md``, as an unpacked archive can leave
it) reaches Python with a lone surrogate, and sqlite3 refuses to bind such a path as text.
One file like that fails the scan's state write, so the walk leaves it out and names it
once, escaped, in a warning. Every case walks or scans a real folder under ``tmp_path``; the
odd names are made through bytes paths; a case skips when the file system refuses such a name.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.folder_watcher import FolderWatcher, walk_filters
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or sys.getfilesystemencoding() != "utf-8",
    reason="a file name that is not UTF-8 needs a Linux file system and a UTF-8 file name encoding",
)

_REPLY = json.dumps(
    {"title": "Doc", "entities": [], "relations": [], "category": "document", "summary": "s"}
)
_ODD = b"k-caf\xe9.md"
_NOTE = b"# A note\n\nA made-up note under a name that is not UTF-8.\n"


class _Pool:
    """An extraction pool that answers every prompt with one fixed reply."""

    async def send_batch(self, prompts, timeout=60.0):
        return [_REPLY for _ in prompts]

    async def send(self, prompt, timeout=60.0):
        return ""


@pytest.fixture
def store(tmp_path: Path, opened) -> KnowledgeStore:
    return opened(KnowledgeStore(str(tmp_path / "knowledge.db")))


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    made = tmp_path / "folder"
    made.mkdir()
    yield made
    # Removed through a bytes path, so no later listing of tmp_path meets an odd name.
    shutil.rmtree(os.fsencode(made))


def _plain(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_text(f"# {name}\n\nA made-up note in {name}.\n", encoding="utf-8")


@contextmanager
def _skip_if_name_rejected() -> Iterator[None]:
    """Some file systems (ZFS ``utf8only=on``) refuse to create an odd name."""
    try:
        yield
    except OSError as exc:
        if exc.errno != errno.EILSEQ:
            raise
        pytest.skip("this file system refuses a file name that is not UTF-8")


def _odd(directory: bytes, name: bytes = _ODD) -> None:
    with _skip_if_name_rejected():
        handle = open(os.path.join(directory, name), "wb")
    with handle:
        handle.write(_NOTE)


def _watcher(store: KnowledgeStore) -> FolderWatcher:
    pipeline = IngestionPipeline(
        store=store,
        extractor=EntityExtractor(pool=_Pool()),
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    return FolderWatcher(store, pipeline)


async def _scan(store: KnowledgeStore, source_id: str) -> dict:
    """One scan's counts. A scan that raises on a path fails the test by name."""
    source = dict(store.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())
    try:
        return await _watcher(store).scan_source(source)
    except UnicodeEncodeError as exc:
        pytest.fail(f"the scan raised {exc!r}")


def _indexed(store: KnowledgeStore, source_id: str) -> list[str]:
    rows = store.db.execute(
        "SELECT file_path FROM folder_file_state WHERE source_id = ? AND status = 'done'",
        (source_id,),
    ).fetchall()
    return sorted(os.path.basename(str(row["file_path"])) for row in rows)


def _warned(caplog: pytest.LogCaptureFixture, folder: Path) -> list[str]:
    """The walk's own warnings about ``folder``: other loggers use the same words."""
    under = "(first: " + ascii(str(folder) + os.sep)[:-1]
    return [
        message
        for r in caplog.records
        if r.name == "kiro_crew.knowledge.folder_watcher"
        and "not valid UTF-8" in (message := r.getMessage())
        and under in message
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("odd_first", [True, False], ids=["made-first", "made-last"])
async def test_a_scan_leaves_out_a_file_whose_name_is_not_utf8_and_takes_the_rest(
    store: KnowledgeStore, folder: Path, caplog: pytest.LogCaptureFixture, odd_first: bool
) -> None:
    if odd_first:
        _odd(os.fsencode(folder))
    _plain(folder, "a-first.md", "z-last.md")
    if not odd_first:
        _odd(os.fsencode(folder))
    source_id = store.add_source("folder", "local_folder", str(folder))

    with caplog.at_level("WARNING", logger="kiro_crew.knowledge.folder_watcher"):
        first = await _scan(store, source_id)
        second = await _scan(store, source_id)

    assert (first["new"], second["new"]) == (2, 0)
    assert _indexed(store, source_id) == ["a-first.md", "z-last.md"]
    warned = _warned(caplog, folder)
    assert len(warned) == 2
    assert all("left out 1 file(s)" in line and "k-caf\\udce9.md" in line for line in warned)
    # The name is logged escaped: a raw surrogate breaks the handler that writes the record.
    assert "\udce9" not in caplog.text


@pytest.mark.asyncio
async def test_a_scan_leaves_out_the_files_under_a_directory_whose_name_is_not_utf8(
    store: KnowledgeStore, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _plain(folder, "a-first.md")
    odd_dir = os.path.join(os.fsencode(folder), b"caf\xe9")
    with _skip_if_name_rejected():
        os.mkdir(odd_dir)
    _odd(odd_dir, b"one.md")
    _odd(odd_dir, b"two.md")
    source_id = store.add_source("folder", "local_folder", str(folder))

    with caplog.at_level("WARNING", logger="kiro_crew.knowledge.folder_watcher"):
        stats = await _scan(store, source_id)

    assert (stats["new"], _indexed(store, source_id)) == (1, ["a-first.md"])
    warned = _warned(caplog, folder)
    assert len(warned) == 1 and "left out 2 file(s)" in warned[0]


@pytest.mark.asyncio
async def test_an_odd_name_with_a_newline_cannot_start_a_second_log_line(
    store: KnowledgeStore, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _plain(folder, "a-first.md")
    _odd(os.fsencode(folder), b"k-caf\xe9\nERROR forged line.md")
    source_id = store.add_source("folder", "local_folder", str(folder))

    with caplog.at_level("WARNING", logger="kiro_crew.knowledge.folder_watcher"):
        stats = await _scan(store, source_id)

    assert (stats["new"], _indexed(store, source_id)) == (1, ["a-first.md"])
    warned = _warned(caplog, folder)
    assert len(warned) == 1
    assert "\n" not in warned[0] and "\\nERROR forged line.md" in warned[0]


@pytest.mark.asyncio
async def test_a_folder_of_plain_names_is_scanned_without_a_warning(
    store: KnowledgeStore, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _plain(folder, "a-first.md", "caf\u00e9.md")
    source_id = store.add_source("folder", "local_folder", str(folder))

    with caplog.at_level("WARNING", logger="kiro_crew.knowledge.folder_watcher"):
        stats = await _scan(store, source_id)

    assert (stats["new"], _indexed(store, source_id)) == (2, ["a-first.md", "caf\u00e9.md"])
    assert _warned(caplog, folder) == []


def test_the_walk_that_counts_an_added_folder_leaves_the_file_out_and_names_it(
    store: KnowledgeStore, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _plain(folder, "a-first.md")
    _odd(os.fsencode(folder))

    with caplog.at_level("WARNING", logger="kiro_crew.knowledge.folder_watcher"):
        found = _watcher(store)._walk(str(folder), **walk_filters({}, "local_folder"))

    assert [os.path.basename(path) for path, _ in found] == ["a-first.md"]
    warned = _warned(caplog, folder)
    assert len(warned) == 1 and "left out 1 file(s)" in warned[0]
