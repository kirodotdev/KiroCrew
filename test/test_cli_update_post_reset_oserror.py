"""``kirocrew update`` around its reset: the reset itself, and the steps after it.

Real git against a local origin; only the steps after the reset (frontend build,
release install, node, the memory snapshot) are stubbed.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import cli_server, kiro_cli
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
        errors="replace",
    )
    return out.stdout.strip()


@pytest.fixture
def checkout(monkeypatch, tmp_path: Path):
    """A clone one commit behind its origin, with every post-reset step stubbed."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("a\n", encoding="utf-8")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-q", "-m", "a")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "crew"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--", bare.as_uri(), str(proj))
    (work / "b.txt").write_text("b\n", encoding="utf-8")
    _git(work, "add", "b.txt")
    _git(work, "commit", "-q", "-m", "b")
    _git(work, "push", "-q", bare.as_uri(), "main")

    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    # _update() puts the node dirs first on os.environ["PATH"]; give it back after.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout", lambda root, **kw: True
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *a: None)
    monkeypatch.setattr(cli_server, "_snapshot_memory_or_exit", lambda: None)
    monkeypatch.setattr(cli_server, "_refresh_agent_config", lambda proj: None)
    monkeypatch.setattr(cli_server, "_revalidate_gateway_update_check", lambda: None)
    monkeypatch.setattr("kiro_crew.crewmate_harness.kiro_cli_runs_anywhere", lambda cfg: True)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.kas_bundle_route", lambda: False)
    monkeypatch.setattr(cli_server, "build_frontend_sync", lambda p: FrontendBuildResult("built"))
    return proj


@pytest.fixture
def installed(monkeypatch) -> list[object]:
    calls: list[object] = []
    monkeypatch.setattr(cli_server.release_apply, "apply_release", lambda r: calls.append(r) or 0)
    return calls


@pytest.mark.parametrize(
    "content",
    [b"", b"#!/srv/missing-interpreter\n"],
    ids=["empty-file", "script-with-missing-interpreter"],
)
def test_a_kiro_cli_that_cannot_run_does_not_stop_the_install(
    checkout, installed, monkeypatch, capsys, tmp_path, content
) -> None:
    fake = tmp_path / "kiro-cli"
    fake.write_bytes(content)
    fake.chmod(0o755)
    monkeypatch.setattr(kiro_cli, "resolve_kiro_cli", lambda **kw: str(fake))

    cli_server._update()

    out = capsys.readouterr().out
    assert "kiro-cli update could not run" in out
    assert installed, "the install after the moved checkout was skipped"
    assert "✅ Kiro Crew updated!" in out


def test_a_dirty_tree_with_no_terminal_keeps_the_changes_and_says_so(
    checkout, monkeypatch, capsys
) -> None:
    (checkout / "a.txt").write_text("edited\n", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    before = _git(checkout, "rev-parse", "HEAD")

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 0
    assert "Aborted. Your changes were kept; nothing was updated." in capsys.readouterr().out
    assert _git(checkout, "rev-parse", "HEAD") == before
    assert (checkout / "a.txt").read_text(encoding="utf-8") == "edited\n"


def test_the_reset_has_no_timeout_and_moves_the_tree(checkout, installed, monkeypatch) -> None:
    """A timeout's kill lands mid-checkout: old files gone, new ones unwritten, HEAD unmoved."""
    monkeypatch.setattr("kiro_crew.crewmate_harness.kiro_cli_runs_anywhere", lambda cfg: False)
    real_run = subprocess.run
    resets: list[dict[str, object]] = []

    def _recording_run(argv, *args, **kwargs):
        if list(argv[:3]) == ["git", "reset", "--hard"]:
            resets.append(kwargs)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _recording_run)

    cli_server._update()

    assert len(resets) == 1
    assert resets[0].get("timeout") is None
    assert (checkout / "b.txt").read_text(encoding="utf-8") == "b\n"
    assert installed, "the install after the moved checkout was skipped"


def test_kas_as_the_main_harness_still_updates_a_kiro_cli_a_role_runs(
    checkout, installed, monkeypatch, capsys, tmp_path
) -> None:
    """A Bot pin or failover member on Kiro CLI runs kiro-cli even when KAS is the default."""
    fake = tmp_path / "kiro-cli"
    fake.write_bytes(b"")
    fake.chmod(0o755)
    monkeypatch.setattr(kiro_cli, "resolve_kiro_cli", lambda **kw: str(fake))
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.kas_bundle_route", lambda: True)

    cli_server._update()

    out = capsys.readouterr().out
    assert "KAS runs Kiro Crew's own engine bundle" not in out
    assert "kiro-cli update could not run" in out
