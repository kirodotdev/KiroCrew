"""``kirocrew update`` when the code is current and the built dashboard is not.

Git does not track ``static/dist``, so a ``git pull`` moves the code and leaves the
dashboard behind. Real git against a local origin; the build and the install are stubs.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from kiro_crew import cli_server, platform_compat
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
_DIST = Path("src", "kiro_crew", "static", "dist")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
        errors="replace",
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", text.strip())


def _stamp(proj: Path, tree: str) -> None:
    dist = proj / _DIST
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "build-id.json").write_text(
        json.dumps({"buildId": "b", "websiteTree": tree}), encoding="utf-8"
    )


class _Steps:
    """What the stubbed build and install did, in order; *outcome* is the build's."""

    def __init__(self) -> None:
        self.ran: list[str] = []
        self.outcome = "built"


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> _Steps:
    steps = _Steps()

    def _build(proj: Path) -> FrontendBuildResult:
        steps.ran.append("build")
        if steps.outcome == "built":
            _stamp(proj, _git(proj, "rev-parse", "HEAD:website"))
        return FrontendBuildResult(steps.outcome)  # type: ignore[arg-type]

    monkeypatch.setattr(cli_server, "build_frontend_sync", _build)
    monkeypatch.setattr(
        cli_server.release_apply, "apply_release", lambda _r: steps.ran.append("install") or 0
    )
    monkeypatch.setattr(
        cli_server, "_snapshot_memory_or_exit", lambda: steps.ran.append("snapshot")
    )
    return steps


@pytest.fixture
def pulled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A clone at its origin's tip whose dashboard was built one commit earlier."""
    if platform_compat.trusted_git_bin() is None:
        pytest.skip("no git in the trusted folders")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, ".gitignore", "src/kiro_crew/static/dist/\n")
    _commit(work, "website/app.ts", "one\n")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "crew"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--", bare.as_uri(), str(proj))
    _stamp(proj, _git(proj, "rev-parse", "HEAD:website"))
    _commit(work, "website/app.ts", "two\n")
    _git(work, "push", "-q", bare.as_uri(), "main")
    _git(proj, "pull", "-q", "--ff-only")

    monkeypatch.delenv("KIROCREW_EDITION_DIR", raising=False)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    # The update puts the node dirs first on PATH; give it back after.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout", lambda root, **kw: True
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *a: None)
    monkeypatch.setattr(cli_server, "_refresh_agent_config", lambda proj: None)
    monkeypatch.setattr(cli_server, "_revalidate_gateway_update_check", lambda: None)
    monkeypatch.setattr("kiro_crew.crewmate_harness.kiro_cli_runs_anywhere", lambda cfg: False)
    return proj


def test_a_pulled_checkout_gets_its_dashboard_built_once(
    pulled: Path, steps: _Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_server._update()

    out = capsys.readouterr().out
    assert steps.ran == ["snapshot", "build", "install"]
    assert "the dashboard was built from another version" in out
    assert "✅ Kiro Crew updated!" in out
    assert "kirocrew restart" in out

    cli_server._update()

    assert steps.ran == ["snapshot", "build", "install"], "a current dashboard was built again"
    assert "✅ Already up to date!" in capsys.readouterr().out


def test_a_dashboard_that_recorded_no_tree_is_left_alone(
    pulled: Path, steps: _Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    _stamp(pulled, "")

    cli_server._update()

    assert steps.ran == []
    assert "✅ Already up to date!" in capsys.readouterr().out


def test_uncommitted_changes_are_not_built(
    pulled: Path, steps: _Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    (pulled / "website" / "app.ts").write_text("edited\n", encoding="utf-8")

    cli_server._update()

    out = capsys.readouterr().out
    assert steps.ran == []
    assert "uncommitted changes" in out
    assert "make build" in out


def test_local_commits_are_not_built(
    pulled: Path, steps: _Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(pulled, "local.txt", "mine\n")

    cli_server._update()

    out = capsys.readouterr().out
    assert steps.ran == []
    assert "Already up to date! (1 local commit(s) ahead" in out
    assert "make build" in out


def test_a_git_driver_named_by_the_checkout_refuses_the_rebuild(
    pulled: Path, steps: _Steps, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["", "filter.x.clean"])
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.repo_exec_config_reason",
        lambda proj, **_k: next(answers),
    )

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert steps.ran == []
    assert "Update refused: filter.x.clean" in capsys.readouterr().out


def test_a_skipped_build_over_an_old_dashboard_is_not_reported_as_success(
    pulled: Path, steps: _Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    steps.outcome = "skipped"

    cli_server._update()

    out = capsys.readouterr().out
    assert steps.ran == ["snapshot", "build", "install"]
    assert "except the dashboard, which is still the previous version" in out
    assert f"run `make build` in {pulled}" in out
    assert "✅ Kiro Crew updated!" not in out
