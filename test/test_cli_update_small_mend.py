"""The small interrupted-update mend, exercised at each up-to-date exit."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_server
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.git_divergence import UNREADABLE_UNPARSEABLE, DivergenceUnreadable
from kiro_crew.platform import update_pending
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
_DIST = Path("src", "kiro_crew", "static", "dist")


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


def _commit(repo: Path, name: str) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _empty_commit(repo: Path, name: str) -> str:
    _git(repo, "commit", "-q", "--allow-empty", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _stamp(proj: Path, tree: str) -> None:
    dist = proj / _DIST
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "build-id.json").write_text(
        json.dumps({"buildId": "test", "websiteTree": tree}), encoding="utf-8"
    )


def _marker(proj: Path) -> Path:
    return proj / _git(proj, "rev-parse", "--git-path", update_pending.MARKER_NAME)


class _Steps:
    def __init__(self) -> None:
        self.build_next: object = "built"
        self.install_rc = 0
        self.builds = 0
        self.installs = 0
        self.snapshots = 0

    def build(self, proj: Path) -> FrontendBuildResult:
        self.builds += 1
        action = self.build_next
        if isinstance(action, BaseException) or (
            isinstance(action, type) and issubclass(action, BaseException)
        ):
            raise action
        if action == "built":
            _stamp(proj, _git(proj, "rev-parse", "HEAD:website"))
        return FrontendBuildResult(action)  # type: ignore[arg-type]

    def install(self, release: object) -> int:
        self.installs += 1
        return self.install_rc

    def snapshot(self) -> None:
        self.snapshots += 1


@pytest.fixture
def crew(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "a.txt")
    _commit(work, "website/old.txt")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "crew"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--", bare.as_uri(), str(proj))
    _commit(work, "b.txt")
    target = _commit(work, "website/app.txt")
    _git(work, "push", "-q", bare.as_uri(), "main")

    steps = _Steps()
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout", lambda root, **kw: True
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *a: None)
    monkeypatch.setattr("kiro_crew.crewmate_harness.kiro_cli_runs_anywhere", lambda cfg: False)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.kas_bundle_route", lambda: False)
    monkeypatch.setattr(cli_server, "_snapshot_memory_or_exit", steps.snapshot)
    monkeypatch.setattr(cli_server, "_refresh_agent_config", lambda proj: None)
    monkeypatch.setattr(cli_server, "_revalidate_gateway_update_check", lambda: None)
    monkeypatch.setattr(cli_server, "build_frontend_sync", steps.build)
    monkeypatch.setattr(cli_server.release_apply, "apply_release", steps.install)
    return SimpleNamespace(proj=proj, work=work, target=target, steps=steps)


def _reset_counts(steps: _Steps) -> None:
    steps.builds = steps.installs = steps.snapshots = 0


def test_the_up_to_date_exit_finishes_an_interrupted_install(crew):
    crew.steps.install_rc = 1
    with pytest.raises(SystemExit):
        cli_server._update()
    assert _git(crew.proj, "rev-parse", "HEAD") == crew.target
    assert _marker(crew.proj).is_file()

    crew.steps.install_rc = 0
    _reset_counts(crew.steps)
    cli_server._update()

    assert crew.steps.installs == 1
    assert not _marker(crew.proj).exists()


def test_a_successful_update_leaves_no_record(crew):
    cli_server._update()

    assert _git(crew.proj, "rev-parse", "HEAD") == crew.target
    assert (crew.steps.builds, crew.steps.installs) == (1, 1)
    assert not _marker(crew.proj).exists()


def test_a_tracked_edit_with_a_record_builds_nothing_and_keeps_it(crew, capsys):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    (crew.proj / "a.txt").write_text("edited\n", encoding="utf-8")
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert "Not rebuilt, because this checkout has uncommitted changes." in out
    assert (crew.steps.builds, crew.steps.installs, crew.steps.snapshots) == (0, 0, 0)
    assert marker.is_file()


def test_a_failed_finish_keeps_the_record(crew):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    crew.steps.install_rc = 1
    _reset_counts(crew.steps)

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert (crew.steps.builds, crew.steps.installs) == (1, 1)
    assert marker.is_file()


def test_a_build_stopped_before_it_recorded_a_tree_is_finished(crew):
    crew.steps.build_next = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cli_server._update()
    assert _git(crew.proj, "rev-parse", "HEAD") == crew.target
    assert not (crew.proj / _DIST / "build-id.json").exists()

    crew.steps.build_next = "built"
    _reset_counts(crew.steps)
    cli_server._update()

    assert (crew.steps.builds, crew.steps.installs) == (1, 1)
    assert not _marker(crew.proj).exists()


def test_the_divergence_up_to_date_exit_refuses_a_local_commit(crew, capsys):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    _commit(crew.proj, "local.txt")
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert (crew.steps.builds, crew.steps.installs, crew.steps.snapshots) == (0, 0, 0)
    assert marker.is_file()
    assert "Already up to date! (1 local commit(s) ahead of origin/main)" in out
    assert "An earlier update of this checkout did not finish its install" in out
    assert f"Run `make build` in {crew.proj} if you have not done so since." in out


def test_the_tree_diff_up_to_date_exit_refuses_an_empty_local_commit(crew, capsys):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    _empty_commit(crew.proj, "local empty")
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert (crew.steps.builds, crew.steps.installs, crew.steps.snapshots) == (0, 0, 0)
    assert marker.is_file()
    assert "✅ Already up to date!" in out
    assert "An earlier update of this checkout did not finish its install" in out
    assert f"Run `make build` in {crew.proj} if you have not done so since." in out


def test_the_second_post_prompt_pass_refuses_a_local_commit(crew, capsys, monkeypatch):
    marker = _marker(crew.proj)
    update_pending.write(marker, crew.target)
    (crew.proj / "a.txt").write_text("edited\n", encoding="utf-8")

    def answer(_prompt: str) -> str:
        # The prompt waits: keep the edit as a local commit and take the
        # fetched target too, so the second pass sees an ahead-only checkout.
        _git(crew.proj, "add", "a.txt")
        _git(crew.proj, "commit", "-q", "-m", "local edit")
        _git(crew.proj, "merge", "-q", "--no-edit", crew.target)
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert (crew.steps.builds, crew.steps.installs, crew.steps.snapshots) == (0, 0, 0)
    assert marker.is_file()
    assert "Already up to date! (2 local commit(s) ahead of origin/main)" in out
    assert "An earlier update of this checkout did not finish its install" in out
    assert f"Run `make build` in {crew.proj} if you have not done so since." in out


def test_the_tree_diff_up_to_date_exit_refuses_an_unreadable_count(crew, capsys, monkeypatch):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    monkeypatch.setattr(
        cli_server,
        "count_divergence_sync",
        lambda *a, **k: DivergenceUnreadable(UNREADABLE_UNPARSEABLE, "unreadable"),
    )
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert (crew.steps.builds, crew.steps.installs, crew.steps.snapshots) == (0, 0, 0)
    assert marker.is_file()
    assert "✅ Already up to date!" in out
    assert "An earlier update of this checkout did not finish its install" in out
    assert f"Run `make build` in {crew.proj} if you have not done so since." in out


def test_the_origin_proof_waits_as_long_as_the_listing(monkeypatch, tmp_path: Path):
    seen: list[float] = []

    def _slow_origin(args, **kwargs):
        seen.append(kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("kiro_crew.platform_compat.run_killing_tree_on_timeout", _slow_origin)
    cli_server._remote_refs_present(str(tmp_path), {}, ["refs/tags/v1.0.0"], "release tags")
    cli_server._origin_tag_commits(str(tmp_path), ["v1.0.0"], {})

    assert seen == [60, 60]


def test_release_finish_refuses_a_tag_origin_does_not_confirm(crew, monkeypatch):
    marker = _marker(crew.proj)
    update_pending.write(marker, crew.target)
    monkeypatch.setattr("kiro_crew.cli_server_update._origin_tag_commits", lambda *a, **k: set())
    calls: list[str] = []
    monkeypatch.setattr(cli_server, "_build_and_install", lambda proj: calls.append(proj))

    with pytest.raises(SystemExit) as stop:
        cli_server._finish_pending(
            str(crew.proj),
            os.environ.copy(),
            "already",
            release_tags=("v9.9.9",),
            fetch_env=os.environ.copy(),
        )

    assert stop.value.code == 1
    assert calls == []
    assert marker.is_file()


@pytest.fixture
def release_crew(crew, monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """A depth-1 clone of release tag ``v0.13.0-rc.5``; origin also has ``v0.13.1``."""
    work = tmp_path / "rwork"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "fork.txt")
    _commit(work, "website/old.txt")
    _git(work, "checkout", "-q", "-b", "release")
    _commit(work, "rc5.txt")
    _git(work, "tag", "-a", "v0.13.0-rc.5", "-m", "v0.13.0-rc.5")
    v0131 = _commit(work, "v0131.txt")
    _git(work, "tag", "-a", "v0.13.1", "-m", "v0.13.1")
    _git(work, "checkout", "-q", "main")
    _commit(work, "main0.txt")
    bare = tmp_path / "rorigin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "rcrew"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--depth",
        "1",
        "--branch",
        "v0.13.0-rc.5",
        "--",
        bare.as_uri(),
        str(proj),
    )
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    return SimpleNamespace(proj=proj, v0131=v0131, steps=crew.steps)


def test_the_release_exit_finishes_an_interrupted_install(release_crew, monkeypatch):
    release_crew.steps.install_rc = 1
    with pytest.raises(SystemExit):
        cli_server._update(release="0.13.1")
    assert _git(release_crew.proj, "rev-parse", "HEAD") == release_crew.v0131
    assert _marker(release_crew.proj).is_file()

    release_crew.steps.install_rc = 0
    _reset_counts(release_crew.steps)
    cli_server._update(release="0.13.1")

    assert release_crew.steps.installs == 1
    assert not _marker(release_crew.proj).exists()
