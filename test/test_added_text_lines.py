"""Tests for .github/scripts/added-text-lines.sh, the input of Code Review's woke scan.

Each case builds a real two-commit repository and asserts which added lines the
script prints, so a file whose lines never reach woke fails here instead of
passing the scan silently in CI.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "added-text-lines.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "code-review.yml"

MARKER = "added-marker-line"
# A real PNG header: its NUL bytes make git, with no attributes, call it binary.
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(64)

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="runs the woke scan's shell, which needs a POSIX bash",
)


class _Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self._git("init", "-q")

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout.strip()

    def write(self, rel: str, data: bytes) -> None:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self) -> str:
        self._git("add", "-A")
        self._git("commit", "-qm", "c")
        return self._git("rev-parse", "HEAD")

    def added_lines(
        self, base: str, head: str, *pathspecs: str, env: dict[str, str] | None = None
    ) -> list[str]:
        result = subprocess.run(
            ["bash", str(SCRIPT), base, head, *pathspecs],
            cwd=self.root,
            check=False,
            capture_output=True,
            env=env,
        )
        assert result.returncode == 0, result
        return result.stdout.decode("utf-8", "replace").splitlines()


@pytest.mark.parametrize("attributes", ("", "*.js -diff\n", "app.min.js binary\n"))
def test_a_text_file_reaches_the_scan_whatever_the_pr_attributes_say(
    tmp_path: Path, attributes: str
) -> None:
    repo = _Repo(tmp_path / "repo")
    repo.write("app.min.js", b"seed\n")
    base = repo.commit()
    repo.write("app.min.js", f"seed\n{MARKER}\n".encode())
    if attributes:
        repo.write(".gitattributes", attributes.encode())
    head = repo.commit()
    assert MARKER in repo.added_lines(base, head)


@pytest.mark.parametrize("attributes", ("", "*.png diff\n", "*.png text\n"))
def test_a_binary_file_stays_out_of_the_scan_whatever_the_pr_attributes_say(
    tmp_path: Path, attributes: str
) -> None:
    repo = _Repo(tmp_path / "repo")
    repo.write("logo.png", PNG)
    base = repo.commit()
    repo.write("logo.png", PNG + f"\n{MARKER}\n".encode())
    if attributes:
        repo.write(".gitattributes", attributes.encode())
    head = repo.commit()
    assert not [line for line in repo.added_lines(base, head) if MARKER in line]


def test_an_added_line_that_starts_with_a_plus_reaches_the_scan(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "repo")
    repo.write("notes.md", b"seed\n")
    base = repo.commit()
    repo.write("notes.md", f"seed\n+{MARKER}\n++{MARKER}\n".encode())
    head = repo.commit()
    assert repo.added_lines(base, head) == [f"+{MARKER}", f"++{MARKER}"]


def test_a_renamed_file_contributes_only_its_changed_lines(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "repo")
    body = "".join(f"unchanged line {n}\n" for n in range(20)).encode()
    repo.write("old.txt", body)
    base = repo.commit()
    (repo.root / "old.txt").unlink()
    repo.write("new.txt", body + f"{MARKER}\n".encode())
    head = repo.commit()
    assert repo.added_lines(base, head) == [MARKER]


def test_an_exclude_pathspec_keeps_its_file_out(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "repo")
    repo.write("CHANGELOG.md", b"seed\n")
    repo.write("logo.png", PNG)
    base = repo.commit()
    repo.write("CHANGELOG.md", f"seed\n{MARKER}\n".encode())
    repo.write("logo.png", PNG + b"\nother\n")
    head = repo.commit()
    assert repo.added_lines(base, head, ":(exclude)CHANGELOG.md") == []


def _env_with_a_tr_that_reads_the_locale_charset(bin_dir: Path) -> dict[str, str]:
    """An environment whose tr stops at a byte the UTF-8 locale cannot decode.

    macOS's tr does this ("tr: Illegal byte sequence"), and the macOS runners
    run in en_US.UTF-8; GNU tr reads bytes whatever the locale, so on Linux the
    script's binary check only meets this behaviour through the stand-in.
    """
    real_tr = shutil.which("tr")
    assert real_tr is not None
    bin_dir.mkdir()
    stand_in = bin_dir / "tr"
    stand_in.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "charset = (os.environ.get('LC_ALL') or os.environ.get('LC_CTYPE')"
        " or os.environ.get('LANG') or '').lower()\n"
        "data = sys.stdin.buffer.read()\n"
        "if 'utf-8' in charset or 'utf8' in charset:\n"
        "    try:\n"
        "        data.decode('utf-8')\n"
        "    except UnicodeDecodeError:\n"
        "        sys.exit('tr: Illegal byte sequence')\n"
        f"sys.exit(subprocess.run([{real_tr!r}, *sys.argv[1:]], input=data).returncode)\n",
        encoding="utf-8",
    )
    stand_in.chmod(0o700)
    env = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_CTYPE")}
    env["LANG"] = "en_US.UTF-8"
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    return env


@pytest.mark.parametrize(
    "header",
    (PNG, b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(64)),
    ids=("png", "jpeg"),
)
def test_a_binary_file_stays_out_when_tr_reads_the_locale_charset(
    tmp_path: Path, header: bytes
) -> None:
    repo = _Repo(tmp_path / "repo")
    repo.write("logo.bin", header)
    base = repo.commit()
    repo.write("logo.bin", header + f"\n{MARKER}\n".encode())
    head = repo.commit()
    env = _env_with_a_tr_that_reads_the_locale_charset(tmp_path / "bin")
    assert not [line for line in repo.added_lines(base, head, env=env) if MARKER in line]


def test_the_woke_step_scans_the_script_output() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (step,) = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("name") == "Scan only changed lines"
    ]
    assert "bash .github/scripts/added-text-lines.sh" in step["run"]
    assert "git diff" not in step["run"]
