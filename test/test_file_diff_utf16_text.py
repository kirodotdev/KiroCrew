"""Marked UTF-16/UTF-32 text files open in the text view, not the hex view."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine
from kiro_crew.dashboard.file_diff.formats import available_views, detect_kind, normalize_to_file
from kiro_crew.dashboard.file_diff.formats_stream import wide_text_encoding
from kiro_crew.security import redact
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _normalize(src: Path, dst: Path) -> str:
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    result = normalize_to_file(  # flake-ok: child wait bounded below the per-test timeout
        "text", "text", src, dst, deadline=deadline
    )
    assert result.ok, result.reason
    return dst.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("utf16le_bom.txt", b"\xff\xfe" + "hello\r\nsecond line\r\n".encode("utf-16-le")),
        ("utf16be_bom.txt", b"\xfe\xff" + "hello\r\nsecond line\r\n".encode("utf-16-be")),
        ("utf32le_bom.txt", b"\xff\xfe\x00\x00" + "hello\r\nsecond line\r\n".encode("utf-32-le")),
    ],
)
def test_marked_wide_text_is_text_and_decodes(tmp_path: Path, filename: str, data: bytes) -> None:
    src = tmp_path / filename
    src.write_bytes(data)
    assert detect_kind(str(src), data[:512]) == "text"
    assert available_views("text") == ["text"]
    assert _normalize(src, tmp_path / "out.txt") == "hello\nsecond line\n"


def test_utf8_control_produces_the_same_text(tmp_path: Path) -> None:
    utf8 = tmp_path / "utf8.txt"
    utf8.write_bytes(b"hello\r\nsecond line\r\n")
    assert detect_kind(str(utf8), utf8.read_bytes()[:512]) == "text"
    assert _normalize(utf8, tmp_path / "out.txt") == "hello\nsecond line\n"


def test_binary_starting_with_utf16_bom_stays_binary(tmp_path: Path) -> None:
    src = tmp_path / "blob.bin"
    src.write_bytes(b"\xff\xfe\x00\x00\x01\x02\x03")
    assert detect_kind(str(src), src.read_bytes()[:512]) == "binary"


def test_unmarked_utf16_stays_binary(tmp_path: Path) -> None:
    src = tmp_path / "unmarked.txt"
    src.write_bytes("hello\r\nsecond line\r\n".encode("utf-16-le"))
    assert detect_kind(str(src), src.read_bytes()[:512]) == "binary"


@pytest.mark.parametrize(
    ("bom", "codec"),
    [
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
        (b"\xff\xfe\x00\x00", "utf-32-le"),
        (b"\x00\x00\xfe\xff", "utf-32-be"),
    ],
)
def test_astral_first_character_is_text_and_decodes(tmp_path: Path, bom: bytes, codec: str) -> None:
    # The first character is astral (a surrogate pair in UTF-16), so a
    # 4-byte peek would end mid-pair; the full head must still name the codec.
    data = bom + "\U0001f600hello\r\n".encode(codec)
    src = tmp_path / "astral.txt"
    src.write_bytes(data)
    assert detect_kind(str(src), data[:512]) == "text"
    assert _normalize(src, tmp_path / "out.txt") == "\U0001f600hello\n"


def test_surrogate_pair_cut_by_the_head_boundary(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "A".encode("utf-16-le") * 4094 + "\U0001f600".encode("utf-16-le")
    assert len(data) == 8194
    head = data[:8192]
    assert wide_text_encoding(head, final=False) == "utf-16"
    assert wide_text_encoding(head, final=True) is None  # same bytes, treated as EOF
    src = tmp_path / "boundary.txt"
    src.write_bytes(data)
    assert detect_kind(str(src), head) == "text"
    assert _normalize(src, tmp_path / "out.txt") == "A" * 4094 + "\U0001f600"


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfeA\x00\x00",  # odd byte at EOF
        b"\xff\xfe\x00\x00A\x00\x00\x00\x00",  # partial UTF-32 unit at EOF
        b"\xff\xfeA\x00\x3d\xd8",  # ends on a high surrogate at EOF
    ],
)
def test_truncated_wide_text_at_eof_is_binary(data: bytes) -> None:
    assert detect_kind("truncated.txt", data) == "binary"


def test_lone_surrogate_mid_head_is_binary() -> None:
    # High surrogate followed by a non-surrogate: a complete, illegal unit.
    assert detect_kind("lone.txt", b"\xff\xfeA\x00\x00\xd8B\x00") == "binary"


@pytest.mark.parametrize(
    "bom",
    [b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"],
)
def test_bom_only_is_text_and_decodes_empty(tmp_path: Path, bom: bytes) -> None:
    src = tmp_path / "bom_only.txt"
    src.write_bytes(bom)
    assert detect_kind(str(src), bom) == "text"
    assert _normalize(src, tmp_path / "out.txt") == ""


def test_utf32be_astral_first_character_is_text_and_decodes(tmp_path: Path) -> None:
    data = b"\x00\x00\xfe\xff" + "\U0001f600hello\r\n".encode("utf-32-be")
    src = tmp_path / "utf32be.txt"
    src.write_bytes(data)
    assert detect_kind(str(src), data[:512]) == "text"
    assert _normalize(src, tmp_path / "out.txt") == "\U0001f600hello\n"


@pytest.mark.parametrize("redactor", [None, redact], ids=["owner-view", "credential-pass"])
def test_a_truncated_wide_tail_difference_shows_as_a_change(repo: Path, redactor) -> None:
    # The 8 KiB head is clean, so the file opens in the text view; the two
    # sides differ only in the byte after a half code unit at EOF.
    head = b"\xff\xfe" + ("A" * 4096).encode("utf-16-le") + "ok".encode("utf-16-le")
    assert len(head) == 8198 and len(head[:8192]) == 8192
    f = _commit(repo, "note.txt", head + b"\x41")
    f.write_bytes(head + b"\x42")

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redactor))

    assert s.get("reason") is None and s["status"] == "modified", s
    assert (s["kind"], s["view"]) == ("text", "text"), s
    assert 1 <= s["stats"]["hunks"] < 10, s
    page = engine.hunks_page(s["diff_id"], 0, 10)
    assert page is not None
    patch = "\n".join(h["patch"] for h in page["hunks"])
    assert "\\x41" in patch and "\\x42" in patch, patch


def test_a_truncated_wide_file_under_the_head_stays_hex_and_shows_the_change(repo: Path) -> None:
    base = b"\xff\xfe" + "ok".encode("utf-16-le")
    f = _commit(repo, "small.txt", base + b"\x41")
    f.write_bytes(base + b"\x42")

    s = engine.compute(engine.DiffRequest(path=str(f)))

    assert s.get("reason") is None and s["status"] == "modified", s
    assert (s["kind"], s["view"]) == ("binary", "hex"), s
    assert s["stats"]["hunks"] >= 1, s
