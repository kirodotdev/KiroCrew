"""A no-link read that fails mid-read closes its descriptor exactly once."""

from __future__ import annotations

import os

from kiro_crew import hooks


def test_a_read_error_closes_the_descriptor_once(tmp_path, monkeypatch):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"weekly numbers\n")
    stale: list[int] = []
    real_close = os.close

    def checking_close(fd: int) -> None:
        # A number that is already closed here could, under load, be another
        # request's freshly opened file.
        try:
            os.fstat(fd)
        except OSError:
            stale.append(fd)
        real_close(fd)

    def failing_read(fh, limit):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "close", checking_close)
    monkeypatch.setattr(hooks, "bounded_read", failing_read)
    assert hooks.safe_read_file_bytes_nolink(str(target)) is None
    assert stale == []


def test_a_plain_read_still_returns_the_bytes(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"weekly numbers\n")
    assert hooks.safe_read_file_bytes_nolink(str(target)) == b"weekly numbers\n"
