"""The python file-grep engine reads a file's encoding as ripgrep does with no ``--encoding``.

ripgrep detects a UTF-8 or UTF-16 byte-order mark, drops it and transcodes. The python
engine skipped UTF-16 text as binary (its bytes hold a NUL beside every ASCII character)
and kept a UTF-8 mark in the first line's preview, so one folder gave different results
on a host without ``rg``.
"""

from __future__ import annotations

import codecs
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import files as f
from kiro_crew.testing.wait import default_timeout

TEXT = "first line\nthe needleword here\n"


def _hits(tmp_path: Path, data: bytes) -> list[dict]:
    (tmp_path / "notes.txt").write_bytes(data)
    hits, truncated = f._grep_python(str(tmp_path), "needleword", f.time.monotonic() + 30)
    assert truncated is False
    return hits


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(codecs.BOM_UTF16_LE + TEXT.encode("utf-16-le"), id="utf-16-le"),
        pytest.param(codecs.BOM_UTF16_BE + TEXT.encode("utf-16-be"), id="utf-16-be"),
        pytest.param(codecs.BOM_UTF8 + TEXT.encode("utf-8"), id="utf-8-bom"),
        pytest.param(TEXT.encode("utf-8"), id="utf-8-control"),  # found on main too
    ],
)
def test_a_marked_or_utf8_text_file_is_searched_as_ripgrep_reads_it(tmp_path, data):
    hits = _hits(tmp_path, data)
    assert [(h["line"], h["preview"]) for h in hits] == [(2, "the needleword here")]


def test_a_utf8_mark_is_not_in_the_first_line_preview(tmp_path):
    (tmp_path / "notes.txt").write_bytes(codecs.BOM_UTF8 + b"needleword first\n")
    hits, _ = f._grep_python(str(tmp_path), "needleword", f.time.monotonic() + 30)
    assert [h["preview"] for h in hits] == ["needleword first"]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"needleword\x00binary", id="nul-in-utf-8"),
        pytest.param(TEXT.encode("utf-16-le"), id="utf-16-without-a-mark"),
        pytest.param(
            codecs.BOM_UTF16_LE + "needleword\x00".encode("utf-16-le"), id="nul-after-transcoding"
        ),
    ],
)
def test_a_file_with_a_nul_after_decoding_is_still_binary(tmp_path, data):
    # Controls: main skips these too, and the new decode must not let them through.
    assert _hits(tmp_path, data) == []


_MARKED = {
    "le.txt": codecs.BOM_UTF16_LE + TEXT.encode("utf-16-le"),
    "be.txt": codecs.BOM_UTF16_BE + TEXT.encode("utf-16-be"),
    "bom.txt": codecs.BOM_UTF8 + b"needleword first\n",
    "plain.txt": TEXT.encode("utf-8"),
    "bin.dat": b"needleword\x00binary",
}


def _runnable_rg() -> str | None:
    """A ripgrep that answers ``--version``; a version-manager shim with none selected does not."""
    found = shutil.which("rg")
    if found is None:
        return None
    try:
        done = subprocess.run([found, "--version"], capture_output=True, timeout=default_timeout())
    except (OSError, subprocess.SubprocessError):
        return None
    return found if done.returncode == 0 and done.stdout.startswith(b"ripgrep") else None


def test_both_engines_answer_marked_files_identically(tmp_path, monkeypatch):
    # Probed once, here: the fixtures have already isolated the user's configuration,
    # which a version-manager shim reads to pick its ripgrep.
    found = _runnable_rg()
    if found is None:
        pytest.skip("no runnable ripgrep")
    for name, data in _MARKED.items():
        (tmp_path / name).write_bytes(data)
    # On the facade: it rebinds the engine functions onto its own globals.
    monkeypatch.setattr(f, "_grep_rg_executable", lambda: found)
    # Run ripgrep itself, not the host's confinement: a runner with no sandbox
    # backend would refuse the wrap and give no verdict to compare.
    monkeypatch.setattr(f, "wrap_argv", lambda cmd: (cmd, None))
    monkeypatch.setattr(f, "cgroup_scope_argv", lambda cmd: cmd)
    deadline = f.time.monotonic() + 30
    answer = f._grep_rg(str(tmp_path), "needleword", deadline)
    assert answer is not None, "ripgrep gave no verdict"
    with_rg, _ = answer
    without_rg, _ = f._grep_python(str(tmp_path), "needleword", deadline)

    def key(hits: list[dict]) -> list[tuple[str, int, str]]:
        return sorted((Path(h["file"]).name, h["line"], h["preview"]) for h in hits)

    assert key(with_rg) == key(without_rg)
    assert {name for name, _, _ in key(without_rg)} == {"le.txt", "be.txt", "bom.txt", "plain.txt"}
