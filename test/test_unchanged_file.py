"""``already_written`` says yes only when the write it stands for would change nothing."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from kiro_crew.atomic_write import atomic_write
from kiro_crew.unchanged_file import already_written

POSIX_MODES = pytest.mark.skipif(os.name == "nt", reason="Windows keeps no permission bits")


@pytest.fixture
def written(tmp_path: Path) -> Path:
    path = tmp_path / "spec.json"
    atomic_write(path, '{\n  "a": 1\n}\n')
    return path


def test_what_the_writer_left_is_already_written(written: Path) -> None:
    assert already_written(written, '{\n  "a": 1\n}\n')


def test_bytes_are_compared_as_they_are_written(tmp_path: Path, monkeypatch) -> None:
    """The writer turns the line ends of a text into the system's, and leaves bytes alone."""
    monkeypatch.setattr("kiro_crew.atomic_write.text_bytes", lambda text: text.encode() + b"\r")
    path = tmp_path / "config.json"
    atomic_write(path, b"{}\n")
    assert already_written(path, b"{}\n") and not already_written(path, "{}\n")


@pytest.mark.parametrize("text", ['{\n  "a": 2\n}\n', "", '{\n  "a": 1\n}\n '])
def test_other_text_is_not(written: Path, text: str) -> None:
    assert not already_written(written, text)


def test_a_file_that_is_not_there_is_not(tmp_path: Path) -> None:
    assert not already_written(tmp_path / "none", "")
    assert not already_written(tmp_path, "")


@POSIX_MODES
def test_a_mode_wider_than_the_writer_gives_is_written_again(written: Path) -> None:
    given = stat.S_IMODE(written.stat().st_mode)
    written.chmod(0o666)
    assert already_written(written, '{\n  "a": 1\n}\n') is (given == 0o666)
    written.chmod(0o600)
    assert already_written(written, '{\n  "a": 1\n}\n')


@POSIX_MODES
def test_inside_the_data_home_only_an_owner_only_file_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = tmp_path / "apps" / "record.json"
    atomic_write(path, "x\n")
    assert already_written(path, "x\n")
    path.chmod(0o640)
    assert not already_written(path, "x\n")


def test_a_link_and_a_second_name_are_replaced_as_the_writer_replaces_them(
    written: Path, tmp_path: Path
) -> None:
    text = '{\n  "a": 1\n}\n'
    os.link(written, tmp_path / "second")
    assert not already_written(written, text)
    (tmp_path / "second").unlink()
    try:
        (tmp_path / "link").symlink_to(written)
    except OSError:
        return  # this account cannot make links
    assert not already_written(tmp_path / "link", text)
