"""The file readers' open goes through the directories the sensitive-path check judged.

``_open_checked_file`` validates the path, runs the sensitive-path check on it and
then opens it. Where the platform can walk a directory chain by descriptor, that
open walks the validated path's own directories with ``O_NOFOLLOW`` on each, as the
pinned write in the same module does, so a directory swapped for a link between the
check and the open is refused instead of followed. Opening a directory needs read
permission, so under a directory that grants only search the file opens by name as
before, and the descriptor's kernel path is judged by the same check.

The swap is forced from inside the check: the stand-in for ``files.is_sensitive_path``
answers for the path, then replaces its directory with a link to a protected one.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import pinned_fs
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import files

pytestmark = pytest.mark.skipif(
    not pinned_fs.supports_pinned_walk(), reason="no descriptor-relative directory walk here"
)

_ORDINARY = b"ordinary project notes"
_PROTECTED = b"PROTECTED-CONTENT-MARKER"


class _Tree:
    """A project file and a protected directory holding a file of the same name."""

    def __init__(self, root: Path, name: str = "notes.txt", *, under: str = "proj") -> None:
        root = Path(os.path.realpath(root))  # the validated spelling the check is handed
        self.vault = root / "vault"
        self.vault.mkdir()
        (self.vault / name).write_bytes(_PROTECTED)
        self.parent = root / under / "sub"
        self.parent.mkdir(parents=True)
        self.target = self.parent / name
        self.target.write_bytes(_ORDINARY)

    def protected(self, path: str) -> bool:
        return path == str(self.vault) or path.startswith(str(self.vault) + os.sep)

    def swap_parent(self) -> None:
        self.parent.rename(self.parent.with_name("sub.orig"))
        self.parent.symlink_to(self.vault, target_is_directory=True)


def _fence(monkeypatch: pytest.MonkeyPatch, tree: _Tree, *, swap: bool) -> list[str]:
    """Stand in for the check: refuse the vault; with *swap*, swap the parent once judged."""
    judged: list[str] = []

    def is_sensitive_path(path: str, *_args, **_kwargs) -> bool:
        judged.append(path)
        if swap and path == str(tree.target) and judged.count(path) == 1:
            tree.swap_parent()
            return False
        return tree.protected(path)

    monkeypatch.setattr(files, "is_sensitive_path", is_sensitive_path)
    return judged


def _open(path: Path) -> files._CheckedFile | files._OpenDenied:
    return files._open_checked_file(str(path), tool_name="file_read")


def _bytes_or_refusal(checked: files._CheckedFile | files._OpenDenied) -> bytes | files._OpenDenied:
    if isinstance(checked, files._OpenDenied):
        return checked
    with checked.file:
        return checked.file.read()


@pytest.fixture
def search_only(tmp_path: Path):
    """A directory that grants search but not read, restored for the cleanup."""
    top = tmp_path / "top"
    top.mkdir()
    yield top
    top.chmod(0o755)


def _make_search_only(top: Path) -> None:
    top.chmod(0o311)
    if os.access(top, os.R_OK):
        pytest.skip("this process may read any directory, so the walk is never refused")


def test_a_directory_swapped_for_a_link_after_the_check_is_refused(tmp_path, monkeypatch):
    tree = _Tree(tmp_path)
    judged = _fence(monkeypatch, tree, swap=True)

    got = _bytes_or_refusal(_open(tree.target))

    assert str(tree.target) in judged, "the check never ran, so nothing was swapped"
    if not isinstance(got, files._OpenDenied):
        pytest.fail(f"the open followed the swapped directory and read {got!r}")
    assert got == files._OpenDenied("symlink_refused", str(tree.target))


@pytest.mark.parametrize(
    "case", ["protected_file", "ordinary_file", "linked_directory", "linked_name"]
)
def test_paths_settled_before_the_check_answer_as_they_did(tmp_path, monkeypatch, case):
    """With no swap after the check, each path gets the answer it always got."""
    tree = _Tree(tmp_path)
    _fence(monkeypatch, tree, swap=False)
    raw = tree.target
    if case == "protected_file":
        raw = tree.vault / tree.target.name
    elif case == "linked_directory":
        tree.swap_parent()
    elif case == "linked_name":
        tree.target.unlink()
        tree.target.symlink_to(tree.vault / tree.target.name)
    expected = os.path.realpath(raw)

    got = _bytes_or_refusal(_open(raw))

    if case == "ordinary_file":
        assert got == _ORDINARY
    else:
        assert got == files._OpenDenied("sensitive_path", expected)


def test_a_file_under_a_search_only_directory_opens_as_it_did(tmp_path, monkeypatch, search_only):
    tree = _Tree(tmp_path, under="top")
    _fence(monkeypatch, tree, swap=False)
    _make_search_only(search_only)

    assert _bytes_or_refusal(_open(tree.target)) == _ORDINARY


def test_a_swap_under_a_search_only_directory_is_refused_by_the_opened_path(
    tmp_path, monkeypatch, search_only
):
    tree = _Tree(tmp_path, under="top")
    judged = _fence(monkeypatch, tree, swap=True)
    _make_search_only(search_only)

    got = _bytes_or_refusal(_open(tree.target))

    if not isinstance(got, files._OpenDenied):
        pytest.fail(f"the by-name open followed the swapped directory and read {got!r}")
    assert got == files._OpenDenied("symlink_refused", str(tree.target))
    assert str(tree.vault / tree.target.name) in judged, "the opened file's own path was not judged"


def test_a_file_gone_at_the_open_is_not_found(tmp_path, monkeypatch):
    tree = _Tree(tmp_path)
    _fence(monkeypatch, tree, swap=False)

    def gone(path: str) -> int:
        raise OSError(errno.ENOENT, "no such file", path)

    monkeypatch.setattr(files, "_open_rb_nofollow", gone)

    assert _open(tree.target) == files._OpenDenied("not_found", str(tree.target))


_ROUTES: dict[str, Callable] = {
    "/api/file-read": handlers.api_file_read,
    "/api/file-raw": handlers.api_file_raw,
    "/api/file-download": handlers.api_file_download,
    "/api/file-stream": handlers.api_file_stream,
    "/api/file-sheet": handlers.api_file_sheet,
    "/api/file-office-preview": handlers.api_file_office_preview,
    "/api/file-office-deck": handlers.api_file_office_deck,
    "/api/file-office-slides": handlers.api_file_office_slides,
}


# The text preview answers every failed read with its one 500; the other routes
# answer the link refusal with their own 403.
_LINK_REFUSED = (403, "symlinks not allowed")


def _error_of(body: bytes) -> object:
    try:
        answer = json.loads(body)
    except ValueError:  # not a JSON refusal: the route served bytes
        return None
    return answer.get("error") if isinstance(answer, dict) else None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "name", "answer"),
    [
        ("/api/file-read", "notes.csv", (500, "failed to read file")),
        ("/api/file-raw", "chart.png", _LINK_REFUSED),
        ("/api/file-download", "notes.csv", _LINK_REFUSED),
        ("/api/file-stream", "talk.mp4", _LINK_REFUSED),
        ("/api/file-sheet", "budget.xlsx", _LINK_REFUSED),
        ("/api/file-office-preview", "report.docx", _LINK_REFUSED),
        ("/api/file-office-deck", "deck.pptx", _LINK_REFUSED),
        ("/api/file-office-slides", "deck.pptx", _LINK_REFUSED),
    ],
)
async def test_every_route_answers_the_swap_with_the_link_refusal(
    tmp_path, monkeypatch, route, name, answer
):
    tree = _Tree(tmp_path, name)
    judged = _fence(monkeypatch, tree, swap=True)
    app = web.Application()
    app.router.add_get(route, _ROUTES[route])

    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        async with TestClient(TestServer(as_owner(app))) as client:
            resp = await client.get(route, params={"path": str(tree.target)})
            body = await resp.read()

    assert str(tree.target) in judged, "the check never ran, so nothing was swapped"
    assert _PROTECTED not in body
    assert (resp.status, _error_of(body)) == answer, body[:200]
