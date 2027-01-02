"""The code fingerprint reads line endings the way the user's own git does."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from kiro_crew.code_fingerprint import _git_fingerprint
from kiro_crew.platform_compat import trusted_git_bin
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [trusted_git_bin(), "-C", str(repo), *args],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _crlf_checkout(tmp_path: Path, monkeypatch, autocrlf: str) -> Path:
    """A repository whose blob is LF and whose working file is CRLF, under a global *autocrlf*."""
    if trusted_git_bin() is None:
        pytest.skip("no trusted git on this host")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f"[core]\n\tautocrlf = {autocrlf}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "src.py").write_bytes(b"x = 1\ny = 2\n")
    _git(repo, "-c", "core.autocrlf=false", "add", "src.py")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")
    (repo / "src.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    # Move the stat data so git has to read the content again.
    os.utime(repo / "src.py", ns=(1, 1))
    return repo


@pytest.mark.parametrize("autocrlf", ["true", "input"])
def test_a_crlf_rewrite_git_calls_clean_keeps_the_bare_tree_id(tmp_path, monkeypatch, autocrlf):
    repo = _crlf_checkout(tmp_path, monkeypatch, autocrlf)
    assert "+" not in _git_fingerprint(repo)


def test_a_real_edit_still_moves_the_fingerprint(tmp_path, monkeypatch):
    repo = _crlf_checkout(tmp_path, monkeypatch, "true")
    (repo / "src.py").write_bytes(b"x = 1\r\ny = 3\r\n")
    assert "+" in _git_fingerprint(repo)


def test_crlf_still_counts_where_the_users_git_counts_it(tmp_path, monkeypatch):
    repo = _crlf_checkout(tmp_path, monkeypatch, "false")
    assert "+" in _git_fingerprint(repo)
