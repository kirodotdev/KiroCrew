"""The size bound on ``installed.json`` holds for a file whose reported size is 0."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_plugins_helpers import install
from named_cases_helpers import named_cases

from kiro_crew.agent_plugins import discovery
from kiro_crew.agent_plugins.model import Discovery

BOUND = discovery.MAX_INDEX_BYTES
_INDEX = json.dumps({"installedPowers": [{"name": "demo"}]})


def _padded(total: int) -> bytes:
    """A valid index of exactly *total* bytes: whitespace, then the document."""
    body = _INDEX.encode("utf-8")
    return b" " * (total - len(body)) + body


class _Counting:
    """Wraps an open file and adds up what its ``read`` calls hand back."""

    def __init__(self, handle, sizes: list[int]) -> None:
        self._handle = handle
        self._sizes = sizes

    def __enter__(self):
        self._handle.__enter__()
        return self

    def __exit__(self, *exc):
        return self._handle.__exit__(*exc)

    def read(self, *args):
        data = self._handle.read(*args)
        self._sizes.append(len(data))
        return data

    def __getattr__(self, name):
        return getattr(self._handle, name)


@pytest.fixture()
def reads(monkeypatch) -> list[int]:
    """The size of every read of ``installed.json``, in order."""
    sizes: list[int] = []
    real_open = Path.open

    def opening(self, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        return _Counting(handle, sizes) if self.name == "installed.json" else handle

    monkeypatch.setattr(Path, "open", opening)
    return sizes


@pytest.fixture()
def reports_size_zero(monkeypatch) -> None:
    """``installed.json`` is a regular file whose ``stat`` says it holds 0 bytes."""
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        info = real_stat(self, *args, **kwargs)
        if self.name == "installed.json":
            return SimpleNamespace(st_mode=info.st_mode, st_size=0)
        return info

    monkeypatch.setattr(Path, "stat", stat)


def _write_index(home: Path, raw: bytes) -> None:
    (home / "installed.json").write_bytes(raw)


class TestFileReportingNoSize:
    def test_a_file_over_the_bound_is_refused_and_not_read_past_it(
        self, tmp_path, reads, reports_size_zero
    ):
        install(tmp_path, "demo")
        _write_index(tmp_path, _padded(4 * BOUND))
        reads.clear()
        assert discovery.discover(tmp_path) == Discovery()
        assert discovery.installed_names(tmp_path) == []
        assert reads and max(reads) <= BOUND + 1

    def test_a_file_one_byte_over_the_bound_is_refused(self, tmp_path, reports_size_zero):
        install(tmp_path, "demo")
        _write_index(tmp_path, _padded(BOUND + 1))
        assert discovery.installed_names(tmp_path) == []

    def test_a_file_exactly_at_the_bound_is_read(self, tmp_path, reports_size_zero):
        install(tmp_path, "demo")
        _write_index(tmp_path, _padded(BOUND))
        assert discovery.installed_names(tmp_path) == ["demo"]

    def test_a_refusal_is_logged_as_too_large(self, tmp_path, reports_size_zero, caplog):
        install(tmp_path, "demo")
        _write_index(tmp_path, _padded(2 * BOUND))
        with caplog.at_level("WARNING", logger=discovery.logger.name):
            discovery.installed_names(tmp_path)
        assert [r.getMessage().endswith("is too large to read") for r in caplog.records] == [True]


class TestUnchangedReads:
    def test_a_real_file_over_the_bound_is_refused_without_a_read(self, tmp_path, reads):
        install(tmp_path, "demo")
        _write_index(tmp_path, _padded(2 * BOUND))
        reads.clear()
        assert discovery.discover(tmp_path) == Discovery()
        assert reads == []

    def test_an_ordinary_index_lists_its_names(self, tmp_path, reads):
        install(tmp_path, "demo")
        reads.clear()
        assert discovery.installed_names(tmp_path) == ["demo"]
        assert sum(reads) == os.path.getsize(tmp_path / "installed.json")

    def test_an_index_with_a_byte_order_mark_and_crlf_lists_its_names(self, tmp_path):
        text = '{\r\n  "installedPowers": [\r\n    {"name": "demo"}\r\n  ]\r\n}'
        _write_index(tmp_path, b"\xef\xbb\xbf" + text.encode("utf-8"))
        assert discovery.installed_names(tmp_path) == ["demo"]

    @pytest.mark.parametrize(
        "size_fixture",
        [
            *named_cases(
                "test_an_index_that_is_not_utf8_lists_nothing_and_is_no_read_failure",
                "size_fixture",
                [None],
                ids=["real-size"],
            ),
            *named_cases(
                "test_an_index_that_is_not_utf8_and_reports_no_size_gives_the_same",
                "size_fixture",
                ["reports_size_zero"],
                ids=["no-size"],
            ),
        ],
    )
    def test_an_index_that_is_not_utf8_lists_nothing_and_is_no_read_failure(
        self, tmp_path, request, size_fixture
    ):
        if size_fixture:
            request.getfixturevalue(size_fixture)
        _write_index(tmp_path, b'{"installedPowers": [{"name": "\xff"}]}')
        assert discovery.discover(tmp_path) == Discovery()
