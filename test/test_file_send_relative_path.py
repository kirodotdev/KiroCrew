"""``file_send`` refuses a relative path.

The Crew tools may run on one backend that several chats share, whose folder is
``<workspace>/_default`` and can hold other sessions' files. A relative path would
resolve there and send that folder's file of the same name, not the chat's, so the
tool asks for an absolute path, as its schema already says, before any read. That is
with the runtime fabric on, whose shared backends make it so. With it off no Crew server
runs on such a backend, and a relative path is read as on main.
"""

from __future__ import annotations

from pathlib import PureWindowsPath

import pytest

from kiro_crew.mcp_tools import messaging


def _planted_default(tmp_path, monkeypatch):
    backend = tmp_path / "_default"
    backend.mkdir()
    (backend / "report.md").write_text("another session's file", encoding="utf-8")
    monkeypatch.chdir(backend)
    return backend


def _recording_reads(monkeypatch) -> list[str]:
    """Record every path the tool reads, and stop it there with no file."""
    reads: list[str] = []
    monkeypatch.setattr(messaging, "safe_read_file_bytes", lambda raw: reads.append(raw) or None)
    return reads


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_relative_path_is_refused_and_nothing_is_read(tmp_path, monkeypatch):
    _planted_default(tmp_path, monkeypatch)
    reads = _recording_reads(monkeypatch)

    out = messaging.file_send("file_send", {"path": "report.md"})

    assert out.startswith("Error:") and "absolute path" in out
    assert reads == [], "a relative path was read"


def test_with_the_fabric_off_a_relative_path_is_read_as_on_main(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _planted_default(tmp_path, monkeypatch)
    reads = _recording_reads(monkeypatch)

    out = messaging.file_send("file_send", {"path": "report.md"})

    assert "absolute path" not in out
    assert reads == ["report.md"], "main reads the path as written"


def test_an_absolute_path_is_read_as_before(tmp_path, monkeypatch):
    backend = _planted_default(tmp_path, monkeypatch)
    reads = _recording_reads(monkeypatch)
    target = str(backend / "report.md")

    out = messaging.file_send("file_send", {"path": target})

    assert reads == [target]
    assert "absolute path" not in out


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_windows_path_with_no_drive_is_refused_as_relative(monkeypatch):
    """It would take the tool server's drive, not the chat's."""
    reads = _recording_reads(monkeypatch)
    monkeypatch.setattr(messaging, "Path", PureWindowsPath)
    out = messaging.file_send("file_send", {"path": "/reports/result.txt"})
    assert out.startswith("Error:") and "absolute path" in out
    assert reads == []
