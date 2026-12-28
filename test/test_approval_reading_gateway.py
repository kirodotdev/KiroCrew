"""The script-reading limits of ``approval_reading.gateway``, and what it keeps."""

from __future__ import annotations

import asyncio
import os

import pytest

from kiro_crew.approval_reading import gateway


def test_a_plain_script_is_read(tmp_path):
    (tmp_path / "go.sh").write_text("echo hi\n", encoding="utf-8")
    assert gateway.read_script("go.sh", str(tmp_path)) == gateway.Script("echo hi\n", "")


def test_a_relative_path_without_a_folder_is_not_guessed():
    assert gateway.read_script("go.sh", "").reason == "unresolved"


def test_a_missing_script_says_so(tmp_path):
    assert gateway.read_script("go.sh", str(tmp_path)).reason == "missing"


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs symlinks")
def test_a_link_is_not_followed(tmp_path):
    (tmp_path / "real.sh").write_text("echo hi\n", encoding="utf-8")
    os.symlink(tmp_path / "real.sh", tmp_path / "link.sh")
    assert gateway.read_script("link.sh", str(tmp_path)) == gateway.Script(None, "not_regular")


def test_a_protected_path_is_refused_before_opening(tmp_path, monkeypatch):
    (tmp_path / "secret.sh").write_text("echo hi\n", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr(gateway, "is_sensitive_path", lambda path: True)
    monkeypatch.setattr(
        gateway, "safe_read_file_bytes_nolink", lambda path, **kw: opened.append(path)
    )
    assert gateway.read_script("secret.sh", str(tmp_path)).reason == "protected"
    assert opened == []


def test_a_large_script_is_not_shown(tmp_path):
    (tmp_path / "big.sh").write_text("#" * (gateway.MAX_SCRIPT_BYTES + 1), encoding="utf-8")
    assert gateway.read_script("big.sh", str(tmp_path)).reason == "too_large"


def test_a_binary_file_is_not_shown(tmp_path):
    (tmp_path / "bin.sh").write_bytes(b"\xff\xfe\x00")
    assert gateway.read_script("bin.sh", str(tmp_path)).reason == "not_regular"


def test_a_reading_is_kept_with_why_it_asked(monkeypatch):
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())
    ident = asyncio.run(gateway.keep_reading("echo hi", why="yolo_off"))
    kept = gateway.kept_reading(ident)
    assert kept is not None and kept["why"] == "yolo_off" and kept["ok"]


def test_only_the_newest_readings_are_kept(monkeypatch):
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())
    monkeypatch.setattr(gateway, "MAX_KEPT", 1)
    first = asyncio.run(gateway.keep_reading("echo one"))
    second = asyncio.run(gateway.keep_reading("echo two"))
    assert gateway.kept_reading(first) is None
    assert gateway.kept_reading(second) is not None


def test_a_failure_leaves_the_card_without_a_reading(monkeypatch):
    def boom(command, cwd):
        raise RuntimeError("no")

    monkeypatch.setattr(gateway, "build", boom)
    assert asyncio.run(gateway.keep_reading("echo hi")) == ""
