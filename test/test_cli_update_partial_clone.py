"""``kirocrew update`` on a partial clone (``git clone --filter=blob:none``).

Such a clone's fetch brings commits and no file contents, and the update runs git
with on-demand downloads off, so without a download of its own the reset fails on
the first changed file. These tests run real git against a local origin that serves
filtered clones; only the steps after the reset are stubbed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import cli_server, kiro_cli
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.platform import update_partial_clone
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=cwd,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
        errors="replace",
    )
    return out.stdout.strip()


def _missing(proj: Path, rev: str) -> list[str]:
    listing = _git(proj, "rev-list", "--objects", "--no-walk", "--missing=print", rev)
    return [line for line in listing.splitlines() if line.startswith("?")]


def _commit(work: Path, text: str) -> str:
    """Change a top-level file, one in a folder, and the file the floor check reads."""
    (work / "pkg").mkdir(exist_ok=True)
    (work / "top.txt").write_text(f"top {text}\n", encoding="utf-8")
    (work / "pkg" / "mod.txt").write_text(f"mod {text}\n", encoding="utf-8")
    (work / "pyproject.toml").write_text(
        f'[project]\nname = "x{text}"\nrequires-python = ">=3.10"\n', encoding="utf-8"
    )
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", text)
    return _git(work, "rev-parse", "HEAD")


@pytest.fixture
def clone(monkeypatch, tmp_path: Path):
    """``clone(*flags)`` -> (checkout one commit behind origin, that new commit)."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "1")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    _git(bare, "config", "uploadpack.allowFilter", "true")
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")

    def _clone(*flags: str) -> tuple[Path, str]:
        proj = tmp_path / "crew"
        subprocess.run(
            ["git", "clone", "-q", *flags, "--", bare.as_uri(), str(proj)],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        new = _commit(work, "2")
        _git(work, "push", "-q", str(bare), "main")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
        return proj, new

    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout", lambda root, **kw: True
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr(kiro_cli, "resolve_kiro_cli", lambda **kw: None)
    monkeypatch.setattr(cli_server, "build_frontend_sync", lambda p: FrontendBuildResult("built"))
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *a: None)
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(cli_server, "_snapshot_memory_or_exit", lambda: None)
    monkeypatch.setattr(cli_server, "_refresh_agent_config", lambda proj: None)
    monkeypatch.setattr(cli_server, "_revalidate_gateway_update_check", lambda: None)
    monkeypatch.setattr(cli_server.release_apply, "apply_release", lambda release: 0)
    return _clone


@pytest.mark.parametrize("filter_spec", ["blob:none", "tree:0"])
def test_a_partial_clone_updates(clone, capsys, filter_spec) -> None:
    proj, new = clone(f"--filter={filter_spec}")

    cli_server._update()

    assert "✅ Kiro Crew updated!" in capsys.readouterr().out
    assert _git(proj, "rev-parse", "HEAD") == new
    assert (proj / "top.txt").read_text(encoding="utf-8") == "top 2\n"
    assert (proj / "pkg" / "mod.txt").read_text(encoding="utf-8") == "mod 2\n"
    assert _git(proj, "status", "--porcelain") == ""
    assert _git(proj, "config", "remote.origin.partialclonefilter") == filter_spec


def test_a_failed_download_changes_nothing(clone, monkeypatch, capsys) -> None:
    proj, new = clone("--filter=blob:none")
    before = _git(proj, "rev-parse", "HEAD")
    monkeypatch.setattr(
        update_partial_clone,
        "_download",
        lambda *a: subprocess.CompletedProcess([], 128, b"", b"fatal: no route to origin"),
    )

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    out = capsys.readouterr().out
    assert "Could not download the new version's files: fatal: no route to origin" in out
    assert "git reset" not in out
    assert _git(proj, "rev-parse", "HEAD") == before
    assert (proj / "top.txt").read_text(encoding="utf-8") == "top 1\n"
    assert _missing(proj, new), "the precondition: the new files are not in the clone"


def test_an_origin_changed_after_the_fetch_is_not_contacted(clone, monkeypatch, capsys) -> None:
    proj, new = clone("--filter=blob:none")
    before = _git(proj, "rev-parse", "HEAD")
    moved = "https://unapproved.invalid/x.git"
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason",
        lambda url: "source not allowed" if url == moved else "",
    )
    listed = update_partial_clone._missing_objects

    def _list_then_move(*args):
        result = listed(*args)
        _git(proj, "remote", "set-url", "origin", moved)
        return result

    def _never(*_a: object) -> None:
        raise AssertionError("a refused origin must not be contacted")

    monkeypatch.setattr(update_partial_clone, "_missing_objects", _list_then_move)
    monkeypatch.setattr(update_partial_clone, "_download", _never)

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert "blocked by security policy: source not allowed" in capsys.readouterr().out
    assert _git(proj, "rev-parse", "HEAD") == before


def test_a_complete_clone_downloads_nothing_more(clone, monkeypatch, capsys) -> None:
    proj, new = clone()

    def _never(*_a: object) -> None:
        raise AssertionError("a complete clone must not fetch by object id")

    monkeypatch.setattr(update_partial_clone, "_download", _never)

    cli_server._update()

    assert "✅ Kiro Crew updated!" in capsys.readouterr().out
    assert _git(proj, "rev-parse", "HEAD") == new
    config = _git(proj, "config", "--list", "--local")
    assert "promisor" not in config, "the update must not turn it into a partial clone"


def test_a_git_too_old_for_stdin_is_left_to_download_for_itself(clone, monkeypatch) -> None:
    proj, new = clone("--filter=blob:none")
    _git(proj, "fetch", "-q", "origin", "main")
    monkeypatch.setattr(
        update_partial_clone,
        "_download",
        lambda *a: subprocess.CompletedProcess([], 129, b"", b"error: unknown option `stdin'"),
    )
    env = dict(os.environ)

    reason = update_partial_clone.fetch_missing_objects(
        str(proj), new, env=env, fetch_env=env, refusal=lambda: ""
    )

    assert reason == ""


def test_objects_origin_never_sends_are_an_error(clone, monkeypatch) -> None:
    proj, new = clone("--filter=blob:none")
    _git(proj, "fetch", "-q", "origin", "main")
    monkeypatch.setattr(
        update_partial_clone, "_download", lambda *a: subprocess.CompletedProcess([], 0, b"", b"")
    )
    env = dict(os.environ)

    reason = update_partial_clone.fetch_missing_objects(
        str(proj), new, env=env, fetch_env=env, refusal=lambda: ""
    )

    assert reason == "origin did not send 3 of them"


def test_the_ids_are_sent_with_bare_newlines(monkeypatch, tmp_path: Path) -> None:
    """Bytes, so Windows does not write a carriage return into each id."""
    sent: list[object] = []

    def _run(args, **kwargs):
        sent.append(kwargs["input"])
        assert not {"text", "encoding", "errors", "universal_newlines"} & kwargs.keys()
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(update_partial_clone.platform_compat, "run_killing_tree_on_timeout", _run)

    update_partial_clone._download(str(tmp_path), ["a" * 40, "b" * 40], {})

    assert sent == [b"a" * 40 + b"\n" + b"b" * 40 + b"\n"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names hold no such character")
def test_a_file_name_is_not_read_as_a_missing_id(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a\r?name").write_text("x\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "odd name")

    assert update_partial_clone._missing_objects(str(tmp_path), "HEAD", dict(os.environ)) == []
