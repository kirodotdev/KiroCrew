"""The small interrupted-update mend, exercised at each up-to-date exit."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_server
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.git_divergence import UNREADABLE_UNPARSEABLE, DivergenceUnreadable
from kiro_crew.node_modules_txn import BACKUP_SUFFIX
from kiro_crew.platform import update_governance, update_pending, update_stale_dashboard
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

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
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


def _pending_checkout(crew: SimpleNamespace) -> Path:
    """*crew* on origin's commit with an update recorded as unfinished; its record."""
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    return marker


def _counts(crew: SimpleNamespace) -> tuple[int, int, int]:
    return (crew.steps.builds, crew.steps.installs, crew.steps.snapshots)


@pytest.mark.parametrize("excluded", [False, True])
def test_a_finish_refuses_a_build_input_git_does_not_track(crew, capsys, excluded):
    marker = _pending_checkout(crew)
    (crew.proj / "website" / "vite.config.js").write_text("export default {}\n", encoding="utf-8")
    if excluded:
        exclude = crew.proj / _git(crew.proj, "rev-parse", "--git-path", "info/exclude")
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("vite.config.js\n", encoding="utf-8")

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
    assert "      website/vite.config.js\n" in out
    assert "        git ls-files --others --exclude-per-directory=.gitignore -- website\n" in out
    assert _counts(crew) == (0, 0, 0)
    assert marker.is_file()


@pytest.mark.parametrize(
    ("bit", "gone"),
    [
        ("--assume-unchanged", False),
        ("--skip-worktree", False),
        ("--assume-unchanged", True),
        ("--skip-worktree", True),
    ],
)
def test_a_finish_refuses_an_edit_git_is_told_to_skip(crew, capsys, bit, gone):
    marker = _pending_checkout(crew)
    _git(crew.proj, "update-index", bit, "website/app.txt")
    (crew.proj / "website" / "app.txt").write_text("edited\n", encoding="utf-8")
    if gone:
        (crew.proj / "website" / "app.txt").unlink()
    assert _git(crew.proj, "status", "--porcelain") == ""

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert "      website/app.txt\n" in capsys.readouterr().out
    assert _counts(crew) == (0, 0, 0)
    assert marker.is_file()


def _answer_check_rules(monkeypatch, old_git: bool) -> None:
    """Answer ``sparse-checkout check-rules`` for the rule ``/website/``, whatever git this host has.

    git before 2.41 does not know the question, so the probe gets no answer.
    """
    probe = update_governance._git_probe

    def _probe(proj, *args, **kw):
        if "check-rules" not in args:
            return probe(proj, *args, **kw)
        assert args == ("sparse-checkout", "check-rules", "-z")
        asked = kw["stdin"].decode("utf-8").split("\0")
        kept = "".join(f"{path}\0" for path in asked if path.startswith("website/"))
        return None if old_git else kept

    monkeypatch.setattr(update_governance, "_git_probe", _probe)


@pytest.mark.parametrize("old_git", [False, True])
def test_a_finish_runs_in_a_sparse_checkout(crew, monkeypatch, old_git):
    marker = _pending_checkout(crew)
    _git(crew.proj, "sparse-checkout", "set", "--no-cone", "/website/")
    assert not (crew.proj / "a.txt").exists()
    _answer_check_rules(monkeypatch, old_git)

    cli_server._update()

    assert _counts(crew) == (1, 1, 1)
    assert not marker.exists()


@pytest.mark.parametrize("old_git", [False, True])
def test_a_finish_in_a_sparse_checkout_and_a_deletion_inside_its_rules(
    crew, monkeypatch, capsys, old_git
):
    """Refused where git can say what the rules keep; before 2.41 the finish runs."""
    marker = _pending_checkout(crew)
    _git(crew.proj, "sparse-checkout", "set", "--no-cone", "/website/")
    _git(crew.proj, "update-index", "--skip-worktree", "website/app.txt")
    (crew.proj / "website" / "app.txt").unlink()
    assert _git(crew.proj, "status", "--porcelain") == ""
    _answer_check_rules(monkeypatch, old_git)

    if old_git:
        cli_server._update()
        assert _counts(crew) == (1, 1, 1)
        assert not marker.exists()
        return
    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
    assert "      website/app.txt\n" in out and "a.txt\n" not in out
    assert _counts(crew) == (0, 0, 0)
    assert marker.is_file()


@pytest.mark.parametrize(
    "name",
    [
        "public/Thumbs.db",
        "public/.DS_Store",
        "public/debug.log",
        "src/node_modules/react/index.js",
        "scripts/node_modules/vite/index.js",
        ".env.local",
    ],
)
def test_a_finish_refuses_an_ignored_file_the_build_uses(crew, capsys, name):
    root = Path(__file__).resolve().parents[1]
    (crew.work / ".gitignore").write_bytes((root / ".gitignore").read_bytes())
    _git(crew.work, "add", ".gitignore")
    _git(crew.work, "commit", "-q", "-m", "ignore rules")
    _git(crew.work, "push", "-q", _git(crew.proj, "remote", "get-url", "origin"), "main")
    marker = _pending_checkout(crew)
    path = crew.proj / "website" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("local\n", encoding="utf-8")
    assert _git(crew.proj, "status", "--porcelain") == ""

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
    assert f"      website/{name}\n" in out
    assert _counts(crew) == (0, 0, 0)
    assert marker.is_file()

    path.unlink()
    cli_server._update()

    assert _counts(crew) == (1, 1, 1)
    assert not marker.exists()


def test_what_a_killed_install_or_build_leaves_does_not_stop_the_finish(crew):
    """The finish exists for a killed install or build, so what those leave passes."""
    website = Path(__file__).resolve().parents[1] / "website"
    publish = (website / "scripts" / "publish-dist.mjs").read_text(encoding="utf-8")
    scratch = sorted(set(re.findall(r"\}\.(\w+)-\$\{", publish)))
    typed = (website / "tsconfig.app.json").read_text(encoding="utf-8")
    info = re.findall(r'"tsBuildInfoFile": "\./([^"]+)"', typed)
    assert scratch and info
    (crew.work / "website" / ".gitignore").write_bytes((website / ".gitignore").read_bytes())
    _git(crew.work, "add", "website/.gitignore")
    _git(crew.work, "commit", "-q", "-m", "ignore rules")
    _git(crew.work, "push", "-q", _git(crew.proj, "remote", "get-url", "origin"), "main")
    marker = _pending_checkout(crew)
    for left in (
        f"node_modules{BACKUP_SUFFIX}/pkg/index.js",
        "node_modules/pkg/index.js",
        "dist/index.html",
        *(f".dist.{name}-1-a/index.html" for name in scratch),
        *info,
    ):
        path = crew.proj / "website" / left
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("left\n", encoding="utf-8")

    cli_server._update()

    assert _counts(crew) == (1, 1, 1)
    assert not marker.exists()


def test_without_a_record_an_untracked_file_does_not_stop_the_rebuild(crew):
    _git(crew.proj, "pull", "-q", "--ff-only")
    _stamp(crew.proj, "0" * 40)
    (crew.proj / "website" / "vite.config.js").write_text("export default {}\n", encoding="utf-8")

    cli_server._update()

    assert _counts(crew) == (1, 1, 1)


@pytest.mark.parametrize(
    ("listed", "line"),
    [
        ("website/a\x1b[31m\nb.js\0", "      website/a\\x0ab.js\n"),
        (None, "Not finished: could not check for files that are not the update's own.\n"),
    ],
)
def test_a_refused_finish_prints_one_plain_line(crew, capsys, monkeypatch, listed, line):
    marker = _pending_checkout(crew)
    probe = update_stale_dashboard._git_probe
    monkeypatch.setattr(
        update_stale_dashboard,
        "_git_probe",
        lambda proj, *args, **kw: listed if args[0] == "ls-files" else probe(proj, *args, **kw),
    )

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
    assert line in out and "\x1b" not in out
    assert _counts(crew) == (0, 0, 0)
    assert marker.is_file()


def test_the_divergence_up_to_date_exit_refuses_a_local_commit(crew, capsys):
    _git(crew.proj, "pull", "-q", "--ff-only")
    marker = _marker(crew.proj)
    update_pending.write(marker, _git(crew.proj, "rev-parse", "HEAD"))
    _commit(crew.proj, "local.txt")
    _reset_counts(crew.steps)

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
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

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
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

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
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

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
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


@pytest.mark.parametrize("on_origin", [False, True])
def test_release_finish_asks_origin_for_the_tag_and_not_this_checkout(crew, monkeypatch, on_origin):
    marker = _pending_checkout(crew)
    _git(crew.proj, "tag", "v9.9.9")
    if on_origin:
        _git(crew.proj, "push", "-q", "origin", "v9.9.9")
    calls: list[str] = []
    monkeypatch.setattr(cli_server, "_build_and_install", lambda proj: calls.append(proj))

    def _finish() -> None:
        cli_server._finish_pending(
            str(crew.proj),
            os.environ.copy(),
            "already",
            release_tags=("v9.9.9",),
            fetch_env=os.environ.copy(),
        )

    if on_origin:
        _finish()
        assert calls == [str(crew.proj)]
        assert not marker.exists()
        return
    with pytest.raises(SystemExit) as stop:
        _finish()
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
